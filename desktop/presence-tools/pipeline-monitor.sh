#!/usr/bin/env bash
# pipeline-monitor.sh
# 子Pi→MQTT→bridge(record_inbox)→Oracle を1画面で追う監視TUIを起動する。
# 既存の「記録モニタ」(自Piカメラ検知) とは別物: こちらは子Pi経路とDB段階が対象。
#   使い方:  bash pipeline-monitor.sh [リポジトリのパス]
#     リポジトリのパス(省略時は環境変数 PRESENCE_REPO、それも無ければ
#     ~/projects/presence-logger)は、フリート監視で「外した子」を一覧から除くために
#     名簿(fleet/children.conf)と非表示リスト(fleet/hidden_children.json)を探すのに使う。
#     このスクリプトは ~/Desktop へコピーされて動くため、場所を自分では知らない。
set -uo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# 第1引数 > 環境変数 > 既定。未展開のプレースホルダ(__REPO_DIR__)は無視して既定に倒す。
if [ -n "${1:-}" ] && [ "${1#__}" = "$1" ]; then
    export PRESENCE_REPO="$1"
fi

# 工場WiFiの名前は site.env が唯一の出どころ(デスクトップのコピーからも見つけられるよう、
# リポジトリを探してから読む)。決められなければ止める。
# shellcheck source=desktop/presence-tools/_find-repo.sh
source "$DIR/_find-repo.sh"
PRESENCE_REPO="$(presence_repo_dir)" || exit 1
# shellcheck source=scripts/lib/site-names.sh
source "$PRESENCE_REPO/scripts/lib/site-names.sh"
_SITE_ENV="${PRESENCE_SITE_ENV:-$PRESENCE_REPO/site.env}"
site_names_load "$_SITE_ENV" || true
site_names_require_factory "$_SITE_ENV" || exit 1
# python 側(pipeline_monitor)が同じ名前でプロファイルを引く。
export PROFILE_NAME="${PROFILE_NAME:-$FACTORY_SSID}"

# 前提チェック（欠けていても分かりやすく落ちるように）
if ! command -v mosquitto_sub >/dev/null 2>&1; then
    echo "mosquitto_sub がありません。次で導入してください:"
    echo "    sudo apt-get install -y mosquitto-clients"
    exit 1
fi

# wlan0 固定で見る（wlan1 は常時 presence-hub AP なので nmcli の先頭yes行は誤検出）。
SSID="$(iwgetid -r "${WAN_IFACE:-wlan0}" 2>/dev/null)"
echo "===================================================================="
echo " presence パイプライン監視（子Pi→MQTT→Oracle）"
echo "   現在のSSID : ${SSID:-(不明)}"
echo "   ①子Pi別受信  ②MQTT生ログ  ③record_inbox  ④アップロード履歴"
echo "   [r] 再検証   [q] 終了"
echo "   ※フリート監視で外した子は表示しません(記録は受け取り続けています)"
echo "   ※④は常時表示（record_inboxのsent行）。✓確認はSSIDが工場網"
echo "     ($FACTORY_SSID)のときだけ、行ごとの局番でOracleへ実在確認します"
echo "===================================================================="

# パッケージの親を PYTHONPATH に載せて -m 実行。
PYTHONPATH="$DIR" exec python3 -m pipeline_monitor
