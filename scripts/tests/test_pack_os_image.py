"""pack-hub-usb.sh の PACK_OS_IMAGE(USB の os-image/ に初期化の道具を置く)の検証。"""
import hashlib
import os
import shutil

from scripts.tests.shellhelp import REPO_ROOT as REPO
from scripts.tests.shellhelp import run_bash

SOURCE = "source scripts/pack-hub-usb.sh"


def _run(img, usb):
    script = f'{SOURCE}; pack_place_os_image "{img}" "{usb}"'
    return run_bash(script, env=dict(os.environ), check=False)


def test_places_image_sha_script_and_usage_next_to_the_kit_and_verifies(tmp_path):
    img = tmp_path / "raspios.img.xz"
    img.write_bytes(b"dummy image" * 100)
    usb = tmp_path / "usb"
    usb.mkdir()
    proc = _run(img, usb)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    d = usb / "os-image"
    assert (d / "raspios.img.xz").read_bytes() == img.read_bytes()
    digest = hashlib.sha256(img.read_bytes()).hexdigest()
    assert (d / "raspios.img.xz.sha256").read_text() == f"{digest}  raspios.img.xz\n"
    assert (d / "init-sd-card.sh").read_text().startswith("#!/usr/bin/env bash")
    assert "中身が全部消えます" in (d / "使い方.txt").read_text() or "すべて消えます" in (
        d / "使い方.txt").read_text()
    assert "チェックサム一致" in proc.stdout


def test_refuses_a_source_that_does_not_match_its_own_sha256(tmp_path):
    img = tmp_path / "raspios.img.xz"
    img.write_bytes(b"dummy")
    (tmp_path / "raspios.img.xz.sha256").write_text("0" * 64 + "  raspios.img.xz\n")
    usb = tmp_path / "usb"
    usb.mkdir()
    proc = _run(img, usb)
    assert proc.returncode != 0
    assert not (usb / "os-image").exists()


def test_refuses_missing_or_wrong_kind_of_file(tmp_path):
    usb = tmp_path / "usb"
    usb.mkdir()
    assert _run(tmp_path / "none.img.xz", usb).returncode != 0
    other = tmp_path / "x.zip"
    other.write_bytes(b"x")
    assert _run(other, usb).returncode != 0


def test_readme_points_to_the_os_image_usage_on_its_first_lines(tmp_path):
    out = tmp_path / "README.txt"
    run_bash(f'{SOURCE}; pack_write_readme "{out}"', env=dict(os.environ))
    assert "os-image/ の使い方.txt" in "\n".join(out.read_text().splitlines()[:8])


def _env(**extra):
    e = dict(os.environ)
    e.update({k: str(v) for k, v in extra.items()})
    return e


def _place(img, usb, **extra):
    script = f'{SOURCE}; pack_place_os_image "{img}" "{usb}"'
    return run_bash(script, env=_env(**extra), check=False)


def _big_image(tmp_path, mb=3):
    img = tmp_path / "raspios.img.xz"
    img.write_bytes(os.urandom(mb * 1024 * 1024 + 123))
    usb = tmp_path / "usb"
    usb.mkdir()
    return img, usb


def test_image_is_copied_in_chunks_with_a_sync_per_chunk_and_verified(tmp_path, fake_bin):
    img, usb = _big_image(tmp_path)                      # 3MB+α → 1MB の塊で 4 回
    fake_bin("sync", 'echo sync >> "$FAKE_LOG"')
    proc = _place(img, usb, BWLIMIT_KBPS=0, PACK_COPY_CHUNK_MB=1)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (usb / "os-image" / "raspios.img.xz").read_bytes() == img.read_bytes()
    assert fake_bin.log.read_text().count("sync") >= 4
    assert "チェックサム一致" in proc.stdout


def test_a_failed_chunk_stops_and_never_reports_success(tmp_path, fake_bin):
    img, usb = _big_image(tmp_path)
    real_dd = shutil.which("dd")
    counter = tmp_path / "n"
    fake_bin("dd",
             f'n=$(cat "{counter}" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "{counter}"; '
             f'[ "$n" -lt 3 ] || {{ echo "dd: I/O error" >&2; exit 1; }}; '
             f'exec {real_dd} "$@"')
    proc = _place(img, usb, BWLIMIT_KBPS=0, PACK_COPY_CHUNK_MB=1)
    assert proc.returncode != 0
    assert "コピーに失敗しました" in proc.stderr
    assert "✅" not in proc.stdout
    assert counter.read_text().strip() == "3"             # 3 回目で止まり、4 回目はやっていない
    assert not (usb / "os-image" / "init-sd-card.sh").exists()


def test_a_corrupted_copy_is_caught_by_the_readback(tmp_path, fake_bin):
    img, usb = _big_image(tmp_path, mb=1)
    # コピーは成功するが USB の中身が化けることを再現する(書いた後の sync で壊す)
    target = usb / "os-image" / "raspios.img.xz"
    fake_bin("sync", f'[ -f "{target}" ] && printf Z | '
                     f'dd of="{target}" bs=1 seek=5 conv=notrunc status=none; true')
    proc = _place(img, usb, BWLIMIT_KBPS=0, PACK_COPY_CHUNK_MB=1)
    assert proc.returncode != 0
    assert "一致しません" in proc.stderr
    assert "✅" not in proc.stdout


def test_default_speed_limit_is_4mb_per_second_and_slows_the_copy(tmp_path):
    img = tmp_path / "raspios.img.xz"
    img.write_bytes(b"x" * (2 * 1024 * 1024))
    usb = tmp_path / "usb"
    usb.mkdir()
    import time
    t0 = time.monotonic()
    proc = _place(img, usb, PACK_COPY_CHUNK_MB=1)       # 未指定 = 4096KB/秒 → 1MB に 0.25 秒
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert time.monotonic() - t0 >= 0.45
    assert "4096KB/秒" in proc.stdout


def test_bad_limit_value_is_rejected(tmp_path):
    img, usb = _big_image(tmp_path, mb=1)
    assert _place(img, usb, BWLIMIT_KBPS="fast").returncode != 0


def test_an_older_image_left_in_os_image_is_removed_so_it_cannot_be_picked(tmp_path):
    img, usb = _big_image(tmp_path, mb=1)
    old = usb / "os-image"
    old.mkdir()
    (old / "old.img.xz").write_bytes(b"old")
    (old / "old.img.xz.sha256").write_text("x  old.img.xz\n")
    proc = _place(img, usb, BWLIMIT_KBPS=0)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert sorted(p.name for p in old.glob("*.img.xz")) == ["raspios.img.xz"]
    assert not (old / "old.img.xz.sha256").exists()


def test_usage_text_has_the_five_step_summary_and_the_readme_too(tmp_path):
    usage = (REPO / "scripts" / "os-image-usage.txt").read_text()
    out = tmp_path / "README.txt"
    run_bash(f'{SOURCE}; pack_write_readme "{out}"', env=dict(os.environ))
    for text in (usage, out.read_text()):
        for needle in ("SD カードを挿す", "init-sd-card.sh", "sudo", "質問に答える",
                       "新しいラズパイに挿す", "このUSBからコピー"):
            assert needle in text, needle
