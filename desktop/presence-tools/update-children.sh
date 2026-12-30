#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_find-repo.sh"
repo="$(presence_repo_dir)"
# 終了結果を画面に残す。端末以外からの自動試験では待機しない。
finish() { if [ -t 0 ]; then echo; read -rp 'Enterキーで閉じる...' _ || true; fi; }
trap finish EXIT
export REPO_DIR="$repo"
source "$repo/scripts/lib/deploy-common.sh"
state="$HOME/.local/state/presence-logger"
mkdir -p "$state"
exec 9>"$state/child-update.lock"
flock -n 9 || die "別の一括更新が実行中です"
# 確認した対象の一覧を固定する。
list="$(fleet_read_inventory)" || exit 1
inventory="$(mktemp "$state/child-update-targets.XXXXXX")"
trap 'rm -f -- "$inventory"; finish' EXIT
printf '%s\n' "$list" > "$inventory"
mapfile -t targets <<< "$list"
printf '子機プログラム一括更新（%s台）\n' "${#targets[@]}"
printf '  %s\n' "${targets[@]}"
echo '設定・記録・写真を子機内にバックアップして、アプリと親機公開鍵のみを更新します。'
echo '各子機を短時間停止します。失敗した場合は旧アプリに戻し、以降の更新を停止します。'
read -rp '一括更新しますか？ [y/N] ' reply || exit 0
case "$reply" in y|Y|yes|YES) ;; *) echo '更新を中止しました。'; exit 0;; esac
logfile="$state/child-update-$(date +%Y%m%d-%H%M%S).log"
if FLEET_INVENTORY="$inventory" FLEET_CHILD_SCRIPT="$repo/scripts/deploy-child-preserving.sh" \
    bash "$repo/scripts/deploy-fleet.sh" app 2>&1 | tee "$logfile"; then
    echo '全対象のアプリ更新と起動確認が完了しました。'
else
    echo "更新できなかった子機があります。再試行前にログをご確認ください: $logfile" >&2
    exit 1
fi
echo "結果ログ: $logfile"
