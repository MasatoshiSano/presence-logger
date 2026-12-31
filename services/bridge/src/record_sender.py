"""Sends buffered child-Pi records to Oracle.

Mirrors Sender but for the record path: each record already carries MK_DATE /
STA_NO1-3 / T1_STATUS, so there is no ENTER/EXIT mapping and no profile station
lookup — the row's own values go straight into the same MERGE. Only writes while
on a known profile SSID (peek, non-mutating) with the breaker closed.
"""
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from services.bridge.src.circuit_breaker import CircuitBreaker
from services.bridge.src.network_watcher import NetworkWatcher
from services.bridge.src.oracle_client import MergeResult, merge_succeeded
from services.bridge.src.profile_resolver import ProfileResolver
from services.bridge.src.record import expected_record_target, requested_table, record_tables, table_profile, target_key
from services.bridge.src.record_inbox import RecordInboxEvent, RecordInboxRepository
from services.bridge.src.retry import BackoffPolicy, next_retry_at

_log = logging.getLogger("bridge.record_sender")


@dataclass
class RecordSenderDeps:
    record_inbox: RecordInboxRepository
    resolver: ProfileResolver
    breaker: CircuitBreaker
    network: NetworkWatcher
    oracle: Any           # execute_merge_for_profile(...)
    mqtt: Any             # publish_ack(...), publish_nack(...)
    topic_ack: str | None
    topic_nack: str | None = None
    backoff_policy: BackoffPolicy = field(
        default_factory=lambda: BackoffPolicy(initial=5.0, multiplier=3.0, cap=600.0)
    )
    # ORA番号(整数)。この行を送っても構造的に絶対成功しない(例: ORA-00001 主キー
    # 重複=別の行が既に同じMK_DATE+STA_NOで成功済み)場合に、この行"だけ"を
    # 諦める。breaker.permanent_codes とは別物: あちらはプロファイル全体の接続
    # 不良を表しサーキットを開いて他の行も止めるが、主キー重複は他の正常な行
    # まで止める理由にならないため、行単位でstatus='failed'にして無限リトライ
    # を止めるだけに留める。
    unretryable_ora_codes: frozenset[int] = frozenset()
    clock_authority: Any | None = None
    batch_size: int = 50
    pin_destinations: bool = False


def notification_topic(base: str | None, raw: str, device_id: str | None) -> str | None:
    if not base:
        return None
    try:
        if json.loads(raw).get("ack_mode") == "device":
            if isinstance(device_id, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", device_id):
                return f"{base}/{device_id}"
            return None
    except (ValueError, TypeError, AttributeError):
        pass
    return base


class RecordSender:
    def __init__(self, *, deps: RecordSenderDeps):
        self._d = deps

    def _target_key(self, name: str) -> str:
        return target_key(name, self._d.resolver.get(name))

    def run_once(self, *, now: datetime) -> None:
        # peek (non-mutating) — the event Sender owns the resolver's _last_known.
        decision = self._d.resolver.peek(self._d.network.cached_ssid)
        if decision.action != "send" or decision.profile_name is None:
            return
        profile_name = decision.profile_name
        if self._d.pin_destinations and self._d.network.cached_ssid != profile_name:
            return
        if self._d.breaker.state_for(profile_name, now=now) == "open":
            return
        profile = self._d.resolver.get(profile_name)
        if not self._d.pin_destinations:
            self._run_table(profile, profile_name, now, include_unassigned=True)
            return
        for table in record_tables(profile):
            selected = table_profile(profile, table)
            self._run_table(selected, profile_name, now,
                            include_unassigned=(table == profile["oracle"].get("table_name") and
                                                len(self._d.resolver.known_profiles()) == 1))

    def _run_table(self, profile, profile_name, now, *, include_unassigned):
        profile_key = target_key(profile_name, profile) if self._d.pin_destinations else profile_name
        rows = self._d.record_inbox.iter_received_due(
            now_iso=now.isoformat(), limit=self._d.batch_size,
            target_profile=profile_key if self._d.pin_destinations else None,
            include_unassigned=include_unassigned,
        )
        eligible = []
        for rec in rows:
            if self._d.pin_destinations:
                target = rec.target_profile
                if target is None and include_unassigned and requested_table(rec.raw_payload) is None:
                    target = self._d.record_inbox.pin_target(rec.event_id, profile_key)
                if target != profile_key:
                    continue
            if (self._d.pin_destinations
                    and self._d.record_inbox.conflicting_business_id(rec, profile_key)):
                self._finish_result(
                    rec, MergeResult(0, None, "business identity conflict; requires review"),
                    profile_name, now,
                )
                continue
            if requested_table(rec.raw_payload) not in (None, profile["oracle"].get("table_name")):
                continue
            if self.eligible(rec):
                eligible.append(rec)
        if not getattr(self._d.oracle, "supports_batch", lambda _p: False)(profile):
            for rec in eligible:
                self._send_one(rec=rec, profile=profile, profile_name=profile_name, now=now)
            return
        # Keep different events with an identical business key out of the same transaction.
        # They cannot both be represented unambiguously by the existing target schema.
        batch = []
        keys = set()
        for rec in eligible:
            if (self._d.pin_destinations
                    and self._d.record_inbox.conflicting_business_id(rec, profile_key)):
                self._finish_result(
                    rec, MergeResult(0, None, "business identity conflict; requires review"),
                                    profile_name, now)
                continue
            key = (rec.mk_date, rec.sta_no1, rec.sta_no2, rec.sta_no3, rec.t1_status)
            if key in keys or len(batch) >= self._d.batch_size:
                self._send_batch(batch, profile, profile_name, now)
                batch, keys = [], set()
                if (self._d.pin_destinations
                    and self._d.record_inbox.conflicting_business_id(rec, profile_key)):
                    self._finish_result(
                    rec, MergeResult(0, None, "business identity conflict; requires review"),
                                        profile_name, now)
                    continue
            keys.add(key)
            batch.append(rec)
        if batch:
            self._send_batch(batch, profile, profile_name, now)

    def _send_batch(self, records, profile, profile_name, now):
        result = self._d.oracle.execute_batch_for_profile(profile=profile, records=records)
        if result.committed and len(result.results) == len(records):
            for rec, outcome in zip(records, result.results, strict=True):
                self._finish_result(rec, outcome, profile_name, now)
            return
        # An uncertain transaction may already have saved some records. Never NACK or
        # split it based on the apparent execution error. Idempotent replays stay pending.
        safe_to_split = (not result.committed and result.rollback_confirmed
                         and result.phase in ("execute", "verify", "receipt_conflict"))
        if safe_to_split and len(records) > 1:
            split = len(records) // 2
            self._send_batch(records[:split], profile, profile_name, now)
            self._send_batch(records[split:], profile, profile_name, now)
            return
        permanent = (safe_to_split and result.phase == "execute" and len(records) == 1
                     and result.ora_code in self._d.unretryable_ora_codes
                     and result.ora_code != 1)
        for rec in records:
            message = result.error_message or "batch outcome unknown"
            if result.ora_code == 1:
                message = "unique-key conflict; requires review: " + message
            self._finish_result(
                rec, MergeResult(0, result.ora_code if permanent else None, message),
                                profile_name, now)

    def receive(self, rec: RecordInboxEvent) -> None:
        """Handle a re-received record (child resending because it has no ACK yet).

        A first-time event_id is buffered normally (received -> picked up by
        run_once). A duplicate of an already-committed row only gets a fresh
        ACK when its content still matches what was committed — content drift
        under the same event_id is rejected, never re-acked. A duplicate of a
        'received' (still pending) row is a no-op: the existing row already
        owns that event_id's outcome. A duplicate of a 'failed' (given up)
        row re-publishes the nack — the child resending it is exactly the
        signal that it never received (or was offline for) the original one.
        """
        existing = self._d.record_inbox.get(rec.event_id)
        requested = requested_table(rec.raw_payload)
        expected = expected_record_target(rec.raw_payload)
        if expected is not None and not self._d.pin_destinations:
            return
        rejected = False
        if self._d.pin_destinations:
            current = self._d.network.cached_ssid
            profiles = self._d.resolver.known_profiles()
            selected = (current if current in profiles
                        else (profiles[0] if len(profiles) == 1 else None))
            if selected:
                profile = self._d.resolver.get(selected)
                chosen = requested or profile["oracle"].get("table_name")
                rejected = requested is not None and requested not in record_tables(profile)
                resolved = target_key(selected, dict(profile, oracle=dict(profile["oracle"], table_name=chosen)))
                if expected is not None and expected != resolved:
                    _log.warning("record_expected_target_mismatch", extra={"event": "record_expected_target_mismatch",
                                                                            "event_id": rec.event_id})
                    return  # No ACK/NAK: producer retains the original record until its destination returns.
                denied = f"{selected}:disallowed:{requested}"
                rec.target_profile = denied if rejected else resolved
                # Existing terminal dispositions survive allowlist edits.
                if existing is not None and existing.status in ("sent", "failed"):
                    if existing.target_profile == resolved or (existing.last_error == "table_not_allowed" and existing.target_profile == denied):
                        rec.target_profile = existing.target_profile
            elif expected is not None:
                return  # No profile has been established for this explicitly pinned record.
            elif existing is not None:
                rec.target_profile = existing.target_profile
            else:
                rec.target_profile = None
            if existing is not None and existing.target_profile != rec.target_profile:
                _log.error("record_destination_conflict", extra={"event": "record_destination_conflict",
                                                                 "event_id": rec.event_id})
                return
        if existing is None:
            if rejected:
                rec.status = "failed"
                rec.failed_at_iso = datetime.now(UTC).isoformat()
                rec.last_error = "table_not_allowed"
            self._d.record_inbox.insert_received(rec)
            if rejected:
                self._publish_nack(rec, rec.last_error, rec.failed_at_iso)
            return
        if not self._content_matches(existing, rec):
            _log.error("record_duplicate_content_mismatch",
                       extra={"event": "record_duplicate_content_mismatch",
                              "event_id": rec.event_id})
            return
        if existing.status == "received":
            self._d.record_inbox.refresh_pending_payload(rec)
            return
        if existing.status == "failed":
            self._publish_nack(rec, existing.last_error or "unretryable",
                               existing.failed_at_iso or "")
            return
        if existing.status == "sent":
            self._publish_ack(rec, existing.mk_date_committed, existing.sent_at_iso)

    def _publish_ack(self, rec, mk_date, committed_at):
        topic = notification_topic(self._d.topic_ack, rec.raw_payload, rec.device_id)
        if topic:
            self._d.mqtt.publish_ack(topic, event_id=rec.event_id,
                                    mk_date_committed=mk_date, committed_at_iso=committed_at)

    def _publish_nack(self, rec, reason, failed_at):
        topic = notification_topic(self._d.topic_nack, rec.raw_payload, rec.device_id)
        if topic:
            self._d.mqtt.publish_nack(topic, event_id=rec.event_id,
                                     reason=reason, failed_at_iso=failed_at)

    @staticmethod
    def _content_matches(stored: RecordInboxEvent, incoming: RecordInboxEvent) -> bool:
        return (
            stored.device_id == incoming.device_id
            and stored.mk_date == incoming.mk_date
            and stored.sta_no1 == incoming.sta_no1
            and stored.sta_no2 == incoming.sta_no2
            and stored.sta_no3 == incoming.sta_no3
            and stored.t1_status == incoming.t1_status
            and requested_table(stored.raw_payload) == requested_table(incoming.raw_payload)
            and expected_record_target(stored.raw_payload) == expected_record_target(incoming.raw_payload)
        )

    def eligible(self, rec: RecordInboxEvent) -> bool:
        authority = self._d.clock_authority
        if authority is None:
            return True
        if not authority.synchronized():
            return False
        if authority.accepts(rec.raw_payload, device_id=rec.device_id, mk_date=rec.mk_date):
            return True
        failed_at = datetime.now(UTC).isoformat()
        self._d.record_inbox.mark_failed(rec.event_id, failed_at_iso=failed_at,
                                        last_error="time_sync_required")
        self._publish_nack(rec, "time_sync_required", failed_at)
        return False

    def _send_one(self, *, rec: RecordInboxEvent, profile: dict, profile_name: str,
                  now: datetime) -> None:
        if not self.eligible(rec):
            return
        result = self._d.oracle.execute_merge_for_profile(
            profile=profile,
            mk_date=rec.mk_date,
            sta_no1=rec.sta_no1,
            sta_no2=rec.sta_no2,
            sta_no3=rec.sta_no3,
            t1_status=rec.t1_status,
        )
        self._finish_result(rec, result, profile_name, now)

    def _finish_result(self, rec, result, profile_name, now):
        completed_at = datetime.now(UTC)
        if merge_succeeded(result):
            self._d.record_inbox.mark_sent(
                rec.event_id, mk_date_committed=rec.mk_date, sent_at_iso=completed_at.isoformat()
            )
            self._d.breaker.record_success(profile_name, now=now)
            latest = self._d.record_inbox.get(rec.event_id) or rec
            self._publish_ack(latest, rec.mk_date, completed_at.isoformat(timespec="milliseconds"))
            _log.info(
                "record_committed",
                extra={
                    "event": "record_committed",
                    "event_id": rec.event_id,
                    "mk_date": rec.mk_date,
                    "t1_status": rec.t1_status,
                    "rows_affected": result.rows_affected,
                    "profile": profile_name,
                },
            )
        elif result.ora_code in self._d.unretryable_ora_codes:
            failed_at_iso = completed_at.isoformat()
            last_error = f"ORA-{result.ora_code}: {result.error_message} (諦め)"
            self._d.record_inbox.mark_failed(
                rec.event_id, failed_at_iso=failed_at_iso, last_error=last_error,
            )
            latest = self._d.record_inbox.get(rec.event_id) or rec
            self._publish_nack(latest, last_error, failed_at_iso)
            _log.warning(
                "record_giveup",
                extra={
                    "event": "record_giveup",
                    "event_id": rec.event_id,
                    "ora_code": result.ora_code,
                    "mk_date": rec.mk_date,
                },
            )
        else:
            self._d.breaker.record_failure(profile_name, ora_code=result.ora_code, now=now)
            attempt = rec.retry_count + 1
            next_at = next_retry_at(now, attempt=attempt, policy=self._d.backoff_policy).isoformat()
            self._d.record_inbox.update_retry(
                rec.event_id,
                retry_count=attempt,
                next_retry_at_iso=next_at,
                last_error=f"ORA-{result.ora_code}: {result.error_message}",
            )
            _log.error(
                "record_merge_failed",
                extra={
                    "event": "record_merge_failed",
                    "event_id": rec.event_id,
                    "ora_code": result.ora_code,
                    "retry_count": attempt,
                },
            )
