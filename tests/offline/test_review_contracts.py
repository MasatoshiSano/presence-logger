"""Independent contract probes, outside the unchanged candidate. No real I/O."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from fakes import FakeMqtt, forbidden, load
from test_reliability import PAHO

ROOT = Path(__file__).resolve().parents[2]
LINE = "20261228180000,001,002,003,3"


class ContractProbes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="independent-contract-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for target in ("socket.socket.connect", "socket.create_connection", "subprocess.run"):
            self.enterContext(patch(target, side_effect=forbidden))

    def test_reset_verify_success_agrees_with_actual_web_pending_count(self):
        from scripts.tests.child_tree import make_child_tree

        rootfs = make_child_tree(self.root)
        home = rootfs / "home/pi"
        reset = load("probe_child_reset", "scripts/lib/child_reset.py")
        with (
            patch.dict("os.environ", {"CHILD_RESET_TEST_JAIL": str(self.root)}),
            redirect_stdout(io.StringIO()),
        ):
            assert reset.main(["apply", "--root", str(rootfs)]) == 0
            assert reset.main(["verify", "--root", str(rootfs)]) == 0
        web = load("probe_reset_web", "child/web_server.py")
        web.SEND_LOG_DIR = str(home / "send_logs")
        web.SEND_TARGET_STATE_PATH = str(home / "send_target_state.json")
        web.SEND_TARGET_CONFIG_PATH = str(home / "send_target_config.json")
        web.SEND_ACK_DB_PATH = str(home / "ack.db")
        web._send_device_id = lambda: "isolated-review"
        assert (
            web._count_pending_lines() == 0
        ), "Reset verified zero, actual Web still reports pending rows"

    def test_parent_ack_subscription_is_restored_after_reconnect(self):
        module = load("probe_parent_mqtt", "services/detector/src/mqtt_client.py")
        client = FakeMqtt()
        with patch.object(PAHO, "Client", return_value=client):
            detector = module.DetectorMqttClient(client_id_prefix="isolated-review")
            detector.connect_and_loop(host="mqtt.invalid", port=1883)
            detector.subscribe_ack("presence/event/ack", lambda *a: None)
        client.calls.clear()
        if client.on_connect:
            client.on_connect(client, None, {}, 0)
        subscriptions = [x for x in client.calls if x[0] == "subscribe"]
        assert len(subscriptions) == 1, "Reconnected parent did not resubscribe ACK"

    def test_old_web_history_is_held_when_daemon_starts_first_on_same_directory(self):
        daemon = load("probe_daemon", "child/child-csv-to-mqtt.py")
        daemon.WATCH_DIR = self.root / "send_logs"
        daemon.WATCH_DIR.mkdir()
        daemon.ARCHIVE_DIR = self.root / "sent"
        daemon.NACKED_DIR = self.root / "nacked"
        daemon.ACK_DB = self.root / "ack.db"
        daemon.DEVICE_ID = "isolated-review"
        (daemon.WATCH_DIR / "old.csv").write_text(LINE + "\n")
        (self.root / "send_target_state.json").write_text(
            json.dumps({"sent_lines": {"old.csv": 1}})
        )
        import ack_delivery

        daemon.AckSession = lambda *a: ack_delivery.AckSession(*a, timeout=0, resend_after=0)
        client = FakeMqtt("ack")
        with (
            patch.object(PAHO, "Client", return_value=client),
            patch("time.sleep", side_effect=KeyboardInterrupt),
            redirect_stdout(io.StringIO()),
        ):
            daemon.main()
        assert client.records == [], "Legacy row was resent before Web migration"

    def test_unreadable_csv_does_not_return_success_with_zero_rows(self):
        web = load("probe_web", "child/web_server.py")
        web.SEND_LOG_DIR = str(self.root / "send_logs")
        Path(web.SEND_LOG_DIR).mkdir()
        csv = Path(web.SEND_LOG_DIR) / "unreadable.csv"
        csv.write_text(LINE + "\n")
        web.SEND_ACK_DB_PATH = str(self.root / "ack.db")
        web.SEND_TARGET_STATE_PATH = str(self.root / "state.json")
        web._send_device_id = lambda: "isolated-review"
        original_open = open

        def read_failure(path, *args, **kwargs):
            if Path(path) == csv:
                raise OSError("isolated synthetic CSV read error")
            return original_open(path, *args, **kwargs)

        with patch("builtins.open", side_effect=read_failure):
            sent, error = web._publish_lines(
                {"host": "mqtt.invalid", "port": 1883, "topic": "presence/record"}
            )
        assert error is not None, f"Unreadable CSV reported as ({sent}, {error})"


if __name__ == "__main__":
    unittest.main(verbosity=2)
