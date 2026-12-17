"""Project Q02 — Estimate Follow-Up Automation: estimate CRUD + lifecycle.

Owns the estimate lifecycle ``draft -> sent -> viewed -> followed_up ->
accepted | declined | expired``: transitions are enforced by ESTIMATE_WORKFLOW
in code, every change writes an ``estimate_events`` audit row (actor, from/to,
timestamps) plus a JSON log line on stdout.

The clock is injectable: every function that touches time accepts an optional
``now``; production callers leave it None (real wall clock), tests pass a
frozen datetime for deterministic cadence/report behavior.

All data is synthetic. Customer names are invented fixtures; the outbox is
not a mail server (see cadence.py).
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional

from .db import utcnow_iso
from .validation import SERVICES, ValidationError
from .workflow import ESTIMATE_WORKFLOW, InvalidTransition, OPEN_ESTIMATE_STATES

MAX_NAME_LEN = 120
MAX_NOTES_LEN = 2000
MAX_ESTIMATOR_LEN = 80
MAX_AMOUNT_CENTS = (1 << 63) - 1

# Decline reasons are a closed set so win/loss reporting can group them.
DECLINE_REASONS = (
    "price",
    "timing",
    "chose_competitor",
    "scope",
    "no_response",
    "other",
)

# Timestamp stamped when an estimate first enters each state.
_STATE_STAMPS = {
    "sent": "sent_at",
    "viewed": "viewed_at",
    "accepted": "accepted_at",
    "declined": "declined_at",
    "expired": "expired_at",
}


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


def _age_days(since_iso: str, now: datetime) -> float:
    return max(0.0, (now - _parse_ts(since_iso)).total_seconds() / 86400.0)


# ---------------------------------------------------------------------------
# Audit events
# ---------------------------------------------------------------------------

def _insert_estimate_event(
    conn: sqlite3.Connection, estimate_id: int, event_type: str, actor: str,
    from_state: Optional[str], to_state: Optional[str],
    detail: Optional[dict[str, Any]], created: str,
) -> int:
    detail_json = json.dumps(detail, sort_keys=True) if detail is not None else None
    cur = conn.execute(
        """
        INSERT INTO estimate_events
            (estimate_id, event_type, actor, from_state, to_state, detail, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (estimate_id, event_type, actor, from_state, to_state, detail_json, created),
    )
    return cur.lastrowid


def _log_estimate_event(
    event_id: int, estimate_id: int, public_id: str, event_type: str, actor: str,
    from_state: Optional[str], to_state: Optional[str],
    detail: Optional[dict[str, Any]], created: str,
) -> None:
    print(
        json.dumps(
            {
                "ts": created,
                "event": event_type,
                "event_id": event_id,
                "estimate_id": estimate_id,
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


def _record_estimate_event(
    conn: sqlite3.Connection,
    estimate_id: int,
    public_id: str,
    event_type: str,
    actor: str,
    from_state: Optional[str] = None,
    to_state: Optional[str] = None,
    detail: Optional[dict[str, Any]] = None,
    created: Optional[str] = None,
) -> int:
    created = created or utcnow_iso()
    event_id = _insert_estimate_event(
        conn, estimate_id, event_type, actor, from_state, to_state, detail, created,
    )
    conn.commit()
    _log_estimate_event(
        event_id, estimate_id, public_id, event_type, actor, from_state, to_state, detail, created,
    )
    return event_id


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def normalize_estimate(raw: Mapping[str, Any]) -> dict:
    """Validate and normalize an estimate payload. Raises ValidationError."""
    errors: dict[str, str] = {}
    if not isinstance(raw, Mapping):
        raise ValidationError({"estimate": "Estimate must be an object."})

    customer_name = str(raw.get("customer_name") or "").strip()
    if not customer_name:
        errors["customer_name"] = "A (synthetic) customer name is required."
    elif len(customer_name) > MAX_NAME_LEN:
        errors["customer_name"] = f"Must be at most {MAX_NAME_LEN} characters."

    service_type = str(raw.get("service_type") or "").strip().lower()
    if service_type not in SERVICES:
        errors["service_type"] = f"Must be one of: {', '.join(SERVICES)}."

    estimator = str(raw.get("estimator") or "").strip()
    if not estimator:
        errors["estimator"] = "An estimator label is required."
    elif len(estimator) > MAX_ESTIMATOR_LEN:
        errors["estimator"] = f"Must be at most {MAX_ESTIMATOR_LEN} characters."

    amount_input = raw.get("amount_cents")
    try:
        if type(amount_input) is int:
            amount_cents = amount_input
        elif isinstance(amount_input, str) and re.fullmatch(r"[+-]?[0-9]+", amount_input.strip()):
            amount_cents = int(amount_input)
        else:
            raise ValueError("not an integer amount")
    except ValueError:
        errors["amount_cents"] = "Must be a positive integer number of cents."
        amount_cents = None
    else:
        if amount_cents <= 0:
            errors["amount_cents"] = "Must be greater than zero."
        elif amount_cents > MAX_AMOUNT_CENTS:
            errors["amount_cents"] = f"Must not exceed {MAX_AMOUNT_CENTS} cents."

    notes = raw.get("notes", "")
    if notes is None:
        notes = ""
    elif not isinstance(notes, str):
        errors["notes"] = "Must be a string when provided."
    elif len(notes) > MAX_NOTES_LEN:
        errors["notes"] = f"Must be at most {MAX_NOTES_LEN} characters."

    if errors:
        raise ValidationError(errors)

    return {
        "customer_name": customer_name,
        "service_type": service_type,
        "estimator": estimator,
        "amount_cents": amount_cents,
        "notes": notes,
    }


def validate_decline(reason: Any, note: Any) -> dict:
    errors: dict[str, str] = {}
    reason = str(reason or "").strip().lower()
    if reason not in DECLINE_REASONS:
        errors["decline_reason"] = f"Must be one of: {', '.join(DECLINE_REASONS)}."
    note = (note or "")
    if note is None:
        note = ""
    if not isinstance(note, str):
        errors["decline_note"] = "Must be a string when provided."
    elif len(note) > MAX_NOTES_LEN:
        errors["decline_note"] = f"Must be at most {MAX_NOTES_LEN} characters."
    if errors:
        raise ValidationError(errors)
    return {"decline_reason": reason, "decline_note": note}


# ---------------------------------------------------------------------------
# CRUD + lifecycle
# ---------------------------------------------------------------------------

def create_estimate(
    conn: sqlite3.Connection,
    raw: Mapping[str, Any],
    *,
    actor: str = "api",
    now: Optional[datetime] = None,
) -> dict:
    """Create an estimate in ``draft``. Raises ValidationError on bad input."""
    with _estimate_write(conn):
        estimate, event = _insert_draft_estimate(conn, raw, actor=actor, now=now)
    _log_estimate_event(*event)
    return estimate


@contextmanager
def _estimate_write(conn: sqlite3.Connection):
    nested = conn.in_transaction
    # Serialize standalone writers before they read state or a replay key.
    conn.execute("SAVEPOINT estimate_write" if nested else "BEGIN IMMEDIATE")
    try:
        yield
        if nested:
            conn.execute("RELEASE SAVEPOINT estimate_write")
        else:
            conn.commit()
    except BaseException:
        if conn.in_transaction:
            if nested:
                conn.execute("ROLLBACK TO SAVEPOINT estimate_write")
                conn.execute("RELEASE SAVEPOINT estimate_write")
            else:
                conn.rollback()
        raise


def _insert_draft_estimate(
    conn: sqlite3.Connection,
    raw: Mapping[str, Any],
    *,
    actor: str = "api",
    now: Optional[datetime] = None,
):
    cleaned = normalize_estimate(raw)  # raises; nothing stored
    now_iso = _now_or(now).isoformat()
    cur = conn.execute(
        """
        INSERT INTO estimates
            (public_id, customer_name, service_type, estimator, amount_cents,
             state, notes, created_at, updated_at)
        VALUES ('pending', ?, ?, ?, ?, 'draft', ?, ?, ?)
        """,
        (
            cleaned["customer_name"], cleaned["service_type"], cleaned["estimator"],
            cleaned["amount_cents"], cleaned["notes"], now_iso, now_iso,
        ),
    )
    estimate_id = cur.lastrowid
    public_id = f"EST-{estimate_id:06d}"
    conn.execute("UPDATE estimates SET public_id = ? WHERE id = ?", (public_id, estimate_id))
    detail = {
        "customer_name": cleaned["customer_name"],
        "service_type": cleaned["service_type"],
        "amount_cents": cleaned["amount_cents"],
    }
    event_id = _insert_estimate_event(
        conn, estimate_id, "estimate.created", actor, None, "draft", detail, now_iso,
    )
    return get_estimate(conn, public_id), (
        event_id, estimate_id, public_id, "estimate.created", actor, None, "draft", detail, now_iso,
    )


def get_estimate_by_id(conn: sqlite3.Connection, estimate_id: int) -> Optional[dict]:
    row = conn.execute("SELECT * FROM estimates WHERE id = ?", (estimate_id,)).fetchone()
    return dict(row) if row else None


def get_estimate(conn: sqlite3.Connection, public_id: str) -> Optional[dict]:
    row = conn.execute(
        "SELECT * FROM estimates WHERE public_id = ?", (public_id,)
    ).fetchone()
    return dict(row) if row else None


def list_estimates(conn: sqlite3.Connection, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM estimates ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    return [dict(r) for r in rows]


def estimate_events(conn: sqlite3.Connection, estimate_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM estimate_events WHERE estimate_id = ? ORDER BY id ASC",
        (estimate_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_estimate_detail(
    conn: sqlite3.Connection, public_id: str, *, include_outbox: bool = False,
) -> Optional[tuple[dict, list[dict], list[dict]]]:
    """Read the estimate, its events and optional bounded outbox consistently."""
    conn.execute("SAVEPOINT estimate_detail")
    try:
        estimate = get_estimate(conn, public_id)
        detail = None
        if estimate is not None:
            events = estimate_events(conn, estimate["id"])
            outbox = []
            if include_outbox:
                outbox = [dict(row) for row in conn.execute(
                    "SELECT * FROM estimate_outbox WHERE estimate_id = ? ORDER BY id ASC LIMIT ?",
                    (estimate["id"], 100),
                ).fetchall()]
            detail = (estimate, events, outbox)
        conn.execute("RELEASE SAVEPOINT estimate_detail")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK TO SAVEPOINT estimate_detail")
            conn.execute("RELEASE SAVEPOINT estimate_detail")
        raise
    return detail


class EstimateStateChanged(ValueError):
    """An operator form no longer reflects the current estimate state."""


def transition_estimate(
    conn: sqlite3.Connection,
    public_id: str,
    to_state: str,
    actor: str,
    *,
    expected_state: Optional[str] = None,
    decline_reason: Any = None,
    decline_note: Any = None,
    now: Optional[datetime] = None,
) -> dict:
    """Move an estimate through the lifecycle.

    Enforces ESTIMATE_WORKFLOW in code; illegal moves raise InvalidTransition
    and change nothing. Moving to ``declined`` requires a valid
    ``decline_reason``. Each transition stamps the relevant *_at column and
    writes an actor-stamped audit event.
    """
    with _estimate_write(conn):
        estimate = get_estimate(conn, public_id)
        if estimate is None:
            raise KeyError(f"No estimate {public_id!r}.")
        if expected_state is not None and estimate["state"] != expected_state:
            raise EstimateStateChanged("Estimate state changed. Refresh before applying a transition.")
        ESTIMATE_WORKFLOW.check(estimate["state"], to_state)

        decline: dict[str, str] = {}
        if to_state == "declined":
            decline = validate_decline(decline_reason, decline_note)

        now_iso = _now_or(now).isoformat()
        updates: dict[str, Any] = {"state": to_state, "updated_at": now_iso}
        stamp = _STATE_STAMPS.get(to_state)
        if stamp:
            updates[stamp] = now_iso
        updates.update(decline)
        sets = ", ".join(f"{k} = ?" for k in updates)
        conn.execute(
            f"UPDATE estimates SET {sets} WHERE id = ?",
            (*updates.values(), estimate["id"]),
        )
        event_type = f"estimate.{to_state}"
        detail = {"decline_reason": decline.get("decline_reason")} if decline else None
        event_id = _insert_estimate_event(
            conn, estimate["id"], event_type, actor, estimate["state"], to_state, detail, now_iso,
        )
        updated = get_estimate(conn, public_id)

    _log_estimate_event(
        event_id, estimate["id"], public_id, event_type, actor,
        estimate["state"], to_state, detail, now_iso,
    )
    return updated


def set_unsubscribed(
    conn: sqlite3.Connection, public_id: str, actor: str,
    *, now: Optional[datetime] = None,
) -> dict:
    """Opt a customer out of follow-ups. A stop rule: unsubscribed estimates
    are excluded from every cadence run, in any state. Repeated requests
    return the existing opt-out without recording another state change."""
    now_iso = _now_or(now).isoformat()
    event_type = "estimate.unsubscribed"
    detail = {"stops_cadence": True}
    with _estimate_write(conn):
        estimate = get_estimate(conn, public_id)
        if estimate is None:
            raise KeyError(f"No estimate {public_id!r}.")
        if estimate["unsubscribed"]:
            return estimate
        conn.execute(
            "UPDATE estimates SET unsubscribed = 1, updated_at = ? WHERE id = ?",
            (now_iso, estimate["id"]),
        )
        event_id = _insert_estimate_event(
            conn, estimate["id"], event_type, actor, None, None, detail, now_iso,
        )
        updated = get_estimate(conn, public_id)
    _log_estimate_event(
        event_id, estimate["id"], public_id, event_type, actor, None, None, detail, now_iso,
    )
    return updated


# ---------------------------------------------------------------------------
# Idempotency wrapper for the create API
# ---------------------------------------------------------------------------

def _get_idempotency(conn: sqlite3.Connection, key: str, ttl_hours: int) -> Optional[dict]:
    row = conn.execute(
        "SELECT response_status, response_body, created_at FROM estimate_idempotency_keys WHERE key = ?",
        (key,),
    ).fetchone()
    if row is None:
        return None
    created = _parse_ts(row["created_at"])
    if _now_or(None) - created > timedelta(hours=ttl_hours):
        conn.execute("DELETE FROM estimate_idempotency_keys WHERE key = ?", (key,))
        return None
    return {
        "status": row["response_status"],
        "body": json.loads(row["response_body"]),
        "replayed": True,
    }


def _store_idempotency(conn: sqlite3.Connection, key: str, status: int, body: dict) -> None:
    conn.execute(
        """
        INSERT INTO estimate_idempotency_keys
            (key, response_status, response_body, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (key, status, json.dumps(body, sort_keys=True), utcnow_iso()),
    )


def create_with_idempotency(
    conn: sqlite3.Connection,
    raw: Mapping[str, Any],
    *,
    idempotency_key: Optional[str] = None,
    ttl_hours: int = 72,
    **kwargs: Any,
) -> dict:
    """Idempotent estimate creation: a repeated key replays the original
    response without creating a duplicate estimate."""
    if not idempotency_key:
        estimate = create_estimate(conn, raw, **kwargs)
        body = {"public_id": estimate["public_id"], "state": estimate["state"]}
        return {"status": 201, "body": body, "replayed": False}

    with _estimate_write(conn):
        hit = _get_idempotency(conn, idempotency_key, ttl_hours)
        if hit is not None:
            return hit
        estimate, event = _insert_draft_estimate(conn, raw, **kwargs)
        body = {"public_id": estimate["public_id"], "state": estimate["state"]}
        _store_idempotency(conn, idempotency_key, 201, body)
    _log_estimate_event(*event)
    return {"status": 201, "body": body, "replayed": False}


# ---------------------------------------------------------------------------
# Render context (shared by the cadence scheduler)
# ---------------------------------------------------------------------------

def format_amount(amount_cents: int) -> str:
    whole, cents = divmod(abs(amount_cents), 100)
    sign = "-" if amount_cents < 0 else ""
    return f"${sign}{whole:,}.{cents:02d}"


def template_context(estimate: Mapping[str, Any]) -> dict:
    """Variable context a rendered follow-up gets for one estimate."""
    return {
        "estimate_id": estimate["public_id"],
        "customer_name": estimate["customer_name"],
        "service_type": estimate["service_type"],
        "amount": format_amount(estimate["amount_cents"]),
        "estimator": estimate["estimator"],
    }
