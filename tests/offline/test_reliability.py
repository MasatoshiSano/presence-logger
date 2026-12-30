"""Run on Python 3.13: python3 -m unittest discover -s tests/offline -v.

This suite uses the pinned pytest assertion helpers, with no installed drivers.
It executes real sender, inbox,
Web and ACK code with temporary SQLite/CSV and offline collaborators. The camera
class alone is AST-loaded because importing Picamera would open real devices.
"""

from __future__ import annotations

import ast
import csv
import http.client
import importlib
import io
import json
import logging
import os
import runpy
import tempfile
import time
import unittest
import urllib.error
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fakes import (
    ROOT,
    FakeAcks,
    FakeClock,
    FakeMqtt,
    FakeNetwork,
    FakeOracle,
    forbidden,
    install_import_doubles,
    load,
)

PAHO = install_import_doubles()
ack = importlib.import_module("ack_delivery")
CircuitBreaker = importlib.import_module("services.bridge.src.circuit_breaker").CircuitBreaker
InboxEvent = importlib.import_module("services.bridge.src.inbox").InboxEvent
InboxRepository = importlib.import_module("services.bridge.src.inbox").InboxRepository
MergeResult = importlib.import_module("services.bridge.src.oracle_client").MergeResult
execute_merge = importlib.import_module("services.bridge.src.oracle_client").execute_merge
execute_merge_via_jdbc = importlib.import_module(
    "services.bridge.src.oracle_jdbc_client"
).execute_merge_via_jdbc
ProfileResolver = importlib.import_module("services.bridge.src.profile_resolver").ProfileResolver
RecordInboxEvent = importlib.import_module("services.bridge.src.record_inbox").RecordInboxEvent
RecordInboxRepository = importlib.import_module(
    "services.bridge.src.record_inbox"
).RecordInboxRepository
RecordSender = importlib.import_module("services.bridge.src.record_sender").RecordSender
RecordSenderDeps = importlib.import_module("services.bridge.src.record_sender").RecordSenderDeps
Sender = importlib.import_module("services.bridge.src.sender").Sender
SenderDeps = importlib.import_module("services.bridge.src.sender").SenderDeps

logging.disable(logging.CRITICAL)
NOW = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
LINE = "20261228180000,001,002,003,3"
PROFILE = {
    "oracle": {
        "host": "db.invalid",
        "port": 1521,
        "service_name": "TEST",
        "user": "test-user",
        "password": "test-only",
    }
}


class OfflineCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="presence-offline-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for target in ("socket.socket.connect", "socket.create_connection", "subprocess.run"):
            self.enterContext(patch(target, side_effect=forbidden))


def event():
    return InboxEvent(
        event_id="event-one",
        event_type="ENTER",
        mk_date="20261228180000",
        monotonic_ns=1,
        wall_synced=True,
        device_id="camera-test",
        score=0.9,
        raw_payload="{}",
        status="received",
        ssid_at_receive="factory",
        profile_at_send=None,
        mk_date_committed=None,
        received_at_iso=NOW.isoformat(),
        sent_at_iso=None,
        retry_count=0,
        next_retry_at_iso=None,
        last_error=None,
    )


def record():
    return RecordInboxEvent(
        event_id="record-one",
        mk_date="20261228180000",
        sta_no1="001",
        sta_no2="002",
        sta_no3="003",
        t1_status=3,
        device_id="child-test",
        raw_payload="{}",
        status="received",
        received_at_iso=NOW.isoformat(),
        sent_at_iso=None,
        mk_date_committed=None,
        retry_count=0,
        next_retry_at_iso=None,
        last_error=None,
    )


class JdbcTests(OfflineCase):
    def result(self, body=None, error=None):
        response = type(
            "Response",
            (),
            {
                "__enter__": lambda s: s,
                "__exit__": lambda *a: False,
                "read": lambda s: body.encode(),
            },
        )()
        with patch("urllib.request.urlopen", side_effect=error, return_value=response):
            return execute_merge_via_jdbc(
                PROFILE["oracle"],
                proxy_url="http://jdbc.invalid",
                table_name="TEST_TABLE",
                mk_date="20261228180000",
                sta_no1="001",
                sta_no2="002",
                sta_no3="003",
                t1_status=3,
            )

    def test_real_success_and_idempotent_zero_rows(self):
        for count in (0, 1):
            with self.subTest(count=count):
                result = self.result(f"rows_affected={count}\nora_code=\nerror_message=\n")
                assert result == MergeResult(count, None, "")

    def test_untrusted_http_200_bodies_have_an_error(self):
        bodies = [
            "",
            "ok",
            "rows_affected=1\nora_code=\n",
            "rows_affected=not-an-int\nora_code=\nerror_message=\n",
            "rows_affected=-1\nora_code=\nerror_message=\n",
            "rows_affected=1\nora_code=invalid\nerror_message=\n",
            "rows_affected=1\nora_code=\nerror_message=\nora_code=\n",
        ]
        for body in bodies:
            with self.subTest(body=body):
                result = self.result(body)
                assert result.error_message

    def test_transport_errors_never_look_successful(self):
        errors = [
            urllib.error.URLError("refused"),
            TimeoutError("timed out"),
            ConnectionResetError("reset"),
            http.client.IncompleteRead(b"rows_affected=1\n", 15),
            urllib.error.HTTPError("http://jdbc.invalid", 500, "server error", {}, None),
        ]
        for error in errors:
            with self.subTest(error=type(error).__name__):
                result = self.result(error=error)
                assert result.rows_affected == 0
                assert result.error_message

    def test_commit_error_after_one_affected_row_is_not_a_success(self):
        import oracledb

        class Cursor:
            rowcount = 1

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, *args):
                pass

        class Connection:
            def cursor(self):
                return Cursor()

            def commit(self):
                raise oracledb.DatabaseError(SimpleNamespace(code=0, message="commit failed"))

        result = execute_merge(
            Connection(),
            table_name="TEST",
            mk_date="m",
            sta_no1="1",
            sta_no2="2",
            sta_no3="3",
            t1_status=1,
        )
        assert result.rows_affected == 0
        assert result.error_message


class BridgeTests(OfflineCase):
    def build(self, kind, result):
        resolver = ProfileResolver(profiles={"factory": PROFILE}, unknown_policy="hold")
        common = {
            "resolver": resolver,
            "breaker": CircuitBreaker(half_open_after_seconds=60, permanent_codes={942}),
            "network": FakeNetwork(),
            "oracle": FakeOracle(result),
            "mqtt": FakeAcks(),
        }
        if kind == "event":
            repository = InboxRepository(self.root / "events.db")
            repository.init()
            item = event()
            repository.insert_received(item)
            deps = SenderDeps(
                **common,
                inbox=repository,
                time_watcher=SimpleNamespace(baseline=None),
                device_cfg={"station": {"sta_no1": "001", "sta_no2": "002", "sta_no3": "003"}},
                topic_ack="presence/event/ack",
            )
            sender = Sender(deps=deps)
        else:
            repository = RecordInboxRepository(self.root / "records.db")
            repository.init()
            item = record()
            repository.insert_received(item)
            deps = RecordSenderDeps(
                **common,
                record_inbox=repository,
                topic_ack="presence/record/ack",
                topic_nack="presence/record/nack",
                unretryable_ora_codes=frozenset({1}),
            )
            sender = RecordSender(deps=deps)
        return sender, deps, repository, item

    def test_http_failures_remain_received_on_both_paths(self):
        for kind in ("event", "record"):
            with self.subTest(kind=kind):
                sender, deps, repository, item = self.build(kind, MergeResult(0, None, "HTTP 500"))
                sender.run_once(now=NOW)
                stored = repository.get(item.event_id)
                assert stored.status == "received"
                assert stored.retry_count == 1
                assert deps.mqtt.acks == []
                assert stored.next_retry_at_iso is not None

    def test_real_empty_string_success_commits_and_acks_both_paths(self):
        for kind in ("event", "record"):
            with self.subTest(kind=kind):
                sender, deps, repository, item = self.build(kind, MergeResult(1, None, ""))
                sender.run_once(now=NOW)
                assert repository.get(item.event_id).status == "sent"
                assert len(deps.mqtt.acks) == 1
                assert deps.mqtt.acks[0]["mk_date_committed"] == item.mk_date

    def test_retry_is_persistent_then_succeeds_without_early_ack(self):
        for kind in ("event", "record"):
            with self.subTest(kind=kind):
                sender, deps, repository, item = self.build(kind, MergeResult(0, None, "timeout"))
                sender.run_once(now=NOW)
                reopened = type(repository)(repository.path)
                assert reopened.get(item.event_id).retry_count == 1
                sender.run_once(now=NOW + timedelta(seconds=1))
                assert len(deps.oracle.calls) == 1
                deps.oracle.result = MergeResult(0, None, "")
                sender.run_once(now=NOW + timedelta(seconds=6))
                assert reopened.get(item.event_id).status == "sent"
                assert len(deps.oracle.calls) == 2
                assert len(deps.mqtt.acks) == 1

    def test_ack_loss_replays_after_reopen_without_another_merge(self):
        for kind in ("event", "record"):
            with self.subTest(kind=kind):
                sender, deps, repository, item = self.build(kind, MergeResult(1, None, ""))
                sender.run_once(now=NOW)
                deps.mqtt.acks.clear()
                if kind == "event":
                    deps.inbox = InboxRepository(repository.path)
                else:
                    deps.record_inbox = RecordInboxRepository(repository.path)
                sender.receive(item)
                assert len(deps.mqtt.acks) == 1
                assert len(deps.oracle.calls) == 1
                deps.mqtt.acks.clear()
                changed = replace(item, device_id="changed")
                sender.receive(changed)
                assert deps.mqtt.acks == []

    def test_permanent_record_failure_and_duplicate_replay_nack(self):
        sender, deps, repository, item = self.build("record", MergeResult(0, 1, "duplicate"))
        sender.run_once(now=NOW)
        assert repository.get(item.event_id).status == "failed"
        assert deps.mqtt.acks == []
        assert len(deps.mqtt.nacks) == 1
        sender.receive(item)
        assert len(deps.mqtt.nacks) == 2
        assert len(deps.oracle.calls) == 1

    def test_profile_breaker_and_unknown_ssid_hold(self):
        sender, deps, repository, item = self.build("record", MergeResult(0, 942, "no table"))
        deps.network.cached_ssid = "unknown"
        sender.run_once(now=NOW)
        assert deps.oracle.calls == []
        deps.network.cached_ssid = "factory"
        sender.run_once(now=NOW)
        sender.run_once(now=NOW + timedelta(seconds=6))
        assert len(deps.oracle.calls) == 1
        assert repository.get(item.event_id).status == "received"
        assert deps.mqtt.acks == []


class AckTests(OfflineCase):
    def build(self, mode="drop"):
        store = ack.DeliveryStore(self.root / "ack.db", "mqtt.invalid:1883/presence/record")
        client = FakeMqtt(mode)
        session = ack.AckSession(client, "presence/record", store, timeout=0, resend_after=0)
        client.loop_start()
        rec = {"event_id": "one", "mk_date": "20261228180000"}
        return store, client, session, rec

    def test_pubcomp_is_pending_and_restart_retries_same_id(self):
        store, client, session, rec = self.build()
        assert session.send(rec) == ack.SendOutcome.PENDING
        assert store.get("one").status == "pending"
        store = ack.DeliveryStore(store.path, store.destination)
        other = FakeMqtt("ack")
        resumed = ack.AckSession(other, "presence/record", store, timeout=0, resend_after=0)
        other.loop_start()
        assert resumed.send(rec) == ack.SendOutcome.ACKED
        assert client.records[0] == other.records[0]
        assert store.get("one").acked_at

    def test_nack_terminal_cannot_be_overwritten_by_a_racing_ack(self):
        store, client, session, rec = self.build("nack")
        assert session.send(rec) == ack.SendOutcome.NACKED
        store.mark_acked("one", committed_at="late-ack")
        assert store.get("one").status == "nacked"
        client.records.clear()
        assert session.send(rec) == ack.SendOutcome.NACKED
        assert client.records == []

    def test_legacy_does_not_downgrade_an_ack(self):
        store, _, session, rec = self.build("ack")
        assert session.send(rec) == ack.SendOutcome.ACKED
        store.mark_legacy(rec)
        assert store.get("one").status == "acked"

    def test_destination_isolation_and_content_conflict(self):
        store, _, session, rec = self.build("ack")
        session.send(rec)
        assert ack.DeliveryStore(store.path, "other:1883/topic").get("one") is None
        with pytest.raises(ValueError, match="content mismatch"):
            session.send(dict(rec, mk_date="20261228180100"))

    def test_wrong_date_retained_unknown_and_malformed_notifications_are_ignored(self):
        store, client, session, rec = self.build()
        session.send(rec)
        invalid = [
            b"[]",
            b"null",
            b"false",
            b"bad",
            b'{"event_id":{}}',
            b'{"event_id":"one","schema_version":2}',
            b'{"event_id":"one","mk_date_committed":"wrong"}',
        ]
        for payload in invalid:
            with self.subTest(payload=payload):
                session._on_message(
                    client,
                    None,
                    SimpleNamespace(topic="presence/record/ack", payload=payload, retain=False),
                )
                session._on_message(
                    client,
                    None,
                    SimpleNamespace(topic="presence/record/nack", payload=payload, retain=True),
                )
                assert store.get("one").status == "pending"

    def test_malformed_nack_and_unknown_event_do_not_terminalize_a_record(self):
        store, client, session, rec = self.build()
        session.send(rec)
        for value in (
            [],
            None,
            {"event_id": {}},
            {"event_id": "one"},
            {"event_id": "one", "reason": []},
            {"event_id": "other", "reason": "failure"},
        ):
            with self.subTest(value=value):
                session._on_message(
                    client,
                    None,
                    SimpleNamespace(
                        topic="presence/record/nack",
                        payload=json.dumps(value).encode(),
                        retain=False,
                    ),
                )
                assert store.get("one").status == "pending"

    def test_disconnect_invalidates_old_suback_until_reconnect(self):
        store, client, session, rec = self.build()
        mid = client.mid
        session._on_disconnect(client, None, 1)
        session._on_subscribe(client, None, mid, [2, 2])
        session.send(rec)
        assert client.records == []
        client.loop_start()
        session.send(rec)
        assert len(client.records) == 1

    def test_denied_ack_suback_blocks_publish(self):
        store, client, session, rec = self.build()
        session._on_subscribe(client, None, client.mid, [128, 2])
        assert session.send(rec) == ack.SendOutcome.PENDING
        assert client.records == []

    def test_partial_invalid_and_pending_csv_is_never_complete(self):
        _, _, session, rec = self.build()
        path = self.root / "data.csv"
        path.write_text("good\nbad\nunfinished", encoding="utf-8")
        result = ack.deliver_file(path, session, lambda line: rec if line == "good" else None)
        assert not result.complete
        assert result.invalid == 1
        assert result.pending == 1


class WebTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.web = load("offline_web", "child/web_server.py")
        self.web.SEND_LOG_DIR = str(self.root / "logs")
        Path(self.web.SEND_LOG_DIR).mkdir()
        self.web.SEND_TARGET_STATE_PATH = str(self.root / "legacy.json")
        self.web.SEND_TARGET_CONFIG_PATH = str(self.root / "target.json")
        self.web.SEND_ACK_DB_PATH = str(self.root / "ack.db")
        self.cfg = {"host": "mqtt.invalid", "port": 1883, "topic": "presence/record"}
        Path(self.web.SEND_TARGET_CONFIG_PATH).write_text(json.dumps(self.cfg))
        self.web._send_device_id = lambda: "test-child"
        self.web.AckSession = lambda *a, **kw: ack.AckSession(*a, timeout=0, resend_after=0, **kw)
        self.path = Path(self.web.SEND_LOG_DIR) / "camera.csv"
        self.path.write_text(LINE + "\n")
        self.client = FakeMqtt()
        self.enterContext(patch.object(PAHO, "Client", return_value=self.client))

    def store(self):
        return ack.DeliveryStore(self.web.SEND_ACK_DB_PATH, "mqtt.invalid:1883/presence/record")

    def rec(self):
        return self.web._csv_line_to_record(LINE, "test-child")

    def test_web_pubcomp_without_oracle_ack_does_not_advance(self):
        sent, error = self.web._publish_lines(self.cfg)
        assert sent == 0
        assert error
        assert self.store().get(self.rec()["event_id"]).status == "pending"
        assert self.web._count_pending_lines() == 1
        assert not Path(self.web.SEND_TARGET_STATE_PATH).exists()

    def test_web_failure_then_ack_recovery_uses_identical_record(self):
        self.web._publish_lines(self.cfg)
        before = list(self.client.records)
        self.client.mode = "ack"
        sent, error = self.web._publish_lines(self.cfg)
        assert (sent, error) == (1, None)
        assert before[0] == self.client.records[-1]
        assert self.store().get(self.rec()["event_id"]).status == "acked"
        assert self.web._count_pending_lines() == 0
        assert self.path.read_text() == LINE + "\n"

    def test_legacy_sent_lines_are_unverified_not_acked_or_resent(self):
        Path(self.web.SEND_TARGET_STATE_PATH).write_text(
            json.dumps({"sent_lines": {"camera.csv": 1}})
        )
        sent, error = self.web._publish_lines(self.cfg)
        assert sent == 0
        assert "未検証" in error
        assert self.client.records == []
        assert self.store().get(self.rec()["event_id"]).status == "legacy_unverified"
        assert self.web._count_pending_lines() == 1

    def test_nack_is_visible_and_never_resent_or_counted_success(self):
        self.client.mode = "nack"
        sent, error = self.web._publish_lines(self.cfg)
        assert sent == 0
        assert "恒久失敗" in error
        first_count = len(self.client.records)
        sent, error = self.web._publish_lines(self.cfg)
        assert len(self.client.records) == first_count
        assert self.web._delivery_counts()["nacked"] == 1

    def test_daemon_and_web_share_payload_and_destination_ledger(self):
        daemon = load("offline_daemon", "child/child-csv-to-mqtt.py")
        daemon.DEVICE_ID = "test-child"
        assert daemon.parse_line(LINE) == self.rec()
        self.client.mode = "ack"
        session = ack.AckSession(self.client, self.cfg["topic"], self.store(), timeout=0)
        self.client.loop_start()
        assert session.send(daemon.parse_line(LINE)) == ack.SendOutcome.ACKED
        count = len(self.client.records)
        assert self.web._publish_lines(self.cfg) == (0, None)
        assert len(self.client.records) == count

    def test_invalid_rows_are_errors_and_unfinished_tail_is_not_published(self):
        self.path.write_text("invalid\n" + LINE)
        sent, error = self.web._publish_lines(self.cfg)
        assert sent == 0
        assert "不正" in error
        assert self.client.records == []

    def wire_bridge(self, *, first_response_fails=False, lose_first_ack=False):
        """Real Web -> record inbox -> JDBC parser -> ACK -> child ledger."""
        repository = RecordInboxRepository(self.root / "hub.db")
        repository.init()
        test = self
        state = {"now": NOW, "http_calls": 0, "ack_calls": 0}

        class JdbcOracle:
            def execute_merge_for_profile(self, *, profile, **kwargs):
                return execute_merge_via_jdbc(
                    profile["oracle"], proxy_url="http://jdbc.invalid", table_name="TEST", **kwargs
                )

        class BridgeNotifications(FakeAcks):
            def publish_ack(self, topic, **kwargs):
                # This assertion checks the ordering at the actual callback.
                assert repository.get(kwargs["event_id"]).status == "sent"
                state["ack_calls"] += 1
                if lose_first_ack and state["ack_calls"] == 1:
                    return
                test.client.on_message(
                    test.client,
                    None,
                    SimpleNamespace(topic=topic, payload=json.dumps(kwargs).encode(), retain=False),
                )

        def fake_http(*args, **kwargs):
            state["http_calls"] += 1
            if first_response_fails and state["http_calls"] == 1:
                raise urllib.error.URLError("Oracle sidecar unavailable")
            return type(
                "Response",
                (),
                {
                    "__enter__": lambda s: s,
                    "__exit__": lambda *a: False,
                    "read": lambda s: b"rows_affected=1\nora_code=\nerror_message=\n",
                },
            )()

        self.enterContext(patch("urllib.request.urlopen", side_effect=fake_http))
        sender = RecordSender(
            deps=RecordSenderDeps(
                record_inbox=repository,
                resolver=ProfileResolver(profiles={"factory": PROFILE}, unknown_policy="hold"),
                breaker=CircuitBreaker(half_open_after_seconds=60, permanent_codes=set()),
                network=FakeNetwork(),
                oracle=JdbcOracle(),
                mqtt=BridgeNotifications(),
                topic_ack="presence/record/ack",
            )
        )

        def publish(topic, payload, qos=0, retain=False):
            rec = json.loads(payload)
            self.client.records.append(rec)
            sender.receive(
                replace(
                    record(),
                    **{
                        key: rec[key]
                        for key in (
                            "event_id",
                            "mk_date",
                            "sta_no1",
                            "sta_no2",
                            "sta_no3",
                            "t1_status",
                            "device_id",
                        )
                    },
                )
            )
            sender.run_once(now=state["now"])
            return SimpleNamespace(
                rc=0, wait_for_publish=lambda **kwargs: None, is_published=lambda: True
            )

        self.client.publish = publish
        return repository, state

    def test_web_bridge_jdbc_failure_then_recovery_keeps_both_ledgers_consistent(self):
        repository, state = self.wire_bridge(first_response_fails=True)
        assert self.web._publish_lines(self.cfg)[0] == 0
        event_id = self.rec()["event_id"]
        assert repository.get(event_id).status == "received"
        assert self.store().get(event_id).status == "pending"
        assert state["ack_calls"] == 0
        state["now"] = NOW + timedelta(seconds=6)
        assert self.web._publish_lines(self.cfg) == (1, None)
        assert repository.get(event_id).status == "sent"
        assert self.store().get(event_id).status == "acked"
        assert state["http_calls"] == 2

    def test_lost_ack_republish_replays_ack_without_another_jdbc_merge(self):
        repository, state = self.wire_bridge(lose_first_ack=True)
        assert self.web._publish_lines(self.cfg)[0] == 0
        event_id = self.rec()["event_id"]
        assert repository.get(event_id).status == "sent"
        assert self.store().get(event_id).status == "pending"
        assert self.web._publish_lines(self.cfg) == (1, None)
        assert self.store().get(event_id).status == "acked"
        assert state["http_calls"] == 1
        assert self.client.records[0] == self.client.records[1]


class DaemonTests(OfflineCase):
    def run_daemon(self, mode):
        daemon = load("offline_daemon_lifecycle", "child/child-csv-to-mqtt.py")
        daemon.WATCH_DIR = self.root / "outbox"
        daemon.ARCHIVE_DIR = self.root / "sent"
        daemon.NACKED_DIR = self.root / "nacked"
        daemon.ACK_DB = self.root / "ack.db"
        daemon.DEVICE_ID = "test-child"
        daemon.WATCH_DIR.mkdir()
        path = daemon.WATCH_DIR / "camera.csv"
        path.write_text(LINE + "\n")
        daemon.AckSession = lambda *a: ack.AckSession(*a, timeout=0, resend_after=0)
        client = FakeMqtt(mode)
        with (
            patch.object(PAHO, "Client", return_value=client),
            patch("time.sleep", side_effect=KeyboardInterrupt),
            redirect_stdout(io.StringIO()),
        ):
            assert daemon.main() == 0
        assert "connect_async" in [call[0] for call in client.calls]
        return daemon, path

    def test_mqtt_completion_without_ack_does_not_archive(self):
        daemon, path = self.run_daemon("drop")
        assert path.exists()
        assert list(daemon.ARCHIVE_DIR.glob("*.csv")) == []

    def test_ack_allows_archive(self):
        daemon, path = self.run_daemon("ack")
        assert not path.exists()
        assert (daemon.ARCHIVE_DIR / "camera.csv").exists()

    def test_nack_archives_separately_with_reason_sidecar(self):
        daemon, path = self.run_daemon("nack")
        assert not path.exists()
        assert list(daemon.ARCHIVE_DIR.glob("*.csv")) == []
        assert (daemon.NACKED_DIR / "camera.csv").exists()
        sidecar = daemon.NACKED_DIR / "camera.csv.nack.jsonl"
        assert "ORA-1" in sidecar.read_text()


class CameraTests(OfflineCase):
    def test_csv_write_failure_keeps_transition_for_retry(self):
        tree = ast.parse((ROOT / "child/Picamera.py").read_text())
        definition = next(
            n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "SendLogger"
        )
        scope = {
            "os": os,
            "time": time,
            "csv": csv,
            "SEND_LOG_DIR": str(self.root),
            "_get_ip_cached": lambda: "127.0.0.1",
            "id_name_parts": lambda value: value,
            "compute_status_code": lambda *args: 3,
            "record_clock_token": lambda now: "verified-token",
            "uuid": __import__("uuid"),
            "datetime": datetime,
            "timezone": __import__("datetime").timezone,
            "timedelta": __import__("datetime").timedelta,
        }
        source = self.root / "send_logger_fixture.py"
        source.write_text(ast.unparse(definition))
        logger = runpy.run_path(str(source), init_globals=scope)["SendLogger"]()
        now = time.time()
        logger._cfg_ts = now
        logger.id_names = {"1": ["001", "002", "003"]}
        with (
            patch("builtins.open", side_effect=OSError("disk full")),
            redirect_stdout(io.StringIO()),
        ):
            logger.update(now, {})
        assert logger.prev_codes == {}
        logger.update(now, {})
        assert logger.prev_codes == {1: 3}
        with open(logger.cur_file) as output:
            rows = list(csv.reader(output))
            assert len(rows) == 1
            assert rows[0][5] == "verified-token"


class StartupTests(OfflineCase):
    def helper(self):
        if not (ROOT / "scripts/start_stack.py").exists():
            self.skipTest("new startup helper absent on baseline")
        return load("offline_start_stack", "scripts/start_stack.py")

    def runner(self, *, ips, docker_failures=0, up_failures=0, ports=None):
        calls = []
        count = {"ip": 0, "info": 0, "up": 0}

        def run(args, **kwargs):
            calls.append(args)
            if args[1:3] == ["compose", "config"]:
                body = {
                    "services": {
                        "mosquitto": {
                            "ports": ports
                            if ports is not None
                            else [{"target": 1883, "host_ip": "10.42.0.1"}]
                        }
                    }
                }
                return SimpleNamespace(returncode=0, stdout=json.dumps(body))
            if args[0] == "ip":
                present = ips[min(count["ip"], len(ips) - 1)]
                count["ip"] += 1
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps([{"addr_info": [{"local": address} for address in present]}]),
                )
            if args[1] == "info":
                count["info"] += 1
                return SimpleNamespace(returncode=int(count["info"] <= docker_failures), stdout="")
            if args[1:3] == ["compose", "up"]:
                count["up"] += 1
                assert "--no-build" in args
                assert args[-2:] == ["--pull", "never"]
                return SimpleNamespace(returncode=int(count["up"] <= up_failures), stdout="")
            raise AssertionError(args)

        return run, calls, count

    def test_ap_then_docker_then_compose_failure_and_recovery(self):
        helper = self.helper()
        clock = FakeClock()
        run, calls, count = self.runner(ips=[[], ["10.42.0.1"]], docker_failures=1, up_failures=1)
        ok, reason = helper.start_stack(
            self.root, timeout=30, interval=5, run=run, clock=clock.clock, sleep=clock.sleep
        )
        assert ok, reason
        assert count["up"] == 2
        assert clock.now == 15
        assert all(c[0] in ("ip", "docker") for c in calls)

    def test_missing_or_similar_ip_never_starts_docker_stack(self):
        helper = self.helper()
        clock = FakeClock()
        run, calls, count = self.runner(ips=[["10.42.0.10"]])
        ok, reason = helper.start_stack(
            self.root, timeout=12, interval=5, run=run, clock=clock.clock, sleep=clock.sleep
        )
        assert not ok
        assert clock.now == 12
        assert count["up"] == 0
        assert count["info"] == 0

    def test_standalone_without_published_port_does_not_require_an_ap(self):
        helper = self.helper()
        clock = FakeClock()
        run, calls, count = self.runner(ips=[[]], ports=[])
        ok, _ = helper.start_stack(self.root, run=run, clock=clock.clock, sleep=clock.sleep)
        assert ok
        assert count["ip"] == 0

    def test_custom_gateway_is_read_from_resolved_compose_config(self):
        helper = self.helper()
        clock = FakeClock()
        run, calls, count = self.runner(
            ips=[["192.0.2.1"]], ports=[{"target": 1883, "host_ip": "192.0.2.1"}]
        )
        ok, _ = helper.start_stack(self.root, run=run, clock=clock.clock, sleep=clock.sleep)
        assert ok

    def test_bridge_initial_connection_is_async_and_replays_subscriptions(self):
        mqtt_module = load("offline_bridge_mqtt", "services/bridge/src/mqtt_listener.py")
        client = FakeMqtt()
        with patch.object(PAHO, "Client", return_value=client):
            bridge = mqtt_module.BridgeMqttClient(client_id="offline")
            bridge.connect_and_loop(host="mqtt.invalid", port=1883)
            bridge.subscribe_text("presence/record", lambda *args: None)
        assert "connect_async" in [call[0] for call in client.calls]
        assert "connect" not in [call[0] for call in client.calls]
        client.calls.clear()
        bridge._on_connect(client, None, {}, 3)
        assert client.calls == []
        bridge._on_connect(client, None, {}, 0)
        assert client.calls[0][0:2] == ("subscribe", "presence/record")

    def test_oneshot_unit_has_bounded_helper_without_restart_directive(self):
        text = (ROOT / "systemd/presence-logger.service").read_text()
        assert "Type=oneshot" in text
        assert "RemainAfterExit=yes" in text
        assert "\nRestart=" not in text
        assert "scripts/start_stack.py --timeout 240" in text

    def test_main_wires_dependencies_before_subscriptions(self):
        tree = ast.parse((ROOT / "services/bridge/src/main.py").read_text())
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
        assignments = {
            n.targets[0].id: n.lineno
            for n in main.body
            if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
        }
        subscriptions = [
            n.lineno
            for n in main.body
            if isinstance(n, ast.Expr)
            and isinstance(n.value, ast.Call)
            and isinstance(n.value.func, ast.Attribute)
            and n.value.func.attr in ("subscribe_event", "subscribe_text")
        ]
        assert min(subscriptions) > assignments["record_sender"]

    def test_desktop_entry_resolves_canonical_sender_and_never_has_own_publish_path(self):
        desktop = load("offline_desktop_sender", "desktop/presence-tools/child-csv-to-mqtt.py")
        with patch.dict(os.environ, {"PRESENCE_REPO_DIR": str(ROOT)}):
            assert desktop.child_entry() == ROOT / "child/child-csv-to-mqtt.py"
        assert not hasattr(desktop, "publish_file")


if __name__ == "__main__":
    unittest.main()
