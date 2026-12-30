"""ネットを遮断した名前空間(unshare -rn)の中で、オフラインキットだけで apt が動くことを確かめる。

名前空間には lo しかなく、DNS も TCP も通らない。その中で
  ・キットの repo だけで apt-get update / install(シミュレーション)が通る
  ・キットに無い物があれば点検が止まる
  ・ブートストラップの 30 / 60 が git・curl・wget・docker pull/build に触れない
を実証する。unshare -rn・dpkg-deb・apt-ftparchive が無い環境では skip(理由を表示)。
実 apt の導入(root での install)はしない。-s(シミュレーション)と update だけ。
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.tests.shellhelp import REPO_ROOT
from scripts.tests.test_offline_kit import (
    LIB,
    _write,
    kit_env,
    make_fake_phases,
    make_kit,
)


def _unshare_ok() -> bool:
    tools = ("unshare", "dpkg-deb", "apt-ftparchive")
    if not all(shutil.which(t) for t in tools):
        return False
    proc = subprocess.run(["unshare", "-rn", "true"], capture_output=True, check=False)  # noqa: S603, S607
    return proc.returncode == 0


pytestmark = pytest.mark.skipif(
    not _unshare_ok(),
    reason="unshare -rn(ネット遮断の名前空間)か dpkg-deb / apt-ftparchive が使えない環境",
)


def netns(script: str, env: dict) -> subprocess.CompletedProcess:
    """lo だけの名前空間の中で bash スクリプトを実行する。"""
    return subprocess.run(  # noqa: S603
        ["unshare", "-rn", "bash", "-c", script],  # noqa: S607
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False)


def build_deb(workdir: Path, name: str, depends: str = "") -> Path:
    """中身の無いダミー .deb を作る。"""
    pkg = workdir / f"{name}-src"
    (pkg / "DEBIAN").mkdir(parents=True)
    control = f"Package: {name}\nVersion: 1\nArchitecture: all\nMaintainer: t <t@example.invalid>\n"
    if depends:
        control += f"Depends: {depends}\n"
    control += "Description: dummy\n"
    (pkg / "DEBIAN" / "control").write_text(control, encoding="utf-8")
    out = workdir / f"{name}_1_all.deb"
    subprocess.run(["dpkg-deb", "--build", str(pkg), str(out)],  # noqa: S603, S607
                   check=True, capture_output=True)
    return out


def make_repo(tmp_path: Path, names: dict[str, str]) -> Path:
    """flat repo(.deb + Packages)を作り、キット(.kit)の offline/apt に置く。"""
    root = make_kit(tmp_path, packages=("placeholder",))
    apt = root / "offline" / "apt"
    for f in apt.iterdir():
        f.unlink()
    for name, dep in names.items():
        shutil.move(str(build_deb(tmp_path, name, dep)), apt / f"{name}_1_all.deb")
    packages = subprocess.run(["apt-ftparchive", "packages", "."],  # noqa: S603, S607
                              cwd=apt, check=True, capture_output=True, text=True).stdout
    (apt / "Packages").write_text(packages, encoding="utf-8")
    # SHA256SUMS を作り直す(apt/ の中身が変わったため)
    from scripts.tests.test_offline_kit import write_sums
    write_sums(root)
    return root


def sandboxed_apt_conf(tmp_path: Path, root: Path, lists: Path) -> Path:
    """キットの apt.conf を作り、非 root・空の dpkg 状態で動くよう必要な行だけ足す。"""
    run = tmp_path / "run"
    kit_apt = root / "offline" / "apt"
    script = f"{LIB}; offline_kit_render_apt_conf '{kit_apt}' '{lists}' '{run}'"
    proc = subprocess.run(  # noqa: S603
        ["bash", "-c", script],  # noqa: S607
        cwd=REPO_ROOT, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    status = _write(tmp_path / "dpkg-status", "")
    conf = run / "apt.conf"
    with conf.open("a", encoding="utf-8") as fh:
        fh.write(f'Dir::State::status "{status}";\n')
        fh.write(f'Dir::Cache "{tmp_path / "cache"}";\n')
        fh.write('Debug::NoLocking "1";\n')
        fh.write('APT::Sandbox::User "";\n')
    return conf


def test_namespace_really_has_no_network():
    # 前提の確認: この名前空間では外へ出られない(出られるなら、以降の「ネット不要」は証拠にならない)
    probe = netns(
        "python3 -c \"import socket;s=socket.socket();s.settimeout(2);"
        "s.connect(('1.1.1.1',53))\"; echo rc=$?", dict(os.environ))
    assert "rc=0" not in probe.stdout


def test_apt_resolves_from_the_kit_repo_without_network(tmp_path):
    root = make_repo(tmp_path, {"pkg-a": "pkg-b", "pkg-b": ""})
    conf = sandboxed_apt_conf(tmp_path, root, tmp_path / "lists")
    env = dict(os.environ, APT_CONFIG=str(conf))
    out = netns("apt-get update && apt-get -s install pkg-a", env)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "Inst pkg-b" in out.stdout
    assert "Inst pkg-a" in out.stdout


def test_preflight_names_a_package_missing_from_the_kit_repo(tmp_path):
    bdir = tmp_path / "bootstrap"
    _write(bdir / "10-japanese-input.sh", "ime_packages() { printf '%s\\n' pkg-a; }\n")
    _write(bdir / "20-base-packages.sh", "base_packages() { printf '%s\\n' pkg-b; }\n")
    _write(bdir / "30-dongle-driver.sh", "dongle_already_working() { return 0; }\n")
    _write(bdir / "75-sd-mount.sh", "sd_mount_packages() { printf '%s\\n' pkg-b; }\n")
    root = make_repo(tmp_path, {"pkg-a": "", "iw": "", "usbutils": ""})   # pkg-b が無い
    conf = sandboxed_apt_conf(tmp_path, root, tmp_path / "lists")
    env = kit_env(tmp_path, root, bdir, APT_CONFIG=conf)
    fake_bin_dir = tmp_path / "bin"
    fake_bin_dir.mkdir()
    _write(fake_bin_dir / "uname", "#!/usr/bin/env bash\necho 6.18.29+rpt-rpi-2712\n")
    (fake_bin_dir / "uname").chmod(0o755)
    env["PATH"] = f"{fake_bin_dir}:{env['PATH']}"
    out = netns(f"{LIB}; offline_kit_preflight x", env)
    assert out.returncode == 1, out.stdout + out.stderr
    assert "パッケージ pkg-b" in out.stderr
    assert "何も入れていません" in out.stderr


def test_preflight_passes_with_a_complete_kit_repo_without_network(tmp_path):
    bdir = tmp_path / "bootstrap"
    _write(bdir / "10-japanese-input.sh", "ime_packages() { printf '%s\\n' pkg-a; }\n")
    _write(bdir / "20-base-packages.sh", "base_packages() { printf '%s\\n' pkg-b; }\n")
    _write(bdir / "30-dongle-driver.sh", "dongle_already_working() { return 0; }\n")
    _write(bdir / "75-sd-mount.sh", "sd_mount_packages() { printf '%s\\n' pkg-b; }\n")
    root = make_repo(tmp_path, {"pkg-a": "pkg-b", "pkg-b": "", "iw": "", "usbutils": ""})
    conf = sandboxed_apt_conf(tmp_path, root, tmp_path / "lists")
    env = kit_env(tmp_path, root, bdir, APT_CONFIG=conf)
    out = netns(f"{LIB}; offline_kit_preflight x", env)
    assert out.returncode == 0, out.stdout + out.stderr


def test_dongle_and_stack_phases_never_reach_for_the_network(tmp_path, fake_bin):
    """キットがあるとき、30 と 60 は git / curl / wget / docker pull・build を一切呼ばない。"""
    for cmd in ("git", "curl", "wget"):
        fake_bin(cmd, f'echo {cmd} "$@" >> "$FAKE_LOG"; exit 1')
    fake_bin("docker", 'echo docker "$@" >> "$FAKE_LOG"; exit 0')
    root = make_kit(tmp_path)
    env = kit_env(tmp_path, root, make_fake_phases(tmp_path), FAKE_LOG=fake_bin.log)
    env["PATH"] = f"{fake_bin.bindir}:{os.environ['PATH']}"
    script = (
        f"source scripts/bootstrap/30-dongle-driver.sh; source scripts/bootstrap/60-stack.sh; "
        f"dongle_ensure_source '{tmp_path}/src/8821au'; echo dongle_rc=$?; "
        f"stack_compose_up_args '{root / 'docker-images'}'; "
        f"stack_compose_up_args '{tmp_path / 'empty'}'; echo stack_rc=$?"
    )
    # キットのドライバ原本が無い場合 / イメージ tar が無い場合の両方で止まる
    env["DONGLE_KIT_SRC"] = str(tmp_path / "no-driver")
    (tmp_path / "empty").mkdir()
    out = netns(script, env)
    assert "dongle_rc=1" in out.stdout
    assert "stack_rc=1" in out.stdout
    assert "--build" not in out.stdout
    assert "--pull never" in out.stdout
    assert fake_bin.log.read_text() == "", fake_bin.log.read_text()


def test_every_apt_call_runs_under_the_kit_config(tmp_path, fake_bin):
    """フェーズが apt-get を呼ぶ時点で、APT_CONFIG はキットを指している(/etc/apt を見ない)。"""
    fake_bin("apt-get", 'echo "APT_CONFIG=${APT_CONFIG:-UNSET} $*" >> "$FAKE_LOG"')
    root = make_kit(tmp_path)
    env = kit_env(tmp_path, root, make_fake_phases(tmp_path), FAKE_LOG=fake_bin.log)
    env["PATH"] = f"{fake_bin.bindir}:{os.environ['PATH']}"
    env.pop("APT_CONFIG", None)
    out = netns(f"{LIB}; offline_kit_enter x; apt-get update; apt-get install -y fcitx5", env)
    assert out.returncode == 0, out.stderr
    lines = fake_bin.log.read_text().splitlines()
    assert len(lines) == 2
    assert all(line.startswith(f"APT_CONFIG={tmp_path / 'run' / 'apt.conf'} ") for line in lines)
