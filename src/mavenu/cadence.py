"""Project Q02 — follow-up cadence scheduler.

This is the honest core of the "automation": given the current time (an
injectable clock) and a set of configurable cadence rules (step N is due
``days_after_sent`` days after the estimate went out), the scheduler
computes which follow-ups are due, renders each one through the versioned
template engine, and writes exactly one row per (estimate, step) into the
outbox queue.

v1 sends NOTHING. A follow-up reaches the customer only through a
``MessageAdapter``; the bundled adapter is a stub that writes a send-log
row. The adapter protocol is the seam where a real provider (SMTP,
Twilio, etc.) would plug in later — and where CAN-SPAM/TCPA review would
be required before any real message goes out (see SECURITY.md).

Failure analysis implemented here:
- Double-sending: outbox rows carry an idempotency key
  ``est:<estimate_id>:step:<step_index>`` with a UNIQUE constraint, so a
  scheduler replay can never queue the same step twice. The transition of
  the estimate to ``followed_up`` only happens for steps that were
  actually queued.
- Clock changes: all timestamps are stored and compared in UTC; local-time
  rendering is a presentation concern only. Computation never depends on
  the server's local timezone.
- Template with wrong variables: render-time validation raises
  TemplateRenderError; the scheduler records a ``followup.skipped`` event
  and moves on (fail closed) instead of queueing a broken message.
- Stop rules: accepted / declined / expired / unsubscribed estimates are
  never queued, whatever the rules say.
"""
from __future__ import annotations

import json
import math
import sqlite3
import sys
from datetime import datetime, timezone
from typing import Any, Mapping, Optional, Protocol

from . import templates as template_service
from .estimates import (
    _age_days, _estimate_write, _insert_estimate_event, _log_estimate_event,
    _parse_ts, get_estimate_by_id, template_context,
)
from .validation import ValidationError
from .workflow import ESTIMATE_WORKFLOW, OPEN_ESTIMATE_STATES

EXPIRY_DAYS_DEFAULT = 30


def _now_or(now: Optional[datetime]) -> datetime:
    return now if now is not None else datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Cadence rules (configurable schedule)
# ---------------------------------------------------------------------------

def list_rules(conn: sqlite3.Connection, *, active_only: bool = True) -> list[dict]:
    where = "WHERE is_active = 1" if active_only else ""
    rows = conn.execute(
        f"SELECT * FROM cadence_rules {where} ORDER BY step_index ASC"
    ).fetchall()
    return [dict(r) for r in rows]


def replace_rules(
    conn: sqlite3.Connection,
    rules: list[Mapping[str, Any]],
    *,
    actor: str = "api",
    now: Optional[datetime] = None,
) -> list[dict]:
    """Replace the whole active rule set with ``rules``.

    Each rule: ``{"step_index": int >= 1, "days_after_sent": finite float >= 0,
    "template_name": str}``. Step indexes must be unique and start at 1
    with no gaps. Old rules are deactivated (history preserved), and the
    new set becomes active atomically.
    """
    if not isinstance(rules, list) or not rules:
        raise ValidationError({"rules": "Provide a non-empty list of rules."})
    errors: dict[str, str] = {}
    seen: set[int] = set()
    cleaned: list[dict] = []
    for i, raw in enumerate(rules):
        if not isinstance(raw, Mapping):
            errors[f"rules[{i}]"] = "Each rule must be an object."
            continue
        try:
            step_index = int(raw.get("step_index"))
        except (TypeError, ValueError, OverflowError):
            errors[f"rules[{i}].step_index"] = "Must be an integer >= 1."
            step_index = None
        else:
            if step_index < 1:
                errors[f"rules[{i}].step_index"] = "Must be an integer >= 1."
        try:
            days = float(raw.get("days_after_sent"))
        except (TypeError, ValueError, OverflowError):
            errors[f"rules[{i}].days_after_sent"] = "Must be a finite number >= 0."
            days = None
        else:
            if not math.isfinite(days) or days < 0:
                errors[f"rules[{i}].days_after_sent"] = "Must be a finite number >= 0."
        template_name = str(raw.get("template_name") or "").strip()
        if not template_name:
            errors[f"rules[{i}].template_name"] = "A template name is required."
        elif template_service.get_template(conn, template_name) is None:
            errors[f"rules[{i}].template_name"] = (
                f"No active template named {template_name!r}."
            )
        if step_index is not None:
            if step_index in seen:
                errors[f"rules[{i}].step_index"] = "Step indexes must be unique."
            seen.add(step_index)
        if step_index is not None and days is not None and template_name and not errors:
            cleaned.append(
                {"step_index": step_index, "days_after_sent": days,
                 "template_name": template_name}
            )
    if sorted(seen) != list(range(1, len(seen) + 1)):
        errors["rules"] = "Step indexes must start at 1 with no gaps."
    if errors:
        raise ValidationError(errors)

    now_iso = _now_or(now).isoformat()
    with _estimate_write(conn):
        conn.execute("UPDATE cadence_rules SET is_active = 0 WHERE is_active = 1")
        for rule in cleaned:
            conn.execute(
                """
                INSERT INTO cadence_rules
                    (step_index, days_after_sent, template_name, is_active, created_at)
                VALUES (?, ?, ?, 1, ?)
                """,
                (rule["step_index"], rule["days_after_sent"], rule["template_name"], now_iso),
            )
        result = list_rules(conn)
    print(
        json.dumps(
            {
                "ts": now_iso,
                "event": "cadence.rules_replaced",
                "actor": actor,
                "rules": cleaned,
            },
            sort_keys=True,
        ),
        file=sys.stdout,
        flush=True,
    )
    return result


# ---------------------------------------------------------------------------
# The scheduler
# ---------------------------------------------------------------------------

def _outbox_key(estimate_id: int, step_index: int) -> str:
    return f"est:{estimate_id}:step:{step_index}"


def _step_already_queued(conn: sqlite3.Connection, estimate_id: int, step_index: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM estimate_outbox WHERE idempotency_key = ?",
        (_outbox_key(estimate_id, step_index),),
    ).fetchone()
    return row is not None


def _open_estimates(conn: sqlite3.Connection) -> list[dict]:
    placeholders = ",".join("?" for _ in OPEN_ESTIMATE_STATES)
    rows = conn.execute(
        f"""
        SELECT * FROM estimates
        WHERE state IN ({placeholders})
          AND unsubscribed = 0
          AND sent_at IS NOT NULL
        ORDER BY id ASC
        """,
        tuple(sorted(OPEN_ESTIMATE_STATES)),
    ).fetchall()
    return [dict(r) for r in rows]


def run_cadence(
    conn: sqlite3.Connection, *, now: Optional[datetime] = None, actor: str = "system"
) -> dict:
    """Compute due follow-ups and queue them in the outbox.

    For every open (sent/viewed/followed_up), non-unsubscribed estimate,
    every active rule step whose ``days_after_sent`` has elapsed and that
    has not been queued before gets one rendered outbox row. The estimate
    moves to ``followed_up`` on the first queued step. Scheduler replays
    are idempotent: the UNIQUE idempotency key means a second run queues
    nothing new.

    Returns ``{"queued": [...], "skipped": [...]}`` where each entry names
    the estimate, step, and (for skips) the reason.
    """
    now = _now_or(now)
    now_iso = now.isoformat()
    rules = list_rules(conn)
    queued: list[dict] = []
    skipped: list[dict] = []

    for candidate in _open_estimates(conn):
        for rule in rules:
            if _age_days(candidate["sent_at"], now) < rule["days_after_sent"]:
                continue
            with _estimate_write(conn):
                outcome = _schedule_step(conn, candidate["id"], rule, now, now_iso, actor)
            if outcome is None:
                continue
            status, result, event = outcome
            (queued if status == "queued" else skipped).append(result)
            _log_estimate_event(*event)
    return {"queued": queued, "skipped": skipped}


def _schedule_step(conn, estimate_id, rule, now, now_iso, actor):
    estimate = get_estimate_by_id(conn, estimate_id)
    if (
        estimate is None
        or estimate["state"] not in OPEN_ESTIMATE_STATES
        or estimate["unsubscribed"]
        or not estimate["sent_at"]
        or _age_days(estimate["sent_at"], now) < rule["days_after_sent"]
        or _step_already_queued(conn, estimate_id, rule["step_index"])
    ):
        return None

    public_id, state, step = estimate["public_id"], estimate["state"], rule["step_index"]
    result = {"public_id": public_id, "step_index": step}
    detail = {"step_index": step, "template_name": rule["template_name"]}
    try:
        rendered = template_service.render_template(
            conn, rule["template_name"], template_context(estimate)
        )
    except template_service.TemplateRenderError as exc:
        status, event_type = "skipped", "estimate.followup_skipped"
        from_state, to_state = None, None
        result["reason"] = detail["reason"] = str(exc)
    else:
        key = _outbox_key(estimate_id, step)
        cur = conn.execute(
            """
            INSERT INTO estimate_outbox
                (idempotency_key, estimate_id, template_name, template_version,
                 step_index, scheduled_for, status, recipient_label,
                 subject, body, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)
            ON CONFLICT(idempotency_key) DO NOTHING
            """,
            (
                key, estimate_id, rendered["name"], rendered["version"], step, now_iso,
                f"synthetic-customer:{public_id}", rendered["subject"], rendered["body"], now_iso,
            ),
        )
        if cur.rowcount == 0:
            return None
        outbox_id = cur.lastrowid
        conn.execute(
            """
            UPDATE estimates
            SET state = 'followed_up', followup_count = followup_count + 1,
                last_followup_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (now_iso, now_iso, estimate_id),
        )
        status, event_type = "queued", "estimate.followup_queued"
        from_state, to_state = state, "followed_up"
        result["outbox_id"] = outbox_id
        detail.update(template_version=rendered["version"], outbox_id=outbox_id, idempotency_key=key)

    event_id = _insert_estimate_event(
        conn, estimate_id, event_type, actor, from_state, to_state, detail, now_iso,
    )
    return status, result, (
        event_id, estimate_id, public_id, event_type, actor, from_state, to_state, detail, now_iso,
    )


# ---------------------------------------------------------------------------
# Expiry sweep: estimates that aged out without a decision
# ---------------------------------------------------------------------------

def sweep_expired(
    conn: sqlite3.Connection, *,
    now: Optional[datetime] = None,
    expiry_days: float = EXPIRY_DAYS_DEFAULT,
    actor: str = "system",
) -> list[dict]:
    """Move open estimates older than ``expiry_days`` (since sent) to expired.

    Idempotent: already-expired estimates are untouched, and every move is
    an actor-stamped audit event.
    """
    now = _now_or(now)
    now_iso = now.isoformat()
    expired = []
    for candidate in _open_estimates(conn):
        if _age_days(candidate["sent_at"], now) < expiry_days:
            continue
        with _estimate_write(conn):
            estimate = get_estimate_by_id(conn, candidate["id"])
            if (
                estimate is None
                or estimate["state"] not in OPEN_ESTIMATE_STATES
                or estimate["unsubscribed"]
                or not estimate["sent_at"]
                or _age_days(estimate["sent_at"], now) < expiry_days
            ):
                continue
            ESTIMATE_WORKFLOW.check(estimate["state"], "expired")
            conn.execute(
                "UPDATE estimates SET state = 'expired', expired_at = ?, updated_at = ? WHERE id = ?",
                (now_iso, now_iso, estimate["id"]),
            )
            detail = {"reason": "expiry_sweep", "expiry_days": expiry_days}
            event_id = _insert_estimate_event(
                conn, estimate["id"], "estimate.expired", actor, estimate["state"], "expired",
                detail, now_iso,
            )
            updated = get_estimate_by_id(conn, estimate["id"])
        _log_estimate_event(
            event_id, estimate["id"], estimate["public_id"], "estimate.expired", actor,
            estimate["state"], "expired", detail, now_iso,
        )
        expired.append(updated)
    return expired


# ---------------------------------------------------------------------------
# Outbox flushing through the message adapter (stub in v1)
# ---------------------------------------------------------------------------

class MessageAdapter(Protocol):
    """Seam for a real send provider. v1 ships only the stub."""

    name: str

    def send(self, recipient_label: str, subject: str, body: str) -> dict:
        """Attempt delivery. Returns a dict with at least a 'status' key."""
        ...


class StubMessageAdapter:
    """v1 adapter: records a send-log row, delivers nothing anywhere.

    There is deliberately no code path here that touches a network: the
    stub's entire job is to prove the outbox -> adapter -> send-log path
    is exercised while sending nothing.
    """

    name = "stub"

    def send(self, recipient_label: str, subject: str, body: str) -> dict:
        return {
            "status": "stub-logged",
            "recipient_label": recipient_label,
            "note": "STUB — no message was sent anywhere.",
        }


def outbox(conn: sqlite3.Connection, *, status: Optional[str] = None,
           limit: int = 100) -> list[dict]:
    if status:
        rows = conn.execute(
            "SELECT * FROM estimate_outbox WHERE status = ? ORDER BY id ASC LIMIT ?",
            (status, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM estimate_outbox ORDER BY id ASC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def outbox_suppression_labels(
    conn: sqlite3.Connection, rows: list[dict], *, events: Optional[list[dict]] = None,
) -> dict[int, str]:
    """Resolve browser-only labels from matching durable local audit evidence."""
    labels = {
        "unsubscribed": "Customer opted out.",
        "estimate_not_open": "Estimate is no longer open.",
    }
    candidates = {
        row["id"]: row["estimate_id"] for row in rows
        if row["status"] == "failed" and row["sent_at"] is None
    }
    if not candidates:
        return {}
    placeholders = ",".join("?" for _ in candidates)
    attempts = {
        row["outbox_id"] for row in conn.execute(
            f"SELECT outbox_id FROM send_log WHERE outbox_id IN ({placeholders})",
            tuple(candidates),
        )
    }
    if events is None:
        estimate_ids = sorted(set(candidates.values()))
        placeholders = ",".join("?" for _ in estimate_ids)
        events = [dict(row) for row in conn.execute(
            f"""SELECT estimate_id, event_type, detail FROM estimate_events
                WHERE event_type = 'estimate.followup_suppressed'
                  AND estimate_id IN ({placeholders}) ORDER BY id""",
            estimate_ids,
        )]
    result = {}
    for event in events:
        if event["event_type"] != "estimate.followup_suppressed":
            continue
        try:
            detail = json.loads(event["detail"] or "null")
        except (TypeError, ValueError):
            continue
        if not isinstance(detail, dict):
            continue
        outbox_id, reason = detail.get("outbox_id"), detail.get("reason")
        if (type(outbox_id) is int and isinstance(reason, str)
                and outbox_id not in attempts
                and candidates.get(outbox_id) == event["estimate_id"]
                and reason in labels):
            result[outbox_id] = labels[reason]
    return result


def send_log(conn: sqlite3.Connection, limit: int = 100) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM send_log ORDER BY id ASC LIMIT ?", (limit,)
    ).fetchall()
    return [dict(r) for r in rows]


def read_outbox(
    conn: sqlite3.Connection, *, operator_view: bool = False,
) -> tuple[list[dict], list[dict], dict[int, str], list[dict]]:
    """Read queue and attempts from a single snapshot; include operator context on request."""
    conn.execute("SAVEPOINT estimate_outbox_read")
    try:
        rows = outbox(conn)
        log = send_log(conn)
        suppressed = outbox_suppression_labels(conn, rows) if operator_view else {}
        rules = list_rules(conn) if operator_view else []
        conn.execute("RELEASE SAVEPOINT estimate_outbox_read")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK TO SAVEPOINT estimate_outbox_read")
            conn.execute("RELEASE SAVEPOINT estimate_outbox_read")
        raise
    return rows, log, suppressed, rules


def flush_outbox(
    conn: sqlite3.Connection,
    adapter: Optional[MessageAdapter] = None,
    *,
    now: Optional[datetime] = None,
) -> list[dict]:
    """Flush eligible queued rows; suppress rows blocked by current stop rules.

    Save the send log and outbox status together per row. The shipped
    adapter is a synthetic bookkeeping stub: it sends nothing. This local
    transaction cannot undo external delivery by a real adapter.
    """
    adapter = adapter or StubMessageAdapter()
    now_iso = _now_or(now).isoformat()
    flushed = []
    for candidate in outbox(conn, status="queued"):
        suppression_event = None
        with _estimate_write(conn):
            row = conn.execute(
                """
                SELECT o.*, e.public_id, e.state, e.unsubscribed
                FROM estimate_outbox o JOIN estimates e ON e.id = o.estimate_id
                WHERE o.id = ? AND o.status = 'queued'
                """,
                (candidate["id"],),
            ).fetchone()
            if row is None:
                continue
            if row["unsubscribed"] or row["state"] not in OPEN_ESTIMATE_STATES:
                conn.execute(
                    "UPDATE estimate_outbox SET status = 'failed' WHERE id = ?",
                    (row["id"],),
                )
                event_type = "estimate.followup_suppressed"
                reason = "unsubscribed" if row["unsubscribed"] else "estimate_not_open"
                detail = {"outbox_id": row["id"], "reason": reason, "state": row["state"]}
                event_id = _insert_estimate_event(
                    conn, row["estimate_id"], event_type, "system", None, None, detail, now_iso,
                )
                suppression_event = (
                    event_id, row["estimate_id"], row["public_id"], event_type,
                    "system", None, None, detail, now_iso,
                )
            else:
                result = adapter.send(row["recipient_label"], row["subject"], row["body"])
                status = str(result.get("status", "unknown"))
                conn.execute(
                    "UPDATE estimate_outbox SET status = 'sent', sent_at = ? WHERE id = ?",
                    (now_iso, row["id"]),
                )
                conn.execute(
                    """
                    INSERT INTO send_log (outbox_id, adapter, status, detail, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (row["id"], adapter.name, status,
                     json.dumps(result, sort_keys=True, default=str), now_iso),
                )
        if suppression_event is not None:
            _log_estimate_event(*suppression_event)
        else:
            flushed.append({"outbox_id": row["id"], "adapter": adapter.name,
                            "status": status})
    return flushed
