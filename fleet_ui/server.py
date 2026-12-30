# ruff: noqa: T201  これは操作用のサーバなので print 出力は意図的
"""フリート監視UIのHTTP配線。

一覧・状況の表示と、「外す」(名簿と監視から見えなくする)だけを行う。追加は
「子をこのハブへ付ける」(デスクトップ)で行い、ここには追加機能を置かない。
ロジックは discovery / collect / hidden に置き、ここは配線とJSONの組み立てだけにする。

127.0.0.1 にのみ bind する。この画面は子へ SSH+sudo できるため、ネットワークへ
露出させない。操作者は `ssh -L 8090:localhost:8090 pi@親` で見る。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import tempfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fleet_ui import hidden, migrate
from fleet_ui.collect import ChildStatus, collect_status
from fleet_ui.discovery import (
    classify,
    learned_macs,
    load_known_macs,
    read_neighbors,
    resolve_inventory_ips,
    run_cmd,
    save_known_macs,
)
from fleet_ui.hostname import read_hub_hostname


def _load_sta_no_report():
    """scripts/lib/sta_no_report.py を明示パスで読み込む。

    scripts/lib は shell script も置く場所で Python パッケージにしたくないため、
    sys.path を汚さず importlib で読む(scripts/tests/test_sta_no_report.py と同方式)。
    重複検出は書き直さず、この1箇所で再利用する。
    """
    path = Path(__file__).resolve().parents[1] / "scripts" / "lib" / "sta_no_report.py"
    spec = importlib.util.spec_from_file_location("sta_no_report", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sta_no_report = _load_sta_no_report()

STATIC = Path(__file__).resolve().parent / "static"
BIND_HOST = "127.0.0.1"
BIND_PORT = 8090


REPO = Path(__file__).resolve().parents[1]
# cwd に依存しない絶対パス(cwd がリポジトリでないと名簿が空に見えてしまう)。
# テストは monkeypatch でこの3つを疑似ディレクトリへ向ける。
INVENTORY_PATH = REPO / "fleet" / "children.conf"
HIDDEN_PATH = hidden.HIDDEN_PATH
SITE_ENV = REPO / "site.env"


# --- コードの版 --------------------------------------------------------------
# 更新(git merge など)のあと、サーバーを再起動し忘れると、画面(index.html はディスクから
# 毎回読まれる)だけ新しく、APIは古いコードのまま動く。そのズレに気づけるよう、サーバーが
# 起動時に読み込んだコードの版と、いまディスクにあるコードの版を並べて出す。
# 版 = fleet_ui の .py と static/index.html の内容ハッシュ(未コミットの編集も検出する)。

def code_fingerprint() -> str:
    h = hashlib.sha256()
    base = Path(__file__).resolve().parent
    files = sorted(base.glob("*.py")) + [base / "static" / "index.html"]
    for f in files:
        h.update(f.name.encode("utf-8"))
        try:
            h.update(f.read_bytes())
        except OSError:
            h.update(b"<unreadable>")
    return h.hexdigest()[:12]


def _git_head() -> str:
    try:
        r = subprocess.run(  # noqa: S603
            ["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],  # noqa: S607
            capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


SERVER_VERSION = code_fingerprint()          # このプロセスが読み込んだコード
SERVER_GIT = _git_head()
SERVER_STARTED_AT = datetime.now().astimezone().isoformat(timespec="seconds")
PAGE_PLACEHOLDER = "__PAGE_VERSION__"


def version_info() -> dict:
    disk = code_fingerprint()
    return {
        "version": SERVER_VERSION,
        "disk_version": disk,
        "git": SERVER_GIT,
        "started_at": SERVER_STARTED_AT,
        "stale": disk != SERVER_VERSION,
    }


STALE_MESSAGE = "サーバーが古い版です。フリート監視を再起動してください(何も書き換えていません)"


def _read_inventory() -> list[str]:
    p = INVENTORY_PATH
    if not p.exists():
        return []
    return migrate.parse_children_conf(p.read_text(encoding="utf-8"))


def _hub_names() -> set[str]:
    return hidden.hub_self_names(socket.gethostname(), read_hub_hostname(SITE_ENV))


def build_fleet_view(
    *,
    neighbors: list,
    inventory_ips: dict[str, str | None],
    statuses: dict[str, ChildStatus],
    known_macs: dict[str, str] | None = None,
) -> dict:
    """画面へ渡すJSONを組み立てる純関数。

    known_macs: 過去に確認済みの entry->mac(TOFU)。省略時はIPのみでの
    突き合わせ(後方互換)。新たに信頼すべき組は戻り値の "_newly_trusted_macs"
    に入れる。ファイルへの永続化はこの関数の責務ではなく、_gather() が行う
    (この関数を副作用フリーな純関数のまま保つため)。

    未登録の端末(名簿に無い)は台数だけ返す。付けるのは「子をこのハブへ付ける」で、
    この画面は何も操作しない。
    """
    known_macs = known_macs or {}
    rows = classify(neighbors, inventory_ips, known_macs)
    children = []
    per_host: dict[str, dict] = {}
    for r in rows:
        if r.kind == "new":
            continue
        st = statuses.get(r.ip) if r.ip else None
        name = (st.hostname if st else None) or r.entry
        children.append({
            "mac": r.mac, "ip": r.ip, "entry": r.entry, "kind": r.kind,
            "hostname": st.hostname if st else None,
            "picamera": st.picamera if st else None,
            "web_server": st.web_server if st else None,
            "model": st.model if st else None,
            "ready": st.ready if st else None,
            "id_names": st.id_names if st else {},
            "error": st.error if st else None,
        })
        if st and st.id_names:
            per_host[name or (r.ip or "?")] = st.id_names

    dups = sta_no_report.find_duplicate_stations(per_host)
    # 届かない子・局番号を読めなかった子。重複なしと同じ見た目にすると「安全」と誤読される
    # (fleet-status.sh の終了コード 2「確かめられていない」と同じ意味)。
    unchecked = sum(
        1 for c in children
        if c["error"] or not any(v for names in (c["id_names"] or {}).values() for v in names)
    )
    return {
        "children": children,
        "unregistered_count": sum(1 for r in rows if r.kind == "new"),
        "duplicates": [
            {"sta_no": list(t), "where": labels} for t, labels in dups.items()
        ],
        "unchecked_count": unchecked,
        "_newly_trusted_macs": learned_macs(rows, known_macs),
    }


def _gather() -> dict:
    entries = _read_inventory()
    inv = resolve_inventory_ips(entries)
    neighbors = read_neighbors()
    statuses = {ip: collect_status(ip) for ip in inv.values() if ip}
    known = load_known_macs()
    view = build_fleet_view(
        neighbors=neighbors, inventory_ips=inv, statuses=statuses, known_macs=known,
    )
    # TOFU: 今回新たに信頼した組があれば永続化する。フロントには内部実装の
    # 詳細を渡さないため、送信前に取り除く。
    newly = view.pop("_newly_trusted_macs", {})
    if newly:
        save_known_macs({**known, **newly})
    # 外した子。名簿に付け直された(効かなくなった)行はここで掃除される。
    view["hidden"] = hidden.prune_stale(entries, _hub_names(), HIDDEN_PATH)
    view["server"] = version_info()
    return view


# ブラウザからの CSRF を防ぐための独自ヘッダ。単純リクエストでは付けられず、
# 付けようとすると preflight が走る。こちらは CORS ヘッダを返さないので preflight は
# 失敗する。localhost に bind していても、操作者が開いた別サイトから
# /api/remove を叩かれる経路は塞いでおく。
CSRF_HEADER = "X-Fleet-UI"

# DNS rebinding 対策。127.0.0.1 に bind していても、攻撃者のドメインを後から
# 127.0.0.1 へ解決させれば、ブラウザはそれを同一オリジンとみなし CSRF ヘッダを
# 自由に付けられてしまう。Host ヘッダが想定どおりかを別途確認する。
# ポートは self.server(実際に bind したサーバ)から取る。BIND_PORT を固定で
# 埋め込むと、テストが衝突を避けて別ポートで起動したときに常に弾かれてしまう。


# --- 外す(名簿と監視から見えなくする) ----------------------------------------
# 子ラズパイ・Oracle・ハブの受信記録・~/.ssh には触らない。書き換えるのは
# ハブの中の3ファイル(名簿 / 非表示リスト / MAC の記憶)だけ。

def _runner():
    """外部コマンドの実行関数。テストが差し替える(SSH・docker を実機へ飛ばさない)。"""
    return run_cmd


def _records_runner():
    return hidden._docker_runner


def remove_preview(req: dict) -> dict:
    """外す前の確認画面のデータ。何も書き換えない。"""
    if version_info()["stale"]:
        return {"ok": False, "message": STALE_MESSAGE}
    entry = req.get("entry")
    if not isinstance(entry, str) or entry not in _read_inventory():
        return {"ok": False, "message": "この子は名簿にありません(画面を更新してください)"}

    ip = resolve_inventory_ips([entry], runner=_runner()).get(entry)
    known = hidden.list_inbox_device_ids(runner=_records_runner())
    dec = hidden.decide_device_id(entry, ip, known, _hub_names(), runner=_runner())
    status, device_id = dec["status"], dec["device_id"]
    records = dec["records"]

    if status == "ready":
        rec_line = f"この名前で受け取った記録: {records}件(そのまま残ります)。"
        headline = f"{entry}(監視での名前: {device_id})をこの一覧から外します"
    elif status == "choose":
        rec_line = ("監視での名前を決められません。下の候補から、この子の名前を選んでください"
                    "(自動では決めません)。")
        headline = f"{entry} を外す前に、監視での名前を選んでください"
    elif status == "no_record":
        rec_line = (f"「{device_id}」という名前の記録は、ハブにまだありません。"
                    "記録がまだ無い子として外すなら、下の確認にチェックを入れてください。")
        headline = f"{entry}(監視での名前: {device_id}・記録なし)をこの一覧から外します"
    else:
        rec_line = ("ハブの受信記録を読めないため、監視での名前が合っているか確かめられません。"
                    "それでも外すなら、下の確認にチェックを入れてください。")
        headline = f"{entry}(監視での名前: {device_id}・未確認)をこの一覧から外します"

    return {
        "ok": True,
        "entry": entry,
        "status": status,
        "device_id": device_id,
        "device_id_source": dec["device_id_source"],
        "candidates": dec["candidates"],
        "guessed": dec.get("guessed"),
        "needs_ack": status in ("no_record", "unchecked"),
        "records": records,
        "headline": headline,
        "lead": ("子ラズパイは止まりません。記録もこれまでどおり届き、Oracle に送られます。"
                 "画面に出なくなるだけです。"),
        "sections": {
            "引き継ぐ": [
                "これまでの記録(Oracle・ハブの受信記録)はそのまま残ります。",
                rec_line,
                "もう一度「子をこのハブへ付ける」で付けると、一覧と監視に戻ります。",
            ],
            "消える": [
                "この一覧(名簿)からこの子の行。",
                "パイプライン監視でのこの子の表示。",
                "この子の MAC の記憶(次に付けたとき覚え直します)。",
            ],
            "変わる": [
                "まとめて配る作業(ソフトの更新・送り先の揃え直し・状況確認)の対象から外れます。",
                "局番号の重複の検査からも外れます。この子が動き続けるなら、他の子と局番号が"
                "重ならないよう注意してください(重なると記録が黙って欠けます)。",
            ],
            "変わらない": [
                "子ラズパイ本体の設定・局番号・つなぎ先は何も変えません。"
                "子は動き続け、記録を送り続けます。",
                "Oracle に書かれた記録、ハブの受信記録は消しません。",
                "止めたいときは、子の電源を切るかSDを抜いてください(このツールではしません)。",
            ],
        },
    }


def _write_inventory_without(entry: str) -> None:
    """名簿から entry の1行だけを除く。再読込 → 一時ファイル → os.replace、権限は保持。"""
    p = INVENTORY_PATH
    text = p.read_text(encoding="utf-8")
    new = migrate.strip_inventory_entry(text, entry)
    if new == text:
        raise OSError("名簿から該当の行を除けませんでした")
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
        shutil.copymode(p, tmp)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _verify_removed(entry: str, device_id: str) -> str | None:
    """書いたあとに読み戻す。問題があれば理由を、無ければ None を返す(読む側に聞く)。"""
    items, warn = hidden.load_hidden(HIDDEN_PATH)
    if warn:
        return f"非表示リストを読み戻せません({warn})"
    if not any(h["entry"] == entry and h["device_id"] == device_id for h in items):
        return f"非表示リストに {device_id} が入っていません"
    if entry in _read_inventory():
        return "名簿からまだ外れていません"
    return None


def remove_child(req: dict) -> dict:
    """名簿から外し、非表示リストへ足し、MAC の記憶を消す。

    順序は「非表示リスト → 名簿 → MAC の記憶」。名簿の書き換えに失敗したら非表示への
    追記を取り消す。名簿に残っている限り非表示は効かない(読む側の規則)ので、
    取り消しに失敗しても監視は壊れない。
    監視での名前が受信記録で確かめられない限り(確かめられない場合は、人の了承が
    ある場合だけ)何も書き換えない。書いたあとは読み戻し、確かめられなければ失敗にする。
    """
    if version_info()["stale"]:
        return {"ok": False, "message": STALE_MESSAGE}
    entry, device_id = req.get("entry"), req.get("device_id")
    if not isinstance(entry, str) or entry not in _read_inventory():
        return {"ok": False, "message": "この子は名簿にありません。何も書き換えていません"}
    if not hidden.valid_device_id(device_id):
        return {"ok": False, "message": (
            "監視での名前が決まっていません。候補から選んでください。何も書き換えていません")}
    if hidden.norm(device_id) in _hub_names():
        return {"ok": False, "message": (
            "監視での名前がこのハブ自身と同じです。外せません。何も書き換えていません")}

    known = hidden.list_inbox_device_ids(runner=_records_runner())
    if known is not None and device_id in known:
        records: int | None = known[device_id]
    elif req.get("acknowledge_no_record") is True:
        records = 0 if known is not None else None
    else:
        why = ("ハブの受信記録を読めないため確かめられません" if known is None
               else f"「{device_id}」という名前の記録がハブにありません")
        return {"ok": False, "message": (
            f"{why}。確認(記録がまだ無い子として外す)をしていないので、"
            "何も書き換えていません")}

    existed = HIDDEN_PATH.exists()
    try:
        before = hidden.add_hidden(entry, device_id, path=HIDDEN_PATH)
    except (OSError, ValueError) as e:
        return {"ok": False, "message": (
            f"非表示リストを更新できません: {e}。何も書き換えていません")}

    try:
        _write_inventory_without(entry)
    except OSError as e:
        try:
            hidden.restore_hidden(before, existed=existed, path=HIDDEN_PATH)
        except OSError as e2:
            return {"ok": False, "message": (
                f"名簿を書き換えられませんでした({e})。非表示リストの取り消しにも失敗しました"
                f"({e2})。名簿に残っている間は監視に影響しません。"
                f"{HIDDEN_PATH.name} から {entry} の行を消してください")}
        return {"ok": False, "message": (
            f"名簿を書き換えられませんでした({e})。何も書き換えていません")}

    note = ""
    try:
        macs = load_known_macs()
        if entry in macs:
            macs.pop(entry)
            save_known_macs(macs)
    except OSError as e:
        note = f"(MAC の記憶は消せませんでした: {e})"

    problem = _verify_removed(entry, device_id)
    if problem:
        return {"ok": False, "hidden_device_id": None, "message": (
            f"外せたか確認できませんでした: {problem}。"
            f"画面を更新して、名簿と「外した子」を見てください。{note}")}
    rec_txt = "記録はまだありません" if records == 0 else (
        "記録の件数は確認できません" if records is None else f"記録 {records} 件")
    return {"ok": True, "hidden_device_id": device_id, "records": records, "message": (
        f"隠した: {device_id}({rec_txt})。{entry} を一覧から外しました。"
        f"子は止まらず、記録は届き続けます。{note}")}


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _host_allowed(self) -> bool:
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1", "localhost"}
        return (self.headers.get("Host") or "").strip() in allowed

    def do_GET(self):  # noqa: N802
        if not self._host_allowed():
            self._json({"error": "許可されていないHostヘッダです"}, 403)
            return
        if self.path in ("/", "/index.html"):
            # 画面の版を埋め込む(古いサーバーはこの置換をしないので、画面が「版不明」と気づける)。
            body = (STATIC / "index.html").read_text(encoding="utf-8").replace(
                PAGE_PLACEHOLDER, code_fingerprint()).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/api/fleet":
            self._json(_gather())
            return
        if self.path == "/api/version":
            self._json(version_info())
            return
        self._json({"error": "not found"}, 404)

    def do_POST(self):  # noqa: N802
        if not self._host_allowed():
            self._json({"ok": False, "message": "許可されていないHostヘッダです"}, 403)
            return
        # 独自ヘッダが無い POST は受け付けない(CSRF対策)。
        if self.headers.get(CSRF_HEADER) != "1":
            self._json({"ok": False, "message": f"{CSRF_HEADER} ヘッダが必要です"}, 403)
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            req = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._json({"ok": False, "message": "リクエストを解析できません"}, 400)
            return
        if not isinstance(req, dict):
            self._json({"ok": False, "message": "リクエストの形が不正です"}, 400)
            return
        if self.path == "/api/remove/preview":
            self._json(remove_preview(req))
            return
        if self.path == "/api/remove":
            self._json(remove_child(req))
            return
        self._json({"ok": False, "error": "not found"}, 404)

    def log_message(self, fmt, *args):
        print(f"[fleet-ui] {fmt % args}")


def make_server(host: str = BIND_HOST, port: int = BIND_PORT) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), Handler)


def main() -> int:
    srv = make_server()
    print(f"[fleet-ui] http://{BIND_HOST}:{BIND_PORT} で待ち受けます")
    print("[fleet-ui] 操作者は ssh -L 8090:localhost:8090 pi@<親> で接続してください")
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
