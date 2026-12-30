"""Durable buffer for child-Pi records (presence/record) awaiting Oracle write.

Kept separate from the ENTER/EXIT `inbox` (which has an event_type CHECK and
event-specific columns) so the two data paths stay isolated and we avoid a risky
migration of the live inbox. Records carry their own MK_DATE / STA_NO* /
T1_STATUS, so this table stores those directly. Same durability story as inbox:
buffer on receive, retry until Oracle accepts, then mark sent.
"""
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS record_inbox (
  event_id            TEXT PRIMARY KEY,
  mk_date             TEXT NOT NULL,
  sta_no1             TEXT NOT NULL,
  sta_no2             TEXT NOT NULL,
  sta_no3             TEXT NOT NULL,
  t1_status           INTEGER NOT NULL,
  device_id           TEXT,
  raw_payload         TEXT NOT NULL,
  status              TEXT NOT NULL CHECK(status IN ('received','sent','failed')),
  received_at_iso     TEXT NOT NULL,
  sent_at_iso         TEXT,
  mk_date_committed   TEXT,
  retry_count         INTEGER NOT NULL DEFAULT 0,
  next_retry_at_iso   TEXT,
  last_error          TEXT,
  failed_at_iso       TEXT,
  target_profile      TEXT
);
CREATE INDEX IF NOT EXISTS idx_record_inbox_status_retry
  ON record_inbox(status, next_retry_at_iso);
"""

# 既存DB(本番)は 'failed' 追加前の CHECK 制約・列構成で作られている。SQLiteは
# CHECK制約もCOLUMN追加もALTERで直接は変えられないため、テーブル作り直しで
# 移行する。failed_at_iso列の有無で移行済みかを判定する(冪等)。
_MIGRATE_ADD_FAILED_STATUS = """
BEGIN;
ALTER TABLE record_inbox RENAME TO record_inbox_old;
CREATE TABLE record_inbox (
  event_id            TEXT PRIMARY KEY,
  mk_date             TEXT NOT NULL,
  sta_no1             TEXT NOT NULL,
  sta_no2             TEXT NOT NULL,
  sta_no3             TEXT NOT NULL,
  t1_status           INTEGER NOT NULL,
  device_id           TEXT,
  raw_payload         TEXT NOT NULL,
  status              TEXT NOT NULL CHECK(status IN ('received','sent','failed')),
  received_at_iso     TEXT NOT NULL,
  sent_at_iso         TEXT,
  mk_date_committed   TEXT,
  retry_count         INTEGER NOT NULL DEFAULT 0,
  next_retry_at_iso   TEXT,
  last_error          TEXT,
  failed_at_iso       TEXT
);
INSERT INTO record_inbox (event_id, mk_date, sta_no1, sta_no2, sta_no3, t1_status,
  device_id, raw_payload, status, received_at_iso, sent_at_iso, mk_date_committed,
  retry_count, next_retry_at_iso, last_error)
SELECT event_id, mk_date, sta_no1, sta_no2, sta_no3, t1_status,
  device_id, raw_payload, status, received_at_iso, sent_at_iso, mk_date_committed,
  retry_count, next_retry_at_iso, last_error
FROM record_inbox_old;
DROP TABLE record_inbox_old;
CREATE INDEX IF NOT EXISTS idx_record_inbox_status_retry
  ON record_inbox(status, next_retry_at_iso);
COMMIT;
"""

PRAGMAS = ["PRAGMA journal_mode = WAL", "PRAGMA synchronous = FULL"]


@dataclass
class RecordInboxEvent:
    event_id: str
    mk_date: str
    sta_no1: str
    sta_no2: str
    sta_no3: str
    t1_status: int
    device_id: str | None
    raw_payload: str
    status: str
    received_at_iso: str
    sent_at_iso: str | None
    mk_date_committed: str | None
    retry_count: int
    next_retry_at_iso: str | None
    last_error: str | None
    failed_at_iso: str | None = None
    target_profile: str | None = None


class RecordInboxRepository:
    def __init__(self, path: Path | str):
        self.path = str(path)

    def init(self) -> None:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            for p in PRAGMAS:
                c.execute(p)
            c.executescript(SCHEMA)
            self._migrate_add_failed_status(c)
            columns = {row[1] for row in c.execute("PRAGMA table_info(record_inbox)")}
            if "target_profile" not in columns:
                c.execute("ALTER TABLE record_inbox ADD COLUMN target_profile TEXT")
            c.execute("CREATE INDEX IF NOT EXISTS idx_record_business ON record_inbox "
                      "(target_profile,mk_date,sta_no1,sta_no2,sta_no3,t1_status)")

    @staticmethod
    def _migrate_add_failed_status(c: sqlite3.Connection) -> None:
        cols = {r["name"] for r in c.execute("PRAGMA table_info(record_inbox)").fetchall()}
        if "failed_at_iso" in cols:
            return  # 移行済み
        c.executescript(_MIGRATE_ADD_FAILED_STATUS)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, isolation_level=None)
        conn.execute("PRAGMA synchronous = FULL")
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def insert_received(self, e: RecordInboxEvent) -> None:
        with self._conn() as c:
            c.execute(
                """
                INSERT INTO record_inbox (event_id, mk_date, sta_no1, sta_no2, sta_no3,
                  t1_status, device_id, raw_payload, status, received_at_iso, sent_at_iso,
                  mk_date_committed, retry_count, next_retry_at_iso, last_error, target_profile, failed_at_iso)
                VALUES (:event_id, :mk_date, :sta_no1, :sta_no2, :sta_no3,
                  :t1_status, :device_id, :raw_payload, :status, :received_at_iso, :sent_at_iso,
                  :mk_date_committed, :retry_count, :next_retry_at_iso,
                  :last_error, :target_profile, :failed_at_iso)
                ON CONFLICT(event_id) DO NOTHING
                """,
                asdict(e),
            )

    def pin_target(self, event_id: str, profile: str) -> str | None:
        with self._conn() as c:
            c.execute("UPDATE record_inbox SET target_profile=? "
                      "WHERE event_id=? AND target_profile IS NULL", (profile, event_id))
            row = c.execute("SELECT target_profile FROM record_inbox WHERE event_id=?",
                            (event_id,)).fetchone()
            return row[0] if row else None

    def conflicting_business_id(self, rec: RecordInboxEvent, profile: str) -> str | None:
        with self._conn() as c:
            # The first durable row owns this logical Oracle key, including while its
            # commit outcome is unknown. Later distinct IDs must never steal its ACK.
            row = c.execute("SELECT event_id FROM record_inbox WHERE target_profile=? "
                            "AND mk_date=? AND sta_no1=? AND sta_no2=? AND sta_no3=? "
                            "AND t1_status=? ORDER BY rowid ASC LIMIT 1",
                            (profile, rec.mk_date, rec.sta_no1, rec.sta_no2,
                             rec.sta_no3, rec.t1_status)).fetchone()
            return row[0] if row and row[0] != rec.event_id else None

    def refresh_pending_payload(self, rec: RecordInboxEvent) -> None:
        with self._conn() as c:
            c.execute("UPDATE record_inbox SET raw_payload=? "
                      "WHERE event_id=? AND status='received'",
                      (rec.raw_payload,rec.event_id))

    def mark_sent(self, event_id: str, *, mk_date_committed: str, sent_at_iso: str) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE record_inbox SET status='sent', mk_date_committed=?, sent_at_iso=? "
                "WHERE event_id=?",
                (mk_date_committed, sent_at_iso, event_id),
            )

    def mark_failed(self, event_id: str, *, failed_at_iso: str, last_error: str) -> None:
        """このevent_idは二度と成功しないと判断して諦める(以後リトライしない)。

        主キー重複(ORA-00001)など、再送しても変わらない理由での失敗専用。
        接続断など一時的な理由は update_retry() のまま(自動で再試行を続ける)。
        """
        with self._conn() as c:
            c.execute(
                "UPDATE record_inbox SET status='failed', failed_at_iso=?, last_error=? "
                "WHERE event_id=?",
                (failed_at_iso, last_error, event_id),
            )

    def update_retry(self, event_id: str, *, retry_count: int, next_retry_at_iso: str,
                     last_error: str) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE record_inbox SET retry_count=?, next_retry_at_iso=?, last_error=? "
                "WHERE event_id=?",
                (retry_count, next_retry_at_iso, last_error, event_id),
            )

    def iter_received_due(self, *, now_iso: str, limit: int | None = None,
                          target_profile: str | None = None,
                          include_unassigned: bool = False) -> Iterator[RecordInboxEvent]:
        with self._conn() as c:
            cur = c.execute(
                """
                SELECT * FROM record_inbox
                WHERE status='received'
                  AND (? IS NULL OR target_profile=? OR (? AND target_profile IS NULL))
                  AND (next_retry_at_iso IS NULL OR next_retry_at_iso <= ?)
                ORDER BY received_at_iso ASC, event_id ASC
                LIMIT ?
                """,
                (target_profile, target_profile, include_unassigned, now_iso,
                 limit if limit is not None else -1),
            )
            for row in cur.fetchall():
                yield self._row(row)

    def get(self, event_id: str) -> RecordInboxEvent | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM record_inbox WHERE event_id=?", (event_id,)
            ).fetchone()
            return self._row(row) if row else None

    def count(self) -> int:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM record_inbox").fetchone()[0]

    def delete_sent(self, *, keep_newest: int) -> list[str]:
        """Drop oldest Oracle-confirmed rows. Never touches `received`."""
        keep = max(0, int(keep_newest))
        with self._conn() as c:
            rows = c.execute(
                "SELECT event_id FROM record_inbox WHERE status='sent' "
                "ORDER BY COALESCE(sent_at_iso, received_at_iso) DESC"
            ).fetchall()
            drop = [r[0] for r in rows[keep:]]
            if drop:
                c.executemany(
                    "DELETE FROM record_inbox WHERE event_id=?",
                    [(i,) for i in drop],
                )
            return drop

    def ring_evict(self, *, max_rows: int) -> int:
        """Enforce the soft row limit by evicting only confirmed saves."""
        with self._conn() as c:
            current = c.execute("SELECT COUNT(*) FROM record_inbox").fetchone()[0]
            to_delete = max(0, current - max_rows)
            rows = c.execute(
                "SELECT event_id FROM record_inbox WHERE status='sent' "
                "ORDER BY received_at_iso ASC LIMIT ?",
                (to_delete,),
            ).fetchall()
            c.executemany(
                "DELETE FROM record_inbox WHERE event_id=? AND status='sent'",
                [(row[0],) for row in rows],
            )
            return len(rows)

    @staticmethod
    def _row(row: sqlite3.Row) -> RecordInboxEvent:
        return RecordInboxEvent(
            event_id=row["event_id"],
            mk_date=row["mk_date"],
            sta_no1=row["sta_no1"],
            sta_no2=row["sta_no2"],
            sta_no3=row["sta_no3"],
            t1_status=row["t1_status"],
            device_id=row["device_id"],
            raw_payload=row["raw_payload"],
            status=row["status"],
            received_at_iso=row["received_at_iso"],
            sent_at_iso=row["sent_at_iso"],
            mk_date_committed=row["mk_date_committed"],
            retry_count=row["retry_count"],
            next_retry_at_iso=row["next_retry_at_iso"],
            last_error=row["last_error"],
            failed_at_iso=row["failed_at_iso"],
            target_profile=row["target_profile"],
        )
