#!/bin/bash
# Install only the optional camera image and GUI on a compatible existing hub.
set -euo pipefail
package="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -t 0 ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    command -v lxterminal >/dev/null || { echo 'LXTerminal が必要です'; exit 1; }
    command_string="$(/usr/bin/python3 -c 'import shlex,sys; print("bash "+shlex.quote(sys.argv[1]))' "$package/ADD-PEOPLE-COUNTER.sh")"
    exec lxterminal -t "人数計測モジュール導入" -e "$command_string"
fi
finish() { if [ -t 0 ]; then echo; read -rp 'Enterキーで閉じる...' _ || true; fi; }
trap finish EXIT
if [ "$(id -un)" != pi ] || [ "$HOME" != /home/pi ]; then
    echo '親機のpiアカウントで実行してください。'; exit 1
fi
/usr/bin/python3 "$package/install.py" check-people-addon "$package"
if ! /usr/bin/python3 -c 'import tkinter' >/dev/null 2>&1; then
    sudo /usr/bin/python3 "$package/install.py" prepare-os "$package"
fi
/usr/bin/python3 "$package/install.py" install-people-addon "$package"
