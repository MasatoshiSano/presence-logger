#!/bin/bash
# Run on the new Raspberry Pi from the copied bundle or USB.
set -euo pipefail
package="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# A file-manager launch without a terminal needs a visible terminal for sudo
# and the result. The dedicated desktop launcher also uses this same script.
if [ ! -t 0 ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    command -v lxterminal >/dev/null || { echo 'LXTerminal が必要です'; exit 1; }
    command_string="$(/usr/bin/python3 -c 'import shlex,sys; print("bash "+shlex.quote(sys.argv[1]))' "$package/SETUP-OFFLINE.sh")"
    exec lxterminal -t "Presence Logger オフライン導入" -e "$command_string"
fi
finish() { if [ -t 0 ]; then echo; read -rp 'Enterキーで閉じる...' _ || true; fi; }
trap finish EXIT
if [ "$(id -un)" != pi ] || [ "$HOME" != /home/pi ]; then
    echo "pi アカウントで実行してください。すでにある別のユーザーは変更しません。"
    exit 1
fi
destination=/home/pi/projects/presence-logger
if [ -e "$destination" ] || [ -L "$destination" ]; then
    echo "既存の配置先があります。上書きせず中止しました: $destination"
    exit 1
fi
for unit in presence-logger.service presence-logger-recovery.timer fleet-ui.service; do
    if systemctl cat "$unit" >/dev/null 2>&1; then
        echo "既存のサービスと競合します: $unit"; exit 1
    fi
done
if ss -H -ltn 'sport = :8090 or sport = :1883' | grep -q .; then
    echo '既存サービスのポートと競合します。導入前に中止しました。'; exit 1
fi
echo 'Bookworm / Trixieを自動判別し、必要なソフトとPresence LoggerをUSBから導入します。'
echo '既存ソフトとの競合がある場合は変更前に中止します。'
sudo /usr/bin/python3 "$package/install.py" prepare-os "$package"
# A new login process acquires the docker group immediately.
sudo -u pi /usr/bin/python3 "$package/install.py" install "$package" --destination "$destination" --role hub
echo
echo "導入先: $destination"
echo '機体固有の設定を site.env と .kit/secrets.env に入力してください。'
echo "設定後: sudo bash $destination/scripts/portable-setup.sh"
echo '子機用APを設定する場合は、最後のコマンドに --setup-ap を追加します。'
