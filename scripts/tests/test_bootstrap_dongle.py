"""フェーズ30(ドングルドライバ)を検証する。

rtw_country_code=JP が無いと5GHzでAPに拒否され、rtw_power_mgnt=0 が無いと
4-way handshake を取りこぼして切断する。どちらも省略できない。
"""
import os

from scripts.tests.shellhelp import run_bash
from scripts.tests.test_bootstrap_ap import FULL_SITE_EXTRA, SITE
from scripts.tests.wifi_fakes import NORMAL, SWAPPED, clean_env, make_fake_net

SOURCE = "source scripts/bootstrap/30-dongle-driver.sh"


def test_modprobe_conf_has_both_mandatory_options():
    out = run_bash(f'{SOURCE}; dongle_render_modprobe_conf', env=dict(os.environ)).stdout
    assert "rtw_country_code=JP" in out
    assert "rtw_power_mgnt=0" in out


def test_already_working_when_interface_supports_ap(tmp_path, fake_bin):
    fake_bin("ip", 'exit 0')
    fake_bin("iw", 'echo "	Supported interface modes:"; echo "		 * AP"')
    proc = run_bash(f'{SOURCE}; IW_PHY_NAME=phy1 dongle_already_working wlan1',
                    env=dict(os.environ), check=False)
    assert proc.returncode == 0


def test_not_working_when_interface_missing(fake_bin):
    fake_bin("ip", 'exit 1')
    proc = run_bash(f'{SOURCE}; dongle_already_working wlan1',
                    env=dict(os.environ), check=False)
    assert proc.returncode != 0


def test_not_working_when_ap_mode_unsupported(fake_bin):
    fake_bin("ip", 'exit 0')
    fake_bin("iw", 'echo "	Supported interface modes:"; echo "		 * managed"')
    proc = run_bash(f'{SOURCE}; IW_PHY_NAME=phy1 dongle_already_working wlan1',
                    env=dict(os.environ), check=False)
    assert proc.returncode != 0


def test_patch_file_adds_the_elecom_usb_id():
    body = open("scripts/bootstrap/patches/8821au-add-elecom-056e-4010.patch",
                encoding="utf-8").read()
    assert "0x056E, 0x4010" in body
    assert "RTL8821" in body


def test_existing_src_dir_without_usb_id_still_gets_patched(tmp_path):
    # ディレクトリがあるだけでは適用済みではない。失敗後の残骸でも USB ID を足す。
    src = tmp_path / "8821au"
    usb = src / "os_dep" / "linux" / "usb_intf.c"
    usb.parent.mkdir(parents=True)
    context = [
        "\t{USB_DEVICE(0x056E, 0x4007), .driver_info = RTL8821}, /* ELECOM */",
        "\t{USB_DEVICE(0x056E, 0x400E), .driver_info = RTL8821}, /* ELECOM */",
        "\t{USB_DEVICE(0x056E, 0x400F), .driver_info = RTL8821}, /* ELECOM */",
        "\t{USB_DEVICE(0x0846, 0x9052), .driver_info = RTL8821}, /* Netgear */",
        "\t{USB_DEVICE(0x0E66, 0x0023), .driver_info = RTL8821}, /* HAWKING */",
        "\t{USB_DEVICE(0x2001, 0x3314), .driver_info = RTL8821}, /* D-Link */",
    ]
    # パッチ hunk は 205 行目から。git apply がオフセット拒否しないよう揃える。
    body = "\n".join([f"/* {i} */" for i in range(1, 205)] + context) + "\n"
    usb.write_text(body, encoding="utf-8")
    assert "0x4010" not in body
    env = dict(os.environ)
    env["DONGLE_SRC_DIR"] = str(src)
    run_bash(f"{SOURCE}; dongle_ensure_source", env=env)
    assert "0x056E, 0x4010" in usb.read_text(encoding="utf-8")


def _main_with(tmp_path, fake_bin, ifaces, site_ap_if):
    """30 の main を流す。無線は疑似 sysfs、AP 対応の判定は iw の偽物で見る。"""
    (tmp_path / "site.env").write_text(
        SITE.replace("AP_IF=wlan1", f"AP_IF={site_ap_if}") + FULL_SITE_EXTRA, encoding="utf-8")
    fake_bin("ip", "exit 0")
    fake_bin("iw", 'echo "	Supported interface modes:"; echo "		 * AP"')
    env = clean_env(make_fake_net(tmp_path / "sysfs", ifaces))
    env.update({"SITE_ENV_REPO_DIR": str(tmp_path), "IW_PHY_NAME": "phy1"})
    return run_bash(f"{SOURCE}; main", env=env, check=False)


def test_main_skips_when_the_dongle_is_found_by_driver_even_if_names_swapped(tmp_path, fake_bin):
    # 名前が入れ替わっても、内蔵ではなくドングルを見て「既に動作」と判断する。
    proc = _main_with(tmp_path, fake_bin, SWAPPED, "auto")
    assert proc.returncode == 0
    assert "wlan0(rtl8821au)" in proc.stdout
    assert "スキップ" in proc.stdout


def test_main_refuses_an_ap_if_that_is_the_builtin_wireless(tmp_path, fake_bin):
    # 内蔵(brcmfmac)は AP 対応だが、「既に動作」とみなしてスキップしてはいけない(沈黙の成功)。
    proc = _main_with(tmp_path, fake_bin, SWAPPED, "wlan1")
    assert proc.returncode != 0
    assert "スキップ" not in proc.stdout
    assert "内蔵" in proc.stderr


def test_main_without_a_dongle_goes_on_to_install_instead_of_skipping(tmp_path, fake_bin):
    only_builtin = {k: v for k, v in NORMAL.items() if k != "wlan1"}
    (tmp_path / "src").mkdir()
    (tmp_path / "site.env").write_text(
        SITE.replace("AP_IF=wlan1", "AP_IF=auto") + FULL_SITE_EXTRA, encoding="utf-8")
    fake_bin("lsusb", "exit 0")
    env = clean_env(make_fake_net(tmp_path / "sysfs", only_builtin))
    env.update({"SITE_ENV_REPO_DIR": str(tmp_path), "DONGLE_SRC_DIR": str(tmp_path / "nope")})
    # ソースが無く取得も失敗する → 導入段階で止まる(=スキップしていない)。
    env["DONGLE_REPO"] = str(tmp_path / "no-such-repo")
    env["DONGLE_KIT_SRC"] = str(tmp_path / "no-kit")
    proc = run_bash(f"{SOURCE}; main", env=env, check=False)
    assert "スキップ" not in proc.stdout
    assert "ドライバを入れます" in proc.stdout


# AP_IF 明示 + ドライバ未導入(2026-11-12 pc25578 の実機で堂々巡りになった) ----------------
def test_explicit_ap_if_whose_radio_does_not_exist_yet_is_rc2(tmp_path):
    only_builtin = {k: v for k, v in NORMAL.items() if k != "wlan1"}
    env = clean_env(make_fake_net(tmp_path / "sysfs", only_builtin))
    env["AP_IF"] = "wlan1"
    r = run_bash("source scripts/lib/wifi-role.sh; wifi_role_ap", env=env, check=False)
    assert r.returncode == 2
    assert r.stdout == ""
    assert "まだ見えません" in r.stderr


def test_explicit_ap_if_that_is_builtin_or_not_wireless_stays_rc1(tmp_path):
    env = clean_env(make_fake_net(tmp_path / "sysfs", SWAPPED))
    for name, word in (("wlan1", "内蔵"), ("eth0", "無線ではありません")):
        env["AP_IF"] = name
        r = run_bash("source scripts/lib/wifi-role.sh; wifi_role_ap", env=env, check=False)
        assert r.returncode == 1, name
        assert word in r.stderr


def test_main_with_explicit_ap_if_and_no_dongle_yet_goes_on_to_install(tmp_path, fake_bin):
    only_builtin = {k: v for k, v in NORMAL.items() if k != "wlan1"}
    (tmp_path / "site.env").write_text(
        SITE + FULL_SITE_EXTRA, encoding="utf-8")  # SITE は AP_IF=wlan1
    assert "AP_IF=wlan1" in (tmp_path / "site.env").read_text(encoding="utf-8")
    fake_bin("lsusb", "exit 0")
    env = clean_env(make_fake_net(tmp_path / "sysfs", only_builtin))
    env["SITE_ENV_REPO_DIR"] = str(tmp_path)
    # 実際のビルドと /etc への書き込みには進まない: ソース取得の段階を疑似の失敗に差し替える。
    snippet = f'{SOURCE}; dongle_ensure_source() {{ echo STUB-INSTALL; return 1; }}; main'
    proc = run_bash(snippet, env=env, check=False)
    assert "ドライバを入れます" in proc.stdout
    assert "STUB-INSTALL" in proc.stdout
    assert "スキップ" not in proc.stdout


def test_main_rewrites_modprobe_conf_after_install_driver_overwrites_it(tmp_path, fake_bin):
    """install-driver.sh は 8821au.conf を既定(国設定なし)で上書きする。導入後に書き直すこと。"""
    kit = tmp_path / "kit8821au"
    (kit / "os_dep" / "linux").mkdir(parents=True)
    (kit / "os_dep" / "linux" / "usb_intf.c").write_text(
        "{USB_DEVICE(0x056E, 0x4010), .driver_info = RTL8821},\n", encoding="utf-8")
    conf = tmp_path / "8821au.conf"
    # 疑似の install-driver: 本物と同じく、既定の内容で conf を上書きするだけ(ビルドしない)
    inst = kit / "install-driver.sh"
    inst.write_text(f'#!/bin/bash\necho "options 8821au rtw_led_ctrl=1" > "{conf}"\n',
                    encoding="utf-8")
    inst.chmod(0o755)
    only_builtin = {k: v for k, v in NORMAL.items() if k != "wlan1"}
    (tmp_path / "site.env").write_text(SITE + FULL_SITE_EXTRA, encoding="utf-8")
    for tool in ("lsusb", "modprobe", "sleep"):
        fake_bin(tool, "exit 0")
    env = clean_env(make_fake_net(tmp_path / "sysfs", only_builtin))
    env.update({
        "SITE_ENV_REPO_DIR": str(tmp_path), "DONGLE_KIT_SRC": str(kit),
        "DONGLE_SRC_DIR": str(tmp_path / "src"), "DONGLE_MODPROBE_CONF": str(conf),
    })
    # 導入後の検証(実機のドライバ・無線が要る)は疑似に差し替える。見るのは conf の中身だけ。
    run_bash(f"{SOURCE}; dongle_verify() {{ return 1; }}; main", env=env, check=False)
    body = conf.read_text(encoding="utf-8")
    assert "rtw_country_code=JP" in body
    assert "rtw_power_mgnt=0" in body
