#!/usr/bin/env bash
# fleet-monitor.sh — 「フリート監視」を、アイコンを押したときだけ起動して開く。
#
# 常駐(systemd)はさせない。一覧のたびに子へ SSH するサーバを、見ていない間も動かし続ける
# 必要はないため。このハブに fleet-ui.service が既にあれば、その待ち受けをそのまま使う。
#   使い方:  bash fleet-monitor.sh [REPO_DIR]
#   REPO_DIR の決め方: 第1引数 > $PRESENCE_REPO > ~/projects/presence-logger
# テスト用の上書き: FLEET_UI_PORT(8090) / FLEET_WAIT_SECS(10)
set -uo pipefail

REPO="${1:-${PRESENCE_REPO:-$HOME/projects/presence-logger}}"
PORT="${FLEET_UI_PORT:-8090}"
WAIT_SECS="${FLEET_WAIT_SECS:-10}"

# 起動に失敗したときに、黙って白い画面を出さず、必ず人に見える形で伝える。
notify_failure() {
    local msg="$1"
    echo "$msg" >&2
    if command -v zenity >/dev/null 2>&1; then
        zenity --error --title="フリート監視" --text="$msg" 2>/dev/null || true
    elif command -v lxterminal >/dev/null 2>&1; then
        lxterminal -t "フリート監視" -e bash -c 'printf "%s\n\n" "$1"; read -r -p "Enterで閉じる " _' _ "$msg" || true
    fi
}

listening() { (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; }

if [ ! -d "$REPO/fleet_ui" ]; then
    notify_failure "フリート監視を起動できませんでした。ハブ一式が見つかりません: $REPO"
    exit 1
fi

# 待ち受け中のサーバーが、ディスク上のコードより古ければ入れ替える(更新後の再起動忘れ対策)。
if listening && [ -f "$REPO/scripts/lib/fleet-ui-restart.sh" ]; then
    # shellcheck source=scripts/lib/fleet-ui-restart.sh
    source "$REPO/scripts/lib/fleet-ui-restart.sh"
    if ! fleet_ui_restart_if_stale "$REPO" "$PORT" 2>"${TMPDIR:-/tmp}/fleet-restart.$$"; then
        notify_failure "$(cat "${TMPDIR:-/tmp}/fleet-restart.$$")"
        rm -f "${TMPDIR:-/tmp}/fleet-restart.$$"
        exit 1
    fi
    cat "${TMPDIR:-/tmp}/fleet-restart.$$" >&2; rm -f "${TMPDIR:-/tmp}/fleet-restart.$$"
fi

if ! listening; then
    # site.env の AP_IF を、子のAPを張る無線の名前として画面側に渡す(source はしない)。
    if [ -z "${AP_DEV:-}" ] && [ -f "$REPO/site.env" ]; then
        ap_if="$(grep -E '^AP_IF=' "$REPO/site.env" | tail -1 | cut -d= -f2- | tr -d "\"'")"
        [[ "$ap_if" =~ ^[A-Za-z0-9_.-]+$ ]] && export AP_DEV="$ap_if"
    fi
    py="$REPO/.venv/bin/python"
    [ -x "$py" ] || py="python3"   # 画面側は標準ライブラリだけで動く
    mkdir -p "$REPO/logs" 2>/dev/null
    log="$REPO/logs/fleet-ui.log"
    ( cd "$REPO" && setsid nohup "$py" -m fleet_ui.server >>"$log" 2>&1 </dev/null & )
    for ((i = 0; i < WAIT_SECS * 5; i++)); do
        listening && break
        sleep 0.2
    done
    if ! listening; then
        notify_failure "フリート監視を起動できませんでした。ログ: $log"
        exit 1
    fi
fi

browser=""
for c in chromium chromium-browser; do
    command -v "$c" >/dev/null 2>&1 && { browser="$c"; break; }
done
if [ -z "$browser" ]; then
    notify_failure "ブラウザ(chromium)が見つかりません。フリート監視は http://localhost:$PORT で動いています。"
    exit 1
fi
exec "$browser" --app="http://localhost:$PORT"
