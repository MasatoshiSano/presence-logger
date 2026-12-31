from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from services.detector.src.people_config import PeopleConfig
from services.detector.src.people_counter import count_record, sample

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "child"))
from ack_delivery import DeliveryStore  # noqa: E402


TARGET = "mock-profile:" + "a" * 64

SETTINGS = {"table_name": "MOCK_COUNTS", "station": ["100", "200", "300"],
            "interval_seconds": 60, "roi": [.1, .2, .8, .9]}


@pytest.mark.parametrize("invalid", [
    {"table_name": ""}, {"table_name": "A;DROP TABLE B"}, {"station": ["1", "2", ""]},
    {"interval_seconds": 0}, {"interval_seconds": True}, {"roi": [.8, .2, .1, .9]},
    {"roi": [0, 0, float("nan"), 1]},
])
def test_invalid_settings_are_rejected(invalid):
    with pytest.raises(ValueError):
        PeopleConfig.from_dict(dict(SETTINGS, **invalid))


def test_samples_zero_and_multiple_people_and_persists_before_mqtt(tmp_path):
    cfg = PeopleConfig.from_dict(SETTINGS)
    path = tmp_path / "counts.db"
    store = DeliveryStore(path, "test:1883/presence/record")
    camera = Mock(); camera.read.return_value = object()
    detector = Mock(); detector.detect.side_effect = [SimpleNamespace(detections_count=0),
                                                      SimpleNamespace(detections_count=3)]
    assert sample(camera, detector, cfg, "test-people", store, proof=lambda _: "token", target=TARGET, wall=lambda: 100) == 0
    assert sample(camera, detector, cfg, "test-people", store, proof=lambda _: "token", target=TARGET, wall=lambda: 160) == 3
    # Reopening the queue restores exactly the two original captures.
    restarted = DeliveryStore(path, store.destination)
    pending = restarted.pending_records(now=300, resend_after=5)
    assert [row["t1_status"] for row in pending] == [0, 3]
    assert [row["mk_date"] for row in pending] == ["19700101090140", "19700101090240"]
    assert all(row["table_name"] == "MOCK_COUNTS" for row in pending)
    assert all(row["clock_token"] == "token" for row in pending)
    assert detector.detect.call_args.kwargs["roi"] == tuple(SETTINGS["roi"])
    restarted.mark_acked(pending[0]["event_id"], committed_at="committed")
    assert restarted.pending_records(now=301, resend_after=5) == pending[1:]


def test_invalid_capture_cannot_produce_false_zero(tmp_path):
    cfg = PeopleConfig.from_dict(SETTINGS)
    store = DeliveryStore(tmp_path / "counts.db", "test:1883/presence/record")
    camera = Mock(); camera.read.return_value = None
    detector = Mock()
    assert sample(camera, detector, cfg, "test-people", store, proof=lambda _: "token", target=TARGET) is None
    camera.read.return_value = object()
    assert sample(camera, detector, cfg, "test-people", store, proof=lambda _: None, target=TARGET) is None
    assert not detector.detect.called
    assert not store.pending_records(now=1000, resend_after=5)


def test_restart_same_second_keeps_first_record(tmp_path):
    cfg = PeopleConfig.from_dict(SETTINGS)
    store = DeliveryStore(tmp_path / "counts.db", "test:1883/presence/record")
    first = count_record(cfg, "test-people", 2, 100.0, "token", TARGET)
    second = count_record(cfg, "test-people", 3, 100.5, "new-token", TARGET)
    assert first["event_id"] == second["event_id"]
    assert store.enqueue(first)
    assert not store.enqueue(second)
    assert store.get(first["event_id"]).payload == first


def test_pending_scan_prioritizes_never_attempted_and_oldest_retry(tmp_path):
    cfg = PeopleConfig.from_dict(SETTINGS)
    store = DeliveryStore(tmp_path / "counts.db", "test:1883/presence/record")
    records = [count_record(cfg, "test-people", 2, second, "token", TARGET) for second in range(100, 200)]
    for record in records:
        store.enqueue(record)
    processed = set()
    now = 300
    # Even if an unavailable Oracle causes all deliveries to remain pending,
    # every observation must be attempted before cycling back to the oldest.
    for _ in range(5):
        due = store.pending_records(now=now, resend_after=5, limit=20)
        assert len(due) == 20
        for rec in due:
            assert rec["event_id"] not in processed
            processed.add(rec["event_id"])
            store.touch_pending(rec["event_id"], now)
        now += 10
    assert len(processed) == 100
    assert store.pending_records(now=now, resend_after=5, limit=1)[0] == records[0]


def test_stable_device_id_survives_hostname_change(tmp_path):
    from services.detector.src.people_counter import stable_device
    path = tmp_path / "device-id"
    device = stable_device(path, "first-parent")
    assert stable_device(path, "renamed-parent") == device
    assert device.startswith("first-parent-people-")
    assert stable_device(tmp_path / "another/device-id", "first-parent") != device


def test_single_profile_and_allowlist_required(tmp_path):
    import yaml
    from services.detector.src.people_config import verify_route
    path = tmp_path / "profiles.yaml"
    profile = {"oracle": {"table_name": "MOCK_DEFAULT", "record_tables": ["MOCK_COUNTS"]}}
    path.write_text(yaml.safe_dump({"profiles": {"a": profile}}))
    verify_route(path, "MOCK_COUNTS")
    with pytest.raises(ValueError):
        verify_route(path, "UNKNOWN")
    path.write_text(yaml.safe_dump({"profiles": {"a": profile, "b": profile}}))
    with pytest.raises(ValueError):
        verify_route(path, "MOCK_COUNTS")
