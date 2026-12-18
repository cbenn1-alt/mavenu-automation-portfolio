# Q01 — Requirements

Target user: owner/operators of 1–10-person home-service firms
(HVAC, plumbing, electrical, roofing). v1 is a **processing engine for
call records** — no telephony integration.

## Functional requirements

### FR-1 Ingestion
- FR-1.1 Accept missed-call events as CSV (header row:
  `timestamp, caller_id, ring_count, duration_seconds, transcript`) and as
  single JSON objects (the documented webhook shape).
- FR-1.2 Required fields: `timestamp` (ISO-8601), `caller_id` (≥ 7 digits
  after normalization). Optional: `ring_count` (0–60), `duration_seconds`
  (0–7200), `transcript` (string, capped at 2000 chars).
- FR-1.3 Validation failures reject the event/row with field-level errors;
  a bad row never aborts a CSV batch. CSV record errors use physical start
  lines; surplus cells reject only that record and omitted trailing optional
  cells remain valid. A header with blank or duplicate names is a header error
  and imports no rows. Framing errors detected by the strict CSV parser
  report the record start and reject the whole file before any call or audit
  writes. This is not full RFC conformance validation. A keyed request still
  saves and replays the result, including header or framing errors.
- FR-1.4 Duplicate events have the same normalized caller and call instant,
  even when sources use different UTC offsets. Duplicate intake returns the
  first existing record's ID and current state, creates no call, and logs a
  `call.duplicate_received` event. Existing records are not rewritten.
  Different instants remain distinct; previously stored duplicates are not
  retroactively merged.
- FR-1.5 Client `Idempotency-Key` replay returns the original response
  without creating duplicate records.

### FR-2 Caller-ID privacy
- FR-2.1 Raw caller IDs are never persisted. Storage holds only the masked
  display form (last 4 digits visible) and a SHA-256 hash of the digits.
- FR-2.2 The hash is used solely for dedup and repeat-caller detection.

### FR-3 Urgency scoring
- FR-3.1 Every ingested call is scored by a deterministic, explainable
  ruleset behind the replaceable `UrgencyScorer` protocol.
- FR-3.2 Documented weights: base 0.20; repeat caller +0.25; after-hours
  +0.15; emergency keyword +0.20; service-request keyword +0.05 (not stacked
  with emergency); voicemail left +0.10; persistent caller (≥8 rings) +0.10;
  clamped to [0, 1], rounded to 3 decimals.
- FR-3.3 Every score carries human-readable reasons and machine-readable
  flags; the scorer identifier is stored on the call.
- FR-3.4 Identical input always yields an identical score (determinism
  property, tested across 10,000 replays).

### FR-4 Queue
- FR-4.1 Pending calls are presented as a priority queue:
  `priority = urgency_score × age decay` (decay halves priority every 24h).
- FR-4.2 Calls can be claimed/assigned to a person; claiming does not change
  state and is audit-logged.
- FR-4.3 Out-of-order ingestion (older timestamps arriving later) is
  accepted; the queue orders by computed priority, not arrival order.

### FR-5 Outcome tracking
- FR-5.1 Lifecycle enforced in code:
  `pending → attempted → connected → booked | lost`, plus `attempted → lost`
  and `pending → lost` (administrative close). `booked`/`lost` are terminal.
- FR-5.2 Illegal transitions raise `InvalidTransition` and change nothing.
- FR-5.3 First callback attempt and final outcome timestamps are stamped.
- FR-5.4 Every state change writes a `call_events` row (actor, from/to,
  detail) and a JSON stdout log line.

- Callback assignment and outcome changes are stored with their database
  audit entries in one write scope. An audit write failure rolls back the
  action without committing or rolling back unrelated caller work.
- HTML and JSON call details read the call state, allowed outcomes, and audit
  history from the same SQLite snapshot.

### FR-6 Failure analysis
- FR-6.1 Repeat-ID anomaly: a call with at least two distinct prior call
  instants from one caller hash in the preceding 24 hours is flagged
  `repeat-id-anomaly`. This elapsed-time window includes the 24-hour
  boundary, excludes future calls, and ignores UTC offset and aliases of
  the same instant. The flag never auto-trusts or drops a call.
- FR-6.2 SLA sweep: pending calls with urgency ≥ 0.7 older than 2h are
  escalated (`escalated = 1`) and a notification **stub** row is written
  (`status = 'queued-stub'` — nothing is sent). The sweep is idempotent.
  Each call's escalation flag, notification stub, and audit row are atomic.
  A late failure does not undo earlier successful calls or commit a caller
  transaction.
- FR-6.3 Ingestion-lag report: compare stored event instants across UTC
  offsets. If the most recent event is more than 6h old, return an alert.
  This is a stored-event heuristic, not a live feed heartbeat.

### FR-7 Dashboard
- FR-7.1 Metrics: total missed calls, counts by state, recovery rate
  (booked/total), contact rate ((connected+booked)/total), median
  time-to-callback (missed_at → first attempt), escalated count,
  high-urgency-pending count. The median excludes negative elapsed intervals
  (e.g. clock skew), retains zero, and is unavailable without a valid interval.
  Such calls still contribute to attempted-call and lifecycle counts. Here
  `booked` is a recorded callback outcome, not an appointment confirmation.
  The dashboard states this distinction. The existing JSON `contact_rate`
  remains based on current state. The separate `ever_connected_calls`
  and `ever_connected_rate` use distinct calls with a recorded connection
  event, including calls later marked lost.
- FR-7.2 Every total reconciles to source rows from one SQLite read snapshot.
  Tests independently recompute totals and verify coherent metrics across a
  concurrent commit. The operator dashboard also reads ingestion health from
  that same snapshot. A dashboard read never commits a caller transaction.

## Non-functional requirements

- NFR-1 Zero cost: Python 3.12 stdlib only at runtime; no network calls.
- NFR-2 Ingestion p95 < 5 ms/event (measured: 0.279 ms on 2,000 synthetic
  events; see TEST_RESULTS.md).
- NFR-3 Scoring determinism 100% across 10,000 replays.
- NFR-4 All SQL parameterized; input validated at every boundary; audit
  events committed immediately.
- NFR-5 Synthetic data only; no real phone numbers in fixtures, logs, or
  demos.

## Out of scope (v1)

Real telephony hookup, actual SMS/voice notifications, TCPA-compliance
review (required before any real callback deployment — get counsel),
authenticated multi-user access, scheduled sweep execution.

### Durable intake replay

Keyed JSON/CSV intake saves accepted calls, database audit, and the cached
status/body together. Active keys replay the first stored status/body without
ingestion; the HTTP adapter retains its 200 replay marker. The existing TTL
and CSV validation skips are unchanged. A failed cache write rolls back the
intake, leaving caller-owned work unchanged. Process logs are not commit
evidence. No live telephony is involved.

Browser call forms require an explicit `claim` or `outcome` action. Missing,
blank, or unsupported actions return 400 without changing the call or audit
history. The JSON claim and outcome routes are unchanged.

Generated browser outcome forms check their displayed call state against the
current state before applying the action. A stale state returns 409 and asks
the operator to refresh without adding an outcome or audit event. The claim
action, older forms without an expected state, and JSON routes retain their
existing behavior.

Generated browser claim forms also check the displayed assignee (including an
unassigned call) against the current assignee. A stale assignment returns 409
with no audit event. The refreshed form can still deliberately reassign a
pending call. This compares the assignee value, not assignment history; older
forms and JSON claim requests retain their existing behavior.

Generated outcome forms also check the displayed assignee. A reassignment
requires refreshing the open form even when the call state has not changed.
The rejected attempt writes neither an outcome nor an audit event. This is
a stale-form check, not operator authentication; JSON routes are unchanged.
