# Q04 — Evidence Matrix

Every public claim in `README.md` mapped to a test, artifact, or labeled
estimate. Status vocabulary: `Implemented`, `Tested`, `Simulated`, `Demo`
(per portfolio conventions).

| README claim | Status | Evidence |
|---|---|---|
| Finite-state dialogue manager, 8 states, every transition logged | Implemented, Tested | `dialogue.DialogueManager`; `test_every_transition_logged_and_chain_contiguous` (decision chain contiguous greeting→terminal); `test_transcript_completeness_audit` |
| Deterministic rule-driven slot-filling behind replaceable `DialoguePolicy` protocol | Implemented, Tested | `dialogue.DialoguePolicy`, `ScriptedDemoPolicy`; `test_policy_deterministic`; stalling test-double policy drives the max-turns path (replaceability proven) |
| Per-turn confidence scoring, documented threshold 0.55 | Implemented, Tested | Confidence table in `dialogue.py` + ARCHITECTURE.md; `test_confidence_threshold_and_turn_cap_documented`; `test_turn_confidence_is_min_over_claimed_slots`; window/phone/name table tests |
| 100% of below-threshold turns route to handoff | Tested | 29 parametrized cases (`test_below_threshold_turns_always_handoff_service_state`, `..._later_states`) — all handoff, reason `low_confidence` |
| Injection-pattern denylist, never obeyed | Implemented, Tested | `dialogue.INJECTION_PATTERNS`; 7 parametrized patterns + fuzz coverage; `test_injection_input_hands_off_and_fills_nothing` (zero slots, zero bookings) |
| Contradiction detection (masked comparison) | Implemented, Tested | `test_contradictory_slot_hands_off`; `test_repeating_same_value_is_not_contradiction`; `test_zip_shaped_input_at_window_state_hands_off_as_contradiction` |
| Max-turn cap 16, never exceeded in fuzzed conversations | Implemented, Tested | `test_fuzz_conversations_never_exceed_turn_cap_and_stay_consistent` (2,000 seeded conversations, `turn_count ≤ 16`); `test_max_turn_cap_hands_off_and_is_never_exceeded`; boundary test at `MAX_TURNS - 3` |
| Booking behind `BookingAdapter` protocol; availability only from adapter | Implemented, Tested | `booking_agent.BookingAdapter`, `DemoBookingAdapter`; `test_availability_comes_only_from_adapter` (marker strings verbatim in prompt) |
| Zero bookings without adapter confirmation | Tested | `test_no_booking_written_when_adapter_create_fails`; `test_no_availability_from_adapter_hands_off_without_booking`; `test_zero_bookings_without_adapter_confirmation` (mixed-run reconciliation) |
| Synthetic handoff triage: find, claim, and resolve the same case | Implemented, Tested | `test_handoff_status_transitions`, `test_handoff_expected_status_prevents_stale_operator_update`, and `test_browser_handoff_actions_send_displayed_state_and_never_retry`. Stale status does not overwrite the case; browser verifies the response rather than retrying. |
| Caller PII masked at write time | Implemented, Tested | `dialogue.mask_text`, `mask_slot_value`; `test_mask_phone_digits`, `test_mask_text_redacts_phone_and_email`, `test_caller_turns_and_slots_stored_masked` |
| 90-day transcript retention purge | Implemented, Tested | `booking_agent.purge_old_conversations`; `test_purge_old_conversations`, `test_purge_keeps_recent_conversations` |
| Migration rollback tested for real | Implemented, Tested | `006_booking_agent.down.sql`; `test_migration_006_down_step_rolls_back_for_real` (run 2026-10-23) |
| Chat demo page + JSON API | Implemented, Tested | `web.py` `/project_q04*` + `/api/booking-agent/*`; `tests/test_booking_agent_api.py` covers WSGI entry points and executes emitted demo JavaScript in a synthetic Node harness |
| Scripted policy, NOT a language model; "AI" = automation architecture | Simulated (labeled) | README honest-status banner; greeting self-identifies as automated; `ScriptedDemoPolicy` docstring; DEMO.md |
| Demo booking adapter (invented slots, SQLite) — no real scheduling integration | Simulated (labeled) | README banner; `DemoBookingAdapter` docstring; bookings page copy |
| All conversations/contacts/bookings synthetic | Demo | Fictional fixtures; SYNTHETIC DEMO DATA banner in `web.py`; masking tests use synthetic numbers |
| No production deployment / no real users / no real bookings | — (not claimed) | Honest-status banner; no such claim anywhere |
| Synthetic service regression coverage | Tested | Run the full repository test suite; the [service workflow](../../.github/workflows/webhook-validation.yml) also runs Q04 service and WSGI tests. Historical runs in TEST_RESULTS.md describe the revision tested, not a standing guarantee. |
| Chat request wait limit; no retry of unconfirmed turns | Implemented, Tested | `test_browser_chat_serializes_turns_and_stops_on_unknown_outcome` exercises a response-body stall with controlled timers. The browser stops waiting and preserves the draft; this does not prove server cancellation. |

## Claim-grade summary

- **Verified on the custom stack:** FSM with logged transitions,
  deterministic policy + documented confidence table, 100%
  below-threshold handoff routing, injection denylist, contradiction
  detection, turn cap (2,000 fuzz conversations, never exceeded),
  adapter-only availability, zero phantom bookings, handoff queue
  workflow, write-time PII masking, retention purge, migration rollback,
  full API + chat demo.
- **Simulated, labeled:** the "intelligence" (scripted rules, not a model);
  booking-provider integration (demo adapter).
- **Synthetic, labeled:** all conversations, contacts, and bookings.
- **Not demonstrated:** real telephony, real scheduling providers,
  model-backed policy, authentication, rate limiting, legal review of
  retention/consent for real caller data.
