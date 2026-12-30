#!/usr/bin/env bash
# 75-sd-mount.sh — 子SDを USB リーダーで挿したとき、rootfs(ext4) も自動で開くようにする。
#
# 原因: Debian(e2fsprogs)の 64-ext4.rules が ext4 の自動マウントを意図的に止めている
# (UDISKS_AUTO=0)。USB 接続のカードの ext4 だけ、65-presence-sd-automount.rules で許可する。
# 置くのはこの規則ファイル 1 つだけ。消せば元に戻る(`75-sd-mount.sh uninstall`)。
#
# 実機を変える操作(ファイル配置・udevadm・apt)は sd_mount_run を通す。
# 実行する前に必ず画面へ表示し、テストは sd_mount_run を差し替えて記録だけする。
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$HERE/../.." && pwd)"
SD_MOUNT_RULE_NAME="65-presence-sd-automount.rules"
SD_MOUNT_RULE_SRC="${SD_MOUNT_RULE_SRC:-$HERE/udev/$SD_MOUNT_RULE_NAME}"
UDEV_RULES_DIR="${UDEV_RULES_DIR:-/etc/udev/rules.d}"

# 入っていなければ入れる apt パッケージ(offline-kit の依存リストと同じ名前)。
#   udisks2  : 自動マウントの本体(udisksctl)
#   polkitd  : 画面の前のユーザーに、パスワード無しのマウントを許可する
#   gvfs-daemons : デスクトップ(pcmanfm)が udisks2 のマウントを拾うための部品
sd_mount_packages() {
    printf '%s\n' udisks2 polkitd gvfs-daemons
}

# 表示してから実行する。差し替え可能(テストでは記録のみ)。
sd_mount_run() {
    echo "+ $*"
    "$@"
}

sd_mount_missing_packages() {
    local pkg
    for pkg in $(sd_mount_packages); do
        dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q 'install ok installed' \
            || printf '%s\n' "$pkg"
    done
}

sd_mount_install_packages() {
    local missing
    missing="$(sd_mount_missing_packages | tr '\n' ' ')"
    if [ -z "${missing// /}" ]; then
        echo "必要なパッケージは入っています"
        return 0
    fi
    # shellcheck disable=SC2086
    sd_mount_run apt-get install -y $missing
}

sd_mount_reload() {
    sd_mount_run udevadm control --reload || return 1
    # USB につながっているブロック装置だけ、規則を読み直させる(内蔵SDには触らない)。
    sd_mount_run udevadm trigger --action=change --subsystem-match=block \
        --property-match=ID_BUS=usb
}

# 規則ファイルを置く。同じ内容なら何もしない(冪等)。
sd_mount_install_rule() {
    local dest="$UDEV_RULES_DIR/$SD_MOUNT_RULE_NAME"
    if [ ! -f "$SD_MOUNT_RULE_SRC" ]; then
        echo "規則ファイルが見つかりません: $SD_MOUNT_RULE_SRC" >&2
        return 1
    fi
    if [ -f "$dest" ] && cmp -s "$SD_MOUNT_RULE_SRC" "$dest"; then
        echo "規則は配置済みです: $dest"
        return 0
    fi
    sd_mount_run install -D -m 644 "$SD_MOUNT_RULE_SRC" "$dest" || return 1
    sd_mount_reload
}

# 元に戻す: 規則ファイル 1 つを消して読み直す。
sd_mount_uninstall_rule() {
    local dest="$UDEV_RULES_DIR/$SD_MOUNT_RULE_NAME"
    if [ ! -e "$dest" ]; then
        echo "規則は置かれていません(元の状態です)"
        return 0
    fi
    sd_mount_run rm -f "$dest" || return 1
    sd_mount_reload
}

main() {
    if [ "$(id -u)" -ne 0 ]; then
        echo "root で実行してください(sudo)" >&2
        return 1
    fi
    case "${1:-}" in
        uninstall) sd_mount_uninstall_rule; return ;;
        "") ;;
        *) echo "使い方: 75-sd-mount.sh [uninstall]" >&2; return 2 ;;
    esac
    echo "==> USB のカードの ext4 を自動で開く規則を配置"
    sd_mount_install_packages || return 1
    sd_mount_install_rule || return 1
    echo "✅ 子SDを USB で挿すと rootfs も自動で開きます(戻すとき: 75-sd-mount.sh uninstall)"
}

[[ "${BASH_SOURCE[0]}" == "$0" ]] && main "$@"
