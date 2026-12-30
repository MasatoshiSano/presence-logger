# shellcheck shell=bash
# wifi-role.sh — Wi-Fi の「役割」(工場網 / 子Pi用AP)を、名前(wlan0/wlan1)でなくドライバで決める。
# デスクトップの接続/切断ボタン・bootstrap・ウィザードが source する。単体実行はしない。
#
# なぜ名前で決めないか:
#   wlan0/wlan1 は起動のたびに入れ替わることがある。2026-10-19 の再起動で名前が入れ替わり、
#   コードが「wlan0=内蔵」と決め打ちしていたため、MAC が未許可の USB ドングルで工場APへ
#   繋ごうとして ASSOC-REJECT になった。内蔵 Wi-Fi(ドライバ brcmfmac)だけが工場APに許可済みの MAC を
#   持つ。そこで「工場網=内蔵(brcmfmac)」「AP=それ以外(USBドングル)」とドライバで決める。
#   MAC 固定や udev での名前ピン留めはしない(どこの現場でも、機材を替えても作業できるように
#   という運用判断)。
#
# 内蔵が見つからないときに wlan0 へ黙って落とさない理由:
#   内蔵以外で工場網へ繋ぐと、拒否されるだけでなく、いま Claude へ届いている唯一の経路を
#   切ってしまう。見つからなければ、理由と今ある無線を示して止まる(エラー・非0)。
#
# 出力の約束: 結果(インターフェース名)は標準出力に1行だけ。メッセージはすべて標準エラー。
# 無線かどうかは $SYSFS_NET/<if>/phy80211 の有無で見る(cfg80211 配下の無線だけに必ずある)。
#
# 外部入力は環境変数で差し替えられる(テスト用。実機の sysfs / nmcli に触れずに済ませる):
#   SYSFS_NET                /sys/class/net  疑似 sysfs のルート
#   WIFI_ROLE_BUILTIN_DRIVER brcmfmac        内蔵とみなすドライバ名
#   WIFI_ROLE_NMCLI          nmcli           付け替え/読み取りに使う nmcli

# ドライバ名。device/driver のリンク先の末尾。無ければ rc1。
wifi_if_driver() {
    local link
    link="$(readlink "${SYSFS_NET:-/sys/class/net}/$1/device/driver" 2>/dev/null)" || return 1
    [ -n "$link" ] || return 1
    echo "${link##*/}"
}

# 無線(cfg80211 配下)か。
wifi_if_is_wireless() {
    [ -e "${SYSFS_NET:-/sys/class/net}/$1/phy80211" ]
}

# MAC アドレス。無ければ rc1。
wifi_if_mac() {
    local mac
    mac="$(cat "${SYSFS_NET:-/sys/class/net}/$1/address" 2>/dev/null)" || return 1
    [ -n "$mac" ] || return 1
    echo "$mac"
}

# 無線インターフェース名を1行ずつ(名前順)。0件でも rc0。
wifi_list_wireless() {
    local net="${SYSFS_NET:-/sys/class/net}" n
    [ -d "$net" ] || return 0
    while IFS= read -r n; do
        [ -n "$n" ] && wifi_if_is_wireless "$n" && echo "$n"
    done < <(ls -1 "$net" 2>/dev/null | LC_ALL=C sort)
    return 0
}

# "wlan1  ドライバ brcmfmac(内蔵)  MAC 2c:cf:67:b5:b2:80"
wifi_role_describe() {
    local drv kind mac
    drv="$(wifi_if_driver "$1")" || drv=""
    if [ -z "$drv" ]; then
        kind="?"
    elif [ "$drv" = "${WIFI_ROLE_BUILTIN_DRIVER:-brcmfmac}" ]; then
        kind="$drv(内蔵)"
    else
        kind="$drv(USB等)"
    fi
    mac="$(wifi_if_mac "$1")" || mac="?"
    echo "$1  ドライバ $kind  MAC $mac"
}

# エラー表示用: "wlan0(rtl8821au) wlan1(brcmfmac)"。無ければ "(無線がありません)"。
_wifi_role_present() {
    local n out="" drv
    while IFS= read -r n; do
        [ -n "$n" ] || continue
        drv="$(wifi_if_driver "$n")" || drv="?"
        out="${out:+$out }$n($drv)"
    done < <(wifi_list_wireless)
    echo "${out:-(無線がありません)}"
}

# 内蔵の無線 / 内蔵以外の無線を1行ずつ。
_wifi_role_builtin_list() {
    local n drv
    while IFS= read -r n; do
        drv="$(wifi_if_driver "$n")" || drv=""
        [ "$drv" = "${WIFI_ROLE_BUILTIN_DRIVER:-brcmfmac}" ] && echo "$n"
    done < <(wifi_list_wireless)
    return 0
}
_wifi_role_other_list() {
    local n drv
    while IFS= read -r n; do
        drv="$(wifi_if_driver "$n")" || drv=""
        [ "$drv" != "${WIFI_ROLE_BUILTIN_DRIVER:-brcmfmac}" ] && echo "$n"
    done < <(wifi_list_wireless)
    return 0
}

# 工場網の指定が明示か。明示なら指定元の変数名(FACTORY_IF / IFNAME)を出して rc0。
_wifi_role_factory_via() {
    if [ -n "${FACTORY_IF:-}" ] && [ "$FACTORY_IF" != "auto" ]; then
        echo FACTORY_IF; return 0
    fi
    if [ -n "${IFNAME:-}" ]; then
        echo IFNAME; return 0
    fi
    return 1
}
_wifi_role_ap_explicit() {
    [ -n "${AP_IF:-}" ] && [ "$AP_IF" != "auto" ]
}

# 工場網に使う IF 名。優先順: FACTORY_IF(明示) > IFNAME(旧名) > 自動(内蔵ドライバの無線)。
wifi_role_factory() {
    local via want drv list n
    local builtin="${WIFI_ROLE_BUILTIN_DRIVER:-brcmfmac}"
    if via="$(_wifi_role_factory_via)"; then
        want="${!via}"
        if [ ! -e "${SYSFS_NET:-/sys/class/net}/$want" ]; then
            echo "✖ $via=$want の無線が見つかりません(今ある無線: $(_wifi_role_present))" >&2
            return 1
        fi
        if ! wifi_if_is_wireless "$want"; then
            echo "✖ $via=$want は無線ではありません" >&2
            return 1
        fi
        drv="$(wifi_if_driver "$want")" || drv="?"
        if [ "$drv" != "$builtin" ]; then
            echo "⚠ $via=$want は内蔵 Wi-Fi ではありません($drv)。工場APがこの MAC を許可していないと拒否されます" >&2
        fi
        echo "$want"
        return 0
    fi

    list="$(_wifi_role_builtin_list)"
    if [ -z "$list" ]; then
        {
            echo "✖ 工場網に使う内蔵 Wi-Fi($builtin)が見つかりません。"
            echo "  今ある無線: $(_wifi_role_present)"
            echo "  内蔵以外で工場網へ繋ぐと、工場APが MAC を許可していないため拒否されます(ASSOC-REJECT)。"
            echo "  内蔵 Wi-Fi が無効(config.txt の dtoverlay=disable-wifi 等)になっていないか確認してください。"
            echo "  どうしても別の無線を使うなら FACTORY_IF=<名前> を指定してください。"
        } >&2
        return 1
    fi
    if [ "$(printf '%s\n' "$list" | wc -l)" -gt 1 ]; then
        n="$(printf '%s' "$list" | tr '\n' ' ')"
        echo "✖ 内蔵 Wi-Fi($builtin)が複数あります: ${n% } 。FACTORY_IF=<名前> で指定してください" >&2
        return 1
    fi
    echo "$list"
}

# 子Pi用APに使う IF 名。優先順: AP_IF(明示) > 自動(内蔵以外の無線)。
# rc: 0 / 1(誤り) / 2(その無線がまだ見えない=ドングル未接続またはドライバ未導入。
#     自動で候補0個のときと、明示名の無線がまだ存在しないときの両方)
wifi_role_ap() {
    local want drv list n
    local builtin="${WIFI_ROLE_BUILTIN_DRIVER:-brcmfmac}"
    if _wifi_role_ap_explicit; then
        want="$AP_IF"
        if [ ! -e "${SYSFS_NET:-/sys/class/net}/$want" ]; then
            # ドライバ導入前は、ドングルの無線がまだ無いのが普通。「失敗」ではなく「まだ無い」(rc2)。
            echo "✖ AP_IF=$want の無線がまだ見えません(今ある無線: $(_wifi_role_present))。ドングルのドライバ(フェーズ30)が入ると現れます" >&2
            return 2
        fi
        if ! wifi_if_is_wireless "$want"; then
            echo "✖ AP_IF=$want は無線ではありません" >&2
            return 1
        fi
        drv="$(wifi_if_driver "$want")" || drv=""
        if [ "$drv" = "$builtin" ]; then
            {
                echo "✖ AP_IF=$want は内蔵 Wi-Fi($builtin)です。内蔵は工場網に使います。"
                echo "  再起動で wlan0/wlan1 の名前が入れ替わった可能性があります。"
                echo "  site.env の AP_IF を auto にしてください(内蔵以外の無線を自動で選びます)。"
            } >&2
            return 1
        fi
        echo "$want"
        return 0
    fi

    list="$(_wifi_role_other_list)"
    if [ -z "$list" ]; then
        echo "✖ 子Pi用 AP に使う無線(内蔵以外の USB ドングル)が見つかりません。ドングルが挿さっているか、ドライバ(フェーズ30)が入っているか確認してください" >&2
        return 2
    fi
    if [ "$(printf '%s\n' "$list" | wc -l)" -gt 1 ]; then
        local out="" drv2
        while IFS= read -r n; do
            drv2="$(wifi_if_driver "$n")" || drv2="?"
            out="${out:+$out }$n($drv2)"
        done <<<"$list"
        echo "✖ 内蔵以外の無線が複数あります: $out 。AP_IF=<名前> で指定してください" >&2
        return 1
    fi
    echo "$list"
}

# 接続前の表示。$1=工場側 IF, $2=AP 側 IF(空なら2行目を出さない)。
# 指定が明示のときは行末に [FACTORY_IF で指定] / [AP_IF で指定] を付ける。
wifi_role_show() {
    local tag via
    if via="$(_wifi_role_factory_via)"; then tag="  [$via で指定]"; else tag=""; fi
    echo "工場網に使う無線   : $(wifi_role_describe "$1")$tag"
    if [ -n "${2:-}" ]; then
        if _wifi_role_ap_explicit; then tag="  [AP_IF で指定]"; else tag=""; fi
        echo "子Pi用APに使う無線 : $(wifi_role_describe "$2")$tag"
    fi
    return 0
}

# AP の接続(nmcli のプロファイル)が今どの装置に結び付いているか。無ければ rc1。
# PSK は読まない(connection.interface-name だけ)。
wifi_role_ap_binding() {
    "${WIFI_ROLE_NMCLI:-nmcli}" -g connection.interface-name connection show "$1" 2>/dev/null
}

# AP の接続 $1 を IF $2 へ付け替える(副作用あり)。冪等。
# 付け替えた結果、装置が違う状態で動いていれば AP を一時停止する(工場網の接続後に $2 で起動し直す)。
wifi_role_rebind_ap() {
    local conn="$1" want="$2" cur dev
    local nm="${WIFI_ROLE_NMCLI:-nmcli}"
    if ! cur="$(wifi_role_ap_binding "$conn")"; then
        echo "✖ AP の接続 $conn がありません(フェーズ50 で作られます)" >&2
        return 1
    fi
    if [ "$cur" = "$want" ]; then
        echo "AP の割当はそのまま: $conn → $want"
        return 0
    fi
    echo "AP の割当を付け替え: $conn  ${cur:-(なし)} → $want"
    if ! "$nm" connection modify "$conn" connection.interface-name "$want" >/dev/null 2>&1; then
        echo "✖ AP の割当を付け替えられませんでした: $conn" >&2
        return 1
    fi
    dev="$("$nm" -g GENERAL.DEVICES connection show "$conn" 2>/dev/null)"
    if [ -n "$dev" ] && [ "$dev" != "$want" ]; then
        "$nm" connection down "$conn" >/dev/null 2>&1
        echo "AP を一時停止しました(工場網の接続後に $want で起動します)"
    fi
    return 0
}
