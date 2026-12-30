#!/usr/bin/env bash
# デスクトップ用の設定・記録保全アップデート。既存ユニットを変更しない。
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/lib/deploy-common.sh"
[ "$#" -eq 0 ] || die "この更新では設定の上書きオプションは使えません"
exec python3 "$HERE/child-safe-update.py" send "$CHILD_SSH" "$REPO_DIR/child" \
    "${HUB_PUBLIC_KEY:-/var/lib/presence-logger/presence-hub-public.key}" "${CHILD_CODE_FILES[@]}"
