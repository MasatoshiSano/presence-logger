#!/usr/bin/env bash
# Explicit first-time setup only. Keep the current machine's app and data outside this operation.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[ "$EUID" -eq 0 ] || { echo 'sudo bash scripts/portable-setup.sh を実行してください' >&2; exit 1; }
[ -f "$repo/.portable-role" ] || { echo '新規導入パッケージの配置先で実行してください' >&2; exit 1; }
setup_ap=0
case "${1:-}" in '') ;; --setup-ap) setup_ap=1 ;; *) echo '不明な引数' >&2; exit 1;; esac
source "$repo/scripts/lib/site-env.sh"
site_env_require || exit 1
python3 -c 'import ipaddress,sys; a=ipaddress.IPv4Address(sys.argv[1]); assert not (a.is_unspecified or a.is_loopback or a.is_multicast or a.is_link_local), "AP_GW_IP が不正です"' "$AP_GW_IP"

role="$(cat "$repo/.portable-role")"
if [[ "$role" == hub && "$HUB_MODE" != 1 || "$role" == hub-camera && "$HUB_MODE" != 0 ]]; then
    echo 'パッケージの役割と HUB_MODE が一致しません' >&2; exit 1
fi
[ -f "$repo/.kit/secrets.env" ] || { echo '秘密設定を入力してください' >&2; exit 1; }
# Values are entered on this specific machine, never inherited from a package.
set -a; source "$repo/.kit/secrets.env"; set +a
for k in "$ORACLE_PASSWORD_VAR" WIFI_PSK_HIMEREAP WIFI_AP_PSK; do
    [ -n "${!k:-}" ] || { echo "秘密設定が空欄です: $k" >&2; exit 1; }
done
command -v docker >/dev/null && docker compose version >/dev/null
python3 -c 'import yaml'
marker="$repo/.kit/portable-setup-state"
identity="$repo/.kit/portable-setup-machine-id"
current_identity="$(cat /etc/machine-id):$repo:$HUB_HOSTNAME"
if [ -f "$marker" ]; then
    [ -f "$identity" ] && [ "$(cat "$identity")" = "$current_identity" ] || { echo '別の機体の初期設定記録があります。中止します。' >&2; exit 1; }
fi
if [ ! -f "$marker" ]; then
    if [ -n "$(find /etc/presence-logger -mindepth 1 -print -quit 2>/dev/null || true)" ] || \
       [ -n "$(find /var/lib/presence-logger -mindepth 1 -print -quit 2>/dev/null || true)" ]; then
        echo '既存機体の設定またはデータがあります。新規設定は行いません。' >&2; exit 1
    fi
    user="${SUDO_USER:-}"
    [ "$user" = pi ] && [ "$(getent passwd "$user" | cut -d: -f6)" = /home/pi ] || {
        echo '現在の親子管理は pi アカウントを使用します。既存ユーザーは変更せず、pi アカウントで導入してください' >&2; exit 1;
    }
    desk="$(runuser -u "$user" -- xdg-user-dir DESKTOP 2>/dev/null || true)"
    case "$desk" in /home/pi/*) ;; *) desk=/home/pi/Desktop;; esac
    for path in "$desk/presence-tools" "$desk/WiFi切替"; do
        [ ! -e "$path" ] && [ ! -L "$path" ] || { echo "既存デスクトップ項目があります: $path" >&2; exit 1; }
    done
    for launcher in "$repo"/desktop/launchers/*.desktop; do
        name="$(basename "$launcher")"
        [ ! -e "$desk/$name" ] && [ ! -L "$desk/$name" ] || { echo "既存ランチャーがあります: $name" >&2; exit 1; }
    done
    [ ! -e /etc/systemd/timesyncd.conf.d/70-presence-logger.conf ] || {
        echo '既存の時刻同期設定と競合します' >&2; exit 1;
    }
    for container in presence-mosquitto presence-bridge presence-oracle-jdbc presence-detector; do
        if docker container inspect "$container" >/dev/null 2>&1; then
            echo "既存コンテナ名と競合します: $container" >&2; exit 1
        fi
    done
    for unit in presence-logger.service presence-logger-recovery.service presence-logger-recovery.timer presence-factory-autoconnect.service fleet-ui.service; do
        if systemctl cat "$unit" >/dev/null 2>&1; then
            echo "既存サービス名と競合します: $unit" >&2; exit 1
        fi
    done
    if ss -H -ltn 'sport = :8090 or sport = :1883' | grep -q .; then
        echo '既存サービスが利用するポート 8090 または 1883 と競合します。変更せず中止しました' >&2; exit 1
    fi
    printf '%s\n' "$current_identity" > "$identity"
    echo configuring > "$marker"
fi
if [ "$(cat "$marker")" = configuring ]; then
    # Reuse the existing setup and unit wiring; assign this machine's identity first.
    source "$repo/scripts/bootstrap/20-base-packages.sh" || [ "$?" -eq 1 ]
    declare -F base_set_hostname base_ensure_venv >/dev/null
    if [ "$(hostname)" != "$HUB_HOSTNAME" ]; then
        base_set_hostname "$HUB_HOSTNAME"
        hostnamectl set-hostname "$HUB_HOSTNAME"
    fi
    base_ensure_venv "$repo"
    user="${SUDO_USER:-pi}"
    chown -R "$user:$user" "$repo/.venv"
    home="$(getent passwd "$user" | cut -d: -f6)"
    [ -n "$home" ] || { echo '管理ユーザーのホームが見つかりません' >&2; exit 1; }
    if [ ! -f "$home/.ssh/id_ed25519" ]; then
        install -d -m 700 -o "$user" -g "$user" "$home/.ssh"
        runuser -u "$user" -- ssh-keygen -q -t ed25519 -N '' -f "$home/.ssh/id_ed25519"
    elif [ ! -f "$home/.ssh/id_ed25519.pub" ]; then
        echo '既存SSH鍵の公開鍵が不足しています。鍵を確認してください。' >&2; exit 1
    fi
    bash "$repo/scripts/bootstrap/40-configs.sh"
    test -f /etc/presence-logger/bridge.yaml
    test -f /etc/presence-logger/device.yaml
    test -f /etc/presence-logger/profiles.yaml
    test -f /etc/systemd/system/presence-logger.service
    test -f /etc/systemd/system/presence-logger-recovery.service
    test -f /etc/systemd/system/presence-logger-recovery.timer
    install -m 644 "$repo/systemd/presence-factory-autoconnect.service" /etc/systemd/system/presence-factory-autoconnect.service
    systemctl daemon-reload
    echo configured > "$marker"
fi
[ "$setup_ap" -eq 0 ] || bash "$repo/scripts/bootstrap/50-ap.sh"
source "$repo/scripts/bootstrap/60-stack.sh" || [ "$?" -eq 1 ]
declare -F stack_write_env >/dev/null
stack_write_env "$repo/.env"
# The application and images have already been installed. Start the core even without AP.
HUB_MODE="$HUB_MODE" REPO_DIR="$repo" bash "$repo/desktop/presence-tools/setup-autostart.sh"
bash "$repo/scripts/bootstrap/70-desktop.sh"
echo completed > "$marker"
echo '親機の起動設定が完了しました。工場ネットワークで接続を確認してください。'
