# デスクトップ操作ツール（現地オペレーター用）

工場WiFiへ手動で接続し、Oracleへの記録を確認するための
GUIランチャーとスクリプト一式。Raspberry Pi のデスクトップにアイコンとして並べ、
クリックで端末を開いて操作する。**検知のON/OFFは「接続/切断」に連動**する
（接続中だけ検知する＝工場にいる時だけ記録する、という設計）。

> このツール群は presence-logger 本体（`services/`）とは独立して動き、
> Docker コンテナ（`presence-detector` / `presence-bridge` / `presence-oracle-jdbc`）を
> 起動・停止・参照する。秘密情報は持たず、PSK/パスワードは実行時に
> `/etc/presence-logger/secrets.env`（root 600）から読む。

## 構成

| ファイル | 役割 | sudo |
|---|---|---|
| `launchers/工場WiFi-接続.desktop` | 工場WiFiに接続 → NTP同期 → 検知開始（繋ぎっぱなし） | 要 |
| `launchers/工場WiFi-切断.desktop` | 検知停止 → 元のWiFi(`HOME_SSID`)へ戻す | 要 |
| `launchers/記録モニタ.desktop` | Oracle への書込をリアルタイム表示 | 不要 |
| `launchers/直近30件.desktop` | DBを直接SELECTし直近30件を最新順表示 | 不要 |
| `launchers/パイプライン監視.desktop` | 子Pi→MQTT→Oracle の流れを1画面で追う | 不要 |
| `launchers/子をこのハブへ付ける.desktop` | 既存の子の引っ越し / 新しい子の登録（会話形式） | 一部 |
| `launchers/ハブ初期設定.desktop` | USB 展開後の会話形式セットアップ | 要（中で sudo） |
| `presence-tools/connect-factory-wifi.sh` | 接続＋時刻同期＋detector起動の実体 | 要 |
| `presence-tools/disconnect-factory-wifi.sh` | detector停止＋切断の実体 | 要 |
| `presence-tools/watch-records.sh` + `_render.py` | モニタの実体（detector/bridgeログを整形） | 不要 |
| `presence-tools/show-recent-records.sh` + `_render_recent.py` | 直近N件の実体（JDBCサイドカー経由でSELECT） | 不要 |
| `presence-tools/setup-autostart.sh` | 再起動で復活＋起動時は検知OFFにする systemd 設定（1回だけ） | 要 |
| `presence-tools/README.txt` | 現地向けの使い方（凡例・トラブル対応） | － |

## インストール（新しい Pi へ展開する場合）

2台目のハブは USB キットが正本。親で `bash scripts/pack-hub-usb.sh <USB>` し、
新機で「このUSBからコピー」→「ハブ初期設定」の順。フェーズ70 がランチャーの
`__TOOLS_DIR__` を実パスに置換してデスクトップへ置く。

手で置く場合:

```bash
# 1. スクリプト本体をデスクトップへ
cp -r desktop/presence-tools ~/Desktop/presence-tools
chmod +x ~/Desktop/presence-tools/*.sh ~/Desktop/presence-tools/*.py

# 2. ランチャーをデスクトップへ（__TOOLS_DIR__ を実パスに置換）
for f in desktop/launchers/*.desktop; do
  sed "s|__TOOLS_DIR__|$HOME/Desktop/presence-tools|g" "$f" > "$HOME/Desktop/$(basename "$f")"
done
chmod +x ~/Desktop/*.desktop
```

工場WiFiの名前(`FACTORY_SSID`)・DB名(`ORACLE_SERVICE`)・NTP(`SNTP_SERVERS`)は、リポジトリ直下の `site.env` が唯一の出どころ。
アイコン名・画面表示は拠点に依らない汎用名で、拠点の値はスクリプトが `site.env` から表示する
(`site.env` が読めない／`FACTORY_SSID` が空のときは既定名に落とさず理由を出して止まる)。

前提:
- `/etc/presence-logger/secrets.env` に `WIFI_PSK_HIMEREAP` と Oracle パスワードが
  設定済みであること（[`../docs/etc-presence-logger.md`](../docs/etc-presence-logger.md) 参照）。
- Docker コンテナ群がビルド済みであること（リポジトリ本体の README 参照）。
- ユーザ `pi` が `docker` グループに所属していること（sudo無しのモニタ/直近30件に必要）。

## 使い方（おすすめの順番）
1. 「記録モニタ」を起動（先に開いておく）
2. 「工場WiFiに接続」→ パスワード入力（ここで検知も始まる）
3. モニタに `✅ DB書込(NEW)` が流れるのを確認
4. 終わったら「工場WiFiを切断」（検知も止まり元のWiFiへ戻る）

凡例・トラブル対応の詳細は [`presence-tools/README.txt`](presence-tools/README.txt) を参照。

## パイプライン監視（pipeline-monitor）

子Pi → MQTT → bridge(record_inbox) → Oracle のデータの流れを1画面で追う curses TUI。
`記録モニタ`（自Piカメラ検知のログ流し）とは別物で、子Pi経路とDB段階の追跡が目的。

- ①子Pi別受信 / ②MQTT生ログ(presence/#) / ③record_inbox(received・sent・滞留) / ④Oracleテーブル
- 同じ event_id を ②→③→④ と辿れる。`[r]`でOracle即時更新、`[q]`で終了。
- 起動: デスクトップの「パイプライン監視」、または `bash desktop/presence-tools/pipeline-monitor.sh`
- 依存: `mosquitto-clients`（`mosquitto_sub`）。④は工場網SSID接続時のみ表示。
