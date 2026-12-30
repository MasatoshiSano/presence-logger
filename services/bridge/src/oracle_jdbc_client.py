"""HTTP client for the oracle-jdbc sidecar container.

The sidecar exposes a single POST /merge endpoint that accepts
application/x-www-form-urlencoded parameters and returns
text/plain key=value lines. This mirrors the contract used by
services/oracle-jdbc/src/Main.java.

We avoid python-oracledb here entirely: the HIME-H-REAP target DB
(HHC001) authenticates ZHH001 with a 10G verifier which the Thin
driver rejects (DPY-3015), and the Thick driver cannot be loaded
on a 16KB-page Pi 5. JDBC via ojdbc11.jar is the only path that
works (see /home/pi/oracle-himereap-guide/index.html).
"""
from __future__ import annotations

import http.client
import logging
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from services.bridge.src.oracle_client import MergeResult

_log = logging.getLogger("bridge.oracle_jdbc")


def _build_jdbc_url(profile_oracle: dict[str, Any]) -> str:
    return (
        f"jdbc:oracle:thin:@{profile_oracle['host']}:"
        f"{profile_oracle['port']}/{profile_oracle['service_name']}"
    )


def _parse_kv_body(body: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in body.splitlines():
        if not line or "=" not in line:
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value
    return out


def execute_merge_via_jdbc(
    profile_oracle: dict[str, Any],
    *,
    proxy_url: str,
    table_name: str,
    mk_date: str,
    sta_no1: str,
    sta_no2: str,
    sta_no3: str,
    t1_status: int,
    upcmpflg: int | None = None,
    connect_timeout_ms: int = 10000,
    read_timeout_ms: int = 30000,
    http_timeout_seconds: float = 35.0,
) -> MergeResult:
    """POST a merge request to the oracle-jdbc sidecar and return its result.

    Never raises: transport failures are surfaced as a MergeResult with
    ora_code=None and a populated error_message, matching the python-oracledb
    path so the existing sender retry/circuit-breaker logic still applies.

    `upcmpflg` is the optional per-profile UPCMPFLG value. None omits the
    upcmpflg_value form field; the sidecar then builds an INSERT that does
    not touch the UPCMPFLG column.
    """
    fields = {
        "url": _build_jdbc_url(profile_oracle),
        "user": profile_oracle["user"],
        "password": profile_oracle["password"],
        "table_name": table_name,
        "mk_date": mk_date,
        "sta_no1": sta_no1,
        "sta_no2": sta_no2,
        "sta_no3": sta_no3,
        "t1_status": str(t1_status),
        "connect_timeout_ms": str(connect_timeout_ms),
        "read_timeout_ms": str(read_timeout_ms),
    }
    if upcmpflg is not None:
        fields["upcmpflg_value"] = str(upcmpflg)
    form = urllib.parse.urlencode(fields).encode("utf-8")

    request = urllib.request.Request(  # noqa: S310
        f"{proxy_url.rstrip('/')}/merge",
        data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=http_timeout_seconds) as response:  # noqa: S310
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return MergeResult(
            rows_affected=0,
            ora_code=None,
            error_message=f"jdbc-proxy HTTP {exc.code}: {exc.reason}",
        )
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
        return MergeResult(
            rows_affected=0,
            ora_code=None,
            error_message=f"jdbc-proxy unreachable: {exc}",
        )

    fields = _parse_kv_body(body)
    try:
        # A truncated/foreign HTTP 200 body must never become a successful MERGE.
        required = {"rows_affected", "ora_code", "error_message"}
        if not required <= fields.keys():
            raise ValueError("missing result fields")
        for key in required:
            if sum(line.partition("=")[0].strip() == key for line in body.splitlines()) != 1:
                raise ValueError("duplicate result fields")
        raw_code = fields["ora_code"].strip()
        ora_code: int | None = int(raw_code) if raw_code else None
        rows = int(fields["rows_affected"].strip())
        if rows < 0 or (ora_code is not None and ora_code <= 0):
            raise ValueError("invalid result number")
    except ValueError as exc:
        return MergeResult(0, None, f"jdbc-proxy invalid response: {exc}")
    return MergeResult(
        rows_affected=rows,
        ora_code=ora_code,
        error_message=fields.get("error_message", ""),
    )



@dataclass(frozen=True)
class BatchMergeResult:
    committed: bool
    results: tuple[MergeResult, ...] = ()
    rollback_confirmed: bool = False
    phase: str = "transport"
    ora_code: int | None = None
    error_message: str = ""


def execute_merge_batch_via_jdbc(
    profile_oracle: dict[str, Any], *, proxy_url: str, table_name: str,
    rows: list[dict], upcmpflg: int | None = None,
    connect_timeout_ms: int = 10000, read_timeout_ms: int = 30000,
    http_timeout_seconds: float = 60.0,
) -> BatchMergeResult:
    """A complete, matching response confirming a single commit is mandatory."""
    if not 1 <= len(rows) <= 50:
        raise ValueError("batch must contain 1–50 records")
    ids = [row["event_id"] for row in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate event IDs within batch")
    fields = {
        "url": _build_jdbc_url(profile_oracle), "user": profile_oracle["user"],
        "password": profile_oracle["password"], "table_name": table_name,
        "count": str(len(rows)), "connect_timeout_ms": str(connect_timeout_ms),
        "read_timeout_ms": str(read_timeout_ms),
    }
    if upcmpflg is not None:
        fields["upcmpflg_value"] = str(upcmpflg)
    for index, row in enumerate(rows):
        for key in ("event_id", "mk_date", "sta_no1", "sta_no2", "sta_no3", "t1_status"):
            fields[f"{key}_{index}"] = str(row[key])
        fields[f"device_id_{index}"] = str(row.get("device_id") or "")
    request = urllib.request.Request(  # noqa: S310
        f"{proxy_url.rstrip('/')}/merge_batch", data=urllib.parse.urlencode(fields).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=http_timeout_seconds) as response:  # noqa: S310
            body = response.read().decode("utf-8", errors="strict")
        pairs = [line.split("=", 1) for line in body.splitlines() if "=" in line]
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate batch response fields")
        mandatory = {"committed", "phase", "rollback_confirmed", "ora_code", "error_message"}
        if not mandatory <= result.keys():
            raise ValueError("missing batch response fields")
        if (result["committed"] not in ("true", "false")
                or result["rollback_confirmed"] not in ("true", "false")):
            raise ValueError("invalid batch result state")
        code = int(result["ora_code"]) if result["ora_code"] else None
        if result["committed"] == "false":
            if not result["error_message"]:
                raise ValueError("failed batch has no error")
            return BatchMergeResult(
                False, rollback_confirmed=result["rollback_confirmed"] == "true",
                                    phase=result["phase"], ora_code=code,
                                    error_message=result["error_message"])
        if (result["phase"] != "committed" or result["rollback_confirmed"] != "false"
                or code is not None or result["error_message"]
                or int(result["count"]) != len(rows)):
            raise ValueError("contradictory batch commit response")
        merges=[]
        for i, event_id in enumerate(ids):
            if result[f"event_id_{i}"] != event_id:
                raise ValueError("batch record identity mismatch")
            count=int(result[f"rows_affected_{i}"])
            if count not in (0, 1):
                raise ValueError("invalid batch update count")
            merges.append(MergeResult(count, None, ""))
        return BatchMergeResult(True, tuple(merges), phase="committed")
    except (OSError, ValueError, KeyError, TypeError, UnicodeError,
            http.client.HTTPException) as exc:
        return BatchMergeResult(False, error_message=f"batch response unknown: {exc}")
