#!/usr/bin/env bash
# setup-hub-wizard.sh — デスクトップの「ハブ初期設定」から呼ばれる対話セットアップ。
#
# PC番号・工場網・平時のWi-Fi・保守用Wi-Fi・AP・Oracle を順に聞く。空Enter は、PC番号・工場固定IP・平時のWi-Fi以外ではコピー元
# （USBキット）の値。PC番号と固定IPは、コピー元の値を既定にしない。
# site.env と secrets を書いて bootstrap-hub.sh を回す。
set -uo pipefail

WIZARD_REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# キットと書き出し先。テストでは tmp に向け、本番ではリポジトリそのもの。
WIZARD_WORKDIR="${WIZARD_WORKDIR:-$WIZARD_REPO_DIR}"
# shellcheck source=scripts/lib/site-env.sh
source "$WIZARD_REPO_DIR/scripts/lib/site-env.sh"
# shellcheck source=scripts/lib/ap-subnet.sh
source "$WIZARD_REPO_DIR/scripts/lib/ap-subnet.sh"
# shellcheck source=scripts/lib/wizard-prep.sh
source "$WIZARD_REPO_DIR/scripts/lib/wizard-prep.sh"

wizard_already_configured() {
    [ -f "$1" ]
}

wizard_validate_ap_psk() {
    local psk="$1"
    if [ "${#psk}" -lt 8 ]; then
        echo "AP パスワードは 8 文字以上にしてください" >&2
        return 1
    fi
}

wizard_validate_hostname() {
    local name="$1" origin="$2" allow_same="${3:-0}"
    if [ -z "$name" ]; then
        echo "PC番号が空です" >&2
        return 1
    fi
    if ! site_env_valid_hostname "$name"; then
        echo "ホスト名に使えない文字が含まれています: $name" >&2
        echo "  英小文字・数字・ハイフンのみ（先頭末尾はハイフン不可）" >&2
        return 1
    fi
    site_env_load_origin "$origin" || return 1
    if [ "$name" = "${ORIGIN_HOSTNAME:-}" ] && [ "$allow_same" != "1" ]; then
        echo "コピー元のラズパイと同じホスト名です: $name" >&2
        echo "  コピー元が止まっていると確認できたときだけ使えます" >&2
        return 1
    fi
}

# PC番号は「PC+数字5桁」（大文字小文字は問わない）。形が違っても拒否はしない。
wizard_is_pc_number() {
    [[ "${1:-}" =~ ^[Pp][Cc][0-9]{5}$ ]]
}

# Linux のホスト名は小文字に揃える（PC12345 → pc12345）。
wizard_normalize_hostname() {
    printf '%s\n' "${1,,}"
}

wizard_validate_factory_ip() {
    local ip="$1" origin="$2" allow_same="${3:-0}" addr
    addr="${ip%/*}"
    if [[ ! "$addr" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || ! _site_env_ipv4_octets_valid "$addr"; then
        echo "固定IPの形式が不正です: $ip" >&2
        echo "  各オクテットは 0-255、先頭ゼロ不可" >&2
        return 1
    fi
    site_env_load_origin "$origin" || return 1
    if [ "$addr" = "${ORIGIN_FACTORY_IP%/*}" ] && [ "$allow_same" != "1" ]; then
        echo "コピー元のラズパイと同じ固定IPです: $addr" >&2
        echo "  コピー元が止まっていると確認できたときだけ使えます" >&2
        return 1
    fi
}

wizard_validate_ap_ssid() {
    # コピー元と同じ AP 名も使える（旧ハブと同じ名前・パスワードで既存の子を引き継げる）。
    # origin と allow_same は呼び出しの互換のために残してある。
    local ssid="$1"
    if [ -z "$ssid" ]; then
        echo "AP 名が空です" >&2
        return 1
    fi
}

wizard_validate_ipv4() {
    local ip="$1" label="$2"
    if [[ ! "$ip" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || ! _site_env_ipv4_octets_valid "$ip"; then
        echo "${label}の形式が不正です: $ip" >&2
        echo "  各オクテットは 0-255、先頭ゼロ不可" >&2
        return 1
    fi
}

wizard_validate_port() {
    local port="$1"
    if [[ ! "$port" =~ ^[1-9][0-9]{0,4}$ ]] || [ "$port" -gt 65535 ]; then
        echo "ポート番号が不正です: $port" >&2
        return 1
    fi
}

# 子Pi用ハブAP名の推奨値は「いま入れたホスト名-hub」。ホスト名そのものではない。
wizard_default_ap_ssid() {
    local hostname="${1:-}"
    if [ -z "$hostname" ]; then
        printf '%s\n' "${2:-presence-hub}"
        return 0
    fi
    printf '%s-hub\n' "$hostname"
}

wizard_validate_not_empty() {
    local v="$1" label="$2"
    if [ -z "$v" ]; then
        echo "${label}が空です" >&2
        return 1
    fi
}

wizard_shift_sta() {
    local n="${1:-0}"
    if [[ "$n" =~ ^[0-9]+$ ]]; then
        echo $((n + 3))
    else
        echo "$n"
    fi
}

wizard_normalize_factory_ip() {
    local user="$1" hint="${2:-}"
    if [[ "$user" == */* ]]; then
        printf '%s\n' "$user"
        return 0
    fi
    local prefix="${hint#*/}"
    if [[ "$hint" == */* ]] && [ -n "$prefix" ] && [ "$prefix" != "$hint" ]; then
        printf '%s/%s\n' "$user" "$prefix"
    else
        printf '%s/24\n' "$user"
    fi
}

wizard_dump_kv() {
    local k="$1" v="${!k-}"
    if [[ "$v" == *" "* ]]; then
        printf '%s="%s"\n' "$k" "$v"
    else
        printf '%s=%s\n' "$k" "$v"
    fi
}

wizard_render_site_env() {
    local tmpl="$1" origin="$2" hostname="$3" factory_ip="$4" ap_ssid="$5"
    local allow_same="${6:-0}"
    # shellcheck disable=SC1090
    set -a; source "$tmpl"; set +a
    site_env_load_origin "$origin" || return 1
    wizard_validate_hostname "$hostname" "$origin" "$allow_same" || return 1
    wizard_validate_factory_ip "$factory_ip" "$origin" "$allow_same" || return 1
    wizard_validate_ap_ssid "$ap_ssid" "$origin" "$allow_same" || return 1

    HUB_HOSTNAME="$hostname"
    HUB_MODE=1
    local hint="${FACTORY_IP:-$ORIGIN_FACTORY_IP}"
    FACTORY_IP="$(wizard_normalize_factory_ip "$factory_ip" "$hint")"
    AP_SSID="$ap_ssid"
    # 既定(コピー元の値)を継承する。重なりを検出して承諾されたときだけ WIZ_AP_GW_IP が入る。
    AP_GW_IP="${WIZ_AP_GW_IP:-${AP_GW_IP:-10.42.0.1}}"
    # 平時のWi-Fi・保守用Wi-Fiは、コピー元の値を引き継がない（拠点ごとに違う）。
    # 空の HOME_SSID は「あとで決める」。切断アイコンが保存済みの接続から戻り先を探す。
    HOME_SSID="${WIZ_HOME_SSID:-}"
    ADMIN_SSID="${WIZ_ADMIN_SSID:-}"
    [ -n "${WIZ_FACTORY_SSID:-}" ] && FACTORY_SSID="$WIZ_FACTORY_SSID"
    [ -n "${WIZ_FACTORY_GW:-}" ] && FACTORY_GW="$WIZ_FACTORY_GW"
    [ -n "${WIZ_FACTORY_DNS:-}" ] && FACTORY_DNS="$WIZ_FACTORY_DNS"
    [ -n "${WIZ_ORACLE_HOST:-}" ] && ORACLE_HOST="$WIZ_ORACLE_HOST"
    [ -n "${WIZ_ORACLE_PORT:-}" ] && ORACLE_PORT="$WIZ_ORACLE_PORT"
    [ -n "${WIZ_ORACLE_SERVICE:-}" ] && ORACLE_SERVICE="$WIZ_ORACLE_SERVICE"
    [ -n "${WIZ_ORACLE_USER:-}" ] && ORACLE_USER="$WIZ_ORACLE_USER"
    [ -n "${WIZ_ORACLE_TABLE:-}" ] && ORACLE_TABLE="$WIZ_ORACLE_TABLE"
    PARENT_STA_NO1="$(wizard_shift_sta "${ORIGIN_PARENT_STA_NO1:-${PARENT_STA_NO1:-997}}")"
    PARENT_STA_NO2="$(wizard_shift_sta "${ORIGIN_PARENT_STA_NO2:-${PARENT_STA_NO2:-996}}")"
    PARENT_STA_NO3="$(wizard_shift_sta "${ORIGIN_PARENT_STA_NO3:-${PARENT_STA_NO3:-995}}")"

    local k
    for k in HUB_HOSTNAME HUB_MODE \
        FACTORY_SSID FACTORY_IP FACTORY_GW FACTORY_DNS FACTORY_HIDDEN FACTORY_SUBNETS SNTP_SERVERS \
        ORACLE_CLIENT_MODE ORACLE_AUTH_MODE ORACLE_HOST ORACLE_PORT ORACLE_SERVICE \
        ORACLE_USER ORACLE_TABLE ORACLE_PASSWORD_VAR UPCMPFLG UNKNOWN_SSID_POLICY \
        PARENT_STA_NO1 PARENT_STA_NO2 PARENT_STA_NO3 \
        AP_IF AP_SSID AP_GW_IP AP_BAND AP_CHANNEL \
        HOME_SSID ADMIN_SSID; do
        [ -n "${!k+x}" ] || continue
        wizard_dump_kv "$k"
    done
    # 旧ハブと同じ AP 名は、PC番号・固定IPとは別に、いつでも許す。
    if [ "$allow_same" = "1" ] || [ "$ap_ssid" = "${ORIGIN_AP_SSID:-}" ]; then
        printf 'ORIGIN_ALLOW_SAME_AP=1\n'
    fi
    # コピー元と同じ PC番号・固定IPは、止まっていると確認済みのときだけ（allow_same=1）。
    if [ "$allow_same" = "1" ]; then
        printf 'ORIGIN_REPLACE=1\n'
    fi
}

wizard_merge_secrets() {
    local tmpl="$1" dest="$2" oracle_key="$3" oracle_pass="$4" ap_psk="$5"
    mkdir -p "$(dirname "$dest")"
    {
        if [ -f "$tmpl" ]; then
            grep -vE "^(${oracle_key}|WIFI_AP_PSK)=" "$tmpl" || true
        fi
        printf '%s=%s\n' "$oracle_key" "$oracle_pass"
        printf 'WIFI_AP_PSK=%s\n' "$ap_psk"
    } > "$dest"
    chmod 600 "$dest"
}

wizard_replace_env_key() {
    local dest="$1" key="$2" val="$3" tmp
    mkdir -p "$(dirname "$dest")"
    tmp="$(mktemp)"
    if [ -f "$dest" ]; then
        grep -vE "^${key}=" "$dest" > "$tmp" || true
    fi
    printf '%s=%s\n' "$key" "$val" >> "$tmp"
    mv "$tmp" "$dest"
    chmod 600 "$dest"
}

wizard_current_ap_ssid() {
    local repo="$1" join="$repo/.kit/ap-join.env" site="$repo/site.env"
    local ssid=""
    if [ -f "$join" ]; then
        ssid="$(grep -E '^AP_SSID=' "$join" | head -1 | cut -d= -f2-)"
    fi
    if [ -z "$ssid" ] && [ -f "$site" ]; then
        ssid="$(grep -E '^AP_SSID=' "$site" | head -1 | cut -d= -f2-)"
    fi
    printf '%s\n' "$ssid"
}

# キットの ap-join.env から /etc の WIFI_AP_PSK を直す。PSK はファイルから読む。
wizard_sync_psk_to_etc() {
    local kit_join="${1:?}"
    local etc_secrets="${2:-/etc/presence-logger/secrets.env}"
    local psk tmp
    psk="$(grep -E '^WIFI_AP_PSK=' "$kit_join" | head -1 | cut -d= -f2-)"
    psk="${psk%$'\r'}"
    if [ "${#psk}" -lt 8 ]; then
        echo "ap-join.env のパスワードが短すぎます" >&2
        return 1
    fi
    tmp="$(mktemp)"
    if [ -f "$etc_secrets" ]; then
        grep -vE '^WIFI_AP_PSK=' "$etc_secrets" > "$tmp" || true
    fi
    printf 'WIFI_AP_PSK=%s\n' "$psk" >> "$tmp"
    mkdir -p "$(dirname "$etc_secrets")"
    install -m 600 "$tmp" "$etc_secrets"
    if getent group docker >/dev/null 2>&1; then
        chown root:docker "$etc_secrets" 2>/dev/null || true
    fi
    rm -f "$tmp"
}

wizard_redo_ap_psk() {
    local repo="$1" user="$2"
    local ssid psk
    ssid="$(wizard_current_ap_ssid "$repo")"
    if [ -z "$ssid" ]; then
        echo "AP 名が読めません。site.env か .kit/ap-join.env を確認してください。" >&2
        return 1
    fi
    echo "子Pi用ハブAPの名前は ${ssid} のままです。"
    echo "パスワードを打ち間違えてクローンが付かないときに、ここだけやり直します。"
    psk="$(wizard_ask_secret "子Pi用ハブAPのパスワード（8文字以上）")" || return 1
    wizard_is_back "$psk" && return 0
    wizard_validate_ap_psk "$psk" || return 1
    write_ap_join_env "$repo/.kit/ap-join.env" "$ssid" "$psk" "$user" || return 1
    if [ -f "$repo/.kit/secrets.env" ]; then
        wizard_replace_env_key "$repo/.kit/secrets.env" WIFI_AP_PSK "$psk"
        chown "$user:$user" "$repo/.kit/secrets.env" 2>/dev/null || true
    fi
    if [ "${WIZARD_DRY_RUN:-}" = "1" ]; then
        echo "DRY-RUN: AP は再起動しません。キットのパスワードだけ書きました。"
        return 0
    fi
    if [ "$(id -u)" -ne 0 ]; then
        sudo env KIT_JOIN="$repo/.kit/ap-join.env" bash "$WIZARD_REPO_DIR/scripts/setup-hub-wizard.sh" --sync-psk-to-etc \
            || return 1
        sudo AP_FORCE=1 bash "$repo/scripts/bootstrap/50-ap.sh" || return 1
    else
        wizard_sync_psk_to_etc "$repo/.kit/ap-join.env" /etc/presence-logger/secrets.env || return 1
        AP_FORCE=1 bash "$repo/scripts/bootstrap/50-ap.sh" || return 1
    fi
    echo "AP パスワードを書き直して、子Pi用 AP を上げ直しました。"
}

# この機械の内蔵無線が、いまつながっているWi-Fiの名前（平時のWi-Fiの既定値）。
# 工場網（$1）につながっているときは、戻り先として意味がないので空。読めないときも空。
# nmcli は WIFI_ROLE_NMCLI で差し替えられる（テスト用）。何も変更せず読むだけ。
wizard_default_home_ssid() {
    local factory="${1:-}" nm="${WIFI_ROLE_NMCLI:-nmcli}" ifname conn ssid
    # shellcheck source=scripts/lib/wifi-role.sh
    source "$WIZARD_REPO_DIR/scripts/lib/wifi-role.sh"
    ifname="$(wifi_role_factory 2>/dev/null)" || return 0
    conn="$("$nm" -g GENERAL.CONNECTION device show "$ifname" 2>/dev/null)" || return 0
    { [ -n "$conn" ] && [ "$conn" != "--" ]; } || return 0
    ssid="$("$nm" -g 802-11-wireless.ssid connection show "$conn" 2>/dev/null)" || return 0
    ssid="${ssid//\\:/:}"
    ssid="${ssid//\\\\/\\}"
    [ -n "$ssid" ] && [ "$ssid" != "$factory" ] && printf '%s\n' "$ssid"
    return 0
}

WIZ_BACK='__WIZ_BACK__'

# 子Pi用 AP のアドレス範囲が、この機械の別の経路と重なるときだけ、空き候補を聞く。
# 重ならなければ何も聞かず、既定(コピー元の値)を継承する。承諾なら WIZ_AP_GW_IP に入れる。
# 戻り値: 0=続行 / 2=0(戻る) / 1=中止(候補を断った、または空きが無い)
# フェーズ50も起動前に同じ検査をする(ここと状態が変わりうるので省かない)。
wizard_resolve_ap_gw_ip() {
    local gw="${WIZ_AP_GW_IP:-${AP_GW_IP:-10.42.0.1}}" apif
    # AP_IF は auto(内蔵以外の無線)か明示の名前。auto はドライバで実名にする(名前は固定しない)。
    apif="$(ap_resolve_if "${AP_IF:-auto}")"
    local conflicts cand v
    conflicts="$(ap_subnet_conflicts "$gw" "$apif")"
    [ -n "$conflicts" ] || return 0
    echo
    echo "----- 子Pi用 AP のアドレスが重なっています -----"
    echo "この機械の別の接続と、AP の予定のアドレス範囲 ${gw%.*}.0/24 が重なっています。"
    echo "このまま進めると、フェーズ50 が AP を起動せずに止まります。"
    echo "(起動すると別の接続の先と ping も SSH も通じなくなるため)"
    while read -r v; do
        [ -n "$v" ] && echo "  重なっている接続 : $v"
    done <<<"$conflicts"
    cand="$(ap_suggest_free_gw "$apif")" || {
        echo "10.42.N.1 に空きが見つかりません。site.env の AP_GW_IP を手で決めてください。" >&2
        return 1
    }
    echo "空いている候補: ${cand}（AP のアドレスに ${cand} を使いますか？）"
    v="$(wizard_ask "使う Y/n" "Y")" || return 1
    wizard_is_back "$v" && return 2
    if [[ "$v" =~ ^[yY]$ ]]; then
        WIZ_AP_GW_IP="$cand"
        export WIZ_AP_GW_IP
        return 0
    fi
    echo "別のハブの Wi-Fi を中継に使っているだけなら、作業を工場網へ切り替えてから" >&2
    echo "もう一度開いてください。子の設定は何も変わりません。" >&2
    return 1
}

wizard_is_back() {
    [ "${1:-}" = "$WIZ_BACK" ]
}

# 漢字は不要。0 が本線。戻る / << も受け付ける。
wizard_reply_is_back() {
    case "${1:-}" in
        0|戻る|"<<") return 0 ;;
        *) return 1 ;;
    esac
}

wizard_ask() {
    local prompt="$1" default="${2:-}" reply
    if [ -n "$default" ]; then
        read -r -p "$prompt [$default] (0=戻る): " reply || return 1
    else
        read -r -p "$prompt (0=戻る): " reply || return 1
    fi
    if wizard_reply_is_back "$reply"; then
        printf '%s\n' "$WIZ_BACK"
        return 0
    fi
    if [ -n "$default" ]; then
        printf '%s\n' "${reply:-$default}"
    else
        printf '%s\n' "$reply"
    fi
}

wizard_ask_secret() {
    local prompt="$1" reply
    read -r -s -p "$prompt (0=戻る): " reply || return 1
    echo >&2
    if wizard_reply_is_back "$reply"; then
        printf '%s\n' "$WIZ_BACK"
        return 0
    fi
    printf '%s\n' "$reply"
}

main() {
    local repo="${WIZARD_WORKDIR}"
    local origin="$repo/.kit/origin.env"
    local tmpl="$repo/.kit/site.env.template"
    local secrets_tmpl="$repo/.kit/secrets.env.template"
    local marker="$repo/.kit/setup-complete"
    local user="${SUDO_USER:-${USER:-$(id -un)}}"

    if wizard_already_configured "$marker"; then
        echo "既に設定済みです（$marker）。"
        echo "ホスト名や工場IPのやり直しは、そのファイルを消してからもう一度開いてください。"
        echo
        echo "  Enter : 閉じる"
        echo "  p     : 子Pi用APのパスワードだけやり直す（クローンが付かないとき）"
        read -r -p "番号または Enter: " v || return 0
        case "$v" in
            p|P)
                wizard_redo_ap_psk "$repo" "$user"
                echo "Enterで閉じる"
                read -r -p "" _ || true
                return 0
                ;;
            *)
                return 0
                ;;
        esac
    fi

    if [ ! -f "$origin" ]; then
        echo "USB キットの origin.env がありません: $origin" >&2
        echo "  コピー元のラズパイで bash scripts/pack-hub-usb.sh し直してください" >&2
        read -r -p "Enterで閉じる " _
        return 1
    fi
    if [ ! -f "$tmpl" ]; then
        tmpl="$repo/site.env.example"
    fi

    site_env_load_origin "$origin" || return 1
    # shellcheck disable=SC1090
    set -a; source "$tmpl"; set +a
    site_env_load_origin "$origin" || return 1

    echo "この Raspberry Pi を子Pi専用ハブにします。"
    echo
    wizard_prep_guide
    echo
    read -r -p "準備できたら Enter を押してください（止まるのはここ1回だけです）: " _ || return 1
    echo
    echo "質問は 1 項目ずつです。[] はコピー元（または推奨）の値。Enter ならそのまま。"
    echo "確認画面では 1〜9 で、その項目からやり直せます。"
    local hostname factory_ip factory_ssid factory_gw factory_dns
    local home_ssid="" admin_ssid="" home_default=""
    local oracle_host oracle_port oracle_service oracle_user oracle_table
    local ap_ssid ap_psk oracle_pass allow_same=0
    local step=1 v yn raw same_what

    while [ "$step" -ge 0 ]; do
        case "$step" in
            1)
                echo
                echo "----- ① PC番号（このハブの名前） -----"
                wizard_prep_heading hostname
                echo "このラズパイに貼ってある PC番号（PC+数字5桁。例: PC12345）を入れてください。"
                echo "Linux がこの Raspberry Pi を呼ぶ名前（ホスト名）になります。小文字（pc12345）に直して使います。"
                echo "子Piが探す Wi-Fi 名（コピー元では ${ORIGIN_AP_SSID:-?}）とは別の項目です。"
                v="$(wizard_ask "PC番号（例: PC12345）")" || return 1
                if wizard_is_back "$v"; then
                    echo "ここが最初の質問です。もう一度入れてください。"
                    continue
                fi
                raw="$v"
                v="$(wizard_normalize_hostname "$v")"
                # 同じ値かどうかは次の質問のあとでまとめて聞く（ここでは形だけ見る）。
                wizard_validate_hostname "$v" "$origin" 1 || continue
                if ! wizard_is_pc_number "$v"; then
                    echo "推奨の形（PC+数字5桁。例: PC12345）と違います: $raw"
                    yn="$(wizard_ask "このまま使いますか？ y/N" "N")" || return 1
                    wizard_is_back "$yn" && continue
                    [[ "$yn" =~ ^[yY]$ ]] || continue
                fi
                [ "$v" = "$raw" ] || echo "ホスト名は ${v} になります。"
                hostname="$v"
                step=2
                ;;
            2)
                echo
                echo "----- ② 工場の固定IP -----"
                wizard_prep_heading factory_ip
                echo "工場 Wi-Fi 上での、この機械の固定IPです（内蔵 Wi-Fi）。子Pi用 AP の 10.42.0.1 ではありません。"
                echo "情報システム部から受け取った資料にあるIPを入れてください。"
                v="$(wizard_ask "工場の固定IP")" || return 1
                wizard_is_back "$v" && { step=1; continue; }
                if wizard_validate_factory_ip "$v" "$origin" 1; then
                    factory_ip="$v"
                    step=3
                fi
                ;;
            3)
                # コピー元と同じ値を入れたときだけ聞く。誤入力と、同じ機械の入れ直しの両方を受ける。
                allow_same=0
                same_what=""
                [ "$hostname" = "${ORIGIN_HOSTNAME:-}" ] && same_what="PC番号"
                if [ -n "${ORIGIN_FACTORY_IP:-}" ] && [ "${factory_ip%/*}" = "${ORIGIN_FACTORY_IP%/*}" ]; then
                    same_what="${same_what:+${same_what}と}工場の固定IP"
                fi
                if [ -z "$same_what" ]; then
                    step=4
                    continue
                fi
                echo
                echo "⚠ 入れた ${same_what} は、コピー元のラズパイと同じです。"
                echo "コピー元がまだ同じ工場網で動いていると、同じ名前・IPが2台になり、工場網が壊れます。"
                v="$(wizard_ask "コピー元のラズパイは止まっていますか？ y/N" "N")" || return 1
                wizard_is_back "$v" && { step=2; continue; }
                if [[ "$v" =~ ^[yY]$ ]]; then
                    allow_same=1
                    step=4
                else
                    echo "コピー元を止めてからやり直すか、別のPC番号・固定IPを入れてください。" >&2
                    step=1
                fi
                ;;
            4)
                echo
                echo "----- ③ 工場のゲートウェイと DNS -----"
                wizard_prep_heading factory_gw
                v="$(wizard_ask "工場のゲートウェイ" "${ORIGIN_FACTORY_GW:-$FACTORY_GW}")" || return 1
                wizard_is_back "$v" && { step=2; continue; }
                if wizard_validate_ipv4 "$v" "ゲートウェイ"; then
                    factory_gw="$v"
                    step=5
                fi
                ;;
            5)
                wizard_prep_heading factory_dns
                v="$(wizard_ask "工場の DNS" "${ORIGIN_FACTORY_DNS:-$FACTORY_DNS}")" || return 1
                wizard_is_back "$v" && { step=4; continue; }
                if wizard_validate_not_empty "$v" "DNS"; then
                    factory_dns="$v"
                    step=6
                fi
                ;;
            6)
                echo
                echo "----- ④ 工場の Wi-Fi（このハブが工場網へ繋がる先） -----"
                wizard_prep_heading factory_ssid
                v="$(wizard_ask "工場の Wi-Fi 名（SSID）" "${ORIGIN_FACTORY_SSID:-$FACTORY_SSID}")" || return 1
                wizard_is_back "$v" && { step=5; continue; }
                if wizard_validate_not_empty "$v" "工場の Wi-Fi 名"; then
                    factory_ssid="$v"
                    step=7
                fi
                ;;
            7)
                home_default="$(wizard_default_home_ssid "${factory_ssid:-}")"
                echo
                echo "----- ⑤ 平時のWi-Fi（工場網を切ったとき、この機械が戻るWi-Fi） -----"
                wizard_prep_heading home_ssid
                echo "デスクトップの「工場WiFiを切断」アイコンを押したとき、この機械がつながり直すWi-Fiです。"
                echo "コピー元のラズパイの値は使いません。この拠点で、いつも使っているWi-Fiの名前を入れてください。"
                if [ -n "$home_default" ]; then
                    echo "いま、この機械がつながっているWi-Fiの名前を [] に出しています（違えば打ち直してください）。"
                else
                    echo "いまのWi-Fiの名前は読み取れませんでした（工場網につながっているときなどは読めません）。"
                fi
                echo "戻り先をあとで決めるときは「あとで」と入れます。"
                v="$(wizard_ask "平時のWi-Fi名（SSID）" "$home_default")" || return 1
                wizard_is_back "$v" && { step=6; continue; }
                if [ "$v" = "あとで" ]; then
                    home_ssid=""
                    echo "⚠ 平時のWi-Fiを決めていません。切断アイコンは、この機械に保存済みの接続から戻り先を探します。" >&2
                    step=8
                elif [ -z "$v" ]; then
                    echo "戻り先が決まりません。Wi-Fiの名前を入れるか、あとで決めるなら「あとで」と入れてください。" >&2
                else
                    home_ssid="$v"
                    step=8
                fi
                ;;
            8)
                echo
                echo "----- ⑥ 保守用のWi-Fi（遠隔操作に使うWi-Fi） -----"
                wizard_prep_heading admin_ssid
                echo "このWi-Fiから離れると、遠隔操作ができなくなります（離れる操作の前に警告を出します）。"
                echo "平時のWi-Fiと同じなら、Enter だけで構いません。"
                v="$(wizard_ask "保守用のWi-Fi名（SSID）" "$home_ssid")" || return 1
                wizard_is_back "$v" && { step=7; continue; }
                if wizard_validate_not_empty "$v" "保守用のWi-Fi名"; then
                    admin_ssid="$v"
                    step=9
                fi
                ;;
            9)
                echo
                echo "----- ⑦ Oracle（記録の書き先） -----"
                wizard_prep_heading oracle_host
                v="$(wizard_ask "Oracle のホスト" "${ORIGIN_ORACLE_HOST:-$ORACLE_HOST}")" || return 1
                wizard_is_back "$v" && { step=8; continue; }
                if wizard_validate_not_empty "$v" "Oracle のホスト"; then
                    oracle_host="$v"
                    step=10
                fi
                ;;
            10)
                wizard_prep_heading oracle_port
                v="$(wizard_ask "Oracle のポート" "${ORIGIN_ORACLE_PORT:-$ORACLE_PORT}")" || return 1
                wizard_is_back "$v" && { step=9; continue; }
                if wizard_validate_port "$v"; then
                    oracle_port="$v"
                    step=11
                fi
                ;;
            11)
                wizard_prep_heading oracle_service
                v="$(wizard_ask "Oracle のサービス名" "${ORIGIN_ORACLE_SERVICE:-$ORACLE_SERVICE}")" || return 1
                wizard_is_back "$v" && { step=10; continue; }
                if wizard_validate_not_empty "$v" "サービス名"; then
                    oracle_service="$v"
                    step=12
                fi
                ;;
            12)
                wizard_prep_heading oracle_user
                v="$(wizard_ask "Oracle のユーザ" "${ORIGIN_ORACLE_USER:-$ORACLE_USER}")" || return 1
                wizard_is_back "$v" && { step=11; continue; }
                if wizard_validate_not_empty "$v" "ユーザ"; then
                    oracle_user="$v"
                    step=13
                fi
                ;;
            13)
                wizard_prep_heading oracle_table
                v="$(wizard_ask "Oracle のテーブル" "${ORIGIN_ORACLE_TABLE:-$ORACLE_TABLE}")" || return 1
                wizard_is_back "$v" && { step=12; continue; }
                if wizard_validate_not_empty "$v" "テーブル"; then
                    oracle_table="$v"
                    step=14
                fi
                ;;
            14)
                echo
                echo "----- ⑧ 子Pi用ハブAPの Wi-Fi 名 -----"
                wizard_prep_heading ap_ssid
                echo "子Piが選ぶ Wi-Fi の名前（SSID）です（コピー元のラズパイでは ${ORIGIN_AP_SSID:-?}）。"
                echo "①のPC番号（いま入れた値は ${hostname}）とは別の項目です。"
                echo "無線の装置名（wlan0 や wlan1 など）を付ける作業ではありません。"
                echo "Enter なら、PC番号に -hub を付けた値です。"
                v="$(wizard_ask "子Pi用ハブAPの Wi-Fi名" "$(wizard_default_ap_ssid "$hostname")")" || return 1
                wizard_is_back "$v" && { step=13; continue; }
                if wizard_validate_ap_ssid "$v"; then
                    ap_ssid="$v"
                    step=15
                fi
                ;;
            15)
                echo
                echo "----- ⑨ パスワード（画面には出ません） -----"
                wizard_prep_heading ap_psk
                echo "旧ハブと同じ名前とパスワードにすると、旧ハブでクローン済みの子が自動で付きます。"
                v="$(wizard_ask_secret "子Pi用ハブAPのパスワード（8文字以上）")" || return 1
                wizard_is_back "$v" && { step=14; continue; }
                if wizard_validate_ap_psk "$v"; then
                    ap_psk="$v"
                    step=16
                fi
                ;;
            16)
                wizard_prep_heading oracle_pass
                v="$(wizard_ask_secret "Oracle のパスワード（画面には出ません）")" || return 1
                wizard_is_back "$v" && { step=15; continue; }
                if [ -n "$v" ]; then
                    oracle_pass="$v"
                    step=17
                else
                    echo "空にはできません" >&2
                fi
                ;;
            17)
                wizard_resolve_ap_gw_ip
                case $? in
                    0) ;;
                    2) step=16; continue ;;
                    *) return 1 ;;
                esac
                echo
                echo "----- 確認 -----"
                echo "  ① PC番号（ホスト名）         : $hostname"
                echo "  ② 工場の固定IP               : $factory_ip"
                echo "  ③ ゲートウェイ / DNS         : $factory_gw / $factory_dns"
                echo "  ④ 工場の Wi-Fi 名            : $factory_ssid"
                echo "  ⑤ 平時のWi-Fi名              : ${home_ssid:-（あとで決める）}"
                echo "  ⑥ 保守用のWi-Fi名            : $admin_ssid"
                echo "  ⑦ Oracle                     : $oracle_user@$oracle_host:$oracle_port/$oracle_service"
                echo "     テーブル                   : $oracle_table"
                echo "  ⑧ 子Pi用ハブAPの Wi-Fi名     : $ap_ssid"
                [ -z "${WIZ_AP_GW_IP:-}" ] || echo "     子Pi用APのアドレス         : $WIZ_AP_GW_IP（重なりを避けるため変更）"
                echo "  ⑨ 子Pi用APパスワード         : （入力済み）"
                echo "     Oracle パスワード          : （入力済み）"
                echo "---------------"
                echo "y で進める / n で中止 / 0 で直前 / 1〜9 でその項目からやり直し"
                read -r -p "この内容で進めますか？ [y/N]: " yn || return 1
                case "$yn" in
                    y|Y) step=-1 ;;
                    0|戻る|"<<") step=16 ;;
                    1) step=1 ;;
                    2) step=2 ;;
                    3) step=4 ;;
                    4) step=6 ;;
                    5) step=7 ;;
                    6) step=8 ;;
                    7) step=9 ;;
                    8) step=14 ;;
                    9) step=15 ;;
                    *) echo "中止しました"; return 1 ;;
                esac
                ;;
            *)
                echo "内部エラー: step=$step" >&2
                return 1
                ;;
        esac
    done

    WIZ_FACTORY_SSID="$factory_ssid"
    WIZ_FACTORY_GW="$factory_gw"
    WIZ_FACTORY_DNS="$factory_dns"
    WIZ_ORACLE_HOST="$oracle_host"
    WIZ_ORACLE_PORT="$oracle_port"
    WIZ_ORACLE_SERVICE="$oracle_service"
    WIZ_ORACLE_USER="$oracle_user"
    WIZ_ORACLE_TABLE="$oracle_table"
    WIZ_HOME_SSID="$home_ssid"
    WIZ_ADMIN_SSID="$admin_ssid"
    export WIZ_FACTORY_SSID WIZ_FACTORY_GW WIZ_FACTORY_DNS WIZ_HOME_SSID WIZ_ADMIN_SSID
    export WIZ_ORACLE_HOST WIZ_ORACLE_PORT WIZ_ORACLE_SERVICE WIZ_ORACLE_USER WIZ_ORACLE_TABLE

    if [ "${WIZARD_DRY_RUN:-}" = "1" ]; then
        echo "DRY-RUN: この内容は書き込みません。確認までで終わります。"
        return 0
    fi

    local site_out="$repo/site.env"
    wizard_render_site_env "$tmpl" "$origin" "$hostname" "$factory_ip" "$ap_ssid" \
        "$allow_same" > "$site_out" || return 1
    chmod 600 "$site_out"
    chown "$user:$user" "$site_out" 2>/dev/null || true

    # shellcheck disable=SC1090
    set -a; source "$site_out"; set +a
    local oracle_key="${ORACLE_PASSWORD_VAR:-ORACLE_PASSWORD_HHC}"
    wizard_merge_secrets "$secrets_tmpl" "$repo/.kit/secrets.env" \
        "$oracle_key" "$oracle_pass" "$ap_psk" || return 1
    chown "$user:$user" "$repo/.kit/secrets.env" 2>/dev/null || true
    write_ap_join_env "$repo/.kit/ap-join.env" "$ap_ssid" "$ap_psk" "$user" || return 1

    echo
    echo "ここから管理者権限でパッケージ導入・ドライバ・コンテナを進めます。"
    if [ "$(id -u)" -ne 0 ]; then
        sudo -v || return 1
        sudo bash "$repo/scripts/bootstrap-hub.sh" || return 1
    else
        bash "$repo/scripts/bootstrap-hub.sh" || return 1
    fi

    date -Iseconds > "$marker"
    chown "$user:$user" "$marker" 2>/dev/null || true

    cat <<EOF

✅ ハブの初期設定が終わりました。

  子Pi はデスクトップの「子をこのハブへ付ける」をクリックし、質問に答えてください。
  （既存の子は名前と局番号が残ります。新しい子はそこで改名します）
      SSID : $ap_ssid
      PASS : （いま入れた AP パスワード）

  docker グループをこのデスクトップセッションへ反映するため、一度再起動してください。
  再起動しなくてもハブ自体（コンテナ・AP）はもう動いています。
$(wizard_wifi_notice "$repo")

Enterで閉じる
EOF
    read -r -p "" _
}

# フェーズ50 が .kit/preflight.log に残した Wi-Fi の注意(ドングルの取り合い)があれば1行出す。
# 事前点検の WARN は画面に出さない決定だが、これは起動後の不具合につながるので出す。
wizard_wifi_notice() {
    if grep -qF "=== Wi-Fi の注意(50-ap) ===" "$1/.kit/preflight.log" 2>/dev/null; then
        echo "  ⚠ Wi-Fi の注意が出ています。ログを確認してください: $1/.kit/preflight.log"
    fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    case "${1:-}" in
        --sync-psk-to-etc)
            wizard_sync_psk_to_etc "${KIT_JOIN:?KIT_JOIN が空です}" \
                "${ETC_SECRETS:-/etc/presence-logger/secrets.env}"
            ;;
        *)
            main "$@"
            ;;
    esac
fi
