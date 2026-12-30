#!/usr/bin/env bash
# 50-ap.sh — 子Pi 用の AP を立てる。実処理は既存の setup-dongle-ap.sh に任せ、
# ここは site.env の値を環境変数として渡すことと、同一SSID の重複検出を担う。
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$HERE/../.." && pwd)"
# shellcheck source=scripts/lib/site-env.sh
source "$REPO_DIR/scripts/lib/site-env.sh"
# shellcheck source=scripts/lib/ap-subnet.sh
source "$REPO_DIR/scripts/lib/ap-subnet.sh"
# shellcheck source=scripts/lib/wifi-role.sh
source "$REPO_DIR/scripts/lib/wifi-role.sh"

ap_own_connection_active() {
    nmcli -t -f NAME connection show --active 2>/dev/null \
        | grep -qFx "${AP_SSID}-ap"
}

ap_duplicate_ssid_present() {
    local ssid="${1:-$AP_SSID}"
    nmcli -t -f SSID,SIGNAL,SECURITY dev wifi list 2>/dev/null \
        | cut -d: -f1 | grep -qFx "$ssid"
}

ap_apply_explicit_address() {
    nmcli connection modify "${AP_SSID}-ap" ipv4.addresses "${AP_GW_IP}/24" || return 1
    nmcli connection up "${AP_SSID}-ap" || return 1
    return 0
}

# setup-dongle-ap.sh は ipv4.method shared を使うため、GW IP は NetworkManager が
# 既定の 10.42.0.1/24 を自動で付ける。それ以外にするには ipv4.addresses の
# 明示指定が要る(既定以外は、自機の別経路と重なる現場だけ。子の送り先は
# 付け替えツールが揃える)。
ap_needs_explicit_address() {
    [ "${AP_GW_IP:-10.42.0.1}" != "10.42.0.1" ]
}

# UFI_CONN は空で渡す。setup-dongle-ap.sh は UFI_CONN の接続の autoconnect を
# 切る(ドングルを子機にしていた旧構成向け)。以前は HOME_SSID を渡していたため、
# F66 に繋いだ新機が再起動後に F66 へ戻らず、遠隔から触れなくなっていた。
ap_env_args() {
    printf 'AP_IF=%s\n'      "$AP_IF"
    printf 'AP_SSID=%s\n'    "$AP_SSID"
    printf 'AP_BAND=%s\n'    "$AP_BAND"
    printf 'AP_CHANNEL=%s\n' "$AP_CHANNEL"
    printf 'UFI_CONN=\n'
    printf 'AP_CONN=%s-ap\n' "$AP_SSID"
}

# --- ドングルの取り合い(2026-11-12 実機事故の再発防止) -------------------------
# 再起動後、ドングルが「普通のWi-Fiの接続」に先に取られ、AP が上がらず、
# mosquitto の公開(10.42.0.1:1883)が成り立たず bridge が再起動ループになった。
# 1) AP の接続に高い autoconnect-priority を付ける(他の普通の接続より必ず先)。
# 2) 取り合いになりうる接続を点検して警告する。直しはしない(利用者の接続を
#    黙って変えない)。

AP_AUTOCONNECT_PRIORITY="${AP_AUTOCONNECT_PRIORITY:-100}"
AP_WIFI_LOG_BEGIN="=== Wi-Fi の注意(50-ap) ==="
AP_WIFI_LOG_END="=== /Wi-Fi の注意 ==="

# 冪等: 既に付いていても同じ値に揃う。
ap_set_priority() {
    if ! nmcli connection modify "${AP_SSID}-ap" \
            connection.autoconnect-priority "$AP_AUTOCONNECT_PRIORITY"; then
        echo "✖ ${AP_SSID}-ap の自動接続の優先度を設定できませんでした。" >&2
        echo "  再起動で他の Wi-Fi 接続にドングルを取られ、AP が上がらないことがあります。" >&2
        return 1
    fi
}

# nmcli のターミナル出力(-t)は ':' と '\' を '\' で退避する。元の文字へ戻す。
_ap_unescape() {
    local s="$1" out="" c
    while [ -n "$s" ]; do
        c="${s:0:1}"; s="${s:1}"
        if [ "$c" = "\\" ] && [ -n "$s" ]; then c="${s:0:1}"; s="${s:1}"; fi
        out+="$c"
    done
    printf '%s' "$out"
}

# コピーしてそのまま使えるよう、名前を二重引用符の中で安全な形にする。
_ap_dq() {
    local s="$1"
    s="${s//\\/\\\\}"; s="${s//\"/\\\"}"; s="${s//\$/\\\$}"; s="${s//\`/\\\`}"
    printf '%s' "$s"
}

# 取り合いになりうる接続を1行ずつ出す(読み取りだけ)。
#   出力: 名前<TAB>理由(assigned|unassigned)
# 「AP の無線 \$1 に割り当てられた AP 以外の無線接続」または
# 「割り当てなしで autoconnect=yes の AP 以外の infrastructure 無線接続」。
# 接続ごとの割当・モードは `connection show <名前>` で読む(一覧の -f に
# connection.interface-name は指定できないため)。
# rc: 0=点検できた / 1=nmcli が読めなかった。
ap_wifi_conflicts() {
    local apif="$1" own="${AP_SSID}-ap" list line type auto name detail iface mode
    list="$(nmcli -t -f TYPE,AUTOCONNECT,NAME connection show 2>/dev/null)" || return 1
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        IFS=: read -r type auto name <<<"$line"
        case "$type" in 802-11-wireless|wifi) ;; *) continue ;; esac
        name="$(_ap_unescape "$name")"
        [ "$name" = "$own" ] && continue
        detail="$(nmcli -t -g connection.interface-name,802-11-wireless.mode \
                    connection show "$name" 2>/dev/null)" || return 1
        iface="$(printf '%s\n' "$detail" | sed -n 1p)"
        mode="$(printf '%s\n' "$detail" | sed -n 2p)"
        if [ "$iface" = "$apif" ]; then
            printf '%s\tassigned\n' "$name"
        elif [ -z "$iface" ] && [ "$auto" = yes ] \
                && { [ -z "$mode" ] || [ "$mode" = infrastructure ]; }; then
            printf '%s\tunassigned\n' "$name"
        fi
    done <<<"$list"
    return 0
}

# 警告本文。$1=AP の無線 $2=conflicts(ap_wifi_conflicts の出力) $3=内蔵の実名(無ければ空)
ap_wifi_warning_text() {
    local apif="$1" conflicts="$2" builtin="${3:-}" name why
    echo "⚠ Wi-Fi の注意: 子Pi用の無線($apif)を、ふつうの Wi-Fi 接続に取られるおそれがあります。"
    echo "  このまま再起動すると、ふつうの接続が先に無線を使い、子Pi用の AP(${AP_SSID}-ap)が"
    echo "  上がらないことがあります。AP が上がらないと子Piのデータが届かず、bridge が再起動をくり返します。"
    while IFS=$'\t' read -r name why; do
        [ -n "$name" ] || continue
        if [ "$why" = assigned ]; then
            echo "  ・接続「$name」は $apif に割り当てられています"
        else
            echo "  ・接続「$name」は割り当てなしの自動接続です(どの無線でも使われます)"
        fi
        echo "    直し方(内蔵 Wi-Fi に割り当てる。この接続を使いたい無線に合わせてください):"
        echo "      nmcli connection modify \"$(_ap_dq "$name")\" connection.interface-name ${builtin:-<内蔵Wi-Fiの名前>}"
    done <<<"$conflicts"
    [ -n "$builtin" ] || echo "  (内蔵 Wi-Fi の名前を特定できませんでした。ip link などで内蔵の名前を確かめてください)"
    echo "  この点検は何も変更していません。接続の割当は利用者が決めてください。"
}

# 結果のログ($1)へ、前回の注意ブロックを消してから $2 を追記する($2 が空なら消すだけ)。
ap_wifi_log_write() {
    local log="$1" text="$2" tmp
    [ -n "$log" ] || return 0
    [ -d "$(dirname "$log")" ] || return 0
    if [ -f "$log" ]; then
        tmp="$(awk -v b="$AP_WIFI_LOG_BEGIN" -v e="$AP_WIFI_LOG_END" \
            '$0==b{skip=1} !skip{print} $0==e{skip=0}' "$log")"
        printf '%s\n' "$tmp" | sed '/./,$!d' > "$log.tmp" && cat "$log.tmp" > "$log"
        rm -f "$log.tmp"
    fi
    if [ -n "$text" ]; then
        { echo "$AP_WIFI_LOG_BEGIN"; echo "$(date -Iseconds 2>/dev/null)"; printf '%s\n' "$text"
          echo "$AP_WIFI_LOG_END"; } >> "$log"
    fi
}

# 点検の本体。画面とログに出す。警告があっても rc は 0(フェーズは止めない)。
ap_check_wifi_conflicts() {
    local apif="$1" conflicts text builtin log="${AP_WIFI_LOG:-$REPO_DIR/.kit/preflight.log}"
    if ! conflicts="$(ap_wifi_conflicts "$apif")"; then
        text="⚠ Wi-Fi の注意: 保存済みの Wi-Fi 接続を点検できませんでした(nmcli を読めませんでした)。
  再起動でドングルが他の接続に取られ AP が上がらない事故(2026-11-12)の点検をしていません。
  手で確かめるなら: nmcli -t -f NAME,TYPE,AUTOCONNECT connection show"
    elif [ -n "$conflicts" ]; then
        builtin="$(wifi_role_factory 2>/dev/null)" || builtin=""
        text="$(ap_wifi_warning_text "$apif" "$conflicts" "$builtin")"
    else
        text=""
    fi
    if [ -n "$text" ]; then
        printf '\n%s\n\n' "$text" >&2
    else
        echo "Wi-Fi の取り合いの点検: 問題ありません($apif を先に取る接続はありません)"
    fi
    ap_wifi_log_write "$log" "$text"
    return 0
}

# 何をするかだけを決める: skip(自APが既に動いている) / abort(同じ SSID の
# 他APが見える) / build(作る、または作り直す)。
#
# 強制は引数 --force と環境変数 AP_FORCE=1 のどちらでも受ける。ウィザードの
# 「p: AP パスワードだけやり直す」は AP_FORCE=1 で呼ぶ。以前はこれを見ておらず、
# しかも自APが動いていればスキップしていたので、secrets だけ新しいパスワードに
# なり、実際の AP は古いパスワードのままだった。強制時は動いていても作り直す
# (setup-dongle-ap.sh はプロファイルを消して作り直すので新しい PSK が載る)。
#
# AP_FORCE=1 が越えるのは「自APが動いているからスキップ」だけ。自APが落ちていて
# 同じ SSID が見えるなら、それは別のハブなので止める。同名APの確認まで越えるのは
# 明示の --force だけ。
ap_plan() {
    local rebuild=0 override_dup=0
    if [ "${1:-}" = "--force" ]; then
        rebuild=1
        override_dup=1
    elif [ "${AP_FORCE:-}" = "1" ]; then
        rebuild=1
    fi
    if ap_own_connection_active; then
        if [ "$rebuild" = 1 ]; then echo build; else echo skip; fi
    elif [ "$override_dup" != 1 ] && ap_duplicate_ssid_present "$AP_SSID"; then
        echo abort
    else
        echo build
    fi
}

main() {
    site_env_require
    # site.env の AP_IF は auto(内蔵以外の無線)か明示の名前。以降は実名で扱う。
    # 内蔵を指していたり、ドングルが無ければここで止まる(名前の入れ替わりを黙って通さない)。
    AP_IF="$(wifi_role_ap)" || return 1
    local owner_file="$REPO_DIR/.kit/ap-nm-uuid" current_uuid current_conn
    if [ -f "$REPO_DIR/.portable-role" ]; then
        current_uuid="$(nmcli -g connection.uuid connection show "${AP_SSID}-ap" 2>/dev/null || true)"
        if [ -n "$current_uuid" ] && { [ ! -f "$owner_file" ] || [ "$(cat "$owner_file")" != "$current_uuid" ]; }; then
            echo '既存の同名AP接続があります。変更せず中止します' >&2; return 1
        fi
        current_conn="$(nmcli -g GENERAL.CONNECTION device show "$AP_IF" 2>/dev/null || true)"
        if [ -n "$current_conn" ] && [ "$current_conn" != -- ] && [ "$current_conn" != "${AP_SSID}-ap" ]; then
            echo 'AP用無線は他の接続で使用中です。変更せず中止します' >&2; return 1
        fi
    fi
    # 起動前に、AP のサブネットがこの機械の別の経路・アドレスと重ならないか確認する。
    # 自APが動いていて skip になる場合も先に通す(既に重なっているなら壊れている最中)。
    # --force / AP_FORCE=1 でも越えない。重なった状態は常に誤り。
    local conflicts
    conflicts="$(ap_subnet_conflicts "${AP_GW_IP:-10.42.0.1}" "$AP_IF")"
    if [ -n "$conflicts" ]; then
        ap_print_overlap_message "$conflicts" "$(ap_suggest_free_gw "$AP_IF")" >&2
        return 1
    fi
    local plan
    plan="$(ap_plan "$@")"
    if [ "$plan" = skip ]; then
        echo "${AP_SSID}-ap は既に起動しています。スキップします"
        # 既存の AP にも優先度を揃え、取り合いの点検をする(冪等)。
        ap_set_priority || return 1
        ap_check_wifi_conflicts "$AP_IF"
        return 0
    fi
    if [ "$plan" = abort ]; then
        cat >&2 <<EOF
⚠ 同じ SSID の AP が既に見えています: $AP_SSID

  このまま起動すると同名の AP が2つになり、子Piがどちらに繋ぐか不定になります
  (DEPLOY.md に記録のある相互切断事故と同じ構図)。

  引っ越しなら、先に旧ハブの AP を落としてください:
      旧ハブで: sudo nmcli connection down ${AP_SSID}-ap
                sudo nmcli connection modify ${AP_SSID}-ap connection.autoconnect no

  増設なら、site.env の AP_SSID を別の値にしてください。

  それでも続けるなら: bash $0 --force
EOF
        return 1
    fi

    local kv
    while IFS= read -r kv; do export "${kv?}"; done < <(ap_env_args)
    bash "${AP_SETUP_SCRIPT:-$REPO_DIR/desktop/presence-tools/setup-dongle-ap.sh}" || return 1
    if [ -f "$REPO_DIR/.portable-role" ]; then
        nmcli -g connection.uuid connection show "${AP_SSID}-ap" > "$owner_file" || return 1
    fi
    ap_set_priority || return 1

    if ap_needs_explicit_address; then
        echo "==> AP のゲートウェイIPを $AP_GW_IP に固定"
        ap_apply_explicit_address || return 1
        cat <<EOF

⚠ AP のIPが既定(10.42.0.1)ではありません。
  このハブに付ける子Pi の送信先(~/send_target_config.json の host と
  child-csv-to-mqtt の MQTT_HOST)は、「子をこのハブへ付ける」「子SDをこのハブ用にする」が
  $AP_GW_IP に揃えます。既に付いている子は次で揃えてください:
      python3 -m fleet_ui.child_cli align
EOF
    fi

    # 取り合いの点検。起動の確認で止まる前に出す(止まる原因がこれのことが多い)。
    ap_check_wifi_conflicts "$AP_IF"

    # 「起動できた」と「効いている」は別物。AP のインターフェースに、予定のアドレスが
    # 実際に付いていることを確認する(既定値のときも)。
    if ! "${AP_SUBNET_IP_CMD:-ip}" -4 -o addr show dev "$AP_IF" \
            | awk '{print $4}' | grep -qFx "${AP_GW_IP}/24"; then
        echo "✖ AP を起動しましたが、$AP_IF に ${AP_GW_IP}/24 が付いていません。" >&2
        echo "  子Pi はこのハブに繋がりません。nmcli connection show ${AP_SSID}-ap を確認してください。" >&2
        return 1
    fi
}

[[ "${BASH_SOURCE[0]}" == "$0" ]] && main "$@"
