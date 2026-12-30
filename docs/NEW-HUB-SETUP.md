# 新しいハブ Pi のセットアップ — Git に載せられないものをどう再現するか

空の Raspberry Pi OS が入った Raspberry Pi 5 を、**子Pi専用ハブ**として立ち上げるための
運用手順。設計の背景は
[`superpowers/specs/2026-09-09-new-hub-bootstrap-design.md`](superpowers/specs/2026-09-09-new-hub-bootstrap-design.md)
を参照。

> **推奨**: コピー元のラズパイで USB キットを作り、新機ではデスクトップのアイコンから会話形式で
> 設定する（下記「USB 対話セットアップ」）。`site.env` を手で書く必要はない。
>
> ブートストラップ本体は `scripts/bootstrap-hub.sh`。ウィザードがその入力を作ってから
> 全フェーズを回す。各節の「手動」はフェーズが失敗したときの拠り所として残してある
> （顧客先でネットが無いときでも、この文書だけで復旧できる）。
>
> 機体固有値は `site.env` に置く。WiFi切替を使う場合は新機で
> `wifi-switch.conf` も作る（USBキットには含まれず、ウィザードも生成しない）。スクリプトに現行機の SSID を直書きしない。

---

## USB 対話セットアップ（2 台目のハブ）

コピー元のラズパイの設定を USB で運び、新しい Pi をハブにする。コピー元を動かしたまま増設する
場合も、止めて入れ替える場合も、同じ手順で作る。ウィザードは「同時に動かすか」を最初には聞かない。
質問は PC番号から始まり、**コピー元と同じ PC番号・工場の固定IPを入れたときだけ**
「コピー元のラズパイは止まっていますか？」と1回確認する（下記）。

### コピー元のラズパイで USB を書く

```bash
sudo bash scripts/pack-hub-usb.sh /media/pi/USBのマウント先
```

`/etc/presence-logger/secrets.env` は root しか読めないので `sudo` を付ける。
付け忘れても、端末があればパスワードを聞いて続行する。聞けない場所で走らせた
ときは、工場WiFi の PSK が載らないキットを作る前に中止する。

キット `presence-hub-kit/` にはリポジトリ、ドングルドライバのソース、
`mosquitto` / `oracle-jdbc` / `bridge` のイメージ、**ネット無しで導入するための apt 部品一式**
（`.kit/offline/`）が入る（実測 約1.2GB。USB は空き 1.8GB 以上が必要）。
**載せないもの**: 親の `fleet/children.conf`、Oracle パスワード、AP パスワード、
detector イメージ、SQLite バッファ。工場WiFi の PSK は載るので、USB は鍵と同じ扱い。

書き込み先は USB のマウント先でなく任意のフォルダでもよい（例: `bash scripts/pack-hub-usb.sh ~/hub-kit-staging`。
できた `presence-hub-kit/` を後で USB へ丸ごとコピーする）。

**オフライン部品**: 既定で `scripts/pack-offline-kit.sh` が呼ばれ、ネットから約1GBを取得する
（回線次第で10〜20分。この Pi の `/etc/apt`・dpkg・docker は変更せず、隔離した作業ディレクトリ・非 root で取得）。
作れなければ「✅」を出さずに止まる。ネット無しの現場で作るときだけ `PACK_OFFLINE=0`
（オンライン前提のキットになり、README にもそう書かれる）。
カメラ検知（detector）のイメージは約1.8GBあるため同梱しない。HUB_MODE=0 のハブはオフラインでは導入できない。

ドライバ探索は `PACK_DRIVER_SRC` の明示指定を優先し、未指定なら
`/usr/local/src/8821au` → `SUDO_USER` のホームの `8821au` → `$HOME/8821au`
の順に探す。見つからなければ中止する。場所を指定する例:
`sudo PACK_DRIVER_SRC=/home/pi/8821au bash scripts/pack-hub-usb.sh /media/pi/USBのマウント先`。
意図的にドライバを含めない場合だけ `PACK_ALLOW_NO_DRIVER=1` を指定する
（新機のフェーズ30で GitHub への接続が必要になる）。

2026-09-29 より前に作った USB は、コピーの後に初期設定が自動で始まらず、コピー先の確認もしない。
`pack-hub-usb.sh` を実行し直して作り直すことを勧める。

### 新機（素の Pi OS Desktop）で

対象は Raspberry Pi 5、64-bit Raspberry Pi OS Desktop（trixie）。フェーズ10/20 の
オフライン部品入りの USB（既定）は、インターネット無しで最後まで導入できる。部品が足りなければ
フェーズ10 に入る前に、足りないものを全部表示して止まる（何も入れない）。
足りない分をネットで補ってよい現場だけ `sudo PRESENCE_ALLOW_NETWORK=1 bash scripts/bootstrap-hub.sh`。
`PACK_OFFLINE=0` で作った USB は apt が使えるネットが要るので、先にデスクトップから保守用WiFiへ接続する。

1. USB を挿し、`このUSBからコピー` をダブルクリックする
   （開かないときは `bash /media/pi/*/presence-hub-kit/copy-to-this-pi.sh`）
2. コピーが終わると事前点検が走り、問題がなければそのまま **ハブ初期設定** が始まる。
   - BLOCK が出たら始まらない。直してからデスクトップの **ハブ初期設定** をクリックする。
   - WARN は画面に出さず、止まりもしない。全文は `~/projects/presence-logger/.kit/preflight.log`
     に残る（コピーの最後の1行でも案内する）。
   - コピーの直後に、コピー先で `sha256sum -c` を流してファイルの欠け・破損を調べる（1〜数分）。
     見つかれば「USB が壊れているか、コピーが途中で止まりました」で止まり、点検も初期設定も始まらない。
   - ただし「`/` の空きが 6.5GiB 未満」（本体 5GiB + オフライン部品 1.5GiB）だけは BLOCK として止まる（不足量と、空きを増やす方法を画面に出す）。
   - 始まらないとき（古い USB・SSH から流したとき・`COPY_NO_WIZARD=1`）もデスクトップの **ハブ初期設定** をクリックする。
   - 設定済みのハブにもう一度コピーしたときは自動で始まらない。
3. 最初に「準備するもの」の案内が出る（同じ文面が USB 直下の `README.txt` にもある）。
   準備できたら Enter（止まるのはここ1回だけ）。そのあと **15 個**の質問に順に答える:
   PC番号 / 工場の固定IP / 工場のゲートウェイ・DNS / 工場の Wi-Fi 名 /
   平時の Wi-Fi 名 / 保守用の Wi-Fi 名 /
   Oracle（ホスト・ポート・サービス名・ユーザ・テーブル） / 子Pi用APの Wi-Fi 名 /
   子Pi用APのパスワード / Oracle のパスワード。
   - **PC番号**: PC に貼ってある番号（PC+数字5桁。例: PC12345）。小文字（pc12345）に直してホスト名にする。
     形が違うときは推奨と違う旨を出して y/N で確認する（拒否はしない）。既定値は出さない。
   - **工場の固定IP**: 情報システム部から受け取った資料の値。既定値は出さない（形式だけ検査する）。
   - ゲートウェイ・DNS・工場の Wi-Fi 名・Oracle の各項目は、コピー元の値が既定（Enter でそのまま）。
   - **平時の Wi-Fi 名**（工場網を切ったときにこの機械が戻る Wi-Fi。切断アイコンの戻り先 `HOME_SSID`）:
     コピー元の値は引き継がない（拠点ごとに違うため）。既定値は、この機械の内蔵無線が**いまつながっている
     Wi-Fi の名前**（`nmcli` で読むだけ。工場網につながっているときや読めないときは空）。
     空のまま Enter だと「戻り先が決まりません」と出てもう一度聞く。決められないときは「あとで」と入れると
     `HOME_SSID` を空のまま書き、警告を1行出す（切断は保存済みの接続から戻り先を探す）。
   - **保守用の Wi-Fi 名**（遠隔操作に使う Wi-Fi。離れると遠隔操作できなくなる `ADMIN_SSID`）:
     既定は平時の Wi-Fi 名（Enter でそのまま）。空にはできない。
   - 子Pi用APの Wi-Fi 名の既定は「PC番号-hub」。
   - 子Pi用APのパスワードは自分で決める 8 文字以上。USB には入っていない。旧ハブと同じ名前と
     パスワードにすると、旧ハブでクローン済みの子が自動で付く。Oracle のパスワードとともに画面には出ない。
   - 間違えたら `0` で1つ戻る。確認画面で `1`〜`9` を選ぶと、その項目からやり直せる
     （①PC番号 ②固定IP ③ゲートウェイ/DNS ④工場の Wi-Fi 名 ⑤平時の Wi-Fi 名 ⑥保守用の Wi-Fi 名 ⑦Oracle ⑧AP名 ⑨パスワード）。
     確認で `y` を押すまで何も書き込まないので、途中でやめても安全。
   - 入れた PC番号または固定IPがコピー元と同じときだけ、警告を1つ出して
     「コピー元のラズパイは止まっていますか？ y/N」を聞く。コピー元が同じ工場網で動いていると
     同じ名前・IPが2台になって工場網が壊れるための安全弁。`y` なら `ORIGIN_REPLACE=1` を
     site.env に書いて進む。`N` ならPC番号から聞き直す。誤入力と、同じ機械の入れ直しの両方を受ける。
4. 終わったら再起動する。
   - デスクトップの **「子をこのハブへ付ける」** をクリックし、質問に答える。
     - **既存の子**: 名前と局番号が残る
     - **新しい子 / 同じハブへのクローン増設**: そこで改名し、局番号は空になる
   - AP パスワードを打ち間違えてクローンが付かないときは、もう一度 **ハブ初期設定** を開き `p` でパスワードだけやり直す。
   - 付け替えが失敗と出ても、子が新 AP に居るなら **1 → 2** で取り込む。

コピーした直後は AP もコンテナも起動しない（親と衝突しない）。
ウィザードが `site.env` と secrets を書いてから `bootstrap-hub.sh` を回す。
コピー先の ~/projects/presence-logger に presence-logger ではない中身があると、コピーせずに止まる。

docker 本体と compose プラグインはフェーズ20 が Debian の
`docker.io docker-cli docker-compose` で入れる（Docker社リポジトリは不要）。docker グループへの追加も
そこで行う。残りのフェーズは root で docker を話すので、**再ログインを待たずに**
コンテナまで上がる。実行ビットはコピー時に立て直す（FAT の USB でも
`bash copy-to-this-pi.sh` で動く）。

---

## 0. なぜこの文書が要るのか

リポジトリを `git clone` しても、**動く状態にはならない**。次の 3 種類が Git に載って
いないためである。

| 種類 | 例 | 載せない理由 |
|---|---|---|
| **秘密情報** | Oracle パスワード、WiFi PSK | 漏洩リスク |
| **機体固有値** | 固定IP、ホスト名、STA_NO | 機体ごとに違う。共有すると事故る |
| **大きい / 生成物** | IMX500 モデル `.rpk`、`.venv`、SQLite バッファ | リポジトリを肥大させる / 再生成できる |

この文書は、**それぞれを新機のどこに、何を、どうやって置くか**を一覧にしたものである。

---

## 0.5 前提パッケージと実行順序（ここを外すと後段が全部失敗する）

### 導入するもの

```bash
sudo apt-get update
sudo apt-get install -y \
    docker.io docker-cli docker-compose \
    python3-yaml \
    mosquitto-clients \
    git rsync \
    dkms build-essential bc linux-headers-rpi-2712
sudo apt-get install -y "linux-headers-$(uname -r)"   # DKMS は今動いているカーネルのヘッダが要る
sudo usermod -aG docker "$USER"      # 反映には再ログイン or reboot が必要
```

この手動 apt 手順は素の新機向け。既に Docker CE がある機械（コピー元のラズパイなど）では実行しない
（`docker.io` と競合する）。自動のフェーズ20は Docker CE 導入済みなら Docker
パッケージの入替えを避け、`docker compose version` を確認する。
`linux-headers-rpi-2712` は最新版のヘッダなので、実行中カーネル用ヘッダも別途必要。
旧版が取得できなければ、新機で OS 更新・再起動後にフェーズ20から再開する。
パッケージ名の検証だけでは、素の実機での導入完走を保証しない。

**`python3-yaml` は必須。** 次はいずれも **venv ではなくシステムの `python3`** で動く。

| 使う場所 | 用途 |
|---|---|
| `scripts/install.sh` | `profiles.yaml` から SNTP サーバ一覧を組む |
| `connect-factory-wifi.sh` | root で `profiles.yaml` + `secrets.env` を読む |
| `show-recent-records.sh` | 絞り込みの既定値を読む |
| `pipeline_monitor/config.py` | 設定読み込み（`import yaml`） |

`mosquitto-clients` はパイプライン監視（`mosquitto_sub`）に必須。`lxterminal` と `chromium`
は Raspberry Pi OS Desktop に既定で入っている（ランチャーが使う）。

### 実行順序（3 つの依存関係）

```
① イメージを用意する              →  USBからload、またはネット接続中にbuild
② 子AP(ドングル側) を起動してから   →  docker compose up -d
③ /etc/presence-logger/ を揃えてから →  docker compose up -d
```

1. **USBキットのイメージはフェーズ60が load し、`--no-build` で起動する。**
   キットが無い手動経路のビルドはインターネット接続中に行う。 `services/oracle-jdbc/Dockerfile` は
   `ojdbc11.jar` を `repo1.maven.org` から `curl` で取得する。工場網（HIME-H-REAP）へ
   切り替えた後にビルドすると**必ず失敗する**。
2. **`docker compose up -d` の前に子AP を上げる。** `docker-compose.override.yml` が
   mosquitto を `10.42.0.1:1883` にバインドするため、AP が無いと**そのIPが存在せず
   mosquitto が起動できない**（`restart: unless-stopped` で延々と再試行する）。
3. **`/etc/presence-logger/` を先に全部揃える。** 特に `upcmpflg.override`（§3.4 の罠）。

### detector は compose profile `camera` の後ろ

`services/detector` は `profiles: ["camera"]` 付きなので、ハブの素の
`docker compose up -d`（`--profile camera` なし）では**起動しない**。フェーズ60 は
`mosquitto oracle-jdbc bridge` だけを明示する。キットの tar があれば
load 後に `up -d --no-build`、なければ `up -d --build` する。カメラ付き親で
detector を動かすときは `docker compose --profile camera up -d` が要る。

`services/detector/Dockerfile` は `COPY models/efficientdet_lite0.tflite` を含むが、この
`.tflite` は `.gitignore` されており clone 直後には存在しない。profile の後ろにいる
おかげで、ハブの `up -d --build` がこの COPY で失敗することもない。

### スクリプトのフェーズと、この文書の節の対応

`scripts/bootstrap-hub.sh` は番号付きのフェーズを順に実行する。各フェーズは、この文書の
どの節を自動化したものかが決まっている。**手動で進める場合は、この順序どおりに節をたどれば
同じ結果になる。**

| フェーズ | 内容 | 対応する節 | 完了後に人がすること |
|---|---|---|---|
| 10 | 日本語入力 | §3.10 | **ログアウト → 再ログイン** |
| 20 | 基盤パッケージ・ホスト名・venv・SSH鍵 | §0.5, §3.5, §3.7 | 再ログイン(docker グループ反映) |
| 30 | ドングルドライバ | §3.9 | `wlan1` の出現確認 |
| 40 | `/etc/presence-logger/` 生成 | §3.3, §3.4 | `secrets.env` に値を入れる |
| 50 | 子AP 構築 | （§3.12 の前提） | 子が IP を取れる確認 |
| 60 | コンテナ起動・常駐化 | §3.12 | — |
| 70 | デスクトップ配置・WiFi切替 | §3.11 | アイコンの「信頼して実行」 |

```bash
sudo bash scripts/bootstrap-hub.sh            # 全フェーズ
sudo bash scripts/bootstrap-hub.sh 10         # フェーズ10 だけ
sudo bash scripts/bootstrap-hub.sh 30 60      # 30〜60（両端を含む）
bash scripts/bootstrap-hub.sh --list          # 一覧
```

表の「完了後に人がすること」は手動経路向け。ウィザードはフェーズを続けて実行し、
secrets を用意し、アイコンの信頼設定も試みる。再ログインは最後の再起動で兼ねる。

**途中で失敗したら、そのフェーズから範囲指定で再開する。** ただし再実行で
すべての値が更新されるわけではない。フェーズ40は既存の `/etc/presence-logger/secrets.env`
を上書きせず、フェーズ50は自APが稼働中なら通常はスキップする。APパスワードは
ウィザードの `p` で更新する（AP再作成中は子の通信が一時中断する）。Oracleパスワードは
root で実際の secrets を更新する必要がある。`.kit/setup-complete` を消して
ウィザードをやり直しても、この上書き制限は変わらない。AP名を変える場合は旧APの
プロファイルが残るため、新機の旧設定を確認してから切り替える。

手動で最後まで再開した場合は完了マーカーが自動で作られない。完了確認後に
`date -Iseconds > .kit/setup-complete` を新機のリポジトリで実行する。

子Pi の引っ越し・増設は [`child-migration.md`](child-migration.md)。
SD クローンで 2 台目を作る場合は [`sd-clone-pattern-b.md`](sd-clone-pattern-b.md)。

---

## 1. 事前に現行機で採取するもの

新機を触る前に、現行機（`raspberrypi5`）で次を控えておく。**新機に持っていくのは値であって、
ファイルではない**（`/etc/NetworkManager/system-connections/` の丸ごとコピーはしない）。

```bash
# --- 秘密（画面に出す。ファイルに保存しない・チャットに貼らない）---
sudo cat /etc/presence-logger/secrets.env

# --- 工場プロファイルの実値（新機用に固定IPだけ変える）---
sudo cat /etc/presence-logger/profiles.yaml

# --- 現行機の局番（新機で重複させないため）---
sudo grep -A3 station /etc/presence-logger/device.yaml

# --- 子Piの一覧と、各子の STA_NO（重複チェックの基準）---
cat fleet/children.conf
scripts/fleet-status.sh

# --- WiFi 切替に並べる接続名 ---
nmcli -t -f NAME,TYPE connection show | grep wireless

# --- 配布中のモデル（新機へ rsync する対象）---
find models -name '*.rpk' -o -name 'packerOut.zip' | sort
```

---

## 2. 一覧 — どこに何を置くか

パスは実ユーザーが `pi`、リポジトリが `/home/pi/projects/presence-logger` の場合。

| # | 絶対パス | 中身 | 権限 | 入手方法 |
|---|---|---|---|---|
| 1 | `~/projects/presence-logger/site.env` | 機体固有値 | `600 pi:pi` | 手入力（§3.1） |
| 2 | `~/projects/presence-logger/wifi-switch.conf` | WiFi切替の定義 | `600 pi:pi` | 手入力（§3.2） |
| 3 | `/etc/presence-logger/secrets.env` | 全パスワード・PSK | `600 root:docker` | 現行機から**手入力**（§3.3） |
| 4 | `/etc/presence-logger/profiles.yaml` | 工場プロファイル | `640 root:root` | site.env から生成（§3.4） |
| 5 | `/etc/presence-logger/device.yaml` | device_id + 親STA_NO | `644 root:root` | site.env から生成（§3.4） |
| 6 | `/etc/presence-logger/bridge.yaml` | bridge 動作 | `644 root:root` | `config/site/` から複製（Gitにある） |
| 7 | `/etc/presence-logger/detector.yaml` | detector 動作（ハブでは未使用） | `644 root:root` | `config/site/` から複製 |
| 8 | `/etc/presence-logger/upcmpflg.override` | UPCMPFLG 上書き | pi 書込可 | §3.4 で生成 |
| 9 | `/etc/presence-logger/wallets/` | Oracle Wallet | `700 root:docker` | wallet 認証時のみ（HHC001 は不要） |
| 10 | `~/projects/presence-logger/.venv/` | Python 仮想環境 | `755 pi:pi` | 新機で再生成（§3.5） |
| 11 | `~/projects/presence-logger/models/**/*.rpk` `packerOut.zip` | 子PiのIMX500モデル | `644 pi:pi` | 現行機から rsync（§3.6） |
| 12 | `~/.ssh/id_ed25519` `.pub` | 子Piへの SSH 鍵 | `600` / `644` | 新機で新規生成（§3.7） |
| 13 | `~/.ssh/config` | 子の到達名定義 | `600` | 手入力（§3.7） |
| 14 | `~/.ssh/known_hosts` | 子の host key | `600` | `ssh-keyscan`（§3.7） |
| 15 | `~/projects/presence-logger/fleet/known_macs.json` | TOFU学習MAC | `644` | **空でよい**（運用で自動生成） |
| 16 | `/var/lib/presence-logger/` | bridge の SQLite バッファ | `755 root` | **コピーしない**（§3.8） |
| 17 | `/etc/modprobe.d/8821au.conf` | ドングルのドライバ設定 | `644 root:root` | §3.9 |
| 18 | `~/.config/fcitx5/profile` | 日本語入力の設定 | `600 pi:pi` | §3.10 |
| 19 | `/etc/NetworkManager/system-connections/*.nmconnection` | 保守用WiFiの接続定義 | `600 root:root` | secrets.env から生成（§3.11） |

---

## 3. 再現手順

### 3.1 `site.env`（#1）

```bash
cd ~/projects/presence-logger
cp site.env.example site.env
chmod 600 site.env
nano site.env
```

各値の決め方:

| 変数 | 決め方 |
|---|---|
| `HUB_HOSTNAME` | 既存の親・子と重複しない名前。`device_id` と MQTT `client_id` を決めるので**重複は事故**になる |
| `HUB_MODE` | カメラ無しなら `1` |
| `FACTORY_SSID` 等 | 現行機の `profiles.yaml` から転記 |
| `FACTORY_IP` | **情シスへ申請した新機の固定IP**。現行機（`172.22.13.17/24`）と必ず別。内蔵 wlan0 の MAC を許可登録してもらう必要がある |
| `PARENT_STA_NO1-3` | ハブでは Oracle に書かれないが**必須項目**。将来カメラを付けたときに備え、**他機・全子Piと重複しない値**を採番する。現行機と同じ値を入れてはならない |
| `AP_SSID` / `AP_GW_IP` | **増設ではAP名を変える**。APごとに独立しているため GW は同じ `10.42.0.1` でよく、ウィザードも親の値を継承する。ただし**この機械の別の接続と範囲が重なる場合は別値**（フェーズ50とウィザードが検出して止め、空き候補を出す）。別値にした場合の子の送信先は自動で揃う（`send_target_config.json` の `host` と `MQTT_HOST` の2か所）。引っ越しで子を無変更にするにはAP名に加えてパスワードも旧親と揃える |
| `HOME_SSID` | 工場網を切ったとき戻る平時の Wi-Fi。**ウィザードが拠点ごとに聞く**（コピー元の値は引き継がない）。「あとで」を選ぶと空になる |
| `ADMIN_SSID` | ここから離れると遠隔操作できなくなる接続。**ウィザードが聞く**（既定は平時の Wi-Fi 名）。現行機では `F660P-sDcS-A` |

ウィザードは `PARENT_STA_NO1-3` に親の値 + 3 を自動設定し、他機・子との重複は
検査しない。同じ親から3台目以降を作る場合も同じ値になるので、全体の採番と照合する。

**IPアドレスの書式（`FACTORY_IP` / `FACTORY_GW` / `AP_GW_IP`）**

| 項目 | 決まり | 弾かれる例 |
|---|---|---|
| 各オクテット | 0〜255。**先頭ゼロは不可** | `172.008.13.18`（`008` は不可）/ `999.1.1.1` |
| プレフィックス長 | 0〜32。先頭ゼロ不可 | `/99` / `/024` |
| 単独の `0` | 可（`10.0.0.5/24` は正しい） | — |

**先頭ゼロを禁止しているのは実害があるからである。** `172.008.13.18` のように桁を揃えて
書くと、シェルはこれを8進数として解釈しようとして失敗する。以前はその失敗が握り潰され、
**子APが工場網と衝突していても検証が通ってしまう**状態だった（`172.022.0.1` に至っては
エラーすら出ず `172.18.0.1` と同じ値に化けていた）。現在は書式の時点で弾き、どの項目の
どこが悪いかを名指しする。

**書いたら、その場で検証する（インストールを始める前に）**

```bash
cd ~/projects/presence-logger
bash -c 'source scripts/lib/site-env.sh; site_env_require && echo "✅ site.env は妥当です"'
```

固定IPの衝突・ホスト名の重複・子APと工場網のサブネット重複は、**動かなくなる**のではなく
**無警告でレコードが欠落する**形で現れる。ここで弾くのが唯一の防波堤なので、必ず通してから
次へ進むこと。エラーは1行1件で、問題のある項目名がそのまま出る。

内蔵 WiFi の MAC は次で確認する（申請に使う）:

```bash
cat /sys/class/net/wlan0/address
```

### 3.2 `wifi-switch.conf`（#2）

```bash
cp wifi-switch.conf.example wifi-switch.conf
chmod 600 wifi-switch.conf
nano wifi-switch.conf
```

`<PSKキー名>` を `-` にした行は nmcli プロファイルを作らない。**このハブの `${AP_SSID}-ap` は必ず `-`
にする**（AP は子AP構築の工程が作るため、ここで二重に作ると設定が食い違う）。

### 3.3 `secrets.env`（#3）— 最重要

フェーズ40は secrets が未作成なら `.kit/secrets.env` を配置し、キットが無ければ
ひな型を作る（`600 root:docker`）。既存ファイルは上書きしない。ウィザード経由では
入力した Oracle/AP パスワードとキットの工場PSKを使う。手動経路は不足値を入力する。

**現行機の画面に表示させ、新機で手入力する。** ファイルをネットワーク越しにコピーしたり、
チャット・チケット・コミットに貼ったりしない。

現行機:
```bash
sudo cat /etc/presence-logger/secrets.env
```

新機:
```bash
sudo install -d -m 0755 /etc/presence-logger
sudo touch /etc/presence-logger/secrets.env
sudo chown root:docker /etc/presence-logger/secrets.env
sudo chmod 600 /etc/presence-logger/secrets.env
sudo nano /etc/presence-logger/secrets.env
```

必要なキー:

| キー | 用途 | 必須 |
|---|---|---|
| `ORACLE_PASSWORD_HHC` | HIME-H-REAP の Oracle(HHC001) | ◎ |
| `WIFI_PSK_HIMEREAP` | 工場WiFi の PSK（接続スクリプトが root で読む） | ◎ |
| `WIFI_AP_PSK` | 子Pi用 AP の PSK。**引っ越しなら現行機と同じ値**（違うと子が繋げない） | ◎ |
| `WIFI_PSK_*` | WiFi切替に並べる各接続の PSK（`wifi-switch.conf` の 5 列目で参照する名前） | 切替を使うなら |
| `ORACLE_PASSWORD_A` / `_B` / `_D`、`WALLET_PASSWORD_B` | 他拠点プロファイルを使う場合のみ | － |

> `docker` グループが無いとエラーになる。docker 導入後に実行するか、先に
> `sudo groupadd -f docker` しておく。

### 3.4 `/etc/presence-logger/` の YAML 群（#4〜#8）

**自動**: `sudo bash scripts/bootstrap-hub.sh 40`

**手動**（フェーズ失敗時）:
```bash
cd ~/projects/presence-logger
sudo bash scripts/install.sh                      # ひな型を配置 + timesyncd 設定
sudo cp config/site/bridge.yaml   /etc/presence-logger/bridge.yaml
sudo cp config/site/detector.yaml /etc/presence-logger/detector.yaml
sudo cp config/site/profiles.yaml /etc/presence-logger/profiles.yaml
sudo cp config/site/device.yaml   /etc/presence-logger/device.yaml
sudo chown root:root /etc/presence-logger/*.yaml
sudo chmod 644 /etc/presence-logger/*.yaml
sudo chmod 640 /etc/presence-logger/profiles.yaml

# ★ここから新機用に必ず書き換える
sudo nano /etc/presence-logger/profiles.yaml   # wifi.static_ipv4.address を新機のIPに
sudo nano /etc/presence-logger/device.yaml     # station を PARENT_STA_NO1-3 に

# UPCMPFLG の実行時上書き（pi が sudo 無しで変えられるファイル）
sudo touch /etc/presence-logger/upcmpflg.override
sudo chown pi:pi /etc/presence-logger/upcmpflg.override
```

> **罠**: `scripts/install.sh` は `upcmpflg.override` を作らないが、`docker-compose.yml` は
> これを**ファイルとして**マウントする。先に作っておかないと **Docker が同名のディレクトリを
> 勝手に作り**、bridge が上書き値を読めなくなる。できてしまったら
> `sudo rmdir /etc/presence-logger/upcmpflg.override` → `touch` し直し →
> `docker compose up -d --force-recreate bridge`。

**`config/site/profiles.yaml` をそのまま使ってはいけない。** これは現行機の実値
（固定IP `172.22.13.17/24`）であり、同一ネットワークで 2 台が同じ IP を名乗ると衝突する。

配置後の検証:
```bash
sudo python3 -c "import yaml;print(yaml.safe_load(open('/etc/presence-logger/profiles.yaml')).keys())"
ls -l /etc/presence-logger/
```

### 3.5 `.venv`（#10）

**自動**: `sudo bash scripts/bootstrap-hub.sh 20`（venv 作成を含む）

子の付け替えはデスクトップの「子をこのハブへ付ける」（システム `python3` +
`fleet_ui` パッケージ）を使う。子の一覧・状況の確認と「一覧から外す」は、デスクトップの
**「フリート監視」**（アイコンを押したときだけ起動。§3.12 末尾）。`fleet-ui.service` は常駐化しない。
手で動かす場合だけ、unit が
`/home/pi/projects/presence-logger/.venv/bin/python` を**絶対パスで**起動する
ことに注意する。

`fleet_ui` の依存は**標準ライブラリだけ**（`json` / `subprocess` / `shlex` /
`pathlib` 等）。システムの `python3-yaml` も見えるようにしておくと、後から
他のツールを venv 側で動かしたくなったときに困らない。

```bash
cd ~/projects/presence-logger
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -U pip

# テストを流す場合のみ（本番稼働には不要）
.venv/bin/pip install -r requirements-dev.txt
```

検証:
```bash
.venv/bin/python -c "import fleet_ui.server; print('fleet_ui OK')"
```

### 3.6 IMX500 モデル（#11）

`.rpk` と `packerOut.zip` は `.gitignore` されている（親ローカル保管）。現行機から運ぶ。

```bash
# 新機で実行（現行機の到達名を <現行機> に読み替える）
rsync -av --progress <現行機>:~/projects/presence-logger/models/ \
                     ~/projects/presence-logger/models/
scripts/deploy-model.sh --list      # 版が見えることを確認
```

現行機にある版（2026-09-09 時点）: `signal_tower/20260422`、`signal_tower/20260730`、
`object_detection/20260422`。

### 3.7 SSH 鍵と子への到達設定（#12〜#14）

**自動**: `sudo bash scripts/bootstrap-hub.sh 20` が鍵が無いときだけ生成する。
公開鍵の子への配布は人が行う（[`child-migration.md`](child-migration.md)）。

**現行機の鍵をコピーせず、新機で新しく作る**（鍵の複製は追跡性を失う）。ただし
**順序が決定的に重要**である。

> **⚠ 引っ越しの成否を分ける点**: 既存の子は**旧親の公開鍵しか知らない**。新ハブで新しい鍵を
> 作っただけでは、`fleet-status.sh` も `deploy-child.sh` も**子の付け替えも
> 全工程が失敗する**（`fleet_ui/provision.py` が `ssh -o BatchMode=yes` を使うため、
> パスワードを聞くことすらしない）。
>
> **コピー元のラズパイの子を新ハブへ移す**ときは、新規登録（STA_NO を空にする / 改名）を使わない。
> デスクトップの **「子をこのハブへ付ける」** で「すでに動いている子を移す」を選ぶ。
>
> - **旧親が同じ工場網でまだ動いている**: 旧親のアドレスを入れる。先に `ssh-copy-id`。
> - **旧親が止まっている・別工場網 / 子のSDをクローンした**: カードリーダに子SDを挿す。
>   場所（マウント先）は聞かない。見つかったら公開鍵と AP を書く。起動後にもう一度
>   ウィザードで AP 上の子を取り込む。
> - ハブ初期設定は、コピー元と同じ AP 名を入れても拒否しない（`ORIGIN_ALLOW_SAME_AP=1`）。
>   クローンが自動で付くのは **AP 名とパスワードが旧ハブと
>   同じときだけ**。パスワードは USB に入らない。鍵は SD 書き込みが必要。
>   コピー元がまだ同じ工場網で動いていると、同じホスト名・工場IPは衝突する。
>   同じ PC番号・固定IPを入れたときは「止まっていますか？」と聞かれ、`y` で進むと
>   `ORIGIN_REPLACE=1` が site.env に入る。
>   別工場では継承される `FACTORY_SUBNETS`・`SNTP_SERVERS`・`FACTORY_HIDDEN` と
>   工場PSKも見直す。ウィザードはこれらを質問せず、生成プロファイルのPSK参照名は
>   `WIFI_PSK_HIMEREAP` のため、site.env と実際の secrets を修正してフェーズ40を再実行する。
>
> 新しい子のクローン増設だけ、同じアイコンで「新しい子を増やす」を選ぶ。
>
> 既にセットアップ済みのハブでファイルが無いときは、root でフェーズ40を再実行するか、
> `site.env` の `AP_SSID` と `/etc/presence-logger/secrets.env` の `WIFI_AP_PSK` から
> `.kit/ap-join.env` を 600/`pi` で作る。**書く前に、NetworkManager が子用 AP で実際に使っている値**
> （`sudo nmcli -s -g 802-11-wireless-security.psk connection show <子用APの接続名>`）**と
> `secrets.env` の値が同じか確かめ、食い違うなら書かない**（子に間違った鍵を渡すと、子が新しい AP に
> 一度も繋がらない）。ウィザードを通さずに作った親（1号機）には最初から無く、2026-09-29 に
> この手順で作った。`.kit/` は `.gitignore` 済みで Git には載らない。

```bash
# ① 新ハブで鍵を作り、公開鍵を控える
ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519
cat ~/.ssh/id_ed25519.pub

# ② 旧親で実行（子がまだ旧APに繋がっている間に！）
for h in zero2 pizero2w-2.local; do
  ssh "$h" 'cat >> ~/.ssh/authorized_keys' <<< '<①で控えた公開鍵1行>'
done

# ③ 新ハブで到達名を定義
cat >> ~/.ssh/config <<'EOF'
Host zero2
    HostName 10.42.0.52
    User pi
    IdentityFile ~/.ssh/id_ed25519
    StrictHostKeyChecking accept-new
EOF
chmod 600 ~/.ssh/config

# ④ 子が新ハブのAPに繋がった後で host key を登録
ssh-keyscan -H pizero2w-2.local >> ~/.ssh/known_hosts

# ⑤ 検証（パスワードを聞かれずに応答すること）
ssh -o BatchMode=yes zero2 'hostname'
```

②を飛ばしてしまった場合の復旧は、子にキーボードとモニタを繋いで直接
`authorized_keys` に追記するか、子のパスワード認証が有効なら
`ssh-copy-id -i ~/.ssh/id_ed25519.pub pi@<子のIP>` を試す（既定で無効な場合がある）。

`~/.ssh/config` の `HostName` は**現時点のIP**でしかない。子のIPは AP の DHCP で変わるため、
到達しなくなったら `ip -4 neigh | grep <APサブネット>` で今のIPを調べて書き換える。

### 3.8 `/var/lib/presence-logger/`（#16）— コピーしない

bridge の SQLite バッファ（未送信レコードのカーソル）。**現行機からコピーすると同じ
レコードを二重に Oracle へ書く。**

正しい順序:

```bash
# 1. 現行機で未送信が捌けたことを確認（0 になるまで待つ）
docker exec presence-bridge python3 -c "
import sqlite3
c=sqlite3.connect('/var/lib/presence-logger/bridge_record_buf.db')
print('未送信:', c.execute(\"select count(*) from record_inbox where status='received'\").fetchone()[0])"

# 2. 0 になってから新ハブへ切り替える（[child-migration.md](child-migration.md)）
```

新機側は空のディレクトリでよい（`scripts/install.sh` が作る）。

### 3.9 ドングルのドライバ設定（#17）

素の Raspberry Pi OS では `wlan1` が出てこない（`pegasus` が `056e:4010` に誤マッチする）。

**自動**: `sudo bash scripts/bootstrap-hub.sh 30`

**手動**（フェーズ失敗時）: [`wifi-dongle-dual-wifi.md`](wifi-dongle-dual-wifi.md) の §1 に従う。要点のみ:

```bash
sudo apt-get install -y dkms build-essential git bc linux-headers-rpi-2712 "linux-headers-$(uname -r)"
git clone --depth=1 https://github.com/morrownr/8821au-20210708.git ~/8821au
# os_dep/linux/usb_intf.c の RTL8821 セクションに1行追加:
#   {USB_DEVICE(0x056E, 0x4010), .driver_info = RTL8821}, /* ELECOM WDC-433DU2H2-B */
cd ~/8821au && sudo ./install-driver.sh NoPrompt

sudo tee /etc/modprobe.d/8821au.conf >/dev/null <<'EOF'
options 8821au rtw_led_ctrl=1 rtw_country_code=JP rtw_power_mgnt=0
EOF
sudo modprobe -r 8821au; sudo modprobe 8821au

# 検証（3つとも通ること）
cat /sys/module/8821au/parameters/rtw_country_code       # JP
ip -br link show wlan1                                    # wlan1 が出る
iw phy $(cat /sys/class/net/wlan1/phy80211/name) info | grep -- '\* AP'
```

`rtw_country_code=JP` が無いと 5GHz で AP に拒否され、`rtw_power_mgnt=0` が無いと
4-way handshake を取りこぼして切断する。**どちらも省略できない。**

### 3.10 日本語入力の設定（#18）

**自動**: `sudo bash scripts/bootstrap-hub.sh 10`

**手動**（フェーズ失敗時）:
```bash
sudo apt-get install -y fcitx5 fcitx5-mozc fcitx5-frontend-gtk3 fcitx5-frontend-gtk4 \
    fcitx5-frontend-qt5 fcitx5-frontend-qt6 fcitx5-config-qt mozc-utils-gui fonts-noto-cjk

sudo sed -i 's/^XKBLAYOUT=.*/XKBLAYOUT="jp"/' /etc/default/keyboard
sudo setupcon      # コンソール側へ反映。デスクトップ側は再ログイン/再起動で反映される

im-config -n fcitx5          # ★ 現行機の ~/.xinputrc をコピーしないこと（下記）

mkdir -p ~/.config/fcitx5 && chmod 700 ~/.config/fcitx5
cat > ~/.config/fcitx5/profile <<'EOF'
[Groups/0]
Name=Default
Default Layout=jp
DefaultIM=mozc

[Groups/0/Items/0]
Name=keyboard-jp
Layout=

[Groups/0/Items/1]
Name=mozc
Layout=

[GroupOrder]
0=Default
EOF
chmod 600 ~/.config/fcitx5/profile
```

**ログアウト → 再ログインするまで日本語入力はできない。** labwc(Wayland) セッションでは
`GTK_IM_MODULE` 等を撒くのがセッション開始時の `im-launch` だからである。

再ログイン後、**実際に確認する**（設定しただけでは確かめたことにならない）:

```bash
env | grep -E 'GTK_IM_MODULE|QT_IM_MODULE|XMODIFIERS'   # fcitx が出ること
pgrep -a fcitx5                                          # fcitx5 -d が動いていること
```

- テキストエディタで「ひらがな」を変換入力できること
- **記号キーが刻印どおり入ること**（`@` `:` `_` など）。ずれている場合は `/etc/default/keyboard`
  の反映が不完全なので、`raspi-config` の *Localisation Options → Keyboard* で日本語配列を
  選び直して再起動する

fcitx5 が既に動いている状態で `profile` を書いた場合は、再ログインの代わりに `fcitx5 -r`
で読み直させてもよい。

> **現行機の `~/.xinputrc` をコピーしてはならない。** 中身は `run_im fcitx`（fcitx **4**）
> だが fcitx4 は入っておらず、im-config の auto フォールバックが偶然 fcitx5 を拾って
> 動いているだけの残骸である。新機では `im-config -n fcitx5` に生成させる。

### 3.11 保守用 WiFi の接続定義（#19）

**現行機の `/etc/NetworkManager/system-connections/` を丸ごとコピーしない。** 全SSIDの PSK が
平文で入っており、不要な古い接続も混ざるため。

**自動**: USB経路では `wifi-switch.conf` が無いためWiFi切替はスキップされる。
必要なら §3.2 で新機用に作成後、`sudo bash scripts/bootstrap-hub.sh 70` を実行する。
フェーズ70が `wifi-switch.conf` と
`secrets.env` から必要な分だけ作る。`warn` 行のランチャーは
`--warn-disconnect "$ADMIN_SSID"` を付ける（旧 `--away-from-f66` ではない）。

**手動**（フェーズ失敗時）: 接続ごとに 1 回だけ作る。
```bash
sudo nmcli connection add type wifi con-name "F660P-sDcS-A" ifname wlan0 \
    ssid "F660P-sDcS-A" \
    802-11-wireless-security.key-mgmt wpa-psk \
    802-11-wireless-security.psk "<secrets.env の WIFI_PSK_F66>" \
    connection.autoconnect yes
```

デスクトップの WiFi 切替は「**保存済みの接続へ切り替えるだけ**」なので、この登録が済むまで
アイコンを押しても失敗する。

### 3.12 コンテナの起動と常駐化（欠かせない最後の工程）

**自動**: `sudo bash scripts/bootstrap-hub.sh 60`

§0.5 の順序（USBイメージの用意またはネット接続中のビルド → 子AP → `/etc/presence-logger/`）
を満たしてから実行する。detector は compose profile `camera` の後ろなので、ハブの素の
`up -d` では起動しない。

**手動**（フェーズ失敗時）:

```bash
cd ~/projects/presence-logger
docker compose up -d --build mosquitto oracle-jdbc bridge
docker ps --format '{{.Names}}  {{.Status}}'      # 3つが Up であること
```

再起動しても復活するようにする。`scripts/install.sh` が置く systemd unit は
`WorkingDirectory=/opt/presence-logger` を指しているので、実ツリーへ向け直す drop-in が要る。

```bash
sudo HUB_MODE=1 REPO_DIR=~/projects/presence-logger \
    bash desktop/presence-tools/setup-autostart.sh
systemctl is-enabled presence-logger.service       # enabled
```

> `HUB_MODE=1` のときは `setup-autostart.sh` は `ExecStartPost=docker stop presence-detector`
> を**書かない**（ハブに detector は居ない）。カメラ付き親ではその行を書き、起動直後に
> detector を止める（検知は「工場WiFiに接続」で開始する設計）。

**フリート監視**（子の一覧・状況の確認、不要な子を一覧から外す）は、デスクトップの
「フリート監視」アイコン（フェーズ70 が置く）から使う。**常駐（`fleet-ui.service`）はさせない**:
アイコンを押すと `desktop/presence-tools/fleet-monitor.sh` が、待ち受けが無いときだけ
`fleet_ui.server` を起動して `http://localhost:8090` を開く。起動に失敗したときは画面に
理由とログの場所（`<リポジトリ>/logs/fleet-ui.log`）を出して終わる。

- **追加はここではしない。** 子を足す・移すのは「子をこのハブへ付ける」だけ。
- **「外す」は一覧から見えなくするだけで、子は止まらない。** 記録は届き続け、Oracle へも送られる。
  止めたいなら子の電源を切る／SD を抜く。外した子は `fleet/hidden_children.json`
  （Git 非追跡）に覚えておき、パイプライン監視にも出なくなる。付け直せば戻る。
  詳細と手で戻す方法は [`2026-11-04-fleet-monitor-link.md`](2026-11-04-fleet-monitor-link.md)。

### 3.13 デスクトップのアイコンを置く（現地オペレーターの入り口）

**この工程を飛ばすと、コンテナが動いていても現地で誰も操作できない。** §4 の完了確認は
これらのアイコンが動くことを前提にしている。

**自動**: `sudo bash scripts/bootstrap-hub.sh 70`

フェーズ70 が `desktop/launchers/` のテンプレート（`__TOOLS_DIR__` 等）から
実ホームへ埋める。`/home/pi/` を手で直す必要はない。

**手動**（フェーズ失敗時）:

```bash
cd ~/projects/presence-logger
DESK="$HOME/Desktop"
TOOLS="$DESK/presence-tools"
mkdir -p "$TOOLS" "$DESK/WiFi切替"

# 1. ツール本体
cp -r desktop/presence-tools/. "$TOOLS/"
cp desktop/wifi-switch/switch-wifi.sh "$DESK/WiFi切替/"
chmod +x "$TOOLS"/*.sh "$DESK/WiFi切替/switch-wifi.sh"

# 2. ランチャー（テンプレートの __TOOLS_DIR__ を自分の Desktop に置き換える）
#    HOME_SSID は site.env の値（切断アイコンの戻り先）
HOME_SSID="$(grep -E '^HOME_SSID=' site.env | cut -d= -f2-)"
for f in desktop/launchers/*.desktop; do
    sed -e "s|__TOOLS_DIR__|$TOOLS|g" -e "s|__HOME_SSID__|$HOME_SSID|g" \
        "$f" > "$DESK/$(basename "$f")"
done
chmod +x "$DESK"/*.desktop
```

自動配置では信頼設定を試みる。手動配置などで起動できない場合はアイコンを右クリックして「**信頼して実行**」を選ぶ（Raspberry Pi OS の既定動作）。

**置かれるもの**

| アイコン | 実体 | sudo | ハブでの動作 |
|---|---|---|---|
| 工場WiFiに接続 | `connect-factory-wifi.sh` | 要 | 工場網へ接続。**カメラ無しなので検知は始まらない** |
| 工場WiFiを切断 | `disconnect-factory-wifi.sh` | 要 | `HOME_SSID` へ戻す |
| 記録モニタ | `watch-records.sh` | 不要 | bridge の書込ログを流す |
| 直近30件の記録 | `show-recent-records.sh` | 不要 | JDBCサイドカー経由で Oracle を SELECT |
| パイプライン監視 | `pipeline-monitor.sh` | 不要 | 子Pi→MQTT→inbox→Oracle を1画面で追う |
| 子をこのハブへ付ける | `setup-children-wizard.sh` | 一部 | 既存の子の引っ越し / 新しい子の登録（会話形式） |
| 子SDをこのハブ用にする | `prepare-child-sd.sh` | 要 | 子SDへこのハブ用の設定を配置 |
| WiFi切替（設定した場合のみ `WiFi切替/` 内） | `switch-wifi.sh` | 要 | §3.11 で nmcli プロファイルを作った接続だけ。`warn` 行は `--warn-disconnect <ADMIN_SSID>`（旧 `--away-from-f66` ではない） |

**ハブ構成（カメラ無し）での注意 3 点**

1. **「接続」を押しても検知は始まらない。** 元々は接続と同時に detector コンテナを起動する
   設計だが、ハブには detector が無い。記録は子Pi から届く。
2. **「記録モニタ」は bridge のログだけを表示する。** detector のログは存在しない。
3. **「直近30件」の絞り込み既定値は「すべて」にする。** 既定では親自身の局番で絞るが、ハブの
   局番は placeholder なので、そのまま Enter を押すと**常に0件**になる。プロンプトで `*` を
   入力するか、`site.env` に `HUB_MODE=1` を設定しておく。

> **`HUB_MODE=1` を `site.env` に入れておくこと。** 上記 1〜3 はこの値で自動的に切り替わる。
> 入れ忘れると、存在しない detector を掴もうとしてエラーになる。

**確認**

```bash
ls ~/Desktop/*.desktop
# WiFi切替は wifi-switch.conf を作ってフェーズ70を再実行した場合のみ置かれる
# 「子をこのハブへ付ける」と「フリート監視」があること（旧「フリート管理」は消えている）
```

### 3.14 運用上の注意（新機で最初に踏みやすい罠）

- **`children.conf` は Git 追跡ファイル。** 子を登録すると作業ツリーが汚れ、
  `scripts/deploy-parent.sh` が「作業ツリーに未コミット変更があります」で**実行を拒否する**。
  子を登録したら `git add fleet/children.conf && git commit` してから親の更新を行う。
- **「旧親から移す」は、旧親の名簿から子を外す。**
  旧親から移す道（**いまはメニューから外してある**）は、子がこのハブの AP に現れて送り先を揃えたあと、
  (1) このハブの `fleet/children.conf` に子の行を足し、(2) **旧親の `fleet/children.conf` から、SSH で子の行を消す**
  （`fleet_ui/migrate.py` の `take_child`）。完了メッセージにはこのことが出ない。
  恒久的な引っ越しなら意図どおりだが、**試しに移して戻す**ときは、戻したあとも旧親の名簿から
  外れたままになり、次のことが起きる: `scripts/fleet-status.sh` と `scripts/deploy-fleet.sh` の対象から
  その子が**黙って漏れる**（到達不能とも表示されない）／旧親の `git status` に `fleet/children.conf` の
  変更が出て、上の項目のとおり `deploy-parent.sh` が実行を拒否する。
  - **正しい戻し方**: メニューに旧親の道があった版では、元のハブで「子をこのハブへ付ける」からその道を選び、旧親には**いま子がいるハブ**を
    指定して**逆向きに移す**。名簿の足し引きも自動で行われる。元のハブに `.kit/ap-join.env` が
    必要（無いと「AP のパスワードが読めません」で止まる。作り方は §3.7 の末尾の注意を参照。
    ウィザードを通さずに作った親には最初から無い）。
  - 手で戻したときは、**元のハブの `fleet/children.conf` に子の行を書き足す**。
  - どちらでも、戻したあとに `git status`（`fleet/children.conf` が変更なしに戻っているか）と
    `scripts/fleet-status.sh`（その子が一覧に出るか）を確かめる。
  - 旧親の名簿を書き換えるのは、メニューから外した旧親の道だけ。SD 経由（1 → 1）、AP からの取り込み（1 → 2）、
    新しい子の登録（2）は、新しいハブの名簿に足すだけで、旧親の名簿は変わらない
    （移した子を旧親の名簿から外すなら手で消す）。
- **既存の子が1台でも到達不能だと、未登録の候補を出さない。** これは仕様である
  （稼働中の子がIPドリフトで「未登録の端末」に見えたとき、本番機を誤って再プロビジョニング
  しないための保護）。引っ越し中は **「子をこのハブへ付ける」→ 既存の子を移す** を使う。
- **AP の装置名は環境変数 `AP_DEV`（既定 `wlan1`）。** 新機でドングルが `wlan0` として
  現れると**子が1台も表示されない**。`ip -br link` で確認すること。値は呼び出しのたびに
  読む（`fleet_ui.discovery.current_ap_dev`）ので、`AP_DEV=wlan0` を渡せばその場で効く。
  `site.env` の `AP_IF` とは**自動同期しない**ため、常駐させる場合は
  `fleet_ui/systemd/fleet-ui.service` の `Environment=AP_DEV=...` を `AP_IF` に揃える。
  デスクトップの「フリート監視」から起動する場合は、`fleet-monitor.sh` が `site.env` の `AP_IF` を
  `AP_DEV` として渡すので揃える必要はない（`AP_DEV` を既に設定してあればそれを優先する）。

### 3.15 中継経由での実機検証で判明した罠（2026-09-25、2台目ハブで実施）

コピー元のラズパイと並べて動かす2台目を、**コピー元自身の子AP(`presence-hub`)をリモート作業の中継に使って**
セットアップしたときに実際に踏んだ罠。工場網が使える現場では起きないものと、
どの現場でも起きうるものが混ざっている。

- **USBキットはビルド時刻より後の修正を含まない。** `pack-hub-usb.sh` はその時点の
  作業ツリーをそのままコピーする。キットを作った**後**に `scripts/bootstrap/` を
  直したなら、キットは古いままである(例: キットが16:49作成、修正コミットが17:15〜)。
  `preflight-new-hub.sh` のような新設ファイルも同様に、キット作成後に足したものは
  載らない。**キットを使う前に、キットの `.kit/origin.env` の作成時刻と
  `git log --oneline scripts/bootstrap/` の最新コミット時刻を突き合わせる。**
  古ければ `rsync -av scripts/bootstrap/ 新機:~/projects/presence-logger/scripts/bootstrap/`
  で該当ファイルだけ上書きしてから再開する。

- **`docker-ce` が既にある機体では、フェーズ20は `docker.io` を要求しない**
  （`scripts/bootstrap/20-base-packages.sh` の `base_docker_packages()` が
  `dpkg-query` で検出し、検出時は何もしない設計）。これは衝突を避ける正しい動作だが、
  **「新しい修正版のDocker導入経路(`docker.io`)を実際に通しで検証したい」場合は
  無効化してしまう**(古い `docker-ce` がそのまま残るだけで終わる)。検証目的で
  まっさらにしたいときは、フェーズ20を回す前に手動で purge する。

  ```bash
  sudo systemctl stop docker containerd
  sudo apt-get purge -y docker-ce docker-ce-cli docker-ce-rootless-extras \
      docker-buildx-plugin docker-compose-plugin containerd.io
  sudo apt-get autoremove -y
  sudo rm -rf /var/lib/docker /var/lib/containerd /etc/docker
  ```

- **「増設」時の `AP_GW_IP` は、現場によっては同じ `10.42.0.1` のままで構わない
  （§3.1 参照、各APは孤立したホットスポットなので通常は衝突しない）。ただし
  中継に「別のハブの子AP」を使っている間だけ、話が変わる。** 新機の wlan0 が
  中継先ハブの子APに `10.42.0.0/24` の一員として繋がっている状態で、新機自身の
  wlan1 も既定の `10.42.0.1/10.42.0.0/24` で子AP を起動すると、**中継先ハブの
  アドレス(`10.42.0.1`)を新機自身のwlan1が名乗ってしまい**、新機は「10.42.0.1宛の
  通信は自分宛」と誤認して中継が切れる（wifiの関連付け自体は生きたまま、
  ping/SSHだけ通らなくなる。`iw dev <if> station dump` で確認できる。診断用）。
  **フェーズ50が AP を起動する前にこの重なりを検出して止め**、重なっている接続と
  空き候補（例: `10.42.1.1`）を表示する（`--force` / `AP_FORCE=1` でも越えない）。
  ハブ初期設定ウィザードも、重なるときだけ候補を聞く。
  止まったら次のどちらか:
  作業を工場網へ切り替えてからやり直す／`site.env` の `AP_GW_IP` を候補に変えて
  `bootstrap-hub.sh 50 70` から再開する。別値にしても、この機械の他の接続と重なれば
  同じ事故になるので、値ではなく**重なり**を検出している。
  本物の工場網ごしに作業する現場では、この衝突自体が発生しない。
  AP を起動した**後**に wlan0 が別ハブの子AP へ自動で繋ぎ直すと、同じ事故が後から起きる
  （フェーズ50では防げない）。**中継用に作った `presence-hub` 等のプロファイルは、作業後に
  `sudo nmcli connection modify <NAME> connection.autoconnect no` で自動接続を切る。**

- **子の `presence-hub-join`（SD/付け替えで書いたプロファイル）の SSID/PSK が引用符つきで
  書かれていると、子は一度も繋ぎに行かない**（NetworkManager は引用符を特別扱いせず、
  引用符込みの名前の AP を探し続けるため）。見分け方:
  `sudo grep -E '^(ssid|psk)="' /etc/NetworkManager/system-connections/presence-hub-join.nmconnection`
  （出力があれば旧書式）。稼働中の子は「子をこのハブへ付ける」を再実行すれば上書きで直る。
  一度も繋がらず孤立した子は、SD 経路（`prepare-child-sd.sh`）でしか直せない。
  `python3 -m fleet_ui.child_cli align` は子の現状を報告するだけで、引用符つきを修復しない。

- **古い NetworkManager 接続プロファイルが `wlan1` を先に掴むことがある。**
  以前の作業で繋いだ無関係なWiFi(モバイルルータのテザリング等)が
  `autoconnect: yes` のまま残っていると、フェーズ50が作った子AP用プロファイルより
  先に自動接続し、子APが永久に起動できない。`nmcli -t -f NAME,DEVICE,AUTOCONNECT
  connection show` で `wlan1` に紐づく余計な接続がないか確認し、要らないものは
  `sudo nmcli connection delete <NAME>` で消してから子APを起動し直す。

- **上記いずれの現象も「動いているように見えて実は無反応」という形で現れる。**
  `nmcli connection up` 自体は成功と返る。ARP/wifiの関連付けも生きたまま。
  変わるのは ping・SSH だけ。**「起動できた」と「疎通できる」は別物として、
  必ず疎通側で確認する**([[project-silent-success-pattern]] と同型)。

---

## 4. 完了確認

新機で次が全て通ること（詳細は設計書 §10 の受入基準）。

```bash
# 日本語入力（再ログイン後）
env | grep -E 'GTK_IM_MODULE|XMODIFIERS'      # fcitx が出る

# ドングルと子AP
ip -br link show wlan1
nmcli -t -f DEVICE,STATE,CONNECTION device | grep wlan

# 子Pi
scripts/fleet-status.sh                        # exit 0（1=STA_NO重複 / 2=検査不能）

# コンテナ（detector が居ないこと）
docker ps --format '{{.Names}}  {{.Status}}'

# フリート監視は常駐させない(アイコンを押したときだけ起動)。子の付け替えは「子をこのハブへ付ける」
```

`fleet-status.sh` の **`2` を `0` と混同しないこと**。「安全」ではなく「確かめられていない」
を意味する。

---

## 5. 秘密情報の取り扱い（厳守）

- `secrets.env` の値を **Git・コミットメッセージ・ログ・チャット・チケットに書かない**
- 新機へは**画面表示 → 手入力**で運ぶ。scp / メール / 共有フォルダを経由させない
- 一時ファイルに書き出した場合は `shred -u` で消す
- `site.env` と `wifi-switch.conf` は `.gitignore` 済みだが、**コミット前に `git status` で
  混入していないことを確認する**
