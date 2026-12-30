#!/usr/bin/env bash
# deploy-child.sh — 親(このPi 5)で実行。子(Zero2)へアプリを配布する。
#
#   リポジトリ child/ を「正」として、子の ~ 直下へ rsync し、systemd を再起動する。
#   配布 → ヘルスチェック → 失敗なら自動ロールバック。
#   runtime 状態(send_target_state.json / logs 等)は一切触らない。
#
# 使い方:
#   scripts/deploy-child.sh                      # コード + systemd unit を配布（既定）
#   scripts/deploy-child.sh --with-shared-config # フリート共通設定も配布
#   scripts/deploy-child.sh --dry-run            # 何を送るかだけ表示（変更なし）
#   scripts/deploy-child.sh --no-rollback        # 失敗しても自動復元しない
#
# 機体固有設定(id_names/threshold/recognition/save/model/crop)は *配布しない*。
# 子のWeb UIで設定する端末の状態であり、配布すると現場の設定を無警告で壊すため。

set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/deploy-common.sh
source "$HERE/lib/deploy-common.sh"

WITH_SHARED=0; DRY_RUN=0; ROLLBACK=1
for a in "$@"; do case "$a" in
  --with-shared-config) WITH_SHARED=1 ;;
  --code-only)   ;;  # 非推奨: 既定と同義。既存手順を壊さないため受理のみする
  --dry-run)     DRY_RUN=1 ;;
  --no-rollback) ROLLBACK=0 ;;
  # 冒頭コメントを最初の空行まで出す。行番号を固定しないので、
  # コメントを増減しても -h がソースを漏らさない。
  -h|--help)     sed -n '2,/^$/p' "$0"; exit 0 ;;
  *) die "unknown arg: $a" ;;
esac; done

CHILD_SRC="$REPO_DIR/child"
[ -d "$CHILD_SRC" ] || die "child/ が無い（先に取り込みが必要）: $CHILD_SRC"

# 配布対象を決める（機体固有設定は決して含めない）
files=("${CHILD_CODE_FILES[@]}")
[ "$WITH_SHARED" -eq 0 ] || files+=("${CHILD_SHARED_CONFIG_FILES[@]}")

# ローカルに全ファイルが揃っているか
for f in "${files[@]}"; do [ -f "$CHILD_SRC/$f" ] || die "child/$f が無い"; done

TS="$(date +%Y%m%d-%H%M%S)"
log "子アプリ配布 (tag=$TS, files=${#files[@]}, with_shared=$WITH_SHARED, dry_run=$DRY_RUN)"

# 配布元。共通設定を配るときだけ一時ディレクトリへ複製し、send_target_config.json の
# host を「このハブの AP_GW_IP」に書き換えたものを配る。リポジトリの child/ は 10.42.0.1 を
# 持つので、そのまま配ると非既定ハブの子の host が既定に戻り、カメラ内蔵の送信が黙って止まる。
# host はフリート共通ではなく「どのハブの AP にいるか」で決まる値。
# (子の child-csv-to-mqtt の MQTT_HOST は systemd drop-in なので、この配布は触らない)
# 注: 共通ファイルの上書きは子の password も空にする(既存の別問題。今回は範囲外)。
SRC_DIR="$CHILD_SRC"
if [ "$WITH_SHARED" -eq 1 ]; then
  HUB_GW="$(hub_ap_gw_ip "$REPO_DIR")" || die "site.env の AP_GW_IP を確認してください"
  SRC_DIR="$(mktemp -d)"; trap 'rm -rf "$SRC_DIR"' EXIT
  ( cd "$CHILD_SRC" && cp -a "${files[@]}" "$SRC_DIR/" )
  render_send_target_host "$SRC_DIR/send_target_config.json" "$HUB_GW" \
    || die "send_target_config.json の host を書き換えられません"
  ok "send_target_config.json の host = $HUB_GW (このハブの AP_GW_IP)"
fi

if [ "$DRY_RUN" -eq 1 ]; then
  rsync -avn --relative "${files[@]/#/$SRC_DIR/./}" "$CHILD_SSH:~/" 2>&1 | sed 's/^/    /'
  echo "  (systemd units: ${CHILD_UNITS[*]} を再起動予定)"
  exit 0
fi

HUB_PUBLIC_KEY="${HUB_PUBLIC_KEY:-/var/lib/presence-logger/presence-hub-public.key}"
[ -r "$HUB_PUBLIC_KEY" ] || die "親機公開鍵が未生成です: $HUB_PUBLIC_KEY"
python3 -c 'import base64, pathlib, sys; sys.exit(len(base64.b64decode(pathlib.Path(sys.argv[1]).read_text().strip(), validate=True)) != 32)' "$HUB_PUBLIC_KEY" || die "親機公開鍵の形式が不正です"
require_child_reachable
rc "python3 -c 'import cryptography'" || die "子機に python3-cryptography が必要です"

# 1) 上書き対象 + systemd unit を退避
child_backup "$TS" "${CHILD_CODE_FILES[@]}" "${CHILD_ALL_CONFIG_FILES[@]}" presence-hub-public.key
rc "for u in ${CHILD_UNITS[*]}; do sudo cp -a /etc/systemd/system/\$u.service ~/'$CHILD_BACKUP_DIR/$TS/' 2>/dev/null || true; done" || true

# 2) 配布（--relative でリポジトリ側の相対構造のまま ~ に置く。--delete は使わない=既存を消さない）
log "rsync -> $CHILD_SSH:~/"
( cd "$SRC_DIR" && rsync -a --info=stats0 "${files[@]}" "$CHILD_SSH:~/" ) || die "rsync 失敗"
rsync -a "$HUB_PUBLIC_KEY" "$CHILD_SSH:~/presence-hub-public.key" || die "親機公開鍵の配布失敗"
# systemd unit（内容が変わっていれば）を配置
for u in "${CHILD_UNITS[@]}"; do
  if [ -f "$CHILD_SRC/systemd/$u.service" ]; then
    rc "cat > /tmp/$u.service" < "$CHILD_SRC/systemd/$u.service"
    rsudo "install -m 644 /tmp/$u.service /etc/systemd/system/$u.service"
  fi
done
ok "配布完了"

# 3) 再起動 → 4) ヘルスチェック → 失敗なら 5) ロールバック
# 再起動そのものの失敗も if の条件に含める。含めないと「起動しない」ケースで
# ロールバックへ到達せず、不良リリースが載ったまま子が壊れて残る。
if child_restart_units "${CHILD_UNITS[@]}" \
   && child_healthcheck "${CHILD_UNITS[@]}" && child_model_ready \
   && { [ "${VERIFY_E2E:-0}" != 1 ] || child_e2e_send_check; }; then
  child_prune_backups
  ok "デプロイ成功 (tag=$TS)。~/$CHILD_BACKUP_DIR/$TS に旧版を保持"
else
  if [ "$ROLLBACK" -eq 1 ]; then
    child_restore "$TS"
    for u in "${CHILD_UNITS[@]}"; do
      rc "[ -f ~/'$CHILD_BACKUP_DIR/$TS/$u.service' ]" && \
        rsudo "install -m 644 ~/$CHILD_BACKUP_DIR/$TS/$u.service /etc/systemd/system/$u.service" || true
    done
    # 復元後の再起動が失敗しても、ここで止めない。下の健全性判定に「ロールバックも
    # 不健全」を報告させる必要があるため(set -e で抜けると診断が出ない)。
    child_restart_units "${CHILD_UNITS[@]}" || true
    if child_healthcheck "${CHILD_UNITS[@]}" && child_model_ready; then
      die "デプロイ失敗→ロールバック成功。旧版で稼働中。原因を調査してください"
    else
      die "デプロイ失敗→ロールバックも不健全。手動対応が必要 (~/$CHILD_BACKUP_DIR/$TS)"
    fi
  else
    die "デプロイ失敗 (--no-rollback)。~/$CHILD_BACKUP_DIR/$TS から手動復元可"
  fi
fi
