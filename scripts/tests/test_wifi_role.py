"""Wi-Fi の役割をドライバで決める lib(scripts/lib/wifi-role.sh)と、それを使うデスクトップのボタン。

2026-10-19 の再起動で wlan0/wlan1 が入れ替わり、MAC 未許可のドングルで工場APへ繋ごうとして
拒否された。名前でなくドライバ(内蔵=brcmfmac)で決めることを、疑似 sysfs と偽 nmcli で確かめる。
実機の sysfs / nmcli / site.env には触れない。
"""
import re

import pytest

from scripts.tests.shellhelp import REPO_ROOT, run_bash
from scripts.tests.wifi_fakes import (
    BUILTIN_MAC,
    DONGLE_MAC,
    NORMAL,
    SWAPPED,
    clean_env,
    make_fake_net,
)

SOURCE = "source scripts/lib/wifi-role.sh"

# 偽 nmcli: 呼ばれた引数を FAKE_LOG へ記録し、読み取り(-g)だけに答える。
#   FAKE_BINDING   : AP の connection.interface-name(FAKE_NOPROFILE があればプロファイル無し)
#   FAKE_ACTIVE_DEV: AP が動いている装置(GENERAL.DEVICES。空なら停止中)
FAKE_NMCLI = r"""
printf 'nmcli %s\n' "$*" >> "$FAKE_LOG"
case "$*" in
  *"-g connection.interface-name connection show"*)
      [ -n "${FAKE_NOPROFILE:-}" ] && exit 10
      echo "${FAKE_BINDING-}" ;;
  *"-g GENERAL.DEVICES connection show"*) echo "${FAKE_ACTIVE_DEV-}" ;;
  *"-g GENERAL.CONNECTION device show"*) echo "${FAKE_DEV_CONN-}" ;;
esac
exit 0
"""

# 状態を変える nmcli 呼び出し(dry-run や読み取りだけの経路では1件も出てはいけない)
MUTATING = re.compile(
    r"nmcli .*\b(modify|up|down|add|delete|connect|disconnect)\b"
)


def call(snippet: str, net, **extra: str):
    env = clean_env(net)
    env.update(extra)
    return run_bash(f"{SOURCE}; {snippet}", env=env, check=False)


@pytest.fixture
def net_normal(tmp_path):
    return make_fake_net(tmp_path / "net", NORMAL)


@pytest.fixture
def net_swapped(tmp_path):
    return make_fake_net(tmp_path / "net", SWAPPED)


# (a) 通常名 -------------------------------------------------------------------
def test_normal_names(net_normal):
    f = call("wifi_role_factory", net_normal)
    a = call("wifi_role_ap", net_normal)
    assert (f.returncode, f.stdout) == (0, "wlan0\n")
    assert (a.returncode, a.stdout) == (0, "wlan1\n")


# (b) 名前入れ替わり ---------------------------------------------------------------
def test_swapped_names(net_swapped):
    f = call("wifi_role_factory", net_swapped)
    a = call("wifi_role_ap", net_swapped)
    assert (f.returncode, f.stdout) == (0, "wlan1\n")
    assert (a.returncode, a.stdout) == (0, "wlan0\n")


# (c) 内蔵なし → エラー(wlan0 へ落とさない) -------------------------------------------
def test_no_builtin_is_an_error(tmp_path):
    net = make_fake_net(tmp_path / "net", {"wlan0": ("rtl8821au", True, DONGLE_MAC)})
    r = call("wifi_role_factory", net)
    assert r.returncode != 0
    assert r.stdout == ""  # wlan0 を結果として出さない
    assert "brcmfmac" in r.stderr
    assert "見つかりません" in r.stderr
    assert "wlan0(rtl8821au)" in r.stderr


def test_no_wireless_at_all(tmp_path):
    net = make_fake_net(tmp_path / "net", {"eth0": ("macb", False, "d8:3a:dd:00:00:01")})
    f = call("wifi_role_factory", net)
    a = call("wifi_role_ap", net)
    assert f.returncode == 1
    assert f.stdout == ""
    assert "無線がありません" in f.stderr
    assert a.returncode == 2
    assert a.stdout == ""  # 2 = ドングルがまだ無い


def test_two_builtin_is_ambiguous(tmp_path):
    net = make_fake_net(tmp_path / "net", {
        "wlan0": ("brcmfmac", True, BUILTIN_MAC), "wlan2": ("brcmfmac", True, "aa:aa:aa:aa:aa:aa"),
    })
    r = call("wifi_role_factory", net)
    assert r.returncode == 1
    assert r.stdout == ""
    assert "wlan0" in r.stderr
    assert "wlan2" in r.stderr
    assert "FACTORY_IF" in r.stderr


# (d) FACTORY_IF 明示 ------------------------------------------------------------
def test_factory_if_explicit(net_swapped):
    r = call("wifi_role_factory", net_swapped, FACTORY_IF="wlan1")
    assert (r.returncode, r.stdout, r.stderr) == (0, "wlan1\n", "")


def test_factory_if_explicit_non_builtin_warns_but_passes(net_swapped):
    r = call("wifi_role_factory", net_swapped, FACTORY_IF="wlan0")
    assert (r.returncode, r.stdout) == (0, "wlan0\n")
    assert "⚠" in r.stderr
    assert "rtl8821au" in r.stderr


def test_factory_if_missing_is_an_error(net_swapped):
    r = call("wifi_role_factory", net_swapped, FACTORY_IF="wlan9")
    assert r.returncode == 1
    assert r.stdout == ""
    assert "wlan9" in r.stderr


def test_factory_if_auto_is_automatic(net_swapped):
    r = call("wifi_role_factory", net_swapped, FACTORY_IF="auto")
    assert (r.returncode, r.stdout) == (0, "wlan1\n")


def test_legacy_ifname_and_precedence(net_swapped):
    only = call("wifi_role_factory", net_swapped, IFNAME="wlan1")
    both = call("wifi_role_factory", net_swapped, IFNAME="wlan0", FACTORY_IF="wlan1")
    assert only.stdout == "wlan1\n"
    assert only.returncode == 0
    assert both.stdout == "wlan1\n"
    assert both.returncode == 0  # FACTORY_IF が勝つ


def test_non_wireless_is_not_counted_and_not_accepted(net_normal):
    assert call("wifi_list_wireless", net_normal).stdout == "wlan0\nwlan1\n"
    r = call("wifi_role_factory", net_normal, FACTORY_IF="eth0")
    assert r.returncode == 1
    assert "無線ではありません" in r.stderr


# (e) AP_IF 明示 -----------------------------------------------------------------
def test_ap_if_explicit_dongle(net_swapped):
    r = call("wifi_role_ap", net_swapped, AP_IF="wlan0")
    assert (r.returncode, r.stdout) == (0, "wlan0\n")


def test_ap_if_explicit_builtin_is_refused(net_swapped):
    """今の実機の site.env(AP_IF=wlan1)がこれ。黙って内蔵に AP を載せず、直し方を示して止まる。"""
    r = call("wifi_role_ap", net_swapped, AP_IF="wlan1")
    assert r.returncode == 1
    assert r.stdout == ""
    assert "内蔵" in r.stderr
    assert "AP_IF" in r.stderr
    assert "auto" in r.stderr


def test_ap_if_auto_and_missing(net_swapped):
    assert call("wifi_role_ap", net_swapped, AP_IF="auto").stdout == "wlan0\n"
    r = call("wifi_role_ap", net_swapped, AP_IF="wlan9")
    assert r.returncode == 2  # まだ無い(ドライバ導入前かもしれない)
    assert "wlan9" in r.stderr


def test_two_non_builtin_is_ambiguous(tmp_path):
    net = make_fake_net(tmp_path / "net", {
        "wlan0": ("rtl8821au", True, DONGLE_MAC), "wlan1": ("brcmfmac", True, BUILTIN_MAC),
        "wlan2": ("mt7601u", True, "bb:bb:bb:bb:bb:bb"),
    })
    r = call("wifi_role_ap", net)
    assert r.returncode == 1
    assert r.stdout == ""
    assert "wlan0" in r.stderr
    assert "wlan2" in r.stderr


# (g) 表示 -----------------------------------------------------------------------
def test_describe_and_show(net_swapped):
    d = call("wifi_role_describe wlan1", net_swapped)
    assert d.stdout == f"wlan1  ドライバ brcmfmac(内蔵)  MAC {BUILTIN_MAC}\n"
    two = call("wifi_role_show wlan1 wlan0", net_swapped)
    lines = two.stdout.splitlines()
    assert len(lines) == 2
    assert "brcmfmac(内蔵)" in lines[0]
    assert BUILTIN_MAC in lines[0]
    assert "rtl8821au(USB等)" in lines[1]
    assert DONGLE_MAC in lines[1]
    assert "指定]" not in two.stdout  # 自動のときは付けない
    one = call("wifi_role_show wlan1 ''", net_swapped)
    assert len(one.stdout.splitlines()) == 1


def test_show_marks_explicit(net_swapped):
    r = call("wifi_role_show wlan1 wlan0", net_swapped, FACTORY_IF="wlan1", AP_IF="wlan0")
    assert "[FACTORY_IF で指定]" in r.stdout
    assert "[AP_IF で指定]" in r.stdout


# (h) AP の付け替え(偽 nmcli) -------------------------------------------------------
def rebind(fake_bin, net, **extra):
    nm = fake_bin("nmcli", FAKE_NMCLI)
    return call("wifi_role_rebind_ap presence-hub-ap wlan0", net, WIFI_ROLE_NMCLI=str(nm), **extra)


def test_rebind_noop_when_already_bound(fake_bin, net_swapped):
    r = rebind(fake_bin, net_swapped, FAKE_BINDING="wlan0")
    assert r.returncode == 0
    assert "そのまま" in r.stdout
    assert not MUTATING.search(fake_bin.log.read_text())


def test_rebind_modifies_and_stops_a_misplaced_running_ap(fake_bin, net_swapped):
    r = rebind(fake_bin, net_swapped, FAKE_BINDING="wlan1", FAKE_ACTIVE_DEV="wlan1")
    log = fake_bin.log.read_text()
    assert r.returncode == 0
    assert "付け替え" in r.stdout
    assert "一時停止" in r.stdout
    assert "nmcli connection modify presence-hub-ap connection.interface-name wlan0" in log
    assert "nmcli connection down presence-hub-ap" in log


def test_rebind_does_not_stop_an_ap_that_is_not_running(fake_bin, net_swapped):
    r = rebind(fake_bin, net_swapped, FAKE_BINDING="wlan1", FAKE_ACTIVE_DEV="")
    log = fake_bin.log.read_text()
    assert r.returncode == 0
    assert "connection modify presence-hub-ap" in log
    assert "connection down" not in log


def test_rebind_missing_profile(fake_bin, net_swapped):
    r = rebind(fake_bin, net_swapped, FAKE_NOPROFILE="1")
    assert r.returncode == 1
    assert "presence-hub-ap" in r.stderr
    assert not MUTATING.search(fake_bin.log.read_text())


# (l) リポジトリ探索 ---------------------------------------------------------------
def find(copy_dir, **extra: str):
    env = clean_env()
    env.pop("SUDO_USER", None)
    env.pop("PRESENCE_REPO_DIR", None)
    env["USER"] = "no_such_user_for_test"  # 本物の ~/projects/presence-logger を拾わない
    env.update(extra)
    script = f'source "{copy_dir}/_find-repo.sh"; presence_repo_dir'
    return run_bash(script, env=env, check=False)


@pytest.fixture
def desktop_copy(tmp_path):
    """配布コピー(リポジトリの外)を再現する。"""
    d = tmp_path / "Desktop" / "presence-tools"
    d.mkdir(parents=True)
    src = REPO_ROOT / "desktop" / "presence-tools" / "_find-repo.sh"
    (d / "_find-repo.sh").write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    return d


def test_find_repo_prefers_explicit_dir(desktop_copy):
    r = find(desktop_copy, PRESENCE_REPO_DIR=str(REPO_ROOT))
    assert (r.returncode, r.stdout.strip()) == (0, str(REPO_ROOT))


def test_find_repo_from_inside_repo():
    r = find(REPO_ROOT / "desktop" / "presence-tools")
    assert (r.returncode, r.stdout.strip()) == (0, str(REPO_ROOT))


def test_find_repo_fails_closed(desktop_copy, tmp_path):
    r = find(desktop_copy, PRESENCE_REPO_DIR=str(tmp_path / "nothing"), HOME=str(tmp_path))
    assert r.returncode == 1
    assert r.stdout == ""
    assert "PRESENCE_REPO_DIR" in r.stderr


# (i)(j)(k) デスクトップのボタン --dry-run -------------------------------------------
TOOLS = REPO_ROOT / "desktop" / "presence-tools"


# 統合後は FACTORY_SSID / HOME_SSID が site.env に必須(拠点名を既定値に落とさないため)。
SITE_BASE = "FACTORY_SSID=TEST-FACTORY\nHOME_SSID=TEST-HOME\nAP_SSID=presence-hub\n"


def run_tool(fake_bin, tmp_path, net, script, site_env_text=SITE_BASE + "AP_IF=auto\n",
             **extra: str):
    """--dry-run で実行する。nmcli / sudo は偽物、site.env は tmp、リポジトリは本物を指す。"""
    fake_bin("nmcli", FAKE_NMCLI)
    fake_bin("sudo", 'echo "sudo $*" >> "$FAKE_LOG"; exit 99')  # 呼ばれたら失敗させる
    site = tmp_path / "site.env"
    site.write_text(site_env_text, encoding="utf-8")
    env = clean_env(net)
    env.update(
        PRESENCE_REPO_DIR=str(REPO_ROOT),
        PRESENCE_SITE_ENV=str(site),
        # dry-run が読んではいけないファイル。読めば "FAIL: profiles.yaml" になる
        PROFILES_YAML=str(tmp_path / "no-profiles.yaml"),
        SECRETS_ENV=str(tmp_path / "no-secrets.env"),
        **extra,
    )
    return run_bash(f'bash "{TOOLS / script}" --dry-run', env=env, check=False)


def assert_read_only(fake_bin):
    log = fake_bin.log.read_text()
    assert not MUTATING.search(log), log
    assert "sudo" not in log


def test_connect_dry_run_swapped(fake_bin, tmp_path, net_swapped):
    r = run_tool(fake_bin, tmp_path, net_swapped, "connect-factory-wifi.sh",
                 FAKE_BINDING="wlan1", FAKE_ACTIVE_DEV="wlan1")
    assert r.returncode == 0, r.stdout + r.stderr
    out = r.stdout
    assert "wlan1" in out
    assert "brcmfmac" in out
    assert "wlan0" in out
    assert "rtl8821au" in out
    assert "presence-hub-ap を wlan0 へ付け替え" in out
    assert "TEST-FACTORY を wlan1 で接続" in out
    assert "AP を wlan0 で起動" in out
    assert "FAIL" not in out
    assert_read_only(fake_bin)


def test_connect_dry_run_ap_already_on_dongle(fake_bin, tmp_path, net_swapped):
    r = run_tool(fake_bin, tmp_path, net_swapped, "connect-factory-wifi.sh", FAKE_BINDING="wlan0")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "AP の割当はそのまま(wlan0)" in r.stdout
    assert_read_only(fake_bin)


def test_connect_dry_run_normal_names(fake_bin, tmp_path, net_normal):
    """名前が通常でも、同じコードで内蔵=wlan0 / AP=wlan1 になる。"""
    r = run_tool(fake_bin, tmp_path, net_normal, "connect-factory-wifi.sh", FAKE_BINDING="wlan1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "TEST-FACTORY を wlan0 で接続" in r.stdout
    assert "AP を wlan1 で起動" in r.stdout


def test_connect_dry_run_site_env_ap_if_is_builtin_stops(fake_bin, tmp_path, net_swapped):
    """今の実機の site.env(AP_IF=wlan1)のまま、名前が入れ替わった状態 → 明確なエラーで止まる。"""
    r = run_tool(fake_bin, tmp_path, net_swapped, "connect-factory-wifi.sh",
                 site_env_text=SITE_BASE + "AP_IF=wlan1\n", FAKE_BINDING="wlan1")
    assert r.returncode != 0
    assert "内蔵" in r.stderr
    assert "AP_IF" in r.stderr
    assert "auto" in r.stderr
    assert "予定" not in r.stdout
    assert_read_only(fake_bin)


def test_connect_dry_run_env_beats_site_env(fake_bin, tmp_path, net_swapped):
    """環境変数 AP_IF は site.env より強い(site.env を読んだあとで戻す)。"""
    r = run_tool(fake_bin, tmp_path, net_swapped, "connect-factory-wifi.sh",
                 site_env_text=SITE_BASE + "AP_IF=wlan1\n", AP_IF="auto", FAKE_BINDING="wlan0")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "AP を wlan0 で起動" in r.stdout


def test_connect_dry_run_no_builtin(fake_bin, tmp_path):
    net = make_fake_net(tmp_path / "net", {"wlan0": ("rtl8821au", True, DONGLE_MAC)})
    r = run_tool(fake_bin, tmp_path, net, "connect-factory-wifi.sh", FAKE_BINDING="wlan0")
    assert r.returncode != 0
    assert "brcmfmac" in r.stderr
    assert "見つかりません" in r.stderr
    assert "予定" not in r.stdout
    assert_read_only(fake_bin)


def test_connect_dry_run_without_ap_profile_fails(fake_bin, tmp_path, net_swapped):
    r = run_tool(fake_bin, tmp_path, net_swapped, "connect-factory-wifi.sh", FAKE_NOPROFILE="1")
    assert r.returncode == 1
    assert "presence-hub-ap" in r.stdout
    assert_read_only(fake_bin)


def test_disconnect_dry_run_swapped(fake_bin, tmp_path, net_swapped):
    r = run_tool(fake_bin, tmp_path, net_swapped, "disconnect-factory-wifi.sh")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "wlan1 を自動接続へ戻します" in r.stdout
    assert "brcmfmac(内蔵)" in r.stdout
    assert_read_only(fake_bin)


def test_disconnect_dry_run_no_builtin_still_plans_the_cut(fake_bin, tmp_path):
    net = make_fake_net(tmp_path / "net", {"wlan0": ("rtl8821au", True, DONGLE_MAC)})
    r = run_tool(fake_bin, tmp_path, net, "disconnect-factory-wifi.sh")
    assert r.returncode != 0
    assert "切断します" in r.stdout
    assert "brcmfmac" in r.stderr
    assert_read_only(fake_bin)
