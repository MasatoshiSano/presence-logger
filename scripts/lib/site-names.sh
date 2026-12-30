# shellcheck shell=bash
# site-names.sh — 拠点ごとに違う名前(工場WiFiのSSID・DB名・NTP 等)を site.env から取る。
# デスクトップのツールと scripts/*.sh が source する。単体実行はしない。
#
# 拠点固有値の出どころは site.env だけ。コードに SSID や DB名を書くと、別の拠点へ
# 展開した機体の画面に前の拠点の名前が出る(さらに悪いことに、その名前の接続へ黙って
# 繋ぎに行く)。値が取れないときは既定値に落とさず、理由を出して止める。
#
# site.env は子シェルで読む。source の副作用(他の変数の上書き)を呼び出し側へ持ち込まない。
# 環境変数で既に値が入っているキーは site.env より優先する(試験・一時上書き用)。

# 画面とプロファイル選びに使うキー。
SITE_NAMES_KEYS=(HUB_MODE FACTORY_IF AP_IF FACTORY_SSID HOME_SSID AP_SSID AP_GW_IP ORACLE_SERVICE SNTP_SERVERS
                 FACTORY_SUBNETS FACTORY_DNS ORACLE_HOST ORACLE_PORT PROFILE_NAME)

# site_env_value FILE KEY — FILE の KEY の値を stdout へ。FILE が読めなければ rc1。
site_env_value() {
    local file="$1" key="$2"
    [ -r "$file" ] || return 1
    (
        # shellcheck disable=SC1090
        set +u; set -a; source "$file" >/dev/null 2>&1
        printf '%s' "${!key:-}"
    )
}

# site_names_load FILE — SITE_NAMES_KEYS を FILE から環境へ入れる(環境に既にあれば触らない)。
#   rc0: FILE を読んだ  rc1: FILE が無い/読めない(値は何も入れない。呼び出し側が判断する)
site_names_load() {
    local file="$1" k v
    [ -r "$file" ] || return 1
    for k in "${SITE_NAMES_KEYS[@]}"; do
        [ -n "${!k:-}" ] && continue
        v="$(site_env_value "$file" "$k")"
        [ -n "$v" ] && export "$k=$v"
    done
    return 0
}

# site_names_only_profile PROFILES_YAML — プロファイルがちょうど1つのときだけ、その名前を stdout へ。
#   0個・複数・読めない場合は rc1(選ばない)。
site_names_only_profile() {
    local yaml="$1"
    [ -r "$yaml" ] || return 1
    python3 - "$yaml" <<'PY'
import sys
import yaml
try:
    with open(sys.argv[1], encoding="utf-8") as f:
        profiles = (yaml.safe_load(f) or {}).get("profiles") or {}
except Exception:
    sys.exit(1)
names = list(profiles)
if len(names) != 1:
    sys.exit(1)
print(names[0])
PY
}

# site_names_require_factory SITE_ENV [PROFILES_YAML]
#   工場WiFiのSSIDを決めて FACTORY_SSID を export する。決められなければ理由を stderr に出して rc1。
#   優先順位:
#     1. 環境変数 FACTORY_SSID / PROFILE_NAME(明示)
#     2. SITE_ENV の FACTORY_SSID
#     3. SITE_ENV が「存在しない」場合に限り、PROFILES_YAML のプロファイルがちょうど1つならその名前
#        (site.env を作る前に入れた既存機の救済。使ったことは画面に必ず出す)
#   SITE_ENV はあるが FACTORY_SSID が空のときは 3. に落とさず止める(設定ミスを隠さない)。
site_names_require_factory() {
    local site_env="$1" profiles_yaml="${2:-/etc/presence-logger/profiles.yaml}" name
    if [ -n "${FACTORY_SSID:-}" ]; then
        return 0
    fi
    if [ -n "${PROFILE_NAME:-}" ]; then
        export FACTORY_SSID="$PROFILE_NAME"
        return 0
    fi
    if [ -r "$site_env" ]; then
        site_names_load "$site_env"
        if [ -n "${FACTORY_SSID:-}" ]; then
            return 0
        fi
        {
            echo "✖ site.env に FACTORY_SSID がありません: $site_env"
            echo "  工場WiFiのSSIDを FACTORY_SSID= に書いてください(site.env.example を参照)。"
        } >&2
        return 1
    fi
    if name="$(site_names_only_profile "$profiles_yaml")"; then
        export FACTORY_SSID="$name"
        {
            echo "⚠ site.env が見つかりません: $site_env"
            echo "  $profiles_yaml のプロファイルが1つだけなので、その名前「$name」を工場WiFiとして使います。"
            echo "  site.env を作ると、この警告は出なくなります。"
        } >&2
        return 0
    fi
    {
        echo "✖ 工場WiFiのSSIDを決められません。"
        echo "  site.env が見つかりません: $site_env"
        echo "  $profiles_yaml のプロファイルは1つではない(0個、または複数)ため、自動では選びません。"
        echo "  site.env を作って FACTORY_SSID= を書くか、FACTORY_SSID=<SSID> を付けて実行してください。"
    } >&2
    return 1
}

# site_names_factory_subnets — 工場宛だけ wlan0 経由にするサブネット一覧を stdout へ(空白区切り)。
#   優先: FACTORY_SUBNETS(site.env)。無ければ Oracle(/24)・工場DNS(/24)・NTP(/32)から作る。
#   何も作れなければ rc1(固定のサブネットへ黙って落とさない)。
site_names_factory_subnets() {
    local out="" ip s
    if [ -n "${FACTORY_SUBNETS:-}" ]; then
        printf '%s\n' "$FACTORY_SUBNETS"
        return 0
    fi
    for ip in ${ORACLE_HOST:-} $(printf '%s' "${FACTORY_DNS:-}" | tr ',' ' '); do
        s="${ip%.*}.0/24"
        case " $out " in *" $s "*) ;; *) out="${out:+$out }$s" ;; esac
    done
    for ip in ${SNTP_SERVERS:-}; do
        out="${out:+$out }$ip/32"
    done
    [ -n "$out" ] || return 1
    printf '%s\n' "$out"
}
