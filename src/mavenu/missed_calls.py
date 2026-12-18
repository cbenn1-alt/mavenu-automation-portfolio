"""Project Q01 — Missed-Call Recovery Engine: service layer.

Owns the missed-call lifecycle: ingest (CSV + JSON webhook shape),
deterministic urgency scoring, caller-ID masking/hashing, repeat-caller
anomaly flags, claim/assign, outcome tracking, SLA escalation stubs,
ingestion-lag alerting, and DB-computed dashboard statistics.

Every state change goes through CALL_WORKFLOW and writes a row to
``call_events`` (queryable audit trail) plus a JSON log line on stdout.

Privacy: raw caller IDs are NEVER stored. Only the masked display form
(last 4 digits visible) and a SHA-256 hash (for dedup and repeat-caller
detection) reach the database. All fixture data is synthetic.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional

from .db import utcnow_iso
from .urgency import DeterministicDemoScorer, UrgencyScorer
from .validation import ValidationError
from .workflow import CALL_WORKFLOW, InvalidTransition

TRANSCRIPT_MAX_CHARS = 2000
REPEAT_WINDOW_HOURS = 24
REPEAT_ANOMALY_THRESHOLD = 3  # 3rd missed call from one ID in the window -> flag
RING_COUNT_MAX = 60
DURATION_MAX_SECONDS = 7200

_AGE_DECAY_HALF_LIFE_HOURS = 24.0  # priority halves every 24h of age


# ---------------------------------------------------------------------------
# Caller-ID privacy helpers
# ---------------------------------------------------------------------------

def digits_only(caller_id: str) -> str:
    return re.sub(r"\D", "", caller_id or "")


def mask_caller_id(caller_id: str) -> str:
    """Mask all but the last 4 digits. Never returns the full number."""
    digits = digits_only(caller_id)
    if len(digits) <= 4:
        return "\u2022" * len(digits)
    return "\u2022" * (len(digits) - 4) + digits[-4:]


def hash_caller_id(caller_id: str) -> str:
    """SHA-256 of the normalized digits. Used for dedup + repeat detection."""
    return hashlib.sha256(digits_only(caller_id).encode("utf-8")).hexdigest()


def dedup_key_for(caller_hash: str, missed_at: str) -> str:
    return f"{caller_hash}:{missed_at}"


# ---------------------------------------------------------------------------
# Timestamp helpers
# ---------------------------------------------------------------------------

def _parse_ts(value: Any) -> datetime:
    """Parse an ISO-8601 timestamp. Naive values are treated as UTC."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing timestamp")
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _now_or(now: Optional[datetime]) -> datetime:
    return now if now is not None else datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Validation / normalization
# ---------------------------------------------------------------------------

def normalize_event(raw: Mapping[str, Any]) -> dict:
    """Validate and normalize one missed-call event. Raises ValidationError.

    Required: ``timestamp`` (ISO-8601), ``caller_id`` (>= 7 digits after
    normalization). Optional: ``ring_count`` (0..60), ``duration_seconds``
    (0..7200), ``transcript`` (string, capped at 2000 chars).
    """
    errors: dict[str, str] = {}
    if not isinstance(raw, Mapping):
        raise ValidationError({"event": "Event must be an object."})

    ts_raw = raw.get("timestamp")
    try:
        missed_dt = _parse_ts(ts_raw)
    except (ValueError, AttributeError):
        errors["timestamp"] = "Must be an ISO-8601 timestamp."
        missed_dt = None

    digits = digits_only(str(raw.get("caller_id") or ""))
    if len(digits) < 7:
        errors["caller_id"] = "Must contain at least 7 digits."

    ring_count = raw.get("ring_count")
    rings: Optional[int] = None
    if ring_count is not None and ring_count != "":
        try:
            rings = int(ring_count)
        except (TypeError, ValueError):
            errors["ring_count"] = "Must be an integer."
        else:
            if not 0 <= rings <= RING_COUNT_MAX:
                errors["ring_count"] = f"Must be 0..{RING_COUNT_MAX}."

    duration = raw.get("duration_seconds", 0)
    duration_seconds = 0
    if duration is not None and duration != "":
        try:
            duration_seconds = int(duration)
        except (TypeError, ValueError):
            errors["duration_seconds"] = "Must be an integer."
        else:
            if not 0 <= duration_seconds <= DURATION_MAX_SECONDS:
                errors["duration_seconds"] = (
                    f"Must be 0..{DURATION_MAX_SECONDS}."
                )

    transcript = raw.get("transcript")
    if transcript is None:
        transcript = ""
    elif not isinstance(transcript, str):
        errors["transcript"] = "Must be a string when provided."
    elif len(transcript) > TRANSCRIPT_MAX_CHARS:
        transcript = transcript[:TRANSCRIPT_MAX_CHARS]

    if errors:
        raise ValidationError(errors)

    return {
        "missed_at": missed_dt.isoformat(),  # type: ignore[union-attr]
        "caller_digits": digits,
        "caller_masked": mask_caller_id(digits),
        "caller_hash": hash_caller_id(digits),
        "ring_count": rings,
        "duration_seconds": duration_seconds,
        "transcript": transcript,
    }


# ---------------------------------------------------------------------------
# Audit events (call-specific; events.py is lead/request-specific)
# ---------------------------------------------------------------------------

def _record_call_event(
    conn: sqlite3.Connection,
    call_id: int,
    public_id: str,
    event_type: str,
    actor: str,
    from_state: Optional[str] = None,
    to_state: Optional[str] = None,
    detail: Optional[dict[str, Any]] = None,
    created: Optional[str] = None,
    *, commit: bool = True,
) -> int:
    # ``created`` is injectable so frozen-clock tests get exact timestamps;
    # production callers leave it None (real wall clock).
    created = created or utcnow_iso()
    detail_json = json.dumps(detail, sort_keys=True) if detail is not None else None
    cur = conn.execute(
        """
        INSERT INTO call_events
            (call_id, event_type, actor, from_state, to_state, detail, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (call_id, event_type, actor, from_state, to_state, detail_json, created),
    )
    event_id = cur.lastrowid
    if commit:
        conn.commit()
    print(
        json.dumps(
            {
                "ts": created,
                "event": event_type,
                "event_id": event_id,
                "call_id": call_id,
                "public_id": public_id,
                "actor": actor,
                "from_state": from_state,
                "to_state": to_state,
                "detail": detail or {},
            },
            sort_keys=True,
        ),
        file=sys.stdout,
        flush=True,
    )
    return event_id


# ---------------------------------------------------------------------------
# Ingestion
# ---------------------------------------------------------------------------

def _repeat_count(conn: sqlite3.Connection, caller_hash: str, missed_at: str) -> int:
    """Prior missed calls from this caller within the repeat window."""
    since = (
        _parse_ts(missed_at) - timedelta(hours=REPEAT_WINDOW_HOURS)
    ).isoformat()
    row = conn.execute(
        """
        SELECT COUNT(*) AS c FROM missed_calls
        WHERE caller_id_hash = ? AND missed_at >= ? AND missed_at < ?
        """,
        (caller_hash, since, missed_at),
    ).fetchone()
    return row["c"]


@contextmanager
def _missed_call_write(conn: sqlite3.Connection):
    nested = conn.in_transaction
    conn.execute("SAVEPOINT missed_call_write" if nested else "BEGIN IMMEDIATE")
    try:
        yield
        if nested:
            conn.execute("RELEASE SAVEPOINT missed_call_write")
        else:
            conn.commit()
    except BaseException:
        if conn.in_transaction:
            if nested:
                conn.execute("ROLLBACK TO SAVEPOINT missed_call_write")
                conn.execute("RELEASE SAVEPOINT missed_call_write")
            else:
                conn.rollback()
        raise


def ingest_event(
    conn: sqlite3.Connection,
    raw: Mapping[str, Any],
    *,
    source: str = "webhook",
    actor: str = "system",
    scorer: Optional[UrgencyScorer] = None,
    now: Optional[datetime] = None,
) -> dict:
    """Ingest one missed-call event (the JSON webhook shape).

    Validates, scores, masks/hashes the caller ID, and stores the call.
    An event with the same caller + timestamp as an existing row is a
    duplicate: no new row is created and the original is reported.
    """
    with _missed_call_write(conn):
        return _ingest_event(conn, raw, source=source, actor=actor, scorer=scorer, now=now)


def _ingest_event(
    conn: sqlite3.Connection, raw: Mapping[str, Any], *,
    source: str = "webhook", actor: str = "system",
    scorer: Optional[UrgencyScorer] = None, now: Optional[datetime] = None,
) -> dict:
    scorer = scorer or DeterministicDemoScorer()
    cleaned = normalize_event(raw)  # raises ValidationError; nothing stored
    now_iso = _now_or(now).isoformat()
    dedup_key = dedup_key_for(cleaned["caller_hash"], cleaned["missed_at"])

    # Compare represented instants, not timestamp strings: CSV and API
    # inputs can use different offsets for the same call. The caller-hash
    # index limits the search, and the writer scope serializes intake.
    instant = _parse_ts(cleaned["missed_at"])
    candidates = conn.execute(
        "SELECT id, public_id, missed_at, state FROM missed_calls "
        "WHERE caller_id_hash = ? ORDER BY id",
        (cleaned["caller_hash"],),
    )
    try:
        existing = next((r for r in candidates if _parse_ts(r["missed_at"]) == instant), None)
    finally:
        candidates.close()
    if existing:
        _record_call_event(
            conn, existing["id"], existing["public_id"],
            "call.duplicate_received", actor,
            detail={"dedup_key": dedup_key, "source": source}, commit=False,
        )
        return {
            "call_id": existing["id"],
            "public_id": existing["public_id"],
            "state": existing["state"],
            "duplicate": True,
        }

    repeat = _repeat_count(conn, cleaned["caller_hash"], cleaned["missed_at"])
    urgency = scorer.score({
        "repeat_count": repeat,
        "missed_at": cleaned["missed_at"],
        "transcript": cleaned["transcript"],
        "ring_count": cleaned["ring_count"],
    })

    flags = list(urgency.flags)
    if repeat + 1 >= REPEAT_ANOMALY_THRESHOLD:
        # Never auto-trust: a burst of missed calls from one ID is flagged
        # for human review rather than boosted or dropped.
        flags.append("repeat-id-anomaly")

    cur = conn.execute(
        """
        INSERT INTO missed_calls
            (public_id, missed_at, caller_id_masked, caller_id_hash,
             ring_count, duration_seconds, transcript,
             urgency_score, urgency_reasons, urgency_scorer, flags,
             state, source, dedup_key, created_at, updated_at)
        VALUES ('pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)
        """,
        (
            cleaned["missed_at"], cleaned["caller_masked"], cleaned["caller_hash"],
            cleaned["ring_count"], cleaned["duration_seconds"], cleaned["transcript"],
            urgency.score, json.dumps(list(urgency.reasons), sort_keys=True),
            urgency.scorer, json.dumps(flags, sort_keys=True),
            source, dedup_key, now_iso, now_iso,
        ),
    )
    call_id = cur.lastrowid
    public_id = f"MC-{call_id:06d}"
    conn.execute("UPDATE missed_calls SET public_id = ? WHERE id = ?", (public_id, call_id))

    _record_call_event(
        conn, call_id, public_id, "call.received", actor, to_state="pending",
        detail={"source": source, "repeat_count": repeat, "dedup_key": dedup_key}, commit=False,
    )
    _record_call_event(
        conn, call_id, public_id, "call.scored", "system", to_state="pending",
        detail={"score": urgency.score, "scorer": urgency.scorer,
                "reasons": list(urgency.reasons), "flags": flags}, commit=False,
    )
    return {
        "call_id": call_id,
        "public_id": public_id,
        "state": "pending",
        "urgency_score": urgency.score,
        "flags": flags,
        "duplicate": False,
    }


def ingest_csv(
    conn: sqlite3.Connection,
    text: str,
    *,
    source: str = "csv",
    actor: str = "system",
    scorer: Optional[UrgencyScorer] = None,
    now: Optional[datetime] = None,
) -> dict:
    """Ingest CSV text with a header row.

    Expected columns: ``timestamp, caller_id`` (required),
    ``ring_count, duration_seconds, transcript`` (optional).
    Row-level failures never abort the batch: accepted rows are stored,
    failures are returned with their row number and field errors.
    """
    return _ingest_csv(conn, text, source=source, actor=actor, scorer=scorer, now=now)


def _ingest_csv(
    conn: sqlite3.Connection, text: str, *,
    source: str = "csv", actor: str = "system",
    scorer: Optional[UrgencyScorer] = None, now: Optional[datetime] = None,
    atomic: bool = False,
) -> dict:
    ingest_row = _ingest_event if atomic else ingest_event
    scorer = scorer or DeterministicDemoScorer()
    reader = csv.reader(io.StringIO(text or "", newline=""), strict=True)
    accepted, duplicates = 0, 0
    errors: list[dict] = []
    first_row_public_id: Optional[str] = None
    records: list[tuple[int, list[str]]] = []
    lineno = 1
    header: Optional[list[str]] = None
    try:
        header = next(reader, None)
        if header and (any(not name.strip() for name in header) or len(header) != len(set(header))):
            errors.append({"row": lineno, "fields": {"header": "CSV column names must be nonblank and unique."}})
            header = None
        while header is not None:
            lineno = reader.line_num + 1
            cells = next(reader, None)
            if cells is None:
                break
            if cells:
                records.append((lineno, cells))
    except csv.Error:
        # A parser error makes the next logical record ambiguous. Apply no prefix.
        errors.append({"row": lineno, "fields": {"csv": "Malformed CSV record."}})
        records = []

    for lineno, cells in records:
        assert header is not None
        if len(cells) > len(header):
            errors.append({"row": lineno, "fields": {"columns": "Surplus CSV cells."}})
            continue
        row = dict(zip(header, cells))
        try:
            result = ingest_row(
                conn, row, source=source, actor=actor, scorer=scorer, now=now
            )
        except ValidationError as exc:
            errors.append({"row": lineno, "fields": exc.field_errors})
            continue
        if result["duplicate"]:
            duplicates += 1
        else:
            accepted += 1
            if first_row_public_id is None:
                first_row_public_id = result["public_id"]
    return {
        "accepted": accepted,
        "duplicates": duplicates,
        "rejected": len(errors),
        "errors": errors,
        "first_public_id": first_row_public_id,
    }


def _get_idempotency(conn: sqlite3.Connection, key: str, ttl_hours: int) -> Optional[dict]:
    row = conn.execute(
        "SELECT response_status, response_body, created_at FROM call_idempotency_keys WHERE key = ?",
        (key,),
    ).fetchone()
    if row is None:
        return None
    created = datetime.fromisoformat(row["created_at"])
    if datetime.now(timezone.utc) - created > timedelta(hours=ttl_hours):
        conn.execute("DELETE FROM call_idempotency_keys WHERE key = ?", (key,))
        return None
    return {
        "status": row["response_status"],
        "body": json.loads(row["response_body"]),
        "replayed": True,
    }


def _store_idempotency(conn: sqlite3.Connection, key: str, status: int, body: dict) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO call_idempotency_keys
            (key, response_status, response_body, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (key, status, json.dumps(body, sort_keys=True), utcnow_iso()),
    )


def ingest_with_idempotency(
    conn: sqlite3.Connection,
    raw_or_csv: Any,
    *,
    idempotency_key: Optional[str] = None,
    is_csv: bool = False,
    ttl_hours: int = 72,
    **kwargs: Any,
) -> dict:
    """Idempotent ingestion wrapper: a repeated key replays the original
    response without creating duplicate business records."""
    if not idempotency_key:
        body = ingest_csv(conn, raw_or_csv, **kwargs) if is_csv else ingest_event(
            conn, raw_or_csv, **kwargs)
        return {"status": 201, "body": body, "replayed": False}

    with _missed_call_write(conn):
        hit = _get_idempotency(conn, idempotency_key, ttl_hours)
        if hit is not None:
            return hit
        body = _ingest_csv(conn, raw_or_csv, atomic=True, **kwargs) if is_csv else _ingest_event(
            conn, raw_or_csv, **kwargs)
        _store_idempotency(conn, idempotency_key, 201, body)
        return {"status": 201, "body": body, "replayed": False}


# ---------------------------------------------------------------------------
# Readers
# ---------------------------------------------------------------------------

def get_call_by_id(conn: sqlite3.Connection, call_id: int) -> Optional[dict]:
    row = conn.execute("SELECT * FROM missed_calls WHERE id = ?", (call_id,)).fetchone()
    return dict(row) if row else None


def get_call(conn: sqlite3.Connection, public_id: str) -> Optional[dict]:
    row = conn.execute(
        "SELECT * FROM missed_calls WHERE public_id = ?", (public_id,)
    ).fetchone()
    return dict(row) if row else None


def call_events(conn: sqlite3.Connection, call_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM call_events WHERE call_id = ? ORDER BY id ASC", (call_id,)
    ).fetchall()
    return [dict(r) for r in rows]


def get_call_detail(conn: sqlite3.Connection, public_id: str) -> Optional[dict]:
    """Read a call, its history and state-dependent options together."""
    conn.execute("SAVEPOINT missed_call_detail")
    try:
        call = get_call(conn, public_id)
        if call is not None:
            call["events"] = call_events(conn, call["id"])
            call["allowed_transitions"] = sorted(CALL_WORKFLOW.allowed_from(call["state"]))
        conn.execute("RELEASE SAVEPOINT missed_call_detail")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK TO SAVEPOINT missed_call_detail")
            conn.execute("RELEASE SAVEPOINT missed_call_detail")
        raise
    return call


# ---------------------------------------------------------------------------
# Queue, claim/assign, outcomes
# ---------------------------------------------------------------------------

def _age_hours(missed_at: str, now: datetime) -> float:
    return max(0.0, (now - _parse_ts(missed_at)).total_seconds() / 3600.0)


def priority_of(urgency_score: float, age_hours: float) -> float:
    """priority = score x age decay. Older calls decay: halves every 24h."""
    return round(
        urgency_score * 2.0 ** (-age_hours / _AGE_DECAY_HALF_LIFE_HOURS), 4
    )


def priority_queue(
    conn: sqlite3.Connection, *, now: Optional[datetime] = None, limit: int = 50
) -> list[dict]:
    """Pending calls ordered by priority (urgency score x age decay)."""
    now = _now_or(now)
    rows = conn.execute(
        "SELECT * FROM missed_calls WHERE state = 'pending' ORDER BY urgency_score DESC, missed_at ASC"
    ).fetchall()
    queue = []
    for r in rows:
        call = dict(r)
        age = _age_hours(call["missed_at"], now)
        call["age_hours"] = round(age, 2)
        call["priority"] = priority_of(call["urgency_score"], age)
        queue.append(call)
    queue.sort(key=lambda c: (-c["priority"], c["missed_at"]))
    return queue[:limit]


def claim_call(
    conn: sqlite3.Connection, public_id: str, assignee: str, actor: str,
    *, expected_assignee: Optional[str] = None,
) -> dict:
    """Claim/assign a pending call to a person. State is unchanged."""
    # Keep legacy callers' observed-state guard; generated forms read under the writer.
    call = get_call(conn, public_id) if expected_assignee is None else None
    now = utcnow_iso()
    with _missed_call_write(conn):
        if expected_assignee is not None:
            call = get_call(conn, public_id)
        if call is None:
            raise KeyError(f"No missed call {public_id!r}.")
        if expected_assignee is not None and (
            call["state"] != "pending" or (call["assigned_to"] or "") != expected_assignee
        ):
            raise CallbackStateChanged("The call assignment changed. Refresh before assigning the call.")
        if call["state"] != "pending":
            raise InvalidTransition(
                f"Only pending calls can be claimed; {public_id} is {call['state']!r}."
            )
        if not assignee or not assignee.strip():
            raise ValidationError({"assignee": "An assignee name is required."})
        updated = conn.execute(
            "UPDATE missed_calls SET assigned_to = ?, updated_at = ? WHERE id = ? AND state = ?",
            (assignee.strip(), now, call["id"], call["state"]),
        )
        if updated.rowcount != 1:
            raise InvalidTransition("The call changed before assignment. Refresh and try again.")
        _record_call_event(
            conn, call["id"], public_id, "call.claimed", actor,
            detail={"assigned_to": assignee.strip()}, created=now, commit=False,
        )
    return get_call(conn, public_id)


class CallbackStateChanged(InvalidTransition):
    """A browser callback form no longer reflects the call's state."""


def log_outcome(
    conn: sqlite3.Connection,
    public_id: str,
    to_state: str,
    actor: str,
    *,
    now: Optional[datetime] = None,
    expected_state: Optional[str] = None,
    expected_assignee: Optional[str] = None,
) -> dict:
    """Record a callback outcome. Enforces the call workflow:

    pending -> attempted -> connected -> booked | lost
    attempted -> lost, connected -> lost, pending -> lost (admin close)
    booked / lost are terminal.
    """
    # Preserve the existing observed-state guard for legacy service callers.
    guarded = expected_state is not None or expected_assignee is not None
    call = None if guarded else get_call(conn, public_id)
    with _missed_call_write(conn):
        if guarded:
            call = get_call(conn, public_id)
        if call is None:
            raise KeyError(f"No missed call {public_id!r}.")
        if expected_state is not None and call["state"] != expected_state:
            raise CallbackStateChanged("The call state changed. Refresh before recording an outcome.")
        if expected_assignee is not None and (call["assigned_to"] or "") != expected_assignee:
            raise CallbackStateChanged("The call assignment changed. Refresh before recording an outcome.")
        CALL_WORKFLOW.check(call["state"], to_state)
        now_iso = _now_or(now).isoformat()
        stamp_updates: dict[str, Any] = {"state": to_state, "updated_at": now_iso}
        if to_state == "attempted" and call["attempted_at"] is None:
            stamp_updates["attempted_at"] = now_iso
        if to_state in ("booked", "lost"):
            stamp_updates["outcome_at"] = now_iso
        sets = ", ".join(f"{k} = ?" for k in stamp_updates)
        updated = conn.execute(
            f"UPDATE missed_calls SET {sets} WHERE id = ? AND state = ?",
            (*stamp_updates.values(), call["id"], call["state"]),
        )
        if updated.rowcount != 1:
            raise InvalidTransition("The call changed before the outcome was recorded. Refresh and try again.")
        _record_call_event(
            conn, call["id"], public_id, f"call.{to_state}", actor,
            from_state=call["state"], to_state=to_state, created=now_iso, commit=False,
        )
    return get_call(conn, public_id)


# ---------------------------------------------------------------------------
# Failure analysis: SLA escalation, ingestion lag
# ---------------------------------------------------------------------------

def sweep_sla(
    conn: sqlite3.Connection,
    *,
    now: Optional[datetime] = None,
    sla_hours: float = 2.0,
    urgency_threshold: float = 0.7,
) -> list[dict]:
    """Escalate high-urgency pending calls older than the SLA.

    Escalated calls are flagged (``escalated = 1``) and a row is written to
    ``owner_notifications`` — a STUB: no real notification is sent anywhere.
    The stub exists so the escalation path is exercised and tested.
    The sweep is idempotent: already-escalated calls are never re-notified.
    """
    now = _now_or(now)
    escalated = []
    pending = conn.execute(
        "SELECT * FROM missed_calls WHERE state = 'pending' AND escalated = 0"
    ).fetchall()
    for r in pending:
        call = dict(r)
        if call["urgency_score"] < urgency_threshold:
            continue
        if _age_hours(call["missed_at"], now) < sla_hours:
            continue
        now_iso = now.isoformat()
        with _missed_call_write(conn):
            claimed = conn.execute(
                """UPDATE missed_calls SET escalated = 1, updated_at = ?
                   WHERE id = ? AND state = 'pending' AND escalated = 0""",
                (now_iso, call["id"]),
            )
            if claimed.rowcount != 1:
                continue
            conn.execute(
                """
                INSERT INTO owner_notifications (call_id, message, status, created_at)
                VALUES (?, ?, 'queued-stub', ?)
                """,
                (
                    call["id"],
                    f"STUB — owner notification for {call['public_id']}: "
                    f"high-urgency missed call ({call['urgency_score']}) from "
                    f"{call['caller_id_masked']} waiting > {sla_hours}h. "
                    f"No real message was sent.",
                    now_iso,
                ),
            )
            _record_call_event(
                conn, call["id"], call["public_id"], "call.escalated", "system",
                to_state="pending", created=now_iso, commit=False,
                detail={"reason": "sla_breach", "sla_hours": sla_hours,
                        "urgency_score": call["urgency_score"]},
            )
        escalated.append(get_call(conn, call["public_id"]))
    return escalated


def ingestion_lag_report(
    conn: sqlite3.Connection, *, now: Optional[datetime] = None,
    max_gap_hours: float = 6.0,
) -> dict:
    """Ingestion-lag alert stub.

    v1 has no live telephony feed, so "ingestion lag" means: the newest
    stored event is older than ``max_gap_hours`` relative to now. A real
    deployment would compare against the feed's heartbeat instead.
    """
    now = _now_or(now)
    row = conn.execute(
        "SELECT MAX(missed_at) AS newest FROM missed_calls"
    ).fetchone()
    newest = row["newest"]
    if newest is None:
        return {"alert": False, "gap_hours": None, "newest_missed_at": None,
                "message": "No calls ingested yet."}
    gap = _age_hours(newest, now)
    alert = gap > max_gap_hours
    return {
        "alert": alert,
        "gap_hours": round(gap, 2),
        "newest_missed_at": newest,
        "message": (
            f"Ingestion feed may be stale: newest event is "
            f"{round(gap, 1)}h old (threshold {max_gap_hours}h)."
            if alert else "Ingestion feed is current."
        ),
    }


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

def _median(values: list[float]) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def dashboard_stats(conn: sqlite3.Connection, *, now: Optional[datetime] = None) -> dict:
    """Dashboard aggregates, computed directly from the database.

    - recovery_rate: booked / total missed calls
    - contact_rate: (currently connected + booked) / total missed calls
    - ever_connected_calls: distinct calls with a recorded connection event
    - ever_connected_rate: ever_connected_calls / total missed calls
    - median_time_to_callback_minutes: median(missed_at -> first attempted)
      over calls with nonnegative elapsed time; attempts with clock skew
      still count toward attempted_calls
    All totals are read from one SQLite snapshot and reconcile with source rows.
    """
    with _dashboard_snapshot(conn):
        return _dashboard_stats(conn)


def dashboard_sections(conn: sqlite3.Connection, *, now: Optional[datetime] = None) -> tuple[dict, dict]:
    """Read operator metrics and ingestion health from the same snapshot."""
    with _dashboard_snapshot(conn):
        return _dashboard_stats(conn), ingestion_lag_report(conn, now=now)


@contextmanager
def _dashboard_snapshot(conn: sqlite3.Connection):
    conn.execute("SAVEPOINT missed_call_dashboard")
    try:
        yield
        conn.execute("RELEASE SAVEPOINT missed_call_dashboard")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK TO SAVEPOINT missed_call_dashboard")
            conn.execute("RELEASE SAVEPOINT missed_call_dashboard")
        raise


def _dashboard_stats(conn: sqlite3.Connection) -> dict:
    by_state = {
        r["state"]: r["c"]
        for r in conn.execute(
            "SELECT state, COUNT(*) AS c FROM missed_calls GROUP BY state"
        ).fetchall()
    }
    total = conn.execute("SELECT COUNT(*) AS c FROM missed_calls").fetchone()["c"]
    booked = by_state.get("booked", 0)
    connected = by_state.get("connected", 0)
    escalated = conn.execute(
        "SELECT COUNT(*) AS c FROM missed_calls WHERE escalated = 1"
    ).fetchone()["c"]

    first_attempts = conn.execute(
        """
        SELECT m.public_id, m.missed_at, MIN(e.created_at) AS first_attempt
        FROM missed_calls m
        JOIN call_events e ON e.call_id = m.id AND e.event_type = 'call.attempted'
        GROUP BY m.id
        """
    ).fetchall()
    ever_connected = conn.execute(
        """
        SELECT COUNT(DISTINCT call_id) AS c
        FROM call_events
        WHERE event_type = 'call.connected'
        """
    ).fetchone()["c"]
    elapsed_minutes = (
        (_parse_ts(r["first_attempt"]) - _parse_ts(r["missed_at"])).total_seconds() / 60.0
        for r in first_attempts
    )
    ttcb = [minutes for minutes in elapsed_minutes if minutes >= 0]

    high_urgency_pending = conn.execute(
        "SELECT COUNT(*) AS c FROM missed_calls WHERE state = 'pending' AND urgency_score >= 0.7"
    ).fetchone()["c"]

    return {
        "total": total,
        "by_state": by_state,
        "booked": booked,
        "escalated": escalated,
        "high_urgency_pending": high_urgency_pending,
        "recovery_rate": round(booked / total, 4) if total else 0.0,
        "contact_rate": round((connected + booked) / total, 4) if total else 0.0,
        "ever_connected_calls": ever_connected,
        "ever_connected_rate": round(ever_connected / total, 4) if total else 0.0,
        "median_time_to_callback_minutes": (
            round(_median(ttcb), 2) if ttcb else None
        ),
        "attempted_calls": len(first_attempts),
    }
