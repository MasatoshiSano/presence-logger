"""非表示リストの規則(fleet_ui/hidden.py)。

下の表は計画書 (g) の共通テストベクタ。パイプライン監視側のテストも同じ表を使う
(両側は互いを import しないので、表を揃えることが一致の保証になる)。
"""
import json

import pytest

from fleet_ui import hidden

HUB = "tpc-hub-01"

# (名簿, 非表示 entry/device_id, 隠れる device_id)
VECTORS = [
    ([], ("zero2", "pizero2w"), {"pizero2w"}),
    (["zero2"], ("zero2", "pizero2w"), set()),
    (["pizero2w.local"], ("zero2", "pizero2w"), set()),
    (["PIZERO2W.local"], ("zero2", "pizero2w"), set()),
    (["pizero2w-2.local"], ("zero2", "pizero2w"), {"pizero2w"}),
    ([], ("x", ""), set()),
    ([], ("x", HUB), set()),
]


@pytest.mark.parametrize(("inventory", "pair", "expected"), VECTORS)
def test_vectors(inventory, pair, expected):
    items = [{"entry": pair[0], "device_id": pair[1], "hidden_at": ""}]
    got = hidden.hidden_device_ids(items, inventory, hidden.hub_self_names(HUB))
    assert got == expected


def test_missing_file_hides_nothing(tmp_path):
    items, warn = hidden.load_hidden(tmp_path / "none.json")
    assert items == []
    assert warn is None


def test_broken_json_hides_nothing_and_warns(tmp_path):
    p = tmp_path / "h.json"
    p.write_text("{not json", encoding="utf-8")
    items, warn = hidden.load_hidden(p)
    assert items == []
    assert warn
    # 壊れたファイルの上には書かない
    with pytest.raises(ValueError, match="読めません"):
        hidden.add_hidden("zero2", "pizero2w", path=p)
    assert p.read_text(encoding="utf-8") == "{not json"


def test_wrong_shape_hides_nothing_and_warns(tmp_path):
    p = tmp_path / "h.json"
    p.write_text(json.dumps({"version": 1, "hidden": "oops"}), encoding="utf-8")
    items, warn = hidden.load_hidden(p)
    assert items == []
    assert warn


def test_add_then_roundtrip_is_atomic_and_keeps_mode(tmp_path):
    p = tmp_path / "h.json"
    p.write_text(json.dumps({"version": 1, "hidden": []}), encoding="utf-8")
    p.chmod(0o640)
    hidden.add_hidden("zero2", "pizero2w", path=p)
    items, warn = hidden.load_hidden(p)
    assert warn is None
    assert [(i["entry"], i["device_id"]) for i in items] == [("zero2", "pizero2w")]
    assert items[0]["hidden_at"]
    assert p.stat().st_mode & 0o777 == 0o640
    assert [f.name for f in tmp_path.iterdir()] == ["h.json"]  # 一時ファイルが残らない


def test_add_same_entry_replaces(tmp_path):
    p = tmp_path / "h.json"
    hidden.add_hidden("zero2", "old", path=p)
    hidden.add_hidden("zero2", "new", path=p)
    items, _ = hidden.load_hidden(p)
    assert [(i["entry"], i["device_id"]) for i in items] == [("zero2", "new")]


def test_prune_stale_removes_only_ineffective(tmp_path):
    p = tmp_path / "h.json"
    hidden.add_hidden("zero2", "pizero2w", path=p)
    hidden.add_hidden("other", "kodomo9", path=p)
    live = hidden.prune_stale(["pizero2w.local"], set(), p)
    assert [h["device_id"] for h in live] == ["kodomo9"]
    items, _ = hidden.load_hidden(p)
    assert [h["device_id"] for h in items] == ["kodomo9"]


def test_prune_stale_does_not_touch_broken_file(tmp_path):
    p = tmp_path / "h.json"
    p.write_text("{broken", encoding="utf-8")
    assert hidden.prune_stale([], set(), p) == []
    assert p.read_text(encoding="utf-8") == "{broken"


@pytest.mark.parametrize("bad", ["", "-oProxyCommand=x", "a b", "a\nb", None, 5, "x" * 300])
def test_invalid_device_ids_are_rejected(bad):
    assert not hidden.valid_device_id(bad)


# --- device_id の解決 ---------------------------------------------------------

def _runner(table, calls):
    def run(cmd):
        calls.append(cmd)
        return table.get(tuple(cmd), "")
    return run


SSH = ("ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", "pi@10.42.0.52", "hostname")


def test_resolve_prefers_live_ssh_hostname():
    calls = []
    run = _runner({SSH: "PiZero2W\n", ("ssh", "-G", "zero2"): "hostname other.local\n"}, calls)
    assert hidden.resolve_device_id("zero2", "10.42.0.52", runner=run) == ("pizero2w", "ssh")


def test_resolve_falls_back_to_ssh_config_without_connecting():
    calls = []
    run = _runner({("ssh", "-G", "zero2"): "user pi\nhostname pizero2w.local\n"}, calls)
    assert hidden.resolve_device_id("zero2", None, runner=run) == ("pizero2w", "ssh_config")
    assert calls == [["ssh", "-G", "zero2"]]


def test_resolve_falls_back_to_name():
    run = _runner({("ssh", "-G", "pizero2w-2.local"): "hostname pizero2w-2.local\n"}, [])
    assert hidden.resolve_device_id("pizero2w-2.local", None, runner=run) == (
        "pizero2w-2", "name")


def test_resolve_never_passes_dash_entry_to_ssh():
    calls = []
    hidden.resolve_device_id("-oProxyCommand=x", None, runner=_runner({}, calls))
    assert calls == []


def test_resolve_ignores_garbage_hostname_output():
    run = _runner({SSH: "ssh: connect to host ... timed out\n"}, [])
    assert hidden.resolve_device_id("zero2", "10.42.0.52", runner=run)[1] != "ssh"


# --- 件数 --------------------------------------------------------------------

def test_count_inbox_records_reads_via_container_readonly():
    calls = []

    def run(cmd):
        calls.append(cmd)
        return "COUNT\t1305\n"

    assert hidden.count_inbox_records("pizero2w", db_path="/db", runner=run) == 1305
    assert calls[0][:3] == ["docker", "exec", "presence-bridge"]
    assert any("mode=ro" in a for a in calls[0])
    assert calls[0][-1] == "pizero2w"


def test_count_inbox_records_unknown_is_none_not_a_guess():
    assert hidden.count_inbox_records("x", db_path="/db", runner=lambda c: "") is None
    assert hidden.count_inbox_records("x", db_path="/db", runner=lambda c: "garbage") is None
