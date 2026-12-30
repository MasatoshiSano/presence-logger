"""pack-offline-kit.sh の再利用(PACK_OFFLINE_REUSE)の検証。

ネット・root・実 apt・実 docker は使わない。取得に使う外部コマンド
(apt-get / apt-cache / docker save)は fake_bin の偽物にして、
「再利用のときは呼ばれない」ことを呼び出し記録で確かめる。
"""
import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.tests.shellhelp import REPO_ROOT
from scripts.tests.test_offline_kit import (
    IMAGES,
    PACKAGES,
    _env,
    _fake_fetch_tools,
    _make_debs,
    _pack_env,
    _write,
    fake_system,
    make_fake_phases,
    make_kit,
    sh,
    write_sums,
)

LAYERS = "sha256:aaa,sha256:bbb"
FP = hashlib.sha256(LAYERS.encode()).hexdigest()


def _fake_docker(fake_bin, layers=LAYERS):
    """docker: inspect はレイヤ列を返し、save は tar を書く。呼び出しは記録する。"""
    fake_bin("docker", 'echo "docker $*" >> "$FAKE_LOG"\n'
                       f'case "$*" in *inspect*) echo "{layers}";; esac\n'
                       'if [ "$1" = save ]; then while [ "$1" != -o ]; do shift; done; '
                       'echo fake-tar > "$2"; fi')


def _fake_network_tools(fake_bin):
    """取得系を全部『呼ばれたら記録して失敗』の偽物にする。"""
    for name in ("apt-cache", "apt-get"):
        fake_bin(name, f'echo "NETWORK {name} $*" >> "$FAKE_LOG"; exit 1')


def make_old_kit(tmp_path, *, packages=PACKAGES, kit_format="1", list_file=True,
                 commit="f405b01") -> Path:
    """再利用元(既存の presence-hub-kit)。戻り値は presence-hub-kit のフォルダ。"""
    top = tmp_path / "old" / "presence-hub-kit"
    top.mkdir(parents=True)
    root = make_kit(top, packages=packages)
    off = root / "offline"
    _write(off / "kit-info.env",
           f'KIT_FORMAT={kit_format}\nKIT_CREATED="2026-11-04 14:47:05+0900"\n'
           f'KIT_COMMIT="{commit}"\n'
           'KIT_PARENT_KERNEL="6.18.29+rpt-rpi-2712"\nKIT_DEB_COUNT=99\n'
           'KIT_HEADERS="6.12.25+rpt-rpi-2712 6.18.29+rpt-rpi-2712"\nKIT_NONFREE=""\n'
           'KIT_APT_DATES="Date: Sat, 12 Sep 2026 07:55:41 UTC;"\n')
    _write(off / "images.lock", "".join(f"{t}\t{FP}\t{n}\n" for t, n in IMAGES))
    if list_file:
        _write(off / "PACKAGE_LIST", "\n".join(packages) + "\n")
    write_sums(root)
    return top


def make_target(tmp_path, *, with_images=False) -> Path:
    top = tmp_path / "new" / "presence-hub-kit"
    (top / ".kit").mkdir(parents=True)
    if with_images:
        for _tag, name in IMAGES:
            _write(top / ".kit" / "docker-images" / name, f"new tar {name}")
    return top


def run_pack(tmp_path, target, reuse, bdir, **extra):
    env = _pack_env(tmp_path, bdir)
    env.pop("PACK_OFFLINE_SAVE_IMAGES", None)
    env.update(PACK_OFFLINE_REUSE=str(reuse), **{k: str(v) for k, v in extra.items()})
    return sh(f"bash scripts/pack-offline-kit.sh {target}", env)


def _head() -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(REPO_ROOT), "rev-parse", "--short", "HEAD"],  # noqa: S607
        capture_output=True, text=True, check=True).stdout.strip()


def test_same_list_reuses_without_touching_the_network(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    _fake_network_tools(fake_bin)
    _fake_docker(fake_bin)
    old = make_old_kit(tmp_path)
    target = make_target(tmp_path)
    proc = run_pack(tmp_path, target, old, make_fake_phases(tmp_path))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    log = fake_bin.log.read_text()
    assert "NETWORK" not in log                    # apt-get / apt-cache は呼ばれない
    assert "install --download-only" not in log
    assert "docker save" not in log
    off = target / ".kit" / "offline"
    assert len(list((off / "apt").glob("*.deb"))) == len(PACKAGES)
    for _tag, name in IMAGES:                      # 既存の tar が移っている
        assert (target / ".kit" / "docker-images" / name).read_text() == f"tar {name}"
    assert (off / "PACKAGE_LIST").read_text().split() == sorted(PACKAGES)
    ok = sh(f"source scripts/lib/offline-kit.sh; offline_kit_verify_sums '{off}'")
    assert ok.returncode == 0, ok.stdout            # 新しい SHA256SUMS は新機側の検査に通る


def test_kit_info_records_the_reuse_and_updates_the_commit(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    _fake_network_tools(fake_bin)
    _fake_docker(fake_bin)
    old = make_old_kit(tmp_path)
    target = make_target(tmp_path)
    assert run_pack(tmp_path, target, old, make_fake_phases(tmp_path)).returncode == 0
    info = (target / ".kit" / "offline" / "kit-info.env").read_text()
    assert f'KIT_COMMIT="{_head()}"' in info          # 今回のコミットへ更新
    assert f'KIT_REUSED_FROM="{old}"' in info
    assert 'KIT_ORIGINAL_CREATED="2026-11-04 14:47:05+0900"' in info
    assert 'KIT_ORIGINAL_COMMIT="f405b01"' in info
    assert 'KIT_CREATED="2026-11-04' not in info      # 作成日時は今回のもの
    assert "KIT_FORMAT=1" in info
    # ヘッダ一覧は引き継ぐ
    assert 'KIT_HEADERS="6.12.25+rpt-rpi-2712 6.18.29+rpt-rpi-2712"' in info
    assert 'KIT_REUSE_DIFF="なし"' in info


def test_changed_package_list_stops_with_reasons_and_never_goes_online(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    _fake_network_tools(fake_bin)
    _fake_docker(fake_bin)
    old = make_old_kit(tmp_path, packages=("docker.io", "fcitx5", "git", "iw", "usbutils"))
    target = make_target(tmp_path)
    proc = run_pack(tmp_path, target, old, make_fake_phases(tmp_path))
    assert proc.returncode != 0
    assert "再利用できません" in proc.stderr
    assert "fonts-noto-cjk" in proc.stderr             # 足りないパッケージ名を出す
    assert "PRESENCE_ALLOW_NETWORK=1" in proc.stderr
    assert "✅" not in proc.stdout
    assert "NETWORK" not in fake_bin.log.read_text()
    assert not (target / ".kit" / "offline" / "kit-info.env").exists()


def test_a_package_that_is_no_longer_needed_also_stops(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    _fake_network_tools(fake_bin)
    _fake_docker(fake_bin)
    old = make_old_kit(tmp_path, packages=(*PACKAGES, "extra-tool"))
    proc = run_pack(tmp_path, make_target(tmp_path), old, make_fake_phases(tmp_path))
    assert proc.returncode != 0
    assert "extra-tool" in proc.stderr


def test_broken_sha256sums_stops(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    _fake_network_tools(fake_bin)
    _fake_docker(fake_bin)
    old = make_old_kit(tmp_path)
    (old / ".kit" / "offline" / "apt" / "git_1_arm64.deb").write_text("tampered")
    target = make_target(tmp_path)
    proc = run_pack(tmp_path, target, old, make_fake_phases(tmp_path))
    assert proc.returncode != 0
    assert "中身が壊れています" in proc.stderr
    assert "git_1_arm64.deb" in proc.stderr
    assert "NETWORK" not in fake_bin.log.read_text()
    assert not (target / ".kit" / "offline" / "kit-info.env").exists()


def test_missing_sha256sums_stops(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    _fake_network_tools(fake_bin)
    old = make_old_kit(tmp_path)
    (old / ".kit" / "offline" / "SHA256SUMS").unlink()
    proc = run_pack(tmp_path, make_target(tmp_path), old, make_fake_phases(tmp_path))
    assert proc.returncode != 0
    assert "SHA256SUMS" in proc.stderr


def test_different_kit_format_stops(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    _fake_network_tools(fake_bin)
    old = make_old_kit(tmp_path, kit_format="2")
    proc = run_pack(tmp_path, make_target(tmp_path), old, make_fake_phases(tmp_path))
    assert proc.returncode != 0
    assert "KIT_FORMAT" in proc.stderr
    assert "NETWORK" not in fake_bin.log.read_text()


def test_missing_source_stops(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    _fake_network_tools(fake_bin)
    proc = run_pack(tmp_path, make_target(tmp_path), tmp_path / "nowhere",
                    make_fake_phases(tmp_path))
    assert proc.returncode != 0
    assert ".kit/offline" in proc.stderr
    assert "NETWORK" not in fake_bin.log.read_text()


def test_allow_network_lets_a_failed_reuse_fall_back_to_fetching(tmp_path, fake_bin):
    if not (shutil.which("dpkg-deb") and shutil.which("apt-ftparchive")):
        pytest.skip("dpkg-deb / apt-ftparchive が無い環境")
    fake_system(fake_bin, tmp_path)
    _fake_fetch_tools(fake_bin, tmp_path, deb_dir=_make_debs(tmp_path))
    old = make_old_kit(tmp_path, kit_format="2")          # 再利用できない
    target = make_target(tmp_path)
    proc = run_pack(tmp_path, target, old, make_fake_phases(tmp_path),
                    PRESENCE_ALLOW_NETWORK="1", PACK_OFFLINE_SAVE_IMAGES="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "再利用せずネットで取り直します" in proc.stderr
    assert "install --download-only" in fake_bin.log.read_text()
    info = (target / ".kit" / "offline" / "kit-info.env").read_text()
    assert "KIT_REUSED_FROM" not in info                 # 取り直したキットに再利用の印は付けない
    assert (target / ".kit" / "offline" / "PACKAGE_LIST").is_file()


def test_without_reuse_a_fetch_still_happens_and_records_the_list(tmp_path, fake_bin):
    if not (shutil.which("dpkg-deb") and shutil.which("apt-ftparchive")):
        pytest.skip("dpkg-deb / apt-ftparchive が無い環境")
    fake_system(fake_bin, tmp_path)
    _fake_fetch_tools(fake_bin, tmp_path, deb_dir=_make_debs(tmp_path))
    target = make_target(tmp_path)
    proc = sh(f"bash scripts/pack-offline-kit.sh {target}",
              _pack_env(tmp_path, make_fake_phases(tmp_path)))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "install --download-only" in fake_bin.log.read_text()
    listed = (target / ".kit" / "offline" / "PACKAGE_LIST").read_text().split()
    assert listed == sorted(PACKAGES)


def test_images_lock_difference_is_recorded_when_this_build_has_its_own_tars(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    _fake_network_tools(fake_bin)
    _fake_docker(fake_bin, layers="sha256:ccc,sha256:ddd")   # 今のイメージは既存キットと別物
    old = make_old_kit(tmp_path)
    target = make_target(tmp_path, with_images=True)         # pack-hub-usb.sh が今回作った tar
    proc = run_pack(tmp_path, target, old, make_fake_phases(tmp_path))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    off = target / ".kit" / "offline"
    assert 'KIT_REUSE_DIFF="images.lock"' in (off / "kit-info.env").read_text()
    new_fp = hashlib.sha256(b"sha256:ccc,sha256:ddd").hexdigest()
    assert new_fp in (off / "images.lock").read_text()       # 今回の docker の識別子で書き直す
    for _tag, name in IMAGES:                                # 今回の tar を残す(既存で上書きしない)
        assert (target / ".kit" / "docker-images" / name).read_text() == f"new tar {name}"


def test_copied_tars_must_match_the_local_docker_images(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    _fake_network_tools(fake_bin)
    _fake_docker(fake_bin, layers="sha256:ccc,sha256:ddd")
    old = make_old_kit(tmp_path)
    target = make_target(tmp_path)           # tar が無い → 既存を移すが、識別子が合わない
    proc = run_pack(tmp_path, target, old, make_fake_phases(tmp_path))
    assert proc.returncode != 0
    assert "識別子" in proc.stderr
    assert not (target / ".kit" / "offline" / "kit-info.env").exists()


def test_old_kit_without_package_list_is_compared_via_its_recorded_commit(tmp_path, fake_bin):
    """PACKAGE_LIST が無い古いキットは、KIT_COMMIT の bootstrap から一覧を作り直して比べる。"""
    fake_system(fake_bin, tmp_path)
    _fake_network_tools(fake_bin)
    _fake_docker(fake_bin)
    real_bdir = REPO_ROOT / "scripts" / "bootstrap"
    real = sh(f"source scripts/lib/offline-kit.sh; offline_kit_package_list '{real_bdir}'",
              _env()).stdout.split()
    old = make_old_kit(tmp_path, packages=tuple(real), list_file=False, commit=_head())
    proc = sh(f"bash scripts/pack-offline-kit.sh {make_target(tmp_path)}",
              _env(PACK_OFFLINE_REUSE=old))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "NETWORK" not in fake_bin.log.read_text()


def test_old_kit_without_list_and_unknown_commit_stops(tmp_path, fake_bin):
    fake_system(fake_bin, tmp_path)
    _fake_network_tools(fake_bin)
    old = make_old_kit(tmp_path, list_file=False, commit="deadbee")
    proc = run_pack(tmp_path, make_target(tmp_path), old, make_fake_phases(tmp_path))
    assert proc.returncode != 0
    assert "比べられません" in proc.stderr
