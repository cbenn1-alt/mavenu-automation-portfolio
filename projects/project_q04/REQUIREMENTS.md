# Q04 — Conversational Booking Agent: Requirements

**Status: Implemented** (all requirements below are implemented and tested;
see EVIDENCE_MATRIX.md).

## Functional requirements

1. **Greeting**: on conversation start the agent emits a greeting that
   (a) identifies itself as an *automated* booking assistant, (b) names the
   demo business, (c) states the demo stops without contacting staff
   when unsure, and (d) asks for the service type.
2. **Slot-filling order**: service → location → preferred window →
   contact (name, then phone) → confirm. A single message may fill
   multiple slots opportunistically; the manager always advances to the
   earliest unfilled state.
3. **Deterministic policy**: v1 interpretation is rule-driven
   (keyword/regex) behind the replaceable `DialoguePolicy` protocol. No
   LLM integration is claimed or present.
4. **Confidence scoring**: every caller turn receives a confidence in
   [0, 1] per the documented heuristics table (see ARCHITECTURE.md);
   turn confidence = minimum over claimed slots.
5. **Below-threshold routing**: any turn with confidence < 0.55 hands off
   to a human with the full transcript and extracted slots. 100% routing
   is a measured criterion (TEST_RESULTS.md).
6. **Injection handling**: inputs matching the documented injection
   patterns hand off with reason `suspicious_input` and are never obeyed
   (no state change, no slot fill, no booking).
7. **Contradiction handling**: a confident new value for an already-filled
   slot that disagrees with the stored value hands off with reason
   `contradictory_input`; repeating the same value is not a contradiction.
8. **Max-turn cap**: at most 16 total turns per conversation; reaching the
   cap hands off with reason `max_turns`. The cap is enforced so the
   logged total can never exceed 16 (fuzz-verified).
9. **Availability from the adapter only**: the confirm prompt offers only
   slots returned by `BookingAdapter.get_availability`; the agent never
   invents times. Empty availability, a declared availability failure, a non-list
   availability response, or a malformed first offer hands off (`booking_failed`). The first offer must contain a nonblank
   string slot ID and time. No offer is invented, retried, or substituted.
10. **Booking confirmation gate**: the scripted policy requires a clear
    whole-reply acceptance of the displayed offer. Conditional replies,
    questions, and unclear answers do not invoke the booking adapter.
    Explicit declines use the existing handoff. A `booking_bookings` row is
    written only after `BookingAdapter.create_booking()` returns a nonblank string
    reference. A missing or invalid reference is not treated as a local
    confirmation: it hands off, saves no booking, and does not retry.
    A missing confirmation does not establish what a future provider did.
    Known adapter confirmation failures preserve the conversation and hand off
    (`booking_failed`) with a fixed explanation, not provider exception text
    or the adapter name; zero local bookings without adapter confirmation. The
    adapter receives the ID and display time from the preceding confirmation
    prompt; the booked time is not the caller’s preference. A missing offer
    hands off without calling the booking adapter. If that exact offered slot
    becomes unavailable before confirmation, the refusal produces one handoff
    and no local booking, even if an alternative opening still exists. A real
    adapter must verify and reserve the exact slot atomically at the provider;
    another availability read is not a substitute for an atomic reservation.
11. **Confirm semantics**: "yes" books; "no" hands off (`slot_declined`);
    an unparseable answer hands off (`low_confidence`).
12. **Terminal states**: `booked` and `handoff` accept no further turns
    (409 Conflict on the API, ValueError in the service layer). A follow-up
    on a booked conversation repeats the instructions to contact the business
    directly. It never changes the booking or adds a transcript turn.
13. **Transcript completeness**: every agent and caller turn is logged
    with a gapless per-conversation index and a decision log
    (`state_before`, `state_after`, `action`, `confidence`, masked
    `extracted`, `reason`). A conversation detail read returns state, slots,
    turn count and transcript from the same database snapshot. Each turn’s
    local transcript, slot, state, handoff and booking writes roll back
    together on a database failure without committing caller-owned work.
    This does not make a future external booking provider transactional.
14. **Handoff queue**: escalation packages (reason + detail + masked
    transcript + masked slots) listed newest-first; claim/resolve
    workflow for the human operator. Browser and API queue views default to
    open and can list claimed or resolved handoffs. Status changes preserve the caller's
    transaction boundary.
    Operators may include an expected current status with the status change;
    a stale comparison returns conflict without changing the row. Omitting
    the comparison retains the prior unconditional behavior.
15. **PII masking**: caller text and slot values masked before storage
    (phones, emails, minimized names); raw PII never persisted.
16. **Retention**: closed conversations lose transcript text and slot
    values after 90 days (`purge_old_conversations`); booking references
    and handoff metadata are retained. The same purge clears copied
    transcripts and slots in handoff packages and copied slots and window
    text in booking records. All copies are cleared in one database scope;
    the purge does not commit unrelated caller-owned work. The cutoff is
    strictly older by UTC instant (at whole-second clock precision); a
    malformed or timezone-less stored timestamp is retained rather than
    guessed. An injected purge clock must include a timezone.

A conversation reference is allocated with the session's first write from
SQLite's monotonic sequence. Creating a session and recording its greeting
succeed or roll back together; the reference format is unchanged.

## Non-functional requirements

- **Determinism**: identical inputs → identical decisions (policy is pure;
  adapter availability is a deterministic function of the window hint).
- **Zero cost**: Python 3.12 stdlib only at runtime; SQLite; no network calls.
- **Honest labeling**: scripted policy labeled as scripted everywhere
  (README, UI, code docstrings); "AI" in the title refers to the
  automation architecture, stated explicitly.
- **Auditability**: stdout JSON events for start/handoff/booking/purge;
  decision log per turn; migration with tested down-step.

## Out of scope (v1)

Real telephony, real scheduling-provider integration, multi-language
support, a trained model behind the policy seam, authenticated multi-user
access, scheduled execution (conversations are API-triggered).

The browser's operator bookings table displays adapter labels, references
and confirmed slot text literally. Database values and JSON responses retain
their original text; the booking confirmation rules do not change.

A caller turn accepts up to 2,000 characters of text. Oversized turns are
rejected before changing conversation state or storing a transcript entry,
so a shorter submission can continue the same conversation.

### Synthetic chat page submission behavior

The chat page permits one pending turn per page and appends a caller message only
after a successful reply. A structured HTTP 422 validation rejection leaves the
draft available for correction. A missing, malformed, or otherwise unconfirmed
result stops that page and asks the operator to check the outcome before retrying;
the page never automatically resubmits. Reloading starts a new demo conversation,
not a replay or resume. This is not server-side idempotency, cross-tab protection,
or proof that a request with a lost response was not committed.

### Synthetic operator queue actions

Open rows offer Claim and claimed rows offer Resolve. Each uses the displayed
status as its expected current status through the existing operator JSON API.
Resolved rows have no action. A conflict or unconfirmed outcome asks the
operator to refresh before acting; the page does not retry or claim the action
failed on the server. A confirmed matching response reports the save and asks
for a refresh to update the status-filtered view. This does not change access
control, add real provider actions, or provide revision-level concurrency.

The chat page stops waiting after 15 seconds for the greeting or a turn,
including the response body. A timed-out turn follows the same unconfirmed
outcome path and is never automatically retried. Stopping the browser wait
does not cancel or roll back server-side work.

The same 15-second wait applies to the browser Claim and Resolve controls,
including a successful response body. If the result cannot be confirmed, refresh
the queue before acting; the page never retries automatically.

The browser handoff list previews allowlisted service and window labels from
the saved handoff package. It shows ZIP and contact capture indicators and a
transcript entry count, not ZIP/contact values or transcript text.

Terminal handoff tells callers that no booking was confirmed in the demo,
no staff were contacted, and they can contact the business directly. The
synthetic operator queue retains its masked package and reason.

A changed handoff status records the handoff ID, prior and new status, and
UTC time in the same transaction. Repeated same-state operations and stale
requests add no event. The event does not claim a staff identity or retain
contact details, and no prior transitions are invented for legacy rows.

The browser handoff queue shows only the most recently recorded status
change and its UTC time, or notes that no move was recorded. This is
handoff metadata, not transcript or slot content; the JSON queue is unchanged.
