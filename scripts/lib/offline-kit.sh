#!/usr/bin/env bash
# offline-kit.sh — ネットに出られない新機へ、USB だけで導入するための共通関数。
#
# 新機側(bootstrap-hub.sh と各フェーズ)が使う関数だけを置く。ネットへ出る取得処理は
# pack-offline-kit.sh 側にだけ置き、ここからは呼ばない。
#
# 仕組み: USB の .kit/offline/apt をローカル apt リポジトリ(flat repo)として使い、
# APT_CONFIG で apt の参照先を差し替える。システムの /etc/apt には書かない。
#
# 使い方: source scripts/lib/offline-kit.sh; offline_kit_enter "$REPO_DIR"
#
# 環境変数:
#   PRESENCE_ALLOW_NETWORK=1  オフライン専用をやめ、従来どおりネットで補うことを許す
#   OFFLINE_KIT_DIR           キットの場所(既定 <repo>/.kit/offline。テスト用)
#   OFFLINE_KIT_RUN_DIR       apt.conf の置き場(既定 /run/presence-kit)
#   OFFLINE_KIT_LISTS_DIR     apt のリスト置き場(既定 /var/lib/presence-logger/kit-apt-lists)
#   OFFLINE_KIT_KERNEL=1      ヘッダが合わないとき、キット内のカーネルへ入れ替える
#   BOOTSTRAP_DIR             フェーズの置き場(既定 <repo>/scripts/bootstrap)

# 「フェーズファイル<TAB>パッケージ一覧を出す関数」。
# apt-get install を含むフェーズを足したら、ここにも足す(足し忘れはテストが赤くする)。
offline_kit_registry() {
    printf '%s\t%s\n' 10-japanese-input.sh ime_packages
    printf '%s\t%s\n' 20-base-packages.sh base_packages
    printf '%s\t%s\n' 75-sd-mount.sh sd_mount_packages
}

# フェーズの一覧関数に出てこないが、フェーズが使うコマンドの持ち主。
# iw / usbutils は 30-dongle-driver.sh が使う。
offline_kit_extra_packages() {
    printf '%s\n' iw usbutils
}

# ヘッダが合わない新機のカーネルを入れ替えるための部品(推奨付き)。
# 新機の一覧(offline_kit_package_list)には入れない。入れ替えを選んだ時だけ使う。
offline_kit_kernel_packages() {
    printf '%s\n' linux-image-rpi-2712 linux-headers-rpi-2712
}

# ハブで起動するコンテナイメージ。pack-hub-usb.sh の pack_hub_images と同じ並び。
offline_kit_images() {
    printf '%s\n' eclipse-mosquitto:2 presence-logger-oracle-jdbc:latest presence-logger-bridge:latest
}

# docker save の tar 名(pack_save_images と同じ規則)
offline_kit_image_tar_name() {
    local img="$1" name
    name="${img##*/}"
    printf '%s.tar\n' "${name%%:*}"
}

offline_kit_dir() {
    printf '%s\n' "${OFFLINE_KIT_DIR:-${1:?repo}/.kit/offline}"
}

# キット(.kit)の場所。SHA256SUMS のパスは .kit からの相対
offline_kit_root() {
    dirname "$(offline_kit_dir "$1")"
}

# オフライン専用で動くか。kit-info.env があり、ネット補完を許していなければ真。
offline_kit_enabled() {
    local repo="$1"
    [ -f "$(offline_kit_dir "$repo")/kit-info.env" ] || return 1
    [ "${PRESENCE_ALLOW_NETWORK:-}" = "1" ] && return 1
    return 0
}

# キットはあるが、ネット補完を明示されたために使わない状態か(案内表示用)
offline_kit_network_override() {
    [ -f "$(offline_kit_dir "$1")/kit-info.env" ] && [ "${PRESENCE_ALLOW_NETWORK:-}" = "1" ]
}

# 全フェーズから必要パッケージを集める。重複を除き、ソートして出力。空なら失敗。
# docker-ce が入っている機械でも docker.io 一式が出るよう、dpkg-query を偽にして呼ぶ
# (新機には docker-ce は無い。親機で一覧を作ると docker.io が漏れるのを防ぐ)。
offline_kit_package_list() {
    local bdir="${1:?bootstrap_dir}" file func out="" part
    while IFS=$'\t' read -r file func; do
        [ -n "$file" ] || continue
        if [ ! -f "$bdir/$file" ]; then
            echo "フェーズが見つかりません: $bdir/$file" >&2
            return 1
        fi
        part="$(
            dpkg-query() { return 1; }
            # shellcheck disable=SC1090
            # フェーズ末尾の `[[ ... ]] && main` は source 時に偽(戻り値1)になるので、戻り値は見ず、
            # 関数が定義されたかで判断する。
            source "$bdir/$file" >/dev/null 2>&1
            declare -F "$func" >/dev/null || exit 1
            "$func"
        )" || { echo "パッケージ一覧を取れません: $file $func" >&2; return 1; }
        out+="$part"$'\n'
    done < <(offline_kit_registry)
    out+="$(offline_kit_extra_packages)"$'\n'
    out="$(printf '%s' "$out" | sed '/^[[:space:]]*$/d' | sort -u)"
    if [ -z "$out" ]; then
        echo "パッケージ一覧が空です" >&2
        return 1
    fi
    printf '%s\n' "$out"
}

# apt の設定を3つ書く。システムの /etc/apt は読まず、キットのリポジトリだけを見る。
#   apt.conf / kit.list / empty.d
offline_kit_render_apt_conf() {
    local kit_apt="${1:?kit_apt_dir}" lists="${2:?lists_dir}" out="${3:?out_dir}"
    mkdir -p "$out/empty.d" "$lists/partial" || return 1
    printf 'deb [trusted=yes] file:%s ./\n' "$kit_apt" > "$out/kit.list" || return 1
    cat > "$out/apt.conf" <<EOF
Dir::Etc::SourceList "$out/kit.list";
Dir::Etc::SourceParts "$out/empty.d";
Dir::State::Lists "$lists";
Acquire::Languages "none";
EOF
}

# 有効ならキットの apt を使うよう APT_CONFIG を差す。何度呼んでも同じ結果。
offline_kit_enter() {
    local repo="$1" run lists conf
    offline_kit_enabled "$repo" || return 0
    run="${OFFLINE_KIT_RUN_DIR:-/run/presence-kit}"
    lists="${OFFLINE_KIT_LISTS_DIR:-/var/lib/presence-logger/kit-apt-lists}"
    conf="$run/apt.conf"
    if [ "${APT_CONFIG:-}" = "$conf" ] && [ -f "$conf" ]; then
        return 0
    fi
    offline_kit_render_apt_conf "$(offline_kit_dir "$repo")/apt" "$lists" "$run" || {
        echo "キットの apt 設定を書けませんでした: $run" >&2
        return 1
    }
    export APT_CONFIG="$conf"
}

# SHA256SUMS の対象(.kit からの相対パス)。pack(作成)と点検が同じ範囲を見る。
# 展開先で書き換わりうるもの(origin.env / site.env.template 等)は含めない。
offline_kit_sum_targets() {
    local root="${1:?kit_root}"
    (
        cd "$root" || exit 1
        find offline docker-images driver -type f ! -path offline/SHA256SUMS 2>/dev/null
    ) | LC_ALL=C sort
}

# SHA256SUMS を検査し、欠落・破損したファイル名だけを1行ずつ出す。0=問題なし 1=あり。
# SHA256SUMS が無い・空も失敗(沈黙の成功をしない)。
offline_kit_verify_sums() {
    local kit="${1:?kit_dir}" root sums rc=0 out line f
    root="$(dirname "$kit")"
    sums="$kit/SHA256SUMS"
    if [ ! -s "$sums" ]; then
        echo "・SHA256SUMS(ファイルの照合表)が無い、または空です"
        return 1
    fi
    out="$(cd "$root" && sha256sum -c "$sums" 2>&1)" || rc=$?
    [ "$rc" -eq 0 ] && return 0
    local seen=0
    while IFS= read -r line; do
        case "$line" in
            *": FAILED open or read")
                f="${line%: FAILED open or read}"
                echo "・ファイルが欠けています: $f"; seen=1 ;;
            *": FAILED")
                f="${line%: FAILED}"
                if [ -e "$root/$f" ]; then
                    echo "・中身が壊れています: $f"
                else
                    echo "・ファイルが欠けています: $f"
                fi
                seen=1 ;;
        esac
    done <<< "$out"
    if [ "$seen" -eq 0 ]; then
        echo "・SHA256SUMS を読み取れませんでした: $(printf '%s' "$out" | head -n1)"
    fi
    return 1
}

# Packages に載っていない名前を1行ずつ出す。0=全部ある 1=欠け/Packagesが無い・空
offline_kit_missing_packages() {
    local packages="${1:?Packages}" list="${2:?list}" names missing rc=0
    if [ ! -s "$packages" ]; then
        echo "・パッケージ目録(Packages)が無い、または空です"
        return 1
    fi
    names="$(sed -n 's/^Package: //p' "$packages" | sort -u)"
    [ -n "$names" ] || { echo "・パッケージ目録(Packages)に中身がありません"; return 1; }
    missing="$(comm -13 <(printf '%s\n' "$names") <(sort -u "$list"))"
    if [ -n "$missing" ]; then
        while IFS= read -r n; do
            echo "・パッケージ $n(USB を作った時に取得できていません)"
        done <<< "$missing"
        rc=1
    fi
    return "$rc"
}

# キットのリポジトリだけで全部入れられるか、APT_CONFIG の下で試す(入れない)。
# 理由行(apt の E: 行)を添えて出す。0=解決できる 1=できない
offline_kit_simulate() {
    local list="${1:?list}" out rc=0
    out="$(apt-get update 2>&1)" || rc=$?
    if [ "$rc" -ne 0 ]; then
        echo "・キットのリポジトリを読み込めません: $(printf '%s' "$out" | grep -E '^(E|Err):' | head -n3 | tr '\n' ' ')"
        return 1
    fi
    # shellcheck disable=SC2046
    out="$(apt-get -s install -y $(tr '\n' ' ' < "$list") 2>&1)" || rc=$?
    if [ "$rc" -ne 0 ]; then
        echo "・キット内のパッケージだけでは導入を解決できません:"
        printf '%s\n' "$out" | grep -E '^E:|が満たされ|Depends:|Unable|unmet|but it is not' | sed 's/^/    /' | head -n8
        return 1
    fi
    return 0
}

# kit-info.env の KIT_HEADERS(空白区切り)に版が含まれるか
offline_kit_headers_ok() {
    local info="${1:?kit-info.env}" kernel="${2:?uname -r}" v
    [ -f "$info" ] || return 1
    for v in $(
        KIT_HEADERS=""
        # shellcheck disable=SC1090
        source "$info" 2>/dev/null
        printf '%s\n' $KIT_HEADERS
    ); do
        [ "$v" = "$kernel" ] && return 0
    done
    return 1
}

# ドングルが既に AP 対応で動いているか(動いていればヘッダ・ドライバ原本は要らない)。
# 判定はフェーズ30 の dongle_already_working をそのまま使う(二重管理しない)。
offline_kit_dongle_needs_build() {
    local bdir="${1:?bootstrap_dir}" repo="${2:-}" f
    f="$(ls "$bdir"/30-*.sh 2>/dev/null | head -n1)"
    [ -n "$f" ] || return 1   # ドングルのフェーズ自体が無ければ要らない
    if (
        # shellcheck disable=SC1090
        source "$f" >/dev/null 2>&1   # 末尾の `&& main` で戻り値1になるので見ない
        declare -F dongle_already_working >/dev/null || exit 1
        if [ -n "$repo" ] && [ -f "$repo/site.env" ]; then
            site_env_load "$repo/site.env" >/dev/null 2>&1 || true
        fi
        dongle_already_working "${AP_IF:-wlan1}"
    ); then
        return 1
    fi
    return 0
}

offline_kit_hub_mode() {
    local repo="$1" v
    if [ -n "${HUB_MODE:-}" ]; then printf '%s\n' "$HUB_MODE"; return; fi
    v="$(sed -n 's/^HUB_MODE=//p' "$repo/site.env" 2>/dev/null | head -n1 | tr -d "\"'")"
    printf '%s\n' "${v:-1}"
}

# images.lock(タグ<TAB>識別子<TAB>tar名)と tar の有無を見る。問題行を出す。
offline_kit_check_images() {
    local repo="$1" kit="$2" root="$3" lock img tarname rc=0 mode
    lock="$kit/images.lock"
    mode="$(offline_kit_hub_mode "$repo")"
    if [ "$mode" != "1" ]; then
        echo "・カメラ兼用(HUB_MODE=0)に必要な detector イメージは、このキットに入っていません"
        return 1
    fi
    if [ ! -s "$lock" ]; then
        echo "・コンテナイメージの記録(images.lock)が無い、または空です"
        return 1
    fi
    while IFS= read -r img; do
        tarname="$(offline_kit_image_tar_name "$img")"
        if ! awk -F'\t' -v t="$img" '$1==t {f=1} END {exit !f}' "$lock"; then
            echo "・コンテナイメージ $img が images.lock にありません"; rc=1
        fi
        if [ ! -s "$root/docker-images/$tarname" ]; then
            echo "・コンテナイメージのファイル $tarname がありません"; rc=1
        fi
    done < <(offline_kit_images)
    return "$rc"
}

# --- カーネル入れ替え(U1 案A) -------------------------------------------
# OFFLINE_KIT_KERNEL=1 のときだけ、キット内のカーネルを入れて再起動を促す。
offline_kit_kernel_swap() {
    local pkgs
    pkgs="$(offline_kit_kernel_packages | tr '\n' ' ')"
    echo "==> キット内のカーネルへ入れ替えます(ネットは使いません)"
    apt-get update || return 1
    # shellcheck disable=SC2086
    apt-get install -y $pkgs || return 1
    cat <<'EOF'

--------------------------------------------------------------
 ✅ カーネルを入れ替えました。

 ⚠ ここで再起動してください。再起動したら、同じコマンドをもう一度実行します
    (導入は始まっていません。何も入れずにここで止まっています)。
      sudo reboot
--------------------------------------------------------------
EOF
}

# 全体点検。フェーズ10 に入る前に1回だけ。足りない物を全部まとめて出して止める。
# 戻り値: 0=進んでよい 1=足りない 2=カーネルを入れ替えた(再起動して再実行)
offline_kit_preflight() {
    local repo="$1" kit root bdir problems="" out list tmp kernel need_headers=0
    offline_kit_enabled "$repo" || return 0
    kit="$(offline_kit_dir "$repo")"
    root="$(dirname "$kit")"
    bdir="${BOOTSTRAP_DIR:-$repo/scripts/bootstrap}"
    kernel="$(uname -r)"
    tmp="$(mktemp -d)" || return 1
    list="$tmp/list"

    # 1. ファイルの欠落・破損
    out="$(offline_kit_verify_sums "$kit")" || problems+="$out"$'\n'

    # 2. パッケージ(一覧は作成時と同じ関数で、この機械の上でも作る)
    if ! offline_kit_package_list "$bdir" > "$list" 2>"$tmp/err"; then
        problems+="・必要なパッケージの一覧を作れません: $(head -n1 "$tmp/err")"$'\n'
    else
        if out="$(offline_kit_missing_packages "$kit/apt/Packages" "$list")"; then
            # 3. キットのリポジトリだけで解決できるか(欠けがあれば解決は試さない)
            if offline_kit_enter "$repo" && [ -n "${APT_CONFIG:-}" ]; then
                out="$(offline_kit_simulate "$list")" || problems+="$out"$'\n'
            else
                problems+="・キットの apt 設定を作れません"$'\n'
            fi
        else
            problems+="$out"$'\n'
        fi
    fi

    # 4. ドングルを組む必要があるときだけ、この Pi のカーネル用ヘッダとドライバ原本
    if offline_kit_dongle_needs_build "$bdir" "$repo"; then
        if ! offline_kit_headers_ok "$kit/kit-info.env" "$kernel"; then
            need_headers=1
        fi
        if [ ! -f "${DONGLE_KIT_SRC:-$root/driver/8821au}/os_dep/linux/usb_intf.c" ]; then
            problems+="・ドングルのドライバ原本(8821au)が USB にありません"$'\n'
        fi
    fi

    # 5. コンテナイメージ
    out="$(offline_kit_check_images "$repo" "$kit" "$root")" || problems+="$out"$'\n'

    if [ "$need_headers" -eq 1 ]; then
        if [ "${OFFLINE_KIT_KERNEL:-}" = "1" ] && [ -z "$problems" ]; then
            rm -rf "$tmp"
            offline_kit_kernel_swap || return 1
            return 2
        fi
        problems+="・この Pi のカーネル $kernel 用のヘッダが USB にありません"$'\n'
    fi
    rm -rf "$tmp"

    problems="$(printf '%s' "$problems" | sed '/^$/d')"
    [ -z "$problems" ] && return 0

    {
        echo "🛑 USB の中身が足りないため、始めませんでした(この Pi には何も入れていません)。"
        echo "   足りないもの:"
        printf '%s\n' "$problems" | sed 's/^/     /'
        echo "   対処: コピー元のラズパイで USB を作り直してください。"
        if [ "$need_headers" -eq 1 ]; then
            echo "        カーネルだけが合わない場合: USB に入れたカーネルへ入れ替えて再起動してから、もう一度実行できます。"
            echo "          sudo OFFLINE_KIT_KERNEL=1 bash scripts/bootstrap-hub.sh"
        fi
        echo "        (ネットにつないで不足分を取りに行ってよい場合だけ: PRESENCE_ALLOW_NETWORK=1 を付けて実行)"
    } >&2
    return 1
}
