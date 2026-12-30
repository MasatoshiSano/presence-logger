#!/usr/bin/env bash
set -euo pipefail
UNIT=presence-factory-autoconnect.service

install_mode_unit() {
    local repo="$1" units="$2"
    install -m 644 "$repo/systemd/$UNIT" "$units/$UNIT"
    mkdir -p "$units/$UNIT.d"
    printf '[Service]\nWorkingDirectory="%s"\n' "$repo" > "$units/$UNIT.d/project.conf"
    systemctl daemon-reload
}

main() {
    if [[ $EUID -ne 0 ]]; then
        exec sudo bash "$0" "$@"
    fi
    source "$(dirname "${BASH_SOURCE[0]}")/_find-repo.sh"
    repo="$(presence_repo_dir)"
    case "${1:-choose}" in
        choose)
            if systemctl is-enabled "$UNIT" >/dev/null 2>&1; then
                echo '現在: 自動モード（次回電源投入時に工場WiFiへ接続）'
            else
                echo '現在: 手動モード（デスクトップから工場WiFiへ接続）'
            fi
            echo '1. 次回起動から自動モード'
            echo '2. 次回起動から手動モード'
            read -rp '選択 [1/2/その他はキャンセル]: ' choice
            case "$choice" in 1) mode=auto;; 2) mode=manual;; *) exit 0;; esac ;;
        auto|manual) mode="$1" ;;
        *) echo '使用方法: factory-auto-mode.sh [auto|manual|choose]' >&2; exit 2;;
    esac
    if [[ "$mode" == auto ]]; then
        install_mode_unit "$repo" /etc/systemd/system
        systemctl enable "$UNIT"
        echo '設定済み: 次回電源投入時、工場WiFi接続準備が整うまで自動再試行します。'
    else
        if systemctl cat "$UNIT" >/dev/null 2>&1; then
            systemctl disable --now "$UNIT"
        fi
        echo '設定済み: 次回電源投入時は手動モードです。'
    fi
    echo '現在の工場WiFi接続設定は切り替えません。'
    if [[ "${1:-choose}" == choose ]]; then read -rp 'Enterで閉じる: ' _; fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi
