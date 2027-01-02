# 親機カメラ人数計測

親機に接続されたUSBカメラで、指定範囲内にいる人数を一定間隔で計測する追加モジュールです。既存の子機監視・Oracle書き込み経路を利用します。

利用者向けの[スクリーンショット付き操作ガイド](PEOPLE-COUNTER-USER-GUIDE.md)を用意しています。

## 設定・操作

1. USBカメラを接続し `/dev/video0` として認識されていることを確認します。既存のENTER/EXIT用detectorが同じカメラを使用する場合は停止してください。
2. デスクトップの「親機カメラ人数計測」をダブルクリックします。画面の案内に沿って3ステップで設定できます。
3. **記録先・設備を選ぶ**。親機に登録済みの許可テーブルと設備情報が一覧になります。接続先やパスワードの入力は不要です。以前保存した情報が現在の登録と異なる場合は、既存設定を保全して選択し直すよう案内します。
4. **計測範囲・間隔を選ぶ**。「プレビュー」を押し、カメラ映像の上で数えたい範囲をドラッグします。人の検出枠の中心が緑の範囲内にあるとき1人として数えます。全画面も選べます。記録間隔は一覧から選択できます。
5. **確認・保存する**。記録先・設備・間隔・範囲を確認して設定を保存します。続けて「計測開始」を押すと確認画面が開き、承認後に計測を開始します。「計測停止」で新規計測を停止できます。送信待ちの記録は再開始時に継続します。

登録済みの情報が不足する場合は管理者が親機の許可テーブル（`ORACLE_RECORD_TABLES` または既定テーブル）と設備情報を設定してください。人数を `T1_STATUS` 列に入れる運用に適したテーブルを選ぶ必要があります。オフライン時の宛先を確定できる単一Oracleプロファイルの親機を対象にします。プロファイルを変更するときは、人数計測を停止し未送信記録を確認してください。

初期設定のテーブル、設備識別情報は空欄です。確認されていない業務表への自動送信を防ぐため、ユーザーが設定して開始するまで動作しません。通常の親機用サービスは独立して稼働します。

## 記録形式

現行Oracle互換形式の `mk_date`、`sta_no1`、`sta_no2`、`sta_no3`、`t1_status` を利用します。人数は `t1_status` に入り、0人のときも0を送ります。測定時刻は日本時間。初回の親機ホスト名に `-people-` と固有IDを付け、台帳とともに保持する識別子と、記録ID、署名付き時刻確認トークン、明示的なテーブル名、Oracle接続先の照合IDを付けて `presence/record/table/pinned` に送ります。この専用トピックは対応版Bridgeだけが受信するため、古い親機へ誤配送することもありません。

計測は一定間隔のスナップショットです。画像を取得できなかった場合、時刻が確認できない場合は記録を作りません。モデルによる人数推定のため、人物同士の重なり・照明・画角・カメラ画質によって精度が変わります。撮影画像はプレビュー時に親機上でのみ表示し、Oracleには人数と記録情報を送ります。

MQTTへの送信前に専用SQLite台帳（Docker volume `people-counter-data`）へ永続化し、署名付きOracle ACKを受けるまで同じ記録を保持・再送します。恒久的NAKも台帳に残します。Oracle接続先を変更した場合は、旧接続先を照合できるまで古い人数記録を別DBに書き込まないようにします。親機の既存記録削除ツールとは別の台帳であり、停止・設定変更・コンテナ再作成によって削除されません。

## モジュールの準備と再配布

オンラインの準備機では既存検知用モデルを `services/detector/models/efficientdet_lite0.tflite` に置き、`docker compose --profile people-counter build people-counter` でイメージを構築します。

`python3 scripts/portable-package.py pack --include-os-deps --include-people-counter --output <新しいフォルダ>` でBookworm/Trixie対応オフライン配布物へ人数計測イメージを同梱できます。既存パッケージへの導入では同じ親機構成を維持します。GUIはRaspberry Pi OS DesktopのPython Tkinterを利用します。

GUIを使用できない場合は `config/people-counter.json.example` を `.kit/people-counter.json` へコピーし、同じ設定を編集して、`sudo docker compose --profile people-counter up -d --no-deps --no-build --pull never people-counter` で開始します。`sudo docker compose --profile people-counter stop people-counter` で停止します。既存の人数計測用Docker volumeは保持してください。

既存の対応版親機への追加モジュールのみの配布には `python3 scripts/portable-package.py pack-people-addon --output <新しいフォルダ>` を使えます。USB上の「人数計測モジュール導入」をダブルクリックしてください。既存の設定、記録、稼働コンテナは保護し、計測開始は別操作です。
