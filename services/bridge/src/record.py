"""Parser for child-Pi "record" messages (presence/record).

Unlike presence events (ENTER/EXIT), a record carries a fully-formed Oracle row:
the timestamp, all three station numbers and the T1_STATUS come from the child's
CSV line, e.g.  20260610173000,100,200,300,3
The bridge writes these values straight to Oracle (no ENTER/EXIT merge, no
profile station lookup). Wire format is JSON; one message per CSV row.
"""
import json
import hashlib
import re
from dataclasses import dataclass

REQUIRED_RECORD_KEYS = (
    "event_id", "mk_date", "sta_no1", "sta_no2", "sta_no3", "t1_status",
    "schema_version",
)

_MK_DATE_RE = re.compile(r"^\d{14}$")  # YYYYMMDDhhmmss


PINNED_TABLE_SUFFIX = "/table/pinned"

TABLE_NAME = re.compile(r"[A-Z][A-Z0-9_$#]{0,63}\Z")


def requested_table(raw: str | bytes) -> str | None:
    value = json.loads(raw).get("table_name")
    if value is None:
        return None
    if not isinstance(value, str) or not TABLE_NAME.fullmatch(value):
        raise ValueError("invalid table_name")
    return value


def expected_record_target(raw: str | bytes) -> str | None:
    """Optional producer-side pin, allowing a queued record to refuse a changed Oracle destination."""
    value = json.loads(raw).get("expected_target")
    if value is None:
        return None
    if (not isinstance(value, str) or len(value) > 512 or
            not re.fullmatch(r".+:[0-9a-f]{64}", value)):
        raise ValueError("invalid expected_target")
    return value


def record_topic_suffix(raw: str | bytes) -> str:
    if expected_record_target(raw) is not None:
        return PINNED_TABLE_SUFFIX
    return "/table" if requested_table(raw) is not None else ""


def record_tables(profile: dict) -> list[str]:
    oracle = profile["oracle"]
    return list(dict.fromkeys([oracle.get("table_name"), *oracle.get("record_tables", [])]))


def table_profile(profile: dict, table: str) -> dict:
    if table not in record_tables(profile):
        raise ValueError("table_not_allowed")
    return dict(profile, oracle=dict(profile["oracle"], table_name=table))


def target_key(name: str, profile: dict) -> str:
    oracle = profile["oracle"]
    endpoint = {key: oracle.get(key) for key in ("client_mode", "auth_mode", "host", "port",
                                                "service_name", "dsn", "table_name", "user")}
    digest = hashlib.sha256(json.dumps(endpoint, sort_keys=True).encode()).hexdigest()
    return f"{name}:{digest}"


@dataclass(frozen=True)
class RecordPayload:
    event_id: str
    mk_date: str
    sta_no1: str
    sta_no2: str
    sta_no3: str
    t1_status: int
    device_id: str | None
    schema_version: int


def parse_record_payload(raw: bytes) -> RecordPayload:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"invalid JSON payload: {e}") from e
    if not isinstance(data, dict):
        raise ValueError("JSON payload must be an object")
    requested_table(raw)
    if expected_record_target(raw) is not None and requested_table(raw) is None:
        raise ValueError("expected_target requires table_name")
    missing = [k for k in REQUIRED_RECORD_KEYS if k not in data]
    if missing:
        raise ValueError(f"payload missing required keys: {missing}")
    if data.get("ack_mode") == "device":
        device = data.get("device_id")
        if not isinstance(device, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", device):
            raise ValueError("invalid target device for ACK")
    mk_date = str(data["mk_date"])
    if not _MK_DATE_RE.match(mk_date):
        raise ValueError(f"mk_date must be YYYYMMDDhhmmss (14 digits), got {mk_date!r}")
    try:
        t1_status = int(data["t1_status"])
        schema_version = int(data["schema_version"])
    except (TypeError, ValueError, OverflowError) as e:
        raise ValueError(f"t1_status/schema_version must be int: {e}") from e
    if not -(2**31) <= t1_status <= 2**31 - 1:
        raise ValueError("t1_status outside Oracle JDBC integer range")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", str(data["event_id"])):
        raise ValueError("invalid event_id")
    for key in ("sta_no1", "sta_no2", "sta_no3"):
        if not isinstance(data[key], str | int) or len(str(data[key]).encode()) > 128:
            raise ValueError(f"invalid or oversized station field: {key}")
    return RecordPayload(
        event_id=str(data["event_id"]),
        mk_date=mk_date,
        sta_no1=str(data["sta_no1"]),
        sta_no2=str(data["sta_no2"]),
        sta_no3=str(data["sta_no3"]),
        t1_status=t1_status,
        device_id=(str(data["device_id"]) if data.get("device_id") is not None else None),
        schema_version=schema_version,
    )
