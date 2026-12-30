#!/usr/bin/env bash
# disconnect-factory-wifi.sh
# 工場WiFi(site.env の FACTORY_SSID)を切断し、内蔵 Wi-Fi を通常の Wi-Fi(自動接続。HOME_SSID)へ戻す。AP(ドングル)は止めない。
# 名前は site.env から取る。HOME_SSID が空でも止まらず、保存済みの Wi-Fi(工場網とAP以外)から探す。
# 内蔵 Wi-Fi は名前(wlan0/wlan1)でなくドライバ(brcmfmac)で見つける。
#   --dry-run: 何も変更せず、戻し先の無線だけ表示する(root 不要)
set -uo pipefail

HOLD=0
CONN_NAME="${CONN_NAME:-}"   # 空なら main で FACTORY_SSID から作る
# HUB_MODE は main で site_names_load の「後」に既定値(0)を入れる。ここで先に入れると
# 環境変数扱いになり、site.env の HUB_MODE=1 が読み飛ばされる(関数側は ${HUB_MODE:-0} で読む)。

say(){ printf '%s\n' "$*"; }
finish(){ [[ "$HOLD" == 1 ]] && { echo; read -rp 'Enterキーで閉じる... ' _; }; exit "${1:-0}"; }

detector_stop() {
    [ "${HUB_MODE:-0}" = "1" ] && { say "■ ハブ構成のため検知の停止は不要です"; return 0; }
    docker stop presence-detector >/dev/null 2>&1 && say "■ 検知を停止しました（detector）"
}

# 戻り先の候補を1行1件(名前)で stdout へ。保存済みの無線(infrastructure)接続から、
# 工場網(CONN_NAME / FACTORY_SSID と同じ名前・SSID)と子Pi用AP(AP_CONN・mode=ap)を除く。
# 順序: HOME_PROFILE が最優先、次に autoconnect-priority の高い順、同順位は最近使った順。
# (nmcli device connect に選ばせると、最後に使った工場網へ戻ってしまうため、こちらで決める)
home_candidates() {
    local line name type mode ssid prio ts first
    while IFS= read -r line; do
        type="${line##*:}"; name="${line%:*}"; name="${name//\\:/:}"
        [[ "$type" == "802-11-wireless" || "$type" == "wifi" ]] || continue
        [[ "$name" == "$CONN_NAME" || "$name" == "${FACTORY_SSID:-}" || "$name" == "${AP_CONN:-}" ]] && continue
        { IFS= read -r mode; IFS= read -r ssid; IFS= read -r prio; IFS= read -r ts; } < <(
            nmcli -g 802-11-wireless.mode,802-11-wireless.ssid,connection.autoconnect-priority,connection.timestamp \
                connection show "$name" 2>/dev/null)
        [[ "$mode" == "ap" || "$mode" == "adhoc" ]] && continue
        [[ -n "${FACTORY_SSID:-}" && "$ssid" == "$FACTORY_SSID" ]] && continue
        first=1; [[ -n "${HOME_PROFILE:-}" && "$name" == "$HOME_PROFILE" ]] && first=0
        printf '%s\t%s\t%s\t%s\n' "$first" "${prio:-0}" "${ts:-0}" "$name"
    done < <(nmcli -t -f NAME,TYPE connection show 2>/dev/null) \
        | sort -t$'\t' -k1,1n -k2,2nr -k3,3nr | cut -f4-
}

# 候補を順に試し、最初に繋がったもので止める。rc0: 繋がった(名前は REPLY_CONN)
#   rc1: 候補なし/全て失敗(このとき nmcli device connect は呼ばない = 工場網を選び直させない)
connect_home_fallback() {
    local c n=0 tried=()
    REPLY_CONN=""
    while IFS= read -r c; do
        [[ -n "$c" ]] || continue
        n=$((n+1)); tried+=("$c")
        if nmcli --wait 20 connection up "$c" ifname "$FACTORY_IF" >/dev/null 2>&1; then
            REPLY_CONN="$c"; return 0
        fi
    done < <(home_candidates)
    if [[ $n -eq 0 ]]; then
        say "  保存済みの戻り先WiFiがありません。"
    else
        say "  試した保存済みWiFi(どれも繋がりませんでした): ${tried[*]}"
    fi
    return 1
}

main() {
    # 引数は sudo で再実行する前に読む(--dry-run は root 不要にするため)。
    DRY_RUN=0
    for _a in "$@"; do
        case "$_a" in
            --hold) HOLD=1 ;;
            --dry-run) DRY_RUN=1 ;;
        esac
    done

    if [[ $EUID -ne 0 && "$DRY_RUN" != 1 ]]; then
        exec sudo bash "$0" "$@"
    fi

    # このツールは ~/Desktop/presence-tools へコピーされ、リポジトリの外から動く。
    # Wi-Fi の役割判定 lib と site.env はリポジトリ側にあるので、探して読む。
    # shellcheck source=desktop/presence-tools/_find-repo.sh
    source "$(dirname "${BASH_SOURCE[0]}")/_find-repo.sh"
    PRESENCE_REPO="$(presence_repo_dir)" || finish 1
    # shellcheck source=scripts/lib/wifi-role.sh
    source "$PRESENCE_REPO/scripts/lib/wifi-role.sh"

    # 拠点ごとの名前は site.env から取る(デスクトップのコピーでもリポジトリを探して読む)。
    # FACTORY_IF / AP_IF も site.env から読む(環境変数の指定が最優先)。
    # shellcheck source=scripts/lib/site-names.sh
    source "$PRESENCE_REPO/scripts/lib/site-names.sh"
    _SITE_ENV="${PRESENCE_SITE_ENV:-$PRESENCE_REPO/site.env}"
    site_names_load "$_SITE_ENV" || true
    site_names_require_factory "$_SITE_ENV" "${PROFILES_YAML:-/etc/presence-logger/profiles.yaml}" || finish 1
    HUB_MODE="${HUB_MODE:-0}"
    AP_CONN="${AP_SSID:-presence-hub}-ap"   # 子Pi用 AP の接続名(戻り先の候補から除く)
    CONN_NAME="${CONN_NAME:-$FACTORY_SSID}"
    if [ -f "$PRESENCE_REPO/.portable-role" ]; then
        CONN_NAME=presence-logger-factory
        _owner="$PRESENCE_REPO/.kit/factory-nm-uuid"
        _uuid="$(nmcli -g connection.uuid connection show "$CONN_NAME" 2>/dev/null || true)"
        if [ -n "$_uuid" ] && { [ ! -f "$_owner" ] || [ "$(cat "$_owner")" != "$_uuid" ]; }; then
            say '既存の同名接続があります。変更せず中止します'; finish 1
        fi
    fi
    HOME_PROFILE="${HOME_PROFILE:-${HOME_SSID:-}}"
    # HOME_SSID が空でも止めない(ウィザードで「あとで決める」を選ぶと空になる)。
    # 空のときは、工場網を切ったあと保存済みのWiFiから探す(connect_home_fallback)。
    if [ -z "$HOME_PROFILE" ]; then
        say "戻り先(平時のWi-Fi)が未設定のため、保存済みのWi-Fiから探します"
    fi

    # 戻し先の無線(内蔵)。決められなくても 工場網の切断はこのあと必ず行う(切るのは安全側)。
    # FACTORY_IF は指定値(auto や空もある)なので、実名は別の変数で受けてから入れ直す。
    _f="$(wifi_role_factory)"; _frc=$?
    _a="$(wifi_role_ap 2>/dev/null)" || _a=""   # AP 側は表示のみ。決まらなくても止めない
    if [[ $_frc -eq 0 ]]; then
        wifi_role_show "$_f" "$_a"
        FACTORY_IF="$_f"
    fi

    if [[ "$DRY_RUN" == 1 ]]; then
        if [[ $_frc -eq 0 ]]; then
            say "予定: $CONN_NAME を切断し、$FACTORY_IF を自動接続へ戻します(AP は止めません)"
        else
            say "予定: $CONN_NAME を切断します(戻し先の内蔵 Wi-Fi が決まらないため、自動接続へは戻せません)"
        fi
        say "(--dry-run のため何も変更しません)"
        finish $_frc
    fi

    detector_stop

    # 子ラズパイ用AP(ドングル)は常時稼働が前提。ここでは止めない
    # （以前は down していたが、NetworkManagerの自動接続でドングルが平時のWiFi
    #   に取られてしまい、子Piへの経路が失われるバグがあったため廃止）。

    # 工場網を停止
    nmcli connection down "$CONN_NAME" >/dev/null 2>&1 || true
    say "■ 工場網 $CONN_NAME を切断しました"

    if [[ $_frc -ne 0 ]]; then
        say "⚠ 戻し先の内蔵 Wi-Fi が決められないため、通常のWiFiへは戻せません。"
        finish 1
    fi

    # 内蔵を、工場網以外の保存済みWiFi(HOME_SSID 等)へ戻す。戻し先は必ず無線(FACTORY_IF)を指定する
    # (指定しないと NM がドングルを選び AP を潰す)。「nmcli device connect」には選ばせない:
    # NM は最後に使った工場網を選び直してしまうため、候補を自分で決めて1つずつ試す。
    say "  工場網以外の保存済みWiFiへ戻します..."
    if ! connect_home_fallback; then
        say "⚠ 戻れませんでした。工場網には再接続せず、切断のままにしています。"
        say "  (工場網は切断済みです)"
        say "  手で繋ぐ場合: nmcli connection up <WiFiの名前> ifname $FACTORY_IF"
        finish 1
    fi
    ACTUAL="$(iwgetid -r "$FACTORY_IF" 2>/dev/null)"
    say "  現在の接続($FACTORY_IF): ${ACTUAL:-(なし)}"
    if [[ -n "$ACTUAL" && "$ACTUAL" == "$FACTORY_SSID" ]]; then
        say "✖ 工場網のままです($ACTUAL)。切断できていません。"
        finish 1
    fi
    finish 0
}

[[ "${BASH_SOURCE[0]}" == "$0" ]] && main "$@"
