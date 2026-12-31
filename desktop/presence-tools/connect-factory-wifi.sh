#!/usr/bin/env bash
# connect-factory-wifi.sh
# 工場WiFi(site.env の FACTORY_SSID)に接続して、繋ぎっぱなしで記録を続ける。
#   - 自動接続はしない（このファイルを実行したときだけ繋ぐ）
#   - 60秒で戻る live テスト(live_himereap_run.sh)とは違い、自動で元に戻さない
#   - 戻すときは Desktop の disconnect-factory-wifi.sh を実行
#   - 工場網に使う無線は「内蔵 Wi-Fi(ドライバ brcmfmac)」、子Pi用 AP は「それ以外(USBドングル)」。
#     wlan0/wlan1 の名前では決めない(再起動で入れ替わることがあるため)。
#     どの無線を使うかは接続前に表示する。見つからなければ止まる(別の無線へ黙って落とさない)。
#   - --dry-run: 何も変更せず、使う無線と実行予定だけ表示する(root 不要)
#
# 拠点ごとの名前(工場WiFi・DB名・NTP・AP)は site.env が唯一の出どころ。
# ここには書かない。site.env が読めない/FACTORY_SSID が決まらないときは理由を出して止まる。
# PSK はこのファイルには書かない。実行時に root で secrets.env から読む。
set -uo pipefail

# 定数（site.env で上書きされうる値は main で再設定する）
HOLD=0
BOOT_MODE=0
PROFILES_YAML="${PROFILES_YAML:-/etc/presence-logger/profiles.yaml}"
SECRETS_ENV="${SECRETS_ENV:-/etc/presence-logger/secrets.env}"
CONN_NAME="${CONN_NAME:-}"                           # nmcli 接続名。空なら main で FACTORY_SSID から作る
# HUB_MODE は main で site_names_load の「後」に既定値(0)を入れる。ここで先に入れると
# 環境変数扱いになり、site.env の HUB_MODE=1 が読み飛ばされる(関数側は ${HUB_MODE:-0} で読む)。

say(){ printf '%s\n' "$*"; }
finish(){ [[ "$HOLD" == 1 ]] && { echo; read -rp 'Enterキーで閉じる... ' _; }; exit "${1:-0}"; }

detector_start() {
    [ "${HUB_MODE:-0}" = "1" ] && { say "■ ハブ構成のため検知(detector)は起動しません"; return 0; }
    if [ "$(docker container inspect --format '{{.State.Running}}' presence-people-counter 2>/dev/null || true)" = true ]; then
        say "■ 人数計測がカメラを使用中のため既存検知は起動しません"
        return 0
    fi
    say "    検知を開始します（detector 起動中...）"
    if docker start presence-detector >/dev/null 2>&1; then return 0; fi
    local repo="${PRESENCE_REPO:-/home/pi/projects/presence-logger}"
    if [ -f "$repo/.portable-role" ]; then
        # A portable release already contains the selected module image. Starting
        # this producer must not recreate the broker or fetch a model from the network.
        docker compose --project-directory "$repo" -f "$repo/docker-compose.yml" \
            up -d --no-build --pull never --no-deps detector >/dev/null 2>&1 \
            && return 0
    else
        docker compose --project-directory "$repo" up -d detector >/dev/null 2>&1 && return 0
    fi
    say "    ⚠ detector の起動に失敗（docker を確認してください）"
    return 1
}

# 子Pi用 AP の接続名はフェーズ50 が作る <AP_SSID>-ap。2台目以降は
# presence-hub-ap ではない(例 raspberrypi5-2-hub-ap)。AP_SSID が取れない旧機だけ
# 従来の presence-hub。
# AP は AP 側の無線(ドングル)で起動する。接続名 AP_CONN と無線 AP_IF は main で決める。
# 無線を明示するのは、NetworkManager に任せると内蔵(工場網側)へ載せることがあるため。
hub_ap_up() {
    local conn="${AP_CONN:-${AP_SSID:-presence-hub}-ap}"
    if [[ -n "${AP_IF:-}" ]]; then
        nmcli connection up "$conn" ifname "$AP_IF" >/dev/null 2>&1
    else
        nmcli connection up "$conn" >/dev/null 2>&1
    fi
}

main() {
    # 引数は sudo で再実行する前に読む(--dry-run は root 不要にするため)。
    DRY_RUN=0
    for _a in "$@"; do
        case "$_a" in
            --boot) BOOT_MODE=1 ;;
            --hold) HOLD=1 ;;       # デスクトップ起動時に最後で一時停止する
            --dry-run) DRY_RUN=1 ;; # 何も変更せず、使う無線と予定だけ表示する
        esac
    done

    # root で実行（nmcli と secrets.env(0600) の読み取りに必要）。
    # pi で起動されたら sudo で同じ引数のまま再実行する（パスワードを聞かれる）。
    if [[ $EUID -ne 0 && "$DRY_RUN" != 1 ]]; then
        exec sudo bash "$0" "$@"
    fi

    # このツールは ~/Desktop/presence-tools へコピーされ、リポジトリの外から動く。
    # Wi-Fi の役割判定 lib と site.env はリポジトリ側にあるので、探して読む。
    # shellcheck source=desktop/presence-tools/_find-repo.sh
    source "$(dirname "${BASH_SOURCE[0]}")/_find-repo.sh"
    PRESENCE_REPO="$(presence_repo_dir)" || finish 1
    # shellcheck source=scripts/lib/wifi-role.sh
    source "$PRESENCE_REPO/scripts/lib/wifi-role.sh"

    # 拠点ごとの名前は site.env から取る。ツールはデスクトップへコピーされてリポジトリの外から
    # 動くので、リポジトリを探してからその site.env を読む。読めなければここで止まる。
    # (FACTORY_IF / AP_IF も site.env から読む。環境変数の指定が最優先)
    # shellcheck source=scripts/lib/site-names.sh
    source "$PRESENCE_REPO/scripts/lib/site-names.sh"
    _SITE_ENV="${PRESENCE_SITE_ENV:-$PRESENCE_REPO/site.env}"
    site_names_load "$_SITE_ENV" || true
    site_names_require_factory "$_SITE_ENV" "$PROFILES_YAML" || finish 1
    HUB_MODE="${HUB_MODE:-0}"

    PROFILE_NAME="${PROFILE_NAME:-$FACTORY_SSID}"  # = profiles.yaml のキー = 実SSID
    CONN_NAME="${CONN_NAME:-$FACTORY_SSID}"
    if [ -f "$PRESENCE_REPO/.portable-role" ]; then
        CONN_NAME=presence-logger-factory
        _factory_owner="$PRESENCE_REPO/.kit/factory-nm-uuid"
        _factory_uuid="$(nmcli -g connection.uuid connection show "$CONN_NAME" 2>/dev/null || true)"
        if [ -n "$_factory_uuid" ] && { [ ! -f "$_factory_owner" ] || [ "$(cat "$_factory_owner")" != "$_factory_uuid" ]; }; then
            say '既存の同名接続があります。変更せず中止します'; finish 1
        fi
        _ap_owner="$PRESENCE_REPO/.kit/ap-nm-uuid"
        _ap_uuid="$(nmcli -g connection.uuid connection show "${AP_SSID:-presence-hub}-ap" 2>/dev/null || true)"
        if [ -n "$_ap_uuid" ] && { [ ! -f "$_ap_owner" ] || [ "$(cat "$_ap_owner")" != "$_ap_uuid" ]; }; then
            say '既存の同名AP接続があります。変更せず中止します'; finish 1
        fi
    fi
    AP_GW="${AP_GW_IP:-10.42.0.1}"                 # NM の共有モード(AP)が配る既定のゲートウェイ

    # --- 使う無線を決める(名前でなくドライバ。決められなければここで止まる)---
    # FACTORY_IF / AP_IF は指定値(auto や空もある)なので、実名は別の変数で受けてから入れ直す。
    _f="$(wifi_role_factory)" || finish 1
    _a="$(wifi_role_ap)" || finish 1
    AP_CONN="${AP_SSID:-presence-hub}-ap"   # 子Pi用 AP の接続名(フェーズ50 が作る。2台目以降は別名)
    wifi_role_show "$_f" "$_a"
    FACTORY_IF="$_f"; AP_IF="$_a"
    if _cur_ap="$(wifi_role_ap_binding "$AP_CONN")"; then
        say "AP の接続 $AP_CONN の今の割当: ${_cur_ap:-(なし)}"
        if [[ "$_cur_ap" == "$AP_IF" ]]; then
            _step1="① AP の割当はそのまま($AP_IF)"
        else
            _step1="① $AP_CONN を $AP_IF へ付け替え(AP を一時停止)"
        fi
        _have_ap=1
    else
        say "AP の接続 $AP_CONN の今の割当: (接続が見つかりません)"
        _step1="① ✖ AP の接続 $AP_CONN がありません(フェーズ50 で作られます)"
        _have_ap=0
    fi
    say "予定: $_step1"
    say "      ② $PROFILE_NAME を $FACTORY_IF で接続"
    say "      ③ AP を $AP_IF で起動"
    if [[ "$DRY_RUN" == 1 ]]; then
        say "(--dry-run のため何も変更しません)"
        finish $(( _have_ap == 1 ? 0 : 1 ))
    fi
    say ""

    # (使う無線の判定と --dry-run の後で決める。無線が決まらないときは先にその理由を出して止まる)
    # dual-WiFi: 工場宛(Oracle/DNS/NTP)のサブネットだけ工場側(内蔵)経由にする。
    # デフォルト経路とインターネットDNSはドングル側に残すため、ここでは
    # 工場GWをデフォルトにせず、サブネットだけ個別ルートにする。
    # site.env の FACTORY_SUBNETS(無ければ ORACLE_HOST・FACTORY_DNS・SNTP_SERVERS から作る)。
    FACTORY_SUBNETS="$(site_names_factory_subnets)" || {
        say "FAIL: 工場宛のサブネットを決められません(site.env の FACTORY_SUBNETS を書いてください)"
        finish 1
    }

    # --- profiles.yaml + secrets.env から接続情報を取得（PSKは画面に出さない）---
    declare -A PCFG
    raw="$(python3 - "$PROFILES_YAML" "$PROFILE_NAME" "$SECRETS_ENV" <<'PY'
import os, sys, yaml, re
profiles_path, name, secrets_path = sys.argv[1], sys.argv[2], sys.argv[3]
if os.path.isfile(secrets_path):
    with open(secrets_path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            os.environ.setdefault(k.strip(), v.strip())
_var = re.compile(r"\$\{([^}]+)\}")
def expand(v):
    if isinstance(v, str): return _var.sub(lambda m: os.environ.get(m.group(1), ""), v)
    if isinstance(v, dict): return {k: expand(x) for k, x in v.items()}
    if isinstance(v, list): return [expand(x) for x in v]
    return v
data = yaml.safe_load(open(profiles_path))
p = expand((data.get("profiles") or {}).get(name) or {})
if not p:
    print(f"ERR no such profile: {name}", file=sys.stderr); sys.exit(2)
w = p.get("wifi") or {}; s = w.get("static_ipv4") or {}
def emit(k, v): print(f"PCFG[{k}]={str(v)!r}")
emit("psk", w.get("psk", ""))
emit("hidden", "yes" if w.get("hidden") else "no")
emit("ip", s.get("address", ""))
emit("gw", s.get("gateway", ""))
emit("dns", " ".join(s.get("dns") or []))
emit("service", (p.get("oracle") or {}).get("service_name", ""))
PY
    )" || { say "FAIL: profiles.yaml を読めませんでした"; finish 1; }
    eval "$raw"

    [[ -n "${PCFG[psk]:-}" ]] || { say "FAIL: 工場WiFiのパスワードが取れません（profiles.yaml の psk が指す値が secrets.env にありません）"; finish 1; }
    DB_NAME="${ORACLE_SERVICE:-${PCFG[service]:-}}"; DB_NAME="${DB_NAME:-Oracle}"
    NTP_NAME="${SNTP_SERVERS:-工場NTP}"
    [[ -n "${PCFG[ip]:-}"  ]] || { say "FAIL: 静的IPが profiles.yaml にありません"; finish 1; }

    # --- AP の割当が工場側(内蔵)に載っていれば、先に AP 側(ドングル)へ付け替える ---
    wifi_role_rebind_ap "$AP_CONN" "$AP_IF" || finish 1

    # --- 失敗時に戻れるよう、工場側の無線の今の接続を覚えておく ---
    # (先頭のアクティブ接続だと、AP を拾って戻し先を誤る。AP は戻し先にしない)
    PREV="$(nmcli -g GENERAL.CONNECTION device show "$FACTORY_IF" 2>/dev/null | head -1)"
    [[ "$PREV" == "--" || "$PREV" == "$AP_CONN" ]] && PREV=""
    say "現在の接続: ${PREV:-(なし)}"
    say "→ $PROFILE_NAME に切り替えます（繋ぎっぱなし）"
    say ""

    # --- 規制ドメインを JP に（隠しSSIDのチャンネル用。起動時は 00 に戻るため毎回設定）---
    iw reg set JP 2>/dev/null || true

    # Auto retry can reuse the already established factory connection.
    if [[ "$BOOT_MODE" == 1 && "$PREV" == "$CONN_NAME" ]] \
        && nmcli -g IP4.ADDRESS device show "$FACTORY_IF" | grep -Fxq "${PCFG[ip]}"; then
        say "工場WiFiに接続済み。準備確認を再試行します。"
    else
        # --- 永続 nmcli プロファイルを作り直す（autoconnect no）---
        if nmcli -t -f NAME connection show | grep -Fxq "$CONN_NAME"; then
            nmcli connection delete "$CONN_NAME" >/dev/null 2>&1 || true
        fi
        # dual-WiFi 用の個別ルート文字列を組み立てる（"<subnet> <gw>, ..."）。
        ROUTES=""
        for _net in $FACTORY_SUBNETS; do
            ROUTES="${ROUTES:+$ROUTES, }$_net ${PCFG[gw]}"
        done

        nmcli connection add type wifi con-name "$CONN_NAME" ifname "$FACTORY_IF" \
            ssid "$PROFILE_NAME" \
            802-11-wireless.hidden "${PCFG[hidden]}" \
            802-11-wireless-security.key-mgmt wpa-psk \
            802-11-wireless-security.psk "${PCFG[psk]}" \
            ipv4.method manual \
            ipv4.addresses "${PCFG[ip]}" \
            ipv4.gateway "" \
            ipv4.never-default yes \
            ipv4.routes "$ROUTES" \
            ipv4.dns "" \
            ipv4.ignore-auto-dns yes \
            ipv6.method disabled \
            connection.autoconnect no >/dev/null \
            || { say "FAIL: nmcli 接続の作成に失敗"; finish 1; }

        if [ -f "$PRESENCE_REPO/.portable-role" ]; then
            nmcli -g connection.uuid connection show "$CONN_NAME" > "$_factory_owner" || finish 1
        fi
        # --- 接続（隠しSSID＋5GHzはスキャン/associationが遅いので長めに待つ）---
        say "接続中...（隠しSSID/5GHz のため最大45秒）"
        nmcli --wait 45 connection up "$CONN_NAME" >/dev/null 2>&1 || true

    fi

    # up がタイムアウトを返しても直後に association 完了することがあるため、実状態を
    # 最大20秒ポーリングする。dual-WiFi では複数SSIDが同時にactiveなので「先頭の
    # アクティブSSID」では誤判定する → この接続(CONN_NAME)自身がactiveかで判定する。
    connected="no"
    for _i in $(seq 1 20); do
        if nmcli -t -f NAME connection show --active 2>/dev/null | grep -Fxq "$CONN_NAME"; then
            connected="yes"; break
        fi
        sleep 1
    done

    if [[ "$connected" == "yes" ]]; then
            # まず時刻同期（工場NTP へ即時同期させ、最大15秒待つ）
            say "    時刻同期中（NTP $NTP_NAME）..."
            systemctl restart systemd-timesyncd 2>/dev/null || true
            synced="no"
            for _i in $(seq 1 15); do
                [[ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" == "yes" ]] && { synced="yes"; break; }
                sleep 1
            done
            if [[ "$synced" == "yes" ]]; then
                say "    ✅ 時刻同期 完了（$(date '+%Y-%m-%d %H:%M:%S')）"
            else
                say "    ⚠ 時刻同期はまだ完了していません"
                [[ "$BOOT_MODE" == 1 ]] && finish 1
            fi
            # 子ラズパイ用の独自WiFi(AP)を起動し、子PiのMQTT書き込みを受けられるようにする
            PROJ="$PRESENCE_REPO"
            say "    子Pi用 AP(${AP_SSID:-presence-hub}) を $AP_IF で起動中..."
            if hub_ap_up; then
                say "    ✅ AP ${AP_SSID:-presence-hub} 起動（子Pi=${AP_GW%.*}.x / このPi=$AP_GW）"
                # AP が上がってから、子Pi向けに mosquitto を公開（hub override）
                if [[ "$BOOT_MODE" == 1 ]]; then
                    # The standard service uses the configured AP_GW_IP and all hub services.
                    if ! systemctl start presence-logger.service \
                        || ! (cd "$PROJ" && python3 scripts/start_stack.py --timeout 60); then
                        say "    ⚠ 親機サービス起動失敗"
                        finish 1
                    fi
                    healthy=no
                    for _i in $(seq 1 30); do
                        if [[ "$(docker inspect -f '{{.State.Health.Status}}' presence-bridge 2>/dev/null)" == healthy ]] \
                            && timeout 5 docker compose --project-directory "$PROJ" exec -T mosquitto \
                                mosquitto_sub -h 127.0.0.1 -t presence/healthcheck -E >/dev/null 2>&1; then
                            healthy=yes; break
                        fi
                        sleep 1
                    done
                    [[ "$healthy" == yes ]] || { say "    ⚠ MQTT/bridge が未準備"; finish 1; }
                    say "    ✅ MQTT・bridge 準備完了"
                elif (cd "$PROJ" && python3 scripts/start_stack.py --timeout 60) >/dev/null 2>&1; then
                    say "    ✅ MQTT を子Piへ公開（$AP_GW:1883）→ 子Pi書き込みは bridge が $DB_NAME へ送信"
                else
                    say "    ⚠ mosquitto の子Pi公開に失敗（docker を確認）"
                fi
            else
                say "    ⚠ AP ${AP_SSID:-presence-hub} を起動できません（先に setup-dongle-ap.sh を実行）"
                [[ "$BOOT_MODE" == 1 ]] && finish 1
            fi
            # 次に検知を開始（detector コンテナ起動 = カメラ取得＋ENTER/EXIT判定）
            # ハブ(HUB_MODE=1)では detector_start が起動をスキップする。
            detector_start || { [[ "$BOOT_MODE" == 1 ]] && finish 1; }
            say ""
            say "===================================================="
            if [ "$HUB_MODE" = "1" ]; then
                say " ✅ 工場WiFi 接続＋AP起動＋時刻同期を開始しました"
            else
                say " ✅ 工場WiFi 接続＋AP起動＋時刻同期＋検知を開始しました"
            fi
            say "    工場 : $PROFILE_NAME ($FACTORY_IF)    IP : ${PCFG[ip]}"
            say "    子Pi : ${AP_SSID:-presence-hub} ($AP_IF)     IP : $AP_GW"
            say "===================================================="
            say ""
            if [ "$HUB_MODE" = "1" ]; then
                say " ・子ラズパイは ${AP_SSID:-presence-hub} に接続し MQTT($AP_GW)へ書き込み"
                say "   → bridge が $DB_NAME へ送信します。"
            else
                say " ・このPiの detector がカメラ判定 → bridge が $DB_NAME に記録。"
                say " ・子ラズパイは ${AP_SSID:-presence-hub} に接続し MQTT($AP_GW)へ書き込み"
                say "   → bridge が $DB_NAME へ送信します。"
                say " （カメラ起動に数秒・最初のMERGEまで最大5秒）"
                say " 通信が一時的に切れても検知は継続し、復旧後にまとめて記録されます。"
            fi
            say ""
            say " ◆ 記録確認:  Desktop の「記録モニタ」"
            say " ◆ 停止:      Desktop の「工場WiFiを切断」（工場・AP・検知を停止）"
            finish 0
    fi

    say ""
    say " ❌ $PROFILE_NAME に繋がりませんでした（電波圏外の可能性）。"
    _mac="$(wifi_if_mac "$FACTORY_IF")" || _mac="?"
    say "    拒否(ASSOC-REJECT)の場合は、工場APが内蔵の MAC $_mac を許可しているか確認してください。"
    # 子Pi用 AP は子Piのためにドングルで必ず戻す。そのあと工場側の無線を元の接続へ戻す。
    hub_ap_up || true
    if [[ -n "$PREV" ]]; then
        say "    元の接続「$PREV」に戻します..."
        nmcli connection up "$PREV" ifname "$FACTORY_IF" >/dev/null 2>&1 || true
    else
        nmcli device connect "$FACTORY_IF" >/dev/null 2>&1 || true
    fi
    finish 1
}

[[ "${BASH_SOURCE[0]}" == "$0" ]] && main "$@"
