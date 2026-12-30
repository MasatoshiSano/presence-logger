"""パイプライン監視の「表示から外す／戻す」(書き手と対話画面)のテスト。

疑似ディレクトリ(tmp_path)とダミーの device_id だけ。実機の bridge DB・
fleet/hidden_children.json・名簿・子Piには触れない。
"""
import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

import pipeline_monitor.hidden_writer as hw
import pytest
from pipeline_monitor.hidden import load_hidden_ids
from pipeline_monitor.hidden_writer import HiddenManager
from pipeline_monitor.hide_dialog import HideDialog, build_items, confirm_text
from pipeline_monitor.model import DeviceAgg

HUB = "presence-hub"
NOW = datetime(2026, 11, 12, 9, 0, 0, tzinfo=UTC)


@pytest.fixture
def env(tmp_path):
    inv = tmp_path / "children.conf"
    inv.write_text("# c\nzero2\npizero2w-2.local\n", encoding="utf-8")
    hid = tmp_path / "hidden_children.json"
    return inv, hid, HiddenManager(inv, hid, [HUB])


def _items(hid):
    return json.loads(hid.read_text(encoding="utf-8"))["hidden"]


# (a) 追加と読み戻し --------------------------------------------------------------

def test_hide_adds_entry_and_reader_honours_it(env):
    inv, hid, m = env
    r = m.hide("Dummy-Child-9", now=NOW)
    assert r.ok, r.message
    assert _items(hid) == [{"entry": "dummy-child-9", "device_id": "Dummy-Child-9",
                            "hidden_at": "2026-11-12T09:00:00+00:00"}]
    ids, warn = load_hidden_ids(inv, hid, [HUB])
    assert ids == {"Dummy-Child-9"}
    assert warn is None
    assert json.loads(hid.read_text())["version"] == 1


def test_hide_same_device_twice_keeps_one_row(env):
    _, hid, m = env
    assert m.hide("dummy-a").ok
    assert m.hide("dummy-a").ok
    assert len(_items(hid)) == 1


def test_hide_keeps_other_rows_untouched_including_unknown_fields(env):
    _, hid, m = env
    hid.write_text(json.dumps({"version": 1, "hidden": [
        {"entry": "old.local", "device_id": "old", "hidden_at": "x", "extra": 1}, "junk"]}))
    assert m.hide("dummy-a").ok
    items = _items(hid)
    assert items[0] == {"entry": "old.local", "device_id": "old", "hidden_at": "x", "extra": 1}
    assert items[1] == "junk"
    assert items[2]["device_id"] == "dummy-a"


def test_hide_leaves_no_temp_files_and_never_touches_inventory(env):
    inv, hid, m = env
    before = inv.read_bytes()
    m.hide("dummy-a")
    assert sorted(p.name for p in hid.parent.iterdir()) == [
        "children.conf", "hidden_children.json"]
    assert inv.read_bytes() == before


# (b) 取り消し --------------------------------------------------------------------

def test_unhide_restores_and_verifies(env):
    inv, hid, m = env
    m.hide("dummy-a")
    m.hide("dummy-b")
    r = m.unhide("dummy-a")
    assert r.ok, r.message
    ids, _ = load_hidden_ids(inv, hid, [HUB])
    assert ids == {"dummy-b"}


def test_unhide_also_removes_a_row_made_by_fleet_ui_with_local_entry(env):
    inv, hid, m = env
    hid.write_text(json.dumps({"version": 1, "hidden": [
        {"entry": "dummy-a.local", "device_id": "dummy-a", "hidden_at": ""}]}))
    assert m.unhide("dummy-a").ok
    assert _items(hid) == []


def test_unhide_when_not_hidden_is_a_noop_that_says_so(env):
    _, hid, m = env
    r = m.unhide("dummy-a")
    assert r.ok
    assert not hid.exists()


# (c) ハブ自身・空・不正 ------------------------------------------------------------

@pytest.mark.parametrize("bad", ["", "  ", HUB, HUB.upper(), HUB + ".local",
                                 "-rf", "a b", "a\nb", "a/b"])
def test_hide_refuses_hub_empty_and_bad_names(env, bad):
    _, hid, m = env
    r = m.hide(bad)
    assert not r.ok
    assert not hid.exists()


# (d) 名簿にいる子 -----------------------------------------------------------------

@pytest.mark.parametrize("on_roster", ["zero2", "ZERO2", "pizero2w-2"])
def test_hide_refuses_children_on_the_roster(env, on_roster):
    _, hid, m = env
    r = m.hide(on_roster)
    assert not r.ok
    assert "フリート監視の「外す」" in r.message
    assert not hid.exists()


def test_hide_refuses_when_roster_unreadable(tmp_path):
    hid = tmp_path / "h.json"
    m = HiddenManager(tmp_path / "missing.conf", hid, [HUB])
    r = m.hide("dummy-a")
    assert not r.ok
    assert "名簿" in r.message
    assert not hid.exists()


# (e) 壊れたJSON -------------------------------------------------------------------

@pytest.mark.parametrize("content", ["{not json", "[]", '{"hidden": "x"}', '{"version": 1}'])
def test_hide_and_unhide_never_write_over_a_broken_file(env, content):
    _, hid, m = env
    hid.write_text(content, encoding="utf-8")
    assert not m.hide("dummy-a").ok
    assert not m.unhide("dummy-a").ok
    assert hid.read_text(encoding="utf-8") == content


def test_hide_refuses_on_undecodable_file(env):
    _, hid, m = env
    hid.write_bytes(b"\xff\xfe\x00")
    r = m.hide("dummy-a")
    assert not r.ok
    assert hid.read_bytes() == b"\xff\xfe\x00"


# (f) 書き込み失敗のとき成功と言わない ---------------------------------------------------

def test_write_failure_is_not_reported_as_success_and_file_is_intact(env, monkeypatch):
    _, hid, m = env
    assert m.hide("dummy-a").ok
    before = hid.read_bytes()

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(hw.os, "replace", boom)
    r = m.hide("dummy-b")
    assert not r.ok
    assert "変更されていません" in r.message
    assert hid.read_bytes() == before
    assert [p.name for p in hid.parent.iterdir() if p.name.endswith(".tmp")] == []


def test_read_back_failure_is_not_reported_as_success(env, monkeypatch):
    """書けたことになっても、読む側で効いていなければ成功と言わない。"""
    _, _, m = env
    monkeypatch.setattr(hw, "load_hidden_ids", lambda *a, **k: (set(), None))
    r = m.hide("dummy-a")
    assert not r.ok
    assert "確認できません" in r.message
    monkeypatch.setattr(hw, "load_hidden_ids", lambda *a, **k: (set(), "壊れています"))
    assert not m.hide("dummy-b").ok


def test_unhide_read_back_failure_is_not_success(env, monkeypatch):
    _, _, m = env
    m.hide("dummy-a")
    monkeypatch.setattr(hw, "load_hidden_ids", lambda *a, **k: ({"dummy-a"}, None))
    assert not m.unhide("dummy-a").ok


def test_missing_directory_is_refused_not_created(tmp_path):
    inv = tmp_path / "children.conf"
    inv.write_text("zero2\n")
    m = HiddenManager(inv, tmp_path / "nodir" / "h.json", [HUB])
    assert not m.hide("dummy-a").ok
    assert not (tmp_path / "nodir").exists()


# 同時書き込み -----------------------------------------------------------------------

def test_concurrent_hides_lose_nothing(env):
    inv, hid, m = env
    names = [f"dummy-{i}" for i in range(8)]
    results = []

    def work(n):
        results.append(HiddenManager(inv, hid, [HUB]).hide(n))
    ts = [threading.Thread(target=work, args=(n,)) for n in names]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert all(r.ok for r in results), [r.message for r in results]
    assert {i["device_id"] for i in _items(hid)} == set(names)


def test_lock_held_by_someone_else_refuses_instead_of_writing(env, monkeypatch):
    import fcntl
    _, hid, m = env
    monkeypatch.setattr(hw, "_LOCK_WAIT_S", 0.1)
    fd = os.open(hid.parent, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        r = m.hide("dummy-a")
    finally:
        os.close(fd)
    assert not r.ok
    assert "使用中" in r.message
    assert not hid.exists()


# 対話画面 ---------------------------------------------------------------------------

def _dlg(env, devices=(("dummy-a", 3), ("zero2", 5), (HUB, 9)), hidden=()):
    _, _, m = env
    devs = [DeviceAgg(d, n, None) for d, n in devices]
    return HideDialog(m, build_items(devs, set(hidden), m))


def test_dialog_lists_kinds_and_includes_hidden_without_records(env):
    d = _dlg(env, hidden=["gone-1"])
    kinds = {i.device_id: i.kind for i in d.items}
    assert kinds == {"dummy-a": "visible", "gone-1": "hidden", "zero2": "roster", HUB: "hub"}
    assert [i.device_id for i in d.items][0] == "dummy-a"      # 外せる子が先頭


def test_dialog_hide_flow_needs_explicit_y(env):
    _, hid, _ = env
    d = _dlg(env)
    d.handle_key(10)                      # Enter → 確認
    assert d.mode == "confirm"
    text = "\n".join(d.lines())
    assert "dummy-a を、パイプライン監視の表示から外します。記録は消えません。" in text
    d.handle_key(ord("n"))                # やめる
    assert d.mode == "pick"
    assert not hid.exists()
    d.handle_key(10)
    d.handle_key(10)                      # Enter は実行ではない
    assert d.mode == "pick"
    assert not hid.exists()
    d.handle_key(10)
    d.handle_key(ord("y"))
    assert d.mode == "result"
    assert d.result.ok
    assert hid.exists()
    d.handle_key(ord("x"))
    assert d.closed


def test_dialog_roster_and_hub_are_refused_with_guidance(env):
    _, hid, _ = env
    d = _dlg(env)
    d.handle_key(258)                     # ↓ 名簿の子(zero2)
    assert d.items[d.cursor].kind == "roster"
    d.handle_key(10)
    assert d.mode == "pick"
    assert "フリート監視の「外す」で外してください" in "\n".join(d.lines())
    d.handle_key(258)                     # ↓ ハブ自身
    d.handle_key(10)
    assert d.mode == "pick"
    assert "自身" in d.notice
    assert not hid.exists()


def test_dialog_restore_flow(env):
    inv, hid, m = env
    m.hide("dummy-a")
    d = _dlg(env, hidden=["dummy-a"], devices=(("dummy-a", 3),))
    assert d.items[0].kind == "hidden"
    d.handle_key(10)
    assert "表示に戻します" in "\n".join(d.lines())
    d.handle_key(ord("y"))
    assert d.result.ok
    assert load_hidden_ids(inv, hid, [HUB])[0] == set()


def test_dialog_failure_result_shows_warning_mark(env):
    _, hid, _ = env
    hid.write_text("{broken")
    d = _dlg(env)
    d.handle_key(10)
    d.handle_key(ord("y"))
    assert not d.result.ok
    assert d.lines()[0].startswith("⚠")


def test_confirm_text_uses_the_agreed_wording(env):
    d = _dlg(env)
    t = "\n".join(confirm_text(d.items[0]))
    for w in ("消える", "変わる", "変わらない"):
        assert w in t
    assert "親機" not in t
    assert "SSID" not in t


def test_escape_closes_and_empty_list_is_safe(env):
    d = _dlg(env, devices=())
    d.handle_key(10)
    d.handle_key(258)
    assert d.mode == "pick"
    assert "まだ子がいません" in "\n".join(d.lines())
    d.handle_key(27)
    assert d.closed


def test_hidden_writer_imports_only_stdlib_and_pipeline_monitor():
    import ast

    import pipeline_monitor.hide_dialog as hd
    for mod in (hw, hd):
        tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
        names = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        names += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
        assert not [n for n in names if n and n.startswith("fleet_ui")]
