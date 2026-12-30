#!/usr/bin/env bash
# setup-children-wizard.sh — デスクトップの「子をこのハブへ付ける」から呼ばれる対話。
#
# ブラウザは使わない。樹形図で答え、既存の子の引っ越しか新規クローン増設かを選ぶ。
set -uo pipefail

CHILD_WIZARD_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHILD_WIZ_BACK='__WIZ_BACK__'
# shellcheck source=scripts/lib/site-env.sh
source "$CHILD_WIZARD_REPO/scripts/lib/site-env.sh"
# shellcheck source=scripts/prepare-child-sd.sh
source "$CHILD_WIZARD_REPO/scripts/prepare-child-sd.sh"

children_wizard_is_back() {
    [ "${1:-}" = "$CHILD_WIZ_BACK" ]
}

children_cli() {
    PYTHONPATH="$CHILD_WIZARD_REPO${PYTHONPATH:+:$PYTHONPATH}" \
        python3 -m fleet_ui.child_cli "$@"
}

# 選択肢の 4 区分(引き継ぐ/消える/変わる/変わらない)。文言の定義は
# scripts/lib/choice_effects.py の 1 か所。件数は child_reset の plan で実測できたものだけ
# (--counts に reset-plan の JSON を渡す)。測れなければ「件数は確認できません」。
children_effects() {
    python3 "$CHILD_WIZARD_REPO/scripts/lib/choice_effects.py" "$@"
}

# 質問文と既定値は choice_effects.py の QUESTIONS が 1 か所の定義(準備の案内も同じ定義から作る)。
# 使い方: children_q_ask <質問ID> [key=value ...] / children_q_yn <質問ID> [key=value ...]
children_q_ask() {
    local id="${1:?}"
    shift
    children_ask "$(children_effects question "$id" "$@")" "$(children_effects default "$id" "$@")"
}

children_q_yn() {
    local id="${1:?}"
    shift
    children_ask_yn "$(children_effects question "$id" "$@")" "$(children_effects default "$id" "$@")"
}

# 選択肢の見出し(定義の title)と 4 区分を続けて見せる。Y/N の答えごとの違いを質問の前に見せるのに使う。
children_show_effects() {
    local id
    for id in "$@"; do
        echo "  $(children_effects title "$id")"
        children_effects show "$id"
    done
}

# reset-plan の JSON から項目を取り出す。ok は 1/0、total は数字か unknown(測れない)。
children_plan_field() {
    local field="${1:?}"
    python3 -c '
import json, sys
f = sys.argv[1]
try:
    d = json.load(sys.stdin)
except ValueError:
    d = {}
if f == "ok":
    print(1 if d.get("ok") else 0)
elif f == "total":
    t = d.get("total")
    print("unknown" if t is None else t)
elif f == "verdict":
    print(d.get("verdict") or "unknown")
elif f == "message":
    print(d.get("message") or "")
elif f == "hub_ssid":
    print(d.get("hub_ssid") or d.get("factory_ssid") or "")
' "$field"
}

children_wizard_validate_kind() {
    case "${1:-}" in
        1|2) return 0 ;;
        *)
            echo "1 / 2 で選んでください" >&2
            return 1
            ;;
    esac
}

children_wizard_validate_keep_path() {
    case "${1:-}" in
        1|2) return 0 ;;
        *)
            echo "1 / 2 で選んでください" >&2
            return 1
            ;;
    esac
}

# 旧名。テストと呼び出しの互換用。
children_wizard_validate_mode() {
    children_wizard_validate_keep_path "$@"
}

children_wizard_validate_old_host() {
    PYTHONPATH="$CHILD_WIZARD_REPO${PYTHONPATH:+:$PYTHONPATH}" python3 -c \
        'import sys; from fleet_ui.migrate import validate_old_host
e = validate_old_host(sys.argv[1])
if e:
    print(e, file=sys.stderr)
    sys.exit(1)
' "$1"
}

children_reply_is_back() {
    case "${1:-}" in
        0|戻る|"<<") return 0 ;;
        *) return 1 ;;
    esac
}

children_ask() {
    local prompt="$1" default="${2:-}" reply
    if [ -n "$default" ]; then
        read -r -p "$prompt [$default] (0=戻る): " reply || return 1
    else
        read -r -p "$prompt (0=戻る): " reply || return 1
    fi
    if children_reply_is_back "$reply"; then
        printf '%s\n' "$CHILD_WIZ_BACK"
        return 0
    fi
    if [ -n "$default" ]; then
        printf '%s\n' "${reply:-$default}"
    else
        printf '%s\n' "$reply"
    fi
}

# 0=yes  1=no  2=戻る
children_ask_yn() {
    local prompt="$1" default="${2:-N}" reply
    read -r -p "$prompt [$default] (0=戻る): " reply || return 1
    if children_reply_is_back "$reply"; then
        return 2
    fi
    reply="${reply:-$default}"
    [[ "$reply" =~ ^[yY] ]]
}

children_json_entries() {
    python3 -c 'import json,sys; d=json.load(sys.stdin); print("\n".join(c.get("entry","") for c in d.get("children") or [] if c.get("entry")))'
}

children_json_message() {
    python3 -c '
import json, sys
d = json.load(sys.stdin)
msg = d.get("message") or ""
if not d.get("ok"):
    print(msg or "失敗しました", file=sys.stderr)
    sys.exit(1)
print(msg or "完了")
'
}

children_wizard_validate_sd_root() {
    local r="${1:-}"
    case "$r" in
        /*) ;;
        *)
            echo "マウント先は絶対パスで指定してください" >&2
            return 1
            ;;
    esac
    case "$r" in
        *..*|*[\'\"$\`\;]*)
            echo "マウント先に使えない文字があります" >&2
            return 1
            ;;
    esac
    return 0
}

children_wizard_show_hub() {
    local st ssid pubkey
    st="$(children_cli status)" || true
    ssid="$(printf '%s\n' "$st" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("ap_ssid") or "")')"
    pubkey="$(printf '%s\n' "$st" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("pubkey") or "")')"
    if [ -n "$ssid" ]; then
        echo "このハブの AP 名: $ssid"
    fi
    if [ -n "$pubkey" ]; then
        echo "このハブの公開鍵:"
        echo "$pubkey"
    else
        echo "このハブに SSH 公開鍵がありません。先に ssh-keygen -t ed25519 を実行してください。" >&2
        return 1
    fi
}

children_wizard_from_old_parent() {
    local old_host payload entries entry yn rc failed=0 plan total qid verdict judged hub_ssid site mode
    children_wizard_show_hub || return 1
    echo
    while true; do
        old_host="$(children_q_ask old_host)" || return 1
        children_wizard_is_back "$old_host" && return 2
        children_wizard_validate_old_host "$old_host" && break
    done
    echo
    echo "先に、このハブから旧親へ公開鍵を1回入れてください:"
    echo "  ssh-copy-id -i ~/.ssh/id_ed25519.pub pi@$old_host"
    children_q_yn old_key_done
    rc=$?
    [ "$rc" -eq 2 ] && return 2
    if [ "$rc" -ne 0 ]; then
        echo "鍵を入れてから、もう一度このアイコンを開いてください。"
        return 1
    fi
    echo
    echo "旧親の子一覧を取っています…"
    payload="$(children_cli list "$old_host")" || true
    if ! printf '%s\n' "$payload" | python3 -c 'import json,sys; sys.exit(0 if json.load(sys.stdin).get("ok") else 1)'; then
        printf '%s\n' "$payload" | children_json_message >&2
        return 1
    fi
    entries="$(printf '%s\n' "$payload" | children_json_entries)"
    if [ -z "$entries" ]; then
        echo "旧親の一覧は空です。"
        return 0
    fi
    echo "移す子（ホスト名と局番号はそのまま）:"
    printf '%s\n' "$entries" | sed 's/^/  - /'
    echo
    # 別の拠点か、は「工場のWi-Fi名が違うか」で決める。旧親の設定を読んで、質問なしで自動で比べる。
    judged="$(children_cli judge-site "$old_host")" || true
    verdict="$(printf '%s\n' "$judged" | children_plan_field verdict)"
    hub_ssid="$(printf '%s\n' "$judged" | children_plan_field hub_ssid)"
    printf '%s\n' "$judged" | children_plan_field message
    while IFS= read -r entry <&3; do
        [ -n "$entry" ] || continue
        site="$verdict"
        if [ "$site" = "unknown" ]; then
            # 自動で判定できないときだけ、子のSDと同じ質問を1問する
            if [ -z "$hub_ssid" ]; then
                echo "$entry: このハブの工場Wi-Fi名(site.env の FACTORY_SSID)が読めないので、移しません(何も変えていません)。" >&2
                failed=1
                continue
            fi
            children_show_effects sd_same sd_other
            children_q_yn site_same "ssid=$hub_ssid"
            yn=$?
            [ "$yn" -eq 2 ] && return 2
            if [ "$yn" -eq 0 ]; then site=same; else site=different; fi
        fi
        # 実行の前に、子に溜まった未送信の記録の件数と対象を実測して見せる(何も変えない)。
        plan="$(children_cli reset-plan "$old_host" "$entry")" || true
        echo "$entry:"
        if [ "$site" = "same" ]; then
            printf '%s\n' "$plan" | children_effects show old_parent_same --counts -
            qid=old_move
            mode=--keep-unsent
        else
            if [ "$(printf '%s\n' "$plan" | children_plan_field ok)" != "1" ]; then
                printf '%s\n' "$plan" | children_json_message >&2
                echo "  $entry は未送信の記録を確認できないので、移しません(何も変えていません)。" >&2
                failed=1
                continue
            fi
            total="$(printf '%s\n' "$plan" | children_plan_field total)"
            printf '%s\n' "$plan" | children_effects show old_parent_other --counts -
            printf '%s\n' "$plan" | children_effects files --counts -
            printf '  %s\n' "$(printf '%s\n' "$plan" | children_effects discard-sentence --counts -)"
            if [ "$total" = "0" ]; then qid=old_move; else qid=old_move_erase; fi
            mode=--discard-unsent
        fi
        children_q_yn "$qid" "entry=$entry"
        yn=$?
        if [ "$yn" -eq 2 ]; then
            return 2
        fi
        if [ "$yn" -eq 0 ]; then
            echo "移しています（AP に現れるまで数分かかることがあります）…"
            if ! children_cli take "$old_host" "$entry" "$mode" | children_json_message; then
                echo "この子の付け替えは失敗しました。残りの子は続けます。" >&2
                echo "  子がこのハブの AP に居るなら、終わったあと 1 → 2 で取り込んでください。" >&2
                failed=1
            fi
        else
            echo "  スキップ: $entry"
        fi
    done 3<<< "$entries"
    return "$failed"
}

children_wizard_find_sd_root() {
    child_sd_find_root /media || child_sd_find_root /mnt
}

children_wizard_wait_for_child_sd() {
    local root
    # SD は挿すと自動で開く(フェーズ75)ので、挿し直しや待ちの質問はしない。見つからなければ案内して終わる。
    root="$(children_wizard_find_sd_root)" && {
        printf '%s\n' "$root"
        return 0
    }
    echo >&2
    echo "カードの中身がまだ見えません。" >&2
    echo "  ・カードリーダのランプは点いていますか" >&2
    echo "  ・デスクトップにカードのアイコンやフォルダは出ましたか（中身は触らなくてよい）" >&2
    echo "  ・ハブ用ではなく、子ラズパイをコピーしたカードですか" >&2
    echo "  ・自動で開かないときは、ファイルマネージャでカードを一度クリックして開いてください（手動マウント）" >&2
    echo "まだ見つかりません。カードを挿したまま、もう一度このアイコンを開いてください。" >&2
    return 1
}

# children_wizard_write_sd [move|clone]
#   move : 引っ越し①(1 → 1)。「同じ工場Wi-Fiの拠点で動いていましたか?」を1問聞き、Y なら未送信の記録を引き継ぎ、N なら消す。
#   clone: 増設。クローン元の未送信の記録は常に消す(質問なし)。
children_wizard_write_sd() {
    local kind="${1:-move}" root pub ssid rc st hub_ssid carry=0
    children_wizard_show_hub || return 1
    echo
    echo "クローンした子ラズパイの SD カードを、USB カードリーダに挿してください。"
    echo "デスクトップにカードのフォルダが開いても、中身を触る必要はありません。"
    echo "カードがどこに付いたかは聞かず、こちらで探します。"
    children_q_yn sd_inserted
    rc=$?
    [ "$rc" -eq 2 ] && return 2
    if [ "$rc" -ne 0 ]; then
        echo "挿してから、もう一度このアイコンを開いてください。"
        return 1
    fi
    root="$(children_wizard_wait_for_child_sd)" || return $?
    children_wizard_validate_sd_root "$root" || return 1
    if [ "$kind" = "move" ]; then
        # 別の拠点かは「工場のWi-Fi名が違うか」で決める。SDの上の設定は読まず、利用者に1問だけ聞く。
        st="$(children_cli status)" || true
        hub_ssid="$(printf '%s\n' "$st" | children_plan_field hub_ssid)"
        if [ -z "$hub_ssid" ]; then
            echo "このハブの工場Wi-Fi名(site.env の FACTORY_SSID)が読めません。SD には何も書いていません。" >&2
            return 1
        fi
        echo
        children_show_effects sd_same sd_other
        children_q_yn site_same "ssid=$hub_ssid"
        rc=$?
        [ "$rc" -eq 2 ] && return 2
        [ "$rc" -eq 0 ] && carry=1
    fi
    pub="${HOME}/.ssh/id_ed25519.pub"
    ssid="$(grep -E '^AP_SSID=' "$CHILD_WIZARD_REPO/.kit/ap-join.env" 2>/dev/null | head -1 | cut -d= -f2-)"
    if [ -z "$ssid" ] || ! grep -q '^WIFI_AP_PSK=.' "$CHILD_WIZARD_REPO/.kit/ap-join.env" 2>/dev/null; then
        echo ".kit/ap-join.env が読めません。ハブ初期設定が済んでいるか確認してください。" >&2
        return 1
    fi
    echo "カードが見つかりました。このハブの鍵と Wi-Fi（$ssid）を書きます。"
    echo "名前と局番号はそのままです。"
    echo "書き込みが終わるまで、カードは外さないでください。画面に「外してよい」と出るのを待ちます。"
    # PSK もパスも bash -c に埋め込まない。prepare-child-sd.sh が ap-join.env を読む。
    # 消去の確認を省く CHILD_SD_RESET_YES は、利用者が明示したときだけ引き継ぐ。
    # 引き継ぐ(carry)ときは CHILD_SD_CARRY_OVER=1 を付け、未送信の記録に触れない。
    sudo env CHILD_SD_PUBKEY="$pub" HOME="$HOME" CHILD_SD_CARRY_OVER="$carry" \
        ${CHILD_SD_RESET_YES:+CHILD_SD_RESET_YES="$CHILD_SD_RESET_YES"} \
        bash "$CHILD_WIZARD_REPO/scripts/prepare-child-sd.sh" "$root" || return 1
    echo
    echo "書き終わりました。画面に「外してよい」と出ていることを確かめてから、カードを外して子ラズパイに挿し、電源を入れてください。"
}

children_wizard_adopt_on_ap() {
    local payload ip host ok failed=0 yn plan
    echo "このハブの AP に居る未登録の子を探します…"
    payload="$(children_cli candidates)" || true
    python3 -c 'import json,sys; d=json.load(sys.stdin); rows=d.get("candidates") or []; sys.exit(0 if rows else 1)' <<<"$payload" || {
        echo "未登録の端末はまだ見えません。子の電源と AP を確認してから、もう一度選んでください。"
        return 1
    }
    python3 -c '
import json,sys
d=json.load(sys.stdin)
for c in d.get("candidates") or []:
    extra = c.get("hostname") or ("鍵なし" if not c.get("ssh_ok") else "")
    print("%s %s %s" % (c.get("ip") or "", c.get("mac") or "", extra))
' <<<"$payload"
    echo
    while IFS=$'\t' read -r ip host ok <&3; do
        [ -n "$ip" ] || continue
        if [ "$ok" != "1" ]; then
            echo "$ip はこのハブの鍵では SSH できません。先に SD へ鍵を書いてください。"
            continue
        fi
        echo "${host:-$ip}:"
        # 取り込みでは消さない。いまの未送信の件数だけ実測して見せる(測れなければ「件数は確認できません」)。
        plan="$(children_cli reset-plan --direct "$ip")" || true
        printf '%s\n' "$plan" | children_effects show path_adopt --counts -
        children_q_yn adopt_yes "name=${host:-$ip}"
        yn=$?
        if [ "$yn" -eq 2 ]; then
            return 2
        fi
        if [ "$yn" -eq 0 ]; then
            if ! children_cli adopt "$ip" | children_json_message; then
                echo "取り込みに失敗しました。" >&2
                failed=1
            fi
        fi
    done 3< <(python3 -c '
import json,sys
d=json.load(sys.stdin)
for c in d.get("candidates") or []:
    print("%s\t%s\t%s" % (c.get("ip") or "", c.get("hostname") or "", "1" if c.get("ssh_ok") else "0"))
' <<<"$payload")
    return "$failed"
}

children_wizard_register_new() {
    local payload ip mac host ok failed=0 suggest name rc yn plan total qid
    echo "新しい子は、このハブの AP に繋いでから登録します。"
    echo "SD クローンなら、先にこのハブの鍵と AP を SD へ書いておいてください。"
    echo "登録するとホスト名が変わり、局番号は空になります。"
    echo
    echo "先にクローンSDへ鍵と AP を書く場合(Y)と、書かない場合(N)で、次のようになります。"
    children_show_effects clone_sd_yes clone_sd_no
    echo
    children_q_yn clone_write_sd
    rc=$?
    [ "$rc" -eq 2 ] && return 2
    if [ "$rc" -eq 0 ]; then
        children_wizard_write_sd clone || return $?
        echo
        children_q_yn clone_powered
        rc=$?
        [ "$rc" -eq 2 ] && return 2
        if [ "$rc" -ne 0 ]; then
            echo "起動したら、もう一度このアイコンを開いて 2 を選んでください。"
            return 1
        fi
    fi
    echo "このハブの AP に居る未登録の子を探します…"
    payload="$(children_cli candidates)" || true
    python3 -c 'import json,sys; d=json.load(sys.stdin); rows=d.get("candidates") or []; sys.exit(0 if rows else 1)' <<<"$payload" || {
        echo "未登録の端末はまだ見えません。子の電源と AP を確認してから、もう一度選んでください。"
        return 1
    }
    python3 -c '
import json,sys
d=json.load(sys.stdin)
for c in d.get("candidates") or []:
    extra = c.get("hostname") or ("鍵なし" if not c.get("ssh_ok") else "")
    print("%s %s %s" % (c.get("ip") or "", c.get("mac") or "", extra))
' <<<"$payload"
    echo
    echo "新しい名前の既定は「このハブのホスト名-001」のように3桁です。Enter ならそのまま。"
    suggest="$(children_cli suggest | python3 -c 'import json,sys; print(json.load(sys.stdin).get("hostname") or "child-001")')"
    while IFS=$'\t' read -r ip mac host ok <&3; do
        [ -n "$ip" ] || continue
        if [ "$ok" != "1" ]; then
            echo "$ip はこのハブの鍵では SSH できません。先に SD へ鍵を書いてください。"
            continue
        fi
        # 改名の前に、クローン元から持ち越した未送信の記録を消す。実行の前に件数を実測して見せる。
        plan="$(children_cli reset-plan --direct "$ip")" || true
        echo "${host:-$ip}:"
        printf '%s\n' "$plan" | children_effects show kind_new --counts -
        printf '%s\n' "$plan" | children_effects files --counts -
        total="$(printf '%s\n' "$plan" | children_plan_field total)"
        printf '  %s\n' "$(printf '%s\n' "$plan" | children_effects clone-sentence --counts -)"
        if [ "$total" = "0" ]; then
            qid=register_yes
        else
            qid=register_yes_erase
        fi
        while true; do
            children_q_yn "$qid" "name=${host:-$ip}"
            yn=$?
            if [ "$yn" -eq 2 ]; then
                return 2
            fi
            if [ "$yn" -ne 0 ]; then
                break
            fi
            name="$(children_q_ask register_name "suggest=$suggest")" || return 1
            if children_wizard_is_back "$name"; then
                continue
            fi
            if ! children_cli register "$ip" "$mac" "$name" | children_json_message; then
                echo "登録に失敗しました。" >&2
                failed=1
            else
                suggest="$(children_cli suggest | python3 -c 'import json,sys; print(json.load(sys.stdin).get("hostname") or "child-001")')"
            fi
            break
        done
    done 3< <(python3 -c '
import json,sys
d=json.load(sys.stdin)
for c in d.get("candidates") or []:
    print("%s\t%s\t%s\t%s" % (c.get("ip") or "", c.get("mac") or "", c.get("hostname") or "", "1" if c.get("ssh_ok") else "0"))
' <<<"$payload")
    return "$failed"
}

children_wizard_keep_identity() {
    local path rc
    while true; do
        echo "既存の子はホスト名と局番号を残します。"
        echo
        # 旧親から移す道(children_wizard_from_old_parent)は、メニューから外してある(関数は残す)。
        echo "  1) $(children_effects title path_sd)"
        children_effects show path_sd
        echo "  2) $(children_effects title path_adopt)"
        children_effects show path_adopt
        echo
        path="$(children_q_ask keep_path)" || return 1
        children_wizard_is_back "$path" && return 2
        children_wizard_validate_keep_path "$path" || continue
        echo
        case "$path" in
            1)
                children_wizard_write_sd
                rc=$?
                [ "$rc" -eq 2 ] && continue
                [ "$rc" -eq 0 ] || return "$rc"
                echo
                children_q_yn powered_adopt
                rc=$?
                [ "$rc" -eq 2 ] && continue
                if [ "$rc" -eq 0 ]; then
                    children_wizard_adopt_on_ap
                    rc=$?
                    [ "$rc" -eq 2 ] && continue
                    return "$rc"
                fi
                echo "起動したら、もう一度このアイコンを開いて、1 → 2 を選んでください。"
                return 0
                ;;
            2)
                children_wizard_adopt_on_ap
                rc=$?
                [ "$rc" -eq 2 ] && continue
                return "$rc"
                ;;
        esac
    done
}

main() {
    echo "このハブへ子Pi を付けます。"
    echo
    # 最初の質問の前に「始める前に準備するもの」を見せる(質問と同じ定義から作る)。止まるのはここ1回だけ。
    children_effects guide
    read -r -p "準備できたら Enter " _ || true
    echo
    echo "間違えたら 0 で直前の質問に戻れます。"
    echo
    echo "  1) $(children_effects title kind_move)"
    children_effects show kind_move
    echo "  2) $(children_effects title kind_new)"
    children_effects show kind_new
    echo
    local kind rc=0
    while true; do
        kind="$(children_q_ask kind)" || return 1
        children_wizard_is_back "$kind" && continue
        children_wizard_validate_kind "$kind" || continue
        echo
        case "$kind" in
            1) children_wizard_keep_identity; rc=$? ;;
            2) children_wizard_register_new; rc=$? ;;
        esac
        [ "$rc" -eq 2 ] && continue
        break
    done
    echo
    if [ "$rc" -ne 0 ]; then
        echo "途中で失敗しました。上のメッセージを確認してください。"
        echo "Enterで閉じる"
        read -r -p "" _ || true
        return "$rc"
    fi
    echo "終わりです。Enterで閉じる"
    read -r -p "" _ || true
}

[[ "${BASH_SOURCE[0]}" == "$0" ]] && main "$@"
