# Q04 — Conversational Booking Agent: Runbook

## Start the demo

```bash
cd ~/workspace/mavenu-portfolio
.venv/bin/python run.py          # serves the portfolio hub (see run.py --help)
# open /project_q04 for the chat demo, /project_q04/handoffs, /project_q04/bookings
```

Zero cost: stdlib only (`wsgiref`, `sqlite3`), no network calls.

## Operate the handoff queue

Rehearse with synthetic data using [the demo walkthrough](DEMO.md).

1. Open `/project_q04/handoffs`. The queue shows reason, saved service
   and window when available, capture indicators, and transcript entry
   count. It does not show contact or ZIP values or transcript text.
2. Select **Claim** on an open case. Once saved, select **Claimed** to
   locate it and verify the latest UTC status move.
3. Select **Resolve** after demo review, then **Resolved** to confirm the
   move. This does not contact staff or confirm a booking.
4. If the page is stale or the save cannot be confirmed, reload the queue
   and find the same conversation under **Open**, **Claimed**, or **Resolved**
   before acting again. A missing response does not mean the save failed.
   Check the latest UTC move and do not repeat an action that already
   appears there. For API rehearsal use
   `POST /api/booking-agent/handoffs/<id>` with
   `{"status":"claimed","expected_status":"open"}` and then
   `{"status":"resolved","expected_status":"claimed"}`.
5. Review the reason before acting. If a slot was declined or a booking
   failed, check Bookings rather than assuming an appointment exists.
   The demo does not perform real callbacks or make real reservations.

## Run retention

```python
from mavenu.db import get_connection
from mavenu import booking_agent as ba
conn = get_connection("data/mavenu.db")
print(ba.purge_old_conversations(conn))  # {"conversations": n, ...}
conn.close()
```

Purges transcript text + slot values for closed conversations older than
90 days. Booking refs and handoff metadata are kept.

## Incidents

- **Adapter outage** (`booking_failed` spike): conversations are
  preserved and handed off; nothing is lost. Fix the provider, then
  work the handoff queue. Bookings are never written without adapter
  confirmation, so there is nothing to reconcile on the agent side.
- **Suspected prompt-injection probe**: the input is already quarantined
  in a handoff with reason `suspicious_input`; the transcript is masked.
  If a pattern is novel, add it to `dialogue.INJECTION_PATTERNS` and add
  a regression test.
- **Turn-cap reached often**: legitimate conversations need at most 13
  turns; frequent `max_turns` handoffs suggest callers are confused —
  review transcripts and clarify the question templates in
  `dialogue.ASK_TEXT`.

## Rollback procedure

Q04 ships as migration `006_booking_agent.sql` with a tested down-step
`006_booking_agent.down.sql`.

**Roll back the schema** (drops the 5 Q04 tables; all data is synthetic
demo data):

```python
from mavenu.db import get_connection, rollback_migration
conn = get_connection("data/mavenu.db")
rollback_migration(conn, "006_booking_agent.sql")  # True when applied
conn.close()
```

**Roll back the code**: Q04 touches `src/mavenu/web.py` (imports, nav,
hub card, routes, handlers), plus new files `dialogue.py`,
`booking_agent.py`, the migration pair, and two test files. Revert the
web.py hunks or check out the pre-Q04 commit; the new modules are inert
without the migration and routes.

**Re-apply**: `run_migrations(conn)` re-applies `006_booking_agent.sql`
(the down-step removes the `schema_migrations` record). Rollback +
re-apply is covered by `test_migration_006_down_step_rolls_back_for_real`
(run 2026-10-23).

## Monitoring (demo)

Stdout JSON events: `booking_agent.started`, `booking_agent.handoff`
(with reason + turn count), `booking_agent.booked` (with ref),
`booking_agent.purged`. Watch the handoff-reason mix for product
signals (e.g. a rise in `low_confidence` at the window state means the
window phrasing needs work).
