# Q07 — Evidence Matrix

Every public claim about this project, mapped to the test or artifact that
backs it. Anything not in this table is not claimed.

| Claim | Evidence | Label |
|---|---|---|
| Per-location CSV ingest with configured schema maps (mapping configured, not assumed) | `tests/test_kpi_rollup.py` — three fixtures with deliberately different headers ingested through three different maps; `test_register_location_requires_all_canonical_fields` | Implemented + Tested |
| Row-level validation; bad rows quarantined with reasons | `test_ingest_stages_good_rows_and_quarantines_bad` (`invalid_revenue:abc`), `test_ingest_missing_job_id_quarantined` | Implemented + Tested |
| Zero silent drops: every input row staged or quarantined; every quarantine entry has a reason | `test_zero_silent_drops_every_row_staged_or_quarantined_with_reason` | Implemented + Tested |
| Schema drift: unknown column → quarantine + alert, good rows still flow | `test_schema_drift_unknown_column_alerts_but_good_rows_flow` | Implemented + Tested |
| Schema drift: missing mapped column → all rows quarantined + alert | `test_schema_drift_missing_mapped_column_quarantines_all_rows` | Implemented + Tested |
| KPI values match hand computations exactly (Decimal) | `test_kpi_values_match_hand_computation_{north,south,west}`, `test_rollup_matches_hand_computation`; `_hand()` in the test file | Implemented + Tested |
| Rollup equals sum of location inputs; average_ticket is weighted | `test_rollup_equals_sum_of_location_inputs` | Implemented + Tested |
| 100% of rollup totals drill to source rows | `test_rollup_lineage_covers_every_source_row` (7/7 rows per value; recompute from lineage reproduces the value), `test_location_lineage_traces_to_that_location_only` | Implemented + Tested |
| Re-upload is a no-op; no double counting | `test_reingest_same_csv_is_idempotent` | Implemented + Tested |
| Job IDs are location-scoped (same ID in two shops kept) | `test_location_scoped_ids_no_cross_location_merge` | Implemented + Tested |
| KPI definitions versioned, never edited in place | `test_definition_update_supersedes_never_edits` | Implemented + Tested |
| Definition change → restatement log, old values preserved, new values recomputed | `test_restatement_preserves_old_values_and_recomputes_new` (4 log entries; v2 margin hand-checked; old value + lineage kept) | Implemented + Tested |
| Migration rollback works for real | `test_migration_010_down_step_rolls_back_for_real` (apply → use → roll back → other tables intact → re-apply) | Implemented + Tested |
| Web pages + JSON API work end to end | `tests/test_kpi_rollup_api.py` (16 tests: upload, compute, dashboard, lineage, quarantine, alerts, definitions, restate, page renders) | Implemented + Tested |
| All data is synthetic; not audited financials | banner on every page; README honest-status banner; fixture headers in test files | Synthetic / Demo (labeled) |
| Fixture locations and their dialects | `tests/test_kpi_rollup.py` fixtures | Simulated (labeled) |
| $50 callback rework cost in gross_margin v2 | `kpi_defs.V2_GROSS_MARGIN_DOC` + SECURITY.md — disclosed placeholder assumption | Simulated assumption (labeled) |

## Explicitly not claimed (no evidence exists, none is offered)

- Production deployment, real users, real businesses, real financials.
- Platform or employer endorsement.
- Authenticated actor identities (actor stamps are form/API fields).


## Finite numeric inputs

Non-finite revenue, cost, or technician-day cells are quarantined with
their field-specific reason and original mapped cells. Other rows still stage, and rollups use only
valid decimal inputs. The synthetic core suite covers both NaN forms and
both infinities for each field; hosted validation also exercises the API.

## Reproducible rounding

Location and portfolio calculations use a private 28-digit Decimal context
with half-even rounding, regardless of caller precision, rounding, or traps.
The rollup regression checks the same hand-computed values under a deliberately
different caller context. This does not extend supported numeric input ranges.

## Reporting month validation

Ingest, location and portfolio computations, and restatements require a
calendar month in ASCII YYYY-MM (year 0001–9999). Surrounding whitespace
is trimmed. Invalid months are rejected before any KPI state changes.

## Atomic restatements

A restatement commits supersession, recalculated location and portfolio
values, lineage, and audit events together. The synthetic late-write failure
test verifies that none of those records change when the restatement fails.

## Surplus CSV cells

An input row wider than the header is quarantined without affecting valid
neighboring rows. The original named columns and unheaded cells are kept
separately in quarantine, even if the CSV also lacks a required mapped column.

## Unambiguous CSV headers

Reject duplicate column headings and a missing header before recording a
batch. This prevents a duplicate mapped or unmapped name from silently
overwriting an earlier source cell. Unique unknown columns retain the
existing schema-drift handling.

## CSV quoting validation

Unterminated quotes in a header or data row reject the whole upload before
any KPI writes. Quoted commas and multiline fields still parse, and unknown
columns use the same validated rows for their quarantine samples.

## Overlapping uploads

If two connections submit the same location, period, and label, only the winner
stages rows and writes audit records. The other returns the existing batch as
deduped, without leaving an open write transaction of its own. Non-key database
errors are not hidden. Explicit label and content-dedupe rules are unchanged.

## Atomic import writes

An import saves its batch, staged and quarantined rows, alerts, and audit
records together. A late audit failure leaves no partial import and allows
the same batch label to be retried. A caller-owned transaction stays open
and continues to control commit or rollback.

## Atomic KPI refresh

The browser and API refresh actions save the location and portfolio
calculations, lineage, and audit records together. A late portfolio audit
failure rolls back the location changes, and a fresh request can succeed.
