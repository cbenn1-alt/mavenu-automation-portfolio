"""Q01 missed-call service tests: ingestion, privacy, workflow, outcomes.

All caller IDs below are synthetic fixtures (fictional 555 numbers).
"""
import json
import sqlite3
from datetime import datetime, timezone

import pytest

from mavenu import missed_calls as mc
from mavenu.db import applied_migrations, get_connection, rollback_migration, run_migrations
from mavenu.validation import ValidationError
from mavenu.workflow import CALL_WORKFLOW, TERMINAL_CALL_STATES, InvalidTransition

T0 = datetime(2026, 10, 23, 12, 0, 0, tzinfo=timezone.utc)

C1 = "7015550142"
C2 = "7015550199"
C3 = "7015550117"


def event(ts, caller, **kw):
    e = {"timestamp": ts, "caller_id": caller}
    e.update(kw)
    return e


# -- caller-ID privacy ---------------------------------------------------------

def test_mask_caller_id_hides_all_but_last_four():
    assert mc.mask_caller_id(C1) == "\u2022" * 6 + "0142"
    assert "701555" not in mc.mask_caller_id(C1)


def test_mask_short_number():
    assert mc.mask_caller_id("1234") == "\u2022" * 4


def test_hash_is_deterministic_and_distinct():
    assert mc.hash_caller_id(C1) == mc.hash_caller_id("(701) 555-0142")
    assert mc.hash_caller_id(C1) != mc.hash_caller_id(C2)
    assert len(mc.hash_caller_id(C1)) == 64


# -- event validation ----------------------------------------------------------

def test_normalize_event_cleans_and_scores_inputs():
    n = mc.normalize_event(event("2026-10-23T10:30:00", "(701) 555-0142",
                                 ring_count="9", duration_seconds=45,
                                 transcript="No heat"))
    assert n["missed_at"] == "2026-10-23T10:30:00+00:00"
    assert n["caller_digits"] == C1
    assert n["ring_count"] == 9
    assert n["duration_seconds"] == 45


def test_normalize_event_rejects_bad_timestamp():
    with pytest.raises(ValidationError) as exc:
        mc.normalize_event(event("not-a-date", C1))
    assert "timestamp" in exc.value.field_errors


def test_normalize_event_rejects_short_caller_id():
    with pytest.raises(ValidationError) as exc:
        mc.normalize_event(event("2026-10-23T10:30:00", "555"))
    assert "caller_id" in exc.value.field_errors


def test_normalize_event_rejects_bad_ring_count():
    for bad in ("many", -1, 61):
        with pytest.raises(ValidationError):
            mc.normalize_event(event("2026-10-23T10:30:00", C1, ring_count=bad))


def test_normalize_event_rejects_non_string_transcript():
    with pytest.raises(ValidationError) as exc:
        mc.normalize_event(event("2026-10-23T10:30:00", C1, transcript=["x"]))
    assert "transcript" in exc.value.field_errors


def test_transcript_capped_at_2000_chars():
    n = mc.normalize_event(event("2026-10-23T10:30:00", C1, transcript="x" * 5000))
    assert len(n["transcript"]) == 2000


# -- ingestion -----------------------------------------------------------------

def test_ingest_event_creates_call(conn):
    r = mc.ingest_event(conn, event("2026-10-23T10:30:00", C1,
                                   ring_count=9, transcript="No heat in the house"),
                        source="webhook", actor="demo", now=T0)
    assert r["public_id"] == "MC-000001"
    assert r["state"] == "pending"
    assert r["duplicate"] is False
    call = mc.get_call(conn, "MC-000001")
    assert call["caller_id_masked"] == "\u2022" * 6 + "0142"
    assert call["caller_id_hash"] == mc.hash_caller_id(C1)
    assert call["urgency_score"] == pytest.approx(0.6)  # 0.20 + 0.10 + 0.20 + 0.10
    events = mc.call_events(conn, call["id"])
    assert [e["event_type"] for e in events] == ["call.received", "call.scored"]
    assert events[0]["actor"] == "demo"


def test_raw_caller_id_never_stored(conn):
    mc.ingest_event(conn, event("2026-10-23T10:30:00", C1,
                               transcript="voicemail text"), now=T0)
    blob = ""
    for table in ("missed_calls", "call_events"):
        for row in conn.execute(f"SELECT * FROM {table}").fetchall():
            blob += " ".join("" if v is None else str(v) for v in dict(row).values())
    assert C1 not in blob
    assert "0142" in blob  # last four visible in the masked form


def test_duplicate_event_does_not_create_new_row(conn):
    first = mc.ingest_event(conn, event("2026-10-23T10:30:00", C1), now=T0)
    second = mc.ingest_event(conn, event("2026-10-23T10:30:00", "(701) 555-0142"), now=T0)
    assert second["duplicate"] is True
    assert second["public_id"] == first["public_id"]
    assert conn.execute("SELECT COUNT(*) c FROM missed_calls").fetchone()["c"] == 1
    types = [e["event_type"] for e in mc.call_events(conn, first["call_id"])]
    assert "call.duplicate_received" in types


def test_out_of_order_timestamps_accepted(conn):
    mc.ingest_event(conn, event("2026-10-23T11:00:00", C1), now=T0)
    mc.ingest_event(conn, event("2026-10-23T09:00:00", C2), now=T0)  # older, later ingested
    rows = conn.execute("SELECT missed_at FROM missed_calls ORDER BY id").fetchall()
    assert rows[1]["missed_at"] < rows[0]["missed_at"]


def test_repeat_caller_gets_repeat_bonus(conn):
    mc.ingest_event(conn, event("2026-10-23T08:00:00", C1), now=T0)
    second = mc.ingest_event(conn, event("2026-10-23T09:00:00", C1), now=T0)
    call = mc.get_call(conn, second["public_id"])
    assert call["urgency_score"] == pytest.approx(0.45)  # 0.20 base + 0.25 repeat
    assert "repeat-caller" in call["flags"]


def test_third_call_in_window_flags_repeat_id_anomaly(conn):
    for ts in ("2026-10-23T08:00:00", "2026-10-23T09:00:00", "2026-10-23T10:00:00"):
        mc.ingest_event(conn, event(ts, C1), now=T0)
    call = mc.get_call(conn, "MC-000003")
    assert "repeat-id-anomaly" in call["flags"]


def test_csv_ingest_batch_with_row_level_errors(conn):
    csv_text = (
        "timestamp,caller_id,ring_count,duration_seconds,transcript\n"
        "2026-10-23T10:00:00,7015550142,9,0,No heat\n"
        "2026-10-23T10:30:00,7015550199,3,0,quote please\n"
        "not-a-date,7015550117,,,\n"
        "2026-10-23T11:00:00,12,,,\n"
    )
    res = mc.ingest_csv(conn, csv_text, source="csv", actor="demo", now=T0)
    assert res["accepted"] == 2
    assert res["rejected"] == 2
    assert res["duplicates"] == 0
    assert {e["row"] for e in res["errors"]} == {4, 5}
    assert res["first_public_id"] == "MC-000001"


def test_csv_ingest_counts_duplicates(conn):
    csv_text = ("timestamp,caller_id\n"
                "2026-10-23T10:00:00,7015550142\n"
                "2026-10-23T10:00:00,7015550142\n")
    res = mc.ingest_csv(conn, csv_text, now=T0)
    assert res["accepted"] == 1
    assert res["duplicates"] == 1


def test_csv_without_header_is_accepted_zero_rows_gracefully(conn):
    res = mc.ingest_csv(conn, "2026-10-23T10:00:00,7015550142\n", now=T0)
    assert res["accepted"] == 0
    assert res["rejected"] == 0


def test_ingest_idempotency_key_replays_without_duplicate(conn):
    payload = event("2026-10-23T10:00:00", C1)
    first = mc.ingest_with_idempotency(conn, payload, idempotency_key="k-1", now=T0)
    second = mc.ingest_with_idempotency(conn, payload, idempotency_key="k-1", now=T0)
    assert first["replayed"] is False
    assert second["replayed"] is True
    assert second["body"] == first["body"]
    assert conn.execute("SELECT COUNT(*) c FROM missed_calls").fetchone()["c"] == 1


# -- claim / assign --------------------------------------------------------------

def test_claim_sets_assignee_without_state_change(conn):
    mc.ingest_event(conn, event("2026-10-23T10:00:00", C1), now=T0)
    call = mc.claim_call(conn, "MC-000001", "Rosa", "agent:demo")
    assert call["assigned_to"] == "Rosa"
    assert call["state"] == "pending"
    types = [e["event_type"] for e in mc.call_events(conn, call["id"])]
    assert "call.claimed" in types


def test_claim_requires_assignee(conn):
    mc.ingest_event(conn, event("2026-10-23T10:00:00", C1), now=T0)
    with pytest.raises(ValidationError):
        mc.claim_call(conn, "MC-000001", "  ", "agent:demo")


def test_claim_unknown_call_raises(conn):
    with pytest.raises(KeyError):
        mc.claim_call(conn, "MC-999999", "Rosa", "agent:demo")


def test_claim_non_pending_call_rejected(conn):
    mc.ingest_event(conn, event("2026-10-23T10:00:00", C1), now=T0)
    mc.log_outcome(conn, "MC-000001", "attempted", "agent:demo", now=T0)
    with pytest.raises(InvalidTransition):
        mc.claim_call(conn, "MC-000001", "Rosa", "agent:demo")


# -- outcome state machine ---------------------------------------------------------

def test_legal_transitions_pass(conn):
    mc.ingest_event(conn, event("2026-10-23T10:00:00", C1), now=T0)
    for to_state in ("attempted", "connected", "booked"):
        call = mc.log_outcome(conn, "MC-000001", to_state, "agent:demo", now=T0)
        assert call["state"] == to_state


def test_attempted_stamps_first_attempt_time(conn):
    mc.ingest_event(conn, event("2026-10-23T10:00:00", C1), now=T0)
    call = mc.log_outcome(conn, "MC-000001", "attempted", "agent:demo", now=T0)
    assert call["attempted_at"] == T0.isoformat()


def test_booked_and_lost_stamp_outcome_time(conn):
    mc.ingest_event(conn, event("2026-10-23T10:00:00", C1), now=T0)
    mc.log_outcome(conn, "MC-000001", "attempted", "agent:demo", now=T0)
    mc.log_outcome(conn, "MC-000001", "connected", "agent:demo", now=T0)
    call = mc.log_outcome(conn, "MC-000001", "booked", "agent:demo", now=T0)
    assert call["outcome_at"] == T0.isoformat()


@pytest.mark.parametrize("from_state,to_state", [
    ("pending", "booked"),
    ("pending", "connected"),
    ("attempted", "pending"),
    ("attempted", "booked"),
    ("connected", "attempted"),
    ("connected", "pending"),
    ("booked", "attempted"),
    ("booked", "lost"),
    ("lost", "pending"),
    ("lost", "attempted"),
])
def test_illegal_transitions_raise(conn, from_state, to_state):
    mc.ingest_event(conn, event("2026-10-23T10:00:00", C1), now=T0)
    path = {"pending": [], "attempted": ["attempted"],
            "connected": ["attempted", "connected"],
            "booked": ["attempted", "connected", "booked"],
            "lost": ["attempted", "lost"]}[from_state]
    for step in path:
        mc.log_outcome(conn, "MC-000001", step, "agent:demo", now=T0)
    with pytest.raises(InvalidTransition):
        mc.log_outcome(conn, "MC-000001", to_state, "agent:demo", now=T0)
    # the failed move must not change state
    assert mc.get_call(conn, "MC-000001")["state"] == from_state


def test_terminal_states_have_no_outgoing_moves():
    for terminal in ("booked", "lost"):
        assert CALL_WORKFLOW.allowed_from(terminal) == set()
    assert TERMINAL_CALL_STATES == {"booked", "lost"}


def test_outcome_unknown_call_raises(conn):
    with pytest.raises(KeyError):
        mc.log_outcome(conn, "MC-999999", "attempted", "agent:demo", now=T0)


def test_pending_can_be_closed_as_lost(conn):
    mc.ingest_event(conn, event("2026-10-23T10:00:00", C1), now=T0)
    call = mc.log_outcome(conn, "MC-000001", "lost", "agent:demo", now=T0)
    assert call["state"] == "lost"
    assert call["outcome_at"] == T0.isoformat()


# -- migration rollback --------------------------------------------------------------

def test_migration_003_down_step_rolls_back_for_real(conn):
    assert "003_missed_calls.sql" in applied_migrations(conn)
    before = {r["name"] for r in
              conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert {"missed_calls", "call_events", "call_idempotency_keys",
            "owner_notifications"} <= before

    assert rollback_migration(conn, "003_missed_calls.sql") is True

    after = {r["name"] for r in
             conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "missed_calls" not in after
    assert "call_events" not in after
    assert "003_missed_calls.sql" not in applied_migrations(conn)
    # P01/P02 tables untouched
    assert {"leads", "requests"} <= after

    # re-apply works
    assert run_migrations(conn) == ["003_missed_calls.sql"]
    assert "missed_calls" in {
        r["name"] for r in
        conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }


def test_rollback_unapplied_migration_is_noop(conn):
    rollback_migration(conn, "003_missed_calls.sql")
    assert rollback_migration(conn, "003_missed_calls.sql") is False
    run_migrations(conn)

def _operator_update(conn, operation):
    if operation == "claim":
        return mc.claim_call(conn, "MC-000001", "Rosa", "agent:demo")
    return mc.log_outcome(conn, "MC-000001", "attempted", "agent:demo", now=T0)


@pytest.mark.parametrize("operation", ["claim", "outcome"])
def test_operator_update_cannot_overwrite_newer_terminal_state(conn, settings, monkeypatch, operation):
    mc.ingest_event(conn, event("2026-10-23T10:00:00", C1), now=T0)
    read = mc.get_call
    raced = False

    def read_with_interleaving(db, public_id):
        nonlocal raced
        original = read(db, public_id)
        if not raced:
            raced = True
            other = get_connection(settings.db_path)
            try:
                mc.log_outcome(other, public_id, "lost", "agent:other", now=T0)
            finally:
                other.close()
        return original

    with monkeypatch.context() as patch:
        patch.setattr(mc, "get_call", read_with_interleaving)
        with pytest.raises(InvalidTransition):
            _operator_update(conn, operation)
    call = read(conn, "MC-000001")
    assert call["state"] == "lost"
    assert call["assigned_to"] is None
    assert call["attempted_at"] is None
    assert [row["event_type"] for row in mc.call_events(conn, call["id"])] == [
        "call.received", "call.scored", "call.lost"
    ]


@pytest.mark.parametrize("operation", ["claim", "outcome"])
def test_operator_update_rolls_back_when_audit_write_fails(conn, monkeypatch, operation):
    mc.ingest_event(conn, event("2026-10-23T10:00:00", C1), now=T0)
    before = mc.get_call(conn, "MC-000001")
    history = mc.call_events(conn, before["id"])

    def fail_audit(*args, **kwargs):
        raise sqlite3.OperationalError("test audit write failure")

    with monkeypatch.context() as patch:
        patch.setattr(mc, "_record_call_event", fail_audit)
        with pytest.raises(sqlite3.OperationalError, match="audit write failure"):
            _operator_update(conn, operation)
    assert mc.get_call(conn, "MC-000001") == before
    assert mc.call_events(conn, before["id"]) == history

def _overdue_call(conn):
    mc.ingest_event(conn, event("2026-10-23T07:00:00", C1), now=T0)
    conn.execute("UPDATE missed_calls SET urgency_score = 0.85")
    conn.commit()
    return mc.get_call(conn, "MC-000001")


@pytest.mark.parametrize("winner", ["sweep", "operator"])
def test_sla_sweep_revalidates_stale_candidate(conn, settings, monkeypatch, winner):
    call = _overdue_call(conn)
    age = mc._age_hours
    raced = False

    def age_with_interleaving(ts, now):
        nonlocal raced
        if not raced:
            raced = True
            other = get_connection(settings.db_path)
            try:
                if winner == "sweep":
                    assert len(mc.sweep_sla(other, now=T0)) == 1
                else:
                    mc.log_outcome(other, call["public_id"], "attempted", "agent:demo", now=T0)
            finally:
                other.close()
        return age(ts, now)

    monkeypatch.setattr(mc, "_age_hours", age_with_interleaving)
    assert mc.sweep_sla(conn, now=T0) == []
    expected = int(winner == "sweep")
    assert conn.execute("SELECT COUNT(*) FROM owner_notifications").fetchone()[0] == expected
    assert sum(row["event_type"] == "call.escalated" for row in mc.call_events(conn, call["id"])) == expected


def test_sla_sweep_rolls_back_notification_and_flag_on_audit_failure(conn, monkeypatch):
    call = _overdue_call(conn)
    history = mc.call_events(conn, call["id"])

    def fail_audit(*args, **kwargs):
        raise sqlite3.OperationalError("test audit write failure")

    with monkeypatch.context() as patch:
        patch.setattr(mc, "_record_call_event", fail_audit)
        with pytest.raises(sqlite3.OperationalError, match="audit write failure"):
            mc.sweep_sla(conn, now=T0)
    assert mc.get_call(conn, call["public_id"]) == call
    assert conn.execute("SELECT COUNT(*) FROM owner_notifications").fetchone()[0] == 0
    assert mc.call_events(conn, call["id"]) == history
    assert len(mc.sweep_sla(conn, now=T0)) == 1


def test_dashboard_uses_one_snapshot_across_committed_callback_and_ingestion(conn, settings):
    assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    mc.ingest_event(conn, event("2026-10-23T10:00:00", C1), now=T0)
    original = mc.dashboard_stats(conn)

    class InterleavedRead:
        committed = False

        def __getattr__(self, name):
            return getattr(conn, name)

        def execute(self, sql, *args):
            if not self.committed and "SELECT COUNT(*) AS c FROM missed_calls" in sql:
                self.committed = True
                writer = get_connection(settings.db_path)
                try:
                    mc.log_outcome(writer, "MC-000001", "attempted", "synthetic-reviewer", now=T0)
                    mc.ingest_event(writer, event("2026-10-23T11:00:00", C2), now=T0)
                finally:
                    writer.close()
            return conn.execute(sql, *args)

    reader = InterleavedRead()
    assert mc.dashboard_stats(reader) == original
    assert reader.committed and not conn.in_transaction
    fresh = mc.dashboard_stats(conn)
    assert fresh["total"] == 2
    assert fresh["by_state"] == {"attempted": 1, "pending": 1}
    assert fresh["attempted_calls"] == 1
    assert fresh["median_time_to_callback_minutes"] == 120.0


def test_dashboard_does_not_commit_caller_work(conn):
    conn.execute("BEGIN")
    conn.execute("CREATE TABLE dashboard_caller_work (value INTEGER)")
    conn.execute("INSERT INTO dashboard_caller_work VALUES (1)")
    assert mc.dashboard_stats(conn)["total"] == 0
    assert conn.in_transaction
    assert conn.execute("SELECT value FROM dashboard_caller_work").fetchone()[0] == 1
    conn.rollback()
    assert conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE name = 'dashboard_caller_work'"
    ).fetchone()[0] == 0


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("is_csv", [False, True])
def test_idempotent_intake_rolls_back_on_response_insert_failure(conn, nested, is_csv):
    conn.execute("""
        CREATE TEMP TRIGGER fail_call_response BEFORE INSERT ON call_idempotency_keys
        BEGIN SELECT RAISE(ABORT, 'synthetic response failure'); END
    """)
    original = list(conn.iterdump())
    if nested:
        conn.execute("BEGIN")
        conn.execute("CREATE TABLE call_caller_work (value INTEGER)")
    before = list(conn.iterdump())
    data = (f"timestamp,caller_id\n2026-10-23T10:00:00,{C1}\ninvalid,{C2}\n"
            if is_csv else event("2026-10-23T10:00:00", C1))
    args = {"idempotency_key": "atomic-intake", "is_csv": is_csv, "now": T0}
    with pytest.raises(sqlite3.IntegrityError, match="synthetic response failure"):
        mc.ingest_with_idempotency(conn, data, **args)
    assert list(conn.iterdump()) == before
    assert conn.in_transaction is nested
    conn.execute("DROP TRIGGER fail_call_response")
    success = mc.ingest_with_idempotency(conn, data, **args)
    if is_csv:
        assert (success["body"]["accepted"], success["body"]["rejected"]) == (1, 1)
    assert mc.ingest_with_idempotency(conn, None, **args) == {**success, "replayed": True}
    assert conn.execute("SELECT COUNT(*) FROM missed_calls").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM call_events").fetchone()[0] == 2
    assert conn.in_transaction is nested
    if nested:
        conn.rollback()
        assert list(conn.iterdump()) == original


def test_idempotency_worker_that_locks_second_replays_first_response(conn, settings):
    writer = get_connection(settings.db_path)

    class InterleavedIntake:
        first = None

        def __getattr__(self, name):
            return getattr(conn, name)

        def execute(self, sql, *args):
            if sql == "BEGIN IMMEDIATE" and self.first is None:
                self.first = mc.ingest_with_idempotency(
                    writer, event("2026-10-23T10:00:00", C1),
                    idempotency_key="overlap", now=T0,
                )
            return conn.execute(sql, *args)

    try:
        waiting = InterleavedIntake()
        replay = mc.ingest_with_idempotency(
            waiting, event("2026-10-23T11:00:00", C2),
            idempotency_key="overlap", now=T0,
        )
        assert waiting.first is not None
        assert replay == {**waiting.first, "replayed": True}
        assert conn.execute("SELECT COUNT(*) FROM missed_calls").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM call_events").fetchone()[0] == 2
    finally:
        writer.close()


def test_failed_intake_does_not_erase_expired_key(conn):
    first = mc.ingest_with_idempotency(
        conn, event("2026-10-23T10:00:00", C1), idempotency_key="expired", now=T0,
    )
    conn.execute("UPDATE call_idempotency_keys SET created_at = '2000-01-01T00:00:00+00:00'")
    conn.commit()
    conn.execute("""
        CREATE TEMP TRIGGER fail_refreshed_key BEFORE INSERT ON call_idempotency_keys
        BEGIN SELECT RAISE(ABORT, 'synthetic expired key failure'); END
    """)
    before = list(conn.iterdump())
    next_request = event("2026-10-23T11:00:00", C2)
    with pytest.raises(sqlite3.IntegrityError, match="synthetic expired key failure"):
        mc.ingest_with_idempotency(conn, next_request, idempotency_key="expired", now=T0)
    assert list(conn.iterdump()) == before
    conn.execute("DROP TRIGGER fail_refreshed_key")
    second = mc.ingest_with_idempotency(conn, next_request, idempotency_key="expired", now=T0)
    assert not second["replayed"]
    assert second["body"]["call_id"] != first["body"]["call_id"]


@pytest.mark.parametrize("header", ["timestamp,caller_id,caller_id", "timestamp,caller_id, "])
def test_csv_rejects_ambiguous_header_without_importing_rows(conn, header):
    before = list(conn.iterdump())
    result = mc.ingest_csv(conn, header + f"\n2026-10-23T10:00:00,{C1},{C2}\n", now=T0)
    assert (result["accepted"], result["duplicates"], result["rejected"]) == (0, 0, 1)
    assert result["errors"][0]["row"] == 1
    assert "header" in result["errors"][0]["fields"]
    assert list(conn.iterdump()) == before


@pytest.mark.parametrize("keyed", [False, True])
def test_csv_skips_surplus_cells_and_reports_physical_start_lines(conn, keyed):
    raw = (
        "timestamp,caller_id,transcript\r\n"
        f'2026-10-23T10:00:00,{C1},"water, leak\r\nplease help"\r\n'
        "\r\n"
        f"2026-10-23T11:00:00,{C2},extra,cell\r\n"
        f"invalid,{C2}\r\n"
        f"2026-10-23T11:00:00,{C2}\r\n"
    )
    result = (mc.ingest_with_idempotency(
        conn, raw, idempotency_key="csv-shape", is_csv=True, now=T0,
    )["body"] if keyed else mc.ingest_csv(conn, raw, now=T0))
    assert (result["accepted"], result["duplicates"], result["rejected"]) == (2, 0, 2)
    assert [row["row"] for row in result["errors"]] == [5, 6]
    assert [set(row["fields"]) for row in result["errors"]] == [{"columns"}, {"timestamp"}]
    assert mc.get_call(conn, result["first_public_id"])["transcript"] == "water, leak\r\nplease help"


@pytest.mark.parametrize("keyed", [False, True])
@pytest.mark.parametrize("header_error", [False, True])
def test_csv_framing_error_does_not_import_valid_prefix(conn, keyed, header_error):
    raw = ('timestamp,"unfinished header\r\n' if header_error else
           "timestamp,caller_id,transcript\r\n"
           f'2026-10-23T10:00:00,{C1},"line one\r\nline two"\r\n'
           "\r\n"
           f'2026-10-23T11:00:00,{C2},"unfinished\r\nstill open')
    if keyed:
        response = mc.ingest_with_idempotency(
            conn, raw, is_csv=True, idempotency_key="csv-framing", now=T0,
        )
        result = response["body"]
        replay = mc.ingest_with_idempotency(
            conn, "uninspected", is_csv=True, idempotency_key="csv-framing", now=T0,
        )
        assert replay == {**response, "replayed": True}
    else:
        result = mc.ingest_csv(conn, raw, now=T0)
    assert result == {
        "accepted": 0, "duplicates": 0, "rejected": 1,
        "errors": [{"row": 1 if header_error else 5, "fields": {"csv": "Malformed CSV record."}}],
        "first_public_id": None,
    }
    assert conn.execute("SELECT COUNT(*) FROM missed_calls").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM call_events").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM call_idempotency_keys").fetchone()[0] == int(keyed)


@pytest.mark.parametrize("operation,event_type", [
    ("claim", "call.claimed"), ("outcome", "call.attempted"),
])
def test_operator_action_preserves_caller_transaction(conn, operation, event_type):
    mc.ingest_event(conn, event("2026-10-23T10:00:00", C1), now=T0)
    original = list(conn.iterdump())
    conn.execute("BEGIN")
    conn.execute("CREATE TABLE operator_caller_work (value TEXT)")
    conn.execute("INSERT INTO operator_caller_work VALUES ('caller')")
    conn.execute(f"""
        CREATE TEMP TRIGGER fail_operator_audit BEFORE INSERT ON call_events
        WHEN NEW.event_type = '{event_type}'
        BEGIN SELECT RAISE(ABORT, 'synthetic operator audit failure'); END
    """)
    before = list(conn.iterdump())
    with pytest.raises(sqlite3.IntegrityError, match="synthetic operator audit failure"):
        _operator_update(conn, operation)
    assert conn.in_transaction
    assert list(conn.iterdump()) == before
    assert conn.execute("SELECT value FROM operator_caller_work").fetchone()[0] == "caller"
    conn.execute("DROP TRIGGER fail_operator_audit")
    updated = _operator_update(conn, operation)
    assert conn.in_transaction
    assert mc.call_events(conn, updated["id"])[-1]["event_type"] == event_type
    conn.rollback()
    assert list(conn.iterdump()) == original


def test_call_detail_keeps_state_actions_and_audit_on_one_wal_snapshot(conn, settings):
    assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    mc.ingest_event(conn, event("2026-10-23T10:00:00", C1), now=T0)
    prior = mc.get_call_detail(conn, "MC-000001")

    class InterleavedRead:
        committed = False

        def __getattr__(self, name):
            return getattr(conn, name)

        def execute(self, sql, *args):
            if not self.committed and "SELECT * FROM call_events" in sql:
                self.committed = True
                writer = get_connection(settings.db_path)
                try:
                    mc.log_outcome(writer, "MC-000001", "attempted", "synthetic-reviewer", now=T0)
                finally:
                    writer.close()
            return conn.execute(sql, *args)

    reader = InterleavedRead()
    assert mc.get_call_detail(reader, "MC-000001") == prior
    assert reader.committed and not conn.in_transaction
    fresh = mc.get_call_detail(conn, "MC-000001")
    assert fresh["state"] == "attempted"
    assert fresh["allowed_transitions"] == ["connected", "lost"]
    assert fresh["events"][-1]["event_type"] == "call.attempted"


def test_call_detail_preserves_caller_transaction(conn):
    conn.execute("BEGIN")
    mc.ingest_event(conn, event("2026-10-23T10:00:00", C1), now=T0)
    assert mc.get_call_detail(conn, "MC-000001")["state"] == "pending"
    assert mc.get_call_detail(conn, "missing") is None
    assert conn.in_transaction
    conn.rollback()
    assert mc.get_call_detail(conn, "MC-000001") is None
    assert not conn.in_transaction


@pytest.mark.parametrize("nested", [False, True])
def test_sla_escalation_keeps_earlier_success_and_caller_ownership(conn, nested):
    for caller in (C1, C2):
        mc.ingest_event(conn, event("2026-10-23T07:00:00", caller), now=T0)
    conn.execute("UPDATE missed_calls SET urgency_score = 0.85")
    conn.commit()
    original = list(conn.iterdump())
    if nested:
        conn.execute("BEGIN")
        conn.execute("CREATE TABLE sla_caller_work (value TEXT)")
        conn.execute("INSERT INTO sla_caller_work VALUES ('caller')")
    conn.execute("""
        CREATE TEMP TRIGGER fail_second_sla_audit BEFORE INSERT ON call_events
        WHEN NEW.event_type = 'call.escalated'
             AND (SELECT COUNT(*) FROM owner_notifications) = 2
        BEGIN SELECT RAISE(ABORT, 'synthetic second escalation audit failure'); END
    """)
    with pytest.raises(sqlite3.IntegrityError, match="synthetic second escalation audit failure"):
        mc.sweep_sla(conn, now=T0)
    assert conn.in_transaction is nested
    assert conn.execute("SELECT SUM(escalated) FROM missed_calls").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM owner_notifications").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM call_events WHERE event_type='call.escalated'").fetchone()[0] == 1
    if nested:
        assert conn.execute("SELECT value FROM sla_caller_work").fetchone()[0] == "caller"
    conn.execute("DROP TRIGGER fail_second_sla_audit")
    assert len(mc.sweep_sla(conn, now=T0)) == 1
    assert mc.sweep_sla(conn, now=T0) == []
    assert conn.in_transaction is nested
    if nested:
        conn.rollback()
        assert list(conn.iterdump()) == original


def test_dedup_matches_existing_offset_without_collapsing_fractional_instants(conn):
    original = mc.ingest_event(conn, event("2026-10-23T05:30:00.123456-05:00", C1), now=T0)
    duplicate = mc.ingest_event(conn, event("2026-10-23T10:30:00.123456Z", C1), now=T0)
    later = mc.ingest_event(conn, event("2026-10-23T10:30:00.123457Z", C1), now=T0)
    assert duplicate["duplicate"] and duplicate["public_id"] == original["public_id"]
    assert later["duplicate"] is False
    assert mc.get_call(conn, original["public_id"])["missed_at"] == "2026-10-23T05:30:00.123456-05:00"
    assert mc.dashboard_stats(conn)["total"] == 2


@pytest.mark.parametrize(("stamp", "expected"), [
    ("2026-10-22T05:00:00-05:00", 1),  # exactly 24 hours earlier
    ("2026-10-22T11:59:59.999999+02:00", 0),  # outside by one microsecond
    ("2026-10-23T11:00:00+02:00", 1),  # one hour earlier
    ("2026-10-23T06:00:00-05:00", 0),  # one hour later, received out of order
])
def test_repeat_window_compares_instants_at_boundary_and_excludes_future(conn, stamp, expected):
    mc.ingest_event(conn, event(stamp, C1), now=T0)
    current = mc.ingest_event(conn, event("2026-10-23T10:00:00Z", C1), now=T0)
    received = mc.call_events(conn, current["call_id"])[0]
    assert json.loads(received["detail"])["repeat_count"] == expected


def test_third_call_with_mixed_offsets_flags_repeat_anomaly(conn):
    for stamp in ("2026-10-23T11:00:00+02:00", "2026-10-23T09:30:00Z"):
        mc.ingest_event(conn, event(stamp, C1), now=T0)
    current = mc.ingest_event(conn, event("2026-10-23T10:00:00Z", C1), now=T0)
    assert "repeat-id-anomaly" in current["flags"]
