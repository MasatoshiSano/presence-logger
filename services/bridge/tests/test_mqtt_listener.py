import json
from unittest.mock import MagicMock, patch

import pytest

from services.bridge.src.mqtt_listener import (
    BridgeMqttClient,
    EventPayload,
    parse_event_payload,
)


def _msg(topic: str, payload: dict) -> MagicMock:
    m = MagicMock()
    m.topic = topic
    m.payload = json.dumps(payload).encode("utf-8")
    return m


def test_parse_event_payload_extracts_fields():
    p = {
        "event_id": "abc", "event": "ENTER", "event_time": "20260427120000",
        "event_time_iso": "2026-04-27T12:00:00+09:00",
        "monotonic_ns": 1, "wall_clock_synced": True,
        "device_id": "rpi-1", "score": 0.9, "schema_version": 1,
    }
    out = parse_event_payload(json.dumps(p).encode("utf-8"))
    assert isinstance(out, EventPayload)
    assert out.event_id == "abc"
    assert out.event_type == "ENTER"
    assert out.wall_clock_synced is True


def test_parse_event_payload_rejects_missing_required():
    p = {"event_id": "abc"}
    with pytest.raises(ValueError, match="event"):
        parse_event_payload(json.dumps(p).encode("utf-8"))


def test_parse_event_payload_rejects_invalid_json():
    with pytest.raises(ValueError, match="JSON"):
        parse_event_payload(b"not json")


def test_subscribe_event_invokes_callback_with_parsed_payload():
    received = []
    with patch("services.bridge.src.mqtt_listener.paho.Client") as paho_cls:
        client = paho_cls.return_value
        c = BridgeMqttClient(client_id="bridge-test")
        c.connect_and_loop(host="m", port=1883)
        c.subscribe_event("presence/event", lambda payload, raw: received.append((payload, raw)))
        on_message = client.message_callback_add.call_args.args[1]
        good = {
            "event_id": "abc", "event": "ENTER", "event_time": "20260427120000",
            "event_time_iso": "2026-04-27T12:00:00+09:00",
            "monotonic_ns": 1, "wall_clock_synced": True, "device_id": "x",
            "score": 0.9, "schema_version": 1,
        }
        on_message(client, None, _msg("presence/event", good))
    assert len(received) == 1
    assert received[0][0].event_id == "abc"


def test_subscribe_event_logs_and_drops_malformed_messages():
    with patch("services.bridge.src.mqtt_listener.paho.Client") as paho_cls:
        client = paho_cls.return_value
        called = []
        c = BridgeMqttClient(client_id="bridge-test")
        c.connect_and_loop(host="m", port=1883)
        c.subscribe_event("presence/event", lambda *a: called.append(a))
        on_message = client.message_callback_add.call_args.args[1]
        bad_msg = MagicMock()
        bad_msg.topic = "presence/event"
        bad_msg.payload = b"not json"
        on_message(client, None, bad_msg)
    assert called == []  # malformed messages are dropped, not delivered to handler


def test_resubscribes_all_topics_on_reconnect():
    # A broker restart triggers paho's on_connect again; the client must resend
    # every SUBSCRIBE (paho does not do this automatically), otherwise the bridge
    # silently stops receiving events/records until the process restarts.
    with patch("services.bridge.src.mqtt_listener.paho.Client") as paho_cls:
        client = paho_cls.return_value
        c = BridgeMqttClient(client_id="bridge-test")
        c.connect_and_loop(host="m", port=1883)
        c.subscribe_event("presence/event", lambda *a: None)
        c.subscribe_text("presence/record", lambda *a: None)

        client.subscribe.reset_mock()
        # simulate paho invoking the registered on_connect after a reconnect
        client.on_connect(client, None, {}, 0)

        resubscribed = {call.args[0] for call in client.subscribe.call_args_list}
        assert resubscribed == {"presence/event", "presence/record"}


def test_on_connect_failure_does_not_subscribe():
    with patch("services.bridge.src.mqtt_listener.paho.Client") as paho_cls:
        client = paho_cls.return_value
        c = BridgeMqttClient(client_id="bridge-test")
        c.connect_and_loop(host="m", port=1883)
        c.subscribe_event("presence/event", lambda *a: None)

        client.subscribe.reset_mock()
        client.on_connect(client, None, {}, 1)  # rc != 0 → connection refused
        client.subscribe.assert_not_called()


def test_publish_ack_serializes_payload_with_qos2():
    with patch("services.bridge.src.mqtt_listener.paho.Client") as paho_cls:
        client = paho_cls.return_value
        c = BridgeMqttClient(client_id="bridge-test")
        c.connect_and_loop(host="m", port=1883)
        c.publish_ack(
            "presence/event/ack",
            event_id="abc",
            mk_date_committed="20260427120000",
            committed_at_iso="2026-04-27T12:00:00.123+09:00",
        )
        client.publish.assert_called_once()
        args, kwargs = client.publish.call_args
        body = json.loads(args[1])
        assert body == {
            "event_id": "abc", "mk_date_committed": "20260427120000",
            "committed_at_iso": "2026-04-27T12:00:00.123+09:00",
            "schema_version": 1,
        }
        assert kwargs.get("qos") == 2


def test_publish_nack_serializes_payload_with_qos2():
    # Permanent-failure notification is a distinct wire message from the
    # success ACK above — separate method, separate schema — so a child that
    # doesn't understand it yet can simply not subscribe to it.
    with patch("services.bridge.src.mqtt_listener.paho.Client") as paho_cls:
        client = paho_cls.return_value
        c = BridgeMqttClient(client_id="bridge-test")
        c.connect_and_loop(host="m", port=1883)
        c.publish_nack(
            "presence/record/nack",
            event_id="abc",
            reason="ORA-00001: unique constraint violated",
            failed_at_iso="2026-09-24T12:00:00.123+09:00",
        )
        client.publish.assert_called_once()
        args, kwargs = client.publish.call_args
        body = json.loads(args[1])
        assert body == {
            "event_id": "abc",
            "reason": "ORA-00001: unique constraint violated",
            "failed_at_iso": "2026-09-24T12:00:00.123+09:00",
            "schema_version": 1,
        }
        assert kwargs.get("qos") == 2


@pytest.mark.parametrize("raw", [b"null", b"123", b"[]", b'"text"'])
def test_event_json_non_object_rejected(raw):
    with pytest.raises(ValueError, match="object"):
        parse_event_payload(raw)


@pytest.mark.parametrize(("field", "value"), [
    ("event", "OPEN"), ("monotonic_ns", 2**64), ("monotonic_ns", -1),
    ("event_id", []), ("device_id", {}), ("wall_clock_synced", "false"),
    ("score", []), ("event_time", {}),
])
def test_event_invalid_field_rejected(field, value):
    payload = {"event_id": "safe", "event": "ENTER", "monotonic_ns": 1,
               "wall_clock_synced": True, "device_id": "mock", "schema_version": 1}
    payload[field] = value
    with pytest.raises(ValueError, match=f"{field}|invalid numeric"):
        parse_event_payload(json.dumps(payload).encode())
