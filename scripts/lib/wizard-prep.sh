#!/usr/bin/env bash
# wizard-prep.sh — ハブ初期設定の「準備するもの」案内と、質問の一覧（単一の定義）。
#
# ウィザードの質問見出し（質問 N/総数）と、画面の案内と、USB 直下の README は
# すべてこの表から作る。質問を足し引きしたときに案内だけが古くなるのを防ぐ。
# 並びは setup-hub-wizard.sh が質問する順番と同じにすること（テストが突き合わせる）。
#
# 各行: キー|質問の名前|どこで分かるか|種別（MUST=必ず自分で入れる / ENTER=コピー元と同じなら Enter だけ）

WIZARD_PREP_ITEMS=(
    "hostname|PC番号|PCに貼ってある番号（PC+数字5桁。例: PC12345）|MUST"
    "factory_ip|工場の固定IP|情報システム部から受け取った資料|MUST"
    "factory_gw|工場のゲートウェイ|情報システム部から受け取った資料（コピー元と同じ工場なら Enter）|ENTER"
    "factory_dns|工場のDNS|情報システム部から受け取った資料（コピー元と同じ工場なら Enter）|ENTER"
    "factory_ssid|工場のWi-Fi名|工場の Wi-Fi の名前（コピー元と同じなら Enter）|ENTER"
    "home_ssid|平時のWi-Fi名（工場網を切ったとき戻るWi-Fi）|いま使っているWi-Fiの名前で分かる。この機械が今つながっている名前が [] に出ます|MUST"
    "admin_ssid|保守用のWi-Fi名（遠隔操作に使うWi-Fi）|遠隔操作に使っているWi-Fiの名前。平時のWi-Fiと同じなら Enter|ENTER"
    "oracle_host|Oracle のホスト|コピー元と同じなら Enter|ENTER"
    "oracle_port|Oracle のポート|コピー元と同じなら Enter|ENTER"
    "oracle_service|Oracle のサービス名|コピー元と同じなら Enter|ENTER"
    "oracle_user|Oracle のユーザ|コピー元と同じなら Enter|ENTER"
    "oracle_table|Oracle のテーブル|コピー元と同じなら Enter|ENTER"
    "ap_ssid|子Pi用APのWi-Fi名|Enter なら PC番号に -hub を付けた名前|ENTER"
    "ap_psk|子Pi用APのパスワード|自分で決める（8文字以上）|MUST"
    "oracle_pass|Oracle のパスワード|Oracle に接続するためのパスワード（USB には入っていません）|MUST"
)

wizard_prep_total() {
    echo "${#WIZARD_PREP_ITEMS[@]}"
}

# $1: 質問のキー。「質問の名前」を出す。キーが無ければ戻り値 1。
wizard_prep_label() {
    local item
    for item in "${WIZARD_PREP_ITEMS[@]}"; do
        if [ "${item%%|*}" = "$1" ]; then
            item="${item#*|}"
            printf '%s\n' "${item%%|*}"
            return 0
        fi
    done
    return 1
}

# $1: 質問のキー。何番目か（1 始まり）を出す。キーが無ければ戻り値 1。
wizard_prep_number() {
    local item n=0
    for item in "${WIZARD_PREP_ITEMS[@]}"; do
        n=$((n + 1))
        if [ "${item%%|*}" = "$1" ]; then
            echo "$n"
            return 0
        fi
    done
    return 1
}

# 質問の直前に出す見出し。例: 「(質問 3/13) 工場のゲートウェイ」
wizard_prep_heading() {
    local n label
    n="$(wizard_prep_number "$1")" || return 1
    label="$(wizard_prep_label "$1")" || return 1
    printf '(質問 %s/%s) %s\n' "$n" "$(wizard_prep_total)" "$label"
}

wizard_prep_guide() {
    local item key label where kind tag n=0 total
    total="$(wizard_prep_total)"
    echo "【始める前に: 準備するもの】"
    echo
    echo "これから ${total} 個の質問に、1つずつ答えます。聞く順番と、答えが分かる場所は次のとおりです。"
    echo "  [自分で入れる] = 必ず自分で入力する項目"
    echo "  [Enter でよい] = コピー元のラズパイ（または直前の答え）と同じなら、何も打たずに Enter だけでよい項目"
    echo
    for item in "${WIZARD_PREP_ITEMS[@]}"; do
        n=$((n + 1))
        key="${item%%|*}"; item="${item#*|}"
        label="${item%%|*}"; item="${item#*|}"
        where="${item%%|*}"; kind="${item#*|}"
        case "$kind" in
            MUST) tag="[自分で入れる]" ;;
            *)    tag="[Enter でよい]" ;;
        esac
        printf '  %2d. %s %s\n' "$n" "$tag" "$label"
        printf '        分かる場所: %s\n' "$where"
    done
    echo
    echo "パスワードは2つあります（どちらも打っている文字は画面に出ません）。"
    echo "  ・子Pi用APのパスワード: 自分で決めた8文字以上。USB には入っていません。"
    echo "    旧ハブと同じ名前とパスワードにすると、旧ハブでクローン済みの子が自動で付きます。"
    echo "  ・Oracle のパスワード: 画面には出ません。"
    echo
    echo "間違えたら 0 を入れると、1つ前の質問に戻れます。"
    echo "最後の確認画面で y を押すまで、この機械には何も書き込みません。途中でやめても安全です。"
    echo "（やめるときはウィンドウを閉じてください。あとでデスクトップのアイコンからやり直せます）"
}
