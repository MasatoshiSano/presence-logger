from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from services.bridge.src.circuit_breaker import CircuitBreaker
from services.bridge.src.profile_resolver import ProfileResolver
from services.bridge.src.record_inbox import RecordInboxEvent, RecordInboxRepository
from services.bridge.src.record_sender import RecordSender, RecordSenderDeps

NOW = datetime(2026, 6, 10, 18, 0, 0, tzinfo=UTC)
PROFILE = {"oracle": {"client_mode": "jdbc"}}


@dataclass
class _Result:
    ora_code: int | None
    rows_affected: int = 1
    error_message: str | None = None


class _FakeOracle:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def execute_merge_for_profile(self, **kw):
        self.calls.append(kw)
        return self.result


class _FakeNet:
    def __init__(self, ssid):
        self.cached_ssid = ssid


class _FakeMqtt:
    def __init__(self):
        self.acks = []
        self.nacks = []

    def publish_ack(self, topic, **kw):
        self.acks.append(kw)

    def publish_nack(self, topic, **kw):
        self.nacks.append(kw)


def _seed(tmp_path, **kw):
    r = RecordInboxRepository(tmp_path / "rec.db")
    r.init()
    r.insert_received(RecordInboxEvent(
        event_id="r1", mk_date="20260610173000", sta_no1="100", sta_no2="200",
        sta_no3="300", t1_status=3, device_id="child-01", raw_payload="{}",
        status="received", received_at_iso="2026-06-10T17:30:00+00:00",
        sent_at_iso=None, mk_date_committed=None, retry_count=0,
        next_retry_at_iso=None, last_error=None,
    ))
    return r


def _deps(tmp_path, *, ssid, oracle, mqtt, unretryable_ora_codes=frozenset(),
          topic_nack="presence/record/nack"):
    return RecordSenderDeps(
        record_inbox=_seed(tmp_path),
        resolver=ProfileResolver(profiles={"HIME-H-REAP": PROFILE}, unknown_policy="drop"),
        breaker=CircuitBreaker(half_open_after_seconds=60, permanent_codes=set()),
        network=_FakeNet(ssid),
        oracle=oracle,
        mqtt=mqtt,
        topic_ack="presence/record/ack",
        topic_nack=topic_nack,
        unretryable_ora_codes=frozenset(unretryable_ora_codes),
    )


def test_success_merges_with_record_values_and_acks(tmp_path):
    oracle = _FakeOracle(_Result(ora_code=None))
    mqtt = _FakeMqtt()
    d = _deps(tmp_path, ssid="HIME-H-REAP", oracle=oracle, mqtt=mqtt)
    RecordSender(deps=d).run_once(now=NOW)
    # merged with the RECORD's own values (not profile station / ENTER-EXIT)
    assert oracle.calls[0]["sta_no1"] == "100"
    assert oracle.calls[0]["t1_status"] == 3
    assert oracle.calls[0]["mk_date"] == "20260610173000"
    # marked sent -> no longer due
    assert list(d.record_inbox.iter_received_due(now_iso=NOW.isoformat())) == []
    assert mqtt.acks[0]["event_id"] == "r1"


def test_failure_defers_and_no_ack(tmp_path):
    oracle = _FakeOracle(_Result(ora_code=12541, error_message="no listener"))
    mqtt = _FakeMqtt()
    d = _deps(tmp_path, ssid="HIME-H-REAP", oracle=oracle, mqtt=mqtt)
    RecordSender(deps=d).run_once(now=NOW)
    assert mqtt.acks == []
    # still received but deferred to a future retry time
    assert list(d.record_inbox.iter_received_due(now_iso=NOW.isoformat())) == []


def test_skips_when_not_on_known_ssid(tmp_path):
    oracle = _FakeOracle(_Result(ora_code=None))
    d = _deps(tmp_path, ssid="UFI_103134", oracle=oracle, mqtt=_FakeMqtt())
    RecordSender(deps=d).run_once(now=NOW)
    assert oracle.calls == []  # never attempted off-profile
    assert d.record_inbox.count() == 1


def test_unretryable_ora_code_gives_up_row_without_opening_breaker(tmp_path):
    # ORA-00001: 主キー重複。再送しても解消しないので、この行だけ諦める。
    oracle = _FakeOracle(_Result(ora_code=1, error_message="unique constraint violated"))
    mqtt = _FakeMqtt()
    d = _deps(tmp_path, ssid="HIME-H-REAP", oracle=oracle, mqtt=mqtt,
               unretryable_ora_codes={1})
    RecordSender(deps=d).run_once(now=NOW)
    assert mqtt.acks == []
    # 二度と送信対象にならない(無限リトライしない)
    assert list(d.record_inbox.iter_received_due(now_iso=NOW.isoformat())) == []
    # プロファイル全体のサーキットは開かない(他の正常な行を止めない)
    assert d.breaker.state_for("HIME-H-REAP", now=NOW) == "closed"


def test_non_unretryable_ora_code_still_retries_normally(tmp_path):
    # unretryable_ora_codes に無いORA番号は、従来通り update_retry で後で再試行。
    oracle = _FakeOracle(_Result(ora_code=12514, error_message="no listener"))
    d = _deps(tmp_path, ssid="HIME-H-REAP", oracle=oracle, mqtt=_FakeMqtt(),
               unretryable_ora_codes={1})
    RecordSender(deps=d).run_once(now=NOW)
    assert d.record_inbox.count() == 1
    row = next(iter(d.record_inbox.iter_received_due(now_iso="2099-01-01T00:00:00+00:00")))
    assert row.status == "received"
    assert row.retry_count == 1


def test_unknown_database_error_never_marks_sent_or_acks(tmp_path):
    mqtt = _FakeMqtt()
    d = _deps(tmp_path, ssid="HIME-H-REAP", mqtt=mqtt,
              oracle=_FakeOracle(_Result(ora_code=None, error_message="unknown DB error")))
    RecordSender(deps=d).run_once(now=NOW)
    assert mqtt.acks == []
    row = next(d.record_inbox.iter_received_due(now_iso="2099-01-01"))
    assert row.retry_count == 1


def test_committed_duplicate_reacks_only_matching_content(tmp_path):
    from dataclasses import replace

    mqtt = _FakeMqtt()
    d = _deps(tmp_path, ssid="HIME-H-REAP", mqtt=mqtt,
              oracle=_FakeOracle(_Result(ora_code=None)))
    incoming = next(d.record_inbox.iter_received_due(now_iso=NOW.isoformat()))
    sender = RecordSender(deps=d)
    sender.receive(incoming)
    assert mqtt.acks == []
    sender.run_once(now=NOW)
    mqtt.acks.clear()
    sender.receive(incoming)
    assert len(mqtt.acks) == 1
    mqtt.acks.clear()
    sender.receive(replace(incoming, t1_status=99))
    assert mqtt.acks == []
    d.record_inbox.delete_sent(keep_newest=0)
    sender.receive(incoming)
    assert mqtt.acks == []
    sender.run_once(now=NOW)
    assert len(mqtt.acks) == 1
    assert len(d.oracle.calls) == 2


def test_failed_duplicate_is_not_acked(tmp_path):
    mqtt = _FakeMqtt()
    d = _deps(tmp_path, ssid="HIME-H-REAP", mqtt=mqtt,
              oracle=_FakeOracle(_Result(ora_code=1)), unretryable_ora_codes={1})
    incoming = next(d.record_inbox.iter_received_due(now_iso=NOW.isoformat()))
    sender = RecordSender(deps=d)
    sender.run_once(now=NOW)
    sender.receive(incoming)
    assert mqtt.acks == []


def test_unretryable_ora_code_nacks_the_row_not_acks_it(tmp_path):
    # This is the second-stage fix: a permanent failure must not leave the
    # child waiting forever for an ACK that will never come. It gets a
    # distinct nack instead, and mqtt.acks (which existing tests above pin to
    # success-only) must stay untouched.
    oracle = _FakeOracle(_Result(ora_code=1, error_message="unique constraint violated"))
    mqtt = _FakeMqtt()
    d = _deps(tmp_path, ssid="HIME-H-REAP", oracle=oracle, mqtt=mqtt,
              unretryable_ora_codes={1})
    RecordSender(deps=d).run_once(now=NOW)
    assert mqtt.acks == []
    assert len(mqtt.nacks) == 1
    assert mqtt.nacks[0]["event_id"] == "r1"
    assert "ORA-1" in mqtt.nacks[0]["reason"]


def test_no_topic_nack_configured_skips_publish_but_still_gives_up(tmp_path):
    # Backward/forward compat: an operator who hasn't set record.topic_nack
    # yet (or a deliberately-disabled deployment) must not crash — the row
    # still gets marked failed, it just doesn't notify anyone over MQTT.
    oracle = _FakeOracle(_Result(ora_code=1, error_message="unique constraint violated"))
    mqtt = _FakeMqtt()
    d = _deps(tmp_path, ssid="HIME-H-REAP", oracle=oracle, mqtt=mqtt,
              unretryable_ora_codes={1}, topic_nack=None)
    RecordSender(deps=d).run_once(now=NOW)
    assert mqtt.acks == []
    assert mqtt.nacks == []
    assert list(d.record_inbox.iter_received_due(now_iso=NOW.isoformat())) == []


def test_success_never_nacks(tmp_path):
    oracle = _FakeOracle(_Result(ora_code=None))
    mqtt = _FakeMqtt()
    d = _deps(tmp_path, ssid="HIME-H-REAP", oracle=oracle, mqtt=mqtt)
    RecordSender(deps=d).run_once(now=NOW)
    assert mqtt.nacks == []


def test_failed_duplicate_resend_republishes_nack(tmp_path):
    # The 897 already-failed rows in production were marked failed before this
    # feature existed, so no nack was ever sent for them. The only way to
    # reach those children is when they resend (per ack_delivery's
    # resend_after) and the bridge sees a duplicate of an already-failed row.
    oracle = _FakeOracle(_Result(ora_code=1, error_message="unique constraint violated"))
    mqtt = _FakeMqtt()
    d = _deps(tmp_path, ssid="HIME-H-REAP", oracle=oracle, mqtt=mqtt,
              unretryable_ora_codes={1})
    incoming = next(d.record_inbox.iter_received_due(now_iso=NOW.isoformat()))
    sender = RecordSender(deps=d)
    sender.run_once(now=NOW)  # marks failed, publishes first nack
    mqtt.nacks.clear()
    sender.receive(incoming)  # child resends the same content
    assert mqtt.acks == []
    assert len(mqtt.nacks) == 1
    assert mqtt.nacks[0]["event_id"] == "r1"


def test_failed_duplicate_content_mismatch_does_not_renack(tmp_path):
    from dataclasses import replace

    oracle = _FakeOracle(_Result(ora_code=1, error_message="unique constraint violated"))
    mqtt = _FakeMqtt()
    d = _deps(tmp_path, ssid="HIME-H-REAP", oracle=oracle, mqtt=mqtt,
              unretryable_ora_codes={1})
    incoming = next(d.record_inbox.iter_received_due(now_iso=NOW.isoformat()))
    sender = RecordSender(deps=d)
    sender.run_once(now=NOW)
    mqtt.nacks.clear()
    sender.receive(replace(incoming, t1_status=99))
    assert mqtt.nacks == []


# --- sidecar success body: `error_message=` is EMPTY, not absent ----------
def _jdbc_result(body):
    from unittest.mock import patch

    from services.bridge.src.oracle_jdbc_client import execute_merge_via_jdbc
    from services.bridge.tests.test_oracle_jdbc_client import _FakeResponse

    with patch("services.bridge.src.oracle_jdbc_client.urllib.request.urlopen",
               return_value=_FakeResponse(body)):
        return execute_merge_via_jdbc(
            {"host": "h", "port": 1521, "service_name": "s", "user": "u", "password": "p"},
            proxy_url="http://oracle-jdbc:8086", table_name="T", mk_date="20260610173000",
            sta_no1="1", sta_no2="2", sta_no3="3", t1_status=3,
        )


@pytest.mark.parametrize("rows", [1, 0])  # 0 = MERGE matched an existing row
def test_sidecar_success_body_marks_sent_and_acks(tmp_path, rows):
    result = _jdbc_result(f"rows_affected={rows}\nora_code=\nerror_message=\n")
    mqtt = _FakeMqtt()
    d = _deps(tmp_path, ssid="HIME-H-REAP", oracle=_FakeOracle(result), mqtt=mqtt)
    RecordSender(deps=d).run_once(now=NOW)
    assert list(d.record_inbox.iter_received_due(now_iso="2099-01-01")) == []
    assert [a["event_id"] for a in mqtt.acks] == ["r1"]
    assert mqtt.nacks == []


def test_whitespace_only_error_message_is_success(tmp_path):
    mqtt = _FakeMqtt()
    d = _deps(tmp_path, ssid="HIME-H-REAP", mqtt=mqtt,
              oracle=_FakeOracle(_Result(ora_code=None, error_message="  ")))
    RecordSender(deps=d).run_once(now=NOW)
    assert [a["event_id"] for a in mqtt.acks] == ["r1"]
