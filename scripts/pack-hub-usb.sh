#!/usr/bin/env bash
# pack-hub-usb.sh — コピー元のラズパイから USB へ、2台目ハブ用のキットを書き出す。
#
#   bash scripts/pack-hub-usb.sh /media/pi/USB
#   bash scripts/pack-hub-usb.sh /home/pi/hub-kit-staging   (USB でなく任意のフォルダでもよい。
#                                                            後で presence-hub-kit を USB へ丸ごとコピーする)
#
# キットにはコピー元の子一覧・Oracle パスワード・AP パスワードを載せない。
# 既定では「ネット無しで導入できる部品」(apt の .deb 一式と照合表)も同梱する
# (scripts/pack-offline-kit.sh。ネットから約1GBを取得し、10〜20分かかる)。
#   PACK_OFFLINE=0   従来どおりオンライン前提のキットにする(部品は入れない)
#   PACK_OFFLINE_CMD 部品を作るスクリプトの差し替え(テスト用。旧名 PACK_OFFLINE_SCRIPT も同じ)
#   PACK_OFFLINE_REUSE=<既存キットのフォルダ>  部品をネットに出ずに既存キットから再利用する。
#                                              条件が合わないときは止まる(PRESENCE_ALLOW_NETWORK=1 のときだけ
#                                              ネットで取り直す。scripts/pack-offline-kit.sh 参照)
#   PACK_OS_IMAGE=<.img.xz のパス>             USB の os-image/ に、OS イメージ・.sha256・
#                                              init-sd-card.sh・使い方.txt を置き、sha256 を照合する
set -uo pipefail

PACK_REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib/kit-copy.sh
source "$PACK_REPO_DIR/scripts/lib/kit-copy.sh"
# shellcheck source=scripts/lib/wizard-prep.sh
source "$PACK_REPO_DIR/scripts/lib/wizard-prep.sh"

# pack_hub_kit が実際に読んだ secrets のパス。エラー文の案内に使う。
PACK_SECRETS_PATH="${PACK_SECRETS:-/etc/presence-logger/secrets.env}"

pack_rsync_excludes() {
    cat <<'EOF'
.venv
venv
site.env
wifi-switch.conf
fleet/children.conf
fleet/known_macs.json
fleet/hidden_children.json
.kit
*.db
*.db-wal
*.db-shm
*.db-journal
__pycache__
.pytest_cache
.ruff_cache
EOF
}

pack_hub_images() {
    cat <<'EOF'
eclipse-mosquitto:2
presence-logger-oracle-jdbc:latest
presence-logger-bridge:latest
EOF
}

pack_strip_secrets() {
    local re='^(ORACLE_PASSWORD_|WALLET_PASSWORD_|WIFI_AP_PSK=)'
    if [ -n "${1:-}" ] && [ -f "$1" ]; then
        grep -vE "$re" "$1" || true
    else
        grep -vE "$re" || true
    fi
}

# secrets.env は root:docker の 600。手順書どおり pi で走らせると読めない。
# ここを黙って素通りさせると、工場WiFi の PSK が載っていないキットが
# 「✅」付きで現場へ出て、3工程あと(新機が工場網へ繋がろうとしたとき)に
# 初めて失敗する。読めないときだけ sudo へ昇格して読み直す。
#
# 戻り値: 0=読めた(標準出力に中身) / 1=読めなかった / 2=ファイルが無い
pack_read_secrets() {
    local path="$1"
    [ -e "$path" ] || return 2
    if [ -r "$path" ] && cat "$path" 2>/dev/null; then
        return 0
    fi
    echo "secrets.env は root しか読めません: $path" >&2
    if [ "$(id -u)" -eq 0 ]; then
        echo "  root なのに読めませんでした。ファイルの状態を確認してください" >&2
        return 1
    fi
    if ! command -v sudo >/dev/null 2>&1; then
        echo "  sudo がありません。root で実行し直してください" >&2
        return 1
    fi
    # まず聞かずに試す。sudo が NOPASSWD かキャッシュ済みならここで通る。
    sudo -n cat "$path" 2>/dev/null && return 0
    # 端末が無い場所(テスト・cron・ランチャー経由)でパスワードを聞くと
    # 応答できないまま固まる。聞けるときだけ聞く。
    if [ ! -t 0 ] || [ ! -t 2 ]; then
        echo "  端末が無いためパスワードを聞けません。次で実行し直してください:" >&2
        echo "    sudo bash $PACK_REPO_DIR/scripts/pack-hub-usb.sh <USBのマウント先>" >&2
        return 1
    fi
    echo "  管理者権限で読み直します（パスワードを聞かれます）" >&2
    sudo -p "  [sudo] %p のパスワード: " cat "$path" && return 0
    echo "  読めませんでした。sudo を通すか、root で実行し直してください:" >&2
    echo "    sudo bash $PACK_REPO_DIR/scripts/pack-hub-usb.sh <USBのマウント先>" >&2
    return 1
}

# 工場WiFi の PSK がテンプレに残っているかを見る。pack_strip_secrets は
# Oracle と旧AP のパスワードだけを落とすので、ここに WIFI_PSK_* が
# 1つも無いキットは「新機が工場網へ繋がれない」ことが確定している。
#
# 権限バグ(pack_read_secrets)とは別の関所。PSK が載らない経路は他にもある
# (親の secrets.env にそもそも無い / キー名が違う別工場 / strip の正規表現が
# 将来広がりすぎる)。原因ではなく結果を見るので、それら全部を受け止める。
#
# 既定は中止。現場へ着いてから「繋がらない」で気づくのが最悪なので、
# USB を書いた人の目の前で止める。PSK を意図的に載せない運用
# (別工場へ持っていく / 後から手で入れる)は PACK_ALLOW_NO_PSK=1 で明示する。
pack_check_factory_psk() {
    local tmpl="$1"
    grep -qE '^WIFI_PSK_' "$tmpl" 2>/dev/null && return 0
    if [ "${PACK_ALLOW_NO_PSK:-}" = "1" ]; then
        echo "⚠ 工場WiFi の PSK がキットにありません（PACK_ALLOW_NO_PSK=1 のため続行）" >&2
        echo "  新機では初期設定のあと、手で PSK を入れないと工場網へ繋がりません" >&2
        return 0
    fi
    echo "工場WiFi の PSK がキットに載りません（WIFI_PSK_* が1つもない）" >&2
    echo "  このまま渡すと、新機は工場網へ繋がれません。" >&2
    echo "  コピー元のラズパイの $PACK_SECRETS_PATH に WIFI_PSK_* があるか確認してください。" >&2
    echo "  意図的に載せないなら: PACK_ALLOW_NO_PSK=1 bash $PACK_REPO_DIR/scripts/pack-hub-usb.sh <USBのマウント先>" >&2
    return 1
}

pack_copy_tree() {
    local src="$1" dst="$2"
    pack_rsync_excludes | kit_copy_tree_filtered "$src" "$dst"
}

pack_write_empty_children() {
    local repo="$1"
    mkdir -p "$repo/fleet"
    cat > "$repo/fleet/children.conf" <<'EOF'
# このハブの子Pi。コピー元のラズパイの一覧はコピーしていない。
# デスクトップの「子をこのハブへ付ける」から追加する。
EOF
}

_pack_get() {
    local key="$1" file="$2" line
    line="$(grep -E "^${key}=" "$file" 2>/dev/null | head -1 || true)"
    line="${line#*=}"
    line="${line%%#*}"
    line="${line%"${line##*[![:space:]]}"}"
    line="${line#"${line%%[![:space:]]*}"}"
    if [ "${#line}" -ge 2 ]; then
        case "$line" in
            \"*\") line="${line:1:-1}" ;;
            \'*\') line="${line:1:-1}" ;;
        esac
    fi
    printf '%s\n' "$line"
}

_pack_origin_kv() {
    local k="$1" v="$2"
    if [[ "$v" == *" "* ]]; then
        printf '%s="%s"\n' "$k" "$v"
    else
        printf '%s=%s\n' "$k" "$v"
    fi
}

pack_write_origin() {
    local site="$1" dest="$2"
    mkdir -p "$(dirname "$dest")"
    {
        _pack_origin_kv ORIGIN_HOSTNAME "$(_pack_get HUB_HOSTNAME "$site")"
        _pack_origin_kv ORIGIN_FACTORY_IP "$(_pack_get FACTORY_IP "$site")"
        _pack_origin_kv ORIGIN_FACTORY_SSID "$(_pack_get FACTORY_SSID "$site")"
        _pack_origin_kv ORIGIN_FACTORY_GW "$(_pack_get FACTORY_GW "$site")"
        _pack_origin_kv ORIGIN_FACTORY_DNS "$(_pack_get FACTORY_DNS "$site")"
        _pack_origin_kv ORIGIN_FACTORY_SUBNETS "$(_pack_get FACTORY_SUBNETS "$site")"
        _pack_origin_kv ORIGIN_SNTP_SERVERS "$(_pack_get SNTP_SERVERS "$site")"
        _pack_origin_kv ORIGIN_AP_SSID "$(_pack_get AP_SSID "$site")"
        _pack_origin_kv ORIGIN_ORACLE_HOST "$(_pack_get ORACLE_HOST "$site")"
        _pack_origin_kv ORIGIN_ORACLE_PORT "$(_pack_get ORACLE_PORT "$site")"
        _pack_origin_kv ORIGIN_ORACLE_SERVICE "$(_pack_get ORACLE_SERVICE "$site")"
        _pack_origin_kv ORIGIN_ORACLE_USER "$(_pack_get ORACLE_USER "$site")"
        _pack_origin_kv ORIGIN_ORACLE_TABLE "$(_pack_get ORACLE_TABLE "$site")"
        _pack_origin_kv ORIGIN_PARENT_STA_NO1 "$(_pack_get PARENT_STA_NO1 "$site")"
        _pack_origin_kv ORIGIN_PARENT_STA_NO2 "$(_pack_get PARENT_STA_NO2 "$site")"
        _pack_origin_kv ORIGIN_PARENT_STA_NO3 "$(_pack_get PARENT_STA_NO3 "$site")"
    } > "$dest"
}

pack_blank_identity() {
    local src="$1" dest="$2"
    sed -e 's/^HUB_HOSTNAME=.*/HUB_HOSTNAME=/' \
        -e 's/^AP_SSID=.*/AP_SSID=/' \
        -e 's/^AP_IF=.*/AP_IF=auto/' \
        -e 's/^FACTORY_IP=.*/FACTORY_IP=/' \
        -e 's/^HOME_SSID=.*/HOME_SSID=/' \
        -e 's/^ADMIN_SSID=.*/ADMIN_SSID=/' \
        "$src" > "$dest"
    # 元に AP_IF の行が無くても、雛形では auto を明示する(名前でなくドライバで選ぶ)。
    grep -q '^AP_IF=' "$dest" || printf 'AP_IF=auto\n' >> "$dest"
}

# コピー元のラズパイでビルドした成果物は載せない。新機はカーネルが違うことがあり、make は
# ソースより新しい .o を見ると再コンパイルを省く。そうして出来た .ko は
# vermagic 不一致で読み込めず、原因が「USB に古い成果物が入っていた」ことだとは
# 分からない形で失敗する。容量も 55MB -> 15MB に落ちる。
pack_driver_excludes() {
    cat <<'EOF'
.git
*.o
*.ko
*.mod
*.mod.c
*.cmd
.*.cmd
*.a
*.symvers
Module.symvers
modules.order
.tmp_versions
EOF
}

# ドライバソースの場所。sudo で走らせると Debian の sudo は HOME を /root に
# 差し替えるので、${HOME}/8821au だけを見ると /home/pi/8821au を見失う。
# 呼び出したユーザ(SUDO_USER)のホームも見る。見つからなければ何も出さない。
pack_find_driver_src() {
    local user_home="" d
    if [ -n "${PACK_DRIVER_SRC-}" ]; then
        printf '%s\n' "$PACK_DRIVER_SRC"
        return 0
    fi
    if [ -n "${SUDO_USER:-}" ]; then
        user_home="$(getent passwd "$SUDO_USER" | cut -d: -f6)"
    fi
    for d in "${PACK_SYSTEM_DRIVER_DIR:-/usr/local/src/8821au}" \
        "${user_home:+$user_home/8821au}" "${HOME:+$HOME/8821au}"; do
        [ -n "$d" ] && [ -d "$d" ] && { printf '%s\n' "$d"; return 0; }
    done
    return 0
}

# ドライバの無いキットは「成功」にしない。新機はフェーズ30 で GitHub から
# clone できないとドングルが使えないのに、以前は黙って ✅ まで進んでいた。
# 意図的に載せないとき(回線のある現場で作る等)だけ PACK_ALLOW_NO_DRIVER=1。
pack_check_driver() {
    local driver="${1:-}"
    [ -n "$driver" ] && [ -d "$driver" ] && return 0
    if [ "${PACK_ALLOW_NO_DRIVER:-}" = "1" ]; then
        echo "⚠ ドングルのドライバソースをキットに載せていません（PACK_ALLOW_NO_DRIVER=1 のため続行）" >&2
        echo "  新機のフェーズ30 は GitHub から clone します。インターネットが要ります。" >&2
        return 0
    fi
    echo "ドングルのドライバソース(8821au)が見つかりません。" >&2
    echo "  見た場所: /usr/local/src/8821au${SUDO_USER:+, ~$SUDO_USER/8821au}, ${HOME:-}/8821au" >&2
    echo "  場所を指定する: sudo PACK_DRIVER_SRC=/home/pi/8821au bash $PACK_REPO_DIR/scripts/pack-hub-usb.sh <USBのマウント先>" >&2
    echo "  載せずに作るなら: PACK_ALLOW_NO_DRIVER=1 を付ける" >&2
    return 1
}

pack_copy_driver() {
    local src="${1:-}" dest="$2"
    [ -n "$src" ] && [ -d "$src" ] || return 0
    pack_driver_excludes | kit_copy_tree_filtered "$src" "$dest"
}

pack_save_images() {
    local dest="$1" img resolved name
    mkdir -p "$dest"
    while IFS= read -r img; do
        [ -n "$img" ] || continue
        if docker image inspect "$img" >/dev/null 2>&1; then
            resolved="$img"
        elif docker image inspect "${img%:latest}" >/dev/null 2>&1; then
            resolved="${img%:latest}"
        else
            echo "イメージが見つかりません: $img （親で docker compose up --build 済みか確認）" >&2
            return 1
        fi
        name="${resolved##*/}"
        name="${name%%:*}"
        echo "==> docker save $resolved"
        docker save --platform linux/arm64 -o "$dest/${name}.tar" "$resolved" || return 1
    done < <(pack_hub_images)
}

# オフライン部品を同梱するか。PACK_OFFLINE=0 か、イメージを載せない(PACK_SKIP_DOCKER=1)ときは同梱しない
# (イメージ無しのキットはどのみちネットが要る)。
pack_offline_enabled() {
    [ "${PACK_OFFLINE:-1}" != "0" ] && [ "${PACK_SKIP_DOCKER:-}" != "1" ]
}

# $1: 書き出し先  $2: オフライン部品の有無(1=同梱 0=なし。既定 1)
pack_write_readme() {
    local offline="${2:-1}"
    {
        cat <<'EOF'
presence-hub-kit — 2台目ハブの USB キット
========================================
SD を初期化し直すときは os-image/ の使い方.txt を見てください。
  SD を作り直すとき: ① SD カードを挿す ② os-image/init-sd-card.sh を sudo で実行
  ③ 質問に答える ④ できた SD を新しいラズパイに挿す ⑤ USB の「このUSBからコピー」へ

この USB にはコピー元のラズパイの設定一式とコンテナイメージが入っています。
工場WiFi のパスワードも入っています。鍵と同じ扱いをし、使い終わったら消してください。
Oracle のパスワードと新しい AP のパスワードは載せていません（初期設定で聞きます）。

EOF
        # 画面の案内と同じ関数（質問の定義表）から作る。ずれ防止。
        wizard_prep_guide
        if [ "$offline" = "1" ]; then
            cat <<'EOF'

ネットワークについて（この USB だけで導入できます）:
  この USB には、導入に必要な部品（パッケージ・コンテナイメージ・ドングルのドライバ）がすべて入っています。
  新しい Pi がインターネットにつながっていなくても、最後まで導入できます。
  ・コピーの直後に、USB から読んだファイルが壊れていないか自動で照合します（1〜数分）。
    「USB が壊れているか、コピーが途中で止まりました」と出たら、USB の挿し直しか作り直しが必要です
  ・導入を始める前にも、部品が足りないか全体を点検します。足りないときは、この Pi には何も入れずに
    止まり、何が足りないかを表示します（コピー元のラズパイで USB を作り直してください）
  ・現場でネットにつなげて、足りない分をネットから補ってよいときだけ:
      sudo PRESENCE_ALLOW_NETWORK=1 bash ~/projects/presence-logger/scripts/bootstrap-hub.sh
  ・カメラを兼ねるハブ（HUB_MODE=0）は、カメラ検知のイメージが入っていないため、この USB だけでは導入できません
  ・この USB は社内（自社の Pi 同士）での利用を前提にしています（.kit/offline/LICENSE-NOTE.txt）
  ・USB の空きは 1.8GB 以上、新しい Pi の / の空きは 6.5GiB 以上が必要です
EOF
        else
            cat <<'EOF'

ネットワークについて（この USB はネットが要るキットです）:
  この USB にはオフライン用の部品を入れていません。新しい Pi をインターネットにつなげてから導入してください
  （パッケージの取得に使います）。ネット無しで導入したいときは、コピー元のラズパイで USB を作り直してください。
EOF
        fi
        cat <<'EOF'

新機（Raspberry Pi OS Desktop が入った素の Pi）での手順:

1. この USB を挿す（下記の USB8G は実際の USB 名に置き換える）
   別のアプリが既に入っている Pi なら、先に点検する（何も変更しません）:
     bash /media/pi/USB8G/presence-hub-kit/preflight-new-hub.sh
   最後の行に「進めてはいけません」があれば、ここで止めて相談してください
   （~/projects/presence-logger に別のアプリがある場合は、コピーの段階で止まります）
2. ファイルマネージャで presence-hub-kit を開き、
   「このUSBからコピー」をダブルクリックする
   （開かないときはターミナルで）
     bash /media/pi/USB8G/presence-hub-kit/copy-to-this-pi.sh
3. コピーが終わると、同じ画面で点検が走り、続けて「ハブ初期設定」が自動で始まります
   ・点検に BLOCK が出たとき（/ の空きが 6.5GiB 未満のときを含む）は始まりません。表示に従って直してから、デスクトップの「ハブ初期設定」をクリックする
   ・それ以外の注意（WARN）は画面に出さず、~/projects/presence-logger/.kit/preflight.log に記録します
   ・自動で始まらないとき（ターミナルから流したとき・古い USB）は、デスクトップの「ハブ初期設定」をクリックする
   ・自動で始めたくないときは: COPY_NO_WIZARD=1 bash /media/pi/USB8G/presence-hub-kit/copy-to-this-pi.sh
4. 上の「準備するもの」を手元に置いて、質問に順に答える（Enter でコピー元の値になる項目もあります）
5. 終わったら再起動し、デスクトップの「子をこのハブへ付ける」で子を追加する

コピー元のラズパイと同じ PC番号・工場の固定IPを入れると、確認の質問が出ます。
コピー元を動かしたままにするときは、別の PC番号・固定IPを入れてください。
EOF
    } > "$1"
}

pack_write_copy_desktop() {
    cat > "$1" <<'EOF'
[Desktop Entry]
Type=Application
Version=1.0
Name=このUSBからコピー
Name[ja]=このUSBからコピー
Comment=この Raspberry Pi にハブ一式をコピーし、続けて初期設定を始めます
Exec=lxterminal -t "ハブをコピー" -e bash -c "kit=\\$(find /media /run/media \\"\\$HOME\\" -name copy-to-this-pi.sh 2>/dev/null | head -1); if [ -z \\"\\$kit\\" ]; then echo USB の copy-to-this-pi.sh が見つかりません; else bash \\"\\$kit\\"; fi; echo; read -r -p 'Enterで閉じる '"
Icon=media-removable
Terminal=false
Categories=Utility;
EOF
}

# オフライン部品(apt の .deb 一式・照合表)を作る。ネットから約1GBを取得するので時間がかかる。
# root(sudo)で動いているときは、取得だけ元のユーザーで行う(システムの apt・dpkg には触らない。
# 隔離した作業ディレクトリ・非 root で取得する設計のため)。
pack_build_offline() {
    local kit="$1" t0=$SECONDS rc el
    local cmd="${PACK_OFFLINE_CMD:-${PACK_OFFLINE_SCRIPT:-$PACK_REPO_DIR/scripts/pack-offline-kit.sh}}"
    local -a pre=()
    if [ -n "${PACK_OFFLINE_REUSE:-}" ]; then
        # 既存キットの部品を再利用する。ネットに出るかどうかは pack-offline-kit.sh が決める
        # (再利用できなければ止まり、PRESENCE_ALLOW_NETWORK=1 のときだけ取り直す)
        echo "==> オフライン用の部品を、既存のキットから再利用して作ります（ネットには出ません）: $PACK_OFFLINE_REUSE"
    else
        echo "==> オフライン用の部品を作ります（ネットから約1GBを取得します。回線次第で10〜20分かかります）"
    fi
    mkdir -p "$kit/.kit/offline" || return 1
    if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then
        # 権限を落とした側(pack-offline-kit.sh)が読み書きする場所だけを渡す。
        #   offline        … 書く(apt・images.lock・SHA256SUMS)
        #   docker-images  … ハッシュ表が読む。docker save は root が 0600 で作る(再利用時は書き込みも)
        #   driver         … ハッシュ表が読む
        # origin.env / secrets.env.template / site.env.template は部品作成が読まないので渡さない(0600 のまま)。
        local d
        for d in offline docker-images driver; do
            [ -d "$kit/.kit/$d" ] || continue
            chown -R "$SUDO_USER:$SUDO_USER" "$kit/.kit/$d" || return 1
        done
        pre=(runuser -u "$SUDO_USER" -- env "HOME=$(getent passwd "$SUDO_USER" | cut -d: -f6)")
    fi
    "${pre[@]}" bash "$cmd" "$kit"; rc=$?
    el=$((SECONDS - t0))
    if [ "$rc" -ne 0 ]; then
        echo "❌ オフライン用の部品を作れませんでした（${el}秒で中断）。上のメッセージが原因です" >&2
        if [ -n "${PACK_OFFLINE_REUSE:-}" ]; then
            echo "   再利用できない理由は上に出ています。ネットで取り直してよいときだけ PRESENCE_ALLOW_NETWORK=1 を付けてください" >&2
        else
            echo "   ネットにつないでからもう一度実行してください。ネット無しの現場で作るなら PACK_OFFLINE=0（導入側でネットが要ります）" >&2
        fi
        return 1
    fi
    echo "   オフライン部品の作成: $((el / 60))分$((el % 60))秒"
}

# 1 ファイルを、USB(FAT)を詰まらせないよう小さな塊ごとに書く。塊ごとに fsync と sync、速度制限つき。
#   $1 元  $2 先
#   BWLIMIT_KBPS      速度の上限(KB/秒、既定 4096=約 4MB/秒。0 で制限なし)
#   PACK_COPY_CHUNK_MB 1 回に書く塊の大きさ(MB、既定 64)
# 1 回でも失敗したら、そこで止まって失敗を返す(書きかけのまま成功にしない)。
pack_copy_throttled() {
    local src="$1" dst="$2" bw="${BWLIMIT_KBPS:-4096}" cmb="${PACK_COPY_CHUNK_MB:-64}"
    local size chunks i t0 ms need
    case "$bw" in ''|*[!0-9]*) echo "BWLIMIT_KBPS は数字(KB/秒)で指定してください: $bw" >&2; return 1 ;; esac
    case "$cmb" in ''|*[!0-9]*|0) echo "PACK_COPY_CHUNK_MB は 1 以上の数字で指定してください: $cmb" >&2; return 1 ;; esac
    size="$(stat -c %s "$src")" || return 1
    : > "$dst" || return 1
    chunks=$(( (size + cmb * 1048576 - 1) / (cmb * 1048576) ))
    for ((i = 0; i < chunks; i++)); do
        t0=$(date +%s%N)
        dd if="$src" of="$dst" bs=1M skip=$((i * cmb)) seek=$((i * cmb)) count="$cmb" \
            conv=notrunc,fsync status=none \
            || { echo "コピーに失敗しました($((i + 1))/$chunks 個目で停止): $dst" >&2; return 1; }
        sync || { echo "USB への書き込みの確定(sync)に失敗しました: $dst" >&2; return 1; }
        if [ "$bw" -gt 0 ]; then
            # この塊を書くのに最低限かけるべき時間(ミリ秒)まで、足りない分だけ待つ
            need=$(( cmb * 1048576 * 1000 / (bw * 1024) ))
            ms=$(( ($(date +%s%N) - t0) / 1000000 ))
            if [ "$ms" -lt "$need" ]; then
                sleep "$(printf '%d.%03d' $(( (need - ms) / 1000 )) $(( (need - ms) % 1000 )))"
            fi
        fi
    done
    [ "$(stat -c %s "$dst")" = "$size" ] || { echo "コピー先の大きさが元と違います: $dst" >&2; return 1; }
}

# SD の初期化の道具を、キット(presence-hub-kit)の隣の os-image/ に置く。
#   $1 OS イメージ(*.img.xz)  $2 USB のマウント先
# イメージ本体・.sha256・初期化スクリプト・使い方.txt を置き、コピー後に sha256 を照合する。
# イメージは塊ごとに sync・速度制限つきで書く(pack_copy_throttled)。書いたあとは、キャッシュを捨てて
# 読み直して sha256sum -c し、小さいファイルは元と突き合わせる。1 つでも合わなければ失敗を返す。
# 元のイメージの隣に <名前>.sha256 があれば、まず元のイメージがそれと合っているか確かめる(壊れた元を配らない)。
pack_place_os_image() {
    local img="${1:-}" dest_root="${2:?USB のマウント先を指定してください}" dir name want have f
    local -a pairs
    if [ -z "$img" ] || [ ! -f "$img" ]; then
        echo "OS イメージが見つかりません: ${img:-(未指定)}" >&2
        return 1
    fi
    case "$img" in
        *.img.xz) ;;
        *) echo "OS イメージは .img.xz のファイルを指定してください: $img" >&2; return 1 ;;
    esac
    name="${img##*/}"
    dir="$dest_root/os-image"
    echo "==> OS イメージの元ファイルを確かめます(少し時間がかかります)"
    have="$(sha256sum "$img" | awk '{print $1}')"
    if [ -f "$img.sha256" ]; then
        want="$(awk 'NR==1 {print $1}' "$img.sha256")"
        if [ "$want" != "$have" ]; then
            echo "元の OS イメージが、隣の $name.sha256 と一致しません(ダウンロードが途中かもしれません)。USB には何も置いていません" >&2
            return 1
        fi
    fi
    mkdir -p "$dir" || return 1
    # 前回置いた別のイメージが残っていると、初期化スクリプトが取り違えるので、この os-image/ の古いイメージだけ消す
    for f in "$dir"/*.img.xz "$dir"/*.img.xz.sha256; do
        [ -e "$f" ] || continue
        case "${f##*/}" in "$name"|"$name.sha256") continue ;; esac
        echo "   古いイメージを消します: ${f##*/}"
        rm -f "$f" || return 1
    done
    echo "==> USB へコピーします(塊ごとに書き込みを確定し、速度は ${BWLIMIT_KBPS:-4096}KB/秒まで)"
    pack_copy_throttled "$img" "$dir/$name" || return 1
    printf '%s  %s\n' "$have" "$name" > "$dir/$name.sha256" || return 1
    cp "$PACK_REPO_DIR/scripts/init-sd-card.sh" "$dir/init-sd-card.sh" || return 1
    cp "$PACK_REPO_DIR/scripts/os-image-usage.txt" "$dir/使い方.txt" || return 1
    chmod 644 "$dir/$name.sha256" "$dir/init-sd-card.sh" "$dir/使い方.txt"
    sync || { echo "USB への書き込みの確定(sync)に失敗しました" >&2; return 1; }
    # USB から読み直して照合する(キャッシュを捨てる。捨てられない環境でも続ける)
    if [ -w /proc/sys/vm/drop_caches ]; then echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true; fi
    echo "==> 照合: USB から読み直します"
    ( cd "$dir" && sha256sum -c "$name.sha256" >/dev/null 2>&1 ) || {
        echo "USB へコピーした OS イメージが元と一致しません。USB の不調かもしれません: $dir/$name" >&2
        return 1
    }
    pairs=("$PACK_REPO_DIR/scripts/init-sd-card.sh|init-sd-card.sh" "$PACK_REPO_DIR/scripts/os-image-usage.txt|使い方.txt")
    for f in "${pairs[@]}"; do
        cmp -s "${f%%|*}" "$dir/${f##*|}" || { echo "USB へコピーした ${f##*|} が元と一致しません" >&2; return 1; }
    done
    [ "$(cat "$dir/$name.sha256")" = "$have  $name" ] \
        || { echo "USB 上の $name.sha256 が想定と違います" >&2; return 1; }
    echo "✅ SD 初期化の道具を置きました(チェックサム一致): $dir"
}

_pack_hub_kit_build() {
    local src="${1:-$PACK_REPO_DIR}" dest_root="${2:?USB のマウント先を指定してください}"
    local kit="$dest_root/presence-hub-kit"
    local site="${PACK_SITE_ENV:-$src/site.env}"
    local secrets="${PACK_SECRETS:-/etc/presence-logger/secrets.env}"
    local driver
    driver="$(pack_find_driver_src)"

    if [ ! -f "$site" ]; then
        echo "コピー元の site.env がありません: $site" >&2
        echo "  コピー元のラズパイで site.env を用意してから pack してください" >&2
        return 1
    fi
    pack_check_driver "$driver" || return 1

    mkdir -p "$kit/payload/presence-logger" "$kit/.kit"
    pack_copy_tree "$src" "$kit/payload/presence-logger"
    pack_write_empty_children "$kit/payload/presence-logger"
    pack_write_origin "$site" "$kit/.kit/origin.env"
    pack_blank_identity "$site" "$kit/.kit/site.env.template"
    local secrets_tmpl="$kit/.kit/secrets.env.template" secrets_raw secrets_rc
    # エラー文で実際に見にいったパスを出すため、関数の外からも参照できるようにする。
    PACK_SECRETS_PATH="$secrets"
    secrets_raw="$(pack_read_secrets "$secrets")"
    secrets_rc=$?
    case "$secrets_rc" in
        0)
            printf '%s\n' "$secrets_raw" | pack_strip_secrets > "$secrets_tmpl"
            ;;
        2)
            printf '# 親の secrets.env がありませんでした。工場WiFi の PSK は後で入れてください。\n' \
                > "$secrets_tmpl"
            ;;
        *)
            # 読めないまま続けると、中身が空のテンプレを載せた USB が
            # 「✅」付きで出来上がる。ここで止めるのが唯一の防波堤。
            echo "キットを作れませんでした（secrets.env を読めていません）" >&2
            return 1
            ;;
    esac
    chmod 600 "$secrets_tmpl" "$kit/.kit/origin.env" "$kit/.kit/site.env.template"
    pack_check_factory_psk "$secrets_tmpl" || return 1
    pack_copy_driver "$driver" "$kit/.kit/driver/8821au"
    local offline=0
    pack_offline_enabled && offline=1
    pack_write_readme "$kit/README.txt" "$offline"
    pack_write_copy_desktop "$kit/このUSBからコピー.desktop"
    cp "$PACK_REPO_DIR/scripts/copy-hub-from-usb.sh" "$kit/copy-to-this-pi.sh"
    cp "$PACK_REPO_DIR/scripts/preflight-new-hub.sh" "$kit/preflight-new-hub.sh"
    chmod 644 "$kit/このUSBからコピー.desktop" "$kit/copy-to-this-pi.sh" "$kit/README.txt" \
        "$kit/preflight-new-hub.sh"

    if [ "${PACK_SKIP_DOCKER:-}" = "1" ]; then
        echo "PACK_SKIP_DOCKER=1 のためイメージは載せていません"
    else
        pack_save_images "$kit/.kit/docker-images" || return 1
    fi

    if [ "$offline" = "1" ]; then
        pack_build_offline "$kit" || return 1
    else
        echo "オフライン用の部品は載せていません（ネットが要るキットです）"
        if [ -n "${PACK_OFFLINE_REUSE:-}" ]; then
            echo "⚠ PACK_OFFLINE_REUSE が指定されていますが、PACK_OFFLINE=0 か PACK_SKIP_DOCKER=1 のため使いません" >&2
        fi
    fi
    if [ -n "${PACK_OS_IMAGE:-}" ]; then
        pack_place_os_image "$PACK_OS_IMAGE" "$dest_root" || return 1
    fi

    echo "✅ USB キットを書きました: $kit"
    echo "   USB でなくフォルダに作った場合は、$kit を USB へ丸ごとコピーしてください"
    echo "   新機で copy-to-this-pi.sh を実行してください"
}

# sudo で作ると出力先が root 所有になる(旧キットは pi 所有だった)。作成後に、実行した人(SUDO_USER)へ戻す。
#  - SUDO_USER が無い/root のとき、root でないときは何もしない(戻す相手がいない/不要)
#  - FAT 系(USB)は所有者を持たない。chown が効かず不要なので、黙って飛ばす
#  - chown に失敗しても作成は成功扱い。警告を1行だけ出す
pack_fix_owner() {
    local kit="$1" made_root="${2:-}" who="${SUDO_USER:-}" fs target
    [ "$(id -u)" -eq 0 ] || return 0
    [ -n "$who" ] && [ "$who" != root ] || return 0
    [ -d "$kit" ] || return 0
    fs="$(stat -f -c %T "$kit" 2>/dev/null || true)"
    case "$fs" in msdos|vfat|fat|exfat|ntfs|ntfs3|fuseblk) return 0 ;; esac
    local -a targets=("$kit")
    # このスクリプトが作った出力先フォルダ自体も root 所有になっている
    [ -n "$made_root" ] && [ -d "$made_root" ] && targets+=("$made_root")
    for target in "${targets[@]}"; do
        if [ "$target" = "$kit" ]; then
            chown -R "$who:$who" "$target" 2>/dev/null
        else
            chown "$who:$who" "$target" 2>/dev/null
        fi || {
            echo "⚠ 出力先の所有者を $who に戻せませんでした（キット自体は出来ています）: $target" >&2
            return 0
        }
    done
    return 0
}

pack_hub_kit() {
    local src="${1:-$PACK_REPO_DIR}" dest_root="${2:?USB のマウント先を指定してください}"
    local made_root="" rc
    [ -d "$dest_root" ] || made_root="$dest_root"
    _pack_hub_kit_build "$src" "$dest_root"; rc=$?
    pack_fix_owner "$dest_root/presence-hub-kit" "$made_root"
    pack_fix_owner "$dest_root/os-image" ""
    return "$rc"
}

main() {
    local dest="${1:-}"
    if [ -z "$dest" ]; then
        echo "使い方: bash $0 /media/pi/USBのマウント先（任意のフォルダでもよい）" >&2
        return 2
    fi
    pack_hub_kit "$PACK_REPO_DIR" "$dest"
}

[[ "${BASH_SOURCE[0]}" == "$0" ]] && main "$@"
