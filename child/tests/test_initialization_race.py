import json
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from child.tests.test_ack_delivery import AckSession, Client, DeliveryStore, SendOutcome

ROOT = Path(__file__).resolve().parents[2]
OLD = """CREATE TABLE delivery (
destination TEXT NOT NULL, event_id TEXT NOT NULL, mk_date TEXT NOT NULL,
payload TEXT NOT NULL, status TEXT NOT NULL
CHECK(status IN ('pending','acked','legacy_unverified')),
last_attempt_at REAL, acked_at TEXT, PRIMARY KEY(destination,event_id));"""


def legacy(path, wal=False):
    with sqlite3.connect(path) as db:
        if wal:
            db.execute("PRAGMA journal_mode=WAL")
        db.execute(OLD)
        for status in ("pending", "acked", "legacy_unverified"):
            db.execute(
                "INSERT INTO delivery VALUES(?,?,?,?,?,?,?)",
                (
                    "other",
                    status,
                    "20261228230000",
                    json.dumps({"event_id": status}),
                    status,
                    12,
                    "old-commit" if status == "acked" else None,
                ),
            )


@pytest.mark.parametrize("kind", ["new", "old-delete", "old-wal"])
def test_web_daemon_separate_process_concurrent_initialization(tmp_path, kind):
    for round_no in range(5):
        path = tmp_path / f"{round_no}.db"
        if kind != "new":
            legacy(path, wal=kind == "old-wal")
        gate = tmp_path / f"gate-{round_no}"
        workers = [
            subprocess.Popen(  # noqa: S603
                [
                    sys.executable,
                    "-B",
                    str(ROOT / "child/tests/init_process.py"),
                    str(ROOT),
                    str(path),
                    str(gate),
                    role,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            for role in ("web", "daemon", "web", "daemon")
        ]
        deadline = time.monotonic() + 10
        while len(list(tmp_path.glob(gate.name + ".*"))) != 4:
            assert time.monotonic() < deadline
            time.sleep(0.005)
        gate.touch()
        for proc in workers:
            stdout, stderr = proc.communicate(timeout=12)
            assert proc.returncode == 0, (stdout, stderr)
        with sqlite3.connect(path) as db:
            assert (
                db.execute("SELECT COUNT(*) FROM delivery WHERE event_id='shared'").fetchone()[0]
                == 1
            )
            assert (
                db.execute("SELECT status FROM delivery WHERE event_id='shared'").fetchone()[0]
                == "acked"
            )
            if kind != "new":
                rows = db.execute(
                    "SELECT event_id,status,last_attempt_at,acked_at FROM delivery "
                    "WHERE destination='other' ORDER BY event_id"
                ).fetchall()
                assert rows == [
                    ("acked", "acked", 12, "old-commit"),
                    ("legacy_unverified", "legacy_unverified", 12, None),
                    ("pending", "pending", 12, None),
                ]
            assert (
                db.execute("SELECT name FROM sqlite_master WHERE name='delivery_new'").fetchone()
                is None
            )


def test_busy_initialization_retries_then_succeeds(tmp_path, monkeypatch):
    path = tmp_path / "locked.db"
    owner = sqlite3.connect(path)
    owner.execute("CREATE TABLE blocker(x)")
    owner.execute("BEGIN EXCLUSIVE")
    retry = threading.Event()
    sleep = time.sleep
    import ack_delivery

    def observe(seconds):
        retry.set()
        sleep(seconds)

    monkeypatch.setattr(ack_delivery.time, "sleep", observe)
    errors = []
    stores = []

    def initialize():
        try:
            stores.append(DeliveryStore(path, "test", init_timeout=2))
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=initialize)
    worker.start()
    try:
        assert retry.wait(1)
    finally:
        owner.rollback()
        owner.close()
    worker.join(timeout=3)
    assert not worker.is_alive()
    assert errors == []
    assert len(stores) == 1


def test_busy_deadline_is_failure_without_partial_success(tmp_path):
    path = tmp_path / "deadline.db"
    with sqlite3.connect(path) as owner:
        owner.execute("CREATE TABLE blocker(x)")
        owner.execute("BEGIN EXCLUSIVE")
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            DeliveryStore(path, "test", init_timeout=0.2)
        assert time.monotonic() - started < 1.5
        assert (
            owner.execute("SELECT name FROM sqlite_master WHERE name='delivery'").fetchone() is None
        )


def test_corruption_is_not_retried_or_success(tmp_path, monkeypatch):
    path = tmp_path / "corrupt.db"
    path.write_bytes(b"not a sqlite database" * 20)
    original = path.read_bytes()
    import ack_delivery

    monkeypatch.setattr(ack_delivery.time, "sleep", lambda seconds: pytest.fail("unexpected retry"))
    with pytest.raises(sqlite3.DatabaseError, match="not a database"):
        DeliveryStore(path, "test")
    assert path.read_bytes() == original


def test_read_only_is_not_retried_or_success(tmp_path, monkeypatch):
    path = tmp_path / "readonly.db"
    legacy(path)
    import ack_delivery

    monkeypatch.setattr(ack_delivery.time, "sleep", lambda seconds: pytest.fail("unexpected retry"))
    path.chmod(0o444)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            DeliveryStore(path, "test")
    finally:
        path.chmod(0o644)


def test_failed_migration_rolls_back_and_does_not_retry(tmp_path):
    path = tmp_path / "rollback.db"
    legacy(path)
    attempts = []

    class BrokenMigration(DeliveryStore):
        def _migrate(self, connection):
            attempts.append(1)
            super()._migrate(connection)
            connection.execute("SELECT missing_column FROM delivery")

    with pytest.raises(sqlite3.OperationalError, match="no such column"):
        BrokenMigration(path, "test")
    assert attempts == [1]
    with sqlite3.connect(path) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(delivery)")}
        assert "nack_reason" not in columns
        assert db.execute("SELECT COUNT(*) FROM delivery").fetchone()[0] == 3
        assert (
            db.execute("SELECT name FROM sqlite_master WHERE name='delivery_new'").fetchone()
            is None
        )
    assert DeliveryStore(path, "test").get("missing") is None


def test_ack_and_duplicate_after_repeated_initialization(tmp_path):
    path = tmp_path / "ack.db"
    rec = {"event_id": "one", "mk_date": "20261228230000", "device_id": "child"}
    for _ in range(4):
        store = DeliveryStore(path, "same")
        client = Client(ack=False)
        session = AckSession(client, "presence/record", store, timeout=0, resend_after=0)
        client.on_connect(client, None, {}, 0)
        client.on_subscribe(client, None, 7, [2, 2])
        if store.get("one") is None:
            assert session.send(rec) == SendOutcome.PENDING
            assert store.get("one").status == "pending"
            client.ack = True
            assert session.send(rec) == SendOutcome.ACKED
        else:
            assert session.send(rec) == SendOutcome.ACKED
            assert client.published == []
