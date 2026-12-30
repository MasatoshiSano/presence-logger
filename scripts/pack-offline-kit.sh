#!/usr/bin/env bash
# pack-offline-kit.sh — 展開USB を「ネット無しで完結する」ものにする(コピー元・オンラインで実行)。
#
#   bash scripts/pack-offline-kit.sh /media/pi/USB/presence-hub-kit
#
# 既存の USB キット(pack-hub-usb.sh が作った presence-hub-kit)の .kit/offline に、
# ローカル apt リポジトリ・記録・照合表を足す。この Pi のシステム(/etc/apt・dpkg・docker)は
# 変更しない: apt の取得は隔離した作業ディレクトリ・非 root で行う。
#
# 環境変数:
#   PACK_OFFLINE_SAVE_IMAGES=1  docker save も行う(pack-hub-usb.sh が済ませていれば不要)
#   PACK_OFFLINE_WORK           作業ディレクトリ(既定 mktemp)。終了時に消す
#   PACK_OFFLINE_REUSE=<既存キットのフォルダ>
#                               ネットに出ず、既存キット(例 /home/pi/hub-kit-staging/presence-hub-kit)の
#                               .kit/offline(apt・images.lock など)を再利用する。
#                               再利用してよいのは「パッケージ一覧が完全に同じ」「SHA256SUMS が全件 OK」
#                               「KIT_FORMAT が同じ」のときだけ。1つでも違えば理由を出して止まる。
#   PRESENCE_ALLOW_NETWORK=1    再利用できないとき、止まらずネットで取り直すことを許す
set -uo pipefail

PACK_OFFLINE_REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib/offline-kit.sh
source "$PACK_OFFLINE_REPO_DIR/scripts/lib/offline-kit.sh"

PACK_OFFLINE_BOOTSTRAP_DIR="${PACK_OFFLINE_BOOTSTRAP_DIR:-$PACK_OFFLINE_REPO_DIR/scripts/bootstrap}"
# このスクリプトが書く kit-info.env の KIT_FORMAT。再利用は同じ版どうしだけ許す。
OFFLINE_KIT_FORMAT=1

# --- ネットに出る処理(新機側は呼ばない。名前は offline_kit_fetch_*) -----------

# 隔離 apt の設定を作る。親の docker.list 等は使わず、Debian と Raspberry Pi の公式だけ。
# 「何も入っていない Pi」として解決するため、dpkg の status は空ファイル。
offline_kit_fetch_setup() {
    local work="${1:?work}" src="${PACK_OFFLINE_APT_SOURCES:-/etc/apt/sources.list.d}" f
    mkdir -p "$work/sources.list.d" "$work/lists/partial" "$work/cache" || return 1
    for f in debian.sources raspi.sources; do
        if [ ! -f "$src/$f" ]; then
            echo "apt の取得元設定が見つかりません: $src/$f" >&2
            return 1
        fi
        cp "$src/$f" "$work/sources.list.d/$f" || return 1
    done
    : > "$work/status"
    : > "$work/sources.list"
    cat > "$work/apt.conf" <<EOF
Dir::Etc::SourceList "$work/sources.list";
Dir::Etc::SourceParts "$work/sources.list.d";
Dir::State::Lists "$work/lists";
Dir::State::status "$work/status";
Dir::Cache "$work/cache";
Debug::NoLocking "1";
APT::Install-Recommends "1";
EOF
}

# 隔離 apt の目録を更新する。ヘッダ版の列挙(apt-cache search)より前に要る
# (更新前は目録が空で、ヘッダ版を1つも見つけられない)。
offline_kit_fetch_update() {
    local work="${1:?work}"
    APT_CONFIG="$work/apt.conf" apt-get update || return 1
}

# 全ヘッダ版のパッケージ名(linux-headers-<版>-rpi-2712)を隔離 apt で列挙
offline_kit_fetch_header_packages() {
    local work="${1:?work}"
    APT_CONFIG="$work/apt.conf" apt-cache search --names-only \
        '^linux-headers-[0-9.]+\+rpt-rpi-2712$' | awk '{print $1}' | sort -u
}

# 依存の閉包(推奨込み)を取得して archives へ。1つでも取れなければ失敗。目録の更新は済んでいること。
offline_kit_fetch_debs() {
    local work="${1:?work}" out="${2:?archives}"
    shift 2
    mkdir -p "$out/partial" || return 1
    APT_CONFIG="$work/apt.conf" apt-get install --download-only -y \
        -o Dir::Cache::archives="$out" "$@" || return 1
    rmdir "$out/partial" 2>/dev/null || true
    rm -f "$out/lock"
}

# 親の docker から tar を作る(--platform で arm64 だけにし、新機の docker.io でも load できる形に)
offline_kit_fetch_save_images() {
    local dest="${1:?dest}" img resolved
    mkdir -p "$dest" || return 1
    while IFS= read -r img; do
        if docker image inspect "$img" >/dev/null 2>&1; then
            resolved="$img"
        elif docker image inspect "${img%:latest}" >/dev/null 2>&1; then
            resolved="${img%:latest}"
        else
            echo "イメージが見つかりません: $img (親で docker compose up --build 済みか確認)" >&2
            return 1
        fi
        echo "==> docker save $resolved"
        docker save --platform linux/arm64 -o "$dest/$(offline_kit_image_tar_name "$img")" "$resolved" || return 1
    done < <(offline_kit_images)
}

# --- ネットを使わない処理 --------------------------------------------------

# Packages(flat repo の目録)。.deb が 0 個なら失敗。
offline_kit_build_packages() {
    local apt_dir="${1:?apt_dir}" n
    n="$(find "$apt_dir" -maxdepth 1 -name '*.deb' | wc -l)"
    if [ "$n" -eq 0 ]; then
        echo ".deb が1つも取得できていません" >&2
        return 1
    fi
    ( cd "$apt_dir" && apt-ftparchive packages . > Packages && gzip -kf Packages ) || return 1
    if [ ! -s "$apt_dir/Packages" ]; then
        echo "Packages が空です" >&2
        return 1
    fi
}

# 名前=版 SHA256 を1行ずつ
offline_kit_write_package_lock() {
    local apt_dir="${1:?apt_dir}" out="${2:?out}"
    awk '
        /^Package: / {p=$2}
        /^Version: / {v=$2}
        /^SHA256: / {print p "=" v " " $2}
    ' "$apt_dir/Packages" | LC_ALL=C sort > "$out" || return 1
    [ -s "$out" ] || { echo "PACKAGES.lock が空です" >&2; return 1; }
}

# タグ<TAB>識別子<TAB>tar名。識別子は RootFS のレイヤ列のハッシュ。
# .Id は docker のストア方式(containerd / 従来)で値が変わるため使わない。
offline_kit_image_fingerprint() {
    docker image inspect --format '{{join .RootFS.Layers ","}}' "$1" 2>/dev/null \
        | tr -d '\n' | sha256sum | awk '{print $1}'
}

offline_kit_write_images_lock() {
    local kit="${1:?kit_dir}" root img resolved fp tarname n=0
    root="$(dirname "$kit")"
    : > "$kit/images.lock"
    while IFS= read -r img; do
        tarname="$(offline_kit_image_tar_name "$img")"
        if [ ! -s "$root/docker-images/$tarname" ]; then
            echo "イメージの tar がありません: $root/docker-images/$tarname" >&2
            return 1
        fi
        if docker image inspect "$img" >/dev/null 2>&1; then resolved="$img"
        elif docker image inspect "${img%:latest}" >/dev/null 2>&1; then resolved="${img%:latest}"
        else echo "イメージが見つかりません: $img" >&2; return 1; fi
        fp="$(offline_kit_image_fingerprint "$resolved")"
        # レイヤ列が空(取得失敗)のハッシュを記録しない
        if [ -z "$fp" ] || [ "$fp" = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855" ]; then
            echo "イメージの識別子を取れません: $img" >&2
            return 1
        fi
        printf '%s\t%s\t%s\n' "$img" "$fp" "$tarname" >> "$kit/images.lock"
        n=$((n + 1))
    done < <(offline_kit_images)
    [ "$n" -gt 0 ] || { echo "images.lock が空です" >&2; return 1; }
}

offline_kit_write_license_note() {
    cat > "$1/LICENSE-NOTE.txt" <<'EOF'
このフォルダの .deb は Debian / Raspberry Pi の配布物(GPL 等を含む)をそのまま入れたものです。
社内(自社の Pi 同士)での利用を前提にしています。社外へ USB を渡す場合は、
GPL のソース提供義務などを法務に確認してください。
non-free の部品は kit-info.env の KIT_NONFREE に一覧があります。
Oracle JDBC(ojdbc11)は Oracle Free Use Terms and Conditions に従います。
EOF
}

offline_kit_write_info() {
    local kit="${1:?kit_dir}" headers="${2:-}" repo="${3:-$PACK_OFFLINE_REPO_DIR}" debs nonfree d dates
    debs="$(find "$kit/apt" -maxdepth 1 -name '*.deb' | wc -l)"
    nonfree=""
    for d in "$kit"/apt/*.deb; do
        [ -f "$d" ] || continue
        if dpkg-deb -f "$d" Section 2>/dev/null | grep -q '^non-free'; then
            nonfree+="$(dpkg-deb -f "$d" Package) "
        fi
    done
    dates="$(grep -h '^Date:' "${PACK_OFFLINE_WORK:-/nonexistent}"/lists/*InRelease 2>/dev/null | sort -u | tr '\n' ';')"
    cat > "$kit/kit-info.env" <<EOF
# 自動生成: scripts/pack-offline-kit.sh
KIT_FORMAT=$OFFLINE_KIT_FORMAT
KIT_CREATED="$(date '+%Y-%m-%d %H:%M:%S%z')"
KIT_COMMIT="$(git -C "$repo" rev-parse --short HEAD 2>/dev/null || echo unknown)"
KIT_PARENT_KERNEL="$(uname -r)"
KIT_DEB_COUNT=$debs
KIT_HEADERS="$headers"
KIT_NONFREE="$nonfree"
KIT_APT_DATES="$dates"
EOF
    offline_kit_write_license_note "$kit"
}

# .kit の対象ファイルのハッシュ表。0 件なら失敗(空の表で検査が通るのを防ぐ)
offline_kit_write_sums() {
    local kit="${1:?kit_dir}" root files
    root="$(dirname "$kit")"
    files="$(offline_kit_sum_targets "$root")"
    if [ -z "$files" ]; then
        echo "ハッシュ表の対象ファイルが0件です" >&2
        return 1
    fi
    ( cd "$root" && printf '%s\n' "$files" | xargs -d '\n' sha256sum ) > "$kit/SHA256SUMS.tmp" || return 1
    if [ ! -s "$kit/SHA256SUMS.tmp" ]; then
        rm -f "$kit/SHA256SUMS.tmp"
        echo "SHA256SUMS が空です" >&2
        return 1
    fi
    mv "$kit/SHA256SUMS.tmp" "$kit/SHA256SUMS"
}

# --- 既存キットの再利用(ネットに出ない) ----------------------------------

# kit-info.env の 1 項目を読む(source は子シェルの中だけ)
offline_kit_info_get() {
    local file="${1:?file}" key="${2:?key}"
    ( set +u; unset "$key"; source "$file" >/dev/null 2>&1; printf '%s' "${!key:-}" )
}

# 既存キットが作られた時の「必要なパッケージ一覧」。PACKAGE_LIST があればそれ。無い古いキットは、
# 記録された KIT_COMMIT の bootstrap と lib から、その時と同じ関数で作り直す。
offline_kit_old_package_list() {
    local kit="${1:?kit_dir}" commit tmp out rc
    if [ -s "$kit/PACKAGE_LIST" ]; then
        LC_ALL=C sort -u "$kit/PACKAGE_LIST"
        return
    fi
    commit="$(offline_kit_info_get "$kit/kit-info.env" KIT_COMMIT)"
    if [ -z "$commit" ] || [ "$commit" = unknown ] \
        || ! git -C "$PACK_OFFLINE_REPO_DIR" cat-file -e "$commit^{commit}" 2>/dev/null; then
        echo "一覧の記録(PACKAGE_LIST)が無く、作成元コミット($commit)もこの Git に無いため、比べられません" >&2
        return 1
    fi
    tmp="$(mktemp -d)" || return 1
    out="$(
        git -C "$PACK_OFFLINE_REPO_DIR" archive "$commit" scripts/lib/offline-kit.sh scripts/bootstrap \
            | tar -x -C "$tmp" \
        && bash -c 'source "$1/scripts/lib/offline-kit.sh" && offline_kit_package_list "$1/scripts/bootstrap"' _ "$tmp"
    )"
    rc=$?
    rm -rf "$tmp"
    [ "$rc" -eq 0 ] && [ -n "$out" ] || { echo "作成元コミット $commit の一覧を作れませんでした" >&2; return 1; }
    printf '%s\n' "$out" | LC_ALL=C sort -u
}

# 再利用してよいかを機械的に確かめる。理由は標準出力へ(1行1件)、使えないときは 1 を返す。
#   $1 既存キットのフォルダ(presence-hub-kit)  $2 今回必要なパッケージ一覧
offline_kit_reuse_check() {
    local reuse="${1:?reuse}" list="${2:?list}" kit problems="" fmt old out added removed
    kit="$reuse/.kit/offline"
    if [ ! -d "$kit" ]; then
        echo "・再利用元に .kit/offline がありません: $reuse"
        return 1
    fi
    if [ ! -s "$kit/kit-info.env" ]; then
        echo "・再利用元に kit-info.env がありません(作りかけのキットかもしれません)"
        return 1
    fi
    # (c) KIT_FORMAT
    fmt="$(offline_kit_info_get "$kit/kit-info.env" KIT_FORMAT)"
    [ "$fmt" = "$OFFLINE_KIT_FORMAT" ] \
        || problems+="・キットの形式(KIT_FORMAT)が違います: 既存=${fmt:-なし} / 今回=$OFFLINE_KIT_FORMAT"$'\n'
    # (a) パッケージ一覧
    if ! old="$(offline_kit_old_package_list "$kit" 2>&1)"; then
        problems+="・既存キットのパッケージ一覧を確かめられません: $old"$'\n'
    else
        added="$(comm -13 <(printf '%s\n' "$old") <(printf '%s\n' "$list" | LC_ALL=C sort -u) | head -n 10 | tr '\n' ' ')"
        removed="$(comm -23 <(printf '%s\n' "$old") <(printf '%s\n' "$list" | LC_ALL=C sort -u) | head -n 10 | tr '\n' ' ')"
        [ -z "$added" ] || problems+="・今回は必要だが既存キットに無いパッケージ: $added"$'\n'
        [ -z "$removed" ] || problems+="・既存キットにあるが今回は不要なパッケージ: $removed"$'\n'
    fi
    # (b) SHA256SUMS が全件 OK
    out="$(offline_kit_verify_sums "$kit")" || problems+="$out"$'\n'
    problems="$(printf '%s' "$problems" | sed '/^$/d')"
    [ -z "$problems" ] && return 0
    printf '%s\n' "$problems"
    return 1
}

# 検査を通った既存キットの部品(apt・images.lock)を、ネットに出ずに今回のキットへ移す。
#   $1 今回の presence-hub-kit  $2 既存キットのフォルダ  $3 今回のパッケージ一覧
pack_offline_reuse() {
    local target="${1:?target}" reuse="${2:?reuse}" list="${3:?list}"
    local root="$target/.kit" kit="$target/.kit/offline" srckit="$reuse/.kit/offline"
    local same=0 img tarname tag fp tar resolved missing=0 diff="" old_lock old_created old_orig
    local old_kernel old_headers old_nonfree old_dates old_commit debs
    [ "$(realpath "$srckit")" = "$(realpath -m "$kit")" ] && same=1

    # 上書きされる前に、既存の記録を読んでおく
    old_created="$(offline_kit_info_get "$srckit/kit-info.env" KIT_CREATED)"
    old_orig="$(offline_kit_info_get "$srckit/kit-info.env" KIT_ORIGINAL_CREATED)"
    [ -n "$old_orig" ] || old_orig="$old_created"
    old_commit="$(offline_kit_info_get "$srckit/kit-info.env" KIT_COMMIT)"
    old_kernel="$(offline_kit_info_get "$srckit/kit-info.env" KIT_PARENT_KERNEL)"
    old_headers="$(offline_kit_info_get "$srckit/kit-info.env" KIT_HEADERS)"
    old_nonfree="$(offline_kit_info_get "$srckit/kit-info.env" KIT_NONFREE)"
    old_dates="$(offline_kit_info_get "$srckit/kit-info.env" KIT_APT_DATES)"
    old_lock="$(cat "$srckit/images.lock" 2>/dev/null)"

    mkdir -p "$kit/apt" || return 1
    # 作り直し中に半端なキットが「使える」と見えないよう、有効化の印を先に消す
    rm -f "$kit/kit-info.env" "$kit/SHA256SUMS"
    if [ "$same" -eq 0 ]; then
        echo "==> 既存キットの apt を再利用(ネットには出ません): $reuse"
        rm -f "$kit"/apt/*.deb "$kit"/apt/Packages "$kit"/apt/Packages.gz "$kit"/apt/PACKAGES.lock
        cp -a "$srckit/apt/." "$kit/apt/" || return 1
    fi

    # docker-images: 今回 pack-hub-usb.sh が作った tar があればそれを使い、無ければ既存の tar を移す
    while IFS= read -r img; do
        [ -s "$root/docker-images/$(offline_kit_image_tar_name "$img")" ] || missing=1
    done < <(offline_kit_images)
    if [ "$missing" -eq 0 ]; then
        offline_kit_write_images_lock "$kit" || return 1
    else
        if [ "$same" -eq 1 ]; then
            echo "イメージの tar が欠けています: $root/docker-images" >&2
            return 1
        fi
        echo "==> 既存キットの docker-images を再利用"
        mkdir -p "$root/docker-images" || return 1
        while IFS= read -r img; do
            tarname="$(offline_kit_image_tar_name "$img")"
            cp -a "$reuse/.kit/docker-images/$tarname" "$root/docker-images/$tarname" || return 1
        done < <(offline_kit_images)
        cp -a "$srckit/images.lock" "$kit/images.lock" || return 1
        # 移した tar の識別子が、この機械の docker にあるイメージと一致するか確認する
        while IFS=$'\t' read -r tag fp tar; do
            if docker image inspect "$tag" >/dev/null 2>&1; then resolved="$tag"
            elif docker image inspect "${tag%:latest}" >/dev/null 2>&1; then resolved="${tag%:latest}"
            else
                echo "イメージ $tag がこの機械の docker に無く、識別子を確認できません(docker compose up --build 済みか確認)" >&2
                return 1
            fi
            if [ "$(offline_kit_image_fingerprint "$resolved")" != "$fp" ]; then
                echo "イメージ $tag の識別子が既存キットの記録と違います。再利用せず止まります" >&2
                echo "  (PACK_OFFLINE_REUSE を外して、docker save から作り直してください)" >&2
                return 1
            fi
        done < "$kit/images.lock"
    fi
    if [ "$old_lock" != "$(cat "$kit/images.lock")" ]; then diff="images.lock"; fi

    printf '%s\n' "$list" > "$kit/PACKAGE_LIST" || return 1
    debs="$(find "$kit/apt" -maxdepth 1 -name '*.deb' | wc -l)"
    cat > "$kit/kit-info.env" <<EOF
# 自動生成: scripts/pack-offline-kit.sh (既存キットを再利用)
KIT_FORMAT=$OFFLINE_KIT_FORMAT
KIT_CREATED="$(date '+%Y-%m-%d %H:%M:%S%z')"
KIT_COMMIT="$(git -C "$PACK_OFFLINE_REPO_DIR" rev-parse --short HEAD 2>/dev/null || echo unknown)"
KIT_PARENT_KERNEL="$old_kernel"
KIT_DEB_COUNT=$debs
KIT_HEADERS="$old_headers"
KIT_NONFREE="$old_nonfree"
KIT_APT_DATES="$old_dates"
KIT_REUSED_FROM="$reuse"
KIT_ORIGINAL_CREATED="$old_orig"
KIT_ORIGINAL_COMMIT="$old_commit"
KIT_REUSE_DIFF="${diff:-なし}"
EOF
    offline_kit_write_license_note "$kit"
    echo "==> ハッシュ表を作成"
    offline_kit_write_sums "$kit" || return 1

    local nsum
    nsum="$(wc -l < "$kit/SHA256SUMS")"
    echo "✅ 既存キットを再利用して、オフライン部分を書きました(ネットには出ていません): $kit"
    echo "   パッケージ $debs 個 / 照合対象 $nsum ファイル"
    echo "   再利用元: $reuse (元の作成 $old_orig)"
    echo "   元との差分: ${diff:-なし}"
    echo "   作成元コミット: $(git -C "$PACK_OFFLINE_REPO_DIR" rev-parse --short HEAD 2>/dev/null || echo unknown)"
}

main() {
    local target="${1:-}"
    if [ -z "$target" ]; then
        echo "使い方: bash $0 <presence-hub-kit のパス>" >&2
        return 2
    fi
    if [ ! -d "$target/.kit" ]; then
        echo "キットが見つかりません: $target/.kit (先に pack-hub-usb.sh で作ってください)" >&2
        return 1
    fi
    local work own_work=0 rc
    if [ -n "${PACK_OFFLINE_WORK:-}" ]; then work="$PACK_OFFLINE_WORK"; mkdir -p "$work" || return 1
    else work="$(mktemp -d)" || return 1; PACK_OFFLINE_WORK="$work"; own_work=1; fi
    pack_offline_build "$target" "$work"; rc=$?
    [ "$own_work" = 1 ] && rm -rf "$work"
    return "$rc"
}

pack_offline_build() {
    local target="$1" work="$2"
    local root="$target/.kit" kit="$target/.kit/offline" list pkgs headers hl
    list="$(offline_kit_package_list "$PACK_OFFLINE_BOOTSTRAP_DIR")" || return 1
    echo "==> 必要なパッケージ: $(printf '%s\n' "$list" | wc -l) 個(依存は別に解決します)"

    if [ -n "${PACK_OFFLINE_REUSE:-}" ]; then
        local reasons
        if reasons="$(offline_kit_reuse_check "$PACK_OFFLINE_REUSE" "$list")"; then
            pack_offline_reuse "$target" "$PACK_OFFLINE_REUSE" "$list"
            return
        fi
        {
            echo "🛑 既存キットは再利用できません: $PACK_OFFLINE_REUSE"
            printf '%s\n' "$reasons" | sed 's/^/     /'
        } >&2
        if [ "${PRESENCE_ALLOW_NETWORK:-}" != "1" ]; then
            echo "   ネットには出ていません。ここで止まります。" >&2
            echo "   ネットで取り直してよいときだけ: PRESENCE_ALLOW_NETWORK=1 を付けて、もう一度実行してください。" >&2
            return 1
        fi
        echo "⚠ PRESENCE_ALLOW_NETWORK=1 のため、再利用せずネットで取り直します" >&2
    fi

    mkdir -p "$kit/apt" || return 1
    # 作り直し中に半端なキットが「使える」と見えないよう、有効化の印を先に消す
    rm -f "$kit/kit-info.env" "$kit/SHA256SUMS"
    rm -f "$kit"/apt/*.deb "$kit"/apt/Packages "$kit"/apt/Packages.gz

    offline_kit_fetch_setup "$work" || return 1
    offline_kit_fetch_update "$work" || { echo "apt の目録を更新できませんでした(ネットにつながっていますか)" >&2; return 1; }
    hl="$(offline_kit_fetch_header_packages "$work")" || return 1
    if [ -z "$hl" ]; then
        echo "カーネルヘッダの一覧を取れませんでした" >&2
        return 1
    fi
    headers="$(printf '%s\n' "$hl" | sed 's/^linux-headers-//' | tr '\n' ' ')"
    # shellcheck disable=SC2086
    pkgs="$(printf '%s\n' "$list" $hl $(offline_kit_kernel_packages) | sort -u)"

    echo "==> 取得(隔離した apt・推奨込み)"
    # shellcheck disable=SC2086
    offline_kit_fetch_debs "$work" "$kit/apt" $pkgs || { echo "取得に失敗しました" >&2; return 1; }
    offline_kit_build_packages "$kit/apt" || return 1
    offline_kit_write_package_lock "$kit/apt" "$kit/apt/PACKAGES.lock" || return 1
    printf '%s\n' "$list" > "$kit/PACKAGE_LIST" || return 1    # 次回の再利用の判断に使う

    if [ "${PACK_OFFLINE_SAVE_IMAGES:-}" = "1" ]; then
        offline_kit_fetch_save_images "$root/docker-images" || return 1
    fi
    offline_kit_write_images_lock "$kit" || return 1
    offline_kit_write_info "$kit" "${headers% }" || return 1

    echo "==> ハッシュ表を作成"
    offline_kit_write_sums "$kit" || return 1

    local ndeb nsum size
    ndeb="$(find "$kit/apt" -maxdepth 1 -name '*.deb' | wc -l)"
    nsum="$(wc -l < "$kit/SHA256SUMS")"
    size="$(du -sh "$root" | awk '{print $1}')"
    echo "✅ オフライン部分を書きました: $kit"
    echo "   パッケージ $ndeb 個 / 照合対象 $nsum ファイル / キット全体 $size"
    echo "   作成元コミット: $(git -C "$PACK_OFFLINE_REPO_DIR" rev-parse --short HEAD 2>/dev/null || echo unknown)"
    echo "   同梱カーネルヘッダ: ${headers% }"
}

[[ "${BASH_SOURCE[0]}" == "$0" ]] && main "$@"
