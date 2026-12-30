"""scripts/lib/child_reset.py の検証。すべて tmp_path の疑似ツリーで行い、実機データには触れない。

消す(R1〜R4)ものと、消さない(K1〜K12)ものの両方を確認する。
"""
import ast
import json
import os
import subprocess
import sys

import pytest

from scripts.tests.child_tree import (
    KEEP,
    PASSWORD_MARK,
    PSK_MARK,
    SEND_LOG_NAME,
    make_child_tree,
    snapshot,
    stamp,
    tree_signature,
)
from scripts.tests.shellhelp import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "lib" / "child_reset.py"
WEB_SERVER = REPO_ROOT / "child" / "web_server.py"


@pytest.fixture(autouse=True)
def _jail(tmp_path, monkeypatch):
    """child_reset が tmp_path の外(特に実機の /)を向いたら拒否される柵。"""
    monkeypatch.setenv("CHILD_RESET_TEST_JAIL", str(tmp_path))


def run(action, root, *extra, env=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    return subprocess.run(  # noqa: S603 (fixed argv)
        [sys.executable, str(SCRIPT), action, "--root", str(root), *extra],
        capture_output=True,
        text=True,
        env=e,
        check=False,
    )


def kv(proc):
    out = {}
    for line in proc.stdout.splitlines():
        k, sep, v = line.partition("=")
        if sep and k.isupper() and k != "FILE":
            out[k] = v
    return out


def files_of(proc):
    return [ln[len("FILE="):] for ln in proc.stdout.splitlines() if ln.startswith("FILE=")]


def last_line(proc):
    return proc.stdout.rstrip("\n").splitlines()[-1] if proc.stdout.strip() else ""


def r_paths(root):
    h = root / "home" / "pi"
    return [h / "outbox" / "a.csv", h / "nacked" / "x.csv", h / "nacked" / "x.csv.nack.jsonl",
            h / "ack.db", h / "ack.db-wal"]


# --- plan / apply / verify の基本 ---------------------------------------------------------


def test_plan_reports_counts_and_changes_nothing(tmp_path):
    root = make_child_tree(tmp_path)
    before = tree_signature(root)
    p = run("plan", root)
    assert p.returncode == 0, p.stdout + p.stderr
    assert last_line(p) == "CHILD_RESET_PLAN_OK"
    got = kv(p)
    assert got["OUTBOX_FILES"] == "1"
    assert got["OUTBOX_LINES"] == "3"
    assert got["NACKED_FILES"] == "2"
    assert got["ACKDB_PENDING"] == "2"
    assert int(got["ACKDB_FILES"]) >= 1
    assert got["SENDLOG_FILES"] == "1"
    assert got["SENDLOG_PENDING_LINES"] == "5"  # 旧MQTTカーソルはOracle保存の証明ではない
    assert got["SENDLOG_MODE"] == "mark-sent"
    assert int(got["TOTAL"]) > 0
    names = files_of(p)
    assert any(n.startswith("home/pi/outbox/a.csv\tdelete\t3") for n in names)
    assert any(n.startswith("home/pi/nacked/x.csv\tdelete") for n in names)
    assert any(n.startswith(f"home/pi/send_logs/{SEND_LOG_NAME}\tmark-sent\t5") for n in names)
    assert tree_signature(root) == before  # 木全体が1バイトも変わらない


def test_apply_then_verify_empties_targets_and_keeps_everything_else(tmp_path):
    root = make_child_tree(tmp_path)
    keep_before = snapshot(root, KEEP)
    h = root / "home" / "pi"
    assert all(v is not None for v in keep_before.values())

    a = run("apply", root)
    assert a.returncode == 0, a.stdout + a.stderr
    assert last_line(a) == "CHILD_RESET_APPLIED"

    # R1〜R4 が空
    assert not (h / "outbox" / "a.csv").exists()  # R1
    assert not list(h.glob("ack.db*"))  # R2
    assert not list((h / "nacked").iterdir())  # R3
    state = json.loads((h / "send_target_state.json").read_text(encoding="utf-8"))  # R4
    assert state["sent_lines"] == {SEND_LOG_NAME: 5}
    assert state["reset_excluded"][SEND_LOG_NAME]["lines"] == 5
    assert len(state["reset_excluded"][SEND_LOG_NAME]["sha256"]) == 64
    # K1〜K12 は 1 バイトも・mtime も変わらない
    assert snapshot(root, KEEP) == keep_before
    # sent/ と outbox の *.csv 以外は残る
    assert (h / "sent" / "old.csv").exists()
    assert (h / "outbox" / "note.txt").exists()
    assert (h / "nacked").is_dir()
    assert (h / "outbox").is_dir()

    v = run("verify", root)
    assert v.returncode == 0, v.stdout + v.stderr
    assert last_line(v) == "CHILD_RESET_VERIFIED"
    assert kv(v)["REMAINING"] == "0"


def test_send_log_csv_bytes_unchanged_and_partial_line_not_counted(tmp_path):
    root = make_child_tree(tmp_path)
    csv = root / "home" / "pi" / "send_logs" / SEND_LOG_NAME
    body, sig = csv.read_bytes(), tree_signature(root)[f"home/pi/send_logs/{SEND_LOG_NAME}"]
    assert run("apply", root).returncode == 0
    assert csv.read_bytes() == body
    assert tree_signature(root)[f"home/pi/send_logs/{SEND_LOG_NAME}"] == sig  # mtime も同じ
    # カーソルは完全行(5)まで。書きかけの 6 行目は数に入れない(確定したら次に送られる)
    state = json.loads((csv.parent.parent / "send_target_state.json").read_text("utf-8"))
    assert state["sent_lines"][SEND_LOG_NAME] == 5
    csv.write_text(csv.read_text("utf-8") + ",1\n", encoding="utf-8")  # 6 行目が確定
    p = run("plan", root)
    assert kv(p)["SENDLOG_PENDING_LINES"] == "1"


def _web_server_reader(root):
    """Read using the complete Web implementation, including its delivery dependencies."""
    import importlib.util
    sys.path.insert(0, str(WEB_SERVER.parent))
    spec = importlib.util.spec_from_file_location("reset_actual_web", WEB_SERVER)
    web = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(web)
    home = root / "home/pi"
    web.SEND_LOG_DIR = str(home / "send_logs")
    web.SEND_TARGET_STATE_PATH = str(home / "send_target_state.json")
    web.SEND_TARGET_CONFIG_PATH = str(home / "send_target_config.json")
    web.SEND_ACK_DB_PATH = str(home / "reader-ack.db")
    return vars(web)


def test_verify_uses_the_readers_own_rules(tmp_path):
    """書いた側でなく読み手に聞く: web_server と child-csv-to-mqtt の実コードで 0 を確認する。"""
    root = make_child_tree(tmp_path)
    # 旧2行は到達未検証、残り3行と共に数える。
    assert _web_server_reader(root)["_count_pending_lines"]() == 5
    assert run("apply", root).returncode == 0
    assert _web_server_reader(root)["_count_pending_lines"]() == 0  # 後: 読み手が 0
    h = root / "home" / "pi"
    assert list((h / "outbox").glob("*.csv")) == []  # child-csv-to-mqtt の WATCH_DIR.glob
    assert not (h / "ack.db").exists()


def test_hidden_csv_in_send_logs_is_ignored_like_web_server(tmp_path):
    """web_server は glob.glob('*.csv') を使う。ドット始まりは読まれないので数えない・触らない。"""
    root = make_child_tree(tmp_path)
    hidden = root / "home" / "pi" / "send_logs" / ".hid.csv"
    hidden.write_text("a\nb\n", encoding="utf-8")
    p = run("plan", root)
    assert kv(p)["SENDLOG_FILES"] == "1"
    assert run("apply", root).returncode == 0
    assert run("verify", root).returncode == 0
    assert hidden.read_text("utf-8") == "a\nb\n"


def test_send_logs_delete_mode(tmp_path):
    root = make_child_tree(tmp_path)
    keep_before = snapshot(root, KEEP)
    h = root / "home" / "pi"
    assert run("apply", root, "--send-logs", "delete").returncode == 0
    assert not list((h / "send_logs").glob("*.csv"))
    assert not (h / "send_target_state.json").exists()
    assert snapshot(root, KEEP) == keep_before
    assert run("verify", root, "--send-logs", "delete").returncode == 0


def test_idempotent_second_run_and_empty_tree(tmp_path):
    root = make_child_tree(tmp_path)
    assert run("apply", root).returncode == 0
    after_first = tree_signature(root)
    p = run("plan", root)
    assert kv(p)["TOTAL"] == "0"
    a = run("apply", root)
    assert a.returncode == 0
    assert last_line(a) == "CHILD_RESET_APPLIED"
    assert tree_signature(root) == after_first  # 2 回目は何も変えない
    # 何も無い木でも正常
    empty = make_child_tree(
        tmp_path, name="empty", outbox=False, nacked=False, ackdb_pending=None, send_logs=False
    )
    for action in ("plan", "apply", "verify"):
        r = run(action, empty)
        assert r.returncode == 0, r.stdout
    assert kv(run("plan", empty))["TOTAL"] == "0"
    assert not (empty / "home" / "pi" / "send_target_state.json").exists()  # 勝手に作らない


def test_unreadable_ack_db_is_reported_unknown_and_still_deleted(tmp_path):
    root = make_child_tree(tmp_path, ackdb_pending=None)
    db = root / "home" / "pi" / "ack.db"
    db.write_bytes(b"this is not sqlite" * 50)
    p = run("plan", root)
    assert kv(p)["ACKDB_PENDING"] == "unknown"
    assert int(kv(p)["TOTAL"]) > 0
    assert run("apply", root).returncode == 0
    assert not db.exists()


def test_json_output_has_counts_and_sentinel(tmp_path):
    root = make_child_tree(tmp_path)
    p = run("plan", root, "--json")
    assert p.returncode == 0
    assert last_line(p) == "CHILD_RESET_PLAN_OK"
    data = json.loads(p.stdout.splitlines()[0])
    assert data["outbox_lines"] == 3
    assert data["sendlog_pending_lines"] == 5
    assert data["ackdb_pending"] == 2
    assert any(f["action"] == "mark-sent" for f in data["files"])


def test_output_never_contains_secrets(tmp_path):
    root = make_child_tree(tmp_path)
    for action in ("plan", "apply", "verify"):
        r = run(action, root)
        assert PSK_MARK not in r.stdout + r.stderr
        assert PASSWORD_MARK not in r.stdout + r.stderr


def test_no_temp_files_left_behind(tmp_path):
    root = make_child_tree(tmp_path)
    assert run("apply", root).returncode == 0
    names = os.listdir(root / "home" / "pi")
    assert not [n for n in names if n.startswith(".send_target_state.json.")]


# --- 拒否(何も変えない) -------------------------------------------------------------------


def test_refuses_non_child_root(tmp_path):
    root = make_child_tree(tmp_path)
    hub = root / "etc" / "presence-logger"
    hub.mkdir(parents=True)
    (hub / "profiles.yaml").write_text("profiles: {}\n", encoding="utf-8")
    stamp(root)
    before = tree_signature(root)
    for action in ("plan", "apply", "verify"):
        r = run(action, root)
        assert r.returncode == 2, r.stdout
        assert "CHILD_RESET" not in r.stdout
    assert tree_signature(root) == before
    nowhere = tmp_path / "nohome"
    nowhere.mkdir()
    assert run("plan", nowhere).returncode == 2
    nochild = tmp_path / "nochild"
    (nochild / "home" / "pi").mkdir(parents=True)  # id_names_config.json が無い
    assert run("plan", nochild).returncode == 2


def test_refuses_symlinked_outbox_pointing_outside(tmp_path):
    root = make_child_tree(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.csv").write_text("precious\n", encoding="utf-8")
    ob = root / "home" / "pi" / "outbox"
    for p in ob.iterdir():
        p.unlink()
    ob.rmdir()
    ob.symlink_to(outside)
    before = tree_signature(root)
    outside_before = tree_signature(outside)
    for action in ("plan", "apply", "verify"):
        assert run(action, root).returncode == 3
    assert (outside / "keep.csv").read_text("utf-8") == "precious\n"
    assert tree_signature(outside) == outside_before
    assert tree_signature(root) == before


def test_refuses_symlinked_file_inside_outbox(tmp_path):
    root = make_child_tree(tmp_path)
    outside = tmp_path / "outside.csv"
    outside.write_text("precious\n", encoding="utf-8")
    link = root / "home" / "pi" / "outbox" / "evil.csv"
    link.symlink_to(outside)
    assert run("apply", root).returncode == 3
    assert outside.exists()
    assert (root / "home" / "pi" / "outbox" / "a.csv").exists()  # 途中まで消すこともしない


def test_refuses_symlinked_home_pi(tmp_path):
    other = make_child_tree(tmp_path, name="other")
    root = tmp_path / "linked"
    (root / "home").mkdir(parents=True)
    (root / "home" / "pi").symlink_to(other / "home" / "pi")
    other_before = tree_signature(other)
    for action in ("plan", "apply", "verify"):
        assert run(action, root).returncode == 3
    assert tree_signature(other) == other_before


def test_refuses_symlinked_ack_db_and_state(tmp_path):
    root = make_child_tree(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    state = root / "home" / "pi" / "send_target_state.json"
    state.unlink()
    state.symlink_to(outside)
    assert run("apply", root).returncode == 3
    assert outside.read_text("utf-8") == "{}"


@pytest.mark.parametrize(
    "conf",
    [
        "[Service]\nEnvironment=WATCH_DIR=/data/outbox\n",
        "[Service]\nEnvironment=ACK_DB=/data/ack.db\n",
        "[Service]\nEnvironment=\"NACKED_DIR=/data/n\"\n",
        "[Service]\nEnvironmentFile=/etc/default/child\n",
        "[Service]\nWorkingDirectory=/srv/child\n",
        "[Service]\nWorkingDirectory=\n",
    ],
)
def test_refuses_dropin_that_moves_the_watched_places(tmp_path, conf):
    root = make_child_tree(tmp_path)
    dropin = root / "etc" / "systemd" / "system" / "child-csv-to-mqtt.service.d" / "20-x.conf"
    dropin.write_text(conf, encoding="utf-8")
    before = tree_signature(root)
    r = run("apply", root)
    assert r.returncode == 3, r.stdout
    assert tree_signature(root) == before


def test_refuses_override_in_unit_file_but_allows_mqtt_host_dropin(tmp_path):
    root = make_child_tree(tmp_path)  # drop-in は MQTT_HOST のみ → 通る
    assert run("plan", root).returncode == 0
    unit = root / "etc" / "systemd" / "system" / "child-csv-to-mqtt.service"
    unit.write_text(unit.read_text("utf-8") + "Environment=WATCH_DIR=/x\n", encoding="utf-8")
    assert run("plan", root).returncode == 3


def test_refuses_unexpected_subdir_in_nacked(tmp_path):
    root = make_child_tree(tmp_path)
    (root / "home" / "pi" / "nacked" / "sub").mkdir()
    before = tree_signature(root)
    assert run("apply", root).returncode == 3
    assert tree_signature(root) == before


# --- 実パス保護 ---------------------------------------------------------------------------


def test_root_slash_requires_live(tmp_path):
    r = run("plan", "/")
    assert r.returncode == 98
    assert "CHILD_RESET" not in r.stdout
    assert "OUTBOX" not in r.stdout


def test_live_is_refused_for_non_slash_root(tmp_path, monkeypatch):
    monkeypatch.delenv("CHILD_RESET_TEST_JAIL")
    root = make_child_tree(tmp_path)
    assert run("plan", root, "--live").returncode == 98


def test_jail_rejects_root_outside_and_live(tmp_path):
    """柵の外(/ への --live を含む)は、何も走査せず 97。"""
    r = run("plan", "/", "--live")
    assert r.returncode == 97
    assert "OUTBOX" not in r.stdout
    assert "FILE=" not in r.stdout
    # 実機のパスには、柵が万一効かなくても何も変えない plan(読み取りのみ)しか向けない
    assert run("plan", "/usr").returncode == 97


def test_root_is_required_and_has_no_default():
    r = subprocess.run(  # noqa: S603 (fixed argv)
        [sys.executable, str(SCRIPT), "plan"], capture_output=True, text=True, check=False
    )
    assert r.returncode == 64


def test_verify_fails_when_something_remains(tmp_path):
    root = make_child_tree(tmp_path)
    r = run("verify", root)
    assert r.returncode == 5
    assert "CHILD_RESET_VERIFIED" not in r.stdout
    assert int(kv(r)["REMAINING"]) > 0
    # 一部だけ消えた状態でも残りがあれば失敗
    (root / "home" / "pi" / "outbox" / "a.csv").unlink()
    (root / "home" / "pi" / "nacked" / "x.csv").unlink()
    r = run("verify", root)
    assert r.returncode == 5
    assert "CHILD_RESET_VERIFIED" not in r.stdout


def test_source_parses_as_python39():
    """子は素の python3。match や実行時の X | Y を使っていないこと。"""
    ast.parse(SCRIPT.read_text(encoding="utf-8"), feature_version=(3, 9))


def test_source_is_standard_library_only():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    mods = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            mods.add((n.module or "").split(".")[0])
    assert mods <= set(sys.stdlib_module_names)


def test_apply_preserves_state_owner_and_mode(tmp_path):
    root = make_child_tree(tmp_path)
    state = root / "home" / "pi" / "send_target_state.json"
    state.chmod(0o600)
    uid = state.stat().st_uid
    assert run("apply", root).returncode == 0
    st = state.stat()
    assert st.st_mode & 0o777 == 0o600
    assert st.st_uid == uid


def test_new_state_file_takes_home_owner_and_0644(tmp_path):
    root = make_child_tree(tmp_path)
    state = root / "home" / "pi" / "send_target_state.json"
    state.unlink()
    assert run("apply", root).returncode == 0
    assert state.stat().st_mode & 0o777 == 0o644
    assert state.stat().st_uid == (root / "home" / "pi").stat().st_uid
