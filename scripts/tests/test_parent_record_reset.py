import importlib.util
import sqlite3
from pathlib import Path

import pytest


def _load_reset():
    path = Path(__file__).parents[2] / "desktop/presence-tools/clear-parent-records.py"
    spec = importlib.util.spec_from_file_location("reset_parent_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_clear_only_record_tables_and_count(tmp_path):
    module = _load_reset()
    pairs = [
        (tmp_path / f"{name}.db", name) for name in ("inbox", "record_inbox", "pending_events")
    ]
    for path, name in pairs:
        with sqlite3.connect(path) as conn:
            conn.execute(f"CREATE TABLE {name}(v TEXT)")  # noqa: S608
            conn.execute(f"INSERT INTO {name} VALUES (?)", ("record",))  # noqa: S608
            conn.execute("CREATE TABLE keep(v TEXT)")
            conn.execute("INSERT INTO keep VALUES ('unrelated')")
    assert module.clear_sqlite(pairs) == {name: 1 for _, name in pairs}
    for path, name in pairs:
        with sqlite3.connect(path) as conn:
            assert conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] == 0  # noqa: S608
            assert conn.execute("SELECT v FROM keep").fetchone()[0] == "unrelated"


def test_failed_precheck_does_not_clear_any_table(tmp_path):
    module = _load_reset()
    first = tmp_path / "first.db"
    second = tmp_path / "second.db"
    with sqlite3.connect(first) as conn:
        conn.execute("CREATE TABLE inbox(v TEXT)")
        conn.execute("INSERT INTO inbox VALUES ('keep')")
    with sqlite3.connect(second) as conn:
        conn.execute("CREATE TABLE unrelated(v TEXT)")
    with pytest.raises(ValueError, match="missing expected table"):
        module.clear_sqlite([(first, "inbox"), (second, "record_inbox")])
    with sqlite3.connect(first) as conn:
        assert conn.execute("SELECT COUNT(*) FROM inbox").fetchone()[0] == 1


def test_precheck_missing_table_does_not_change_other_db(tmp_path):
    module = _load_reset()
    first = tmp_path / "first.db"
    second = tmp_path / "second.db"
    with sqlite3.connect(first) as conn:
        conn.execute("CREATE TABLE inbox(v TEXT)")
        conn.execute("INSERT INTO inbox VALUES ('keep')")
    with sqlite3.connect(second) as conn:
        conn.execute("CREATE TABLE unrelated(v TEXT)")
    with pytest.raises(ValueError, match="missing expected table"):
        module.precheck_sqlite([(first, "inbox"), (second, "record_inbox")])
    with sqlite3.connect(first) as conn:
        assert conn.execute("SELECT COUNT(*) FROM inbox").fetchone()[0] == 1


def test_cancelled_desktop_dialog_never_calls_sudo(fake_bin):
    import subprocess

    root = Path(__file__).parents[2]
    fake_bin("zenity", "exit 1")
    fake_bin("sudo", 'printf "called\n" >> "$FAKE_LOG"')
    script = root / "desktop/presence-tools/clear-parent-records.sh"
    subprocess.run(["bash", str(script)], check=True)  # noqa: S603, S607
    assert fake_bin.log.read_text() == ""


def test_reset_refuses_inflight_start_before_stopping_services(tmp_path, monkeypatch):
    from types import SimpleNamespace

    module = _load_reset()
    config = tmp_path / 'docker/mosquitto'
    config.mkdir(parents=True)
    (config / 'mosquitto.conf').write_text('persistence false\n')
    monkeypatch.setattr(module, 'database_paths', lambda: [])
    calls = []

    def fake_command(*args, **kwargs):
        calls.append(args)
        if args[:2] == ('systemctl', 'show'):
            value = 'activating' if args[-1] == 'presence-factory-autoconnect.service' else 'active'
            return SimpleNamespace(stdout=value, returncode=0)
        raise AssertionError('unexpected stop or Docker action')

    monkeypatch.setattr(module, 'command', fake_command)
    with pytest.raises(RuntimeError, match='起動・停止処理中'):
        module.reset_hub(tmp_path)
    assert all(c[:2] == ('systemctl', 'show') for c in calls)
