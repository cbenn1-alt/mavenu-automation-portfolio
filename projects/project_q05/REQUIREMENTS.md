# Q05 — Requirements

**Status: Implemented** (all requirements below are built and tested).

## Functional requirements

| ID | Requirement | Status |
|---|---|---|
| R1 | Ingest an invoice CSV (`invoice_id,customer,amount,issued_date,due_date`) and a payment CSV (`payment_id,invoice_ref,customer,amount,paid_date,note`) | Implemented, Tested |
| R2 | Schema validation with **row-level error reporting**: a bad row (including surplus cells) is recorded with its 1-based row number and reason; it never aborts the batch. Blank or duplicate column names reject the file before ingest; parser-detected malformed CSV framing rejects the entire file | Implemented, Tested |
| R3 | Sanitize CSV-formula cells on ingest (cells starting `=`, `+`, `-`, `@` neutralized with a leading `'`) and document the control | Implemented, Tested |
| R4 | Idempotent ingest: re-ingesting the same CSV inserts zero new rows (natural keys `invoice_id` / `payment_id`); accepted rows, duplicate exceptions, and the run record commit together | Implemented, Tested |
| R5 | Exact matching pass: match on a unique normalized invoice ID, with **every match explained**; ambiguous IDs go to human review | Implemented, Tested |
| R6 | Fuzzy fallback pass: score candidates by amount (± tolerance), date window, and ID overlap; auto-match only a unique best candidate at/above a documented threshold; **every match explained** | Implemented, Tested |
| R7 | Below-threshold candidates are **never silently auto-matched**: they route to human review with candidate score breakdowns | Implemented, Tested |
| R8 | Exception queue with kinds `unmatched_invoice`, `unmatched_payment`, `partial_payment`, `overpaid_invoice`, `duplicate_payment`, `review_candidate` — **each with a suggested next action** | Implemented, Tested |
| R9 | Exception lifecycle `open → investigating → resolved \| written_off`, enforced in code; illegal transitions rejected; state and actor-stamped history committed together | Implemented, Tested |
| R10 | Partial-payment handling: invoice coverage computed as sum of matched payments; balances and overpayments reported as exceptions | Implemented, Tested |
| R11 | Duplicate-payment protection: within-batch repeats raise a visible exception and are not double-counted; re-ingest produces zero duplicate matches | Implemented, Tested |
| R12 | Aging report (current / 1–30 / 31–60 / 61–90 / 90+ days) whose bucket totals sum to the outstanding total | Implemented, Tested |
| R13 | Reconciliation summary where **every total reconciles to source rows** from one read snapshot, using exact integer-cent totals even beyond the database integer range for individual amounts; identity `outstanding − overpaid == invoiced − matched-paid` verified | Implemented, Tested |
| R14 | Exception aging by age since creation | Implemented, Tested |
| R15 | Money math in Decimal only; float is never used for amounts; cents conversions are exact regardless of caller Decimal settings; an optional leading dollar sign and correctly grouped thousands separators are supported | Implemented, Tested |
| R16 | No real financial data anywhere: all fixtures, demos, and amounts are synthetic | Implemented, Tested |
| R17 | Web UI + JSON API for ingest, match, exception queue, transitions, reports. The combined browser report pins summary, invoice aging, and exception aging to one read snapshot and one reporting clock; exception detail reads the selected case and its audit history from one snapshot | Implemented, Tested |

## Non-functional requirements

- **Zero cost / stdlib only** at runtime (`csv`, `sqlite3`, `decimal`, `wsgiref`, `json`, `re`, `datetime`); no network calls; no paid services.
- **Determinism**: the same CSVs + clock produce the same matches and exceptions (frozen-clock tests). Candidate scoring does not inherit caller Decimal precision or traps.
- **Auditability**: every match explanation, every exception transition, and every run is a database row (queryable) plus a structured JSON log line. Exact/fuzzy matches, refreshed exceptions, and the matching run record are saved together.
- **Rollback**: migration `008_reconciliation.sql` ships with a tested down-step.
- **Honest labeling**: SYNTHETIC DEMO DATA banner; README honest-status table; SECURITY.md documents what a real deployment would still need.

## Out of scope (v1)

- Real bank/ERP integrations, payment posting, or GL writes.
- Multi-currency, taxes, or discounts (amounts are plain decimals).
- Authenticated multi-user access (actor stamps are form/API fields).
- Automated write-offs — `written_off` requires an explicit human transition.
- Real-time/streaming ingest (batch CSV + JSON API only).

Exception aging uses the as-of clock's calendar (UTC by default); equivalent
creation instants have the same age regardless of their stored offsets. Naive
timestamps and clocks retain their UTC interpretation. Invoice due dates stay
calendar dates and are not timezone-converted.

Matching reruns reuse the same open or investigating case for the same
exception kind and reference, without changing its evidence or event history.
Terminal cases remain historical. Within-batch duplicate ingest handling is
unchanged.

When a matching rerun still finds the same open derived condition, the case
keeps its identifier, creator, creation date, and transition history. Changed
current facts refresh the evidence, not the case state; obsolete untouched
derived cases still leave the open queue. Investigating and terminal history
and separate review and batch-duplicate cases keep their existing policy.

The browser exception queue defaults to All and can filter by Open,
Investigating, Resolved or Written off. A selected empty filter is shown
separately from an empty unfiltered queue. Unsupported filters return 422;
filtering does not change any case or the JSON API.

Invoice and payment CSV imports accept a single UTF-8 byte-order mark at
the start of the file. Marks elsewhere are not stripped, and existing
header, row, and framing validation still apply.

Browser CSV imports report up to ten issues with safe file guidance or
one-based parsed data-row numbers (excluding the header), plus an omitted
count. The page does not echo submitted cells, header names, or file content.
Valid rows still import when neighboring rows are rejected.

The browser labels the oldest invoice aging bucket “Over 90 days.” The
legacy JSON key remains `90+`; it starts at day 91, while day 90 belongs
to `61-90`.
