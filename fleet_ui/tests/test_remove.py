"""「外す」の検証。実機の名簿・MAC 記憶・DB・SSH・docker には一切触れない。

すべて tmp_path の疑似ディレクトリ。SSH/docker は runner 差し替えで、渡された argv を記録する。
"""
import hashlib
import json
import os
import socket
import stat

import pytest

import fleet_ui.server as server_mod
from fleet_ui import hidden, provision

INVENTORY_TEXT = (
    "# 親AP配下の子\n"
    "\n"
    "zero2   # 本命\n"
    "pizero2w-2.local\n"
    "raspberrypi5-003.local\n"
)


@pytest.fixture
def env(tmp_path, monkeypatch):
    inv_dir = tmp_path / "inv"
    inv_dir.mkdir()
    inv = inv_dir / "children.conf"
    inv.write_text(INVENTORY_TEXT, encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir()
    hid = state / "hidden_children.json"
    macs = state / "known_macs.json"
    macs.write_text(json.dumps({"zero2": "aa:bb", "pizero2w-2.local": "cc:dd"}), encoding="utf-8")
    inbox = tmp_path / "bridge.db"
    inbox.write_bytes(b"pretend-sqlite-with-1305-rows")

    monkeypatch.setattr(server_mod, "INVENTORY_PATH", inv)
    monkeypatch.setattr(server_mod, "HIDDEN_PATH", hid)
    monkeypatch.setattr(server_mod, "SITE_ENV", tmp_path / "site.env")
    monkeypatch.setattr(socket, "gethostname", lambda: "tpc-hub-01")
    monkeypatch.setattr(server_mod, "load_known_macs",
                        lambda: json.loads(macs.read_text(encoding="utf-8")))
    monkeypatch.setattr(server_mod, "save_known_macs",
                        lambda d: macs.write_text(json.dumps(d), encoding="utf-8"))

    calls: list[list[str]] = []
    # 疑似の record_inbox(実機の 2026-11-12 の並び)。None なら読めない扱い。
    state = {"ids": {"pizero2w": 1305, "pizero2w-2": 410, "raspberrypi5-003": 25}}

    def runner(cmd):
        calls.append(cmd)
        if cmd[:2] == ["ssh", "-G"]:
            return {"zero2": "hostname pizero2w.local\n"}.get(cmd[2], f"hostname {cmd[2]}\n")
        if cmd[:2] == ["getent", "hosts"]:
            return ""
        if cmd[0] == "docker":
            if state["ids"] is None:
                return ""
            return "".join(f"ID\t{k}\t{v}\n" for k, v in state["ids"].items()) + "END\n"
        return ""

    monkeypatch.setattr(server_mod, "_runner", lambda: runner)
    monkeypatch.setattr(server_mod, "_records_runner", lambda: runner)
    return type("Env", (), {"inv": inv, "hid": hid, "macs": macs, "inbox": inbox,
                            "calls": calls, "tmp": tmp_path, "state": state})


def _digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


# --- 確認画面 ----------------------------------------------------------------

def test_preview_has_four_sections_and_the_reassurance(env):
    r = server_mod.remove_preview({"entry": "zero2"})
    assert r["ok"] is True
    assert list(r["sections"]) == ["引き継ぐ", "消える", "変わる", "変わらない"]
    assert "止まりません" in r["lead"]
    assert "届き" in r["lead"]
    assert r["device_id"] == "pizero2w"
    assert r["device_id_source"] == "ssh_config"
    assert r["records"] == 1305
    assert "pizero2w" in r["headline"]
    text = json.dumps(r["sections"], ensure_ascii=False)
    assert "1305件" in text
    assert "子をこのハブへ付ける" in text


def test_preview_says_count_unknown_instead_of_guessing(env):
    env.state["ids"] = None
    r = server_mod.remove_preview({"entry": "zero2"})
    assert r["records"] is None
    assert r["status"] == "unchecked"
    assert r["needs_ack"] is True
    assert "確かめられません" in json.dumps(r["sections"], ensure_ascii=False)


def test_preview_warns_when_no_records_under_that_name(env):
    env.state["ids"] = {"unrelated9": 3}
    r = server_mod.remove_preview({"entry": "zero2"})
    assert r["records"] == 0
    assert r["status"] == "no_record"
    assert r["needs_ack"] is True
    assert "まだありません" in json.dumps(r["sections"], ensure_ascii=False)


def test_preview_does_not_modify_anything(env):
    before = (_digest(env.inv), env.macs.read_bytes(), env.hid.exists())
    server_mod.remove_preview({"entry": "zero2"})
    assert (_digest(env.inv), env.macs.read_bytes(), env.hid.exists()) == before


@pytest.mark.parametrize("entry", ["zero", "ZERO2", "zero2.local", "", None, 5])
def test_preview_rejects_non_exact_entries(env, entry):
    assert server_mod.remove_preview({"entry": entry})["ok"] is False


# --- 外す --------------------------------------------------------------------

def test_remove_drops_only_that_line_and_records_hidden_and_forgets_mac(env):
    r = server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w"})
    assert r["ok"] is True
    assert env.inv.read_text(encoding="utf-8") == (
        "# 親AP配下の子\n\npizero2w-2.local\nraspberrypi5-003.local\n")
    items, warn = hidden.load_hidden(env.hid)
    assert warn is None
    assert [(i["entry"], i["device_id"]) for i in items] == [("zero2", "pizero2w")]
    assert json.loads(env.macs.read_text(encoding="utf-8")) == {"pizero2w-2.local": "cc:dd"}


def test_remove_keeps_inventory_permissions(env):
    env.inv.chmod(0o640)
    server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w"})
    assert stat.S_IMODE(os.stat(env.inv).st_mode) == 0o640
    assert sorted(f.name for f in env.inv.parent.iterdir()) == ["children.conf"]


@pytest.mark.parametrize(("entry", "device_id"), [
    ("zero", "pizero2w"),            # 部分一致
    ("nothere", "pizero2w"),         # 名簿に無い
    ("zero2", "tpc-hub-01"),         # ハブ自身
    ("zero2", "TPC-HUB-01.local"),   # ハブ自身(表記ゆれ)
    ("zero2", ""),
    ("zero2", "-oProxyCommand=x"),
    ("zero2", "a b"),
])
def test_remove_refuses_and_changes_nothing(env, entry, device_id):
    before = (_digest(env.inv), env.macs.read_bytes())
    r = server_mod.remove_child({"entry": entry, "device_id": device_id})
    assert r["ok"] is False
    assert (_digest(env.inv), env.macs.read_bytes()) == before
    assert not env.hid.exists()


def test_remove_refuses_hub_name_from_site_env(env):
    (env.tmp / "site.env").write_text('HUB_HOSTNAME="tpc-site-9"\n', encoding="utf-8")
    r = server_mod.remove_child({"entry": "zero2", "device_id": "tpc-site-9"})
    assert r["ok"] is False
    assert not env.hid.exists()


def test_remove_rolls_back_hidden_when_inventory_write_fails(env):
    env.hid.write_text(json.dumps({"version": 1, "hidden": [
        {"entry": "old", "device_id": "kodomo9", "hidden_at": "t"}]}), encoding="utf-8")
    hid_before = hidden.load_hidden(env.hid)[0]
    env.inv.parent.chmod(0o500)   # 一時ファイルを作れない → 名簿を書き換えられない
    try:
        r = server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w"})
    finally:
        env.inv.parent.chmod(0o700)
    assert r["ok"] is False
    assert "何も書き換えていません" in r["message"]
    assert hidden.load_hidden(env.hid)[0] == hid_before   # 内容は元どおり
    assert env.inv.read_text(encoding="utf-8") == INVENTORY_TEXT
    assert "zero2" in json.loads(env.macs.read_text(encoding="utf-8"))


def test_rollback_removes_hidden_file_that_did_not_exist(env):
    env.inv.parent.chmod(0o500)
    try:
        server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w"})
    finally:
        env.inv.parent.chmod(0o700)
    assert not env.hid.exists()


def test_failed_rollback_is_reported_honestly(env, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk gone")
    monkeypatch.setattr(hidden, "restore_hidden", boom)
    env.inv.parent.chmod(0o500)
    try:
        r = server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w"})
    finally:
        env.inv.parent.chmod(0o700)
    assert r["ok"] is False
    assert "取り消しにも失敗" in r["message"]
    assert "hidden_children.json" in r["message"]


def test_remove_refuses_to_overwrite_a_broken_hidden_file(env):
    env.hid.write_text("{broken", encoding="utf-8")
    r = server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w"})
    assert r["ok"] is False
    assert env.hid.read_text(encoding="utf-8") == "{broken"
    assert env.inv.read_text(encoding="utf-8") == INVENTORY_TEXT


def test_remove_touches_neither_children_nor_oracle_nor_inbox(env):
    """子の設定・Oracle の記録・受信記録が消えない: 書き込み系の SSH/docker を渡さず、DB は同一。"""
    db_before = _digest(env.inbox)
    server_mod.remove_preview({"entry": "zero2"})
    server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w"})
    assert _digest(env.inbox) == db_before
    for cmd in env.calls:
        head = cmd[0]
        assert head in {"ssh", "getent", "docker"}, cmd
        if head == "ssh":
            # `ssh -G`(接続しない)か、子への読み取り専用 `hostname` だけ
            assert cmd[1] == "-G" or cmd[-1] == "hostname", cmd
        if head == "docker":
            joined = " ".join(cmd).lower()
            for verb in ("insert", "update ", "delete", "drop", "alter", "restart", "stop", "rm "):
                assert verb not in joined, cmd


def test_remove_never_touches_children_and_only_reads_the_inbox(env):
    """外す本処理(preview ではない)は SSH を使わない。docker は受信記録の読み取り専用だけ。"""
    env.calls.clear()
    server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w"})
    assert env.calls
    assert all(c[0] == "docker" for c in env.calls)
    assert all("mode=ro" in " ".join(c) for c in env.calls)


# --- 付け直すと戻る ------------------------------------------------------------

@pytest.mark.parametrize("readd", ["zero2", "pizero2w.local"])
def test_readding_the_child_brings_it_back_and_cleans_the_file(env, readd, monkeypatch):
    server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w"})
    assert server_mod.hidden.prune_stale(
        server_mod._read_inventory(), server_mod._hub_names(), env.hid)
    provision.add_to_inventory(readd, path=env.inv)

    monkeypatch.setattr(server_mod, "resolve_inventory_ips", lambda entries: {})
    monkeypatch.setattr(server_mod, "read_neighbors", lambda: [])
    monkeypatch.setattr(server_mod, "load_known_macs", lambda: {})
    view = server_mod._gather()
    assert view["hidden"] == []
    items, _ = hidden.load_hidden(env.hid)
    assert items == []


def test_unrelated_addition_keeps_it_hidden(env, monkeypatch):
    server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w"})
    provision.add_to_inventory("kodomo7.local", path=env.inv)
    monkeypatch.setattr(server_mod, "resolve_inventory_ips", lambda entries: {})
    monkeypatch.setattr(server_mod, "read_neighbors", lambda: [])
    monkeypatch.setattr(server_mod, "load_known_macs", lambda: {})
    view = server_mod._gather()
    assert [h["device_id"] for h in view["hidden"]] == ["pizero2w"]


# --- device_id の決め方(2026-11-12 の実機の値で) --------------------------------

def test_unreachable_child_still_resolves_from_the_entry_name(env):
    """子に届かない(getent も ssh も空)。pizero2w-2.local → pizero2w-2 は名前から決まる。"""
    r = server_mod.remove_preview({"entry": "pizero2w-2.local"})
    assert (r["status"], r["device_id"], r["device_id_source"], r["records"]) == (
        "ready", "pizero2w-2", "name", 410)
    assert r["needs_ack"] is False


def test_unknown_name_stops_with_candidates_and_nothing_is_written(env):
    env.state["ids"] = {"pizero2w": 1305, "raspberrypi5-003": 25}
    r = server_mod.remove_preview({"entry": "pizero2w-2.local"})
    assert r["status"] == "choose"
    assert r["device_id"] is None
    assert [c["device_id"] for c in r["candidates"]] == ["pizero2w"]
    before = (_digest(env.inv), env.macs.read_bytes())
    # 名前が決まらないまま(device_id なし / 推測のまま了承なし)は、何も書き換えない
    for req in ({"entry": "pizero2w-2.local", "device_id": None},
                {"entry": "pizero2w-2.local", "device_id": "pizero2w-2"}):
        res = server_mod.remove_child(req)
        assert res["ok"] is False
        assert "何も書き換えていません" in res["message"]
    assert (_digest(env.inv), env.macs.read_bytes()) == before
    assert not env.hid.exists()


def test_user_can_pick_a_candidate_or_acknowledge_no_record(env):
    env.state["ids"] = {"pizero2w": 1305}
    r = server_mod.remove_child({"entry": "pizero2w-2.local", "device_id": "pizero2w"})
    assert r["ok"] is True
    assert r["hidden_device_id"] == "pizero2w"

    r = server_mod.remove_child({"entry": "zero2", "device_id": "zero2-new",
                                 "acknowledge_no_record": True})
    assert r["ok"] is True
    assert "記録はまだありません" in r["message"]


def test_unreadable_inbox_requires_acknowledgement(env):
    env.state["ids"] = None
    assert server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w"})["ok"] is False
    assert not env.hid.exists()
    ok = server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w",
                                  "acknowledge_no_record": True})
    assert ok["ok"] is True


def test_candidate_order_exact_then_prefix():
    ids = {"pizero2w": 9, "pizero2w-2-old": 2, "pizero2w-2": 1, "other": 50, "hub-1": 7}
    got = hidden.candidate_device_ids("pizero2w-2.local", ["pizero2w-2"], ids, {"hub-1"})
    assert [c["device_id"] for c in got] == ["pizero2w-2", "pizero2w-2-old", "pizero2w"]


def test_list_inbox_ids_requires_the_end_marker():
    assert hidden.list_inbox_device_ids(runner=lambda c: "ID\ta\t1\n") is None
    assert hidden.list_inbox_device_ids(runner=lambda c: "ID\ta\t1\nEND\n") == {"a": 1}


# --- 書いたあと読み戻す ----------------------------------------------------------

def test_two_removals_in_a_row_both_end_up_hidden_and_say_so(env):
    r1 = server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w"})
    r2 = server_mod.remove_child({"entry": "pizero2w-2.local", "device_id": "pizero2w-2"})
    assert r1["ok"]
    assert r2["ok"]
    assert "隠した: pizero2w-2(記録 410 件)" in r2["message"]
    assert "隠した: pizero2w(記録 1305 件)" in r1["message"]
    items, _ = hidden.load_hidden(env.hid)
    assert [(i["entry"], i["device_id"]) for i in items] == [
        ("zero2", "pizero2w"), ("pizero2w-2.local", "pizero2w-2")]
    assert server_mod._read_inventory() == ["raspberrypi5-003.local"]


def test_readback_mismatch_on_hidden_list_is_a_failure(env, monkeypatch):
    """隠しリストへの書き込みが黙って効かなかった(書いた側は成功を返す)。読み戻しで失敗にする。"""
    monkeypatch.setattr(hidden, "add_hidden", lambda *a, **k: [])
    r = server_mod.remove_child({"entry": "pizero2w-2.local", "device_id": "pizero2w-2"})
    assert r["ok"] is False
    assert "確認できませんでした" in r["message"]
    assert "pizero2w-2 が入っていません" in r["message"]


def test_readback_mismatch_on_inventory_is_a_failure(env, monkeypatch):
    monkeypatch.setattr(server_mod, "_write_inventory_without", lambda entry: None)
    r = server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w"})
    assert r["ok"] is False
    assert "名簿からまだ外れていません" in r["message"]


def test_hub_own_device_id_is_still_never_hidden(env):
    r = server_mod.remove_child({"entry": "zero2", "device_id": "tpc-hub-01",
                                 "acknowledge_no_record": True})
    assert r["ok"] is False
    assert not env.hid.exists()


# --- サーバーの版 ------------------------------------------------------------------

def test_fleet_view_carries_the_server_version(env, monkeypatch):
    monkeypatch.setattr(server_mod, "resolve_inventory_ips", lambda entries: {})
    monkeypatch.setattr(server_mod, "read_neighbors", lambda: [])
    monkeypatch.setattr(server_mod, "load_known_macs", lambda: {})
    sv = server_mod._gather()["server"]
    assert sv["version"] == server_mod.SERVER_VERSION == sv["disk_version"]
    assert sv["stale"] is False
    assert sv["started_at"]


def test_stale_server_refuses_to_remove_and_to_preview(env, monkeypatch):
    monkeypatch.setattr(server_mod, "SERVER_VERSION", "old-code-0000")
    assert server_mod.version_info()["stale"] is True
    before = (_digest(env.inv), env.macs.read_bytes())
    for r in (server_mod.remove_preview({"entry": "zero2"}),
              server_mod.remove_child({"entry": "zero2", "device_id": "pizero2w"})):
        assert r["ok"] is False
        assert "古い版" in r["message"]
    assert (_digest(env.inv), env.macs.read_bytes()) == before
    assert not env.hid.exists()


def test_index_html_serves_its_version_and_disables_remove_when_stale(env):
    import http.client
    import threading
    srv = server_mod.make_server(host="127.0.0.1", port=0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("GET", "/")
        body = c.getresponse().read().decode("utf-8")
        c.request("GET", "/api/version")
        ver = json.loads(c.getresponse().read())
    finally:
        srv.shutdown()
    assert f"const PAGE_VERSION = '{server_mod.code_fingerprint()}'" in body
    assert "__PAGE_VERSION__'" not in body.split("const PAGE_VERSION")[1].split("\n")[0]
    assert ver["version"] == server_mod.SERVER_VERSION
    # 警告文・外すボタンの無効化・版の表示が画面に入っている
    assert "サーバーが古い版です。フリート監視を再起動してください" in body
    assert "btn.disabled = true" in body
    assert 'id="stale-banner"' in body
    assert 'id="version"' in body
    assert "PAGE_VERSION !== sv.version" in body
    assert "sv.version !== sv.disk_version" in body
