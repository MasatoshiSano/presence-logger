#!/usr/bin/env bash
# copy-hub-from-usb.sh — USB キットをこの Pi のホームへコピーし、初期設定アイコンを置く。
#
# コピーの後、画面で操作しているときは事前点検をしてから、ハブ初期設定をそのまま始める
# （COPY_NO_WIZARD=1 で止められる）。点検の BLOCK（と / の空き 6.5GiB 未満）だけ止め、
# WARN は画面に出さず $dest/.kit/preflight.log に残す。
# オフライン部品(.kit/offline)が入った USB では、コピー直後にコピー先で sha256sum -c を実行し、
# USB の読み取りエラー・途中で抜いた等をその場で止める。
# USB 上では copy-to-this-pi.sh という名前でも同じファイル。
# FAT は実行ビットを落とすので、必ず `bash このファイル` で呼ぶ。
set -uo pipefail

COPY_HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# USB 上ではキット直下、リポジトリでは scripts/ 配下。
if [ -f "$COPY_HERE/lib/kit-copy.sh" ]; then
    # shellcheck source=scripts/lib/kit-copy.sh
    source "$COPY_HERE/lib/kit-copy.sh"
elif [ -f "$COPY_HERE/scripts/lib/kit-copy.sh" ]; then
    # shellcheck source=scripts/lib/kit-copy.sh
    source "$COPY_HERE/scripts/lib/kit-copy.sh"
elif [ -f "$COPY_HERE/payload/presence-logger/scripts/lib/kit-copy.sh" ]; then
    # shellcheck source=scripts/lib/kit-copy.sh
    source "$COPY_HERE/payload/presence-logger/scripts/lib/kit-copy.sh"
fi

copy_find_kit() {
    local root="${1:-/media}"
    local origin
    origin="$(find "$root" -maxdepth 5 -type f -path '*/presence-hub-kit/.kit/origin.env' 2>/dev/null | head -1 || true)"
    [ -n "$origin" ] || return 1
    dirname "$(dirname "$origin")"
}

copy_fix_permissions() {
    local dest="$1" user="${2:-}"
    find "$dest" -type f \( -name '*.sh' -o -name '*.desktop' -o -name '*.py' \) \
        -exec chmod a+x {} + 2>/dev/null || true
    if [ -n "$user" ] && [ "$(id -u)" -eq 0 ]; then
        chown -R "$user:$user" "$dest"
    fi
}

copy_trust_desktop() {
    local f="$1"
    chmod a+x "$f" 2>/dev/null || true
    if command -v gio >/dev/null 2>&1; then
        gio set "$f" metadata::trusted true 2>/dev/null || true
    fi
}

copy_install_setup_icon() {
    local dest="$1" desk="$2"
    local tmpl="$dest/desktop/launchers/ハブ初期設定.desktop"
    mkdir -p "$desk"
    if [ ! -f "$tmpl" ]; then
        echo "ハブ初期設定.desktop がキットにありません" >&2
        return 1
    fi
    sed -e "s|__REPO_DIR__|$dest|g" -e "s|__TOOLS_DIR__|$desk/presence-tools|g" \
        "$tmpl" > "$desk/ハブ初期設定.desktop"
    copy_trust_desktop "$desk/ハブ初期設定.desktop"
}

# $1: コピー先。無い・空・presence-logger なら 0。別物なら理由を出して 1。
# 印は preflight_repo_verdict と同じ3点（docker-compose.yml / services/bridge / scripts/bootstrap-hub.sh）。
copy_dest_verdict() {
    local dir="$1" listing
    [ -e "$dir" ] || [ -L "$dir" ] || return 0
    if [ -d "$dir" ]; then
        # 列挙に失敗した（権限なし等）ときの空出力を「空」と読まない。
        if ! listing="$(ls -A "$dir" 2>/dev/null)"; then
            echo "❌ $dir の中身を確認できません（読み取り権限がありません）" >&2
            echo "   別のアプリが入っているかもしれないので、何もせずに止めました。権限を確認して、もう一度開いてください。" >&2
            return 1
        fi
        [ -n "$listing" ] || return 0
    fi
    if [ -e "$dir/docker-compose.yml" ] && [ -e "$dir/services/bridge" ] \
        && [ -e "$dir/scripts/bootstrap-hub.sh" ]; then
        return 0
    fi
    listing="$(ls -A "$dir" 2>/dev/null | head -5 | tr '\n' ' ')"
    echo "❌ $dir に presence-logger ではない中身があります（先頭: $listing）" >&2
    echo "   コピーすると元のアプリのファイルと混ざるので、何もせずに止めました。" >&2
    echo "   別の場所へ退避してから、もう一度「このUSBからコピー」を開いてください。" >&2
    return 1
}

copy_is_interactive() {
    case "${COPY_FORCE_TTY:-}" in
        1) return 0 ;;
        0) return 1 ;;
    esac
    [ -t 0 ] && [ -t 1 ]
}

# 利用者本人として argv を実行する前置きを、1行に1語で出す（純粋関数）。
# $1: 今の uid  $2: 利用者  $3: 利用者のホーム
copy_as_user_prefix() {
    local uid="$1" user="$2" home="$3"
    if [ "$uid" -eq 0 ] && [ "$user" != "root" ]; then
        printf '%s\n' runuser -u "$user" -- env \
            -u SUDO_USER -u SUDO_UID -u SUDO_GID -u SUDO_COMMAND \
            "HOME=$home" "USER=$user" "LOGNAME=$user"
    else
        printf '%s\n' env "HOME=$home"
    fi
}

# コピー先の .kit/offline を SHA256SUMS で照合する。USB の読み取りエラーや途中で抜いた場合、
# コピーは「成功」に見えて中身が欠けるため、ここで止める。
# $1: コピー先  $2: USB のキット(省略可)
# 0=問題なし or オフライン部品の無いキット  1=欠落・破損・照合表なし(理由を表示)
copy_verify_offline() {
    local dest="$1" src="${2:-}" root="$1/.kit" off="$1/.kit/offline" sums out rc=0 bad n
    # USB にあるのにコピー先に無い = コピー漏れ。どちらにも無ければオンライン前提のキット。
    if [ ! -d "$off" ]; then
        [ -n "$src" ] && [ -d "$src/.kit/offline" ] || return 0
        echo "❌ USB が壊れているか、コピーが途中で止まりました（.kit/offline がコピー先にありません）" >&2
        echo "   USB を挿し直して、もう一度「このUSBからコピー」を開いてください。" >&2
        return 1
    fi
    sums="$off/SHA256SUMS"
    if [ ! -s "$sums" ]; then
        echo "❌ USB が壊れているか、コピーが途中で止まりました（照合表 .kit/offline/SHA256SUMS がありません）" >&2
        echo "   USB を挿し直して、もう一度「このUSBからコピー」を開いてください。" >&2
        return 1
    fi
    out="$(cd "$root" && sha256sum -c "offline/SHA256SUMS" 2>&1)" || rc=$?
    n="$(grep -c ': OK$' <<< "$out" || true)"
    if [ "$rc" -ne 0 ] || [ "${n:-0}" -eq 0 ]; then
        bad="$(grep -v ': OK$' <<< "$out" | head -n 8 || true)"
        echo "❌ USB が壊れているか、コピーが途中で止まりました（照合できたのは ${n:-0} ファイル）" >&2
        [ -z "$bad" ] || { echo "   問題のあるファイル:" >&2; sed 's/^/     ・/' <<< "$bad" >&2; }
        echo "   USB を挿し直して、もう一度「このUSBからコピー」を開いてください（初期設定は始めません）。" >&2
        return 1
    fi
    echo "   ✅ コピーしたファイル ${n} 個を照合しました（欠け・壊れなし）"
}

copy_hub_from_usb() {
    local kit="$1" dest="$2" desk="$3"
    if [ ! -f "$kit/.kit/origin.env" ]; then
        echo "キットではありません（.kit/origin.env が無い）: $kit" >&2
        return 1
    fi
    copy_dest_verdict "$dest" || return 1
    mkdir -p "$dest" "$desk"
    if [ -d "$kit/payload/presence-logger" ]; then
        kit_copy_dir "$kit/payload/presence-logger" "$dest" || return 1
    else
        echo "payload/presence-logger がありません: $kit" >&2
        return 1
    fi
    mkdir -p "$dest/.kit"
    if [ -d "$kit/.kit/offline" ]; then
        echo "   ネット無しで導入するための部品(約1.2GB)をコピーします。USB の速さで数分〜十数分かかります。抜かずにお待ちください…"
    fi
    kit_copy_dir "$kit/.kit" "$dest/.kit" || return 1
    [ ! -d "$kit/.kit/offline" ] || echo "   コピーしたファイルを照合しています（1〜数分）…"
    copy_verify_offline "$dest" "$kit" || return 1
    copy_fix_permissions "$dest"
    echo "✅ $dest へコピーしました"
    echo "   （この時点では AP もコンテナも起動していません）"
    if ! copy_install_setup_icon "$dest" "$desk"; then
        echo "⚠ デスクトップにアイコンを置けませんでした" >&2
        return 1
    fi
}

copy_find_preflight() {
    local kit="$1" dest="$2" f
    if [ -n "${COPY_PREFLIGHT_CMD:-}" ]; then
        [ "$COPY_PREFLIGHT_CMD" = none ] && return 1
        printf '%s\n' "$COPY_PREFLIGHT_CMD"
        return 0
    fi
    for f in "$kit/preflight-new-hub.sh" "$dest/scripts/preflight-new-hub.sh"; do
        if [ -f "$f" ]; then printf '%s\n' "$f"; return 0; fi
    done
    return 1
}

# 点検の出力から、指定した判定（| 区切り。例 "BLOCK"）の項目だけを、補足行つきで取り出す。
# 項目は行頭の [BLOCK] [WARN] ... で始まり、字下げした行が補足。見出し・結論行は捨てる。
copy_preflight_entries() {
    awk -v want="|$2|" '
        /^\[[A-Z]+\]/ { lvl = $1; gsub(/[][]/, "", lvl); keep = (index(want, "|" lvl "|") > 0); if (keep) print; next }
        /^[ \t]/      { if (keep) print; next }
        { keep = 0 }
    ' <<< "$1"
}

# 画面に出す分: 点検の出力から WARN の項目（補足行つき）と「結論:」の行を取り除く。
# WARN は止めない・画面に出さない方針で、「結論」は WARN を了承せよと読めるため。
copy_preflight_screen() {
    awk '
        /^\[WARN\]/        { skip = 1; next }
        /^\[[A-Z]+\]/      { skip = 0; print; next }
        /^[ \t]/           { if (!skip) print; next }
        /^結論:/           { skip = 1; next }
        { skip = 0; print }
    ' <<< "$1"
}

# / の空きが 6.5GiB 未満(本体 5GiB + オフライン部品 1.5GiB)という WARN だけは、画面で止める BLOCK に格上げする（空き不足は
# 途中で詰まって半端な状態になるため）。他の WARN は格上げしない。
# 該当しなければ何も出さない。出すときは BLOCK 項目と同じ形式（補足行つき）。
copy_preflight_disk_block() {
    local line gib need
    line="$(grep -m1 '^\[WARN\] disk:' <<< "$1" || true)"
    [ -n "$line" ] || return 0
    gib="$(sed -n 's/.*空きが *\([0-9][0-9]*\) *GiB.*/\1/p' <<< "$line")"
    if [ -n "$gib" ]; then
        need=$((7 - gib))
        [ "$need" -ge 1 ] || need=1
        printf '[BLOCK] disk: / の空きが %sGiB しかありません（6.5GiB 以上が必要。あと約 %sGiB 足りません）\n' "$gib" "$need"
    else
        printf '[BLOCK] disk: / の空きが 6.5GiB 未満です（6.5GiB 以上が必要です）\n'
    fi
    printf '        イメージの展開で途中で止まり、中途半端な状態になるため、ここで止めました。\n'
    printf '        ごみ箱・ダウンロード・使っていない大きなファイルを消して空きを増やすか、\n'
    printf '        容量の大きい SD カードに入れ替えてから、デスクトップの「ハブ初期設定」をクリックしてください。\n'
}

# 点検の全文を保存する。WARN は画面に出さず、ここに残す（人が了承する関門にはしない）。
# 保存先は $dest/.kit/preflight.log（毎回上書き）。保存できたら COPY_PREFLIGHT_LOG に入れる。
copy_save_preflight_log() {
    local dest="$1" user="$2" out="$3" log="$1/.kit/preflight.log"
    COPY_PREFLIGHT_LOG=""
    mkdir -p "$dest/.kit" 2>/dev/null || return 0
    {
        printf '# 事前点検 %s\n' "$(date -Iseconds)"
        printf '%s\n' "$out"
    } > "$log" 2>/dev/null || return 0
    if [ -n "$user" ] && [ "$(id -u)" -eq 0 ]; then
        chown "$user:$user" "$log" 2>/dev/null || true
    fi
    COPY_PREFLIGHT_LOG="$log"
}

copy_say_preflight_log() {
    [ -n "${COPY_PREFLIGHT_LOG:-}" ] || return 0
    echo "   事前点検の記録（注意事項を含む）: ${COPY_PREFLIGHT_LOG}"
}

# 戻り値: 0=始めてよい  1=始めない（理由は表示済み）
# 止めるのは BLOCK（と、BLOCK に格上げした空き不足）だけ。WARN は画面に出さず、止めず、ログへ。
copy_preflight_gate() {
    local kit="$1" dest="$2" user="$3" home="$4" pf out rc blocks disk
    local -a pre
    COPY_PREFLIGHT_LOG=""
    if ! pf="$(copy_find_preflight "$kit" "$dest")"; then
        echo "   事前点検（preflight-new-hub.sh）がキットに無いため、点検せずに初期設定を始めます。"
        return 0
    fi
    mapfile -t pre < <(copy_as_user_prefix "$(id -u)" "$user" "$home")
    echo "── 事前点検（読み取りのみ）──"
    # コピー直後にオフライン部品を照合済みなので、点検では USB を読み直さない
    out="$(export PREFLIGHT_SKIP_SUMS=1; "${pre[@]}" bash "$pf" 2>&1)"; rc=$?
    copy_save_preflight_log "$dest" "$user" "$out"
    case "$rc" in
        0|2) ;;
        *)
            copy_preflight_screen "$out"
            echo "🛑 事前点検を最後まで実行できませんでした（戻り値 $rc）。初期設定は始めません。"
            echo "   手で bash $pf を実行して確認してから、デスクトップの「ハブ初期設定」をクリックしてください。"
            copy_say_preflight_log
            return 1
            ;;
    esac
    blocks="$(copy_preflight_entries "$out" "BLOCK")"
    disk="$(copy_preflight_disk_block "$out")"
    copy_preflight_screen "$out"
    if [ "$rc" -eq 2 ] || [ -n "$blocks" ] || [ -n "$disk" ]; then
        [ -z "$disk" ] || printf '%s\n' "$disk"
        echo "🛑 事前点検で BLOCK が出たため、初期設定は始めません。"
        echo "   上の [BLOCK] の行を解消してから、デスクトップの「ハブ初期設定」をクリックしてください。"
        echo "   （コピーしたファイルはそのまま残っています。AP もコンテナも起動していません）"
        copy_say_preflight_log
        return 1
    fi
    echo "   BLOCK はありません。続けて初期設定を始めます。"
    return 0
}

# コピーが成功した後に呼ぶ。戻り値は使わない（いつも 0）。
copy_maybe_launch_wizard() {
    local kit="$1" dest="$2" user="$3" home="$4" wrc
    local -a pre cmd
    local click="   デスクトップの「ハブ初期設定」をクリックして設定を始めてください"
    if [ "${COPY_NO_WIZARD:-}" = 1 ] || ! copy_is_interactive; then echo "$click"; return 0; fi
    if [ -f "$dest/.kit/setup-complete" ]; then
        echo "   このハブは設定済みです（$dest/.kit/setup-complete）。自動では始めません。"
        echo "   AP パスワードだけやり直すときは、デスクトップの「ハブ初期設定」から p を選んでください。"
        return 0
    fi
    if [ -z "$user" ] || [ "$user" = root ]; then
        echo "   root で動いているため自動では始めません。pi でログインしてデスクトップの「ハブ初期設定」をクリックしてください。"
        return 0
    fi
    if [ -n "${COPY_WIZARD_CMD:-}" ]; then
        cmd=("$COPY_WIZARD_CMD")
    elif [ -f "$dest/scripts/setup-hub-wizard.sh" ]; then
        cmd=(bash "$dest/scripts/setup-hub-wizard.sh")
    else
        echo "$click"
        return 0
    fi
    copy_preflight_gate "$kit" "$dest" "$user" "$home" || return 0
    echo
    echo "▶ このままハブ初期設定を始めます（ウィンドウを閉じれば中断できます。後でアイコンからやり直せます）"
    mapfile -t pre < <(copy_as_user_prefix "$(id -u)" "$user" "$home")
    ( cd "$dest" && "${pre[@]}" "${cmd[@]}" ); wrc=$?
    if [ "$wrc" -ne 0 ]; then
        echo "⚠ ハブ初期設定は完了していません（戻り値 $wrc）。デスクトップの「ハブ初期設定」からやり直せます。"
    fi
    copy_say_preflight_log
    echo "（もう一度 Enter を押すとこのウィンドウが閉じます）"
    return 0
}

copy_self_kit() {
    local here
    here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    if [ -f "$here/.kit/origin.env" ]; then
        printf '%s\n' "$here"
        return 0
    fi
    return 1
}

main() {
    local kit="${1:-}" dest desk user home
    user="${SUDO_USER:-${USER:-$(id -un)}}"
    home="$(getent passwd "$user" | cut -d: -f6)"
    home="${home:-$HOME}"
    dest="${COPY_DEST:-$home/projects/presence-logger}"
    desk="${COPY_DESKTOP:-$home/Desktop}"

    if [ -z "$kit" ]; then
        kit="$(copy_self_kit || true)"
    fi
    if [ -z "$kit" ]; then
        kit="$(copy_find_kit /media || true)"
    fi
    if [ -z "$kit" ]; then
        kit="$(copy_find_kit /run/media || true)"
    fi
    if [ -z "$kit" ]; then
        echo "USB キットが見つかりません。presence-hub-kit を挿してから再実行してください" >&2
        echo "  手動: bash copy-to-this-pi.sh /media/pi/USB名/presence-hub-kit" >&2
        return 1
    fi
    copy_hub_from_usb "$kit" "$dest" "$desk" || return $?
    copy_maybe_launch_wizard "$kit" "$dest" "$user" "$home"
    return 0
}

[[ "${BASH_SOURCE[0]}" == "$0" ]] && main "$@"
