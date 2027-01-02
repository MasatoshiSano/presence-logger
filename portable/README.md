# Presence Logger 移設・増設パッケージ

本体は Raspberry Pi OS 64bit (ARM64) 用です。親機は MQTT ブローカー、SQLite 永続キュー・時刻同期・子機別通知を行う bridge、Oracle JDBC の3コンテナで動作します。子機の管理と配布は親機のデスクトップから利用できます。

## Raspberry Pi OSだけの新機体へオフライン導入

対象は Raspberry Pi OS Desktop 64bit の Bookworm（Debian 12）とTrixie（Debian 13）です。同じUSBパッケージからOSを自動判別し、該当版の依存部品を選択します。英語のままでも日本語設定済みでも構いません。OSの言語設定は変更せず、デスクトップの実際の保存先を使用します。現在の親子管理は `pi` アカウント（`/home/pi`）を使用するため、別のアカウントで既存アプリを使っている場合は、既存アカウントを変更せずに `pi` を別途用意してください。

1. USB またはコピー先のフォルダで **「Presence Logger オフライン導入」**（オフライン導入.desktop）をダブルクリックします。`SETUP-OFFLINE.sh` のダブルクリックで実行を選択しても同じ導入処理が開きます。ファイルマネージャーから実行可否を聞かれたら「実行」または「端末で実行」を選んでください。環境によってパッケージの場所がアイコンに伝わらない場合は、表示されるフォルダ選択画面でUSB上のパッケージを選びます。ターミナルからは `bash SETUP-OFFLINE.sh` でも起動できます。Docker、Compose、Python関連の必要ソフトをOS別の同梱部品から導入して、アプリとDockerイメージを新規配置します。BookwormではDocker公式のEngine・Composeプラグイン、TrixieではDebianのDocker・Composeを使用します。インターネットへの接続は不要です。

2. `~/projects/presence-logger/site.env` と `~/projects/presence-logger/.kit/secrets.env` に、2台目専用の名前・工場IP・AP名・STA番号、工場Wi-FiとOracleの接続情報を入力します。通常の固定テーブルは `ORACLE_TABLE`、子機が追加で指定できるテーブルは `ORACLE_RECORD_TABLES`（カンマ区切り）です。

3. `sudo bash ~/projects/presence-logger/scripts/portable-setup.sh` でサービスとデスクトップのアイコンを配置します。子機AP用ドングルが接続・認識されている場合は `--setup-ap` を付けます。対応するドングルのドライバーは別途必要な場合があります。

4. 工場Wi-Fiに接続して実Oracleへの到達・書き込みと子機の時刻同期・ACKを確認します。

既存アプリの削除、既存パッケージの入れ替え、既存配置の上書きは行わず、競合が見つかれば停止します。`prepare-os --check-only` でインストールせずに依存関係を確認できます。2台目が先にDocker等を用意している場合は、`python3 install.py install . --destination ~/projects/presence-logger --role hub` から始められます。BookwormとTrixie以外、または32bit OSの場合は導入を停止します。OSの更新状況や既存ソフトの組み合わせによって依存関係が解決できない場合も、既存のソフトを保護して停止します。

## モジュールの通信

- 子機・カメラは MQTT を経由して送信します。子機は標準テーブル用の `presence/record`、明示テーブル用の `presence/record/table`、署名付き時刻同期、子機別ACK/NAKを使用します。明示テーブルを旧版親機へ誤配送しないため通信トピックを分けています。
- USBカメラ用 detector は既存の `presence/event` と `presence/event/ack` 契約を使用する独立した追加サービスです。工場WiFi接続後に開始します。モデル・対応する arm64 detector イメージが別途必要です。
- bridge からOracle JDBCへの内部通信は HTTP `/merge_batch` および `/merge`。Oracleの既存テーブルを変更しません。
- 本パッケージのモジュール構成は `modules.json`、利用可能なイメージと役割は `manifest.json` で確認できます。カメライメージが入っていないパッケージでは hub-camera を選択できません。

配置済みの機体からパッケージを再作成するには `python3 scripts/portable-package.py pack --include-os-deps --output <新しいフォルダ>` を使用します。OS用部品を含める場合はBookworm・Trixieの両方の依存部品が必要です。Bookworm用部品が手元にないオンラインの準備機では、`python3 scripts/portable-package.py fetch-bookworm --output .kit/portable-os-deps/bookworm/apt` で公式署名付きリポジトリから取得できます。導入先はUSBだけで作業でき、導入後も両版の部品を再配布用に保持します。パッケージには固定のソース一覧、検証済みイメージ、選択したオフライン部品を収録し、稼働設定、秘密、署名鍵、子機台帳、データベース、記録や写真は含めません。

## 子機を別の親機へ移す・引き取る

デスクトップの「子機を別の親機へ移す」で子機と移動先の管理用ホスト名またはIPを指定します。両親機にこの版を導入し、管理網で互いにSSH接続できる状態（ホスト鍵確認済み）にしておきます。移管前の記録は旧親機のSQLite受領を照合し、元の送信先・記録IDを保ちます。時刻未同期等の記録は子機の移管履歴下に保管します。新親機との署名付き時刻同期に成功してから移管を確定し、旧親機の子機一覧を更新します。移管の状態が不明な場合は同じ子機・移動先で再確認します。

新親機のデスクトップからは **「別の親機から子機を引き取る」** を開き、旧親機の管理用ホスト名/IPと子機の番号を指定します。旧記録の引き継ぎまたは削除（未送信分を含む）を選べます。削除には追加確認があり、切替・稼働・名簿登録が確定した後に旧記録だけを削除します。詳細は配置後の `docs/CHILD-HANDOFF.md` を参照してください。

## 親機USBカメラの人数計測（追加モジュール）

USBカメラを接続し、親機デスクトップの「親機カメラ人数計測」で登録済みの記録先・設備、計測範囲、記録間隔、検出感度を3ステップで選択できます。既存の子機受信と同時に利用でき、人数計測は手動の開始操作まで動作しません。追加モジュールのイメージをオフラインパッケージに含めるには `pack --include-os-deps --include-people-counter --output <新しいフォルダ>` を使用します。利用者向けのスクリーンショット付き操作ガイド `docs/PEOPLE-COUNTER-USER-GUIDE.md` と `docs/PEOPLE-COUNTER.md` を参照してください。

同じ版の対応親機へ人数計測機能だけを配る場合は `python3 scripts/portable-package.py pack-people-addon --output <新しいフォルダ>` で単体パッケージを作成し、導入先で「人数計測モジュール導入」をダブルクリックします。詳細は `portable/PEOPLE-ADDON.md` を参照してください。
