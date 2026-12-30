"""パイプライン監視から「表示から外す／戻す」ための書き手。

fleet/hidden_children.json へ {entry, device_id, hidden_at} を1件足す(戻すときは除く)。
形式と規則は fleet_ui/hidden.py の書き手と同じ:
  - 原子的な書き込み(同じディレクトリの一時ファイル → os.replace。途中で落ちても元は壊れない)
  - ハブ自身のホスト名・空・不正な形の device_id は拒否
  - 壊れた/読めないファイルの上には書かない(読み手は fail-open だが、書き手は安全側で止まる)
そのうえで、名簿(fleet/children.conf)にいる子は拒否する(フリート監視の「外す」の担当)。

記録(record_inbox)・名簿・子ラズパイには一切触らない。書くのは非表示リスト1ファイルだけ。
書いたあとは hidden.load_hidden_ids(=読み手)に聞き直し、効いていなければ成功と言わない。

~/Desktop へコピーされるので fleet_ui は import しない。標準ライブラリのみ。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pipeline_monitor.hidden import _read_inventory, load_hidden_ids, norm

try:                                   # 非表示リストは Linux(ラズパイ)でしか書かない
    import fcntl
except ImportError:                    # pragma: no cover
    fcntl = None  # type: ignore[assignment]

VERSION = 1
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}\Z")
_LOCK_WAIT_S = 3.0


@dataclass(frozen=True)
class Outcome:
    """操作の結果。ok=False のときも message は画面にそのまま出せる平易な文。"""
    ok: bool
    message: str


class _RefuseError(Exception):
    """書かずに止める理由(message は画面用)。"""


def valid_device_id(device_id: object) -> bool:
    return isinstance(device_id, str) and bool(_DEVICE_ID_RE.match(device_id))


class _DirLock:
    """非表示リストの置き場所(ディレクトリ)に flock をかける。

    同時に2つの書き手が「読む→足す→置き換える」をすると片方の変更が消えるので、
    パイプライン監視どうしはこれで順番待ちにする。ロックファイルを増やさないため
    ディレクトリそのものをロックする。
    """

    def __init__(self, directory: Path):
        self._dir = directory
        self._fd: int | None = None

    def __enter__(self):
        try:
            self._fd = os.open(self._dir, os.O_RDONLY)
        except OSError as e:
            raise _RefuseError(
                f"非表示リストの置き場所を開けません({type(e).__name__})。何も書いていません"
            ) from e
        if fcntl is None:              # pragma: no cover
            return self
        deadline = time.monotonic() + _LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError as e:
                if time.monotonic() >= deadline:
                    os.close(self._fd)
                    self._fd = None
                    raise _RefuseError(
                        "ほかの操作が非表示リストを使用中です。少し待ってからやり直してください"
                    ) from e
                time.sleep(0.05)

    def __exit__(self, *exc):
        if self._fd is not None:
            os.close(self._fd)         # close でロックも外れる
            self._fd = None
        return False


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, path.stat().st_mode & 0o777 if path.exists() else 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_hidden_raw(path: Path) -> tuple[list, int]:
    """(生の一覧, version)。無ければ ([], VERSION)。壊れ/読めないなら _RefuseError。

    1件ずつは作り直さずそのまま返す(読めない行や余分な項目も、書き戻しで失わない)。
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], VERSION
    except (OSError, UnicodeDecodeError) as e:
        raise _RefuseError(
            f"非表示リストを読めません({type(e).__name__})。壊さないよう、何も書いていません"
        ) from e
    try:
        data = json.loads(raw)
        items = data["hidden"]
        if not isinstance(items, list):
            raise TypeError("hidden is not a list")
    except (ValueError, KeyError, TypeError) as e:
        raise _RefuseError(
            "非表示リストが壊れています。壊れた中身を消さないよう、何も書いていません"
        ) from e
    ver = data.get("version")
    return items, ver if isinstance(ver, int) else VERSION


def _save(path: Path, items: list, version: int) -> None:
    try:
        _atomic_write(path, json.dumps({"version": version, "hidden": items},
                                       ensure_ascii=False, indent=2) + "\n")
    except OSError as e:
        raise _RefuseError(f"書き込めませんでした({type(e).__name__})。変更されていません") from e


class HiddenManager:
    """名簿・非表示リストの場所とハブ自身の名前を持ち、外す/戻す/分類をする。"""

    def __init__(self, inventory_path, hidden_path, hub_names: Iterable[str]):
        self.inventory_path = Path(inventory_path)
        self.hidden_path = Path(hidden_path)
        self.hub_names = tuple(h for h in hub_names if h)

    # --- 分類(画面に出す印。実際の拒否は hide() が書く直前にもう一度やる) -----------

    def _hub_set(self) -> set[str]:
        return {norm(h) for h in self.hub_names if h.strip()}

    def roster_norms(self) -> set[str] | None:
        """名簿の正規化名の集合。読めなければ None(「名簿にいない」と決めつけない)。"""
        try:
            return {norm(e) for e in _read_inventory(self.inventory_path)}
        except (OSError, UnicodeDecodeError):
            return None

    def classify(self, device_id: str, hidden_ids: set[str], roster: set[str] | None) -> str:
        """"hub" | "roster" | "hidden" | "visible" | "unknown"(名簿が読めず判定不能)。"""
        if not device_id or norm(device_id) in self._hub_set():
            return "hub"
        if device_id in hidden_ids:
            return "hidden"
        if roster is None:
            return "unknown"
        return "roster" if norm(device_id) in roster else "visible"

    # --- 外す -------------------------------------------------------------------

    def hide(self, device_id: str, *, now: datetime | None = None) -> Outcome:
        try:
            return self._hide(device_id, now)
        except _RefuseError as r:
            return Outcome(False, str(r))
        except OSError as e:           # 想定外の入出力失敗も、成功とは言わない
            return Outcome(False, f"外せませんでした({type(e).__name__})。変更されていません")

    def _hide(self, device_id: str, now: datetime | None) -> Outcome:
        if not valid_device_id(device_id):
            raise _RefuseError("この名前は使えない形のため、外せません")
        if norm(device_id) in self._hub_set():
            raise _RefuseError("これはこのコピー元のラズパイ自身の名前です。外せません")
        with _DirLock(self.hidden_path.parent):
            roster = self.roster_norms()
            if roster is None:
                raise _RefuseError("名簿を読めないため、名簿の子でないと確認できません。外していません")  # noqa: E501
            if norm(device_id) in roster:
                raise _RefuseError(
                    f"{device_id} は名簿にいる子です。フリート監視の「外す」で外してください")
            items, version = _read_hidden_raw(self.hidden_path)
            entry = device_id.lower()
            kept = [i for i in items
                    if not (isinstance(i, dict) and i.get("entry") == entry)]
            kept.append({
                "entry": entry, "device_id": device_id,
                "hidden_at": (now or datetime.now().astimezone()).isoformat(timespec="seconds"),
            })
            _save(self.hidden_path, kept, version)
            # 書いた側でなく読む側(表示で使う規則そのもの)に聞く。
            ids, warn = load_hidden_ids(self.inventory_path, self.hidden_path, self.hub_names)
        if warn or device_id not in ids:
            return Outcome(False, f"外せたか確認できません({warn or '読み戻しで効いていません'})")
        return Outcome(True, f"{device_id} を表示から外しました。記録は消えていません")

    # --- 戻す -------------------------------------------------------------------

    def unhide(self, device_id: str) -> Outcome:
        try:
            return self._unhide(device_id)
        except _RefuseError as r:
            return Outcome(False, str(r))
        except OSError as e:
            return Outcome(False, f"戻せませんでした({type(e).__name__})。変更されていません")

    def _unhide(self, device_id: str) -> Outcome:
        if not isinstance(device_id, str) or not device_id.strip():
            raise _RefuseError("名前が空のため、戻せません")
        with _DirLock(self.hidden_path.parent):
            items, version = _read_hidden_raw(self.hidden_path)
            low = device_id.lower()
            kept = [i for i in items
                    if not (isinstance(i, dict)
                            and (i.get("device_id") == device_id or i.get("entry") == low))]
            if len(kept) != len(items):
                _save(self.hidden_path, kept, version)
            ids, warn = load_hidden_ids(self.inventory_path, self.hidden_path, self.hub_names)
        if warn:
            return Outcome(False, f"戻せたか確認できません({warn})")
        if device_id in ids:
            return Outcome(False, "戻せたか確認できません(読み戻しでまだ隠れています)")
        return Outcome(True, f"{device_id} を表示に戻しました")
