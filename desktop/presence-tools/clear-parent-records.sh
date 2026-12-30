#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_find-repo.sh"
repo="$(presence_repo_dir)"
message='親機のMosquittoとSQLiteに現在保持している記録をすべて削除しますか？
Oracleと子機の記録は削除されません。親機の重複判定履歴も消えるため、子機に未送信記録が残っていれば再送される可能性があります。'
if command -v zenity >/dev/null 2>&1; then
    zenity --question --default-cancel --title='親機の記録を一括削除' --text="$message" --ok-label='はい、削除する' --cancel-label='いいえ' || exit 0
else
    printf '%s\n' "$message"
    read -rp '削除する場合だけ「はい」と入力: ' response
    [[ "$response" == はい ]] || exit 0
fi
sudo python3 "$repo/desktop/presence-tools/clear-parent-records.py" --confirmed --repo "$repo"
read -rp 'Enterで閉じる: ' _
