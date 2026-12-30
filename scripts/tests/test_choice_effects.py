"""選択肢ごとの 4 区分(引き継ぐ/消える/変わる/変わらない)の定義の検証。

最重要: 「消える」と書いた内容が、child_reset.py が実際に消す対象(R1〜R4)と食い違わないこと。
定義が参照する ID だけでなく、実際に apply して変わったファイルの側からも確認する。
"""
import ast
import importlib.util
import os
import re
import subprocess
import sys

import pytest

from scripts.tests.child_tree import (
    KEEP_BY_ID,
    SEND_LOG_NAME,
    make_child_tree,
    snapshot,
    tree_signature,
)
from scripts.tests.shellhelp import REPO_ROOT

LIB = REPO_ROOT / "scripts" / "lib"
EFFECTS = LIB / "choice_effects.py"
CHILD_RESET = LIB / "child_reset.py"
SECTION_LABELS = ["引き継ぐ", "消える", "変わる", "変わらない"]
# 画面に出してはいけないシステム用語(非エンジニア向け)
JARGON = ["outbox", "ack.db", "nacked", "send_logs", "sqlite", "systemd", "MQTT", "CSV", "csv",
          "PSK", "json", "JSON", "WAL", "drop-in", "unit", "sudo", "ssh", "SSH", "cursor"]


@pytest.fixture(autouse=True)
def _jail(tmp_path, monkeypatch):
    monkeypatch.setenv("CHILD_RESET_TEST_JAIL", str(tmp_path))


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(name, None)
    return mod


ce = _load(EFFECTS, "choice_effects_under_test")
cr = _load(CHILD_RESET, "child_reset_under_test")


def _plan_text(root):
    return subprocess.run(  # noqa: S603 (fixed argv)
        [sys.executable, str(CHILD_RESET), "plan", "--root", str(root)],
        capture_output=True, text=True, check=True,
    ).stdout


def _ids(items):
    return {i for it in items for i in it["ids"]}


# --- ID の整合(定義 ⇔ child_reset) -------------------------------------------------------


def test_ids_come_from_child_reset():
    assert set(ce.RESET_IDS) == set(cr.RESET_IDS) == {"R1", "R2", "R3", "R4"}
    assert set(ce.KEEP_IDS) == set(cr.KEEP_IDS) == {f"K{i}" for i in range(1, 13)}


@pytest.mark.parametrize("cid", list(ce.CHOICES))
def test_erases_match_reset_targets_exactly(cid):
    c = ce.CHOICES[cid]
    erased = _ids(c["erases"])
    if c["erases"]:
        assert erased == set(cr.RESET_IDS), f"{cid}: 消えると書いた対象が R1〜R4 と一致しない"
    else:
        assert erased == set()
    # 消さない対象(K)を「消える」に書かない。R を他の区分に書かない。
    assert not erased & set(cr.KEEP_IDS)
    others = _ids(c["inherits"]) | _ids(c["changes"]) | _ids(c["keeps"])
    assert not others & set(cr.RESET_IDS)


@pytest.mark.parametrize("cid", list(ce.CHOICES))
def test_every_kept_target_is_accounted_for_once(cid):
    c = ce.CHOICES[cid]
    seen = []
    for key in ("inherits", "changes", "keeps"):
        seen += [i for it in c[key] for i in it["ids"]]
    assert sorted(seen) == sorted(set(seen)), f"{cid}: 同じ K が複数の区分にある"
    assert set(seen) == set(cr.KEEP_IDS), f"{cid}: K1〜K12 の説明に抜けか余りがある"


def test_definition_matches_what_apply_actually_changes(tmp_path):
    """実際に apply して変わったファイルを R の ID に引き直し、定義と突き合わせる。"""
    root = make_child_tree(tmp_path)
    before = tree_signature(root)
    keep_before = snapshot(root, [p for paths in KEEP_BY_ID.values() for p in paths])
    subprocess.run(  # noqa: S603 (fixed argv)
        [sys.executable, str(CHILD_RESET), "apply", "--root", str(root)],
        capture_output=True, text=True, check=True,
    )
    after = tree_signature(root)
    changed = {p for p in set(before) | set(after) if not p.endswith("/") and
               before.get(p) != after.get(p)}

    def rid(p):
        if p.startswith("home/pi/outbox/") and p.endswith(".csv"):
            return "R1"
        if os.path.basename(p).startswith("ack.db"):
            return "R2"
        if os.path.dirname(p) == "home/pi/nacked":
            return "R3"
        if p == "home/pi/send_target_state.json":  # R4: カーソルだけ動く。CSV 本体は変わらない
            return "R4"
        return None

    ids = {rid(p) for p in changed}
    assert None not in ids, f"R1〜R4 以外が変わった: {sorted(p for p in changed if not rid(p))}"
    assert ids == set(cr.RESET_IDS)
    assert f"home/pi/send_logs/{SEND_LOG_NAME}" not in changed
    # 「引き継ぐ/変わらない」は 1 バイトも・mtime も変わらない
    assert snapshot(root, [p for paths in KEEP_BY_ID.values() for p in paths]) == keep_before
    for k, paths in KEEP_BY_ID.items():
        assert k in cr.KEEP_IDS and paths and all(  # noqa: PT018
            snapshot(root, [p]) != {p: None} for p in paths
        ), f"{k} の実体が疑似ツリーに無い(確認になっていない)"
    resetting = [c for c in ce.CHOICES.values() if c["erases"]]
    assert resetting
    assert all(_ids(c["erases"]) == ids for c in resetting)


# --- 表示 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("cid", list(ce.CHOICES))
def test_render_has_four_sections_in_order(cid):
    text = ce.render(cid)
    labels = re.findall(r"^\s+(引き継ぐ|消える|変わる|変わらない): ", text, flags=re.M)
    assert labels == SECTION_LABELS
    assert "この選択で →" in text


@pytest.mark.parametrize("cid", [c for c, v in ce.CHOICES.items() if not v["erases"]])
def test_choice_that_discards_nothing_says_so(cid):
    assert "消える: なし" in ce.render(cid)


@pytest.mark.parametrize("cid", [c for c, v in ce.CHOICES.items() if v["erases"]])
def test_unmeasured_count_is_never_guessed(cid):
    line = [ln for ln in ce.render(cid).splitlines() if "消える:" in ln][0]
    assert "件数は確認できません" in line
    assert not re.search(r"\d", line), "測っていないのに数字を出している"


def test_measured_counts_appear_only_from_the_plan(tmp_path):
    root = make_child_tree(tmp_path)
    counts = ce.parse_counts(_plan_text(root))
    line = [ln for ln in ce.render("path_old_parent", counts).splitlines() if "消える:" in ln][0]
    assert "3 行" in line  # 送信待ち 3 行、カメラ送信 3 行、台帳 2 件
    assert "未完了 2 件" in line
    assert "旧親で登録できなかった記録のファイル 2 つ" in line
    assert "件数は確認できません" not in line


def test_zero_count_shows_nothing_to_erase(tmp_path):
    root = make_child_tree(
        tmp_path, outbox=False, nacked=False, ackdb_pending=None, send_logs=False
    )
    counts = ce.parse_counts(_plan_text(root))
    assert ce.total_of(counts) == 0
    assert "消える: なし(いま消すものはありません)" in ce.render("path_sd", counts)
    assert ce.summarize_counts(counts) == "なし"


def test_unknown_ack_count_is_reported_as_unknown(tmp_path):
    root = make_child_tree(tmp_path, ackdb_pending=None, outbox=False, nacked=False,
                           send_logs=False)
    (root / "home" / "pi" / "ack.db").write_bytes(b"not sqlite" * 30)
    counts = ce.parse_counts(_plan_text(root))
    assert "件数を確認できません" in ce.summarize_counts(counts)


def test_parse_counts_rejects_garbage_and_accepts_json():
    assert ce.parse_counts("") is None
    assert ce.parse_counts("hello") is None
    assert ce.parse_counts("{not json") is None
    got = ce.parse_counts('{"ok": true, "plan": {"TOTAL": 4, "OUTBOX_FILES": 1}}')
    assert ce.total_of(got) == 4
    got = ce.parse_counts('{"total": 0, "files": []}\nCHILD_RESET_PLAN_OK')
    assert ce.total_of(got) == 0


def test_no_system_jargon_on_screen(tmp_path):
    root = make_child_tree(tmp_path)
    counts = ce.parse_counts(_plan_text(root))
    for cid in ce.CHOICES:
        for c in (None, counts):
            text = ce.render(cid, c)
            for word in JARGON:
                assert word not in text, f"{cid}: 画面に専門用語 {word!r}"
    for word in JARGON:
        assert word not in ce.markdown()


def test_markdown_has_one_row_per_choice():
    md = ce.markdown()
    rows = [ln for ln in md.splitlines() if ln.startswith("| ") and "---" not in ln]
    assert len(rows) == len(ce.CHOICES) + 1  # 見出し行
    for cid in ce.CHOICES:
        assert f"`{cid}`" in md
    cli = subprocess.run(  # noqa: S603 (fixed argv)
        [sys.executable, str(EFFECTS), "--markdown"], capture_output=True, text=True, check=True
    )
    assert cli.stdout == md


def test_cli_show_summary_total_from_real_plan(tmp_path):
    root = make_child_tree(tmp_path)
    plan = _plan_text(root)

    def cli(*args, stdin=None):
        return subprocess.run(  # noqa: S603 (fixed argv)
            [sys.executable, str(EFFECTS), *args], input=stdin, capture_output=True, text=True,
            check=False,
        )

    shown = cli("show", "path_sd", "--counts", "-", stdin=plan)
    assert shown.returncode == 0
    assert "3 行" in shown.stdout
    assert "件数は確認できません" in cli("show", "path_sd").stdout
    assert int(cli("total", "--counts", "-", stdin=plan).stdout) > 0
    assert cli("total").stdout.strip() == "unknown"
    assert "送信待ち" in cli("summary", "--counts", "-", stdin=plan).stdout
    assert cli("show", "no_such_choice").returncode == 64
    assert "kind_move" in cli("--list").stdout


def test_source_is_python39_stdlib_only():
    src = EFFECTS.read_text(encoding="utf-8")
    tree = ast.parse(src, feature_version=(3, 9))
    mods = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            mods.add((n.module or "").split(".")[0])
    assert mods <= set(sys.stdlib_module_names)


# --- 画面文言(ユーザー決定)と、案内と質問の一致 -----------------------------------------------


def test_first_menu_wording_is_the_decided_text():
    assert ce.CHOICES["kind_move"]["title"] == (
        "引っ越し(名前と局番号をそのまま引き継ぐ。すでに動いている子を移す)"
    )
    assert ce.CHOICES["kind_new"]["title"] == (
        "新しく増設(新しい名前を付ける。局番号は空になり、あとで決める。クローンしたSDから増やす)"
    )


def test_move_says_it_carries_unsent_records_and_clone_says_it_erases_them():
    move = ce.render("kind_move")
    assert "未送信の記録も引き継ぎます" in move
    assert "別の拠点の記録を、この拠点のOracleへ送らないため" in move
    assert "クローン元の未送信の記録は消します" in ce.render("kind_new")
    assert "クローン元の未送信の記録は消します" in ce.render("clone_sd_yes")


def test_adopt_never_erases_and_shows_only_the_count():
    unknown = ce.render("path_adopt")
    assert "消える: なし(未送信の件数: 件数は確認できません)" in unknown
    counts = ce.parse_counts("OUTBOX_FILES=1\nOUTBOX_LINES=14\nTOTAL=14\n")
    shown = ce.render("path_adopt", counts)
    assert "消える: なし(未送信の件数: 送信待ちの記録ファイル 1 つ(14 行))" in shown
    assert ce.render("path_adopt", ce.parse_counts("TOTAL=0\n")).count("消える: なし") == 1
    assert not ce.CHOICES["path_adopt"]["erases"]


def test_same_site_choices_erase_nothing_and_other_site_choices_erase_exactly_r1_to_r4():
    for cid in ("old_parent_same", "sd_same", "path_adopt"):
        assert ce.CHOICES[cid]["erases"] == []
        assert "消える: なし" in ce.render(cid)
    for cid in ("old_parent_other", "sd_other", "kind_new", "clone_sd_yes"):
        assert _ids(ce.CHOICES[cid]["erases"]) == set(cr.RESET_IDS)
    # 引き継ぐ側の「未送信の記録」は R の ID を持たない(消える側にしか R を書かない)
    for cid in ("old_parent_same", "sd_same", "path_adopt"):
        inh = [i for i in ce.CHOICES[cid]["inherits"] if i["text"] == "未送信の記録"]
        assert inh
        assert not _ids(inh)


def test_discard_sentence_uses_only_measured_numbers():
    counts = ce.parse_counts("TOTAL=8\n")
    assert ce.discard_sentence(counts) == (
        "別の拠点の記録を、この拠点のOracleへ送らないため、未送信の記録8件を消します。"
    )
    unknown = ce.discard_sentence(None)
    assert "件数は確認できません" in unknown
    assert not re.search(r"\d", unknown)
    assert "クローン元の未送信の記録は消します" in ce.clone_sentence(counts)
    assert not re.search(r"\d", ce.clone_sentence(None))


def test_files_listing_comes_from_the_plan_and_has_no_guessed_numbers(tmp_path):
    root = make_child_tree(tmp_path)
    plan = _plan_text(root)
    out = ce.render_files(plan)
    assert out.startswith("  対象のファイル:")
    assert "/home/pi/outbox/a.csv → 消す" in out
    assert "→ 送信済みの扱いにする(ファイルは残す)" in out
    assert not re.search(r"\d+ 行|\d+件", out)
    assert ce.render_files("") == ""
    assert ce.render_files("TOTAL=0\n") == ""
    # JSON(child_cli reset-plan の出力)からも同じ一覧
    as_json = '{"ok": true, "files": [{"path": "home/pi/ack.db", "action": "delete", "count": 4096}]}'  # noqa: E501
    assert "/home/pi/ack.db → 消す" in ce.render_files(as_json)


def test_new_choices_have_no_jargon_on_screen():
    for cid in ("old_parent_same", "old_parent_other", "sd_same", "sd_other", "path_adopt"):
        for word in JARGON:
            assert word not in ce.render(cid), f"{cid}: {word!r}"
            assert word not in ce.CHOICES[cid]["title"]
    # 案内は、利用者が打つ命令 ssh-copy-id だけは名指しする(決定どおり)。それ以外の専門用語は出さない。  # noqa: E501
    guide = ce.guide().replace("ssh-copy-id", "")
    for word in JARGON:
        assert word not in guide, f"案内に専門用語 {word!r}"


# --- 準備の案内と、実際の質問が同じ定義から出ていること -----------------------------------------


def test_every_question_has_text_and_a_default_that_formats():
    for qid in ce.QUESTIONS:
        ce.question_text(qid, entry="e", name="n", ssid="S", suggest="g")
        ce.question_default(qid, entry="e", name="n", ssid="S", suggest="g")
    assert ce.question_text("site_same", ssid="FAC-A") == (
        "この子は、このハブと同じ工場Wi-Fi(FAC-A)の拠点で動いていましたか?"
    )
    assert ce.question_default("site_same", ssid="FAC-A") == "Y"  # 既定 Y


def test_guide_lists_exactly_the_questions_each_course_asks_in_order():
    text = ce.guide()
    assert text.startswith("始める前に準備するもの")
    for cid, course in ce.COURSES.items():
        section = text.split(f"■ {course['title']}")[1].split("■")[0].split("※")[0]
        numbered = re.findall(r"^\s+\d+\. (.+?) … ", section, flags=re.M)
        assert numbered == [ce.QUESTIONS[q]["guide"] for q, _c, _r in course["questions"]], cid
        for item in course["prepare"]:
            assert item in section
        # 聞かれる数の目安は、条件の付かない質問の数に一致
        fixed = sum(1 for _q, cond, _r in course["questions"] if not cond)
        assert f"約{fixed}問" in section
    # 各コースの質問IDは、定義が実在し variant でない(案内に出る質問)
    for course in ce.COURSES.values():
        for qid, _c, _r in course["questions"]:
            assert qid in ce.QUESTIONS
            assert "variant_of" not in ce.QUESTIONS[qid]


def test_enter_only_mark_is_derived_from_the_default_not_hand_written():
    assert ce.enter_is_enough("old_move") is True      # 既定 Y
    assert ce.enter_is_enough("register_name") is True  # 既定の入力値あり
    assert ce.enter_is_enough("old_key_done") is False  # 既定 N
    assert ce.enter_is_enough("old_host") is False     # 既定なし
    assert ce.enter_is_enough("kind") is False         # 選ぶ質問は force_answer
    text = ce.guide()
    for course in ce.COURSES.values():
        for qid, _c, _r in course["questions"]:
            line = [ln for ln in text.splitlines() if f". {ce.QUESTIONS[qid]['guide']} … " in ln][0]
            assert ("Enterだけでよい" in line) == ce.enter_is_enough(qid)


def test_guide_states_the_fixed_notes_and_the_decided_prerequisites():
    text = ce.guide()
    assert "0 を押すと、ひとつ前の質問に戻れます" in text
    assert "途中でやめても、子は変わりません" in text
    assert "空のSDからは作れません。動いている子のクローンが要ります" in text
    # 旧親から移す道はメニューから外したので、案内にも出ない
    assert "ssh-copy-id" not in text
    assert "旧親のパスワードを1回入力" not in text
    assert "引っ越し① 子のSDを書く" in text
    assert "引っ越し② すでにこのハブのAPに繋がっている子を取り込む" in text
    assert "管理者パスワード" in text
    assert "USBカードリーダ" in text
    assert "ハブのホスト名-001" in text


def test_variant_questions_point_at_a_listed_question():
    for q in ce.QUESTIONS.values():
        if "variant_of" in q:
            assert q["variant_of"] in ce.QUESTIONS
            assert "guide" in ce.QUESTIONS[q["variant_of"]]


def test_wizard_uses_every_listed_question_and_no_unknown_one():
    """案内に出る質問は、ウィザードが実際にその ID で聞いている(ずれたらここで落ちる)。"""
    text = (REPO_ROOT / "scripts" / "setup-children-wizard.sh").read_text(encoding="utf-8")
    used = set(re.findall(r"children_q_(?:ask|yn) (\w+)", text))
    # 変数経由で選ぶ variant の ID
    used |= set(re.findall(r"qid=(\w+)", text))
    listed = {q for c in ce.COURSES.values() for q, _x, _y in c["questions"]}
    listed |= {q for q, v in ce.QUESTIONS.items() if "variant_of" in v}
    assert used >= listed - {"kind_unused"}, f"案内にあるが聞いていない: {sorted(listed - used)}"
    assert used <= set(ce.QUESTIONS), f"定義にない質問: {sorted(used - set(ce.QUESTIONS))}"


def test_cli_question_default_title_guide_and_sentences():
    def cli(*args, stdin=None):
        return subprocess.run(  # noqa: S603 (fixed argv)
            [sys.executable, str(EFFECTS), *args], input=stdin, capture_output=True, text=True,
            check=False,
        )

    assert cli("question", "old_move", "entry=zero2").stdout.strip() == (
        "zero2 をこのハブへ移しますか？"
    )
    assert cli("default", "register_name", "suggest=hub-001").stdout.strip() == "hub-001"
    assert cli("question", "old_move").returncode == 64  # 必要な値が無ければ黙って空にしない
    assert cli("question", "nope").returncode == 64
    assert cli("title", "kind_move").stdout.strip().startswith("引っ越し(")
    assert cli("guide").stdout == ce.guide()
    assert "8件を消します" in cli("discard-sentence", "--counts", "-", stdin="TOTAL=8\n").stdout
    assert "件数は確認できません" in cli("discard-sentence").stdout
    assert "対象のファイル" in cli("files", "--counts", "-", stdin=_plan_text(
        make_child_tree(__import__("pathlib").Path(os.environ["CHILD_RESET_TEST_JAIL"])))).stdout
