# child/ — 子ラズパイ(pizero2w)アプリの"正"

子(Zero2 W, RAM 416MB)は **git も docker も無い**素ファイル + systemd 運用。
そのソースをここに置き、親(Pi 5)から `~`(flat)へ配布する。

**既存子機の日常更新は、親機デスクトップの「子機プログラム一括更新」を使用する。**
詳しい操作、設定・記録の保全、失敗時の確認は [子機プログラム更新手順書](../docs/CHILD-UPDATE.md) を参照。

## 中身

| ファイル | 役割 | 配布先 |
|---|---|---|
| `Picamera.py` | IMX500 カメラ推論本体（picamera.service） | `~/Picamera.py` |
| `web_server.py` | 設定/監視用 HTTP UI（web_server.service, :8080） | `~/web_server.py` |
| `child-csv-to-mqtt.py` | CSV → MQTT(`10.42.0.1:1883` topic `presence/record`) + 15秒 heartbeat | `~/child-csv-to-mqtt.py` |
| `ack_delivery.py` | 子機別の署名ACK/NAKと配送台帳 | `~/ack_delivery.py` |
| `clock_sync.py` / `hub_identity.py` | 親機との時刻同期と署名検証 | `~/*.py` |
| `index.html` | web_server の画面 | `~/index.html` |
| `*_config.json` (8) | 各種設定（crop/threshold/recognition/…） | `~/*.json` |
| `systemd/*.service` | picamera / web_server / child-csv-to-mqtt の unit | `/etc/systemd/system/` |
| `docs/` | 要求仕様書 等（配布しない参照資料） | — |

## 配布しない = runtime 状態（子でのみ生成・保持）

`send_target_state.json`（送信済み行カーソル）, `logs/ send_logs/ received_logs/
raw_images/ images/`, `__pycache__/`。**deploy スクリプトはこれらを一切触らない**
（上書きすると送信が巻き戻る / 実データが消えるため）。モデル(`.rpk`)は `models/` 側で管理。

## 管理者向け旧来の個別配布

通常のアプリ更新は上記の一括更新を使用する。以下は既存の個別配布用コマンド。

```bash
scripts/deploy-child.sh --dry-run     # 送る差分の確認（変更なし）
scripts/deploy-child.sh               # コードのみ配布
scripts/deploy-child.sh --with-shared-config # 管理者が明示的に共通設定も配布する場合
```

配布 → `picamera` / `web_server` / `child-csv-to-mqtt` を enable+再起動 → ヘルスチェック（サービス active + 安定 +
web_server :8080 応答）→ 失敗なら自動ロールバック（`~/.deploy-backups/<ts>`）。
