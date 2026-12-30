"""フリート監視で「外した子」を、パイプライン監視の表示から除く（読み取り専用）。

非表示リスト(fleet/hidden_children.json)の1件 h は、名簿のどの行 e についても
    e == h.entry   でも   norm(e) == h.device_id   でもないときだけ効く。
(同じ名前、または同じ監視名で付け直すと自動で戻る。)
norm(e) = 小文字化して末尾の ".local" を除いたもの。

安全側の方針(fail-open): ファイルが無い・壊れている・名簿が読めない、のどれでも
「何も隠さない」。壊れ/名簿不明のときは警告文を返し、画面に出す。
device_id が空、またはハブ自身のホスト名のものは、書き手が拒否する前提だが
読み手でも無視する(ハブ自身のカメラ検知が消える事故を防ぐ)。

標準ライブラリのみ。fleet_ui は import しない(この監視は ~/Desktop へコピーされる)。
"""
from __future__ import annotations

import json
import os
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from pipeline_monitor.model import InboxView, MqttMsg


def norm(name: str) -> str:
    s = name.strip().lower()
    return s[: -len(".local")] if s.endswith(".local") else s


def _read_inventory(path: Path) -> list[str]:
    """名簿の有効行(コメント除去・前後空白除去)。読めなければ OSError。"""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.split("#", 1)[0].strip()
        if s:
            out.append(s)
    return out


def load_hidden_ids(
    inventory_path: str | os.PathLike,
    hidden_path: str | os.PathLike,
    hub_names: Iterable[str],
) -> tuple[set[str], str | None]:
    """いま効いている非表示の device_id 集合と、警告文(無ければ None)。"""
    hidden_file = Path(hidden_path)
    try:
        raw = hidden_file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return set(), None
    except OSError as e:
        return set(), f"非表示リストを読めません({type(e).__name__})。何も隠していません"
    try:
        data = json.loads(raw)
        items = data["hidden"]
        if not isinstance(items, list):
            raise TypeError("hidden is not a list")
    except (ValueError, KeyError, TypeError):
        return set(), "非表示リストが壊れています。何も隠していません"

    try:
        inventory = _read_inventory(Path(inventory_path))
    except (OSError, UnicodeDecodeError):
        if not items:
            return set(), None
        return set(), "名簿を読めません。何も隠していません"
    inv_set = set(inventory)
    inv_norm = {norm(e) for e in inventory}
    hubs = {norm(h) for h in hub_names if h}

    hidden: set[str] = set()
    for h in items:
        if not isinstance(h, dict):
            continue
        entry = h.get("entry")
        dev = h.get("device_id")
        if not isinstance(dev, str) or not dev.strip():
            continue
        if norm(dev) in hubs:
            continue
        if isinstance(entry, str) and entry in inv_set:
            continue          # 同じ名前で付け直された
        if dev in inv_norm:
            continue          # 監視名が一致する名前で付け直された
        hidden.add(dev)
    return hidden, None


class HiddenLoader:
    """2つのファイルの更新時刻が変わったときだけ読み直す(worker スレッド用)。

    描画ループからは呼ばない。ファイルが無くなった/現れた場合も更新として扱う。
    """

    def __init__(self, inventory_path, hidden_path, hub_names: Iterable[str]):
        self._inv = inventory_path
        self._hid = hidden_path
        self._hubs = tuple(hub_names)
        self._sig: tuple | None = None
        self._ids: set[str] = set()
        self._warn: str | None = None

    @staticmethod
    def _mtime(p) -> int | None:
        try:
            return os.stat(p).st_mtime_ns
        except OSError:
            return None

    def poll(self) -> tuple[set[str], str | None]:
        sig = (self._mtime(self._inv), self._mtime(self._hid))
        if sig != self._sig:
            self._sig = sig
            self._ids, self._warn = load_hidden_ids(self._inv, self._hid, self._hubs)
        return set(self._ids), self._warn


def filter_inbox_view(view: InboxView | None, hidden: set[str]) -> InboxView | None:
    """③④①用。行と device 集計から隠す子を除く。件数(received/sent/failed/total)は
    DB 全体の値のまま(非表示の子の分を含む)。"""
    if view is None or not hidden:
        return view
    return replace(
        view,
        rows=[r for r in view.rows if r.device_id not in hidden],
        devices=[d for d in view.devices if d.device_id not in hidden],
    )


def filter_msgs(msgs: list[MqttMsg], hidden: set[str]) -> list[MqttMsg]:
    if not hidden:
        return msgs
    return [m for m in msgs if m.device_id not in hidden]


def hidden_note(hidden: set[str]) -> str | None:
    if not hidden:
        return None
    return f"非表示の子 {len(hidden)}台(記録は受け取り続けています)"
