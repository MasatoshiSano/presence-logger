# ruff: noqa: T201
"""選択肢ごとの「何が引き継がれ、何が消えるか」の定義(1か所)。標準ライブラリのみ。

ウィザードや確認画面は、選ぶ前にここから 4 区分(引き継ぐ / 消える / 変わる / 変わらない)を
平易な日本語で表示する。docs や USB の README の表も `--markdown` でここから出す。

規則:
  - 破棄しない選択でも「消える: なし」と明示する。
  - 件数は child_reset の plan で実測できたものだけ数字にする。測れないときは
    「件数は確認できません」。推測の数字は出さない。
  - 「消える」は child_reset.py の対象 ID(R1〜R4)と、他の区分は K1〜K12 と対応させる。
    食い違いはテスト(scripts/tests/test_choice_effects.py)が機械的に検出する。

使い方:
  choice_effects.py show <id> [--counts FILE|-]   4 区分を表示。--counts は child_reset の plan 出力
                                                (KEY=VALUE か JSON)。無ければ件数不明  # noqa: E501
  choice_effects.py summary [--counts FILE|-]     件数を 1 行の日本語にする(0 件なら「なし」)
  choice_effects.py total [--counts FILE|-]       消す対象の合計(数字)
  choice_effects.py files --counts FILE|-         消す対象のファイルの一覧(数字は出さない)
  choice_effects.py discard-sentence|clone-sentence --counts FILE|-
                                                  消す直前の 1 文(件数は実測のときだけ)
  choice_effects.py question <id> [k=v ...]       ウィザードの質問文(定義は QUESTIONS)
  choice_effects.py default <id> [k=v ...]        その質問の既定値
  choice_effects.py title <id>                    選択肢の見出し(メニューに出す文言)
  choice_effects.py guide                         「始める前に準備するもの」(質問と同じ定義から作る)
  choice_effects.py --markdown                    全選択肢の表(Markdown)
  choice_effects.py --list                        選択肢 ID の一覧
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys

UNKNOWN = "件数は確認できません"
NONE_ITEM = "なし"
SECTIONS = (
    ("inherits", "引き継ぐ"),
    ("erases", "消える"),
    ("changes", "変わる"),
    ("keeps", "変わらない"),
)


def _child_reset():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "child_reset.py")
    spec = importlib.util.spec_from_file_location("child_reset_ids", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(spec.name, None)
    return mod


_CR = _child_reset()
RESET_IDS = tuple(_CR.RESET_IDS)
KEEP_IDS = tuple(_CR.KEEP_IDS)


def item(text, ids=(), *, counts=False, when=""):
    """ids は child_reset の対象 ID。counts=True の項目は実測の件数を括弧で添える。"""
    return {"text": text, "ids": tuple(ids), "counts": counts, "when": when}


# --- 共通の項目 -----------------------------------------------------------------------

HOST = item("ホスト名(子の名前)", ["K1"])
STA = item("局番号", ["K2"])
JUDGE = item("判定・カメラの設定", ["K3"])
MODEL = item("カメラのモデル", ["K5"])
DONE_COPY = item("すでに届いた記録の控え", ["K10"])
CODE = item("プログラム本体", ["K9"])
LOGS = item("検知ログ・画像", ["K11"])
TMP = item("一時的な状態", ["K12"])
SEND_CFG_KEEP = item("送り先の設定(ユーザー名・パスワードなど)", ["K4"])
SERVICES_KEEP = item("サービスの設定", ["K8"])
WIFI_KEEP = item("接続する Wi-Fi", ["K6"])
KEY_KEEP = item("管理用の鍵", ["K7"])
UNSENT = item("未送信の記録", list(RESET_IDS), counts=True)


def unsent_kept(when=""):
    """引き継ぐ側の「未送信の記録」。消す対象の ID は持たない(R は「消える」にだけ書く)。"""
    return item("未送信の記録", when=when)


WIFI_TO_HUB = item("接続する Wi-Fi(このハブの AP になる)", ["K6"])
KEY_TO_HUB = item("管理用の鍵(このハブの鍵が加わる)", ["K7"])
DEST_TO_HUB = item("記録の送り先(このハブになる)", ["K4", "K8"])
HOST_NEW = item("ホスト名(新しい名前になる)", ["K1"])
STA_BLANK = item("局番号(空になる。子の画面で付け直す)", ["K2"])

# 画面に出す理由の文(1か所)。件数つきの文は discard_sentence() が作る。
KEEP_NOTE = "未送信の記録も引き継ぎます。"
DISCARD_REASON = "別の拠点の記録を、この拠点のOracleへ送らないため"
CLONE_NOTE = "クローン元の未送信の記録は消します。"
ADOPT_NOTE = (
    "取り込みでは未送信の記録を消しません。子がこのハブの AP に繋がった時点で、"
    "記録はこのハブ宛てに流れ始めているためです。件数だけ表示します。"
)
SAME_SITE_WHEN = "同じ工場Wi-Fiの拠点のとき"
OTHER_SITE_WHEN = "別の工場Wi-Fiの拠点のときだけ。件数を先にお見せします"


def _choice(title, inherits, erases, changes, keeps, *, erases_none_when="", note="",
            count_when_none=False):
    return {
        "title": title,
        "inherits": inherits,
        "erases": erases,
        "changes": changes,
        "keeps": keeps,
        "erases_none_when": erases_none_when,
        "note": note,
        "count_when_none": count_when_none,
    }


_MOVE_BASE = [HOST, STA, JUDGE, MODEL, DONE_COPY]
_MOVE_CHANGES = [WIFI_TO_HUB, KEY_TO_HUB, DEST_TO_HUB]
_MOVE_KEEPS = [CODE, LOGS, TMP]


def _move(title, *, inherit_unsent, erases, note, erases_none_when="", when=""):
    inherits = list(_MOVE_BASE)
    if inherit_unsent:
        inherits.append(unsent_kept(when))
    return _choice(
        title, inherits, erases, _MOVE_CHANGES, _MOVE_KEEPS,
        erases_none_when=erases_none_when, note=note,
    )


CHOICES = {
    # 最初の質問
    "kind_move": _move(
        "引っ越し(名前と局番号をそのまま引き継ぐ。すでに動いている子を移す)",
        inherit_unsent=True,
        when=SAME_SITE_WHEN,
        erases=[item(UNSENT["text"], UNSENT["ids"], counts=True, when=OTHER_SITE_WHEN)],
        erases_none_when="すでにこのハブの AP に居る子を取り込むとき",
        note=KEEP_NOTE + "別の拠点だったときだけ、" + DISCARD_REASON + "、未送信の記録を消します。",
    ),
    "kind_new": _choice(
        "新しく増設(新しい名前を付ける。局番号は空になり、あとで決める。クローンしたSDから増やす)",
        [JUDGE, MODEL, DONE_COPY],
        [item("クローン元の未送信の記録", UNSENT["ids"], counts=True)],
        [HOST_NEW, STA_BLANK, DEST_TO_HUB],
        [WIFI_KEEP, KEY_KEEP, CODE, LOGS, TMP],
        note=CLONE_NOTE,
    ),
    # 引っ越しの道(調べる前の、道を選ぶ画面)。メニューは 1=SD / 2=取り込み。path_old_parent は
    # 旧親から移す道が外れているので、いまメニューには出ない(定義は残す)
    "path_old_parent": _move(
        "旧親から移す(旧親がまだ動いている)",
        inherit_unsent=True,
        when="旧親の工場Wi-Fi名がこのハブと同じとき",
        erases=[item(UNSENT["text"], UNSENT["ids"], counts=True,
                     when="旧親の工場Wi-Fi名がこのハブと違うときだけ。自動で調べます")],
        note="旧親の設定を読み、このハブの工場Wi-Fi名と自動で比べます(質問はありません)。",
    ),
    "path_sd": _move(
        "子のSDを書く(旧親はもう使わない・別の工場網・子のSDをクローンした)",
        inherit_unsent=True,
        when="同じ工場Wi-Fiの拠点で動いていたとき",
        erases=[item(UNSENT["text"], UNSENT["ids"], counts=True,
                     when="別の拠点で動いていたとき。質問にひとつ答えます")],
        note="「この子は、このハブと同じ工場Wi-Fiの拠点で動いていましたか?」とひとつ質問します。",
    ),
    "path_adopt": _choice(
        "取り込む(子はもうこのハブの AP に繋がっている)",
        _MOVE_BASE + [unsent_kept()],
        [],
        [DEST_TO_HUB],
        [WIFI_KEEP, KEY_KEEP, CODE, LOGS, TMP],
        note=ADOPT_NOTE,
        count_when_none=True,
    ),
    # 道が決まったあと(旧親から移す)
    "old_parent_same": _move(
        "旧親から移す: 旧親も、このハブと同じ工場Wi-Fiの拠点",
        inherit_unsent=True,
        erases=[],
        note=KEEP_NOTE,
    ),
    "old_parent_other": _move(
        "旧親から移す: 旧親は、このハブと別の工場Wi-Fiの拠点",
        inherit_unsent=False,
        erases=[UNSENT],
        note=DISCARD_REASON + "、未送信の記録を消します。",
    ),
    # 道が決まったあと(子のSDを書く。「同じ工場Wi-Fiの拠点でしたか?」の答え)
    "sd_same": _move(
        "子のSDを書く: 同じ工場Wi-Fiの拠点で動いていた(Y)",
        inherit_unsent=True,
        erases=[],
        note=KEEP_NOTE,
    ),
    "sd_other": _move(
        "子のSDを書く: 別の拠点で動いていた(N)",
        inherit_unsent=False,
        erases=[UNSENT],
        note=DISCARD_REASON + "、未送信の記録を消します。",
    ),
    # クローン増設の「先にクローンSDへ鍵とAPを書きますか?」
    "clone_sd_yes": _choice(
        "先にクローンSDへ鍵と AP を書く(Y)",
        [JUDGE, MODEL, HOST, STA, DONE_COPY],
        [item("クローン元の未送信の記録", UNSENT["ids"], counts=True)],
        [WIFI_TO_HUB, KEY_TO_HUB, DEST_TO_HUB],
        [CODE, LOGS, TMP],
        note="ホスト名と局番号は、このあとの登録で新しい名前・空に変わります。" + CLONE_NOTE,
    ),
    "clone_sd_no": _choice(
        "SD には何も書かない(N。すでにこのハブの AP に繋がっている)",
        [JUDGE, MODEL, DONE_COPY],
        [],
        [],
        [HOST, STA, WIFI_KEEP, KEY_KEEP, SEND_CFG_KEEP, SERVICES_KEEP, CODE, LOGS, TMP],
        note="SD への書き込みでは何も消えません。このあとの登録の段階で、クローン元の"
        "未送信の記録は消えます(その前に件数を表示して確認します)。",
    ),
}


def discard_sentence(counts) -> str:
    """消す直前に見せる 1 文。件数は実測できたときだけ数字にする。"""
    t = total_of(counts)
    if t is None:
        return f"{DISCARD_REASON}、未送信の記録を消します({UNKNOWN})。"
    return f"{DISCARD_REASON}、未送信の記録{t}件を消します。"


def clone_sentence(counts) -> str:
    t = total_of(counts)
    if t is None:
        return f"{CLONE_NOTE}({UNKNOWN})"
    return f"{CLONE_NOTE}(未送信の記録{t}件)"


# --- 質問と「始める前に準備するもの」(1か所の定義) ------------------------------------------
#
# ウィザードの質問文と既定値は、ここから取る(`question` / `default` サブコマンド)。
# 準備の案内(`guide`)も同じ定義から作るので、案内と実際の質問がずれない。
# 「Enter だけでよい」かどうかは既定値から決める(手で書かない)。
#   - 既定が Y の はい/いいえ、既定値のある入力 → Enter だけでよい
#   - 既定が N の はい/いいえ、既定の無い入力、force_answer の入力 → 自分で答える

QUESTIONS = {
    "kind": {"text": "番号で選ぶ", "type": "ask", "default": "1", "force_answer": True,
             "guide": "1(引っ越し)か 2(新しく増設)を選ぶ"},
    "keep_path": {"text": "番号で選ぶ", "type": "ask", "default": "1", "force_answer": True,
                  "guide": "引っ越しの2つの道(1〜2)のどれかを選ぶ"},
    "old_host": {"text": "旧親のホスト名または工場網の IP", "type": "ask", "default": "",
                 "guide": "旧親のホスト名またはIPを入力する"},
    "old_key_done": {"text": "入れましたか？", "type": "yn", "default": "N",
                     "guide": "旧親へ公開鍵を入れたか(入れたら y)"},
    "old_move": {"text": "{entry} をこのハブへ移しますか？", "type": "yn", "default": "Y",
                 "guide": "子ごとに「移しますか？」"},
    "old_move_erase": {"text": "{entry} の未送信の記録を消して、このハブへ移しますか？",
                       "type": "yn", "default": "Y", "variant_of": "old_move"},
    "site_same": {"text": "この子は、このハブと同じ工場Wi-Fi({ssid})の拠点で動いていましたか?",
                  "type": "yn", "default": "Y",
                  "guide": "この子が同じ工場Wi-Fiの拠点で動いていたか"},
    "sd_inserted": {"text": "挿しましたか？", "type": "yn", "default": "Y",
                    "guide": "SDをカードリーダに挿したか"},
    "powered_adopt": {"text": "子の電源を入れましたか？ AP から取り込みます", "type": "yn",
                      "default": "N", "guide": "子の電源を入れたか(入れたら y)"},
    "adopt_yes": {"text": "{name} を名前と局番号そのままで取り込みますか？", "type": "yn",
                  "default": "Y", "guide": "子ごとに「取り込みますか？」"},
    "clone_write_sd": {"text": "先にクローンSDへ鍵と AP を書きますか？", "type": "yn",
                       "default": "N", "guide": "先にクローンSDへ鍵とAPを書くか(書くなら y)"},
    "clone_powered": {"text": "子の電源を入れましたか？", "type": "yn", "default": "Y",
                      "guide": "子の電源を入れたか"},
    "register_yes": {"text": "{name} を新しい子として改名登録しますか？", "type": "yn",
                     "default": "Y", "guide": "子ごとに「改名登録しますか？」"},
    "register_yes_erase": {
        "text": "{name} の未送信の記録を消して、新しい子として改名登録しますか？",
        "type": "yn", "default": "Y", "variant_of": "register_yes",
    },
    "register_name": {"text": "新しいホスト名（局番号は空になります）", "type": "ask",
                      "default": "{suggest}",
                      "guide": "新しい名前(Enterなら 既定のホスト名-001)"},
}

# 各コースの (質問ID, 条件の説明, 子の数だけ繰り返すか)。条件の説明がある質問は聞かれないこともある。  # noqa: E501
# メニューから外した道。ウィザードの関数は残してあるが、案内(guide)には出さない。
RETIRED_COURSES = {
    "move_old_parent": {
        "title": "引っ越し(外した道) 旧親から移す",
        "prepare": [
            "旧親のホスト名またはIP",
            "旧親へ入る手段: ssh-copy-id で、旧親のパスワードを1回入力します",
        ],
        "questions": [
            ("kind", "", False), ("keep_path", "", False), ("old_host", "", False),
            ("old_key_done", "", False), ("old_move", "", True),
            ("site_same", "旧親の設定から自動で判定できなかったときだけ", True),
        ],
    },
}

COURSES = {
    "move_sd": {
        "title": "引っ越し① 子のSDを書く",
        "prepare": [
            "子のSD(動いている子のクローン)とUSBカードリーダ",
            "この機械の管理者パスワード(書き込みのときに聞かれます)",
        ],
        "questions": [
            ("kind", "", False), ("keep_path", "", False), ("sd_inserted", "", False),
            ("site_same", "", False), ("powered_adopt", "", False),
            ("adopt_yes", "電源を入れたとき", True),
        ],
    },
    "move_adopt": {
        "title": "引っ越し② すでにこのハブのAPに繋がっている子を取り込む",
        "prepare": ["子の電源が入っていて、このハブのAPに繋がっている状態"],
        "questions": [("kind", "", False), ("keep_path", "", False), ("adopt_yes", "", True)],
    },
    "new": {
        "title": "新しく増設",
        "prepare": [
            "マスターの子のSDのクローンと、USBカードリーダ",
            "新しいホスト名の確認(既定は ハブのホスト名-001)",
        ],
        "questions": [
            ("kind", "", False), ("clone_write_sd", "", False),
            ("sd_inserted", "SDへ書くと答えたときだけ", False),
            ("clone_powered", "SDへ書くと答えたときだけ", False),
            ("register_yes", "", True), ("register_name", "", True),
        ],
    },
}

GUIDE_COMMON = (
    "途中で 0 を押すと、ひとつ前の質問に戻れます。",
    "途中でやめても、子は変わりません(子やSDに書き込むのは、最後の質問に答えたあとです)。",
    "空のSDからは作れません。動いている子のクローンが要ります。",
)


def question_text(qid: str, **kw) -> str:
    return QUESTIONS[qid]["text"].format(**kw)


def question_default(qid: str, **kw) -> str:
    return QUESTIONS[qid]["default"].format(**kw)


def enter_is_enough(qid: str) -> bool:
    q = QUESTIONS[qid]
    if q.get("force_answer"):
        return False
    if q["type"] == "yn":
        return q["default"].upper().startswith("Y")
    return bool(q["default"])


def course_questions(course: str):
    """案内に出す質問(ID, 条件の説明, 繰り返し)。"""
    return COURSES[course]["questions"]


def guide() -> str:
    out = ["始める前に準備するもの", ""]
    for c in COURSES.values():
        qs = c["questions"]
        fixed = sum(1 for _q, cond, _rep in qs if not cond)
        out.append(f"■ {c['title']}")
        out.append("  用意するもの:")
        out += [f"    ・{x}" for x in c["prepare"]]
        out.append(
            f"  聞かれる質問は、順に約{fixed}問です(子が複数いるときは、その子の分だけ増えます):"
        )
        for n, (qid, cond, rep) in enumerate(qs, 1):
            q = QUESTIONS[qid]
            how = "Enterだけでよい" if enter_is_enough(qid) else "自分で答える"
            tail = f"〔{cond}〕" if cond else ""
            if rep:
                tail += "〔子の数だけ〕"
            out.append(f"    {n}. {q['guide']} … {how}{tail}")
        out.append("")
    out += [f"※{x}" for x in GUIDE_COMMON]
    return "\n".join(out) + "\n"


# --- 件数 -----------------------------------------------------------------------------


def _int(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def parse_counts(text: str):
    """child_reset の plan 出力(KEY=VALUE の行 / JSON)や child_cli reset-plan の JSON を dict に。

    読めなければ None(= 件数は確認できません)。"""
    text = (text or "").strip()
    if not text:
        return None
    if text.startswith("{"):
        data = None
        # child_reset --json は JSON の 1 行のあとに番兵の行が続く
        for cand in (text, text.splitlines()[0]):
            try:
                data = json.loads(cand)
                break
            except ValueError:
                continue
        if data is None:
            return None
        if isinstance(data, dict) and isinstance(data.get("plan"), dict):
            data = data["plan"]
        if not isinstance(data, dict):
            return None
        out = {str(k).upper(): v for k, v in data.items() if k != "files"}
    else:
        out = {}
        for line in text.splitlines():
            k, sep, v = line.partition("=")
            if sep and k.isupper() and k != "FILE":
                out[k] = v.strip()
    if _int(out.get("TOTAL")) is None:
        return None
    return out


ACTION_JP = {
    "delete": "消す",
    "mark-sent": "送信済みの扱いにする(ファイルは残す)",
}


def files_of(text: str):
    """plan 出力から (パス, 操作) の一覧。件数の単位が行・バイトで混ざるので数字は出さない。"""
    text = (text or "").strip()
    rows = []
    if text.startswith("{"):
        for cand in (text, text.splitlines()[0]):
            try:
                data = json.loads(cand)
            except ValueError:
                continue
            if isinstance(data, dict):
                for f in data.get("files") or []:
                    if isinstance(f, dict) and f.get("path"):
                        rows.append((str(f["path"]), str(f.get("action") or "")))
            return rows
        return rows
    for line in text.splitlines():
        if line.startswith("FILE="):
            parts = line[len("FILE="):].split("\t")
            if parts and parts[0]:
                rows.append((parts[0], parts[1] if len(parts) > 1 else ""))
    return rows


def render_files(text: str, *, indent: str = "  ") -> str:
    rows = files_of(text)
    if not rows:
        return ""
    lines = [f"{indent}対象のファイル:"]
    for path, action in rows:
        lines.append(f"{indent}  - /{path.lstrip('/')} → {ACTION_JP.get(action, action)}")
    return "\n".join(lines)


def total_of(counts) -> int | None:
    return None if counts is None else _int(counts.get("TOTAL"))


def summarize_counts(counts) -> str:
    """実測の件数を 1 行の日本語に。0 件なら「なし」。None なら「件数は確認できません」。"""
    if counts is None:
        return UNKNOWN
    if total_of(counts) == 0:
        return NONE_ITEM
    parts = []
    n_ob, n_lines = _int(counts.get("OUTBOX_FILES")) or 0, _int(counts.get("OUTBOX_LINES")) or 0
    if n_ob:
        parts.append(f"送信待ちの記録ファイル {n_ob} つ({n_lines} 行)")
    sl = _int(counts.get("SENDLOG_PENDING_LINES")) or 0
    if sl:
        parts.append(f"カメラが送る予定の記録 {sl} 行")
    pend = counts.get("ACKDB_PENDING")
    if str(pend) == "unknown":
        parts.append("送信の控え(台帳)の未完了は件数を確認できません")
    elif _int(pend):
        parts.append(f"送信の控え(台帳)の未完了 {_int(pend)} 件")
    nk = _int(counts.get("NACKED_FILES")) or 0
    if nk:
        parts.append(f"旧親で登録できなかった記録のファイル {nk} つ")
    return "・".join(parts) or NONE_ITEM


# --- 表示 -----------------------------------------------------------------------------


def _render_item(it, counts, *, show_when=True) -> str:
    text = it["text"]
    if it["counts"]:
        text += f"({summarize_counts(counts)})"
    if it["when"] and show_when:
        text += f"〔{it['when']}〕"
    return text


def render(choice_id: str, counts=None, *, indent: str = "  ") -> str:
    """選択肢の 4 区分を表示用の文字列にする。counts は parse_counts の結果(測れなければ None)。"""
    c = CHOICES[choice_id]
    lines = [f"{indent}この選択で →"]
    for key, label in SECTIONS:
        items = c[key]
        if key == "erases" and not items and c["count_when_none"]:
            body = f"{NONE_ITEM}(未送信の件数: {summarize_counts(counts)})"
        elif key == "erases" and counts is not None and total_of(counts) == 0:
            body = "なし(いま消すものはありません)"
        elif not items:
            body = NONE_ITEM
        else:
            body = " / ".join(_render_item(i, counts) for i in items)
            if key == "erases" and c["erases_none_when"]:
                body += f" / なし〔{c['erases_none_when']}〕"
        lines.append(f"{indent}  {label}: {body}")
    if c["note"]:
        lines.append(f"{indent}  ※{c['note']}")
    return "\n".join(lines)


def markdown() -> str:
    out = [
        "| 選択 | 引き継ぐ | 消える | 変わる | 変わらない |",
        "|---|---|---|---|---|",
    ]
    for cid, c in CHOICES.items():
        cells = []
        for key, _label in SECTIONS:
            items = c[key]
            body = "<br>".join(_render_item(i, None) for i in items) if items else NONE_ITEM
            if key == "erases" and items and c["erases_none_when"]:
                body += f"<br>なし〔{c['erases_none_when']}〕"
            cells.append(body.replace("|", "\\|"))
        out.append(f"| {c['title']} (`{cid}`) | " + " | ".join(cells) + " |")
    return "\n".join(out) + "\n"


def _read_text(arg):
    if arg is None:
        return ""
    try:
        return sys.stdin.read() if arg == "-" else open(arg, encoding="utf-8").read()  # noqa: SIM115
    except OSError:
        return ""


def _read_counts(arg):
    if arg is None:
        return None
    return parse_counts(_read_text(arg))


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv == ["--markdown"]:
        sys.stdout.write(markdown())
        return 0
    if argv == ["--list"]:
        print("\n".join(CHOICES))
        return 0
    counts_arg = None
    if "--counts" in argv:
        i = argv.index("--counts")
        if i + 1 >= len(argv):
            print("--counts にはファイルか - を指定してください", file=sys.stderr)
            return 64
        counts_arg = argv[i + 1]
        del argv[i:i + 2]
    if not argv:
        print(__doc__, file=sys.stderr)
        return 64
    cmd = argv[0]
    if cmd == "show" and len(argv) == 2 and argv[1] in CHOICES:
        print(render(argv[1], _read_counts(counts_arg)))
        return 0
    if cmd == "summary" and len(argv) == 1:
        print(summarize_counts(_read_counts(counts_arg)))
        return 0
    if cmd == "files" and len(argv) == 1:
        text = _read_text(counts_arg)
        out = render_files(text)
        if out:
            print(out)
        return 0
    if cmd in ("discard-sentence", "clone-sentence") and len(argv) == 1:
        counts = _read_counts(counts_arg)
        print(discard_sentence(counts) if cmd == "discard-sentence" else clone_sentence(counts))
        return 0
    if cmd == "title" and len(argv) == 2 and argv[1] in CHOICES:
        print(CHOICES[argv[1]]["title"])
        return 0
    if cmd == "guide" and len(argv) == 1:
        sys.stdout.write(guide())
        return 0
    if cmd in ("question", "default") and len(argv) >= 2 and argv[1] in QUESTIONS:
        kw = dict(a.partition("=")[::2] for a in argv[2:])
        try:
            fn = question_text if cmd == "question" else question_default
            print(fn(argv[1], **kw))
        except KeyError as e:
            print(f"質問に必要な値がありません: {e}", file=sys.stderr)
            return 64
        return 0
    if cmd == "total" and len(argv) == 1:
        t = total_of(_read_counts(counts_arg))
        print("unknown" if t is None else t)
        return 0
    print(f"使い方が違います: {' '.join(argv)}", file=sys.stderr)
    return 64


if __name__ == "__main__":
    raise SystemExit(main())
