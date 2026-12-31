"""子側の Oracle ACK/NACK 完了契約。設計: docs/2026-09-23-child-oracle-ack-design.md,
docs/2026-09-25-child-nack-design.md

MQTT publish の成功(QoS2 PUBCOMP)は Oracle への到達を意味しない。ブリッジが
Oracle commit後に presence/record/ack へ流す ACK を受け取って初めて配送完了
とする。ブリッジが恒久失敗と判定した行は presence/record/nack へ流し、二度と
再送してはならない。DeliveryStore は宛先(host:port/topic)＋event_idで状態を
永続管理し、再起動後もCSVとつき合わせて再開できるようにする。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

RESEND_AFTER_SECONDS = 600.0
ACK_WAIT_SECONDS = 5.0
SUBACK_FAILURE = 0x80


def read_history(path: Path) -> dict:
    """Missing history is new data; unreadable/malformed history must stop sending."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("invalid delivery history")
    for key in ("sent_lines", "reset_excluded"):
        if not isinstance(data.get(key, {}), dict):
            raise ValueError(f"invalid {key}")
    for value in data.get("sent_lines", {}).values():
        if type(value) is not int or value < 0:
            raise ValueError("invalid legacy cursor")
    return data


def reset_excluded_count(history: dict, name: str, lines: list[str]) -> int:
    """An explicit reset excludes only the unchanged prefix; it never proves commit."""
    marker = history.get("reset_excluded", {}).get(name)
    if marker is None:
        return 0
    if not isinstance(marker, dict):
        raise ValueError("invalid reset marker")
    count = marker.get("lines")
    if type(count) is not int or count < 0:
        raise ValueError("invalid reset line count")
    digest = hashlib.sha256(("\n".join(lines[:count]) + "\n").encode()).hexdigest()
    return count if count <= len(lines) and marker.get("sha256") == digest else 0


def migrate_csv_history(path: Path, store, parse_fn, history: dict) -> int:
    """Both senders call this before publishing any CSV, regardless of startup order."""
    lines = path.read_text(encoding="utf-8").split("\n")[:-1]
    excluded = reset_excluded_count(history, path.name, lines)
    legacy = history.get("sent_lines", {}).get(path.name, 0)
    for index, line in enumerate(lines):
        if excluded <= index < legacy and (rec := parse_fn(line)) is not None:
            store.mark_legacy(rec)
    return excluded


def _schema_sql(table_name: str) -> str:
    return f"""
CREATE TABLE IF NOT EXISTS {table_name} (
  destination      TEXT NOT NULL,
  event_id         TEXT NOT NULL,
  mk_date          TEXT NOT NULL,
  payload          TEXT NOT NULL,
  status           TEXT NOT NULL
                   CHECK(status IN ('pending','acked','legacy_unverified','nacked')),
  last_attempt_at  REAL,
  acked_at         TEXT,
  nack_reason      TEXT,
  nacked_at        TEXT,
  PRIMARY KEY (destination, event_id)
);
"""


SCHEMA = _schema_sql("delivery")
PRAGMAS = ["PRAGMA journal_mode = WAL", "PRAGMA synchronous = FULL"]


class SendOutcome(str, Enum):
    ACKED = "acked"
    NACKED = "nacked"
    PENDING = "pending"


@dataclass
class DeliveryRow:
    event_id: str
    mk_date: str
    payload: dict
    status: str
    last_attempt_at: float | None
    acked_at: str | None
    nack_reason: str | None = None
    nacked_at: str | None = None


class DeliveryStore:
    """SQLite台帳。宛先(host:port/topic)ごとに event_id の配送状態を持つ。

    宛先が変わったら別の台帳として扱う(ACKを流用しない) — 同じdbファイルでも
    destinationが違えば見えない。
    """

    def __init__(self, path: Path | str, destination: str, *, init_timeout: float = 5.0):
        self.path = str(path)
        self.destination = destination
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        if init_timeout < 0:
            raise ValueError("init_timeout must be nonnegative")
        deadline = time.monotonic() + init_timeout
        while True:
            try:
                with self._conn(timeout=min(0.1, max(0.0, deadline - time.monotonic()))) as c:
                    for pragma in PRAGMAS:
                        c.execute(pragma)
                    # Serialize schema inspection AND migration. A second opener
                    # must inspect the committed schema after acquiring this lock.
                    c.execute("BEGIN IMMEDIATE")
                    self._ensure_schema(c)
                    c.execute("CREATE INDEX IF NOT EXISTS delivery_pending_due ON delivery "
                              "(destination,last_attempt_at,mk_date,event_id) WHERE status='pending'")
                    c.execute("COMMIT")
                break
            except sqlite3.OperationalError as exc:
                code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
                remaining = deadline - time.monotonic()
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or remaining <= 0:
                    raise
                # Closing the failed connection rolls back any incomplete DDL.
                # Only lock contention is retryable; permission/corruption/SQL
                # failures remain real errors, never an empty successful store.
                time.sleep(min(0.05, remaining))

    def _ensure_schema(self, c: sqlite3.Connection) -> None:
        row = c.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='delivery'"
        ).fetchone()
        if row is None:
            c.execute(SCHEMA)
            return
        if "'nacked'" in row["sql"]:
            return
        self._migrate(c)

    def _migrate(self, c: sqlite3.Connection) -> None:
        # Called only inside the initialization transaction. Do not use
        # executescript(), which implicitly commits and would release the lock.
        c.execute(_schema_sql("delivery_new"))
        c.execute(
            """
            INSERT INTO delivery_new
              (destination, event_id, mk_date, payload, status,
               last_attempt_at, acked_at)
            SELECT destination, event_id, mk_date, payload, status,
                   last_attempt_at, acked_at
            FROM delivery
            """
        )
        c.execute("DROP TABLE delivery")
        c.execute("ALTER TABLE delivery_new RENAME TO delivery")

    @contextmanager
    def _conn(self, *, timeout: float = 5.0) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=timeout)
        conn.execute("PRAGMA synchronous = FULL")
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def get(self, event_id: str) -> DeliveryRow | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM delivery WHERE destination=? AND event_id=?",
                (self.destination, event_id),
            ).fetchone()
        if row is None:
            return None
        return DeliveryRow(
            event_id=row["event_id"],
            mk_date=row["mk_date"],
            payload=json.loads(row["payload"]),
            status=row["status"],
            last_attempt_at=row["last_attempt_at"],
            acked_at=row["acked_at"],
            nack_reason=row["nack_reason"],
            nacked_at=row["nacked_at"],
        )

    def status(self, rec: dict) -> str | None:
        row = self.get(rec["event_id"])
        return row.status if row else None

    def save_pending(self, rec: dict, now: float) -> None:
        with self._conn() as c:
            c.execute(
                """
                INSERT INTO delivery
                  (destination, event_id, mk_date, payload, status, last_attempt_at, acked_at)
                VALUES (?, ?, ?, ?, 'pending', ?, NULL)
                ON CONFLICT(destination, event_id)
                  DO UPDATE SET last_attempt_at=excluded.last_attempt_at
                """,
                (self.destination, rec["event_id"], rec["mk_date"], json.dumps(rec), now),
            )

    def enqueue(self, rec: dict) -> bool:
        """Persist a newly captured record before MQTT is available. First capture wins."""
        with self._conn() as c:
            result = c.execute(
                "INSERT INTO delivery (destination,event_id,mk_date,payload,status) "
                "VALUES (?,?,?,?,'pending') ON CONFLICT(destination,event_id) DO NOTHING",
                (self.destination, rec["event_id"], rec["mk_date"], json.dumps(rec)),
            )
            return result.rowcount == 1

    def pending_records(self, *, now: float, resend_after: float, limit: int = 20) -> list[dict]:
        """Read due records without changing their original payload or attempt state."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT payload FROM delivery WHERE destination=? AND status='pending' "
                "AND (last_attempt_at IS NULL OR last_attempt_at<=?) "
                "ORDER BY last_attempt_at,mk_date,event_id LIMIT ?",
                (self.destination, now - resend_after, limit),
            ).fetchall()
        return [json.loads(row["payload"]) for row in rows]

    def touch_pending(self, event_id: str, now: float) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE delivery SET last_attempt_at=? WHERE destination=? AND event_id=?",
                (now, self.destination, event_id),
            )

    def mark_acked(self, event_id: str, *, committed_at: str | None) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE delivery SET status='acked', acked_at=? "
                "WHERE destination=? AND event_id=? AND status='pending'",
                (committed_at, self.destination, event_id),
            )

    def mark_legacy(self, rec: dict) -> None:
        with self._conn() as c:
            c.execute(
                """
                INSERT INTO delivery
                  (destination, event_id, mk_date, payload, status, last_attempt_at, acked_at)
                VALUES (?, ?, ?, ?, 'legacy_unverified', NULL, NULL)
                ON CONFLICT(destination, event_id) DO NOTHING
                """,
                (self.destination, rec["event_id"], rec["mk_date"], json.dumps(rec)),
            )

    def mark_nacked(self, event_id: str, *, reason: str, failed_at: str | None) -> bool:
        """pending の行だけを nacked にする(acked/legacy を上書きしない)。

        更新できたら True。行が無い/既に pending でなければ False。
        """
        with self._conn() as c:
            cur = c.execute(
                """
                UPDATE delivery SET status='nacked', nack_reason=?, nacked_at=?
                WHERE destination=? AND event_id=? AND status='pending'
                """,
                (reason, failed_at, self.destination, event_id),
            )
            return cur.rowcount == 1

    def retry_legacy(self, event_id: str) -> bool:
        """Explicit operator decision after reconciliation; never invoked automatically."""
        with self._conn() as c:
            cur = c.execute(
                "UPDATE delivery SET status='pending', last_attempt_at=NULL "
                "WHERE destination=? AND event_id=? AND status='legacy_unverified'",
                (self.destination, event_id),
            )
            return cur.rowcount == 1


class AckSession:
    """QoS2で presence/record を publish し、<topic>/ack と <topic>/nack を待つ。

    SUBACKが来るまでは publish しない。切断→再接続時は再購読し、新しいSUBACK
    が来るまでまた止まる。retained ACK/NACKは無視する。ack側のSUBACKが拒否
    (0x80)されたら送信自体を止める。nack側のみ拒否された場合は、nackを読め
    ないまま現行(nack対応前)と同じ動作にフォールバックする。
    """

    def __init__(self, client: Any, base_topic: str, store: DeliveryStore,
                 timeout: float = ACK_WAIT_SECONDS, resend_after: float = RESEND_AFTER_SECONDS,
                 target_device: str | None = None):
        self._client = client
        self._base_topic = base_topic
        self._target_device = target_device
        if target_device is not None and not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", target_device):
            raise ValueError("invalid targeted ACK device")
        suffix = "/" + target_device if target_device is not None else ""
        self._ack_topic = base_topic + "/ack" + suffix
        self._nack_topic = base_topic + "/nack" + suffix
        self._store = store
        self._timeout = timeout
        self._resend_after = resend_after
        self._subscribed = False
        self._nack_enabled = False
        self._expected_mid: int | None = None
        client.on_connect = self._on_connect
        client.on_subscribe = self._on_subscribe
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message

    def _on_connect(self, client, userdata, flags, rc) -> None:
        self._subscribed = False
        self._nack_enabled = False
        self._expected_mid = None
        if rc != 0:
            return
        _rc, mid = self._client.subscribe([(self._ack_topic, 2), (self._nack_topic, 2)])
        if _rc == 0:
            self._expected_mid = mid

    def _on_subscribe(self, client, userdata, mid, granted_qos) -> None:
        if self._expected_mid is None or mid != self._expected_mid:
            return
        granted = list(granted_qos)
        ack_ok = len(granted) >= 1 and granted[0] in (0, 1, 2)
        self._nack_enabled = len(granted) >= 2 and granted[1] in (0, 1, 2)
        self._subscribed = ack_ok

    def _on_disconnect(self, client, userdata, rc) -> None:
        self._subscribed = False
        self._nack_enabled = False
        self._expected_mid = None

    def wait_ready(self, timeout: float = 5.0) -> bool:
        """Wait for ACK subscription before a short-lived Web send pass."""
        deadline = time.monotonic() + timeout
        while not self._subscribed:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(0.01, remaining))
        return True

    def _on_message(self, client, userdata, msg) -> None:
        if msg.retain:
            return
        if self._target_device is not None:
            from hub_identity import verify_hub_message
            if not verify_hub_message(msg.topic, msg.payload):
                return
        if msg.topic == self._ack_topic:
            self._handle_ack(msg.payload)
        elif msg.topic == self._nack_topic:
            self._handle_nack(msg.payload)

    def _handle_ack(self, payload: bytes) -> None:
        try:
            data = json.loads(payload)
        except (ValueError, TypeError):
            return
        if not isinstance(data, dict) or data.get("schema_version", 1) != 1:
            return
        event_id = data.get("event_id")
        if not isinstance(event_id, str) or not event_id:
            return
        row = self._store.get(event_id)
        if row is None or row.status != "pending":
            return
        if row.mk_date != data.get("mk_date_committed"):
            return
        committed_at = data.get("committed_at_iso") or data.get("committed_at")
        if committed_at is not None and not isinstance(committed_at, str):
            return
        self._store.mark_acked(event_id, committed_at=committed_at)

    def _handle_nack(self, payload: bytes) -> None:
        if not self._nack_enabled:
            return
        try:
            data = json.loads(payload)
        except (ValueError, TypeError):
            return
        if not isinstance(data, dict) or data.get("schema_version", 1) != 1:
            return
        event_id = data.get("event_id")
        if not isinstance(event_id, str) or not event_id:
            return
        row = self._store.get(event_id)
        if row is None or row.status != "pending":
            return
        reason = data.get("reason")
        if not isinstance(reason, str) or not reason:
            return
        failed_at = data.get("failed_at_iso") or None
        if failed_at is not None and not isinstance(failed_at, str):
            return
        self._store.mark_nacked(
            event_id,
            reason=reason,
            failed_at=failed_at,
        )

    def send(self, rec: dict, *, now: float | None = None) -> SendOutcome:
        if self._target_device is not None and rec.get("device_id") != self._target_device:
            raise ValueError("event device does not match ACK subscription")
        now = time.time() if now is None else now
        existing = self._store.get(rec["event_id"])
        if existing is not None:
            if existing.status == "legacy_unverified":
                return SendOutcome.PENDING
            if existing.payload != rec:
                raise ValueError(f"content mismatch for event_id={rec['event_id']!r}")
            if existing.status == "acked":
                return SendOutcome.ACKED
            if existing.status == "nacked":
                return SendOutcome.NACKED
        if not self._subscribed:
            return SendOutcome.PENDING
        if existing is None:
            self._store.save_pending(rec, now)
        else:
            if existing.last_attempt_at is not None and (
                now - existing.last_attempt_at
            ) < self._resend_after:
                return SendOutcome.PENDING
            self._store.touch_pending(rec["event_id"], now)
        return self._publish_and_wait(rec)

    def _publish_and_wait(self, rec: dict) -> SendOutcome:
        wire = dict(rec, ack_mode="device") if self._target_device is not None else rec
        # Old bridges do not subscribe to this topic, so they cannot ignore the pin.
        if "expected_target" in rec:
            topic = self._base_topic + "/table/pinned"
        else:
            topic = self._base_topic + "/table" if "table_name" in rec else self._base_topic
        info = self._client.publish(topic, json.dumps(wire), 2)
        if getattr(info, "rc", 0) != 0:
            return SendOutcome.PENDING
        deadline = time.monotonic() + self._timeout
        while True:
            row = self._store.get(rec["event_id"])
            if row is not None and row.status == "acked":
                return SendOutcome.ACKED
            if row is not None and row.status == "nacked":
                return SendOutcome.NACKED
            if time.monotonic() >= deadline:
                return SendOutcome.PENDING
            time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))


@dataclass
class DeliveryResult:
    acked: int = 0
    invalid: int = 0
    pending: int = 0
    nacked: int = 0
    complete: bool = False
    nacked_rows: list[tuple[int, str]] = field(default_factory=list)
    reset_excluded: int = 0


def deliver_file(path: Path, transport: AckSession, parse_fn,
                  *, max_seconds: float | None = None, excluded_lines: int = 0) -> DeliveryResult:
    """CSVを1行ずつtransportへ流す。末尾に改行のない行(書き込み途中の可能性)は
    処理せず、次回の走査に残す。読み取り前後でファイル属性が変わっていたら
    complete=False(archiveへは進めない)。nacked(恒久失敗)行はpendingに数えない
    ので、他の全行がacked/nackedならcompleteになる。
    """
    started = time.monotonic()
    stat_before = path.stat()
    text = path.read_text(encoding="utf-8")
    ends_with_newline = text.endswith("\n") or text == ""
    lines = text.split("\n")[:-1]

    acked = invalid = pending = nacked = 0
    nacked_rows: list[tuple[int, str]] = []
    truncated = False
    for line_no, raw in enumerate(lines, start=1):
        if line_no <= excluded_lines:
            continue
        if max_seconds is not None and time.monotonic() - started > max_seconds:
            truncated = True
            break
        line = raw.strip()
        if not line:
            continue
        rec = parse_fn(line)
        if rec is None:
            invalid += 1
            continue
        outcome = transport.send(rec)
        if outcome == SendOutcome.ACKED:
            acked += 1
        elif outcome == SendOutcome.NACKED:
            nacked += 1
            nacked_rows.append((line_no, rec["event_id"]))
        else:
            pending += 1

    stat_after = path.stat()
    unchanged = (
        stat_before.st_size == stat_after.st_size
        and stat_before.st_mtime_ns == stat_after.st_mtime_ns
    )
    complete = (
        not truncated and ends_with_newline and unchanged and invalid == 0
        and pending == 0 and excluded_lines == 0
    )
    return DeliveryResult(
        acked=acked, invalid=invalid, pending=pending, nacked=nacked,
        complete=complete, nacked_rows=nacked_rows,
        reset_excluded=excluded_lines,
    )
