#!/usr/bin/env bash
# mode-dev.sh — 開発モード：wlan0=元のWiFi(インターネット/Claude) + wlan1=子Pi用AP
#   工場WiFi(site.env の FACTORY_SSID)には繋がない。ネットありで子Pi接続テストもできる。
# 実行: sudo bash desktop/presence-tools/mode-dev.sh
set -uo pipefail
if [[ $EUID -ne 0 ]]; then echo "root で実行: sudo bash $0"; exit 1; fi
# 拠点ごとの名前は site.env が唯一の出どころ。リポジトリを探してから読み、
# 取れなければ既定名に落とさず止める。
# shellcheck source=desktop/presence-tools/_find-repo.sh
source "$(dirname "${BASH_SOURCE[0]}")/_find-repo.sh"
PRESENCE_REPO="$(presence_repo_dir)" || exit 1
# shellcheck source=scripts/lib/site-names.sh
source "$PRESENCE_REPO/scripts/lib/site-names.sh"
_SITE_ENV="${PRESENCE_SITE_ENV:-$PRESENCE_REPO/site.env}"
site_names_load "$_SITE_ENV" || true
site_names_require_factory "$_SITE_ENV" || exit 1
if [[ -z "${UFI_CONN:-}" && -z "${HOME_SSID:-}" ]]; then
    echo "✖ 戻り先の(平時の)WiFiが未設定のため、モードを切り替えられません。" >&2
    echo "  ハブ初期設定で「平時のWi-Fi」を決める(site.env の HOME_SSID= に名前を書く)か、" >&2
    echo "  UFI_CONN=<接続名> を付けて実行してください。($_SITE_ENV)" >&2
    exit 1
fi
UFI_CONN="${UFI_CONN:-$HOME_SSID}"; AP_CONN="${AP_CONN:-${AP_SSID:-presence-hub}-ap}"
FACTORY_CONN="${FACTORY_CONN:-$FACTORY_SSID}"
say(){ printf '\n=== %s ===\n' "$*"; }

say "1) 工場WiFi($FACTORY_CONN)が wlan0 を握っていたら外し、$UFI_CONN を wlan0 に"
nmcli connection modify "$FACTORY_CONN" connection.autoconnect no 2>/dev/null || true
nmcli connection modify "$UFI_CONN" connection.autoconnect yes connection.interface-name wlan0 2>/dev/null || true
nmcli --wait 20 connection up "$UFI_CONN" ifname wlan0 >/dev/null 2>&1 || true

say "2) ドングル wlan1 を AP(${AP_SSID:-presence-hub}) に"
nmcli --wait 20 connection up "$AP_CONN" >/dev/null 2>&1 || { echo "FAIL: AP 起動失敗"; exit 1; }
sleep 3

say "確認"
echo "wlan0/1: "; nmcli -t -f DEVICE,STATE,CONNECTION device | grep -E "^wlan[01]:"
echo -n "インターネット(Claude): "; ping -c1 -W2 8.8.8.8 >/dev/null 2>&1 && echo OK || echo NG
echo "AP種別: "; iw dev wlan1 info 2>/dev/null | grep -E "type|ssid|channel"
echo "AP IP : "; ip -4 addr show wlan1 | grep inet
echo "DHCPリース(子Pi): "; cat /var/lib/NetworkManager/dnsmasq-wlan1.leases 2>/dev/null || echo "  (まだリースなし=子Pi未接続)"
echo
echo "→ 開発モード。子Piは SSID '${AP_SSID:-presence-hub}' に接続すれば 10.42.0.x を取得。"