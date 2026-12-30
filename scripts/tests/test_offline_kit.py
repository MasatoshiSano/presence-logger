"""offline-kit(ネットに出られない新機へ USB だけで導入する仕組み)の単体テスト。

root・実 apt・docker は使わない。外部コマンドは fake_bin の偽物、キットは tmp に作る疑似データ。
"""
import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.tests.shellhelp import REPO_ROOT, run_bash

LIB = "source scripts/lib/offline-kit.sh"
STACK = "source scripts/bootstrap/60-stack.sh"
DONGLE = "source scripts/bootstrap/30-dongle-driver.sh"
HEADERS = "6.12.25+rpt-rpi-2712 6.18.29+rpt-rpi-2712"
IMAGES = [
    ("eclipse-mosquitto:2", "eclipse-mosquitto.tar"),
    ("presence-logger-oracle-jdbc:latest", "presence-logger-oracle-jdbc.tar"),
    ("presence-logger-bridge:latest", "presence-logger-bridge.tar"),
]


def _env(**extra):
    env = dict(os.environ)
    env.update({k: str(v) for k, v in extra.items()})
    return env


def sh(script: str, env: dict | None = None) -> subprocess.CompletedProcess:
    """失敗しても例外にせず、戻り値と出力を返す。"""
    return run_bash(script, env=env or _env(), check=False)


def _write(path: Path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_fake_phases(tmp_path) -> Path:
    """10/20/30/75 の最小の偽フェーズ(一覧関数と dongle_already_working だけ)。"""
    d = tmp_path / "bootstrap"
    _write(d / "10-japanese-input.sh", "ime_packages() { printf '%s\\n' fcitx5 fonts-noto-cjk; }\n")
    _write(d / "20-base-packages.sh", "base_packages() { printf '%s\\n' docker.io git fcitx5; }\n")
    _write(d / "30-dongle-driver.sh", "dongle_already_working() { return 1; }\n")
    _write(d / "75-sd-mount.sh", "sd_mount_packages() { printf '%s\\n' git; }\n")
    return d


PACKAGES = ("docker.io", "fcitx5", "fonts-noto-cjk", "git", "iw", "usbutils")


def make_kit(tmp_path, *, packages=PACKAGES,
             headers=HEADERS, images=True, driver=True) -> Path:
    """壊れていない疑似キット(.kit)を作って返す。SHA256SUMS は実物と同じ範囲・書式。"""
    root = tmp_path / ".kit"
    off = root / "offline"
    _write(off / "apt" / "Packages", "".join(f"Package: {p}\nVersion: 1\n\n" for p in packages))
    for p in packages:
        _write(off / "apt" / f"{p}_1_arm64.deb", f"deb {p}")
    _write(off / "kit-info.env", f'KIT_FORMAT=1\nKIT_HEADERS="{headers}"\n')
    if images:
        lock = ""
        for tag, tarname in IMAGES:
            _write(root / "docker-images" / tarname, f"tar {tarname}")
            lock += f"{tag}\tfp-{tarname}\t{tarname}\n"
        _write(off / "images.lock", lock)
    if driver:
        _write(root / "driver" / "8821au" / "os_dep" / "linux" / "usb_intf.c", "c")
    write_sums(root)
    return root


def write_sums(root: Path) -> None:
    lines = []
    for sub in ("offline", "docker-images", "driver"):
        for f in sorted((root / sub).rglob("*")):
            if f.is_file() and f.name != "SHA256SUMS":
                rel = f.relative_to(root).as_posix()
                lines.append(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {rel}")
    (root / "offline" / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")


def fake_system(fake_bin, tmp_path, *, kernel="6.18.29+rpt-rpi-2712"):
    """uname と apt-get の偽物。apt-get は呼ばれた時の APT_CONFIG と引数を記録する。"""
    fake_bin("uname", f'[ "$1" = -r ] && echo {kernel} || echo Linux')
    fake_bin("apt-get",
             'echo "apt-get APT_CONFIG=${APT_CONFIG:-UNSET} $*" >> "$FAKE_LOG"; exit 0')


def kit_env(tmp_path, root: Path, bdir: Path, **extra):
    return _env(
        OFFLINE_KIT_DIR=root / "offline",
        OFFLINE_KIT_RUN_DIR=tmp_path / "run",
        OFFLINE_KIT_LISTS_DIR=tmp_path / "lists",
        BOOTSTRAP_DIR=bdir,
        DONGLE_KIT_SRC=root / "driver" / "8821au",
        HUB_MODE="1",
        **extra,
    )


# --- パッケージ一覧 --------------------------------------------------------

def test_package_list_comes_from_the_real_phases():
    out = run_bash(f"{LIB}; offline_kit_package_list scripts/bootstrap", env=_env()).stdout.split()
    for want in ("fcitx5", "fonts-noto-cjk", "docker.io", "docker-cli", "docker-compose",
                 "linux-headers-rpi-2712", "iw", "usbutils"):
        assert want in out, want
    assert out == sorted(set(out))


def test_package_list_includes_docker_io_even_where_docker_ce_is_installed(fake_bin):
    # コピー元(docker-ce 入り)で一覧を作っても、新機に要る docker.io 一式が漏れないこと
    fake_bin("dpkg-query", 'echo "install ok installed"')
    out = run_bash(f"{LIB}; offline_kit_package_list scripts/bootstrap", env=_env()).stdout.split()
    assert "docker.io" in out
    assert "docker-compose" in out


def test_package_list_fails_when_a_registered_phase_is_missing(tmp_path):
    proc = sh(f"{LIB}; offline_kit_package_list '{tmp_path}'")
    assert proc.returncode != 0
    assert "見つかりません" in proc.stderr


def test_every_phase_that_installs_packages_is_registered(tmp_path):
    # D などが apt-get install を含むフェーズを足して登録を忘れたら、ここが赤くなる
    registered = {
        line.split("\t")[0]
        for line in run_bash(f"{LIB}; offline_kit_registry", env=_env()).stdout.splitlines()
    }
    installing = {
        p.name for p in (REPO_ROOT / "scripts" / "bootstrap").glob("[0-9][0-9]-*.sh")
        if re.search(r"^\s*apt-get\s+install", p.read_text(encoding="utf-8"), re.M)
    }
    assert installing, "apt-get install を含むフェーズが見つからない(検査の前提が崩れた)"
    assert installing <= registered, f"同梱漏れ: {sorted(installing - registered)}"


# --- apt の差し替え ----------------------------------------------------------

def test_apt_conf_points_only_at_the_kit(tmp_path):
    kit_apt = tmp_path / "kit" / "apt"
    kit_apt.mkdir(parents=True)
    out = tmp_path / "run"
    lists = tmp_path / "lists"
    run_bash(f"{LIB}; offline_kit_render_apt_conf '{kit_apt}' '{lists}' '{out}'", env=_env())
    assert (out / "kit.list").read_text() == f"deb [trusted=yes] file:{kit_apt} ./\n"
    assert list((out / "empty.d").iterdir()) == []
    conf = (out / "apt.conf").read_text()
    assert f'Dir::Etc::SourceList "{out}/kit.list";' in conf
    assert f'Dir::Etc::SourceParts "{out}/empty.d";' in conf
    assert f'Dir::State::Lists "{lists}";' in conf
    assert not str(lists).startswith("/var/lib/apt")


def test_enter_exports_apt_config_and_is_idempotent(tmp_path):
    root = make_kit(tmp_path)
    env = kit_env(tmp_path, root, make_fake_phases(tmp_path))
    script = (f'{LIB}; offline_kit_enter x; a="$APT_CONFIG"; s1="$(sha256sum "$a")"; '
              'offline_kit_enter x; s2="$(sha256sum "$a")"; '
              'echo "$a"; [ "$s1" = "$s2" ] && echo SAME')
    out = run_bash(script, env=env).stdout.split()
    assert out[0] == str(tmp_path / "run" / "apt.conf")
    assert "SAME" in out


def test_enter_and_gate_do_nothing_without_a_kit(tmp_path):
    env = _env(OFFLINE_KIT_DIR=tmp_path / "none" / "offline", OFFLINE_KIT_RUN_DIR=tmp_path / "run")
    env.pop("APT_CONFIG", None)
    out = run_bash(f'{LIB}; offline_kit_enter x; echo "[${{APT_CONFIG:-UNSET}}]"; '
                   'offline_kit_preflight x; echo rc=$?', env=env).stdout
    assert "[UNSET]" in out
    assert "rc=0" in out
    assert not (tmp_path / "run").exists()


def test_allow_network_turns_the_kit_off_but_says_so(tmp_path):
    root = make_kit(tmp_path)
    env = kit_env(tmp_path, root, make_fake_phases(tmp_path), PRESENCE_ALLOW_NETWORK="1")
    env.pop("APT_CONFIG", None)
    out = run_bash(f'{LIB}; offline_kit_enter x; echo "[${{APT_CONFIG:-UNSET}}]"; '
                   'offline_kit_network_override x && echo OVERRIDE', env=env).stdout
    assert "[UNSET]" in out
    assert "OVERRIDE" in out


# --- 照合・目録 ------------------------------------------------------------

def test_verify_sums_passes_on_an_intact_kit(tmp_path):
    root = make_kit(tmp_path)
    proc = sh(f"{LIB}; offline_kit_verify_sums '{root / 'offline'}'")
    assert proc.returncode == 0
    assert proc.stdout == ""


def test_verify_sums_names_a_deleted_and_a_modified_file(tmp_path):
    root = make_kit(tmp_path)
    (root / "docker-images" / "eclipse-mosquitto.tar").unlink()
    (root / "offline" / "apt" / "git_1_arm64.deb").write_text("tampered", encoding="utf-8")
    proc = sh(f"{LIB}; offline_kit_verify_sums '{root / 'offline'}'")
    assert proc.returncode == 1
    assert "ファイルが欠けています: docker-images/eclipse-mosquitto.tar" in proc.stdout
    assert "中身が壊れています: offline/apt/git_1_arm64.deb" in proc.stdout


def test_verify_sums_fails_when_the_table_is_missing_or_empty(tmp_path):
    root = make_kit(tmp_path)
    sums = root / "offline" / "SHA256SUMS"
    sums.write_text("", encoding="utf-8")
    assert sh(f"{LIB}; offline_kit_verify_sums '{root / 'offline'}'").returncode == 1
    sums.unlink()
    assert sh(f"{LIB}; offline_kit_verify_sums '{root / 'offline'}'").returncode == 1


def test_missing_packages_lists_every_gap_and_rejects_empty_catalogue(tmp_path):
    packages = _write(tmp_path / "Packages",
                      "Package: git\nVersion: 1\n\nPackage: iw\nVersion: 1\n")
    want = _write(tmp_path / "list", "git\nforeign-a\niw\nforeign-b\n")
    proc = sh(f"{LIB}; offline_kit_missing_packages '{packages}' '{want}'")
    assert proc.returncode == 1
    assert "foreign-a" in proc.stdout
    assert "foreign-b" in proc.stdout
    assert "・パッケージ git" not in proc.stdout
    empty = _write(tmp_path / "Empty", "")
    proc = sh(f"{LIB}; offline_kit_missing_packages '{empty}' '{want}'")
    assert proc.returncode == 1
    assert "Packages" in proc.stdout


def test_headers_ok_matches_exact_versions_only(tmp_path):
    info = _write(tmp_path / "kit-info.env", f'KIT_HEADERS="{HEADERS}"\n')
    ok = sh(f"{LIB}; offline_kit_headers_ok '{info}' 6.18.29+rpt-rpi-2712")
    ng = sh(f"{LIB}; offline_kit_headers_ok '{info}' 6.18.2+rpt-rpi-2712")
    assert ok.returncode == 0
    assert ng.returncode == 1


# --- 全体点検 ---------------------------------------------------------------

def test_preflight_passes_on_a_complete_kit_and_simulates_under_the_kit_config(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    root = make_kit(tmp_path)
    env = kit_env(tmp_path, root, make_fake_phases(tmp_path))
    env.pop("APT_CONFIG", None)
    proc = run_bash(f"{LIB}; offline_kit_preflight x", env=env, check=False)
    assert proc.returncode == 0, proc.stderr
    log = fake_bin.log.read_text()
    assert "apt-get APT_CONFIG=UNSET" not in log
    assert str(tmp_path / "run" / "apt.conf") in log
    assert "-s install" in log


def test_preflight_reports_every_gap_at_once_and_installs_nothing(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path, kernel="6.1.0-unknown")
    root = make_kit(tmp_path, packages=("fcitx5", "iw"), headers="6.12.25+rpt-rpi-2712")
    (root / "docker-images" / "eclipse-mosquitto.tar").unlink()
    (root / "driver" / "8821au" / "os_dep" / "linux" / "usb_intf.c").unlink()
    env = kit_env(tmp_path, root, make_fake_phases(tmp_path))
    proc = run_bash(f"{LIB}; offline_kit_preflight x", env=env, check=False)
    assert proc.returncode == 1
    err = proc.stderr
    assert "始めませんでした" in err
    assert "何も入れていません" in err
    for gap in ("ファイルが欠けています: docker-images/eclipse-mosquitto.tar",   # 1. 欠落
                "パッケージ docker.io",                                  # 2. 目録に無い
                "ドライバ原本",                                          # 6. ドライバ
                "カーネル 6.1.0-unknown 用のヘッダ",                      # 4. ヘッダ
                "コンテナイメージのファイル eclipse-mosquitto.tar"):              # 5. イメージ
        assert gap in err, gap
    assert "PRESENCE_ALLOW_NETWORK=1" in err
    assert "install" not in fake_bin.log.read_text()      # 欠けがあれば解決の試行も導入もしない


def test_preflight_skips_headers_and_driver_when_dongle_already_works(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path, kernel="9.9.9-none")
    root = make_kit(tmp_path, driver=False)
    bdir = make_fake_phases(tmp_path)
    _write(bdir / "30-dongle-driver.sh", "dongle_already_working() { return 0; }\n")
    proc = sh(f"{LIB}; offline_kit_preflight x", kit_env(tmp_path, root, bdir))
    assert proc.returncode == 0, proc.stderr


def test_preflight_rejects_camera_mode_because_detector_is_not_in_the_kit(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    root = make_kit(tmp_path)
    env = kit_env(tmp_path, root, make_fake_phases(tmp_path))
    env["HUB_MODE"] = "0"
    proc = run_bash(f"{LIB}; offline_kit_preflight x", env=env, check=False)
    assert proc.returncode == 1
    assert "detector" in proc.stderr


def test_preflight_surfaces_an_unresolvable_dependency(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    fake_bin("apt-get", '''echo "apt-get $*" >> "$FAKE_LOG"
if [ "$1" = -s ]; then echo "E: Unable to correct problems, held broken packages." >&2; exit 100; fi
exit 0''')
    root = make_kit(tmp_path)
    env = kit_env(tmp_path, root, make_fake_phases(tmp_path))
    proc = sh(f"{LIB}; offline_kit_preflight x", env)
    assert proc.returncode == 1
    assert "解決できません" in proc.stderr


def test_kernel_mismatch_stops_by_default_and_swaps_only_when_asked(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path, kernel="6.1.0-unknown")
    root = make_kit(tmp_path)
    env = kit_env(tmp_path, root, make_fake_phases(tmp_path))
    # 既定: 止めて案内(カーネルは入れない)
    proc = run_bash(f"{LIB}; offline_kit_preflight x", env=env, check=False)
    assert proc.returncode == 1
    assert "OFFLINE_KIT_KERNEL=1" in proc.stderr
    assert "linux-image" not in fake_bin.log.read_text()
    # OFFLINE_KIT_KERNEL=1: キット内のカーネルを入れて、再起動を促し、戻り値 2
    env["OFFLINE_KIT_KERNEL"] = "1"
    proc = run_bash(f"{LIB}; offline_kit_preflight x", env=env, check=False)
    assert proc.returncode == 2
    assert "sudo reboot" in proc.stdout
    log = fake_bin.log.read_text()
    assert "install -y linux-image-rpi-2712 linux-headers-rpi-2712" in log
    assert "APT_CONFIG=UNSET" not in log


def test_kernel_swap_is_refused_when_other_things_are_also_missing(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path, kernel="6.1.0-unknown")
    root = make_kit(tmp_path)
    (root / "docker-images" / "eclipse-mosquitto.tar").unlink()
    env = kit_env(tmp_path, root, make_fake_phases(tmp_path), OFFLINE_KIT_KERNEL="1")
    proc = run_bash(f"{LIB}; offline_kit_preflight x", env=env, check=False)
    assert proc.returncode == 1
    assert "linux-image" not in fake_bin.log.read_text()


# --- bootstrap-hub.sh --------------------------------------------------------

def _recording_phases(tmp_path) -> Path:
    d = tmp_path / "phases"
    _write(d / "10-first.sh", 'echo "ran-10 APT_CONFIG=${APT_CONFIG:-UNSET}" >> "$PHASE_LOG"\n')
    _write(d / "20-second.sh", 'echo "ran-20 APT_CONFIG=${APT_CONFIG:-UNSET}" >> "$PHASE_LOG"\n')
    return d


def test_gate_failure_runs_no_phase_and_success_exposes_apt_config(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    _recording_phases(tmp_path)
    log = tmp_path / "phase.log"
    log.touch()
    root = make_kit(tmp_path)
    env = kit_env(tmp_path, root, make_fake_phases(tmp_path), PHASE_LOG=log)
    env.pop("APT_CONFIG", None)
    gate = ('source scripts/bootstrap-hub.sh; bootstrap_offline_gate; echo "rc=$?"; '
            'echo "[${APT_CONFIG:-UNSET}]"')
    ok = sh(gate, env)
    assert "rc=0" in ok.stdout
    assert str(tmp_path / "run" / "apt.conf") in ok.stdout
    # 壊す → 点検は失敗して、ゲートは 1 を返す
    (root / "docker-images" / "eclipse-mosquitto.tar").unlink()
    bad = sh(gate, env)
    assert "rc=1" in bad.stdout


def test_main_stops_before_phase_10_when_the_kit_is_incomplete(tmp_path, fake_bin):
    # EUID は偽れないので、root 相当(unshare -r)で main を走らせる。使えなければ skip
    probe = subprocess.run(["unshare", "-r", "true"], capture_output=True, check=False)  # noqa: S603, S607
    if probe.returncode != 0:
        pytest.skip("unshare -r が使えない環境")
    fake_system(fake_bin, tmp_path)
    # 点検用の偽フェーズ(一覧関数)と、実行を記録するフェーズを同じ置き場に置く
    phases = make_fake_phases(tmp_path)
    for f in _recording_phases(tmp_path).iterdir():
        _write(phases / f.name, f.read_text(encoding="utf-8"))
    log = tmp_path / "phase.log"
    log.touch()
    root = make_kit(tmp_path)
    env = kit_env(tmp_path, root, phases, PHASE_LOG=log)
    env.pop("APT_CONFIG", None)

    def run_main():
        return subprocess.run(  # noqa: S603
            ["unshare", "-r", "bash", "scripts/bootstrap-hub.sh"],  # noqa: S607
            cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False)

    # 対照: 完全なキットなら、フェーズが走り、子プロセスに APT_CONFIG が見える
    ok = run_main()
    assert ok.returncode == 0, ok.stdout + ok.stderr
    ran = log.read_text()
    assert f"ran-10 APT_CONFIG={tmp_path / 'run' / 'apt.conf'}" in ran
    assert "ran-20" in ran
    # 欠落があると、どのフェーズも走らず止まる
    log.write_text("", encoding="utf-8")
    (root / "docker-images" / "eclipse-mosquitto.tar").unlink()
    bad = run_main()
    assert bad.returncode == 1, bad.stdout + bad.stderr
    assert "始めませんでした" in bad.stderr
    assert log.read_text() == ""


# --- 30 / 60 のオフライン分岐 --------------------------------------------------

def test_dongle_offline_without_kit_source_stops_without_calling_git(tmp_path, fake_bin):
    fake_bin("git", 'echo git "$@" >> "$FAKE_LOG"; exit 1')
    root = make_kit(tmp_path)
    env = _env(OFFLINE_KIT_DIR=root / "offline", DONGLE_KIT_SRC=tmp_path / "no-such-dir")
    proc = sh(f'{DONGLE}; dongle_ensure_source "{tmp_path}/src/8821au"', env)
    assert proc.returncode == 1
    assert "ネットには出ない" in proc.stderr
    assert fake_bin.log.read_text() == ""


def test_dongle_allow_network_restores_git_clone(tmp_path, fake_bin):
    fake_bin("git", 'echo git "$@" >> "$FAKE_LOG"; exit 1')
    root = make_kit(tmp_path)
    run_bash(
        f'{DONGLE}; dongle_ensure_source "{tmp_path}/src/8821au"',
        env=_env(OFFLINE_KIT_DIR=root / "offline", DONGLE_KIT_SRC=tmp_path / "no-such-dir",
                 PRESENCE_ALLOW_NETWORK="1"), check=False)
    assert "clone" in fake_bin.log.read_text()


def test_stack_offline_never_builds_and_never_pulls(tmp_path):
    root = make_kit(tmp_path)
    env = _env(OFFLINE_KIT_DIR=root / "offline")
    with_tar = run_bash(f'{STACK}; stack_compose_up_args "{root / "docker-images"}"', env=env)
    assert "--no-build" in with_tar.stdout
    assert "--pull never" in with_tar.stdout
    assert "--build" not in with_tar.stdout.split()
    empty = tmp_path / "empty"
    empty.mkdir()
    proc = run_bash(f'{STACK}; stack_compose_up_args "{empty}"', env=env, check=False)
    assert proc.returncode == 1
    assert "--build" not in proc.stdout
    assert "ネットには出ない" in proc.stderr


def test_stack_without_kit_keeps_the_old_build_fallback(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    env = _env(OFFLINE_KIT_DIR=tmp_path / "none" / "offline")
    out = run_bash(f'{STACK}; stack_compose_up_args "{empty}"', env=env).stdout.split()
    assert "--build" in out


def _fingerprint(layers: str) -> str:
    return hashlib.sha256(layers.encode()).hexdigest()


def test_stack_verifies_loaded_images_against_images_lock(tmp_path, fake_bin):
    fake_bin("docker", 'echo "sha256:aaa,sha256:bbb"')
    lock = _write(tmp_path / "images.lock",
                  f"img:latest\t{_fingerprint('sha256:aaa,sha256:bbb')}\timg.tar\n")
    ok = sh(f'{STACK}; stack_verify_kit_images "{lock}"')
    assert ok.returncode == 0, ok.stderr
    lock.write_text("img:latest\t" + _fingerprint("other") + "\timg.tar\n", encoding="utf-8")
    ng = sh(f'{STACK}; stack_verify_kit_images "{lock}"')
    assert ng.returncode == 1
    assert "違います" in ng.stderr


def test_stack_verify_fails_on_missing_or_empty_lock(tmp_path):
    empty = _write(tmp_path / "images.lock", "")
    assert sh(f'{STACK}; stack_verify_kit_images "{empty}"').returncode == 1
    assert sh(f'{STACK}; stack_verify_kit_images "{tmp_path}/nope"').returncode == 1


# --- pack 側(取得はしない。ネットを使わない部品だけ) ------------------------------

PACK = "source scripts/pack-offline-kit.sh"


def test_pack_writes_sums_and_refuses_an_empty_table(tmp_path):
    root = make_kit(tmp_path)
    (root / "offline" / "SHA256SUMS").unlink()
    run_bash(f"{PACK}; offline_kit_write_sums '{root / 'offline'}'", env=_env())
    ok = sh(f"{LIB}; offline_kit_verify_sums '{root / 'offline'}'")
    assert ok.returncode == 0
    sums = (root / "offline" / "SHA256SUMS").read_text()
    assert "offline/SHA256SUMS" not in sums
    assert "docker-images/eclipse-mosquitto.tar" in sums
    bare = tmp_path / "bare" / ".kit"
    (bare / "offline").mkdir(parents=True)
    proc = sh(f"{PACK}; offline_kit_write_sums '{bare / 'offline'}'")
    assert proc.returncode == 1
    assert "0件" in proc.stderr


def test_pack_refuses_zero_debs_and_empty_lock(tmp_path):
    apt = tmp_path / "apt"
    apt.mkdir()
    proc = sh(f"{PACK}; offline_kit_build_packages '{apt}'")
    assert proc.returncode == 1
    assert "1つも" in proc.stderr
    proc = sh(f"{PACK}; offline_kit_write_package_lock '{apt}' '{tmp_path}/out'")
    assert proc.returncode != 0 or not (tmp_path / "out").read_text()


def test_pack_images_lock_matches_what_stack_verifies(tmp_path, fake_bin):
    # 作る側(pack)と照合する側(60)が同じ識別子規則を使っていること
    fake_bin("docker", 'echo "sha256:aaa,sha256:bbb"')
    root = make_kit(tmp_path, images=False)
    for _, tarname in IMAGES:
        _write(root / "docker-images" / tarname, "t")
    run_bash(f"{PACK}; offline_kit_write_images_lock '{root / 'offline'}'", env=_env())
    lock = root / "offline" / "images.lock"
    assert len(lock.read_text().splitlines()) == 3
    ok = sh(f'{STACK}; stack_verify_kit_images "{lock}"')
    assert ok.returncode == 0, ok.stderr


def test_pack_images_lock_fails_when_a_tar_is_missing(tmp_path, fake_bin):
    fake_bin("docker", 'echo "sha256:aaa"')
    root = make_kit(tmp_path)
    (root / "docker-images" / "eclipse-mosquitto.tar").unlink()
    proc = sh(f"{PACK}; offline_kit_write_images_lock '{root / 'offline'}'")
    assert proc.returncode == 1


def test_network_functions_live_only_in_pack_and_are_not_called_by_the_lib():
    lib = (REPO_ROOT / "scripts/lib/offline-kit.sh").read_text(encoding="utf-8")
    pack = (REPO_ROOT / "scripts/pack-offline-kit.sh").read_text(encoding="utf-8")
    assert "offline_kit_fetch_" not in lib
    assert "offline_kit_fetch_debs" in pack
    # 新機側が通る bootstrap-hub と各フェーズも、取得関数も pack も呼ばない
    scripts = [REPO_ROOT / "scripts/bootstrap-hub.sh",
               *(REPO_ROOT / "scripts/bootstrap").glob("*.sh")]
    for p in scripts:
        text = p.read_text(encoding="utf-8")
        assert "offline_kit_fetch_" not in text
        assert "pack-offline-kit" not in text


def _fake_fetch_tools(fake_bin, tmp_path, *, deb_dir: Path, fail_download=False):
    """隔離 apt の取得を偽物にする: apt-cache は版違いのヘッダ2つを返し、apt-get は .deb を置く。"""
    # 本物の apt-cache は apt-get update の前は目録が空で何も返さない。それを再現する
    fake_bin("apt-cache", 'grep -q "apt-get APT_CONFIG=.* update" "$FAKE_LOG" || exit 0\n'
                          'echo "linux-headers-6.12.25+rpt-rpi-2712 - h"; '
                          'echo "linux-headers-6.18.29+rpt-rpi-2712 - h"')
    fake_bin("docker", 'echo "docker $*" >> "$FAKE_LOG"\n'
                       'case "$*" in *inspect*) echo "sha256:aaa,sha256:bbb";; esac\n'
                       'if [ "$1" = save ]; then while [ "$1" != -o ]; do shift; done; '
                       'echo fake-tar > "$2"; fi')
    download = "exit 100" if fail_download else (
        'out=""; for a in "$@"; do '
        'case "$a" in Dir::Cache::archives=*) out="${a#*=}";; esac; done; '
        f'cp {deb_dir}/*.deb "$out"/')
    fake_bin("apt-get", f'echo "apt-get APT_CONFIG=$APT_CONFIG $*" >> "$FAKE_LOG"\n'
                        f'[ "$1" = update ] && exit 0\n{download}')


def _pack_env(tmp_path, bdir):
    src = tmp_path / "aptsrc"
    _write(src / "debian.sources", "Types: deb\n")
    _write(src / "raspi.sources", "Types: deb\n")
    return _env(PACK_OFFLINE_BOOTSTRAP_DIR=bdir, PACK_OFFLINE_APT_SOURCES=src,
                PACK_OFFLINE_SAVE_IMAGES="1")


def _make_debs(tmp_path) -> Path:
    deb_dir = tmp_path / "debs"
    deb_dir.mkdir()
    for name in ("fcitx5", "docker.io"):
        pkg = tmp_path / f"{name}-src"
        _write(pkg / "DEBIAN" / "control",
               f"Package: {name}\nVersion: 1\nArchitecture: all\nMaintainer: t <t@x.invalid>\n"
               "Section: non-free-firmware\nDescription: dummy\n")
        subprocess.run(["dpkg-deb", "--build", str(pkg), str(deb_dir / f"{name}_1_all.deb")],  # noqa: S603, S607
                       check=True, capture_output=True)
    return deb_dir


def test_pack_end_to_end_with_fake_fetch_produces_a_kit_that_passes_preflight(tmp_path, fake_bin):
    if not (shutil.which("dpkg-deb") and shutil.which("apt-ftparchive")):
        pytest.skip("dpkg-deb / apt-ftparchive が無い環境")
    deb_dir = _make_debs(tmp_path)
    fake_system(fake_bin, tmp_path)
    _fake_fetch_tools(fake_bin, tmp_path, deb_dir=deb_dir)    # apt-get は取得の偽物に差し替える
    target = tmp_path / "presence-hub-kit"
    (target / ".kit").mkdir(parents=True)
    bdir = make_fake_phases(tmp_path)
    env = _pack_env(tmp_path, bdir)
    proc = sh("bash scripts/pack-offline-kit.sh " + str(target), env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    off = target / ".kit" / "offline"
    for f in ("kit-info.env", "SHA256SUMS", "images.lock", "apt/Packages", "apt/PACKAGES.lock"):
        assert (off / f).stat().st_size > 0, f
    info = (off / "kit-info.env").read_text()
    assert "6.12.25+rpt-rpi-2712" in info
    assert "KIT_NONFREE=" in info
    assert "fcitx5" in info          # non-free 扱いの部品が記録される
    log = fake_bin.log.read_text()
    assert "APT_CONFIG=" in log
    assert str(tmp_path / "aptsrc") not in log     # 隔離した設定を使い、/etc/apt を指さない
    assert "install --download-only" in log
    assert "--platform linux/arm64" in log         # docker save は arm64 だけ
    # 作った SHA256SUMS は、新機側の検査にそのまま通る
    ok = sh(f"{LIB}; offline_kit_verify_sums '{off}'")
    assert ok.returncode == 0, ok.stdout


def test_pack_fails_loudly_when_nothing_could_be_downloaded(tmp_path, fake_bin):
    if not (shutil.which("dpkg-deb") and shutil.which("apt-ftparchive")):
        pytest.skip("dpkg-deb / apt-ftparchive が無い環境")
    _fake_fetch_tools(fake_bin, tmp_path, deb_dir=_make_debs(tmp_path), fail_download=True)
    target = tmp_path / "presence-hub-kit"
    (target / ".kit").mkdir(parents=True)
    proc = sh("bash scripts/pack-offline-kit.sh " + str(target),
              _pack_env(tmp_path, make_fake_phases(tmp_path)))
    assert proc.returncode != 0
    assert "✅" not in proc.stdout
    assert not (target / ".kit" / "offline" / "kit-info.env").exists()    # 有効化の印を残さない


def test_pack_requires_an_existing_kit_directory(tmp_path):
    proc = sh(f"bash scripts/pack-offline-kit.sh {tmp_path}/none")
    assert proc.returncode == 1
    assert "キットが見つかりません" in proc.stderr
    assert sh("bash scripts/pack-offline-kit.sh").returncode == 2


def test_sd_mount_phase_is_in_the_offline_registry_and_its_packages_are_listed():
    reg = run_bash(f"{LIB}; offline_kit_registry", env=_env()).stdout.splitlines()
    assert "75-sd-mount.sh\tsd_mount_packages" in reg
    pkgs = run_bash(f"{LIB}; offline_kit_package_list scripts/bootstrap", env=_env()).stdout.split()
    for p in ("udisks2", "polkitd", "gvfs-daemons"):
        assert p in pkgs
