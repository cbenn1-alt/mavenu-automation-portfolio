"""Project Q03 — attribution: bookings traced to reactivation touches.

Method: a deterministic holdout split divides scored customers into a
``treated`` group (eligible for win-back touches) and a ``control`` group
(no touches). Over an attribution window we count:

  treated_returned = treated customers with >= 1 *traced* reactivation
                     booking in the window. A booking is "traced" when it
                     carries ``booking_source='reactivation'`` AND the
                     customer has a SENT touch dated on or before the job.
  control_returned = control customers with >= 1 booking in the window
                     explicitly recorded with booking_source='organic'.

  lift = treated_return_rate - control_return_rate,
  with a Wald 95% confidence interval.

The split is deterministic per (run_name, public_id) via SHA-256, so the
same customers always land in the same group — replays of the analysis
produce identical numbers (tested).

EVERYTHING HERE RUNS ON SYNTHETIC DATA. The report carries an explicit
label saying the lift and interval are a synthetic-data illustration of
the arithmetic, never a measured campaign result. Presenting these
numbers as real marketing performance would be dishonest (see
SECURITY.md and README.md).
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import sys
from datetime import datetime, timezone
from typing import Optional, Sequence

from .db import utcnow_iso
from .validation import ValidationError

SYNTHETIC_LABEL = (
    "SYNTHETIC-DATA ILLUSTRATION: every customer, job, touch, and booking "
    "below is fabricated fixture data. The lift and confidence interval "
    "demonstrate the attribution arithmetic only; they are NOT a measured "
    "campaign result."
)

Z_95 = 1.96  # two-sided 95% normal quantile (Wald interval)


def _now_iso(now: Optional[datetime]) -> str:
    return (now or datetime.now(timezone.utc)).isoformat()


def holdout_run_name(value: object) -> str:
    if not isinstance(value, str) or not (name := value.strip()):
        raise ValidationError({"run_name": "Provide a nonblank run name."})
    return name


def holdout_customer_ids(value: object) -> Optional[list[int]]:
    if value is None:
        return None
    if not isinstance(value, list) or any(
        type(customer_id) is not int or not 0 < customer_id <= (2**63 - 1)
        for customer_id in value
    ):
        raise ValidationError({"customer_ids": "Provide a list of positive integer customer IDs."})
    return value


def holdout_fraction(value: object) -> float:
    """Validate a browser/API percentage and convert it to a split fraction."""
    try:
        if type(value) not in (int, float, str):
            raise TypeError
        fraction = float(value) / 100.0
        if not 0.0 < fraction < 1.0:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ValidationError({"holdout_pct": "Enter a percentage greater than 0 and less than 100."}) from None
    return fraction


def split_holdout(
    conn: sqlite3.Connection,
    run_name: str,
    customer_ids: Sequence[int],
    *,
    holdout_pct: float = 0.20,
    seed: str = "q03-holdout-v1",
    actor: str = "system",
    now: Optional[datetime] = None,
) -> list[dict]:
    """Assign customers to treated/control groups deterministically.

    ``digest = sha256(f"{seed}:{run_name}:{public_id}")``; the customer is
    control when ``digest mod 1000 < holdout_pct * 1000``, else treated.
    Existing assignments for ``run_name`` are replaced (analysis runs are
    re-runnable; the split itself is deterministic so replacing is a no-op
    in content). Assignments are persisted to ``reactivation_holdouts``.
    """
    if not run_name.strip():
        raise ValueError("run_name is required")
    if not (0.0 < holdout_pct < 1.0):
        raise ValueError("holdout_pct must be between 0 and 1 (exclusive)")
    now_iso = _now_iso(now)
    name = run_name.strip()
    unique_ids = sorted(set(customer_ids))
    threshold = int(holdout_pct * 1000)
    assignments: list[dict] = []
    caller_transaction = conn.in_transaction
    conn.execute("SAVEPOINT reactivation_holdout_replace")
    try:
        conn.execute("DELETE FROM reactivation_holdouts WHERE run_name = ?",
                     (name,))
        for customer_id in unique_ids:
            row = conn.execute(
                "SELECT public_id FROM reactivation_customers WHERE id = ?",
                (customer_id,),
            ).fetchone()
            if row is None:
                continue
            digest = hashlib.sha256(
                f"{seed}:{name}:{row['public_id']}".encode("utf-8")
            ).hexdigest()
            group = "control" if int(digest, 16) % 1000 < threshold else "treated"
            conn.execute(
                """
                INSERT INTO reactivation_holdouts
                    (run_name, customer_id, group_name, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (name, customer_id, group, now_iso),
            )
            assignments.append({"customer_id": customer_id, "group": group})
        conn.execute("RELEASE SAVEPOINT reactivation_holdout_replace")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK TO SAVEPOINT reactivation_holdout_replace")
            conn.execute("RELEASE SAVEPOINT reactivation_holdout_replace")
        raise
    if not caller_transaction:
        print(
            json.dumps(
                {
                    "ts": now_iso,
                    "event": "attribution.holdout_split",
                    "actor": actor,
                    "run_name": name,
                    "treated": sum(1 for a in assignments if a["group"] == "treated"),
                    "control": sum(1 for a in assignments if a["group"] == "control"),
                    "holdout_pct": holdout_pct,
                },
                sort_keys=True,
            ),
            file=sys.stdout,
            flush=True,
        )
    return assignments


def holdout_groups(conn: sqlite3.Connection, run_name: str) -> dict[str, list[int]]:
    """Return persisted group membership: {"treated": [...], "control": [...]}."""
    rows = conn.execute(
        "SELECT customer_id, group_name FROM reactivation_holdouts WHERE run_name = ?",
        (run_name,),
    ).fetchall()
    groups: dict[str, list[int]] = {"treated": [], "control": []}
    for r in rows:
        groups[r["group_name"]].append(r["customer_id"])
    return groups


def _utc_instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _report_bounds(start: str, end: str) -> tuple[datetime, datetime]:
    values = []
    errors = {}
    for field, value in (("window_start", start), ("window_end", end)):
        try:
            values.append(_utc_instant(value))
        except (TypeError, ValueError, OverflowError):
            errors[field] = "Provide an ISO-8601 timestamp."
    if errors:
        raise ValidationError(errors)
    left, right = values
    if left > right:
        raise ValidationError({"window_end": "Must not be before the window start."})
    return left, right


def _stored_instant(value: str) -> Optional[datetime]:
    try:
        return _utc_instant(value)
    except (TypeError, ValueError, OverflowError):
        return None


def attribution_report(
    conn: sqlite3.Connection,
    run_name: str,
    *,
    window_start: str,
    window_end: str,
) -> dict:
    """Compare treated vs control return rates over the attribution window.

    ``window_start`` / ``window_end`` are ISO-8601 bounds (inclusive).
    Returns rates, the lift, a Wald 95% CI, and the synthetic-data label.
    Counts reconcile to persisted source rows; date and touch comparisons
    use UTC instants rather than timestamp spelling.
    """
    left, right = _report_bounds(window_start, window_end)
    conn.execute("SAVEPOINT reactivation_attribution_read")
    try:
        report = _attribution_report(conn, run_name, window_start, window_end, left, right)
        conn.execute("RELEASE SAVEPOINT reactivation_attribution_read")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK TO SAVEPOINT reactivation_attribution_read")
            conn.execute("RELEASE SAVEPOINT reactivation_attribution_read")
        raise
    return report


def _attribution_report(
    conn: sqlite3.Connection, run_name: str, window_start: str, window_end: str,
    left: datetime, right: datetime,
) -> dict:
    groups = holdout_groups(conn, run_name)
    treated_ids = groups["treated"]
    control_ids = groups["control"]

    treated_total = len(treated_ids)
    control_total = len(control_ids)

    first_touch = {}
    for row in conn.execute(
        """
        SELECT o.customer_id, o.sent_at
        FROM reactivation_holdouts h
        JOIN reactivation_outbox o ON o.customer_id = h.customer_id
        WHERE h.run_name = ? AND h.group_name = 'treated'
          AND o.status = 'sent' AND o.sent_at IS NOT NULL
        """,
        (run_name,),
    ):
        if (instant := _stored_instant(row["sent_at"])) is None:
            continue
        customer_id = row["customer_id"]
        if customer_id not in first_touch or instant < first_touch[customer_id]:
            first_touch[customer_id] = instant

    treated_customers = set()
    control_customers = set()
    attributed_bookings = 0
    for row in conn.execute(
        """
        SELECT h.group_name, j.customer_id, j.job_date
        FROM reactivation_holdouts h
        JOIN reactivation_jobs j ON j.customer_id = h.customer_id
        WHERE h.run_name = ?
          AND ((h.group_name = 'control' AND j.booking_source = 'organic')
               OR (h.group_name = 'treated' AND j.booking_source = 'reactivation'))
        """,
        (run_name,),
    ):
        if (instant := _stored_instant(row["job_date"])) is None or not left <= instant <= right:
            continue
        customer_id = row["customer_id"]
        if row["group_name"] == "control":
            control_customers.add(customer_id)
        elif customer_id in first_touch and first_touch[customer_id] <= instant:
            treated_customers.add(customer_id)
            attributed_bookings += 1

    treated_returned = len(treated_customers)
    control_returned = len(control_customers)

    p_t = (treated_returned / treated_total) if treated_total else None
    p_c = (control_returned / control_total) if control_total else None
    lift = (p_t - p_c) if (p_t is not None and p_c is not None) else None
    ci_low = ci_high = None
    if lift is not None and treated_total and control_total:
        se = math.sqrt(
            p_t * (1 - p_t) / treated_total + p_c * (1 - p_c) / control_total
        )
        ci_low = round(lift - Z_95 * se, 4)
        ci_high = round(lift + Z_95 * se, 4)

    return {
        "run_name": run_name,
        "window": {"start": window_start, "end": window_end},
        "treated": {
            "total": treated_total,
            "returned": treated_returned,
            "return_rate": round(p_t, 4) if p_t is not None else None,
            "attributed_bookings": attributed_bookings,
        },
        "control": {
            "total": control_total,
            "returned": control_returned,
            "return_rate": round(p_c, 4) if p_c is not None else None,
        },
        "lift": round(lift, 4) if lift is not None else None,
        "lift_ci95": [ci_low, ci_high] if ci_low is not None else None,
        "method": (
            "holdout comparison: treated return rate minus control return "
            "rate; Wald 95% CI"
        ),
        "label": SYNTHETIC_LABEL,
    }
