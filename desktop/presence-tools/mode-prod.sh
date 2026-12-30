#!/usr/bin/env bash
# mode-prod.sh — 実運用モード：内蔵 Wi-Fi=工場WiFi(site.env の FACTORY_SSID) + ドングル=子Pi用AP
#   どの無線かは名前(wlan0/wlan1)でなくドライバで決める(内蔵=brcmfmac、AP=それ以外)。
#   インターネット(平時のWiFi=HOME_SSID)は切る → このPiはネット無し（Claude/SSH over それ は切断される）。
#   工場記録(detector→bridge→Oracle)と、子Pi用の独自WiFi(AP)を同時に動かす。
# 実行: sudo bash desktop/presence-tools/mode-prod.sh
set -uo pipefail
if [[ $EUID -ne 0 ]]; then echo "root で実行: sudo bash $0"; exit 1; fi

# 拠点ごとの名前は site.env が唯一の出どころ。リポジトリを探してから読み、
# 取れなければ既定名に落とさず止める(mode-dev.sh と同じ)。
# shellcheck source=desktop/presence-tools/_find-repo.sh
source "$(dirname "${BASH_SOURCE[0]}")/_find-repo.sh"
PRESENCE_REPO="$(presence_repo_dir)" || exit 1
# shellcheck source=scripts/lib/wifi-role.sh
source "$PRESENCE_REPO/scripts/lib/wifi-role.sh"
# shellcheck source=scripts/lib/site-names.sh
source "$PRESENCE_REPO/scripts/lib/site-names.sh"
_SITE_ENV="${PRESENCE_SITE_ENV:-$PRESENCE_REPO/site.env}"
site_names_load "$_SITE_ENV" || true   # FACTORY_IF / AP_IF も読む。環境変数の指定が最優先
site_names_require_factory "$_SITE_ENV" || exit 1
if [[ -z "${UFI_CONN:-}" && -z "${HOME_SSID:-}" ]]; then
    echo "✖ 戻り先の(平時の)WiFiが未設定のため、モードを切り替えられません。" >&2
    echo "  ハブ初期設定で「平時のWi-Fi」を決める(site.env の HOME_SSID= に名前を書く)か、" >&2
    echo "  UFI_CONN=<接続名> を付けて実行してください。($_SITE_ENV)" >&2
    exit 1
fi

# FACTORY_IF / AP_IF は指定値(auto や空もある)なので、実名は別の変数で受けてから入れ直す。
_f="$(wifi_role_factory)" || exit 1
_a="$(wifi_role_ap)" || exit 1
wifi_role_show "$_f" "$_a"
FACTORY_IF="$_f"; AP_IF="$_a"

UFI_CONN="${UFI_CONN:-$HOME_SSID}"; AP_CONN="${AP_CONN:-${AP_SSID:-presence-hub}-ap}"
FACTORY_CONN="${FACTORY_CONN:-$FACTORY_SSID}"
say(){ printf '\n=== %s ===\n' "$*"; }

say "0) ドングル $AP_IF を AP(${AP_SSID:-presence-hub}) に（先にAPを確保）"
wifi_role_rebind_ap "$AP_CONN" "$AP_IF" || { echo "FAIL: AP の割当を決められません"; exit 1; }
nmcli --wait 20 connection up "$AP_CONN" ifname "$AP_IF" >/dev/null 2>&1 || { echo "FAIL: AP 起動失敗"; exit 1; }

say "1) インターネット($UFI_CONN)を切り、工場WiFi($FACTORY_CONN)を $FACTORY_IF に"
echo "  ※ ここで そのWiFi経由のネット/Claude/SSH は切れます"
nmcli connection modify "$UFI_CONN" connection.autoconnect no 2>/dev/null || true
iw reg set JP 2>/dev/null || true
nmcli connection down "$UFI_CONN" >/dev/null 2>&1 || true
# 隠しSSID＋5GHzは association が遅い → up を投げてから実状態を最大45秒ポーリング
nmcli --wait 45 connection up "$FACTORY_CONN" ifname "$FACTORY_IF" >/dev/null 2>&1 || true
ok="no"
for _i in $(seq 1 45); do
    nmcli -t -f NAME connection show --active 2>/dev/null | grep -Fxq "$FACTORY_CONN" && { ok="yes"; break; }
    sleep 1
done

say "確認"
echo "$FACTORY_IF/$AP_IF: "; nmcli -t -f DEVICE,STATE,CONNECTION device | grep -E "^($FACTORY_IF|$AP_IF):"
echo "AP種別: "; iw dev "$AP_IF" info 2>/dev/null | grep -E "type|ssid|channel"
echo -n "工場接続($FACTORY_CONN): "; [[ "$ok" == yes ]] && echo "OK" || echo "NG(圏外/再試行を)"
if [[ -n "${ORACLE_HOST:-}" ]]; then
    ORA_PORT="${ORACLE_PORT:-1521}"
    echo -n "Oracle ${ORACLE_HOST}:${ORA_PORT}: "
    timeout 4 bash -c 'cat </dev/null >/dev/tcp/$1/$2' _ "$ORACLE_HOST" "$ORA_PORT" 2>/dev/null && echo OPEN || echo NG
else
    echo "Oracle: site.env に ORACLE_HOST が無いため疎通確認は省略"
fi
echo "DHCPリース(子Pi): "; cat /var/lib/NetworkManager/dnsmasq-$AP_IF.leases 2>/dev/null || echo "  (まだリースなし)"
echo
echo "→ 実運用モード。ネットは無し。開発に戻すには有線/別経路から:"
echo "    sudo bash desktop/presence-tools/mode-dev.sh"
