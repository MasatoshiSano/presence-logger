"""Cross-entry history, reset and recovery contracts using only isolated fixtures."""

import hashlib
import io
import json
import threading
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import test_reliability as base
from fakes import FakeMqtt, load


class HistoryRegressionTests(base.OfflineCase):
    def csv(self):
        path = self.root / "send_logs" / "one.csv"
        path.parent.mkdir(exist_ok=True)
        path.write_text(base.LINE + "\n")
        return path

    def test_explicit_legacy_retry_is_stable_and_terminal_with_both_entries(self):
        path = self.csv()
        daemon = load("history_daemon", "child/child-csv-to-mqtt.py")
        daemon.DEVICE_ID = "history-test"
        rec = daemon.parse_line(base.LINE)
        store = base.ack.DeliveryStore(self.root / "ack.db", "same:1883/presence/record")
        history = {"sent_lines": {path.name: 1}}
        base.ack.migrate_csv_history(path, store, daemon.parse_line, history)
        client = FakeMqtt("ack")
        session = base.ack.AckSession(client, "presence/record", store, timeout=0, resend_after=0)
        client.loop_start()
        assert session.send(rec) == base.ack.SendOutcome.PENDING
        assert client.records == []
        assert store.retry_legacy(rec["event_id"])
        # The other entry re-runs migration, but must not revert the explicit decision.
        base.ack.migrate_csv_history(path, store, daemon.parse_line, history)
        assert session.send(rec) == base.ack.SendOutcome.ACKED
        reopened = base.ack.DeliveryStore(store.path, store.destination)
        assert reopened.get(rec["event_id"]).status == "acked"
        assert not reopened.retry_legacy(rec["event_id"])
        base.ack.migrate_csv_history(path, reopened, daemon.parse_line, history)
        assert session.send(rec) == base.ack.SendOutcome.ACKED
        assert len(client.records) == 1

    def test_reset_excludes_only_original_prefix_without_claiming_saved(self):
        path = self.csv()
        history = {
            "sent_lines": {path.name: 1},
            "reset_excluded": {
                path.name: {
                    "lines": 1,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
            },
        }
        lines = path.read_text().split("\n")[:-1]
        assert base.ack.reset_excluded_count(history, path.name, lines) == 1
        assert base.ack.reset_excluded_count(history, path.name, ["different"]) == 0
        assert base.ack.reset_excluded_count(history, path.name, []) == 0
        daemon = load("excluded_daemon", "child/child-csv-to-mqtt.py")
        store = base.ack.DeliveryStore(self.root / "ack.db", "same:1883/presence/record")
        assert base.ack.migrate_csv_history(path, store, daemon.parse_line, history) == 1
        assert store.get(daemon.parse_line(base.LINE)["event_id"]) is None
        client = FakeMqtt("ack")
        session = base.ack.AckSession(client, "presence/record", store, timeout=0)
        client.loop_start()
        result = base.ack.deliver_file(path, session, daemon.parse_line, excluded_lines=1)
        assert result.acked == 0
        assert result.reset_excluded == 1
        assert not result.complete  # excluded data must not be archived as sent
        assert client.records == []
        path.write_text(base.LINE + "\n20261228180001,001,002,003,4\n")
        assert (
            base.ack.reset_excluded_count(
                history,
                path.name,
                path.read_text().split("\n")[:-1],
            )
            == 1
        )

    def test_malformed_history_never_becomes_empty_success(self):
        path = self.root / "history.json"
        for body in ("{", "[]", '{"sent_lines":[]}', '{"sent_lines":{"a":-1}}'):
            path.write_text(body)
            with pytest.raises(ValueError, match="Expecting|invalid"):
                base.ack.read_history(path)

    def test_parent_initial_absence_reconnect_and_callback_validation(self):
        module = load("parent_recovery", "services/detector/src/mqtt_client.py")
        client = FakeMqtt()
        received = []
        handlers = {}
        client.message_callback_add = lambda topic, handler: handlers.update({topic: handler})
        with patch.object(base.PAHO, "Client", return_value=client):
            detector = module.DetectorMqttClient(client_id_prefix="test")
            detector.connect_and_loop(host="mqtt.invalid", port=1883)
            detector.subscribe_ack("presence/event/ack", lambda *args: received.append(args))
        assert "connect_async" in [call[0] for call in client.calls]
        client.calls.clear()
        client.on_connect(client, None, {}, 3)
        assert client.calls == []
        client.on_connect(client, None, {}, 0)
        assert client.calls == [("subscribe", "presence/event/ack", 2)]
        handler = handlers["presence/event/ack"]
        for body, retain in (([], False), ({"event_id": 1}, False), ({}, True)):
            handler(client, None, SimpleNamespace(payload=json.dumps(body).encode(), retain=retain))
        assert received == []
        handler(
            client,
            None,
            SimpleNamespace(
                payload=json.dumps(
                    {
                        "event_id": "same-id",
                        "mk_date_committed": "20261228180000",
                    }
                ).encode(),
                retain=False,
            ),
        )
        assert received == [("same-id", "20261228180000")]

    def test_periodic_retry_recovers_after_failed_start_and_later_outage(self):
        helper = load("periodic_helper", "scripts/start_stack.py")
        state = {"ready": False, "ups": 0}

        def run(args, **kwargs):
            if args[1:3] == ["compose", "config"]:
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps(
                        {
                            "services": {"mosquitto": {"ports": []}},
                        }
                    ),
                )
            if args[0:2] == ["docker", "info"]:
                return SimpleNamespace(returncode=0 if state["ready"] else 1)
            assert args == ["docker", "compose", "up", "-d", "--no-build", "--pull", "never"]
            state["ups"] += 1
            return SimpleNamespace(returncode=0)

        clock = base.FakeClock()
        for ready, expected in ((False, False), (True, True), (False, False), (True, True)):
            state["ready"] = ready
            ok, _ = helper.start_stack(
                self.root,
                timeout=2,
                interval=1,
                run=run,
                clock=clock.clock,
                sleep=clock.sleep,
            )
            assert ok == expected
        assert state["ups"] == 2
        timer = (base.ROOT / "systemd/presence-logger-recovery.timer").read_text()
        assert "OnUnitInactiveSec=30s" in timer
        assert "PartOf=presence-logger.service" in timer
        unit = (base.ROOT / "systemd/presence-logger.service").read_text()
        assert "Wants=presence-logger-recovery.timer" in unit
        # A dependency stopping must not stop the timer through PartOf; readiness
        # is checked by the bounded helper instead of cascading Requires stops.
        assert "\nRequires=" not in unit
        assert "Wants=docker.service network-online.target NetworkManager.service" in unit

    def test_web_and_daemon_concurrent_start_hold_old_and_progress_new_data(self):
        path = self.csv()
        path.write_text(base.LINE + "\n20261228180001,001,002,003,4\n")
        history_path = self.root / "send_target_state.json"
        history_path.write_text(json.dumps({"sent_lines": {path.name: 1}}))
        daemon = load("concurrent_daemon", "child/child-csv-to-mqtt.py")
        web = load("concurrent_web", "child/web_server.py")
        daemon.WATCH_DIR = path.parent
        daemon.ARCHIVE_DIR = self.root / "sent"
        daemon.NACKED_DIR = self.root / "nacked"
        daemon.ACK_DB = self.root / "ack.db"
        daemon.DEVICE_ID = "same-child"
        web.SEND_LOG_DIR = str(path.parent)
        web.SEND_TARGET_STATE_PATH = str(history_path)
        web.SEND_ACK_DB_PATH = str(daemon.ACK_DB)
        web._send_device_id = lambda: "same-child"
        cfg = {"host": daemon.MQTT_HOST, "port": daemon.MQTT_PORT, "topic": daemon.TOPIC}
        clients = []
        errors = []
        results = []
        barrier = threading.Barrier(2)

        def client_factory(*args, **kwargs):
            client = FakeMqtt("ack")
            clients.append(client)
            return client

        def run(operation):
            try:
                barrier.wait(timeout=3)
                results.append(operation())
            except Exception as exc:
                errors.append(exc)

        def factory(*args):
            return base.ack.AckSession(*args, timeout=0, resend_after=0)

        real_sleep = base.time.sleep

        def stop_after_poll(seconds):
            if seconds == daemon.POLL_SECONDS:
                raise KeyboardInterrupt
            real_sleep(seconds)
        with (
            patch.object(base.PAHO, "Client", side_effect=client_factory),
            patch.object(daemon, "AckSession", side_effect=factory),
            patch.object(web, "AckSession", side_effect=factory),
            patch("time.sleep", side_effect=stop_after_poll),
            redirect_stdout(io.StringIO()),
        ):
            threads = [
                threading.Thread(target=run, args=(daemon.main,)),
                threading.Thread(target=run, args=(lambda: web._publish_lines(cfg),)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)
                assert not thread.is_alive()
        assert errors == []
        assert len(results) == 2
        store = base.ack.DeliveryStore(
            daemon.ACK_DB, f"{daemon.MQTT_HOST}:{daemon.MQTT_PORT}/{daemon.TOPIC}"
        )
        old, new = [daemon.parse_line(line) for line in path.read_text().splitlines()]
        assert store.get(old["event_id"]).status == "legacy_unverified"
        assert store.get(new["event_id"]).status == "acked"
        published = [rec for client in clients for rec in client.records]
        assert published
        assert all(rec["event_id"] == new["event_id"] for rec in published)
        assert path.exists()
        assert list(daemon.ARCHIVE_DIR.glob("*.csv")) == []

    def test_239_second_start_and_241_second_periodic_recovery(self):
        helper = load("boundary_helper", "scripts/start_stack.py")
        for ready_at in (239, 241):
            clock = base.FakeClock()
            ups = []

            def run(args, _clock=clock, _ready_at=ready_at, _ups=ups, **kwargs):
                if args[1:3] == ["compose", "config"]:
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps(
                            {
                                "services": {
                                    "mosquitto": {
                                        "ports": [{"target": 1883, "host_ip": "192.0.2.1"}]
                                    },
                                }
                            }
                        ),
                    )
                if args[0] == "ip":
                    return SimpleNamespace(
                        returncode=0,
                        stdout=json.dumps(
                            [
                                {
                                    "addr_info": (
                                        [{"local": "192.0.2.1"}]
                                        if _clock.now >= _ready_at else []
                                    )
                                }
                            ]
                        ),
                    )
                if args[1] == "info":
                    return SimpleNamespace(returncode=0)
                _ups.append(args)
                return SimpleNamespace(returncode=0)

            kwargs = {"run": run, "clock": clock.clock, "sleep": clock.sleep, "interval": 1}
            ok, _ = helper.start_stack(self.root, timeout=240, **kwargs)
            assert ok == (ready_at == 239)
            if ready_at == 241:
                assert ups == []
                ok, _ = helper.start_stack(self.root, timeout=20, **kwargs)
                assert ok
            assert len(ups) == 1
            assert ups[0] == ["docker", "compose", "up", "-d", "--no-build", "--pull", "never"]
