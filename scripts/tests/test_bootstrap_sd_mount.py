"""フェーズ75(子SDの rootfs 自動マウント)を検証する。

実機の udev・/etc には触らない。規則は「文字列照合」で、フェーズは
疑似の runner / 疑似ディレクトリで確かめる。
"""
import os
import re

from scripts.tests.shellhelp import REPO_ROOT, run_bash

SOURCE = "source scripts/bootstrap/75-sd-mount.sh"
RULE = REPO_ROOT / "scripts" / "bootstrap" / "udev" / "65-presence-sd-automount.rules"
EXT4_RULE = "64-ext4.rules"  # Debian(e2fsprogs)。UDISKS_AUTO=0 を付ける側


# ---- 規則の文字列照合 ---------------------------------------------------

def _rule_lines():
    return [ln.strip() for ln in RULE.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")]


def _parse(line):
    """`KEY=="a|b"` / `ENV{K}=="a|b"` / `ENV{K}="v"` を (照合, 代入) に分ける。"""
    matches, assigns = [], []
    for m in re.finditer(r'(SUBSYSTEM|ENV\{(\w+)\})(==|=)"([^"]*)"', line):
        key = m.group(2) or m.group(1)
        (matches if m.group(3) == "==" else assigns).append((key, m.group(4)))
    return matches, assigns


def apply_rule(props):
    """udev の照合を真似て、規則が当たったときの UDISKS_AUTO を返す(当たらなければ元のまま)。"""
    props = dict(props)
    for line in _rule_lines():
        matches, assigns = _parse(line)
        ok = all(props.get(k, "") in v.split("|") for k, v in matches)
        if ok:
            props.update(dict(assigns))
    return props.get("UDISKS_AUTO")


def _after_64_ext4(props):
    """64-ext4.rules が先に UDISKS_AUTO=0 を付けた状態から、65 を適用する。"""
    p = dict(props)
    if p.get("ID_FS_TYPE") in ("ext2", "ext3", "ext4", "ext4dev", "jbd"):
        p["UDISKS_AUTO"] = "0"
    return apply_rule(p)


# 実機(2026-11-04)の udevadm info の値から必要な行だけを抜いたもの。
USB_EXT4 = {"SUBSYSTEM": "block", "DEVNAME": "/dev/sda2", "ID_BUS": "usb",
            "ID_USB_DRIVER": "usb-storage", "ID_FS_TYPE": "ext4"}
USB_FAT = {"SUBSYSTEM": "block", "DEVNAME": "/dev/sda1", "ID_BUS": "usb",
           "ID_FS_TYPE": "vfat"}
INTERNAL_EXT4 = {"SUBSYSTEM": "block", "DEVNAME": "/dev/mmcblk0p2", "ID_FS_TYPE": "ext4"}
INTERNAL_FAT = {"SUBSYSTEM": "block", "DEVNAME": "/dev/mmcblk0p1", "ID_FS_TYPE": "vfat"}


def test_usb_ext4_is_allowed_after_64_ext4_blocked_it():
    assert _after_64_ext4(USB_EXT4) == "1"


def test_ext2_and_ext3_on_usb_are_allowed_too():
    for fs in ("ext2", "ext3"):
        assert _after_64_ext4({**USB_EXT4, "ID_FS_TYPE": fs}) == "1"


def test_internal_mmcblk_ext4_stays_blocked():
    assert _after_64_ext4(INTERNAL_EXT4) == "0"


def test_usb_fat_is_not_touched():
    assert apply_rule(USB_FAT) is None
    assert apply_rule({**USB_FAT, "UDISKS_AUTO": "0"}) == "0"


def test_internal_fat_is_not_touched():
    assert apply_rule(INTERNAL_FAT) is None


def test_non_usb_buses_are_not_touched():
    for bus in ("ata", "scsi", "nvme", ""):
        props = {**USB_EXT4, "ID_BUS": bus}
        if not bus:
            props.pop("ID_BUS")
        assert _after_64_ext4(props) == "0", bus


def test_non_block_subsystem_is_not_touched():
    assert _after_64_ext4({**USB_EXT4, "SUBSYSTEM": "usb"}) == "0"


def test_other_filesystems_on_usb_are_not_touched():
    for fs in ("ntfs", "exfat", "btrfs", "xfs", "ext5"):
        assert apply_rule({**USB_EXT4, "ID_FS_TYPE": fs}) is None, fs


def test_rule_is_evaluated_after_the_distro_ext4_rule():
    assert RULE.name > EXT4_RULE  # 65 > 64: udev はファイル名順に評価する
    assert RULE.name == "65-presence-sd-automount.rules"


def test_rule_is_a_single_line_and_only_sets_udisks_auto():
    lines = _rule_lines()
    assert len(lines) == 1
    _, assigns = _parse(lines[0])
    assert assigns == [("UDISKS_AUTO", "1")]


# ---- フェーズ ----------------------------------------------------------

def _env(tmp_path, **extra):
    rules = tmp_path / "rules.d"
    return {**os.environ, "UDEV_RULES_DIR": str(rules), **extra}, rules


def _recording_runner(tmp_path):
    """sd_mount_run を差し替え、実行せず記録だけする。"""
    log = tmp_path / "runner.log"
    log.touch()
    # 実ファイル配置(install/rm)は疑似ディレクトリ向けなので実行し、udevadm/apt-get は記録のみ。
    fn = (f'sd_mount_run() {{ echo "+ $*"; printf "%s\\n" "$*" >> "{log}"; '
          f'case "$1" in install|rm) "$@";; esac; }}')
    return fn, log


def test_packages_are_exactly_the_three_named():
    out = run_bash(f"{SOURCE}; sd_mount_packages", env=dict(os.environ)).stdout.split()
    assert out == ["udisks2", "polkitd", "gvfs-daemons"]


def test_install_places_exactly_one_file_and_reloads(tmp_path):
    env, rules = _env(tmp_path)
    fn, log = _recording_runner(tmp_path)
    run_bash(f"{SOURCE}; {fn}; sd_mount_install_rule", env=env)
    assert [p.name for p in rules.iterdir()] == ["65-presence-sd-automount.rules"]
    assert (rules / "65-presence-sd-automount.rules").read_bytes() == RULE.read_bytes()
    calls = log.read_text(encoding="utf-8").splitlines()
    assert any(c.startswith("install ") for c in calls)
    assert "udevadm control --reload" in calls
    trig = [c for c in calls if c.startswith("udevadm trigger")]
    assert len(trig) == 1
    assert "ID_BUS=usb" in trig[0]  # 内蔵SDには trigger しない


def test_install_is_idempotent(tmp_path):
    env, rules = _env(tmp_path)
    fn, log = _recording_runner(tmp_path)
    run_bash(f"{SOURCE}; {fn}; sd_mount_install_rule", env=env)
    first = log.read_text(encoding="utf-8")
    out = run_bash(f"{SOURCE}; {fn}; sd_mount_install_rule", env=env).stdout
    assert log.read_text(encoding="utf-8") == first  # 2回目は何も実行しない
    assert "配置済み" in out
    assert len(list(rules.iterdir())) == 1


def test_changed_rule_is_replaced_and_reloaded(tmp_path):
    env, rules = _env(tmp_path)
    fn, log = _recording_runner(tmp_path)
    rules.mkdir()
    (rules / "65-presence-sd-automount.rules").write_text("# old\n", encoding="utf-8")
    run_bash(f"{SOURCE}; {fn}; sd_mount_install_rule", env=env)
    assert (rules / "65-presence-sd-automount.rules").read_bytes() == RULE.read_bytes()
    assert "udevadm control --reload" in log.read_text(encoding="utf-8")


def test_uninstall_removes_the_one_file_and_restores_state(tmp_path):
    env, rules = _env(tmp_path)
    fn, log = _recording_runner(tmp_path)
    run_bash(f"{SOURCE}; {fn}; sd_mount_install_rule", env=env)
    log.write_text("", encoding="utf-8")
    run_bash(f"{SOURCE}; {fn}; sd_mount_uninstall_rule", env=env)
    assert list(rules.iterdir()) == []
    assert "udevadm control --reload" in log.read_text(encoding="utf-8")
    # 置かれていなければ何もしない
    log.write_text("", encoding="utf-8")
    out = run_bash(f"{SOURCE}; {fn}; sd_mount_uninstall_rule", env=env).stdout
    assert log.read_text(encoding="utf-8") == ""
    assert "元の状態" in out


def test_only_missing_packages_are_installed(tmp_path, fake_bin):
    fake_bin("dpkg-query",
             '[ "${@: -1}" = udisks2 ] && { printf "install ok installed"; exit 0; }; exit 1')
    fn, log = _recording_runner(tmp_path)
    run_bash(f"{SOURCE}; {fn}; sd_mount_install_packages", env=dict(os.environ))
    assert log.read_text(encoding="utf-8").splitlines() == [
        "apt-get install -y polkitd gvfs-daemons"]


def test_nothing_is_installed_when_all_present(tmp_path, fake_bin):
    fake_bin("dpkg-query", 'printf "install ok installed"')
    fn, log = _recording_runner(tmp_path)
    run_bash(f"{SOURCE}; {fn}; sd_mount_install_packages", env=dict(os.environ))
    assert log.read_text(encoding="utf-8") == ""


def test_main_requires_root(fake_bin):
    fake_bin("id", "echo 1000")
    proc = run_bash("bash scripts/bootstrap/75-sd-mount.sh", env=dict(os.environ), check=False)
    assert proc.returncode != 0
    assert "root" in proc.stderr


def test_commands_are_shown_before_running(tmp_path):
    env, _ = _env(tmp_path)
    out = run_bash(
        f'{SOURCE}; udevadm() {{ :; }}; sd_mount_install_rule', env=env).stdout
    assert "+ install -D -m 644" in out
    assert "+ udevadm control --reload" in out


def test_phase_is_listed_by_dispatch():
    out = run_bash("source scripts/bootstrap-hub.sh; "
                   "bootstrap_discover_phases scripts/bootstrap", env=dict(os.environ)).stdout
    names = [os.path.basename(p) for p in out.split()]
    assert "75-sd-mount.sh" in names
    assert names == sorted(names)


def test_no_sudo_in_phase():
    body = (REPO_ROOT / "scripts" / "bootstrap" / "75-sd-mount.sh").read_text(encoding="utf-8")
    assert not re.search(r"^\s*[^#\n]*\bsudo\b", body.replace("(sudo)", ""), re.M)
