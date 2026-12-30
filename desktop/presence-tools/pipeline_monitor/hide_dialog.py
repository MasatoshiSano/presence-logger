"""「表示から外す／戻す」の対話画面。curses には依存しない純粋な状態機械。

[h] で開く → ↑↓ で子を選ぶ → Enter → 確認文 → [y] で実行 → 結果(何かキーで閉じる)。
  選べる子 : 受信記録にいる子(隠している子も含む)
  外せる   : 名簿にいない子だけ。名簿にいる子・ハブ自身は理由を出して実行させない
  戻せる   : 隠している子を選んで Enter
描画は dashboard 側が lines() の文字列を出すだけ。ロジックはここに寄せてテストする。
"""
from __future__ import annotations

from dataclasses import dataclass

from pipeline_monitor.hidden_writer import HiddenManager, Outcome

KEY_UP = {ord("k"), 259}        # curses.KEY_UP = 259
KEY_DOWN = {ord("j"), 258}      # curses.KEY_DOWN = 258
KEY_ENTER = {10, 13, 343}       # \n, \r, curses.KEY_ENTER
KEY_ESC = {27}

HINT_ROSTER = "フリート監視の「外す」で外してください"

_BADGE = {
    "visible": "表示中",
    "hidden": "外し済み",
    "roster": "名簿の子",
    "hub": "コピー元自身",
    "unknown": "名簿不明",
}


@dataclass(frozen=True)
class Item:
    device_id: str
    records: int | None        # 受信記録の件数。記録が(今は)見つからない外し済みの子は None
    kind: str


def build_items(
    devices: list, hidden_ids: set[str], manager: HiddenManager
) -> list[Item]:
    """受信記録の子(devices: device_id と count を持つ行)と、外し済みの子を並べる。

    外し済みの子はふだんの画面から消えているので、戻せるようにここへ必ず含める。
    """
    roster = manager.roster_norms()
    counts: dict[str, int | None] = {}
    for d in devices:
        if d.device_id:
            counts[d.device_id] = d.count
    for h in hidden_ids:
        counts.setdefault(h, None)
    order = {"visible": 0, "unknown": 0, "hidden": 1, "roster": 2, "hub": 3}
    items = [Item(did, n, manager.classify(did, hidden_ids, roster))
             for did, n in counts.items()]
    items.sort(key=lambda i: (order[i.kind], i.device_id))
    return items


def confirm_text(item: Item) -> list[str]:
    """外す/戻す前の確認文。消える・変わる・変わらないを平易に。"""
    did = item.device_id
    if item.kind == "hidden":
        return [
            f"{did} を、パイプライン監視の表示に戻します。",
            "戻る:     ①〜④の画面に、この子の行がまた出ます",
            "変わらない: 記録・名簿・子ラズパイ本体",
            "[y] 戻す   [n] やめる",
        ]
    return [
        f"{did} を、パイプライン監視の表示から外します。記録は消えません。",
        "消える:   ①〜④の画面から、この子の行(件数の合計は変わりません)",
        "変わる:   ①に「非表示の子 N台」と出ます",
        "変わらない: 記録(Oracleへの送信も続く)・フリート監視の名簿・子ラズパイ本体",
        "戻し方:   このメニューで「外し済み」の子を選んで Enter",
        "[y] 外す   [n] やめる",
    ]


def refusal_text(item: Item) -> str | None:
    """選んだだけで分かる拒否理由。実行できるなら None。"""
    if item.kind == "roster":
        return f"{item.device_id} は名簿にいる子です。{HINT_ROSTER}"
    if item.kind == "hub":
        return "これはこのコピー元のラズパイ自身です。外せません"
    return None


class HideDialog:
    def __init__(self, manager: HiddenManager, items: list[Item]):
        self.manager = manager
        self.items = items
        self.cursor = 0
        self.mode = "pick"              # pick | confirm | result
        self.notice = ""                # pick 画面の下に出す一言(拒否理由など)
        self.result: Outcome | None = None
        self.closed = False

    # --- キー ---------------------------------------------------------------------

    def handle_key(self, ch: int) -> None:
        if self.mode == "result":
            self.closed = True
        elif self.mode == "confirm":
            self._confirm_key(ch)
        else:
            self._pick_key(ch)

    def _pick_key(self, ch: int) -> None:
        if ch in KEY_ESC or ch in (ord("q"), ord("Q"), ord("h"), ord("H")):
            self.closed = True
        elif ch in KEY_UP and self.items:
            self.cursor = (self.cursor - 1) % len(self.items)
            self.notice = ""
        elif ch in KEY_DOWN and self.items:
            self.cursor = (self.cursor + 1) % len(self.items)
            self.notice = ""
        elif ch in KEY_ENTER and self.items:
            item = self.items[self.cursor]
            why = refusal_text(item)
            if why:
                self.notice = why
            else:
                self.mode = "confirm"

    def _confirm_key(self, ch: int) -> None:
        if ch in (ord("y"), ord("Y")):
            item = self.items[self.cursor]
            self.result = (self.manager.unhide(item.device_id) if item.kind == "hidden"
                           else self.manager.hide(item.device_id))
            self.mode = "result"
        else:                           # y 以外はすべて「やめる」(誤操作で書かない)
            self.mode = "pick"
            self.notice = ""

    # --- 表示 ---------------------------------------------------------------------

    def lines(self) -> list[str]:
        if self.mode == "result" and self.result is not None:
            mark = "✓" if self.result.ok else "⚠"
            return [f"{mark} {self.result.message}", "", "(何かキーで閉じる)"]
        if self.mode == "confirm":
            return confirm_text(self.items[self.cursor])
        out = ["表示から外す／戻す   ↑↓選ぶ  Enter決定  Esc閉じる", ""]
        if not self.items:
            out.append("(受信記録にまだ子がいません)")
        for n, it in enumerate(self.items):
            cnt = "記録なし" if it.records is None else f"記録{it.records}件"
            out.append(f"{'>' if n == self.cursor else ' '} {it.device_id:<24} "
                       f"{_BADGE.get(it.kind, it.kind):<10} {cnt}")
        if self.notice:
            out += ["", f"⚠ {self.notice}"]
        return out
