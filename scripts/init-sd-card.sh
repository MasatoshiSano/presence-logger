#!/usr/bin/env bash
# init-sd-card.sh — SD カードに Raspberry Pi OS を書き込み、初回起動の設定(ホスト名・パスワード・Wi-Fi・SSH鍵)を入れる。
#
#   sudo bash init-sd-card.sh
#
# USB の os-image/ に、OS イメージ(*.img.xz)と .sha256 と一緒に入れて使う(単体で動く)。
# 書き込む前に必ず確かめる:
#   ・書き込み先は「USB 接続かつ取り外し可能」なディスクだけ。この機械の起動ディスクと、
#     このスクリプトが入っている USB 自身は候補に出さない。容量 8GB 以上。
#   ・番号で選んだあと、デバイス名(例 sdb)を打ち直して確認する。
#   ・書く直前に、選んだディスクのシリアルで見つけ直し、デバイス名が変わっていたら何も書かずに止まる。
# パスワード・Wi-Fi のパスワードは、画面・ログ・コマンドライン引数に出さない(シェルの変数と、
# 標準入力・ファイル経由でだけ渡す)。
#
# 環境変数(試験用・通常は不要):
#   INIT_SD_IMG_DIR         イメージを探す場所(既定: このスクリプトのフォルダ)
#   INIT_SD_MIN_BYTES       書き込み先の最小容量(既定 7400000000。8GB のカードは約 7.4〜7.9GB)
#   INIT_SD_SSH_PUBKEY      既定の SSH 公開鍵ファイル(既定: 実行ユーザーの ~/.ssh/id_ed25519.pub)
#   INIT_SD_SETTLE_SECS     書き込み後にパーティションが見えるまで待つ秒数(既定 3)
set -uo pipefail

INIT_SD_SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INIT_SD_IMG_DIR="${INIT_SD_IMG_DIR:-$INIT_SD_SELF_DIR}"
INIT_SD_MIN_BYTES="${INIT_SD_MIN_BYTES:-7400000000}"
INIT_SD_SETTLE_SECS="${INIT_SD_SETTLE_SECS:-3}"

# 選ばれた値(画面に出してよいもの + 出してはいけないもの。後者は変数の中だけ)
IMG_XZ=""; IMG_SHA=""
DEV=""; DEV_NAME=""; DEV_SERIAL=""; DEV_MODEL=""; DEV_SIZE=""; DEV_LABELS=""
HOST_NEW=""; PWHASH=""; SSH_KEY=""
WIFI_SSID=(); WIFI_PSK=()
CAND_NAME=(); CAND_MODEL=(); CAND_SIZE=(); CAND_SERIAL=(); CAND_LABELS=()
EXCL_BOOT=0; EXCL_IMGUSB=0; EXCL_SMALL=0; EXCL_NOTUSB=0
BOOT_MNT=""

say() { printf '%s\n' "$*"; }
die() { printf '✖ %s\n' "$*" >&2; exit 1; }

# --- 入力 ----------------------------------------------------------------

# 1行読む。入力が途切れたら止める(無限ループ防止)。
read_line() {
    local __var="$1" __prompt="$2" __v
    printf '%s' "$__prompt"
    IFS= read -r __v || { echo; die "入力が途切れました。最初からやり直してください"; }
    printf -v "$__var" '%s' "$__v"
}
# 画面に出さずに1行読む。
read_secret() {
    local __var="$1" __prompt="$2" __v
    printf '%s' "$__prompt"
    IFS= read -r -s __v || { echo; die "入力が途切れました。最初からやり直してください"; }
    echo
    printf -v "$__var" '%s' "$__v"
}

# --- イメージ ------------------------------------------------------------

find_image() {
    local f
    IMG_XZ=""
    while IFS= read -r f; do IMG_XZ="$f"; done < <(find "$INIT_SD_IMG_DIR" -maxdepth 1 -name '*.img.xz' -type f | LC_ALL=C sort)
    [ -n "$IMG_XZ" ] || die "OS イメージ(*.img.xz)が見つかりません: $INIT_SD_IMG_DIR"
    IMG_SHA="$IMG_XZ.sha256"
    [ -f "$IMG_SHA" ] || die "イメージのチェックサム(${IMG_XZ##*/}.sha256)がありません"
}

verify_image() {
    local want have
    want="$(awk 'NR==1 {print $1}' "$IMG_SHA")"
    have="$(sha256sum "$IMG_XZ" | awk '{print $1}')"
    [ -n "$want" ] && [ "$want" = "$have" ] \
        || die "イメージのチェックサムが一致しません(コピーが途中かもしれません)。何も書き込んでいません"
    say "  チェックサム一致"
    xz -t "$IMG_XZ" || die "イメージの圧縮が壊れています。何も書き込んでいません"
}

# --- 書き込み先の候補 ---------------------------------------------------------

# lsblk -P の 1 行から KEY="値" を取り出す(eval は使わない)
lsblk_field() {
    local line="$1" key="$2" v=""
    if [[ "$line" =~ (^|[[:space:]])${key}=\"([^\"]*)\" ]]; then v="${BASH_REMATCH[2]}"; fi
    v="${v//\\x20/ }"
    v="${v%"${v##*[![:space:]]}"}"
    printf '%s' "$v"
}

# パス(ファイル/フォルダ)が載っているディスクの名前(例 mmcblk0 / sda)
disk_of_path() {
    local src pk
    src="$(findmnt -no SOURCE -T "$1" 2>/dev/null | head -n1)"
    [ -n "$src" ] || return 0
    pk="$(lsblk -no PKNAME "$src" 2>/dev/null | head -n1)"
    if [ -n "$pk" ]; then printf '%s' "$pk"; else printf '%s' "${src##*/}"; fi
}

scan_candidates() {
    local boot_disk img_disk line name type tran rm size model serial labels
    CAND_NAME=(); CAND_MODEL=(); CAND_SIZE=(); CAND_SERIAL=(); CAND_LABELS=()
    EXCL_BOOT=0; EXCL_IMGUSB=0; EXCL_SMALL=0; EXCL_NOTUSB=0
    boot_disk="$(disk_of_path /)"
    [ -n "$boot_disk" ] || die "この機械の起動ディスクを特定できません。安全のため止まります"
    img_disk="$(disk_of_path "$INIT_SD_IMG_DIR")"
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        name="$(lsblk_field "$line" NAME)"; type="$(lsblk_field "$line" TYPE)"
        tran="$(lsblk_field "$line" TRAN)"; rm="$(lsblk_field "$line" RM)"
        size="$(lsblk_field "$line" SIZE)"; model="$(lsblk_field "$line" MODEL)"
        serial="$(lsblk_field "$line" SERIAL)"
        [ "$type" = "disk" ] && [ -n "$name" ] || continue
        if [ "$name" = "$boot_disk" ]; then EXCL_BOOT=$((EXCL_BOOT + 1)); continue; fi
        if [ -n "$img_disk" ] && [ "$name" = "$img_disk" ]; then EXCL_IMGUSB=$((EXCL_IMGUSB + 1)); continue; fi
        if [ "$tran" != "usb" ] || [ "$rm" != "1" ]; then EXCL_NOTUSB=$((EXCL_NOTUSB + 1)); continue; fi
        case "$size" in ''|*[!0-9]*) size=0 ;; esac
        if [ "$size" -lt "$INIT_SD_MIN_BYTES" ]; then EXCL_SMALL=$((EXCL_SMALL + 1)); continue; fi
        labels="$(lsblk -nr -o LABEL "/dev/$name" 2>/dev/null | sed '/^$/d' | tr '\n' ' ')"
        labels="${labels%" "}"
        CAND_NAME+=("$name"); CAND_MODEL+=("$model"); CAND_SIZE+=("$size")
        CAND_SERIAL+=("$serial"); CAND_LABELS+=("$labels")
    done < <(lsblk -dbP -o NAME,TYPE,TRAN,RM,SIZE,MODEL,SERIAL 2>/dev/null)
}

gb() { printf '%s' "$(($1 / 1000000000))"; }

choose_device() {
    local i n ans again
    while true; do
        scan_candidates
        if [ "${#CAND_NAME[@]}" -eq 0 ]; then
            echo "書き込める SD カードが見つかりません。" >&2
            echo "  ・SD カードをカードリーダーに入れ、この機械の USB に挿してください" >&2
            echo "  ・容量は 8GB 以上が必要です" >&2
            [ "$EXCL_SMALL" -eq 0 ] || echo "  ・容量が足りないため除いたもの: $EXCL_SMALL 個" >&2
            [ "$EXCL_NOTUSB" -eq 0 ] || echo "  ・USB の取り外し可能なディスクではないため除いたもの: $EXCL_NOTUSB 個" >&2
            die "挿し直してから、もう一度実行してください"
        fi
        say "書き込み先の SD カードを選びます(中身はすべて消えます)。"
        say "  この機械の起動ディスクと、この USB 自身は、候補に出していません。"
        say
        for i in "${!CAND_NAME[@]}"; do
            printf '  %d) 型番: %s / 容量: %sGB / シリアル: %s\n' "$((i + 1))" "${CAND_MODEL[$i]:-(不明)}" \
                "$(gb "${CAND_SIZE[$i]}")" "${CAND_SERIAL[$i]:-(なし)}"
            printf '     今の中身のラベル: %s   [%s]\n' "${CAND_LABELS[$i]:-(なし・空)}" "${CAND_NAME[$i]}"
        done
        say
        read_line ans "番号を入力(0 でやめる): "
        case "$ans" in
            0) die "やめました。何も書き込んでいません" ;;
            ''|*[!0-9]*) say "番号で選んでください。"; continue ;;
        esac
        n=$((ans - 1))
        if [ "$ans" -lt 1 ] || [ "$ans" -gt "${#CAND_NAME[@]}" ]; then say "一覧にある番号で選んでください。"; continue; fi
        DEV_NAME="${CAND_NAME[$n]}"; DEV="/dev/$DEV_NAME"; DEV_MODEL="${CAND_MODEL[$n]}"
        DEV_SIZE="${CAND_SIZE[$n]}"; DEV_SERIAL="${CAND_SERIAL[$n]}"; DEV_LABELS="${CAND_LABELS[$n]}"
        say
        say "選んだもの: $DEV_MODEL ${DEV_SIZE:+$(gb "$DEV_SIZE")GB} シリアル ${DEV_SERIAL:-(なし)}"
        read_line again "間違いがないよう、デバイス名( $DEV_NAME )をそのまま打ち直してください(0 で選び直し): "
        if [ "$again" = "0" ]; then continue; fi
        if [ "$again" != "$DEV_NAME" ]; then
            die "デバイス名が一致しません。取り違え防止のため、何も書き込まずに止まります。最初からやり直してください"
        fi
        return 0
    done
}

# 書く直前に、選んだディスクを「シリアル・型番・容量」で見つけ直す。見つからない/増えた/名前が変わった → 止まる。
reverify_device() {
    local i found=0 name=""
    scan_candidates
    for i in "${!CAND_NAME[@]}"; do
        if [ "${CAND_SERIAL[$i]}" = "$DEV_SERIAL" ] && [ "${CAND_MODEL[$i]}" = "$DEV_MODEL" ] \
            && [ "${CAND_SIZE[$i]}" = "$DEV_SIZE" ]; then
            found=$((found + 1)); name="${CAND_NAME[$i]}"
        fi
    done
    [ "$found" -ge 1 ] || die "選んだ SD カード(シリアル ${DEV_SERIAL:-なし})が見つかりません。抜き挿しされたかもしれません。何も書き込んでいません"
    [ "$found" -eq 1 ] || die "同じシリアルのディスクが複数あり、見分けられません。1 枚だけにして、やり直してください。何も書き込んでいません"
    [ "$name" = "$DEV_NAME" ] || die "デバイス名が $DEV_NAME から $name に変わりました(挿し直しがあったようです)。念のため、何も書き込まずに止まります。最初からやり直してください"
}

# --- 質問(1 項目ずつ。Enter で既定、0 で戻る) --------------------------------

# 戻り値: 0=進む / 10=戻る
q_host() {
    local def ans
    def="$(printf 'PC%05d' $(( (RANDOM * 32768 + RANDOM) % 100000 )))"
    while true; do
        say
        say "【1/4】この機械の名前(ホスト名)"
        say "  PC と数字 5 桁をおすすめします。英数字とハイフンだけ使えます。"
        read_line ans "ホスト名 [$def](Enter でこの名前、0 で戻る): "
        [ "$ans" != "0" ] || return 10
        [ -n "$ans" ] || ans="$def"
        if [[ "$ans" =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$ ]]; then HOST_NEW="$ans"; return 0; fi
        say "使えない文字があります。英数字とハイフンだけにしてください。"
    done
}

q_password() {
    local pw pw2
    while true; do
        say
        say "【2/4】pi ユーザーのログイン用パスワード"
        say "  8 文字以上。入力しても画面には出ません。"
        read_secret pw "パスワード(0 で戻る): "
        if [ "$pw" = "0" ]; then pw=""; return 10; fi
        if [ "${#pw}" -lt 8 ]; then say "8 文字以上にしてください。"; continue; fi
        read_secret pw2 "もう一度: "
        if [ "$pw" != "$pw2" ]; then say "2 回の入力が違います。もう一度。"; continue; fi
        PWHASH="$(printf '%s' "$pw" | openssl passwd -6 -stdin)" || die "パスワードを処理できませんでした"
        [ -n "$PWHASH" ] || die "パスワードを処理できませんでした"
        pw=""; pw2=""
        return 0
    done
}

wifi_add() {  # $1=ssid $2=psk(同じ名前は置き換える)
    local i
    for i in "${!WIFI_SSID[@]}"; do
        if [ "${WIFI_SSID[$i]}" = "$1" ]; then WIFI_PSK[i]="$2"; return 0; fi
    done
    WIFI_SSID+=("$1"); WIFI_PSK+=("$2")
}

# この機械に保存済みの Wi-Fi の名前を 1 行ずつ(nmcli の -t 出力 NAME:TYPE、: は \: になる)
saved_wifi_names() {
    local line type name
    nmcli -t -f NAME,TYPE connection show 2>/dev/null | while IFS= read -r line; do
        type="${line##*:}"; name="${line%:*}"; name="${name//\\:/:}"
        case "$type" in 802-11-wireless|wifi) printf '%s\n' "$name" ;; esac
    done
}

wifi_pick_saved() {
    local -a names=()
    local n ans psk ssid
    while IFS= read -r n; do names+=("$n"); done < <(saved_wifi_names)
    if [ "${#names[@]}" -eq 0 ]; then say "  この機械に保存済みの Wi-Fi はありません。"; return 0; fi
    say "  この機械に保存済みの Wi-Fi:"
    for n in "${!names[@]}"; do printf '    %d) %s\n' "$((n + 1))" "${names[$n]}"; done
    read_line ans "  番号(Enter でやめる): "
    case "$ans" in ''|*[!0-9]*) return 0 ;; esac
    if [ "$ans" -lt 1 ] || [ "$ans" -gt "${#names[@]}" ]; then say "  一覧にある番号を選んでください。"; return 0; fi
    n="${names[$((ans - 1))]}"
    psk="$(nmcli -s -g 802-11-wireless-security.psk connection show "$n" 2>/dev/null)"
    if [ -z "$psk" ]; then
        say "  「$n」はパスワードを取り出せませんでした(パスワード無し・社内認証などは未対応)。"
        return 0
    fi
    ssid="$(nmcli -g 802-11-wireless.ssid connection show "$n" 2>/dev/null)"
    [ -n "$ssid" ] || ssid="$n"
    wifi_add "$ssid" "$psk"
    say "  Wi-Fi「$ssid」を追加しました(パスワードは画面に出しません)。"
}

wifi_add_typed() {
    local ssid psk psk2
    read_line ssid "  Wi-Fi の名前(Enter でやめる): "
    [ -n "$ssid" ] || return 0
    read_secret psk "  Wi-Fi のパスワード(8〜63 文字、画面に出ません): "
    if [ "${#psk}" -lt 8 ] || [ "${#psk}" -gt 63 ]; then say "  パスワードは 8〜63 文字にしてください。追加しませんでした。"; return 0; fi
    read_secret psk2 "  もう一度: "
    if [ "$psk" != "$psk2" ]; then say "  2 回の入力が違うため、追加しませんでした。"; return 0; fi
    wifi_add "$ssid" "$psk"
    say "  Wi-Fi「$ssid」を追加しました。"
}

q_wifi() {
    local ans i
    while true; do
        say
        say "【3/4】Wi-Fi(なくても、いくつでも)"
        if [ "${#WIFI_SSID[@]}" -gt 0 ]; then
            say "  いま入れる予定: $(printf '「%s」 ' "${WIFI_SSID[@]}")"
        else
            say "  いま入れる予定: なし"
        fi
        say "  1) 名前とパスワードを入力して追加"
        say "  2) この機械に保存済みの Wi-Fi から選んで追加"
        say "  3) 入れた Wi-Fi を全部取り消す"
        read_line ans "番号(Enter で次へ進む、0 で戻る): "
        case "$ans" in
            0) return 10 ;;
            '') return 0 ;;
            1) wifi_add_typed ;;
            2) wifi_pick_saved ;;
            3) WIFI_SSID=(); WIFI_PSK=(); say "  取り消しました。" ;;
            *) say "1・2・3 のどれかを入力するか、Enter で次へ進んでください。" ;;
        esac
    done
}

default_pubkey_file() {
    local home
    if [ -n "${INIT_SD_SSH_PUBKEY:-}" ]; then printf '%s' "$INIT_SD_SSH_PUBKEY"; return; fi
    home="$(getent passwd "${SUDO_USER:-${USER:-pi}}" 2>/dev/null | cut -d: -f6)"
    [ -n "$home" ] || home="${HOME:-}"
    printf '%s' "$home/.ssh/id_ed25519.pub"
}

q_ssh() {
    local ans keyfile key
    keyfile="$(default_pubkey_file)"
    while true; do
        say
        say "【4/4】SSH の公開鍵(遠隔ログイン用)"
        if [ -f "$keyfile" ]; then
            say "  1) この機械の鍵を使う(おすすめ。SSH は鍵だけで入れます): $keyfile"
        else
            say "  (この機械には既定の鍵がありません: $keyfile)"
        fi
        say "  2) 鍵なし(パスワードで SSH する)"
        say "  3) 公開鍵の 1 行を貼り付ける"
        read_line ans "番号(Enter で既定、0 で戻る): "
        if [ -z "$ans" ]; then if [ -f "$keyfile" ]; then ans=1; else ans=2; fi; fi
        case "$ans" in
            0) return 10 ;;
            1)
                if [ ! -f "$keyfile" ]; then say "その鍵はありません。"; continue; fi
                key="$(head -n1 "$keyfile")"
                if [[ "$key" != ssh-* ]]; then say "公開鍵(ssh- で始まる 1 行)ではないようです。"; continue; fi
                SSH_KEY="$key"; return 0 ;;
            2) SSH_KEY=""; return 0 ;;
            3)
                read_line key "公開鍵(ssh-ed25519 ... で始まる 1 行): "
                if [[ "$key" != ssh-* ]]; then say "ssh- で始まる 1 行を貼り付けてください。"; continue; fi
                SSH_KEY="$key"; return 0 ;;
            *) say "1・2・3 のどれかを入力してください。" ;;
        esac
    done
}

ask_all() {
    local step=0 rc
    while [ "$step" -lt 4 ]; do
        case "$step" in
            0) q_host; rc=$? ;;
            1) q_password; rc=$? ;;
            2) q_wifi; rc=$? ;;
            3) q_ssh; rc=$? ;;
        esac
        if [ "$rc" -eq 10 ]; then
            if [ "$step" -eq 0 ]; then return 10; fi
            step=$((step - 1))
        else
            step=$((step + 1))
        fi
    done
}

# --- 実行前の確認(4 区分) ------------------------------------------------------

show_plan() {
    local s
    say
    say "==================== 実行前の確認 ===================="
    say "■ 引き継ぐ(この機械から SD へ渡すもの)"
    if [ "${#WIFI_SSID[@]}" -gt 0 ]; then
        say "  ・Wi-Fi の名前: $(printf '「%s」 ' "${WIFI_SSID[@]}")(パスワードも渡します。画面には出しません)"
    else
        say "  ・Wi-Fi: なし"
    fi
    if [ -n "$SSH_KEY" ]; then say "  ・SSH の公開鍵(この機械の鍵)"; else say "  ・SSH の公開鍵: なし(パスワードで SSH します)"; fi
    say "■ 消える"
    say "  ・SD カード $DEV_NAME(${DEV_MODEL:-型番不明} $(gb "$DEV_SIZE")GB、シリアル ${DEV_SERIAL:-なし})の中身が、すべて消えます"
    say "    今の中身のラベル: ${DEV_LABELS:-(なし・空)}"
    say "■ 変わる(SD が次のとおりになります)"
    say "  ・OS: ${IMG_XZ##*/}"
    say "  ・ホスト名: $HOST_NEW"
    say "  ・ユーザー pi のパスワード: 今入力したもの"
    s="なし"; [ "${#WIFI_SSID[@]}" -eq 0 ] || s="${#WIFI_SSID[@]} 件"
    say "  ・Wi-Fi: $s"
    say "■ 変わらない"
    say "  ・この機械の中身、この USB の中身、$DEV_NAME 以外のディスク"
    say "======================================================"
}

# --- 書き込み ------------------------------------------------------------

yq() {  # YAML の二重引用符つき文字列
    local s="${1//\\/\\\\}"
    s="${s//\"/\\\"}"
    printf '"%s"' "$s"
}

cleanup_boot() {
    if [ -n "$BOOT_MNT" ]; then
        umount "$BOOT_MNT" 2>/dev/null || true
        rmdir "$BOOT_MNT" 2>/dev/null || true
        BOOT_MNT=""
    fi
}

write_cloud_init() {
    local boot="$1" i ap=""
    umask 077
    {
        echo "#cloud-config"
        echo "hostname: $HOST_NEW"
        echo "manage_etc_hosts: true"
        echo "enable_ssh: true"
        if [ -n "$SSH_KEY" ]; then echo "ssh_pwauth: false"; else echo "ssh_pwauth: true"; fi
        echo "timezone: Asia/Tokyo"
        echo "keyboard:"
        echo "  model: pc105"
        echo "  layout: jp"
        echo "users:"
        echo "  - name: pi"
        echo "    groups: [sudo, adm, dialout, cdrom, audio, video, plugdev, games, users, input, render, netdev, gpio, i2c, spi]"
        echo "    shell: /bin/bash"
        echo "    lock_passwd: false"
        echo "    passwd: '$PWHASH'"
        echo "    sudo: ALL=(ALL) NOPASSWD:ALL"
        if [ -n "$SSH_KEY" ]; then
            echo "    ssh_authorized_keys:"
            echo "      - $(yq "$SSH_KEY")"
        fi
    } > "$boot/user-data" || return 1
    for i in "${!WIFI_SSID[@]}"; do
        ap+="        $(yq "${WIFI_SSID[$i]}"):"$'\n'
        ap+="          password: $(yq "${WIFI_PSK[$i]}")"$'\n'
    done
    {
        echo "network:"
        echo "  version: 2"
        if [ -n "$ap" ]; then
            echo "  wifis:"
            echo "    renderer: NetworkManager"
            echo "    wlan0:"
            echo "      dhcp4: true"
            echo "      optional: true"
            echo "      regulatory-domain: JP"
            echo "      access-points:"
            printf '%s' "$ap"
        else
            echo "  ethernets:"
            echo "    eth0:"
            echo "      dhcp4: true"
            echo "      optional: true"
        fi
    } > "$boot/network-config" || return 1
    ap=""
    chmod 600 "$boot/user-data" "$boot/network-config" 2>/dev/null || true
}

first_partition() {
    lsblk -lnpo NAME,TYPE "$1" 2>/dev/null | awk '$2 == "part" {print $1; exit}'
}

# 展開後(書き込む)のバイト数。取れなければ空。
image_raw_bytes() {
    xz --robot -l "$IMG_XZ" 2>/dev/null | awk -F'\t' '$1 == "totals" {print $5; exit}'
}

# 書き込んだ SD を、キャッシュでなく本体から読み直して、イメージと同じか確かめる。
verify_written() {
    local raw="$1" want have
    sync
    blockdev --flushbufs "$DEV" 2>/dev/null || true
    if [ -w /proc/sys/vm/drop_caches ]; then echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true; fi
    want="$(xzcat "$IMG_XZ" | sha256sum | awk '{print $1}')"
    have="$(dd if="$DEV" bs=4M count="$raw" iflag=count_bytes,fullblock status=none | sha256sum | awk '{print $1}')"
    [ -n "$want" ] && [ "$want" = "$have" ]
}

write_card() {
    local p part raw
    say "== マウントを外す"
    while IFS= read -r p; do [ -n "$p" ] && { umount "$p" 2>/dev/null || true; }; done \
        < <(lsblk -lnpo NAME,TYPE "$DEV" 2>/dev/null | awk '$2 == "part" {print $1}')

    raw="$(image_raw_bytes)"
    case "$raw" in ''|*[!0-9]*) die "イメージの展開後の大きさを調べられません。何も書き込んでいません" ;; esac

    say "== 書き込み(数分かかります。途中で抜かないでください)"
    # xzcat か dd のどちらかが失敗したら(pipefail)、書きかけなので「完了」とは言わない
    xzcat "$IMG_XZ" | dd of="$DEV" bs=4M iflag=fullblock conv=fsync status=progress \
        || die "書き込みに失敗しました。SD は書きかけです。SD の抜き挿しや、別の USB 口で、最初からやり直してください"
    sync || die "書き込みの最終確認(sync)に失敗しました。SD は書きかけの可能性があります。最初からやり直してください"

    say "== 書き込んだ内容の確認(SD から読み直します)"
    verify_written "$raw" \
        || die "書き込んだ内容が、イメージと一致しません。SD は使えません。最初からやり直してください(別の USB 口やカードで試してください)"
    say "  一致しました"

    partprobe "$DEV" 2>/dev/null || true
    sleep "$INIT_SD_SETTLE_SECS"

    say "== 初回起動の設定を置く"
    part="$(first_partition "$DEV")"
    [ -n "$part" ] || die "書き込み後の SD のパーティションが見えません。SD を抜き挿しして、もう一度実行してください"
    BOOT_MNT="$(mktemp -d)" || die "作業フォルダを作れません"
    trap cleanup_boot EXIT
    mount "$part" "$BOOT_MNT" || die "SD の起動領域(bootfs)をマウントできません"
    if [ ! -f "$BOOT_MNT/user-data" ]; then
        cleanup_boot
        die "このイメージは cloud-init 形式ではありません(user-data がありません)。SD には OS が書き込み済みですが、ホスト名・パスワード・Wi-Fi などは自動では入っていません。手動の設定が必要です(新しい形式のイメージを使うと自動で入ります)"
    fi
    write_cloud_init "$BOOT_MNT" || { cleanup_boot; die "設定ファイルを書けませんでした"; }
    grep -qx "hostname: $HOST_NEW" "$BOOT_MNT/user-data" && [ -s "$BOOT_MNT/network-config" ] \
        || { cleanup_boot; die "設定ファイルを置いたあと、読み直して確認できませんでした。もう一度実行してください"; }
    sync
    umount "$BOOT_MNT" || { cleanup_boot; die "SD の起動領域を安全に外せませんでした(設定が書ききれていない可能性)。もう一度実行してください"; }
    rmdir "$BOOT_MNT" 2>/dev/null || true
    BOOT_MNT=""
    trap - EXIT
    udisksctl power-off -b "$DEV" >/dev/null 2>&1 || true
    sync
}

show_done() {
    say
    say "✅ 完了しました。SD カードを取り外せます。"
    say "   ホスト名: $HOST_NEW / ユーザー: pi / Wi-Fi: ${#WIFI_SSID[@]} 件 / SSH: $([ -n "$SSH_KEY" ] && echo 鍵 || echo パスワード)"
    say
    say "次の手順:"
    say "  1. SD カードを新しいラズパイに挿して、電源を入れる"
    say "  2. 2〜3 分待つ(初回は自動で設定が行われます。途中で電源を切らないでください)"
    say "  3. USB の presence-hub-kit にある「このUSBからコピー」をダブルクリックする"
}

main() {
    local ans rc
    case "${1:-}" in -h|--help) sed -n '2,19p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; return 0 ;; esac
    [ "$(id -u)" -eq 0 ] || die "sudo bash $0 で実行してください(SD に書き込むには管理者権限が要ります)"
    find_image
    say "== SD カードを初期化します(OS: ${IMG_XZ##*/})"
    while true; do
        choose_device
        ask_all; rc=$?
        [ "$rc" -eq 10 ] || break
    done
    show_plan
    read_line ans "この内容で SD カードを消して書き込みます。よろしいですか? [y/N]: "
    case "$ans" in y|Y|yes|YES) ;; *) die "やめました。何も書き込んでいません" ;; esac
    say "== イメージの検証"
    verify_image
    reverify_device
    write_card
    show_done
}

[[ "${BASH_SOURCE[0]}" == "$0" ]] && main "$@"
