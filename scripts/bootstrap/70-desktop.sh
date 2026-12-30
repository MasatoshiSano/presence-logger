#!/usr/bin/env bash
# 70-desktop.sh — デスクトップのアイコン一式を配置し、WiFi切替の接続を播種する。
#
# 「信頼して実行」を自動で付け、実行ビットも立てる。手でファイルを開く必要はない。
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$HERE/../.." && pwd)"
ETC_DIR="${ETC_DIR:-/etc/presence-logger}"
# shellcheck source=scripts/lib/site-env.sh
source "$REPO_DIR/scripts/lib/site-env.sh"
# shellcheck source=scripts/copy-hub-from-usb.sh
source "$REPO_DIR/scripts/copy-hub-from-usb.sh"
# shellcheck source=desktop/wifi-switch/switch-wifi.sh
source "$REPO_DIR/desktop/wifi-switch/switch-wifi.sh"

# 切断アイコンの「戻り先」の言い方。HOME_SSID が空(ウィザードで「あとで決める」)でも文が壊れない。
desktop_home_wifi_label() {
    if [ -n "${1:-}" ]; then printf '元のWiFi(%s)' "$1"; else printf '保存済みのWiFi'; fi
}

desktop_render_launcher() {
    local tmpl="$1" conn="$2" ifname="$3" label="$4" warn="$5" tools="$6" admin="$7"
    local warn_arg="" comment="$label に切り替えます"
    if [ "$warn" = "warn" ]; then
        warn_arg=" --warn-disconnect \"$admin\""
        comment="$label に切り替えます（$admin から離れます）"
    fi
    sed -e "s|__LABEL__|$label|g" -e "s|__IFNAME__|$ifname|g" \
        -e "s|__CONN__|$conn|g" -e "s|__TOOLS_DIR__|$tools|g" \
        -e "s|__COMMENT__|$comment|g" -e "s|__WARN_ARG__|$warn_arg|g" "$tmpl"
}

desktop_seed_profile() {
    local conn="$1" ifname="$2" psk_key="$3" secrets="${4:-$ETC_DIR/secrets.env}"
    # フェーズ50 が presence-hub-ap の所有者。psk_key=- は播種しない。
    [ "$psk_key" = "-" ] && return 0
    nmcli -t -f NAME connection show 2>/dev/null | grep -qFx "$conn" && return 0
    local psk; psk="$(grep -E "^$psk_key=" "$secrets" 2>/dev/null | head -1 | cut -d= -f2-)"
    if [ -z "$psk" ]; then
        echo "$psk_key が $secrets にありません。$conn は作成しませんでした" >&2
        return 1
    fi
    nmcli connection add type wifi con-name "$conn" ifname "$ifname" ssid "$conn" \
        802-11-wireless-security.key-mgmt wpa-psk \
        802-11-wireless-security.psk "$psk" \
        connection.autoconnect yes >/dev/null
}

# 旧名(HIME-H-REAP-接続/切断.desktop、connect-/disconnect-hime-h-reap.sh)の片付け。
# 汎用名へ改名したので、配置し直すと旧名のアイコンとスクリプトが重複して残る。
# 消すのは「この展開が作ったと確かめられる旧名」だけで、ユーザー自身のファイルは消さない:
#   - アイコン: 旧名で、かつ Exec が自分の tools ディレクトリの旧スクリプトを指しているもの
#   - スクリプト: 自分の tools ディレクトリにある旧名のうち、今のリポジトリが配っていないもの
#     (改名前のリポジトリでは旧名がまだ配られているので消さない)
desktop_remove_legacy() {
    local desk="$1" tools="$2" repo="$3" icon script
    local -a legacy_scripts=(connect-hime-h-reap.sh disconnect-hime-h-reap.sh)
    for icon in "HIME-H-REAP-接続.desktop" "HIME-H-REAP-切断.desktop"; do
        [ -f "$desk/$icon" ] || continue
        for script in "${legacy_scripts[@]}"; do
            if grep -F "Exec=" "$desk/$icon" | grep -qF "$tools/$script"; then
                rm -f "$desk/$icon"
                echo "旧アイコンを片付けました: $icon"
                break
            fi
        done
    done
    for script in "${legacy_scripts[@]}"; do
        [ -f "$tools/$script" ] || continue
        [ -e "$repo/desktop/presence-tools/$script" ] && continue
        rm -f "$tools/$script"
        echo "旧スクリプトを片付けました: $script"
    done
}

# 旧「フリート管理.desktop」(chromium で localhost:8090 を直に開くもの)を片付ける。
# 「フリート監視.desktop」に改名したため。中身が自分たちの置いたものと確認できるときだけ消し、
# 同じ名前の無関係なファイルは残す。
desktop_remove_stale_fleet_launcher() {
    local old="$1/フリート管理.desktop"
    [ -f "$old" ] || return 0
    if grep -qF 'localhost:8090' "$old"; then
        rm -f "$old"
        echo "旧ランチャー(フリート管理)を片付けました"
    else
        echo "フリート管理.desktop は自分たちのものと確認できないため残しました" >&2
    fi
}

main() {
    if [ -f "$REPO_DIR/.portable-role" ]; then set -e; fi
    site_env_require
    local user="${SUDO_USER:-$USER}" home tools desk
    home="$(getent passwd "$user" | cut -d: -f6)"
    desk="$(runuser -u "$user" -- xdg-user-dir DESKTOP 2>/dev/null || true)"
    case "$desk" in "$home"/*) ;; *) desk="$home/Desktop";; esac
    tools="$desk/presence-tools"

    echo "==> ツール本体を配置"
    install -d -o "$user" -g "$user" "$desk" "$tools" "$desk/WiFi切替"
    cp -r "$REPO_DIR/desktop/presence-tools/." "$tools/"
    cp "$REPO_DIR/desktop/wifi-switch/switch-wifi.sh" "$desk/WiFi切替/"
    chmod +x "$tools"/*.sh "$desk/WiFi切替/switch-wifi.sh"
    chmod +x "$tools"/*.py 2>/dev/null || true

    echo "==> ランチャーを生成"
    local f base
    local home_label; home_label="$(desktop_home_wifi_label "${HOME_SSID:-}")"
    for f in "$REPO_DIR"/desktop/launchers/*.desktop; do
        [ -f "$f" ] || continue
        base="$(basename "$f")"
        # ハブ初期設定はキットのコピー時に置かれる(まだ site.env が無い時点で要る)。
        # フリート管理(ブラウザUI)はターミナルの「子をこのハブへ付ける」に替わった。
        [ "$base" = "ハブ初期設定.desktop" ] && continue
        [ "$base" = "フリート管理.desktop" ] && continue
        sed -e "s|__TOOLS_DIR__|$tools|g" \
            -e "s|__REPO_DIR__|$REPO_DIR|g" \
            -e "s|__HOME_WIFI__|$home_label|g" \
            "$f" > "$desk/$base"
        copy_trust_desktop "$desk/$base"
    done

    [ -f "$REPO_DIR/.portable-role" ] || desktop_remove_stale_fleet_launcher "$desk"

    local conf="$REPO_DIR/wifi-switch.conf"
    if [ -f "$conf" ]; then
        echo "==> WiFi切替のランチャーと接続を用意"
        local conn ifname label warn key
        while IFS='|' read -r conn ifname label warn key; do
            desktop_render_launcher "$REPO_DIR/desktop/wifi-switch/launcher.desktop.tmpl" \
                "$conn" "$ifname" "$label" "$warn" "$desk/WiFi切替" "$ADMIN_SSID" \
                > "$desk/WiFi切替/$label.desktop"
            copy_trust_desktop "$desk/WiFi切替/$label.desktop"
            [ "$key" = "-" ] || desktop_seed_profile "$conn" "$ifname" "$key" || true
        done < <(wifi_switch_parse_conf "$conf")
    else
        echo "wifi-switch.conf がありません。WiFi切替はスキップします"
    fi

    [ -f "$REPO_DIR/.portable-role" ] || desktop_remove_legacy "$desk" "$tools" "$REPO_DIR"

    chown -R "$user:$user" "$tools" "$desk/WiFi切替"
    for f in "$REPO_DIR"/desktop/launchers/*.desktop; do
        base="$(basename "$f")"
        [ "$base" = "ハブ初期設定.desktop" ] && continue
        [ "$base" = "フリート管理.desktop" ] && continue
        [ ! -f "$desk/$base" ] || chown "$user:$user" "$desk/$base"
    done
    find "$tools" "$desk/WiFi切替" -name '*.desktop' -exec chmod a+x {} +

    # コードを更新したのに古いフリート監視サーバーが動き続けると、画面と API の版がずれる。
    # 古ければ入れ替える。入れ替えられなければ案内を出して、成功にせず非0で終わる。
    echo "==> フリート監視サーバーの版を確認"
    # shellcheck source=scripts/lib/fleet-ui-restart.sh
    source "$REPO_DIR/scripts/lib/fleet-ui-restart.sh"
    if ! fleet_ui_restart_if_stale "$REPO_DIR" "${FLEET_UI_PORT:-8090}"; then
        echo "❌ デスクトップは配置しましたが、フリート監視サーバーが古い版のままです(上の案内を実行してください)" >&2
        return 1
    fi
    echo "✅ デスクトップに配置しました"
}

[[ "${BASH_SOURCE[0]}" == "$0" ]] && main "$@"
