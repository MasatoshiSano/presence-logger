"""子付け替えの対話ウィザードの検証。"""
import os

from scripts.tests.shellhelp import run_bash

SOURCE = "source scripts/setup-children-wizard.sh"


def _env(extra=None):
    env = dict(os.environ)
    if extra:
        env.update(extra)
    return env


def test_mode_1_2_are_accepted():
    for n in "1", "2":
        proc = run_bash(
            f'{SOURCE}; children_wizard_validate_mode {n}',
            env=_env(),
            check=False,
        )
        assert proc.returncode == 0, proc.stderr


def test_mode_other_is_rejected():
    # 3 は旧番号(取り込み)。旧親の道を外したので、もう受け付けない。
    for bad in ("9", "3", "0", ""):
        proc = run_bash(
            f'{SOURCE}; children_wizard_validate_mode "{bad}"',
            env=_env(),
            check=False,
        )
        assert proc.returncode != 0, bad
        assert "1 / 2 で選んでください" in proc.stderr
        assert "1 / 2 / 3" not in proc.stderr


def test_keep_identity_menu_has_only_sd_and_adopt_and_no_old_parent_choice():
    from pathlib import Path
    text = Path("scripts/setup-children-wizard.sh").read_text(encoding="utf-8")
    body = text.split("children_wizard_keep_identity() {")[1].split("\nmain() {")[0]
    assert 'echo "  1) $(children_effects title path_sd)"' in body
    assert 'echo "  2) $(children_effects title path_adopt)"' in body
    code = "\n".join(ln for ln in body.splitlines() if not ln.lstrip().startswith("#"))
    assert "path_old_parent" not in code
    assert "3)" not in code
    assert "children_wizard_from_old_parent" not in code
    # 関数そのものは残してある(呼ばれないだけ)
    assert "children_wizard_from_old_parent() {" in text


def test_no_stale_old_menu_numbers_remain_in_live_text():
    """旧番号(1 → 3 = 取り込み)の案内がどこにも残っていない。"""
    import subprocess
    out = subprocess.run(  # noqa: S603,S607
        ["git", "grep", "-nE", "1 → 3|1→3|1 / 2 / 3", "--", "scripts", "fleet_ui", "docs",  # noqa: S607
         ":(exclude)docs/superpowers", ":(exclude)scripts/tests/test_setup_children_wizard.py"],
        capture_output=True, text=True, check=False,
    ).stdout
    assert out == "", out


def test_old_host_injection_is_rejected():
    proc = run_bash(
        f'{SOURCE}; children_wizard_validate_old_host "host; rm"',
        env=_env(),
        check=False,
    )
    assert proc.returncode != 0


def test_old_host_ipv4_is_accepted():
    proc = run_bash(
        f'{SOURCE}; children_wizard_validate_old_host 172.22.13.17',
        env=_env(),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_json_entries_helper():
    proc = run_bash(
        f'{SOURCE}; printf \'%s\\n\' \'{{"ok": true, "children": [{{"entry": "zero2"}}, {{"entry": "other.local"}}]}}\' | children_json_entries',  # noqa: E501
        env=_env(),
    )
    assert proc.stdout.split() == ["zero2", "other.local"]


def test_wizard_stops_on_eof_instead_of_looping():
    proc = run_bash(
        "timeout 8 bash -c 'source scripts/setup-children-wizard.sh; main'",
        env=_env(),
        check=False,
        stdin="\n9\n",  # 最初の Enter(準備できたら)のあと、範囲外の番号
    )
    assert proc.returncode != 0
    assert "1 / 2" in proc.stderr


def test_kind_1_and_2_are_accepted():
    for n in "1", "2":
        proc = run_bash(
            f'{SOURCE}; children_wizard_validate_kind {n}',
            env=_env(),
            check=False,
        )
        assert proc.returncode == 0, proc.stderr


def test_kind_other_is_rejected():
    proc = run_bash(
        f'{SOURCE}; children_wizard_validate_kind 9',
        env=_env(),
        check=False,
    )
    assert proc.returncode != 0
    assert "1 / 2" in proc.stderr


def test_json_message_fails_when_not_ok():
    proc = run_bash(
        f'{SOURCE}; printf \'%s\\n\' \'{{"ok": false, "message": "公開鍵を入れられませんでした"}}\' | children_json_message',  # noqa: E501
        env=_env(),
        check=False,
    )
    assert proc.returncode != 0
    assert "公開鍵" in proc.stderr


def test_json_message_prints_success():
    proc = run_bash(
        f'{SOURCE}; printf \'%s\\n\' \'{{"ok": true, "message": "移しました"}}\' | children_json_message',  # noqa: E501
        env=_env(),
    )
    assert "移しました" in proc.stdout


def test_sd_root_rejects_relative_and_injection():
    proc = run_bash(
        f'{SOURCE}; children_wizard_validate_sd_root "media/rootfs"',
        env=_env(),
        check=False,
    )
    assert proc.returncode != 0
    proc = run_bash(
        f'{SOURCE}; children_wizard_validate_sd_root "/tmp/root; rm -rf /"',
        env=_env(),
        check=False,
    )
    assert proc.returncode != 0


def test_sd_root_accepts_absolute_path():
    proc = run_bash(
        f'{SOURCE}; children_wizard_validate_sd_root /media/pi/rootfs',
        env=_env(),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_wizard_does_not_embed_psk_in_bash_c():
    from pathlib import Path
    text = Path("scripts/setup-children-wizard.sh").read_text(encoding="utf-8")
    assert "sudo bash -c" not in text
    write_sd = text.split("children_wizard_write_sd()")[1].split("children_wizard_adopt_on_ap()")[0]
    assert "CHILD_SD_PUBKEY" in write_sd
    assert "psk=" not in write_sd
    assert "sudo env CHILD_SD_PUBKEY=" in write_sd
    assert 'children_ask "マウント先' not in text
    assert "children_wizard_wait_for_child_sd" in write_sd


def test_new_child_default_hostname_is_hub_plus_ordinal():
    from pathlib import Path
    text = Path("scripts/setup-children-wizard.sh").read_text(encoding="utf-8")
    assert "このハブのホスト名-001" in text
    assert "children_cli suggest" in text
    assert "間違えたら 0 で直前" in text
    assert "1 → 2" in text
    assert "1 → 2 で取り込んで" in text
    assert "1 → 3" not in text


def test_children_ask_back_word_is_a_token():
    proc = run_bash(
        f'{SOURCE}; printf "戻る\\n" | children_ask "番号で選ぶ" 1',
        env=_env(),
    )
    assert proc.stdout.strip() == "__WIZ_BACK__"


def test_children_ask_zero_is_a_back_token():
    proc = run_bash(
        f'{SOURCE}; printf "0\\n" | children_ask "番号で選ぶ" 1',
        env=_env(),
    )
    assert proc.stdout.strip() == "__WIZ_BACK__"


def test_children_ask_yn_zero_returns_2():
    proc = run_bash(
        f'{SOURCE}; printf "0\\n" | children_ask_yn "入れましたか" N; echo rc:$?',
        env=_env(),
        check=False,
    )
    assert "rc:2" in proc.stdout
    proc = run_bash(
        f'{SOURCE}; printf "戻る\\n" | children_ask_yn "入れましたか" N; echo rc:$?',
        env=_env(),
        check=False,
    )
    assert "rc:2" in proc.stdout


def test_children_keep_path_back_returns_to_kind():
    from pathlib import Path
    text = Path("scripts/setup-children-wizard.sh").read_text(encoding="utf-8")
    assert "children_wizard_is_back \"$path\" && return 2" in text
    assert "[ \"$rc\" -eq 2 ] && continue" in text


def test_find_sd_root_prefers_media_then_mnt(tmp_path):
    media = tmp_path / "media" / "pi" / "child"
    (media / "home" / "pi").mkdir(parents=True)
    (media / "home" / "pi" / "id_names_config.json").write_text("{}\n", encoding="utf-8")
    proc = run_bash(
        f'{SOURCE}; child_sd_find_root "{tmp_path}/media"',
        env=_env(),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert str(media) in proc.stdout


# --- 選ぶ前に「引き継ぐ/消える/変わる/変わらない」を見せる。消去の前は件数つきで確認 ------------------  # noqa: E501

import json  # noqa: E402

PLAN_5 = {
    "ok": True, "message": "ok", "total": 5, "summary": "x",
    "plan": {"TOTAL": "5", "OUTBOX_FILES": "1", "OUTBOX_LINES": "14", "NACKED_FILES": "0",
             "ACKDB_PENDING": "0", "ACKDB_FILES": "1", "SENDLOG_PENDING_LINES": "0"},
    "files": [],
}
PLAN_0 = {"ok": True, "message": "ok", "total": 0, "summary": "なし",
          "plan": {"TOTAL": "0"}, "files": []}
PLAN_UNKNOWN = {"ok": True, "message": "ok", "total": None, "summary": "件数は確認できません",
                "plan": None, "files": []}
PLAN_FAIL = {"ok": False, "message": "子の上で最後まで実行できませんでした", "total": None,
             "summary": "件数は確認できません", "plan": None, "files": []}

# 対話の部品だけ差し替える。ssh も実機も使わない(children_cli は罐詰の JSON を返す)。
STUBS = """
children_wizard_show_hub() { return 0; }
children_ask() { echo "${T_ASK:-172.22.13.17}"; }
children_ask_yn() { echo "ASK: $1"; return "${T_YN_RC:-0}"; }
children_cli() {
    echo "CLI: $*" >&2
    case "$1" in
        list) echo '{"ok": true, "children": [{"entry": "zero2"}]}' ;;
        reset-plan) printf '%s\\n' "$T_PLAN" ;;
        judge-site) printf '%s\\n' "$T_JUDGE" ;;
        status) printf '%s\\n' "$T_STATUS" ;;
        take) echo '{"ok": true, "message": "moved"}' ;;
        candidates) printf '%s\\n' "$T_CANDIDATES" ;;
        adopt) echo "ADOPT-CALLED"; echo '{"ok": true, "message": "adopted"}' ;;
        register) echo "REGISTER-CALLED"; echo '{"ok": true, "message": "registered"}' ;;
        suggest) echo '{"ok": true, "hostname": "hub-001"}' ;;
        *) echo '{"ok": false}' ;;
    esac
}
"""


JUDGE_SAME = {"ok": True, "verdict": "same", "message": "旧親もこのハブと同じ工場 Wi-Fi の拠点です",
              "hub_ssid": "FACTORY-A", "old_keys": ["FACTORY-A"]}
JUDGE_OTHER = {"ok": True, "verdict": "different", "message": "旧親は、このハブと別の工場 Wi-Fi の拠点です",  # noqa: E501
               "hub_ssid": "FACTORY-A", "old_keys": ["FACTORY-B"]}
JUDGE_UNKNOWN = {"ok": True, "verdict": "unknown", "message": "旧親の設定を読めませんでした",
                 "hub_ssid": "FACTORY-A", "old_keys": []}
STATUS_OK = {"ok": True, "ap_ssid": "hub-ap", "factory_ssid": "FACTORY-A"}


def _wiz(body, *, plan=None, judge=None, extra_env=None, stdin=None):
    env = _env({
        "T_PLAN": json.dumps(plan or PLAN_5, ensure_ascii=False),
        "T_JUDGE": json.dumps(judge or JUDGE_OTHER, ensure_ascii=False),
        "T_STATUS": json.dumps(STATUS_OK, ensure_ascii=False),
    })
    if extra_env:
        env.update(extra_env)
    return run_bash(f"{SOURCE}\n{STUBS}\n{body}", env=env, check=False, stdin=stdin)


def _take_line(proc):
    lines = [ln for ln in proc.stderr.splitlines() if ln.startswith("CLI: take")]
    return lines[0] if lines else ""


def test_other_site_shows_counts_files_and_reason_then_discards():
    """旧親の工場Wi-Fi名が違う → 質問なしで破棄側。件数・対象ファイル・理由を見せてから確認する。"""
    plan = dict(PLAN_5, files=[{"path": "home/pi/outbox/a.csv", "action": "delete", "count": 14}])
    proc = _wiz("children_wizard_from_old_parent", plan=plan, judge=JUDGE_OTHER)
    out = proc.stdout
    assert proc.returncode == 0, proc.stderr
    block = out.index("この選択で →")
    reason = out.index("別の拠点の記録を、この拠点のOracleへ送らないため、未送信の記録5件を消します")  # noqa: E501
    ask = out.index("ASK: zero2 の未送信の記録を消して、このハブへ移しますか？")
    assert block < reason < ask
    assert "14 行" in out  # plan で実測した件数
    assert "/home/pi/outbox/a.csv → 消す" in out  # 対象のファイル
    assert "ASK: この子は" not in out  # 自動で判定できたので、拠点の質問はしない
    assert _take_line(proc).endswith("take 172.22.13.17 zero2 --discard-unsent")
    assert proc.stderr.index("CLI: reset-plan 172.22.13.17 zero2") < proc.stderr.index("CLI: take")


def test_same_site_keeps_unsent_records_and_never_asks_about_the_site():
    proc = _wiz("children_wizard_from_old_parent", judge=JUDGE_SAME)
    out = proc.stdout
    assert proc.returncode == 0, proc.stderr
    assert "消える: なし" in out
    assert "未送信の記録も引き継ぎます" in out
    assert "ASK: zero2 をこのハブへ移しますか？" in out
    assert "ASK: この子は" not in out
    assert "消します" not in out.split("ASK: zero2")[0].split("この選択で")[-1]
    assert _take_line(proc).endswith("take 172.22.13.17 zero2 --keep-unsent")


def test_same_site_still_moves_when_the_count_cannot_be_measured():
    proc = _wiz("children_wizard_from_old_parent", plan=PLAN_FAIL, judge=JUDGE_SAME)
    assert proc.returncode == 0, proc.stderr
    assert _take_line(proc).endswith("--keep-unsent")


def test_other_site_with_nothing_to_erase_says_none_and_asks_plainly():
    proc = _wiz("children_wizard_from_old_parent", plan=PLAN_0, judge=JUDGE_OTHER)
    out = proc.stdout
    assert "消える: なし(いま消すものはありません)" in out
    assert "ASK: zero2 をこのハブへ移しますか？" in out
    assert _take_line(proc).endswith("--discard-unsent")


def test_other_site_unmeasured_count_is_not_guessed_and_still_asks_to_erase():
    proc = _wiz("children_wizard_from_old_parent", plan=PLAN_UNKNOWN, judge=JUDGE_OTHER)
    out = proc.stdout
    assert "件数は確認できません" in out
    erase = [ln for ln in out.splitlines() if "消える:" in ln][0]
    assert not any(ch.isdigit() for ch in erase)  # 推測の数字を出さない
    assert "ASK: zero2 の未送信の記録を消して、このハブへ移しますか？" in out


def test_other_site_does_not_move_a_child_whose_plan_cannot_be_read():
    proc = _wiz("children_wizard_from_old_parent", plan=PLAN_FAIL, judge=JUDGE_OTHER)
    assert "CLI: take" not in proc.stderr
    assert "移しません" in proc.stderr
    assert proc.returncode != 0  # 失敗として終わる(黙って飛ばさない)


def test_undeterminable_site_falls_back_to_the_one_question_and_y_keeps():
    proc = _wiz("children_wizard_from_old_parent", judge=JUDGE_UNKNOWN)
    out = proc.stdout
    assert "ASK: この子は、このハブと同じ工場Wi-Fi(FACTORY-A)の拠点で動いていましたか?" in out
    assert out.count("この選択で →") >= 3  # Y/N それぞれの結果 + 選んだ側
    assert _take_line(proc).endswith("--keep-unsent")  # スタブの ask_yn は 0(=はい)


def test_undeterminable_site_n_discards():
    body = """
children_ask_yn() {
    echo "ASK: $1"
    case "$1" in この子は*) return 1 ;; *) return 0 ;; esac
}
children_wizard_from_old_parent
"""
    proc = _wiz(body, judge=JUDGE_UNKNOWN)
    assert _take_line(proc).endswith("--discard-unsent")


def test_undeterminable_site_without_hub_factory_ssid_does_not_move():
    unknown = dict(JUDGE_UNKNOWN, hub_ssid="")
    proc = _wiz("children_wizard_from_old_parent", judge=unknown)
    assert "CLI: take" not in proc.stderr
    assert "FACTORY_SSID" in proc.stderr
    assert proc.returncode != 0


def test_old_parent_answering_no_does_not_take():
    proc = _wiz("children_wizard_from_old_parent", extra_env={"T_YN_RC": "1"})
    # 「入れましたか？」にも no が返るので、鍵の案内で止まる。take は呼ばれない。
    assert "CLI: take" not in proc.stderr


def test_main_menu_shows_both_choices_with_four_sections_before_asking():
    proc = run_bash(
        "timeout 8 bash -c 'source scripts/setup-children-wizard.sh; main'",
        env=_env(), check=False, stdin="\n9\n",
    )
    out = proc.stdout
    assert out.count("この選択で →") == 2
    assert out.count("消える:") == 2
    assert "クローン元の未送信の記録" in out  # 2 番(増設)は消える内容が違う
    assert "なし〔すでにこのハブの AP に居る子を取り込むとき〕" in out  # 1 番でも消えない道を明示
    assert out.index("1) 引っ越し(名前と局番号をそのまま引き継ぐ。すでに動いている子を移す)") < out.index(  # noqa: E501
        "この選択で →"
    )
    assert "2) 新しく増設(新しい名前を付ける。局番号は空になり、あとで決める。クローンしたSDから増やす)" in out  # noqa: E501
    # 準備の案内は最初の質問より前。止まる(Enter)のはそこ1回だけ
    assert out.index("始める前に準備するもの") < out.index("1) 引っ越し")
    assert out.count("準備できたら Enter") <= 1


def test_keep_identity_menu_shows_each_path_with_four_sections():
    proc = _wiz("children_wizard_keep_identity", extra_env={"T_ASK": "__WIZ_BACK__"})
    out = proc.stdout
    assert out.count("この選択で →") == 2
    p1, p2 = (out.index(f"  {n}) ") for n in ("1", "2"))
    assert p1 < p2
    assert "  3) " not in out
    assert "旧親から移す" not in out
    # 1 は SD、2 は取り込み
    assert "子のSDを書く" in out[p1:p2]
    # 2(取り込み)は消さない: 消える: なし と、残す理由
    second = out[p2:]
    assert "取り込む" in second
    assert "消える: なし" in second
    assert "件数だけ表示します" in second


def test_clone_sd_question_is_preceded_by_what_each_answer_does():
    proc = _wiz("children_wizard_register_new", extra_env={"T_YN_RC": "2"})  # 戻る
    out = proc.stdout
    ask = out.index("ASK: 先にクローンSDへ鍵と AP を書きますか？")
    assert out.count("この選択で →") == 2
    assert out.index("この選択で →") < ask
    assert "先にクローンSDへ鍵と AP を書く(Y)" in out
    assert "SD には何も書かない(N" in out
    # Y は消える・N は「消える: なし」で、SD への書き込みでは何も消えないことも明示
    sections = out[:ask]
    assert "消える: なし" in sections
    assert "クローン元の未送信の記録" in sections
    assert "クローン元の未送信の記録は消します" in sections


def test_clone_registration_confirms_with_measured_counts_before_rename():
    cands = json.dumps({"candidates": [
        {"ip": "10.42.0.9", "mac": "aa:bb:cc:dd:ee:ff", "hostname": "zero2", "ssh_ok": True}
    ]})
    body = """
children_ask_yn() { echo "ASK: $1"; return 1; }   # SD は書かない / 改名登録もしない
children_wizard_register_new
"""
    proc = _wiz(body, extra_env={"T_CANDIDATES": cands})
    out = proc.stdout
    assert "CLI: reset-plan --direct 10.42.0.9" in proc.stderr
    assert "ASK: zero2 の未送信の記録を消して、新しい子として改名登録しますか？" in out
    assert "クローン元の未送信の記録は消します" in out
    assert "14 行" in out
    assert out.index("14 行") < out.index("ASK: zero2 の未送信の記録を消して")
    assert "REGISTER-CALLED" not in out  # いいえなら何も実行しない
    assert "CLI: register" not in proc.stderr


def test_adopt_shows_that_nothing_is_erased_before_asking():
    cands = json.dumps({"candidates": [
        {"ip": "10.42.0.9", "mac": "aa:bb:cc:dd:ee:ff", "hostname": "zero2", "ssh_ok": True}
    ]})
    proc = _wiz("children_wizard_adopt_on_ap", extra_env={"T_CANDIDATES": cands, "T_YN_RC": "1"})
    out = proc.stdout
    ask = out.index("ASK: zero2 を名前と局番号そのままで取り込みますか？")
    assert out.index("消える: なし") < ask
    assert "ADOPT-CALLED" not in out


def test_sd_write_passes_the_choice_without_touching_records_or_the_psk():
    from pathlib import Path

    text = Path("scripts/setup-children-wizard.sh").read_text(encoding="utf-8")
    write_sd = text.split("children_wizard_write_sd()")[1].split("children_wizard_adopt_on_ap()")[0]
    assert "CHILD_SD_RESET_YES" in write_sd
    assert "CHILD_SD_CARRY_OVER" in write_sd
    assert "psk=" not in write_sd  # PSK を扱わない・出さない


def test_wizard_effects_text_comes_only_from_the_single_definition():
    """表示文言を wizard にコピーしない(定義は choice_effects.py の 1 か所)。"""
    from pathlib import Path

    lines = Path("scripts/setup-children-wizard.sh").read_text(encoding="utf-8").splitlines()
    text = "\n".join(ln for ln in lines if not ln.lstrip().startswith("#"))  # コメントは除く
    for phrase in ("引き継ぐ:", "変わらない:", "別の拠点の記録を", "引き継ぎます", "この選択で", "ASK",  # noqa: E501
                   "移しますか", "取り込みますか", "改名登録しますか", "挿しましたか", "入れましたか"):  # noqa: E501
        assert phrase not in text, f"{phrase!r} が wizard に直書きされている"
    assert "choice_effects.py" in text


def test_wait_for_child_sd_does_not_ask_to_replug():
    # SD は自動で開く(フェーズ75)ので、挿し直しを待つ質問(旧 sd_retry)は聞かない。
    # 見つからなければ質問せずに案内して終わる(標準入力は空。聞かれたら sd_retry が出てしまう)。
    from pathlib import Path
    text = Path("scripts/setup-children-wizard.sh").read_text(encoding="utf-8")
    assert "sd_retry" not in text
    assert "sd_retry" not in Path("scripts/lib/choice_effects.py").read_text(encoding="utf-8")
    proc = run_bash(
        f'{SOURCE}; children_wizard_find_sd_root() {{ return 1; }}; '
        'children_wizard_wait_for_child_sd </dev/null',
        env=_env(), check=False,
    )
    assert proc.returncode == 1
    assert "もう一度このアイコンを開いてください" in proc.stderr
    assert "続けますか" not in proc.stdout + proc.stderr
    assert "手動マウント" in proc.stderr


def test_wait_for_child_sd_returns_the_root_when_it_is_found():
    proc = run_bash(
        f'{SOURCE}; children_wizard_find_sd_root() {{ echo /media/pi/rootfs; }}; '
        'children_wizard_wait_for_child_sd',
        env=_env(), check=False,
    )
    assert (proc.returncode, proc.stdout.strip()) == (0, "/media/pi/rootfs")
