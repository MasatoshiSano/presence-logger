# shellcheck shell=bash
# _find-repo.sh — デスクトップのツールから presence-logger のリポジトリを探す。
# ツールは ~/Desktop/presence-tools へコピーされ、リポジトリの外から `sudo bash` で動く。
# そのため scripts/lib/wifi-role.sh(Wi-Fi の役割判定)も scripts/lib/site-names.sh(拠点ごとの名前)も
# site.env も、自分の場所からは相対で辿れない。lib を複製すると本体とずれるので、複製せず「探すだけ」にする。
#
# 契約: presence_repo_dir は引数なし。
#   見つけたら絶対パスを標準出力へ1行出して rc0、見つからなければ理由を標準エラーに出して rc1。
#   見つからなければ呼び出し側は止まること(wlan0 や既定の名前へ黙って落とさない)。
# 探す順: PRESENCE_REPO_DIR(明示) → このファイルの 2 つ上(リポジトリ内から実行したとき)
#         → (sudo 元の)ユーザーの ~/projects/presence-logger。
# 目印: scripts/lib/wifi-role.sh か scripts/lib/site-names.sh のどちらかがあればリポジトリとみなす。
presence_repo_dir() {
    local here cand user home
    here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    user="${SUDO_USER:-${USER:-pi}}"
    home="$(getent passwd "$user" 2>/dev/null | cut -d: -f6)"
    for cand in "${PRESENCE_REPO_DIR:-}" "$here/../.." "${home:+$home/projects/presence-logger}"; do
        if [ -n "$cand" ] && { [ -f "$cand/scripts/lib/wifi-role.sh" ] || [ -f "$cand/scripts/lib/site-names.sh" ]; }; then
            (cd "$cand" && pwd)
            return 0
        fi
    done
    echo "✖ presence-logger のリポジトリが見つかりません(scripts/lib/wifi-role.sh / site-names.sh)。" >&2
    echo "  PRESENCE_REPO_DIR=<場所> を指定してください。" >&2
    return 1
}
