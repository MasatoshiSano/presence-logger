#!/usr/bin/env bash
# 60-stack.sh — コンテナを起動し、再起動でも復活するようにする。
#
# 前提: 子AP が上がっていること。docker-compose.override.yml が mosquitto を
# AP のゲートウェイIPにバインドするため、そのIPが存在しないと起動できない。
#
# USB キットのイメージ tar があれば docker load し、--no-build で上げる。
# detector はハブでは起動しない。
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$HERE/../.." && pwd)"
# shellcheck source=scripts/lib/site-env.sh
source "$REPO_DIR/scripts/lib/site-env.sh"
# shellcheck source=scripts/lib/docker-run.sh
source "$REPO_DIR/scripts/lib/docker-run.sh"
# shellcheck source=scripts/lib/offline-kit.sh
source "$REPO_DIR/scripts/lib/offline-kit.sh"

stack_services() {
    printf 'mosquitto\noracle-jdbc\nbridge\n'
    [ "${HUB_MODE:-1}" = "1" ] || printf 'detector\n'
}

# キットのイメージがあるならビルドしない。detector の Dockerfile は
# .gitignore 済みの .tflite を COPY するので、--build を無条件に打つと
# カメラ無しのハブでも失敗する。
stack_compose_up_args() {
    local kit="${1:-$REPO_DIR/.kit/docker-images}"
    local svcs
    svcs="$(HUB_MODE="${HUB_MODE:-1}" stack_services | tr '\n' ' ')"
    if ls "$kit"/*.tar >/dev/null 2>&1; then
        # オフライン専用では pull も禁止する(load 済みなら元々 pull は起きないが、念のため)
        if offline_kit_enabled "$REPO_DIR"; then
            echo "up -d --no-build --pull never $svcs"
        else
            echo "up -d --no-build $svcs"
        fi
    elif offline_kit_enabled "$REPO_DIR"; then
        # --build はネットから取得する。オフラインでは絶対に返さず止める。
        echo "コンテナイメージ(.tar)が USB にありません。ネットには出ないので止めます: $kit" >&2
        echo "  コピー元で USB を作り直すか、ネットが使えるなら PRESENCE_ALLOW_NETWORK=1 を付けて実行してください" >&2
        return 1
    else
        echo "up -d --build $svcs"
    fi
}

# load したイメージが、USB を作った時のものと同じか(images.lock の識別子と照合)。
# 識別子はレイヤ列のハッシュ。.Id は docker のストア方式で変わるので使わない。
stack_verify_kit_images() {
    local lock="${1:-$(offline_kit_dir "$REPO_DIR")/images.lock}" tag fp tarname actual rc=0
    [ -s "$lock" ] || { echo "images.lock が無い、または空です: $lock" >&2; return 1; }
    while IFS=$'\t' read -r tag fp tarname; do
        [ -n "$tag" ] || continue
        actual="$(docker image inspect --format '{{join .RootFS.Layers ","}}' "$tag" 2>/dev/null \
            || docker image inspect --format '{{join .RootFS.Layers ","}}' "${tag%:latest}" 2>/dev/null)" || actual=""
        actual="$(printf '%s' "$actual" | tr -d '\n' | sha256sum | awk '{print $1}')"
        if [ -z "$actual" ] || [ "$actual" != "$fp" ]; then
            echo "load したイメージが USB の記録と違います: $tag" >&2
            rc=1
        fi
    done < "$lock"
    return "$rc"
}

stack_load_kit_images() {
    local kit="${1:-$REPO_DIR/.kit/docker-images}" tar
    ls "$kit"/*.tar >/dev/null 2>&1 || return 0
    for tar in "$kit"/*.tar; do
        [ -f "$tar" ] || continue
        echo "==> docker load $tar"
        docker load -i "$tar" || return 1
    done
}

stack_write_env() {
    local dst="${1:-$REPO_DIR/.env}"
    cat > "$dst" <<EOF
# 自動生成: scripts/bootstrap/60-stack.sh
AP_GW_IP=${AP_GW_IP}
# ディレクトリ名が変わってもイメージ名がズレないよう固定する。
# キットの tar は presence-logger-bridge:latest 等の名前で load される。
COMPOSE_PROJECT_NAME=presence-logger
EOF
}

main() {
    site_env_require
    offline_kit_enter "$REPO_DIR" || return 1
    stack_write_env "$REPO_DIR/.env"

    if ! ip -4 addr show 2>/dev/null | grep -q "inet $AP_GW_IP/"; then
        echo "⚠ $AP_GW_IP がホストに付いていません。先にフェーズ50(子AP)を実行してください" >&2
        return 1
    fi

    local kit="$REPO_DIR/.kit/docker-images"
    stack_load_kit_images "$kit" || return 1
    if offline_kit_enabled "$REPO_DIR"; then
        stack_verify_kit_images || return 1
    fi

    echo "==> コンテナを起動"
    local args
    args="$(stack_compose_up_args "$kit")" || return 1
    # shellcheck disable=SC2086
    ( cd "$REPO_DIR" && docker_compose $args ) || return 1

    echo "==> systemd で常駐化"
    HUB_MODE="$HUB_MODE" REPO_DIR="$REPO_DIR" \
        bash "$REPO_DIR/desktop/presence-tools/setup-autostart.sh" || return 1

    echo "==> 子の付け替えはターミナルの「子をこのハブへ付ける」を使う"
    docker ps --format '    {{.Names}}  {{.Status}}' 2>/dev/null || true
}

[[ "${BASH_SOURCE[0]}" == "$0" ]] && main "$@"
