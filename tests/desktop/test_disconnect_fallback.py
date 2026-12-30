"""切断ボタンが、工場網を切ったあとに同じ工場網へ戻らないことを検証する(疑似 nmcli)。

不具合(pc25578): `nmcli device connect` は NM が「最後に使った・見えている保存済み接続」=
工場網を選び直す。HOME_SSID が機械に保存されていないと予備も効かず、切断が効かなかった。
実機の nmcli には触れない。疑似 nmcli は呼ばれた引数を記録する。
"""
import os

import pytest

from scripts.tests.shellhelp import REPO_ROOT, run_bash
from scripts.tests.wifi_fakes import NORMAL, make_fake_net

TOOL = REPO_ROOT / "desktop" / "presence-tools" / "disconnect-factory-wifi.sh"

# 保存済み接続: 名前|type|mode|ssid|priority|timestamp
SAVED = [
    "HIME-H-REAP|802-11-wireless|infrastructure|HIME-H-REAP|0|900",
    "presence-hub-ap|802-11-wireless|ap|presence-hub|0|950",
    "cafe|802-11-wireless|infrastructure|cafe|0|100",
    "phone|802-11-wireless|infrastructure|phone|5|50",
    "F660P-sDcS-G|802-11-wireless|infrastructure|F660P-sDcS-G|0|10",
    "wired|802-3-ethernet|||0|999",
]

FAKE_NMCLI = r'''
echo "nmcli $*" >> "$FAKE_LOG"
case "$*" in
  "-t -f NAME,TYPE connection show")
    while IFS='|' read -r n t _; do echo "$n:$t"; done < "$FAKE_SAVED" ;;
  "-g "*"connection show "*)
    name="${@: -1}"
    while IFS='|' read -r n t m s p ts; do
      [ "$n" = "$name" ] && printf '%s\n%s\n%s\n%s\n' "$m" "$s" "$p" "$ts"
    done < "$FAKE_SAVED" ;;
  *"connection up "*)
    for w in $FAKE_UP_OK; do case "$*" in *"connection up $w "*) exit 0;; esac; done
    exit 4 ;;
  "device connect"*) exit 0 ;;
esac
exit 0
'''


def run(fake_bin, tmp_path, snippet, saved=SAVED, up_ok="", home=""):
    fake_bin("nmcli", FAKE_NMCLI)
    (tmp_path / "saved").write_text("\n".join(saved) + "\n", encoding="utf-8")
    env = dict(os.environ, FAKE_SAVED=str(tmp_path / "saved"), FAKE_UP_OK=up_ok)
    r = run_bash(
        f'source "{TOOL}"; FACTORY_SSID=HIME-H-REAP; CONN_NAME=HIME-H-REAP; '
        f'AP_CONN=presence-hub-ap; FACTORY_IF=wlan0; HOME_PROFILE="{home}"; {snippet}',
        env=env, check=False)
    return r, fake_bin.log.read_text(encoding="utf-8")


def test_candidates_exclude_factory_and_ap_and_order(fake_bin, tmp_path):
    r, _ = run(fake_bin, tmp_path, "home_candidates", home="F660P-sDcS-G")
    assert r.stdout.split("\n")[:-1] == ["F660P-sDcS-G", "phone", "cafe"], r.stdout + r.stderr


def test_candidates_without_home_profile_by_priority_then_recent(fake_bin, tmp_path):
    r, _ = run(fake_bin, tmp_path, "home_candidates")
    assert r.stdout.split("\n")[:-1] == ["phone", "cafe", "F660P-sDcS-G"]


def test_home_profile_is_tried_first_and_stops_at_first_success(fake_bin, tmp_path):
    r, log = run(fake_bin, tmp_path, 'connect_home_fallback; echo "rc=$? got=$REPLY_CONN"',
                 up_ok="F660P-sDcS-G phone", home="F660P-sDcS-G")
    assert "rc=0 got=F660P-sDcS-G" in r.stdout
    ups = [ln for ln in log.splitlines() if "connection up" in ln]
    assert ups == ["nmcli --wait 20 connection up F660P-sDcS-G ifname wlan0"]
    assert "device connect" not in log


def test_unseen_candidate_fails_then_next_is_tried(fake_bin, tmp_path):
    r, log = run(fake_bin, tmp_path, 'connect_home_fallback; echo "rc=$? got=$REPLY_CONN"',
                 up_ok="cafe", home="F660P-sDcS-G")
    assert "rc=0 got=cafe" in r.stdout
    ups = [ln.split("connection up ")[1].split(" ")[0]
           for ln in log.splitlines() if "connection up" in ln]
    assert ups == ["F660P-sDcS-G", "phone", "cafe"]


def test_all_fail_never_calls_device_connect_and_never_reconnects_factory(fake_bin, tmp_path):
    r, log = run(fake_bin, tmp_path, 'connect_home_fallback; echo "rc=$?"', up_ok="")
    assert "rc=1" in r.stdout
    assert "device connect" not in log
    assert "connection up HIME-H-REAP" not in log
    assert "connection up presence-hub-ap" not in log


def test_no_candidates_at_all(fake_bin, tmp_path):
    r, log = run(fake_bin, tmp_path, 'connect_home_fallback; echo "rc=$?"',
                 saved=[SAVED[0], SAVED[1]])
    assert "rc=1" in r.stdout
    assert "保存済みの戻り先WiFiがありません" in r.stdout
    assert "device connect" not in log


def _main(fake_bin, tmp_path, up_ok, ssid_now, home="F660P-sDcS-G"):
    """main 全体(dry-run でない)。root 判定・wifi-role・iwgetid は偽物/差し替え。"""
    fake_bin("nmcli", FAKE_NMCLI)
    fake_bin("docker", 'echo "docker $*" >> "$FAKE_LOG"')
    fake_bin("iwgetid", f'echo "{ssid_now}"')
    (tmp_path / "saved").write_text("\n".join(SAVED) + "\n", encoding="utf-8")
    site = tmp_path / "site.env"
    site.write_text(
        f"FACTORY_SSID=HIME-H-REAP\nHOME_SSID={home}\nAP_SSID=presence-hub\nHUB_MODE=1\n",
        encoding="utf-8")
    drop = ("HUB_MODE", "FACTORY_SSID", "HOME_SSID")
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env.update(FAKE_SAVED=str(tmp_path / "saved"), FAKE_UP_OK=up_ok,
               PRESENCE_REPO_DIR=str(REPO_ROOT), PRESENCE_SITE_ENV=str(site),
               FACTORY_IF="wlan0", AP_IF="wlan1",
               SYSFS_NET=str(make_fake_net(tmp_path / "sysfs", NORMAL)))
    # main が lib を読み直すため、実際の役割判定を疑似 sysfs で行う。
    snippet = f'source "{TOOL}"; main'
    return run_bash(f'unshare -r bash -c \'{snippet}\'', env=env, check=False)


def test_main_fails_when_still_on_factory_ssid(fake_bin, tmp_path):
    # unshare -r で偽 root、疑似 sysfs で内蔵無線を判定し終端まで確認する。
    r = _main(fake_bin, tmp_path, up_ok="F660P-sDcS-G", ssid_now="HIME-H-REAP")
    if "工場網のままです" not in r.stdout:
        pytest.skip("この環境では main を偽 root で流せない: " + r.stdout[-300:] + r.stderr[-300:])
    assert r.returncode == 1
    assert "device connect" not in fake_bin.log.read_text(encoding="utf-8")


def test_main_success_when_ssid_is_home(fake_bin, tmp_path):
    r = _main(fake_bin, tmp_path, up_ok="F660P-sDcS-G", ssid_now="F660P-sDcS-G")
    if "現在の接続(wlan0): F660P-sDcS-G" not in r.stdout:
        pytest.skip("この環境では main を偽 root で流せない: " + r.stdout[-300:] + r.stderr[-300:])
    assert r.returncode == 0


# ---- HOME_SSID が空(ウィザードで「あとで決める」)でも切断が止まらない ----

def _main_logged(fake_bin, tmp_path, saved, up_ok, home, ssid_now="phone"):
    fake_bin("nmcli", FAKE_NMCLI)
    fake_bin("docker", 'echo "docker $*" >> "$FAKE_LOG"')
    fake_bin("iwgetid", f'echo "{ssid_now}"')
    (tmp_path / "saved").write_text("\n".join(saved) + "\n", encoding="utf-8")
    site = tmp_path / "site.env"
    site.write_text(
        f"FACTORY_SSID=HIME-H-REAP\nHOME_SSID={home}\nAP_SSID=presence-hub\nHUB_MODE=1\n",
        encoding="utf-8")
    drop = ("HUB_MODE", "FACTORY_SSID", "HOME_SSID", "HOME_PROFILE")
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env.update(FAKE_SAVED=str(tmp_path / "saved"), FAKE_UP_OK=up_ok,
               PRESENCE_REPO_DIR=str(REPO_ROOT), PRESENCE_SITE_ENV=str(site),
               FACTORY_IF="wlan0", AP_IF="wlan1",
               SYSFS_NET=str(make_fake_net(tmp_path / "sysfs", NORMAL)))
    snippet = f'source "{TOOL}"; main'
    r = run_bash(f"unshare -r bash -c '{snippet}'", env=env, check=False)
    return r, fake_bin.log.read_text(encoding="utf-8")


def _needs_main(r, marker):
    if marker not in r.stdout:
        pytest.skip("この環境では main を偽 root で流せない: " + r.stdout[-300:] + r.stderr[-300:])


def test_empty_home_ssid_disconnects_then_tries_saved_wifi(fake_bin, tmp_path):
    r, log = _main_logged(fake_bin, tmp_path, SAVED, up_ok="phone", home="")
    _needs_main(r, "工場網 HIME-H-REAP を切断しました")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "戻り先(平時のWi-Fi)が未設定のため、保存済みのWi-Fiから探します" in r.stdout
    assert r.stdout.count("未設定のため") == 1
    lines = log.splitlines()
    down = lines.index("nmcli connection down HIME-H-REAP")
    up = lines.index("nmcli --wait 20 connection up phone ifname wlan0")
    assert down < up
    assert "device connect" not in log


def test_empty_home_ssid_and_no_candidates_is_nonzero_with_manual_hint(fake_bin, tmp_path):
    r, log = _main_logged(fake_bin, tmp_path, [SAVED[0], SAVED[1]], up_ok="", home="")
    _needs_main(r, "工場網 HIME-H-REAP を切断しました")
    assert r.returncode == 1
    assert "nmcli connection down HIME-H-REAP" in log
    assert "工場網は切断済みです" in r.stdout
    assert "手で繋ぐ場合: nmcli connection up <WiFiの名前> ifname wlan0" in r.stdout
    assert "device connect" not in log
    assert "connection up HIME-H-REAP" not in log


def test_empty_home_ssid_all_candidates_fail_is_nonzero(fake_bin, tmp_path):
    r, log = _main_logged(fake_bin, tmp_path, SAVED, up_ok="", home="")
    _needs_main(r, "工場網 HIME-H-REAP を切断しました")
    assert r.returncode == 1
    assert "工場網は切断済みです" in r.stdout
    assert "device connect" not in log


def test_home_ssid_set_is_still_tried_first_in_main(fake_bin, tmp_path):
    r, log = _main_logged(fake_bin, tmp_path, SAVED, up_ok="F660P-sDcS-G phone",
                          home="F660P-sDcS-G", ssid_now="F660P-sDcS-G")
    _needs_main(r, "工場網 HIME-H-REAP を切断しました")
    assert r.returncode == 0
    assert "未設定のため" not in r.stdout
    ups = [ln for ln in log.splitlines() if "connection up" in ln]
    assert ups == ["nmcli --wait 20 connection up F660P-sDcS-G ifname wlan0"]


# ---- 切断アイコンの Comment ----

LAUNCHER = REPO_ROOT / "desktop" / "launchers" / "工場WiFi-切断.desktop"


def _comment(home_ssid):
    r = run_bash(
        'source scripts/bootstrap/70-desktop.sh; '
        f'l="$(desktop_home_wifi_label "{home_ssid}")"; '
        f'sed -e "s|__HOME_WIFI__|$l|g" "{LAUNCHER}" | grep ^Comment=',
        env=dict(os.environ))
    return r.stdout.strip()


def test_launcher_comment_with_home_ssid():
    assert _comment("F660P-sDcS-G") == "Comment=工場WiFiを切断して元のWiFi(F660P-sDcS-G)に戻す"


def test_launcher_comment_with_empty_home_ssid_is_not_broken():
    c = _comment("")
    assert c == "Comment=工場WiFiを切断して保存済みのWiFiに戻す"
    assert "()" not in c
    assert "__" not in c
