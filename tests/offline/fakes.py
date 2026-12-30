"""Only offline doubles; no sockets, Oracle, camera, or process execution."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

ROOT = Path(os.environ.get("PRESENCE_TEST_ROOT", Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "child"))


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class FakeMqtt:
    def __init__(self, mode="drop"):
        self.mode = mode
        self.calls = []
        self.records = []
        self.mid = 0
        self.on_connect = self.on_disconnect = self.on_subscribe = self.on_message = None
        self.ack_grants = [2, 2]

    def reconnect_delay_set(self, **kwargs):
        self.calls.append(("reconnect_delay_set", kwargs))

    def connect(self, *args, **kwargs):
        self.calls.append(("connect", args))

    def connect_async(self, *args, **kwargs):
        self.calls.append(("connect_async", args))

    def loop_start(self):
        self.calls.append(("loop_start",))
        if self.on_connect:
            self.on_connect(self, None, {}, 0)
        if self.on_subscribe and self.mid:
            self.on_subscribe(self, None, self.mid, self.ack_grants)

    def loop_stop(self):
        self.calls.append(("loop_stop",))

    def disconnect(self):
        self.calls.append(("disconnect",))
        if self.on_disconnect:
            self.on_disconnect(self, None, 0)

    def subscribe(self, topic, qos=2):
        self.mid += 1
        self.calls.append(("subscribe", topic, qos))
        return 0, self.mid

    def message_callback_add(self, topic, handler):
        self.calls.append(("message_callback_add", topic))

    def username_pw_set(self, *args):
        self.calls.append(("username_pw_set",))

    def will_set(self, *args, **kwargs):
        self.calls.append(("will_set",))

    def publish(self, topic, payload, qos=0, retain=False):
        self.calls.append(("publish", topic))
        if topic.startswith(("presence/status/", "presence/heartbeat/")):
            return SimpleNamespace(rc=0, wait_for_publish=lambda **kw: None)
        if topic.endswith("/ack") or topic.endswith("/nack"):
            return SimpleNamespace(rc=0)
        rec = json.loads(payload)
        self.records.append(rec)
        if self.on_message and self.mode != "drop":
            suffix = "/nack" if self.mode == "nack" else "/ack"
            data = {"event_id": rec["event_id"], "schema_version": 1}
            if suffix == "/ack":
                data.update(
                    mk_date_committed=rec["mk_date"], committed_at_iso="2026-12-28T09:00:00Z"
                )
            else:
                data.update(
                    reason="ORA-1: permanent record failure", failed_at_iso="2026-12-28T09:00:00Z"
                )
            self.on_message(
                self,
                None,
                SimpleNamespace(
                    topic=topic + suffix,
                    payload=json.dumps(data).encode(),
                    retain=False,
                ),
            )
        return SimpleNamespace(rc=0, wait_for_publish=lambda **kw: None, is_published=lambda: True)


def forbidden(*args, **kwargs):
    raise AssertionError("Real infrastructure is forbidden in offline tests")


def install_import_doubles():
    # Always replace optional drivers, including on a machine that has them.
    oracle = ModuleType("oracledb")
    oracle.Connection = object
    oracle.DatabaseError = type("DatabaseError", (Exception,), {})
    oracle.connect = oracle.init_oracle_client = forbidden
    sys.modules["oracledb"] = oracle
    paho = ModuleType("paho")
    mqtt = ModuleType("paho.mqtt")
    client = ModuleType("paho.mqtt.client")
    client.Client = forbidden
    client.MQTTv311 = 4
    client.MQTTMessageInfo = object
    client.CallbackAPIVersion = SimpleNamespace(VERSION1=1)
    paho.mqtt = mqtt
    mqtt.client = client
    sys.modules.update({"paho": paho, "paho.mqtt": mqtt, "paho.mqtt.client": client})
    return client


class FakeNetwork:
    cached_ssid = "factory"

    def get_current_ssid(self):
        return self.cached_ssid


class FakeOracle:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def execute_merge_for_profile(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


class FakeAcks:
    def __init__(self):
        self.acks = []
        self.nacks = []

    def publish_ack(self, topic, **kwargs):
        self.acks.append(kwargs)

    def publish_nack(self, topic, **kwargs):
        self.nacks.append(kwargs)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
