#!/usr/bin/env bash
# Create a private master from an offline working child SD, or write a blank SD from that master.
# All writes to block devices occur only after the existing USB-disk selection/re-verification.
set -uo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$repo/scripts/init-sd-card.sh"
source "$repo/scripts/prepare-child-sd.sh"
set -euo pipefail
[ "$EUID" -eq 0 ] || { echo 'sudo bash scripts/clone-child-sd.sh を実行してください' >&2; exit 1; }
owner="${SUDO_USER:-pi}"
owner_home="$(getent passwd "$owner" | cut -d: -f6)"
[ -n "$owner_home" ] || die '親機のユーザーを特定できません'
master_dir="${CHILD_MASTER_DIR:-$owner_home/presence-child-master}"
install -d -m 700 -o "$owner" -g "$owner" "$master_dir"
INIT_SD_IMG_DIR="$master_dir"
IMG_XZ="$master_dir/child-master.img.xz"; IMG_SHA="$IMG_XZ.sha256"
ROOT_MNT=""
DISK_SEQ=""
cleanup() {
    if [ -n "$ROOT_MNT" ]; then umount "$ROOT_MNT" 2>/dev/null && rmdir "$ROOT_MNT" || true; fi
    if [ -t 0 ]; then read -rp 'Enterキーで閉じる...' _ || true; fi
}
trap cleanup EXIT

capture_disk() {
    DISK_SEQ="$(cat "/sys/class/block/$DEV_NAME/diskseq" 2>/dev/null || true)"
    [[ "$DISK_SEQ" =~ ^[0-9]+$ ]] || die '挿し直しを検出するディスク識別情報を取得できません'
    local bootfw;bootfw="$(disk_of_path /boot/firmware)"
    [ "$DEV_NAME" != "$bootfw" ] || die '起動用SDです'
}
assert_disk() {
    reverify_device
    [ "$(cat "/sys/class/block/$DEV_NAME/diskseq" 2>/dev/null || true)" = "$DISK_SEQ" ] || die 'SDが挿し替えられました。作業を中止します'
}
require_blank_target() {
    assert_disk
    local layout part fstype signatures probe
    layout="$(lsblk -lnpo NAME,TYPE,FSTYPE "$DEV")"
    mapfile -t parts < <(awk '$2=="part"{print $1}' <<< "$layout")
    signatures="$(wipefs --no-act --noheadings --output TYPE "$DEV")" || die 'SDを読み取り確認できません'
    if [ "${#parts[@]}" -eq 0 ] && [ -z "$signatures" ]; then return 0; fi
    # An unused factory-formatted FAT/exFAT card is acceptable only when entirely empty.
    if [ "${#parts[@]}" -eq 1 ]; then
        part="${parts[0]}";fstype="$(awk -v p="$part" '$1==p {print $3}' <<< "$layout")"
        if [[ "$fstype" == vfat || "$fstype" == exfat ]] && ! grep -qvE '^[[:space:]]*(dos|gpt|pmbr)[[:space:]]*$' <<< "$signatures"; then
            probe="$(mktemp -d)"
            mount -o ro,nosuid,nodev,noexec "$part" "$probe" || { rmdir "$probe"; die '空カードの確認に失敗しました'; }
            local entry;entry="$(find "$probe" -mindepth 1 -print -quit)"
            umount "$probe" || die '空カードの読み取り解除に失敗しました'
            rmdir "$probe"
            [ -z "$entry" ] && return 0
        fi
    fi
    die '空のSDではありません。既存OS・記録・マスターSDを消去しないため中止しました'
}
root_partition() {
    local part
    part="$(lsblk -lnpo NAME,TYPE,LABEL "$DEV" | awk '$2=="part" && $3=="rootfs"{print $1}')"
    [ "$(printf '%s\n' "$part" | grep -c '^/dev/')" -eq 1 ] || die 'rootfs パーティションを一意に特定できません'
    printf '%s\n' "$part"
}
unmount_device() {
    local part
    while IFS= read -r part; do
        if findmnt -rn -S "$part" >/dev/null; then umount "$part" || die "対象SDの解除に失敗: $part"; fi
        if findmnt -rn -S "$part" >/dev/null; then die "対象SDがまだマウント中です: $part"; fi
    done < <(lsblk -lnpo NAME,TYPE "$DEV" | awk '$2=="part"{print $1}')
}
mount_root() {
    assert_disk
    local part; part="$(root_partition)"
    ROOT_MNT="$(mktemp -d)"
    mount -o "$1" "$part" "$ROOT_MNT" || die 'rootfs のマウントに失敗しました'
    [ "$(findmnt -rn -o SOURCE --target "$ROOT_MNT")" = "$part" ] || die 'マウント元の照合に失敗しました'
    assert_disk
}
mount_boot() {
    assert_disk
    local part;part="$(lsblk -lnpo NAME,TYPE,LABEL "$DEV" | awk '$2=="part" && $3=="bootfs"{print $1}')"
    [ "$(printf '%s\n' "$part" | grep -c '^/dev/')" -eq 1 ] || die 'bootfs パーティションを一意に特定できません'
    ROOT_MNT="$(mktemp -d)"
    mount -o "$1" "$part" "$ROOT_MNT" || die 'bootfs のマウントに失敗しました'
    [ "$(findmnt -rn -o SOURCE --target "$ROOT_MNT")" = "$part" ] || die 'bootfs マウント元の照合に失敗しました'
    assert_disk
    if [ -f "$ROOT_MNT/firstrun.sh" ] || grep -q 'systemd.run=' "$ROOT_MNT/cmdline.txt"; then die '初回起動処理が残るイメージです。起動設定済みの子機をマスターにしてください'; fi
}
close_root() {
    umount "$ROOT_MNT" || die 'SDの安全な取り外しに失敗しました'
    rmdir "$ROOT_MNT";ROOT_MNT=""
}
choose_master() {
    scan_candidates
    [ "${#CAND_NAME[@]}" -gt 0 ] || die 'USB接続の子機SDがありません'
    local i ans n check
    echo '読み取り専用でコピー元の子機SDを選びます。カードの中身は変更しません。'
    for i in "${!CAND_NAME[@]}"; do printf '%d) %s %sGB %s\n' "$((i+1))" "${CAND_NAME[$i]}" "$(gb "${CAND_SIZE[$i]}")" "${CAND_LABELS[$i]}";done
    read_line ans '読み取るSDの番号 (0=中止): '
    [[ "$ans" =~ ^[1-9][0-9]*$ && "$ans" -le "${#CAND_NAME[@]}" ]] || die '中止しました'
    n=$((ans-1)); DEV_NAME="${CAND_NAME[$n]}"; DEV="/dev/$DEV_NAME"; DEV_MODEL="${CAND_MODEL[$n]}"; DEV_SERIAL="${CAND_SERIAL[$n]}"; DEV_SIZE="${CAND_SIZE[$n]}"
    read_line check "読み取り対象のデバイス名 $DEV_NAME を入力: "
    [ "$check" = "$DEV_NAME" ] || die '中止しました'
    reverify_device;capture_disk
}
create_master() {
    [ ! -e "$IMG_XZ" ] && [ ! -e "$IMG_SHA" ] || die 'マスターは存在します。既存ファイルを上書きしません'
    choose_master
    local free;free="$(df -PB1 "$master_dir" | awk 'NR==2{print $4}')"
    [ "$free" -gt "$DEV_SIZE" ] || die '読み取りイメージを安全に保存できるだけの空き容量がありません'
    # Refuse a source that the desktop has mounted read-write. Source must already be offline.
    if lsblk -nrpo MOUNTPOINTS "$DEV" | grep -q '[^[:space:]]'; then die 'マスター作成前にコピー元SDを安全にアンマウントしてください'; fi
    assert_disk
    mount_root ro,noload,nosuid,nodev,noexec
    child_sd_is_child_root "$ROOT_MNT" || die '動作確認済みの子機SDを選択してください'
    local master_name;master_name="$(tr -d '\r\n' < "$ROOT_MNT/etc/hostname")"
    [[ "$master_name" =~ ^[a-zA-Z0-9-]+$ ]] || die 'マスターのホスト名が不正です'
    python3 - "$repo" "$ROOT_MNT" <<'PY'
import importlib.util,pathlib,sys
spec=importlib.util.spec_from_file_location('clone_root',pathlib.Path(sys.argv[1])/'scripts/clone-child-root.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);m.validate_master(pathlib.Path(sys.argv[2]).resolve())
PY
    close_root
    mount_boot ro,nosuid,nodev,noexec;close_root
    assert_disk
    echo '子機SDを読み取ります。マスターには元機体の情報が含まれるため、親機内の非公開フォルダに保存します。'
    umask 077
    # Read only from the selected removable card. Do not write to it.
    local partial;partial="$(mktemp "$master_dir/.child-master.XXXXXX")"
    dd if="$DEV" bs=4M iflag=fullblock status=progress | xz -T2 -3 > "$partial" || die 'マスター取得に失敗しました'
    assert_disk
    xz -t "$partial" || die 'マスターの検証に失敗しました'
    printf '%s\n' "$master_name" > "$master_dir/master-hostname"
    sha256sum "$partial" > "$IMG_SHA"
    mv "$partial" "$IMG_XZ";chown "$owner:$owner" "$IMG_XZ" "$IMG_SHA" "$master_dir/master-hostname";sync
    echo "子機マスターを保存しました: $IMG_XZ"
}
clone_card() {
    [ -f "$IMG_XZ" ] && [ -f "$IMG_SHA" ] && [ -s "$master_dir/master-hostname" ] || die '動作確認済み子機のマスターを先に作成してください'
    verify_image
    local pub="$owner_home/.ssh/id_ed25519.pub" key=/var/lib/presence-logger/presence-hub-public.key ssid psk gw name answer raw
    [ -r "$pub" ] && [ -r "$key" ] || die '親機のSSH公開鍵または署名検証用公開鍵がありません'
    [ -f "$repo/.kit/ap-join.env" ] || die '親機の子機AP設定がありません'
    ssid="$(grep -E '^AP_SSID=' "$repo/.kit/ap-join.env" | head -1 | cut -d= -f2-)";psk="$(grep -E '^WIFI_AP_PSK=' "$repo/.kit/ap-join.env" | head -1 | cut -d= -f2-)"
    [ -n "$ssid" ] && child_sd_psk_valid "$psk" || die '親機のAP設定が不正です'
    gw="$(child_sd_hub_gw_ip "$repo")" || exit 1
    local state="$owner_home/.local/state/presence-logger"
    install -d -m700 -o "$owner" -g "$owner" "$state"
    exec 9>"$state/child-sd-clone.lock";flock -n 9 || die '他の子機作成が進行中です'
    local proposed="child-$(cat /proc/sys/kernel/random/uuid | tr -d '-' | cut -c1-8)"
    read_line name "新しい子機の名前 [$proposed]: ";name="${name:-$proposed}";name="${name,,}"
    [[ "$name" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] || die 'ホスト名が不正です'
    [ "$name" != "$(hostname -s)" ] || die '親機と同じ名前にはできません'
    if [ -f "$master_dir/master-hostname" ] && [ "$name" = "$(tr '[:upper:]' '[:lower:]' < "$master_dir/master-hostname" | tr -d '\r\n')" ]; then die 'マスターと同じ名前にはできません'; fi
    if awk -v n="$name" '{sub(/#.*/, "");gsub(/^[[:space:]]+|[[:space:]]+$/, "");sub(/\.local$/, "");if($0==n)found=1} END{exit !found}' "$repo/fleet/children.conf"; then die '登録済みの子機名です'; fi
    if grep -qxF "$name" "$state/child-clone-reservations" 2>/dev/null || getent hosts "$name.local" >/dev/null 2>&1; then die '既存または作成済みの名前です'; fi
    if ssh-keygen -F "$name.local" -f "$owner_home/.ssh/known_hosts" >/dev/null 2>&1; then die '既存SSHホスト名と重複します'; fi
    q_password || die 'パスワード入力を中止しました'
    choose_device
    capture_disk
    unmount_device;require_blank_target
    raw="$(image_raw_bytes)";[[ "$raw" =~ ^[0-9]+$ ]] && [ "$raw" -le "$DEV_SIZE" ] || die '書き込み先SDの容量が不足しています'
    echo "新しい子機: $name / DHCP自動割当 / 親機AP: $ssid"
    read_line answer "選択した $DEV_NAME の中身を消去して新規子機SDを作成しますか？ [y/N] "
    [ "${answer,,}" = y ] || die '中止しました。何も書いていません'
    unmount_device;require_blank_target
    # Keep the original block-device handle open for the write; never reopen a swapped path.
    exec 8<>"$DEV";flock -n 8 || die '対象SDが使用中です'
    assert_disk
    xzcat "$IMG_XZ" | dd bs=4M iflag=fullblock conv=fsync status=progress >&8 || die '書込み失敗。SDは起動しないでください'
    sync;assert_disk;verify_written "$raw" || die 'SD読み戻し検証失敗。SDは起動しないでください'
    exec 8>&-
    partprobe "$DEV" 2>/dev/null || true; sleep "$INIT_SD_SETTLE_SECS"
    assert_disk;unmount_device;mount_root rw,nosuid,nodev,noexec
    printf '%s\n' "$PWHASH" | python3 "$repo/scripts/clone-child-root.py" --root "$ROOT_MNT" --repo "$repo" --hostname "$name" --hub "$gw" --ssh-key "$pub" --hub-key "$key" || die 'クローンの設定失敗。SDは起動しないでください'
    PWHASH=""
    child_sd_write_wifi "$ROOT_MNT" "$ssid" "$psk" || die 'Wi-Fi設定失敗。SDは起動しないでください'
    grep -qx 'method=auto' "$ROOT_MNT/etc/NetworkManager/system-connections/presence-hub-join.nmconnection" || die 'DHCP設定の照合に失敗しました'
    local hostkey;hostkey="$(cut -d' ' -f1,2 "$ROOT_MNT/etc/ssh/ssh_host_ed25519_key.pub")";[ -n "$hostkey" ] || die '新しいSSHホスト鍵がありません'
    assert_disk;sync;close_root
    mount_boot rw,nosuid,nodev,noexec
    # Only remove previous cloud-init settings on this newly written clone.
    for old in user-data network-config meta-data; do [ ! -e "$ROOT_MNT/$old" ] || rm -- "$ROOT_MNT/$old"; done
    assert_disk;sync;close_root
    # Record the new identity in the parent's inventory only after successful target readback and safe unmount.
    printf '%s\n' "$name" >> "$state/child-clone-reservations";chown "$owner:$owner" "$state/child-clone-reservations"
    printf '\n%s %s\n' "$name.local" "$hostkey" >> "$owner_home/.ssh/known_hosts";chown "$owner:$owner" "$owner_home/.ssh/known_hosts";chmod 600 "$owner_home/.ssh/known_hosts"
    printf '\n%s.local\n' "$name" >> "$repo/fleet/children.conf"
    echo "✅ 新しい子機SDの作成が完了しました: $name.local"
    echo '電源を入れ、子機Web画面で重複しない設備番号を設定してから使用してください。'
}
case "${1:-}" in
    --make-master)create_master;; --clone)clone_card;;
    '') echo '1) 動作確認済み子機SDからマスターを作る';echo '2) マスターから空のSDへ新規子機を作る';read_line option '番号 (0=中止): ';case "$option" in 1)create_master;;2)clone_card;;*)echo '中止しました';;esac;;
    *)die '不明な引数';;
esac
