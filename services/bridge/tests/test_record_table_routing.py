from dataclasses import replace
from datetime import UTC, datetime
import json

from services.bridge.src.circuit_breaker import CircuitBreaker
from services.bridge.src.profile_resolver import ProfileResolver
from services.bridge.src.record import parse_record_payload
from services.bridge.src.record_inbox import RecordInboxEvent, RecordInboxRepository
from services.bridge.src.record_sender import RecordSender, RecordSenderDeps
from services.bridge.tests.test_record_sender import _FakeOracle, _FakeMqtt, _FakeNet, _Result
import pytest

NOW=datetime(2026,12,30,12,tzinfo=UTC)


def event(eid, table=None):
    data=dict(event_id=eid,mk_date="20261230210000",sta_no1="1",sta_no2="2",sta_no3="3",
              t1_status=3,device_id="child",schema_version=1,ack_mode="device")
    if table is not None:
        data["table_name"]=table
    return RecordInboxEvent(event_id=eid,mk_date=data["mk_date"],sta_no1="1",sta_no2="2",sta_no3="3",
        t1_status=3,device_id="child",raw_payload=json.dumps(data),status="received",
        received_at_iso=NOW.isoformat(),sent_at_iso=None,mk_date_committed=None,retry_count=0,
        next_retry_at_iso=None,last_error=None)


def setup(tmp_path):
    inbox=RecordInboxRepository(tmp_path/"record.db");inbox.init()
    oracle=_FakeOracle(_Result(None));mqtt=_FakeMqtt()
    profiles={"site":{"oracle":{"table_name":"BASE","record_tables":["ALT"],"client_mode":"jdbc"}}}
    deps=RecordSenderDeps(inbox,ProfileResolver(profiles=profiles,unknown_policy="hold"),
          CircuitBreaker(half_open_after_seconds=60,permanent_codes=set()),_FakeNet("site"),oracle,mqtt,
          "presence/record/ack","presence/record/nack",pin_destinations=True)
    return RecordSender(deps=deps),deps


def test_separate_allowed_destinations_and_same_event_conflict(tmp_path):
    sender,deps=setup(tmp_path)
    sender.receive(event("legacy"))
    sender.receive(event("alt","ALT"))
    sender.receive(event("denied","DENIED"))
    sender.run_once(now=NOW)
    assert [x["profile"]["oracle"]["table_name"] for x in deps.oracle.calls]==["BASE","ALT"]
    assert {x["event_id"] for x in deps.mqtt.acks}=={"legacy","alt"}
    assert deps.record_inbox.get("denied").status=="failed"
    assert deps.mqtt.nacks[0]["reason"]=="table_not_allowed"
    assert deps.record_inbox.get("legacy").target_profile!=deps.record_inbox.get("alt").target_profile
    sender.receive(event("alt","BASE"))
    assert len(deps.mqtt.acks)==2
    assert deps.record_inbox.get("alt").status=="sent"


@pytest.mark.parametrize("table",["A;DROP TABLE X","A B","a","A.B.C",["ALT"]])
def test_invalid_table_name(table):
    with pytest.raises(ValueError):
        parse_record_payload(event("invalid",table).raw_payload.encode())


def test_unassigned_explicit_table_never_falls_back(tmp_path):
    sender,deps=setup(tmp_path)
    row=event("unassigned","ALT")
    deps.record_inbox.insert_received(row)
    sender.run_once(now=NOW)
    assert deps.oracle.calls==[]
    assert deps.record_inbox.get("unassigned").status=="received"


def test_batch_never_mixes_tables_and_terminal_acks_survive_allowlist_change(tmp_path):
    from services.bridge.src.oracle_jdbc_client import BatchMergeResult
    from services.bridge.src.oracle_client import MergeResult
    sender,deps=setup(tmp_path)
    calls=[]
    class Oracle:
        def supports_batch(self, profile):
            return True
        def execute_batch_for_profile(self, *, profile, records):
            calls.append((profile["oracle"]["table_name"],[r.event_id for r in records]))
            return BatchMergeResult(True,tuple(MergeResult(1,None,None) for _ in records),phase="committed")
    deps.oracle=Oracle()
    sender.receive(event("a1","ALT"))
    sender.receive(replace(event("a2","ALT"),sta_no1="101"))
    sender.receive(event("base"))
    sender.receive(event("denied","BANNED"))
    sender.run_once(now=NOW)
    assert calls==[("BASE",["base"]),("ALT",["a1","a2"])]
    deps.resolver.get("site")["oracle"]["record_tables"]=["BANNED"]
    sender.receive(event("a1","ALT"))
    sender.receive(event("denied","BANNED"))
    assert deps.mqtt.acks[-1]["event_id"]=="a1"
    assert deps.mqtt.nacks[-1]["event_id"]=="denied"
    assert len(calls)==2


def test_producer_pin_never_writes_queued_record_to_changed_database(tmp_path):
    from services.bridge.src.record import target_key, table_profile
    sender, deps = setup(tmp_path)
    profile = deps.resolver.get("site")
    profile["oracle"]["host"] = "original-db"
    target = target_key("site", table_profile(profile, "ALT"))
    row = event("count", "ALT")
    data = json.loads(row.raw_payload)
    data["expected_target"] = target
    row.raw_payload = json.dumps(data)
    assert parse_record_payload(row.raw_payload.encode()).event_id == "count"
    profile["oracle"]["host"] = "changed-db"
    sender.receive(row)
    sender.run_once(now=NOW)
    assert deps.record_inbox.get("count") is None
    assert not deps.oracle.calls and not deps.mqtt.acks and not deps.mqtt.nacks
    profile["oracle"]["host"] = "original-db"
    sender.receive(row)
    sender.run_once(now=NOW)
    assert len(deps.oracle.calls) == 1
    assert deps.oracle.calls[0]["profile"]["oracle"]["host"] == "original-db"
    assert deps.mqtt.acks[-1]["event_id"] == "count"


def test_producer_pin_rejects_invalid_or_implicit_table():
    for table, pin in (("ALT", "bad"), (None, "site:" + "a"*64)):
        data=json.loads(event("count", table).raw_payload)
        data["expected_target"]=pin
        with pytest.raises(ValueError):
            parse_record_payload(json.dumps(data).encode())


def test_pinned_record_requires_distinct_topic():
    from services.bridge.src.record import record_topic_suffix
    data=json.loads(event('count','ALT').raw_payload)
    assert record_topic_suffix(json.dumps(data)) == '/table'
    data['expected_target']='site:' + 'a'*64
    assert record_topic_suffix(json.dumps(data)) == '/table/pinned'
