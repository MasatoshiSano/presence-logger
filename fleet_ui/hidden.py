"""「外した子」の非表示リスト。

フリート監視で「外す」と、名簿(fleet/children.conf)から1行を除き、同時にこのリスト
(fleet/hidden_children.json)へ {entry, device_id, hidden_at} を足す。パイプライン監視は
このリストを読んで、外した子の行を出さない。子ラズパイ本体・Oracle・ハブの受信記録は
一切触らない(子は動き続け、記録は届き続ける)。

どの非表示が「効く」かは読む側の規則だけで決まる(ウィザードのコードは変えない):

    非表示の1件 h が効くのは、名簿のどの行 e についても
    e == h.entry でも norm(e) == h.device_id でもないときだけ。
    norm(e) = 小文字化して末尾の ".local" を除いたもの。

つまり「子をこのハブへ付ける」で同じ名前に付け直せば、リストを触らなくても監視へ戻る。
読み取りに失敗したら何も隠さない(fail-open)。

パイプライン監視(desktop/presence-tools/pipeline_monitor/hidden.py)は Desktop へコピーされ
fleet_ui を import できないので、同じ規則を向こうにも持つ。両側のテストは同じ表を使う。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from fleet_ui.discovery import run_cmd

REPO = Path(__file__).resolve().parents[1]
HIDDEN_PATH = REPO / "fleet" / "hidden_children.json"

VERSION = 1

# device_id として受け付ける形。ホスト名由来なので英数と . _ - だけ。
# 空白・改行・制御文字・先頭 '-' (コマンドの引数として解釈される)は入れない。
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}\Z")


def norm(name: str) -> str:
    """名簿のエントリ名を device_id と比べられる形にする。"""
    s = name.strip().lower()
    return s[: -len(".local")] if s.endswith(".local") else s


def valid_device_id(device_id: object) -> bool:
    return isinstance(device_id, str) and bool(_DEVICE_ID_RE.match(device_id))


def hub_self_names(hub_hostname: str = "", site_hub: str = "") -> set[str]:
    """ハブ自身の名前(正規化済み)。これと同じ device_id は隠さない。"""
    return {norm(n) for n in (hub_hostname, site_hub) if n and n.strip()}


def load_hidden(path: Path | None = None) -> tuple[list[dict], str | None]:
    """非表示リストを読む。(エントリ一覧, 警告)。

    ファイルが無ければ ([], None)。壊れていれば ([], 警告文)。
    警告があるときは呼び出し側がこのファイルを書き換えてはいけない(壊れた中身を消さない)。
    """
    p = path or HIDDEN_PATH
    if not p.exists():
        return [], None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return [], f"{p.name} を読めません({e})。何も隠していません"
    items = d.get("hidden") if isinstance(d, dict) else None
    if not isinstance(items, list):
        return [], f"{p.name} の形式が不正です。何も隠していません"
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        entry, did = it.get("entry"), it.get("device_id")
        if isinstance(entry, str) and isinstance(did, str):
            out.append({
                "entry": entry, "device_id": did,
                "hidden_at": it.get("hidden_at") if isinstance(it.get("hidden_at"), str) else "",
            })
    return out, None


def _atomic_write(path: Path, text: str) -> None:
    """同じディレクトリの一時ファイル → os.replace。途中で落ちても元のファイルは壊れない。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o777)
        else:
            os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str) -> None:
    _atomic_write(path, text)


def save_hidden(items: list[dict], path: Path | None = None) -> None:
    p = path or HIDDEN_PATH
    _atomic_write(p, json.dumps({"version": VERSION, "hidden": items},
                                ensure_ascii=False, indent=2) + "\n")


def effective_hidden(
    hidden: list[dict], inventory: list[str], hub_names: set[str]
) -> list[dict]:
    """いま効いている非表示だけを返す(上の規則)。"""
    inv = set(inventory)
    inv_norm = {norm(e) for e in inventory}
    out = []
    for h in hidden:
        did = h.get("device_id") or ""
        if not did or norm(did) in hub_names:
            continue
        if h.get("entry") in inv or did in inv_norm:
            continue
        out.append(h)
    return out


def hidden_device_ids(hidden: list[dict], inventory: list[str], hub_names: set[str]) -> set[str]:
    return {h["device_id"] for h in effective_hidden(hidden, inventory, hub_names)}


def prune_stale(
    inventory: list[str], hub_names: set[str], path: Path | None = None
) -> list[dict]:
    """効いている非表示を返し、効かなくなった行はファイルから掃除する。

    掃除は整理にすぎない(規則だけで正しく動く)ので、壊れたファイルは触らず、
    書けなくても黙って続ける。
    """
    p = path or HIDDEN_PATH
    items, warn = load_hidden(p)
    if warn:
        return []
    live = effective_hidden(items, inventory, hub_names)
    if len(live) != len(items):
        try:
            save_hidden(live, p)
        except OSError:
            pass
    return live


def add_hidden(
    entry: str, device_id: str, *, path: Path | None = None, now: datetime | None = None
) -> list[dict]:
    """非表示へ1件足す(同じ entry の古い行は置き換える)。足す前の一覧を返す(取り消し用)。

    壊れたファイルの上には書かない(ValueError)。
    """
    p = path or HIDDEN_PATH
    before, warn = load_hidden(p)
    if warn:
        raise ValueError(warn)
    stamp = (now or datetime.now().astimezone()).isoformat(timespec="seconds")
    kept = [h for h in before if h["entry"] != entry]
    kept.append({"entry": entry, "device_id": device_id, "hidden_at": stamp})
    save_hidden(kept, p)
    return before


def restore_hidden(before: list[dict], *, existed: bool, path: Path | None = None) -> None:
    """add_hidden の取り消し。元々ファイルが無かったなら消す。"""
    p = path or HIDDEN_PATH
    if not existed:
        p.unlink(missing_ok=True)
        return
    save_hidden(before, p)


# --- 名簿のエントリ名 → device_id (外すとき一度だけ) --------------------------

def _ssh_config_hostname(entry: str, runner: Callable[[list[str]], str]) -> str:
    for line in runner(["ssh", "-G", entry]).splitlines():
        if line.startswith("hostname "):
            return line.split(None, 1)[1].strip()
    return ""


def resolve_device_id(
    entry: str,
    ip: str | None,
    *,
    runner: Callable[[list[str]], str] = run_cmd,
) -> tuple[str, str]:
    """(device_id, 由来)。由来は "ssh" | "ssh_config" | "name"。

    1. 生きている子に聞いた hostname(送信側の既定の device_id そのもの)。
    2. `ssh -G` の hostname 行(~/.ssh/config の別名を解く。接続はしない)。
    3. 名簿の名前の正規化。
    読み取りだけ。子に書き込むコマンドは渡さない。
    """
    if ip:
        got = runner([
            "ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes",
            f"pi@{ip}", "hostname",
        ]).strip()
        if valid_device_id(got):
            return norm(got), "ssh"
    if not entry.startswith("-"):
        cfg = _ssh_config_hostname(entry, runner)
        if cfg and norm(cfg) != norm(entry) and valid_device_id(norm(cfg)):
            return norm(cfg), "ssh_config"
    return norm(entry), "name"


# --- ハブの受信記録の件数(任意機能。読み取り専用) -----------------------------

_COUNT_QUERY = r'''
import sqlite3, sys
c = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True)
n = c.execute("select count(*) from record_inbox where device_id = ?", (sys.argv[2],)).fetchone()[0]
print("COUNT\t%d" % n)
'''


def _docker_runner(cmd: list[str]) -> str:
    import subprocess  # noqa: PLC0415, S404
    try:
        r = subprocess.run(  # noqa: S603
            cmd, capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout


def count_inbox_records(
    device_id: str,
    *,
    db_path: str | None = None,
    container: str = "presence-bridge",
    runner: Callable[[list[str]], str] = _docker_runner,
) -> int | None:
    """ハブの受信記録(record_inbox)のうち、この device_id の件数。測れなければ None。

    bridge コンテナ内で ?mode=ro で数える(ホストからは root/WAL の DB を直接開けない)。
    推測の数字は出さない: 失敗したら None。
    """
    db = db_path or os.environ.get(
        "RECORD_INBOX_DB", "/var/lib/presence-logger/bridge_record_buf.db")
    out = runner(["docker", "exec", container, "python3", "-c", _COUNT_QUERY, db, device_id])
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 2 and parts[0] == "COUNT" and parts[1].isdigit():
            return int(parts[1])
    return None


# --- 受信記録にある device_id の一覧と、決めきれないときの候補 ----------------------

_LIST_QUERY = r'''
import sqlite3, sys
c = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True)
for did, n in c.execute("select device_id, count(*) from record_inbox group by device_id"):
    print("ID\t%s\t%d" % (did, n))
print("END")
'''


def list_inbox_device_ids(
    *,
    db_path: str | None = None,
    container: str = "presence-bridge",
    runner: Callable[[list[str]], str] = _docker_runner,
) -> dict[str, int] | None:
    """受信記録(record_inbox)にある device_id と件数。読めなければ None(空の dict ではない)。

    「END まで読めた」ときだけ結果を返す。途中で切れた出力から件数を推測しない。
    """
    db = db_path or os.environ.get(
        "RECORD_INBOX_DB", "/var/lib/presence-logger/bridge_record_buf.db")
    out = runner(["docker", "exec", container, "python3", "-c", _LIST_QUERY, db])
    ids: dict[str, int] = {}
    ended = False
    for line in out.splitlines():
        if line == "END":
            ended = True
            continue
        parts = line.split("\t")
        if (len(parts) == 3 and parts[0] == "ID" and parts[2].isdigit()
                and valid_device_id(parts[1])):
            ids[parts[1]] = int(parts[2])
    return ids if ended else None


def candidate_device_ids(
    entry: str, tried: list[str], known: dict[str, int], hub_names: set[str]
) -> list[dict]:
    """受信記録の device_id から、名簿の名前に近いものを近い順に返す。

    近さ: 完全一致 > 受信側の名前が entry で始まる > entry が受信側の名前で始まる。
    同じ近さの中では記録の多い順。ハブ自身の名前は候補にしない。
    """
    keys = [k for k in dict.fromkeys([norm(entry), *[norm(t) for t in tried]]) if k]
    scored = []
    for did, n in known.items():
        low = did.lower()
        if norm(did) in hub_names:
            continue
        rank = None
        for k in keys:
            if low == k:
                r = 0
            elif low.startswith(k):
                r = 1
            elif k.startswith(low):
                r = 2
            else:
                continue
            rank = r if rank is None else min(rank, r)
        if rank is not None:
            scored.append((rank, -n, did, n))
    scored.sort()
    return [{"device_id": did, "records": n} for _, _, did, n in scored]


def decide_device_id(
    entry: str,
    ip: str | None,
    known: dict[str, int] | None,
    hub_names: set[str],
    *,
    runner: Callable[[list[str]], str] = run_cmd,
) -> dict:
    """外す前に、監視での名前(device_id)を決める。決められないときは決めたふりをしない。

    status:
      ready     … 名前が決まり、受信記録にもある(そのまま外せる)
      choose    … 決まらない/決めた名前が受信記録に無い。candidates から人が選ぶ
      no_record … 名前は決まったが受信記録に無く、近い候補も無い(記録がまだ無い子)
      unchecked … 受信記録を読めず、名前が本当に合うか確かめられない
    device_id は ready のときと、no_record/unchecked の「推定名」のときに入る。choose では None。
    """
    guessed, source = resolve_device_id(entry, ip, runner=runner)
    tried = [guessed]
    if known is None:
        return {"status": "unchecked", "device_id": guessed, "device_id_source": source,
                "candidates": [], "records": None}
    if guessed in known:
        return {"status": "ready", "device_id": guessed, "device_id_source": source,
                "candidates": [], "records": known[guessed]}
    cands = candidate_device_ids(entry, tried, known, hub_names)
    if cands:
        return {"status": "choose", "device_id": None, "device_id_source": source,
                "guessed": guessed, "candidates": cands, "records": None}
    return {"status": "no_record", "device_id": guessed, "device_id_source": source,
            "candidates": [], "records": 0}
