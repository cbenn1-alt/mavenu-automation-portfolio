# Q03 — Requirements

Source: portfolio-architecture-2026-10-23.md §2 (Q03). Every requirement
below is implemented and tested; status labels follow the portfolio
vocabulary (Implemented / Tested / Simulated / Demo).

## Functional requirements

1. **RFM feature computation** (Implemented, Tested)
   - Compute recency (days since last job), frequency (lifetime job
     count), monetary (lifetime spend in cents) over synthetic job
     history at an injectable reference time.
   - Customers with no job history are handled explicitly (fully dormant),
     future-dated jobs are ignored.
2. **Dormancy scoring with documented, explainable weights** (Implemented, Tested)
   - `DormancyScorer` protocol; bundled `DeterministicDemoScorer` applies
     published weights: 0.50 recency / 0.30 frequency / 0.20 monetary,
     with documented normalization caps (365-day window, 10-job cap,
     $2,000 cap). Every applied weight appears in the score's reasons.
   - Scores are pure functions of features: 100% determinism across
     replays (tested, 1,000 scorer replays + 50 full re-scoring runs).
3. **Segmented win-back sequences per segment** (Implemented, Tested)
   - Segments: `active < 0.25`, `cooling < 0.50`, `dormant < 0.75`,
     `churned ≤ 1.0` (boundary-exact tests).
   - Per-segment touch plans: cooling 2 steps, dormant 3 steps, churned
     2 steps, active none. Steps queue only when due; reminders-only
     copy (no pressure tactics); global frequency cap 6 touches / 90 days.
4. **Suppression rules honored absolutely** (Implemented, Tested)
   - Do-not-contact flag, complaint within 180 days, or active job
     excludes the customer from every win-back step.
   - Checked at queue-build time AND re-checked at send time; a flag set
     mid-sequence stops remaining touches (queued rows marked
     `suppressed`, adapter never called). Zero leaks across adversarial
     tests (300 customers × mixed flag states × mid-sequence flag flips).
5. **Attribution: bookings traced to reactivation touches vs. organic
   return** (Implemented, Tested; Synthetic illustration)
   - Deterministic holdout split (SHA-256 per run_name + public_id);
     treated return counts only *traced* reactivation bookings
     (booking_source flag + a sent touch predating the job); control
     return counts organic bookings; lift with Wald 95% CI.
   - All attribution outputs carry the synthetic-data illustration label;
     arithmetic verified against hand-computed fixtures.
6. **Synthetic customer histories only** (Demo)
   - No real customers, no real contact data, no real PII anywhere.
7. **Reports reconcile to source rows** (Implemented, Tested)
   - Segment report, suppression audit, and attribution counts verified
     against independent raw-SQL re-computations.

## Non-functional requirements

- **Zero cost**: Python 3.12 stdlib only at runtime; no network calls.
- **Auditability**: every scoring, suppression, queueing, and flush
  decision writes an actor-stamped event row + stdout JSON line.
- **Rollback**: `005_reactivation.down.sql` removes all six Q03 tables
  and nothing else; tested for real.
- **Honest labeling**: Simulated (stub sending, triggered execution) and
  Synthetic (all data; attribution as illustration) labels appear in the
  README, the UI, the API responses, and the code docstrings.

## Out of scope (explicitly not claimed)

- Real message delivery, real provider integration, scheduled execution,
  consent/opt-out legal review for real outreach (see SECURITY.md), and
  any claim that synthetic attribution numbers represent real campaign
  performance.

The local stub flush rechecks both the queue row and current suppression under
the per-row writer scope immediately before any adapter call. A suppressed
row does not call the adapter; its status and audit event commit together.
For an eligible row, the local attempt log, status and audit event likewise
commit together and roll back on database failure. Caller transactions are
not committed by flush; the durable audit lives in SQLite. The transaction
does not undo external side effects and is not a live delivery guarantee.

Do-not-contact changes, active-job changes and new complaints commit with
their own durable audit row. If that audit cannot be written, the customer
record is unchanged. The response reflects the same database snapshot, and
a caller-owned transaction still owns the final commit or rollback.

The scheduler reads each customer's current controls and plan under its
writer scope. Each newly queued step consumes one slot of the same 90-day
cap. A customer's queue additions and their audit rows roll back together
on failure; this is not whole-run atomicity or a claim of real delivery.

The holdout numerator includes a control customer only when an in-window
booking is explicitly labeled organic. Reactivation-labeled and out-of-window
bookings do not add to that numerator; several organic bookings still count
as one returning customer. The results remain synthetic.

The attribution report reads group membership, qualifying bookings and prior
touches from one SQLite snapshot. The read does not commit caller-owned work.

Replacing a synthetic holdout uses one transaction: deletion and all new
assignments commit together, and a failed insert restores the former cohort.
An existing caller transaction still owns the final commit or rollback.

The holdout creation API reports counts from the exact assignments created by
that request, even if a later request has already replaced the named cohort.

Attribution compares inclusive bounds and earlier touches as UTC instants,
preserving subsecond ordering and accepting equivalent offsets. Naive timestamps
retain the Q03 convention of UTC. Invalid or reversed bounds are rejected;
unparseable historical rows cannot contribute evidence. Response window text
and the synthetic-only label are unchanged.

The browser report displays operator-entered run names and redisplayed date
filters as literal text. The stored run name and API response are unchanged.

Creating a holdout through the browser returns to the report with the complete
run name in its query string, including spaces and URL-reserved punctuation.

The browser and API reject invalid holdout percentages before replacing any
cohort. A valid percentage is strictly between 0 and 100; the default remains
20 when the API field is omitted or the browser percentage is left blank.

A holdout requires a nonblank run name after trimming. The API accepts an
explicit list of positive integer customer IDs, or uses the scored cohort
if IDs are omitted. Duplicate IDs do not create duplicate assignments;
well-formed unknown IDs are skipped. Validation happens before replacement.

Synthetic job history accepts positive whole cents within SQLite's signed
integer range. Plain integer text is accepted exactly; booleans, decimal
amounts and out-of-range values are rejected before any job or audit write.

A recorded synthetic job and its durable audit entry commit together. An
audit write failure leaves neither row behind, and nested use preserves the
caller's ability to roll back the job and any unrelated work.

The customer detail API reads the customer, jobs, touch history, and audit
trail from one consistent database snapshot. The response shape and caller
transaction ownership are unchanged.

Synthetic job references must be nonblank text; timestamps must be ISO-8601
and represent a valid UTC instant. Invalid input returns a field error before
writing, while valid original timestamp text remains unchanged.

Customer ID allocation, insertion, and the durable creation audit share one
writer scope. Concurrent synthetic customer creation produces distinct IDs;
a failed audit leaves no customer behind and does not commit caller work.

The reactivation browser outbox and its API read queue rows and local attempt
history from the same snapshot. Existing independent limits, order and
fields remain unchanged. The standard adapter still sends nothing.

The suppression audit reads customer controls, outbox statuses and recent
events together. Queued rows can await a suppression check at flush, and
historical attempts are preserved rather than retroactively erased.

Segment suppression totals and visible rows use the same effective controls
as the scheduler at one reference time. Complaints outside the configured
window are not counted as a current block; independent controls still apply.
Browser segment rows and metrics share a single database snapshot.

A synthetic win-back preview uses the latest job completed at or before the
run's reference time, comparing UTC instants rather than timestamp spelling.
Future-dated rows do not supply service or recency text. With no completed
job, neutral preview copy offers help without implying the customer previously booked.

Scoring reads the customer's synthetic job history and persists the resulting
segment and audit together per customer. Scores must be numeric and between
0 and 1, inclusive. A failed score or audit leaves that customer unchanged;
caller transactions are not committed. This does not imply whole-run rollback.

Customer detail includes the latest 200 audit entries in creation order
within that subset, so recent changes to suppression are not hidden by
older activity. Older events remain stored.

The browser outbox shows the current suppression reason beside affected queued
rows. This read-only warning uses the same snapshot and clock for all displayed
rows and does not change queue status or create a delivery attempt.
