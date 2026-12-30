#!/usr/bin/env bash
# fleet-ui-restart.sh — 待ち受け中のフリート監視サーバーが、ディスク上のコードより古ければ入れ替える。
#
# 更新(git merge など)のあとサーバーを再起動し忘れると、画面だけ新しく API は古いコードのまま
# 動く(2026-11-12 に「外す」が隠しリストへ書かれなかった原因)。それを防ぐ。
#
#   source scripts/lib/fleet-ui-restart.sh
#   fleet_ui_restart_if_stale REPO_DIR PORT
#
# 戻り値: 0 = 古くない / 入れ替えた(または、待ち受けが無い・判定できない)
#         1 = 古いのに入れ替えられなかった(案内を stderr に出す)。成功扱いにしない。
# 判定: 待ち受けプロセスの起動時刻 < fleet_ui の .py と static/index.html の最新の更新時刻。
# 触るのは「fleet_ui.server を動かしているプロセス」だけ。別のものが 8090 を使っていても触らない。
# テスト用: FLEET_SERVICE_NAME(fleet-ui.service)

fleet_ui_listener_pid() {
    local port="$1"
    ss -ltnpH "sport = :$port" 2>/dev/null | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2
}

fleet_ui_code_mtime() {
    local repo="$1" f m newest=0
    for f in "$repo"/fleet_ui/*.py "$repo"/fleet_ui/static/index.html; do
        [ -f "$f" ] || continue
        m="$(stat -c %Y "$f" 2>/dev/null)" || continue
        [ "$m" -gt "$newest" ] && newest="$m"
    done
    echo "$newest"
}

fleet_ui_restart_if_stale() {
    local repo="$1" port="$2" svc="${FLEET_SERVICE_NAME:-fleet-ui.service}"
    local pid args etimes started code_m now
    pid="$(fleet_ui_listener_pid "$port")"
    [ -n "$pid" ] || return 0
    args="$(ps -o args= -p "$pid" 2>/dev/null)"
    case "$args" in
        *fleet_ui.server*) ;;
        *) echo "ポート $port は fleet_ui.server 以外が使っています。触りません" >&2; return 0 ;;
    esac
    etimes="$(ps -o etimes= -p "$pid" 2>/dev/null | tr -d ' ')"
    if ! [[ "$etimes" =~ ^[0-9]+$ ]]; then
        echo "フリート監視サーバー(pid $pid)の起動時刻を調べられません。版の古さを判定できませんでした" >&2
        return 0
    fi
    now="$(date +%s)"
    started=$((now - etimes))
    code_m="$(fleet_ui_code_mtime "$repo")"
    [ "$started" -ge "$code_m" ] && return 0

    echo "フリート監視サーバー(pid $pid)は、ディスク上のコードより古い版です。入れ替えます" >&2
    if systemctl cat "$svc" >/dev/null 2>&1; then
        if ! systemctl restart "$svc" 2>/dev/null && ! sudo -n systemctl restart "$svc" 2>/dev/null; then
            echo "サーバーを自動で再起動できませんでした(権限が必要です)。次のコマンドを実行してください:" >&2
            echo "    sudo systemctl restart $svc" >&2
            return 1
        fi
    else
        kill "$pid" 2>/dev/null
        local i
        for ((i = 0; i < 50; i++)); do
            [ -n "$(fleet_ui_listener_pid "$port")" ] || break
            sleep 0.1
        done
        if [ -n "$(fleet_ui_listener_pid "$port")" ]; then
            echo "古いサーバー(pid $pid)を止められませんでした。手で止めてください: kill $pid" >&2
            return 1
        fi
        return 0   # 呼び出し側が、待ち受けが無いので新しく起動する
    fi

    # 再起動を「頼んだ」だけで成功にしない。新しいプロセスが待ち受けるのを読んで確かめる。
    local i npid
    for ((i = 0; i < 100; i++)); do
        npid="$(fleet_ui_listener_pid "$port")"
        if [ -n "$npid" ] && [ "$npid" != "$pid" ]; then return 0; fi
        sleep 0.1
    done
    echo "再起動を頼みましたが、新しいサーバーが待ち受けていません(pid $pid のままです)。" >&2
    echo "    systemctl status $svc を確かめてください" >&2
    return 1
}
