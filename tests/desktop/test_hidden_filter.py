"""フリート監視で外した子を、パイプライン監視から除く規則のテスト。

規則と表は計画書 (g) のとおり。fleet_ui 側と互いに import しないので、同じ表を
ここでもテストベクタとして持つ。実機の名簿・DB には触れず、すべて tmp_path。
"""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pipeline_monitor.hidden as hidden_mod
import pytest
from pipeline_monitor.hidden import (
    HiddenLoader,
    filter_inbox_view,
    filter_msgs,
    hidden_note,
    load_hidden_ids,
    norm,
)
from pipeline_monitor.inbox_reader import RecordInboxReader
from pipeline_monitor.model import DeviceAgg, InboxRow, InboxView, MqttMsg
from pipeline_monitor.rollup import merged_children

HUB = "presence-hub"


def _write(tmp_path, inventory, hidden):
    inv = tmp_path / "children.conf"
    hid = tmp_path / "hidden_children.json"
    if inventory is not None:
        inv.write_text("".join(f"{e}\n" for e in inventory), encoding="utf-8")
    if hidden is not None:
        hid.write_text(json.dumps({"version": 1, "hidden": hidden}), encoding="utf-8")
    return inv, hid


ZERO2 = {"entry": "zero2", "device_id": "pizero2w", "hidden_at": "2026-11-04T15:00:00+09:00"}


@pytest.mark.parametrize(("inventory", "hidden", "expected"), [
    ([], [ZERO2], {"pizero2w"}),
    (["zero2"], [ZERO2], set()),
    (["pizero2w.local"], [ZERO2], set()),
    (["PIZERO2W.local"], [ZERO2], set()),
    (["pizero2w-2.local"], [ZERO2], {"pizero2w"}),
    ([], [{"entry": "x", "device_id": ""}], set()),
    ([], [{"entry": "x", "device_id": HUB}], set()),
    ([], [{"entry": "x", "device_id": HUB.upper()}], set()),
])
def test_rule_table(tmp_path, inventory, hidden, expected):
    inv, hid = _write(tmp_path, inventory, hidden)
    ids, warn = load_hidden_ids(inv, hid, [HUB])
    assert ids == expected
    assert warn is None


def test_no_hidden_file_hides_nothing(tmp_path):
    inv, hid = _write(tmp_path, ["zero2"], None)
    assert load_hidden_ids(inv, hid, [HUB]) == (set(), None)


def test_broken_json_hides_nothing_and_warns(tmp_path):
    inv, hid = _write(tmp_path, [], None)
    hid.write_text("{not json", encoding="utf-8")
    ids, warn = load_hidden_ids(inv, hid, [HUB])
    assert ids == set()
    assert warn
    assert "壊れ" in warn
    assert "隠していません" in warn


def test_wrong_shape_json_hides_nothing_and_warns(tmp_path):
    inv, hid = _write(tmp_path, [], None)
    hid.write_text('{"hidden": "oops"}', encoding="utf-8")
    ids, warn = load_hidden_ids(inv, hid, [HUB])
    assert ids == set()
    assert warn


def test_unreadable_inventory_hides_nothing(tmp_path):
    inv, hid = _write(tmp_path, None, [ZERO2])      # 名簿ファイル無し
    ids, warn = load_hidden_ids(inv, hid, [HUB])
    assert ids == set()
    assert warn
    assert "名簿" in warn


def test_inventory_comments_and_blank_lines_ignored(tmp_path):
    inv, hid = _write(tmp_path, None, [ZERO2])
    inv.write_text("# 子の一覧\n\nzero2   # 1号機\n", encoding="utf-8")
    assert load_hidden_ids(inv, hid, [HUB])[0] == set()   # zero2 は名簿にある


def test_norm():
    assert norm(" PiZero2W.LOCAL ") == "pizero2w"
    assert norm("zero2") == "zero2"


# ---- 疑似 record_inbox を使った画面データ側の検証 -------------------------

_SCHEMA = """
CREATE TABLE record_inbox (
  event_id TEXT PRIMARY KEY, mk_date TEXT NOT NULL,
  sta_no1 TEXT, sta_no2 TEXT, sta_no3 TEXT, t1_status INTEGER,
  device_id TEXT, raw_payload TEXT NOT NULL,
  status TEXT NOT NULL, received_at_iso TEXT NOT NULL, sent_at_iso TEXT,
  mk_date_committed TEXT, retry_count INTEGER NOT NULL DEFAULT 0,
  next_retry_at_iso TEXT, last_error TEXT
);
"""


def _make_inbox(path):
    con = sqlite3.connect(path)
    con.executescript(_SCHEMA)
    rows = [("a1", "pizero2w", "20261104100000", "sent"),
            ("a2", "pizero2w", "20261104100100", "received"),
            ("b1", "pizero2w-2", "20261104100200", "sent"),
            ("h1", HUB, "20261104100300", "sent")]
    for ev, dev, mk, st in rows:
        con.execute(
            "INSERT INTO record_inbox (event_id, mk_date, sta_no1, sta_no2, sta_no3,"
            " t1_status, device_id, raw_payload, status, received_at_iso, sent_at_iso,"
            " retry_count) VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
            (ev, mk, "1", "2", "3", 1, dev, "{}", st, "2026-11-04T10:00:00Z",
             "2026-11-04T10:00:05Z" if st == "sent" else None))
    con.commit()
    con.close()


def _view():
    def row(ev, dev, st):
        return InboxRow(event_id=ev, device_id=dev, mk_date="20261104100000",
                        status=st, retry_count=0, last_error=None,
                        received_at_iso="x", sent_at_iso=None)
    return InboxView(
        rows=[row("a1", "pizero2w", "sent"), row("b1", "pizero2w-2", "sent"),
              row("h1", HUB, "sent")],
        received=1, sent=3, total=4,
        devices=[DeviceAgg("pizero2w", 2, "20261104100100"),
                 DeviceAgg("pizero2w-2", 1, "20261104100200"),
                 DeviceAgg(HUB, 1, "20261104100300")],
        failed=0)


def _msg(dev, kind="heartbeat"):
    return MqttMsg(ts=100.0, topic=f"presence/{dev}/{kind}", kind=kind,
                   device_id=dev, event_id=None, summary="", raw="")


def test_hidden_child_removed_from_all_four_panes_data():
    hidden = {"pizero2w"}
    v = filter_inbox_view(_view(), hidden)
    # ③④の行
    assert [r.device_id for r in v.rows] == ["pizero2w-2", HUB]
    # ①(DB集計 + MQTT only の子も)
    msgs = filter_msgs([_msg("pizero2w"), _msg("pizero2w-2"), _msg("ghost")], hidden)
    stats = merged_children(v.devices, msgs, now=100.0, heartbeat_timeout=60.0)
    assert sorted(s.device_id for s in stats) == sorted(["ghost", "pizero2w-2", HUB])
    assert "pizero2w" not in {s.device_id for s in stats}
    # ② MQTT生ログ
    assert all(m.device_id != "pizero2w" for m in msgs)
    # ③の件数は DB 全体のまま
    assert (v.received, v.sent, v.total) == (1, 3, 4)
    assert hidden_note(hidden) == "非表示の子 1台(記録は受け取り続けています)"


def test_nothing_hidden_is_identity():
    v = _view()
    assert filter_inbox_view(v, set()) is v
    assert filter_inbox_view(None, {"x"}) is None
    msgs = [_msg("a")]
    assert filter_msgs(msgs, set()) is msgs
    assert hidden_note(set()) is None


def test_unregistered_child_and_hub_are_never_hidden(tmp_path):
    inv, hid = _write(tmp_path, ["zero2"], [ZERO2])
    # zero2 は名簿にあるので隠れない。名簿にも非表示にも無い "stranger" とハブも出る。
    ids, _ = load_hidden_ids(inv, hid, [HUB])
    v = filter_inbox_view(_view(), ids)
    assert {r.device_id for r in v.rows} == {"pizero2w", "pizero2w-2", HUB}
    inv.write_text("", encoding="utf-8")                    # 名簿から外れた
    ids, _ = load_hidden_ids(inv, hid, [HUB])
    v = filter_inbox_view(_view(), ids)
    assert {r.device_id for r in v.rows} == {"pizero2w-2", HUB}   # ハブは常に出る


def test_reregister_brings_child_back_on_next_reload(tmp_path):
    inv, hid = _write(tmp_path, [], [ZERO2])
    loader = HiddenLoader(inv, hid, [HUB])
    assert loader.poll() == ({"pizero2w"}, None)
    inv.write_text("pizero2w.local\n", encoding="utf-8")
    st = os.stat(inv)
    os.utime(inv, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert loader.poll() == (set(), None)


def test_loader_rereads_only_when_mtime_changes(tmp_path, monkeypatch):
    inv, hid = _write(tmp_path, [], [ZERO2])
    calls = []
    real = hidden_mod.load_hidden_ids
    monkeypatch.setattr(hidden_mod, "load_hidden_ids", lambda *a: calls.append(1) or real(*a))
    loader = HiddenLoader(inv, hid, [HUB])
    for _ in range(3):
        loader.poll()
    assert len(calls) == 1


def test_loader_picks_up_file_appearing_and_disappearing(tmp_path):
    inv, hid = _write(tmp_path, [], None)
    loader = HiddenLoader(inv, hid, [HUB])
    assert loader.poll() == (set(), None)
    hid.write_text(json.dumps({"version": 1, "hidden": [ZERO2]}), encoding="utf-8")
    assert loader.poll()[0] == {"pizero2w"}
    hid.unlink()
    assert loader.poll() == (set(), None)


def test_fake_record_inbox_end_to_end(tmp_path):
    """疑似 record_inbox(SQLite)から読んだ view にそのまま適用できる。"""
    db = tmp_path / "inbox.db"
    _make_inbox(str(db))
    before = db.read_bytes()
    reader = RecordInboxReader(str(db))
    view = reader.read(limit=100)
    inv, hid = _write(tmp_path, [], [ZERO2])
    ids, _ = load_hidden_ids(inv, hid, [HUB])
    v = filter_inbox_view(view, ids)
    assert "pizero2w" not in {r.device_id for r in v.rows}
    assert "pizero2w-2" in {r.device_id for r in v.rows}
    assert "pizero2w" not in {d.device_id for d in v.devices}
    assert v.total == view.total == 4                       # 合計は DB 全体
    assert db.read_bytes() == before                        # 読むだけ


def test_hidden_module_does_not_import_fleet_ui():
    tools = Path(__file__).resolve().parents[2] / "desktop" / "presence-tools"
    code = (
        f"import sys; sys.path.insert(0, {str(tools)!r});"
        "import pipeline_monitor.hidden;"
        "assert not [m for m in sys.modules if m.startswith('fleet_ui')]"
    )
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603


# ---- 画面(ペイン描画)と起動の配線 -----------------------------------------

class _Win:
    def __init__(self, h=12, w=90):
        self.h, self.w, self.lines = h, w, []

    def getmaxyx(self):
        return (self.h, self.w)

    def erase(self):
        pass

    def box(self):
        pass

    def noutrefresh(self):
        pass

    def addnstr(self, y, x, text, n, attr=0):
        self.lines.append(text[:n])


def test_children_pane_shows_hidden_note_and_warning():
    from pipeline_monitor import dashboard
    win = _Win()
    dashboard._draw_children(win, _view(), None, [], 100.0, {"pizero2w"}, None)
    assert any("非表示の子 1台" in ln and "受け取り続け" in ln for ln in win.lines)
    win = _Win()
    warn = "壊れています。何も隠していません"
    dashboard._draw_children(win, _view(), None, [], 100.0, set(), warn)
    assert any("⚠" in ln and "何も隠していません" in ln for ln in win.lines)
    assert not any("非表示の子" in ln for ln in win.lines)


def test_inbox_pane_notes_totals_include_hidden():
    from pipeline_monitor import dashboard
    win = _Win()
    dashboard._draw_inbox(win, _view(), None, [], {"pizero2w"})
    assert any("非表示の子の分を含む" in ln for ln in win.lines)
    win = _Win()
    dashboard._draw_inbox(win, _view(), None, [], set())
    assert not any("非表示の子の分を含む" in ln for ln in win.lines)


def test_launcher_and_script_pass_repo_dir():
    root = Path(__file__).resolve().parents[2]
    launcher = (root / "desktop/launchers/パイプライン監視.desktop").read_text(encoding="utf-8")
    assert "pipeline-monitor.sh __REPO_DIR__" in launcher
    script = (root / "desktop/presence-tools/pipeline-monitor.sh").read_text(encoding="utf-8")
    assert "PRESENCE_REPO" in script


def test_main_reads_repo_env(tmp_path, monkeypatch):
    from pipeline_monitor import __main__ as m
    monkeypatch.setenv("PRESENCE_REPO", str(tmp_path))
    monkeypatch.delenv("FLEET_INVENTORY", raising=False)
    monkeypatch.delenv("FLEET_HIDDEN", raising=False)
    (tmp_path / "fleet").mkdir()
    (tmp_path / "fleet/children.conf").write_text("", encoding="utf-8")
    (tmp_path / "fleet/hidden_children.json").write_text(
        json.dumps({"version": 1, "hidden": [ZERO2]}), encoding="utf-8")
    ids, warn = m.build_hidden_loader().poll()
    assert (ids, warn) == ({"pizero2w"}, None)
    monkeypatch.setenv("FLEET_HIDDEN", str(tmp_path / "nope.json"))
    assert m.build_hidden_loader().poll() == (set(), None)
