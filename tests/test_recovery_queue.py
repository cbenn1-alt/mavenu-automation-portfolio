"""Q01 recovery-queue tests: priority, SLA escalation, dashboard, web API.

Clock: T0 = 2026-10-23T12:00:00Z is passed explicitly everywhere time
matters, so assertions are equality checks, not ranges.
"""
import json
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import pytest

from mavenu import missed_calls as mc
from tests.conftest import wsgi_call

T0 = datetime(2026, 10, 23, 12, 0, 0, tzinfo=timezone.utc)

# HOT scores 0.60 in business hours, 0.75 after-hours:
#   base 0.20 + voicemail 0.10 + emergency 0.20 + rings 0.10 (+ after-hours 0.15)
HOT = {"transcript": "No heat in the house", "ring_count": 9}
# COLD scores 0.35 in business hours (base 0.20 + voicemail 0.10 + soft 0.05)
COLD = {"transcript": "Looking for a quote", "ring_count": 3}


def ts(hours_before_t0):
    return (T0 - timedelta(hours=hours_before_t0)).isoformat()


# -- priority queue --------------------------------------------------------------

def test_queue_orders_by_score_times_age_decay(conn):
    # evening timestamps -> after-hours bonus -> score 0.75 for the HOT calls
    mc.ingest_event(conn, {"timestamp": "2026-10-22T22:00:00",
                           "caller_id": "7015550101", **HOT}, now=T0)   # old hot
    mc.ingest_event(conn, {"timestamp": "2026-10-23T06:00:00",
                           "caller_id": "7015550102", **HOT}, now=T0)   # new hot
    mc.ingest_event(conn, {"timestamp": "2026-10-23T11:30:00",
                           "caller_id": "7015550103", **COLD}, now=T0)  # new cold
    queue = mc.priority_queue(conn, now=T0)
    assert [c["public_id"] for c in queue] == ["MC-000002", "MC-000001", "MC-000003"]
    assert queue[0]["priority"] > queue[1]["priority"] > queue[2]["priority"]


def test_priority_decay_formula(conn):
    mc.ingest_event(conn, {"timestamp": "2026-10-22T12:00:00",
                           "caller_id": "7015550101", **HOT}, now=T0)
    (entry,) = mc.priority_queue(conn, now=T0)
    assert entry["age_hours"] == pytest.approx(24.0)
    # business-hours score is 0.60; it halves at 24h of age
    assert entry["urgency_score"] == pytest.approx(0.6)
    assert entry["priority"] == pytest.approx(0.3)


@pytest.mark.parametrize(("hours", "expected"), [(0, 0.6), (24, 0.3), (48, 0.15), (72, 0.075)])
def test_priority_repeats_24_hour_half_life(hours, expected):
    assert mc.priority_of(0.6, hours) == expected


def test_queue_uses_repeated_half_life_and_clamps_future_age(conn):
    mc.ingest_event(conn, {"timestamp": ts(48), "caller_id": "7015550101"}, now=T0)
    mc.ingest_event(conn, {"timestamp": ts(-1), "caller_id": "7015550102"}, now=T0)
    conn.executemany(
        "UPDATE missed_calls SET urgency_score = ? WHERE public_id = ?",
        ((0.6, "MC-000001"), (0.18, "MC-000002")),
    )
    queue = mc.priority_queue(conn, now=T0)
    assert [(row["public_id"], row["age_hours"], row["priority"]) for row in queue] == [
        ("MC-000002", 0.0, 0.18), ("MC-000001", 48.0, 0.15),
    ]


def test_queue_excludes_non_pending(conn):
    mc.ingest_event(conn, {"timestamp": ts(1), "caller_id": "7015550101"}, now=T0)
    mc.log_outcome(conn, "MC-000001", "attempted", "agent:demo", now=T0)
    assert mc.priority_queue(conn, now=T0) == []


def test_queue_limit(conn):
    for i in range(5):
        mc.ingest_event(conn, {"timestamp": ts(1), "caller_id": f"70155501{i:02d}"}, now=T0)
    assert len(mc.priority_queue(conn, now=T0, limit=3)) == 3


# -- SLA escalation ------------------------------------------------------------------

def test_sla_sweep_escalates_aging_high_urgency(conn):
    # 2026-10-23T03:00:00 is after-hours -> HOT scores 0.75 there
    mc.ingest_event(conn, {"timestamp": "2026-10-23T03:00:00",
                           "caller_id": "7015550101", **HOT}, now=T0)  # 0.75, 9h
    mc.ingest_event(conn, {"timestamp": "2026-10-23T11:00:00",
                           "caller_id": "7015550102", **HOT}, now=T0)  # 0.60, 1h
    mc.ingest_event(conn, {"timestamp": "2026-10-23T03:00:00",
                           "caller_id": "7015550103", **COLD}, now=T0)  # 0.50, 9h
    escalated = mc.sweep_sla(conn, now=T0, sla_hours=2.0, urgency_threshold=0.7)
    assert [c["public_id"] for c in escalated] == ["MC-000001"]
    call = mc.get_call(conn, "MC-000001")
    assert call["escalated"] == 1
    notes = conn.execute("SELECT * FROM owner_notifications").fetchall()
    assert len(notes) == 1
    assert notes[0]["status"] == "queued-stub"
    assert "No real message was sent" in notes[0]["message"]
    types = [e["event_type"] for e in mc.call_events(conn, call["id"])]
    assert "call.escalated" in types


def test_sla_sweep_is_idempotent(conn):
    mc.ingest_event(conn, {"timestamp": "2026-10-23T03:00:00",
                           "caller_id": "7015550101", **HOT}, now=T0)
    mc.sweep_sla(conn, now=T0)
    mc.sweep_sla(conn, now=T0)
    assert conn.execute("SELECT COUNT(*) c FROM owner_notifications").fetchone()["c"] == 1


def test_sla_sweep_skips_attempted_calls(conn):
    mc.ingest_event(conn, {"timestamp": "2026-10-23T03:00:00",
                           "caller_id": "7015550101", **HOT}, now=T0)
    mc.log_outcome(conn, "MC-000001", "attempted", "agent:demo", now=T0)
    assert mc.sweep_sla(conn, now=T0) == []


# -- ingestion-lag alert -----------------------------------------------------------

def test_lag_report_quiet_when_feed_current(conn):
    mc.ingest_event(conn, {"timestamp": ts(1), "caller_id": "7015550101"}, now=T0)
    report = mc.ingestion_lag_report(conn, now=T0, max_gap_hours=6.0)
    assert report["alert"] is False
    assert report["gap_hours"] == pytest.approx(1.0)


def test_lag_report_alerts_on_stale_feed(conn):
    mc.ingest_event(conn, {"timestamp": ts(10), "caller_id": "7015550101"}, now=T0)
    report = mc.ingestion_lag_report(conn, now=T0, max_gap_hours=6.0)
    assert report["alert"] is True
    assert "stale" in report["message"].lower()


def test_lag_report_empty_db(conn):
    report = mc.ingestion_lag_report(conn, now=T0)
    assert report["alert"] is False
    assert report["newest_missed_at"] is None


# -- dashboard reconciliation --------------------------------------------------------

def seed_three(conn):
    """3 calls; attempt all at T0; book the first, lose the second."""
    for i, h in enumerate((2, 1, 0.5)):
        mc.ingest_event(conn, {"timestamp": ts(h), "caller_id": f"70155501{i:02d}"}, now=T0)
    for pid in ("MC-000001", "MC-000002", "MC-000003"):
        mc.log_outcome(conn, pid, "attempted", "agent:demo", now=T0)
    mc.log_outcome(conn, "MC-000001", "connected", "agent:demo", now=T0)
    mc.log_outcome(conn, "MC-000001", "booked", "agent:demo", now=T0)
    mc.log_outcome(conn, "MC-000002", "lost", "agent:demo", now=T0)


def test_dashboard_reconciles_with_source_rows(conn):
    seed_three(conn)
    s = mc.dashboard_stats(conn, now=T0)

    # independent re-computation, no shared code path with dashboard_stats()
    total = conn.execute("SELECT COUNT(*) c FROM missed_calls").fetchone()["c"]
    by_state = {r["state"]: r["c"] for r in
                conn.execute("SELECT state, COUNT(*) c FROM missed_calls GROUP BY state")}
    assert s["total"] == total == 3
    assert s["by_state"] == by_state == {"booked": 1, "attempted": 1, "lost": 1}
    assert s["booked"] == 1
    # dashboard rounds rates to 4 decimals; compare against the rounded value
    assert s["recovery_rate"] == round(1 / 3, 4)
    assert s["contact_rate"] == round(1 / 3, 4)  # connected absorbed into booked

    rows = conn.execute(
        """
        SELECT m.missed_at, MIN(e.created_at) AS first_attempt
        FROM missed_calls m
        JOIN call_events e ON e.call_id = m.id AND e.event_type = 'call.attempted'
        GROUP BY m.id
        """
    ).fetchall()
    minutes = sorted(
        (datetime.fromisoformat(r["first_attempt"]) -
         datetime.fromisoformat(r["missed_at"])).total_seconds() / 60.0
        for r in rows
    )
    assert minutes == [30.0, 60.0, 120.0]
    assert s["median_time_to_callback_minutes"] == pytest.approx(60.0)
    assert s["attempted_calls"] == 3


def test_dashboard_empty_db(conn):
    s = mc.dashboard_stats(conn, now=T0)
    assert s["total"] == 0
    assert s["recovery_rate"] == 0.0
    assert s["median_time_to_callback_minutes"] is None


def test_full_pipeline_csv_to_queue_to_outcome_to_dashboard(conn):
    csv_text = (
        "timestamp,caller_id,ring_count,duration_seconds,transcript\n"
        f"{ts(4)},7015550101,9,0,No heat in the house\n"
        f"{ts(2)},7015550102,3,0,quote please\n"
    )
    res = mc.ingest_csv(conn, csv_text, source="csv", actor="demo", now=T0)
    assert res["accepted"] == 2 and res["rejected"] == 0

    queue = mc.priority_queue(conn, now=T0)
    top = queue[0]
    mc.claim_call(conn, top["public_id"], "Rosa", "agent:demo")
    mc.log_outcome(conn, top["public_id"], "attempted", "agent:demo", now=T0)
    mc.log_outcome(conn, top["public_id"], "connected", "agent:demo", now=T0)
    mc.log_outcome(conn, top["public_id"], "booked", "agent:demo", now=T0)

    s = mc.dashboard_stats(conn, now=T0)
    assert s["total"] == 2
    assert s["by_state"] == {"booked": 1, "pending": 1}
    assert s["recovery_rate"] == pytest.approx(0.5)
    # totals reconcile with raw SQL
    assert sum(s["by_state"].values()) == s["total"]


# -- performance -----------------------------------------------------------------------

def test_ingestion_p95_under_5ms_per_event(conn):
    n = 2000
    timings = []
    for i in range(n):
        payload = {"timestamp": ts(i % 48 + 1),
                   "caller_id": f"701555{(i % 9000) + 1000:04d}",
                   "ring_count": i % 12, "transcript": "No heat" if i % 7 == 0 else ""}
        start = time.perf_counter()
        mc.ingest_event(conn, payload, now=T0)
        timings.append((time.perf_counter() - start) * 1000.0)
    timings.sort()
    p95 = timings[int(0.95 * n)]
    assert p95 < 5.0, f"ingestion p95 {p95:.2f} ms exceeds 5 ms budget"
    assert conn.execute("SELECT COUNT(*) c FROM missed_calls").fetchone()["c"] == n


# -- web + API --------------------------------------------------------------------------

def json_call(app, method, path, payload=None, headers=None):
    body = json.dumps(payload).encode() if payload is not None else b""
    return wsgi_call(app, method, path, body=body, headers=headers)


def test_hub_lists_q01(app):
    status, _, body = wsgi_call(app, "GET", "/")
    assert status == 200
    assert b"Q01" in body


def test_q01_form_page_renders(app):
    status, _, body = wsgi_call(app, "GET", "/project_q01")
    assert status == 200
    assert b"Missed-Call Recovery" in body


def test_q01_html_import_single_event_redirects(app):
    form = urlencode({"timestamp": "2026-10-23T10:00:00",
                      "caller_id": "7015550142", "ring_count": "5",
                      "idempotency_key": "html-1"})
    status, headers, _ = wsgi_call(app, "POST", "/project_q01/import",
                                  body=form.encode(),
                                  content_type="application/x-www-form-urlencoded")
    assert status == 303
    assert headers["Location"] == "/project_q01/queue"


def test_q01_queue_and_dashboard_pages(app, settings):
    conn = __import__("mavenu.db", fromlist=["get_connection"]).get_connection(settings.db_path)
    mc.ingest_event(conn, {"timestamp": ts(1), "caller_id": "7015550142"}, now=T0)
    conn.close()
    status, _, body = wsgi_call(app, "GET", "/project_q01/queue")
    assert status == 200
    assert b"MC-000001" in body
    status, _, body = wsgi_call(app, "GET", "/project_q01/dashboard")
    assert status == 200
    assert b"Recovery rate" in body


def test_api_ingest_event_201(app):
    status, _, body = json_call(app, "POST", "/api/missed-calls",
                               {"timestamp": "2026-10-23T10:00:00",
                                "caller_id": "7015550142", "ring_count": 4})
    assert status == 201
    payload = json.loads(body)
    assert payload["public_id"] == "MC-000001"
    assert payload["state"] == "pending"


def test_api_ingest_invalid_returns_422(app):
    status, _, body = json_call(app, "POST", "/api/missed-calls",
                               {"timestamp": "bad", "caller_id": "12"})
    assert status == 422
    assert "validation_failed" in body.decode()


def test_api_ingest_idempotency_replays(app):
    headers = {"Idempotency-Key": "api-k-1"}
    p1 = json_call(app, "POST", "/api/missed-calls",
                   {"timestamp": "2026-10-23T10:00:00", "caller_id": "7015550142"},
                   headers=headers)
    p2 = json_call(app, "POST", "/api/missed-calls",
                   {"timestamp": "2026-10-23T10:00:00", "caller_id": "7015550142"},
                   headers=headers)
    assert p1[0] == 201
    assert p2[0] == 200
    assert json.loads(p2[2])["replayed"] is True


def test_api_import_csv(app):
    csv_text = ("timestamp,caller_id,ring_count\n"
                "2026-10-23T10:00:00,7015550142,5\n"
                "2026-10-23T10:30:00,7015550199,3\n")
    status, _, body = json_call(app, "POST", "/api/missed-calls/import", {"csv": csv_text})
    assert status == 201
    assert json.loads(body)["accepted"] == 2


def test_api_claim_and_outcome_flow(app):
    json_call(app, "POST", "/api/missed-calls",
              {"timestamp": "2026-10-23T10:00:00", "caller_id": "7015550142"})
    status, _, body = json_call(app, "POST", "/api/missed-calls/MC-000001/claim",
                               {"assignee": "Rosa", "actor": "agent:demo"})
    assert status == 200
    assert json.loads(body)["assigned_to"] == "Rosa"
    for to_state in ("attempted", "connected", "booked"):
        status, _, body = json_call(app, "POST", "/api/missed-calls/MC-000001/outcome",
                                   {"to_state": to_state, "actor": "agent:demo"})
        assert status == 200
        assert json.loads(body)["state"] == to_state


def test_api_illegal_outcome_returns_409(app):
    json_call(app, "POST", "/api/missed-calls",
              {"timestamp": "2026-10-23T10:00:00", "caller_id": "7015550142"})
    status, _, body = json_call(app, "POST", "/api/missed-calls/MC-000001/outcome",
                               {"to_state": "booked", "actor": "agent:demo"})
    assert status == 409
    assert "action_rejected" in body.decode()


def test_api_get_call_detail(app):
    json_call(app, "POST", "/api/missed-calls",
              {"timestamp": "2026-10-23T10:00:00", "caller_id": "7015550142"})
    status, _, body = json_call(app, "GET", "/api/missed-calls/MC-000001")
    assert status == 200
    payload = json.loads(body)
    assert payload["caller_id_masked"].endswith("0142")
    assert "caller_id" not in payload or "7015550142" not in json.dumps(payload)
    assert payload["allowed_transitions"] == ["attempted", "lost"]
    assert any(e["event_type"] == "call.scored" for e in payload["events"])


def test_api_unknown_call_404(app):
    status, _, _ = json_call(app, "GET", "/api/missed-calls/MC-999999")
    assert status == 404


def test_api_dashboard_and_sweep(app):
    json_call(app, "POST", "/api/missed-calls",
              {"timestamp": "2020-01-01T03:00:00", "caller_id": "7015550142",
               "ring_count": 9, "transcript": "No heat in the house"})
    status, _, body = json_call(app, "GET", "/api/missed-calls/dashboard")
    assert status == 200
    dash = json.loads(body)
    assert dash["total"] == 1
    assert dash["high_urgency_pending"] == 1
    status, _, body = json_call(app, "POST", "/api/missed-calls/sla-sweep")
    assert status == 200
    assert json.loads(body)["escalated"] == ["MC-000001"]


def test_api_queue_lists_pending(app, monkeypatch):
    monkeypatch.setattr(mc, "_now_or", lambda now: T0 if now is None else now)
    json_call(app, "POST", "/api/missed-calls",
              {"timestamp": "2026-10-23T10:00:00", "caller_id": "7015550142"})
    status, _, body = json_call(app, "GET", "/api/missed-calls/queue")
    assert status == 200
    payload = json.loads(body)
    assert payload["pending"] == 1
    assert payload["queue"][0]["priority"] > 0


def test_q01_browser_csv_shows_bounded_row_feedback(app):
    csv_text = (
        "\r\ntimestamp,caller_id,transcript\r\n"
        '2026-10-23T10:00:00,7015550142,"first\r\nsecond"\r\n'
        "invalid,7015550198,PRIVATE-REVIEW-MARKER\r\n"
        "2026-10-23T11:00:00,7015550143,valid neighbor\r\n"
        + "2026-10-23T09:00:00,7015550198,text,surplus\r\n" * 11
    )
    status, _, body = wsgi_call(
        app, "POST", "/project_q01/import", body=urlencode({"csv": csv_text}).encode(),
        content_type="application/x-www-form-urlencoded",
    )
    assert status == 200
    assert b"Accepted 2, duplicates 0, rejected 12." in body
    assert b"Line 5: timestamp: Must be an ISO-8601 timestamp." in body
    assert b"Line 7: columns: Surplus CSV cells." in body
    assert b"Line 16:" not in body and b"2 more rejected rows not shown." in body
    assert b"701555" not in body and b"PRIVATE-REVIEW-MARKER" not in body


def test_q01_browser_csv_success_still_redirects(app):
    csv_text = "timestamp,caller_id\n2026-10-23T10:00:00,7015550142\n"
    status, headers, _ = wsgi_call(
        app, "POST", "/project_q01/import", body=urlencode({"csv": csv_text}).encode(),
        content_type="application/x-www-form-urlencoded",
    )
    assert status == 303 and headers["Location"] == "/project_q01/queue"


def test_q01_replayed_csv_does_not_use_new_submission_line_offset(app):
    csv_text = (
        "timestamp,caller_id\r\n"
        "2026-10-23T10:00:00,7015550142\r\n"
        "invalid,7015550198\r\n"
    )

    def submit(text):
        return wsgi_call(
            app, "POST", "/project_q01/import",
            body=urlencode({"csv": text, "idempotency_key": "browser-repeat"}).encode(),
            content_type="application/x-www-form-urlencoded",
        )

    status, _, first = submit("\r\n" + csv_text)
    assert status == 200 and b"Line 4: timestamp:" in first
    status, _, replay = submit("\r\n\r\n\r\n" + csv_text)
    assert status == 200
    assert b"Line 3: timestamp:" in replay and b"Line 6:" not in replay
    assert b"original upload after removing leading whitespace" in replay
    assert b"701555" not in replay


def test_q01_browser_malformed_csv_reports_line_without_importing_prefix(app, settings):
    from mavenu.db import get_connection

    csv_text = (
        "timestamp,caller_id,transcript\r\n"
        "2026-10-23T10:00:00,7015550142,valid prefix\r\n"
        '2026-10-23T11:00:00,7015550198,"unterminated'
    )
    status, _, body = wsgi_call(
        app, "POST", "/project_q01/import", body=urlencode({"csv": csv_text}).encode(),
        content_type="application/x-www-form-urlencoded",
    )
    assert status == 200
    assert b"Accepted 0, duplicates 0, rejected 1." in body
    assert b"Line 3: csv: Malformed CSV record." in body
    assert b"valid prefix" not in body and b"701555" not in body
    conn = get_connection(settings.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM missed_calls").fetchone()[0] == 0
    finally:
        conn.close()


def test_call_detail_renders_history_only_in_timeline_and_choices_only_in_form(app):
    status, _, _ = json_call(app, "POST", "/api/missed-calls",
                             {"timestamp": "2026-10-23T10:00:00", "caller_id": "7015550142"})
    assert status == 201
    status, _, before = json_call(app, "GET", "/api/missed-calls/MC-000001")
    assert status == 200
    status, _, page = wsgi_call(app, "GET", "/project_q01/calls/MC-000001")
    assert status == 200
    assert b"<td>caller_id_masked</td>" in page
    assert b"<td>events</td>" not in page
    assert b"<td>allowed_transitions</td>" not in page
    assert page.count(b"call.scored") == 1
    assert b'<option value="attempted">attempted</option>' in page
    assert b'<option value="lost">lost</option>' in page
    assert json_call(app, "GET", "/api/missed-calls/MC-000001")[2] == before


def test_q01_browser_outcome_requires_explicit_selection(app):
    status, _, _ = json_call(app, "POST", "/api/missed-calls",
                             {"timestamp": "2026-10-23T10:00:00", "caller_id": "7015550142"})
    assert status == 201
    page_path = "/project_q01/calls/MC-000001"
    api_path = "/api/missed-calls/MC-000001"
    status, _, page = wsgi_call(app, "GET", page_path)
    assert status == 200
    assert b'<select name="to_state" required><option value="" selected>' in page
    assert b'<option value="attempted">attempted</option>' in page
    assert b'name="assignee"' in page

    def submit(target):
        form = f"action=outcome&to_state={target}&actor=operator"
        return wsgi_call(app, "POST", page_path, body=form.encode(),
                         content_type="application/x-www-form-urlencoded")

    before = json.loads(json_call(app, "GET", api_path)[2])
    assert before["state"] == "pending"
    assert submit("")[0] == 400
    assert json.loads(json_call(app, "GET", api_path)[2]) == before
    assert submit("attempted")[0] == 303
    after = json.loads(json_call(app, "GET", api_path)[2])
    assert after["state"] == "attempted"
    assert len(after["events"]) == len(before["events"]) + 1
    assert after["events"][-1]["event_type"] == "call.attempted"


def test_dashboard_callback_median_ignores_future_stamped_call_but_counts_attempt(conn):
    for index, age in enumerate((-2, 0, 2), 1):
        mc.ingest_event(conn, {"timestamp": ts(age), "caller_id": f"701555010{index}"}, now=T0)
        mc.log_outcome(conn, f"MC-{index:06}", "attempted", "operator", now=T0)
        stats = mc.dashboard_stats(conn)
        assert stats["total"] == stats["attempted_calls"] == index
        assert stats["by_state"] == {"attempted": index}
        assert stats["recovery_rate"] == stats["contact_rate"] == 0
        assert stats["median_time_to_callback_minutes"] == (None, 0, 60)[index - 1]


def test_dashboard_api_callback_median_separates_invalid_time_from_attempt(app, monkeypatch):
    monkeypatch.setattr(mc, "_now_or", lambda now: T0 if now is None else now)
    for index, age in enumerate((-1, 1), 1):
        status, _, _ = json_call(app, "POST", "/api/missed-calls",
                                 {"timestamp": ts(age), "caller_id": f"701555010{index}"})
        assert status == 201
        status, _, _ = json_call(app, "POST", f"/api/missed-calls/MC-{index:06}/outcome",
                                {"to_state": "attempted", "actor": "operator"})
        assert status == 200
        status, _, body = json_call(app, "GET", "/api/missed-calls/dashboard")
        assert status == 200
        stats = json.loads(body)
        assert stats["attempted_calls"] == index
        assert stats["median_time_to_callback_minutes"] == (None, 60)[index - 1]


def test_dashboard_page_pins_ingestion_health_and_metrics_to_same_snapshot(app, conn, monkeypatch):
    monkeypatch.setattr(mc, "_now_or", lambda now: T0 if now is None else now)
    original = mc.ingestion_lag_report
    committed = False

    def lag_after_first_ingest(reader, **kwargs):
        nonlocal committed
        if not committed:
            mc.ingest_event(conn, {"timestamp": ts(0), "caller_id": "7015550101"}, now=T0)
            committed = True
        return original(reader, **kwargs)

    monkeypatch.setattr(mc, "ingestion_lag_report", lag_after_first_ingest)
    status, _, before = wsgi_call(app, "GET", "/project_q01/dashboard")
    assert status == 200 and committed
    assert b"<th>Total missed calls</th><th>0</th>" in before
    assert b"No calls ingested yet." in before
    status, _, after = wsgi_call(app, "GET", "/project_q01/dashboard")
    assert status == 200
    assert b"<th>Total missed calls</th><th>1</th>" in after
    assert b"Ingestion feed is current." in after


@pytest.mark.parametrize("action_prefix", ["", "action=&", "action=save&"])
def test_browser_call_action_requires_explicit_intent(app, action_prefix):
    status, _, _ = json_call(app, "POST", "/api/missed-calls",
                             {"timestamp": "2026-10-23T10:00:00", "caller_id": "7015550142"})
    assert status == 201
    page_path = "/project_q01/calls/MC-000001"
    api_path = "/api/missed-calls/MC-000001"

    def call():
        return json.loads(json_call(app, "GET", api_path)[2])

    def submit(data):
        return wsgi_call(app, "POST", page_path, body=data.encode(),
                         content_type="application/x-www-form-urlencoded")

    before = call()
    assert before["state"] == "pending"
    fields = "to_state=attempted&assignee=Alex&actor=operator"
    status, _, body = submit(action_prefix + fields)
    assert status == 400 and b"Choose Claim or Outcome." in body
    assert call() == before

    assert submit("action=claim&" + fields)[0] == 303
    claimed = call()
    assert claimed["state"] == "pending" and claimed["assigned_to"] == "Alex"
    assert [e["event_type"] for e in claimed["events"][len(before["events"]):]] == ["call.claimed"]
    assert claimed["events"][-1]["actor"] == "agent:operator"

    assert submit("action=outcome&" + fields)[0] == 303
    attempted = call()
    assert attempted["state"] == "attempted" and attempted["assigned_to"] == "Alex"
    assert [e["event_type"] for e in attempted["events"][len(claimed["events"]):]] == ["call.attempted"]
    assert attempted["events"][-1]["actor"] == "agent:operator"


def test_browser_outcome_rejects_stale_state_for_otherwise_valid_close(app):
    status, _, _ = json_call(app, "POST", "/api/missed-calls",
                             {"timestamp": "2026-10-23T10:00:00", "caller_id": "7015550142"})
    assert status == 201
    page = "/project_q01/calls/MC-000001"
    api_path = "/api/missed-calls/MC-000001"

    def call():
        return json.loads(json_call(app, "GET", api_path)[2])

    def close(expected):
        form = f"action=outcome&to_state=lost&actor=operator&expected_state={expected}"
        return wsgi_call(app, "POST", page, body=form.encode(),
                         content_type="application/x-www-form-urlencoded")

    assert b'name="expected_state" value="pending"' in wsgi_call(app, "GET", page)[2]
    status, _, _ = json_call(app, "POST", api_path + "/outcome",
                             {"to_state": "attempted", "actor": "other operator"})
    assert status == 200
    attempted = call()
    assert attempted["state"] == "attempted"
    status, _, body = close("pending")
    assert status == 409 and b"Refresh call" in body
    assert call() == attempted

    assert b'name="expected_state" value="attempted"' in wsgi_call(app, "GET", page)[2]
    assert close("attempted")[0] == 303
    lost = call()
    assert lost["state"] == "lost"
    event, = lost["events"][len(attempted["events"]):]
    assert (event["event_type"], event["actor"], event["from_state"], event["to_state"]) == (
        "call.lost", "agent:operator", "attempted", "lost")


def test_browser_claim_rejects_stale_assignment_but_allows_fresh_reassignment(app):
    status, _, _ = json_call(app, "POST", "/api/missed-calls",
                             {"timestamp": "2026-10-23T10:00:00", "caller_id": "7015550142"})
    assert status == 201
    page = "/project_q01/calls/MC-000001"
    api_path = "/api/missed-calls/MC-000001"

    def call():
        return json.loads(json_call(app, "GET", api_path)[2])

    def assign(name, expected=None):
        form = f"action=claim&assignee={name}&actor=operator"
        if expected is not None:
            form += f"&expected_assignee={expected}"
        return wsgi_call(app, "POST", page, body=form.encode(),
                         content_type="application/x-www-form-urlencoded")

    assert b'name="expected_assignee" value=""' in wsgi_call(app, "GET", page)[2]
    assert json_call(app, "POST", api_path + "/claim",
                     {"assignee": "Alex", "actor": "other operator"})[0] == 200
    alex = call()
    assert alex["state"] == "pending" and alex["assigned_to"] == "Alex"
    status, _, body = assign("Jordan", "")
    assert status == 409 and b"Refresh call" in body
    assert call() == alex

    assert b'name="expected_assignee" value="Alex"' in wsgi_call(app, "GET", page)[2]
    assert assign("Jordan", "Alex")[0] == 303
    jordan = call()
    assert jordan["state"] == "pending" and jordan["assigned_to"] == "Jordan"
    event, = jordan["events"][len(alex["events"]):]
    assert (event["event_type"], event["actor"]) == ("call.claimed", "agent:operator")
    assert assign("Taylor")[0] == 303
    assert call()["assigned_to"] == "Taylor"

    assert json_call(app, "POST", api_path + "/outcome",
                     {"to_state": "attempted", "actor": "other operator"})[0] == 200
    attempted = call()
    status, _, body = assign("Jordan", "Taylor")
    assert status == 409 and b"Refresh call" in body
    assert call() == attempted


def test_browser_outcome_rejects_stale_assignee_even_if_call_state_is_unchanged(app):
    from urllib.parse import urlencode

    base = "/api/missed-calls"
    assert json_call(app, "POST", base, {
        "timestamp": "2026-10-23T10:00:00", "caller_id": "7015550142",
    })[0] == 201
    base += "/MC-000001"
    page = "/project_q01/calls/MC-000001"
    assert json_call(app, "POST", base + "/claim", {"assignee": "Alex", "actor": "operator"})[0] == 200
    form = wsgi_call(app, "GET", page)[2]
    assert form.count(b'name="expected_assignee" value="Alex"') == 2
    assert json_call(app, "POST", base + "/claim", {"assignee": "Jordan", "actor": "operator"})[0] == 200
    before = json.loads(json_call(app, "GET", base)[2])
    assert before["state"] == "pending" and before["assigned_to"] == "Jordan"

    def submit(assigned_to):
        data = urlencode({"action": "outcome", "to_state": "attempted", "actor": "operator",
                          "expected_state": "pending", "expected_assignee": assigned_to}).encode()
        return wsgi_call(app, "POST", page, body=data, content_type="application/x-www-form-urlencoded")

    status, _, body = submit("Alex")
    assert status == 409 and b"assignment changed" in body
    assert json.loads(json_call(app, "GET", base)[2]) == before
    assert submit("Jordan")[0] == 303
    after = json.loads(json_call(app, "GET", base)[2])
    assert after["state"] == "attempted" and after["assigned_to"] == "Jordan"
    event, = after["events"][len(before["events"]):]
    assert event["event_type"] == "call.attempted"


def test_q01_recorded_recovery_does_not_create_an_appointment(app):
    for digit in ("1", "2"):
        status, _, _ = json_call(app, "POST", "/api/missed-calls",
                                 {"timestamp": ts(1), "caller_id": f"701555014{digit}"})
        assert status == 201

    booking_path = "/api/booking-agent/bookings"
    booking_before = json_call(app, "GET", booking_path)
    assert booking_before[0] == 200

    for before, after in (("pending", "attempted"), ("attempted", "connected"),
                          ("connected", "booked")):
        form = urlencode({"action": "outcome", "to_state": after, "actor": "operator",
                          "expected_state": before, "expected_assignee": ""})
        status, _, _ = wsgi_call(app, "POST", "/project_q01/calls/MC-000001",
                                 body=form.encode(), content_type="application/x-www-form-urlencoded")
        assert status == 303

    status, _, body = json_call(app, "GET", "/api/missed-calls/dashboard")
    assert status == 200
    metrics = json.loads(body)
    assert (metrics["total"], metrics["booked"], metrics["recovery_rate"]) == (2, 1, 0.5)

    status, _, page = wsgi_call(app, "GET", "/project_q01/dashboard")
    assert status == 200
    assert b"Recovery rate (calls marked booked / total missed calls): <strong>50.0%</strong>" in page
    assert b"It does not create or verify an appointment." in page
    assert json_call(app, "GET", booking_path)[2] == booking_before[2]


def test_q01_contact_history_retains_connections_after_call_is_lost(app):
    outcomes = (("attempted", "connected", "lost"), ("attempted", "lost"),
                ("attempted", "connected", "booked"), ())
    for index, states in enumerate(outcomes, 1):
        status, _, body = json_call(app, "POST", "/api/missed-calls",
                                   {"timestamp": ts(1), "caller_id": f"701555014{index}"})
        assert status == 201
        public_id = json.loads(body)["public_id"]
        for state in states:
            status, _, _ = json_call(app, "POST", f"/api/missed-calls/{public_id}/outcome",
                                     {"to_state": state, "actor": "operator"})
            assert status == 200

    status, _, body = json_call(app, "GET", "/api/missed-calls/dashboard")
    assert status == 200
    metrics = json.loads(body)
    assert metrics["by_state"] == {"booked": 1, "lost": 2, "pending": 1}
    assert metrics["contact_rate"] == metrics["recovery_rate"] == 0.25
    assert metrics["ever_connected_calls"] == 2
    assert metrics["ever_connected_rate"] == 0.5
    status, _, page = wsgi_call(app, "GET", "/project_q01/dashboard")
    assert status == 200
    assert b"Contact rate (current connected or booked status): <strong>25.0%</strong>" in page
    assert b"Calls ever marked connected: <strong>2 of 4 (50.0%)</strong>" in page


def test_q01_cross_source_duplicate_preserves_outcome_and_dashboard(app):
    path = "/api/missed-calls"
    original = {"timestamp": "2026-10-23T10:00:00Z", "caller_id": "7015550142"}
    status, _, body = json_call(app, "POST", path, original)
    assert status == 201
    public_id = json.loads(body)["public_id"]
    detail = f"{path}/{public_id}"
    for state in ("attempted", "connected", "booked"):
        assert json_call(app, "POST", detail + "/outcome",
                         {"to_state": state, "actor": "operator"})[0] == 200

    before = json.loads(json_call(app, "GET", path + "/dashboard")[2])
    csv = "timestamp,caller_id\n2026-10-23T05:00:00-05:00,(701) 555-0142\n"
    status, _, body = json_call(app, "POST", path + "/import", {"csv": csv})
    assert status == 201
    batch = json.loads(body)
    assert (batch["accepted"], batch["duplicates"], batch["rejected"]) == (0, 1, 0)

    status, _, body = json_call(app, "POST", path, original)
    assert status == 201
    duplicate = json.loads(body)
    assert duplicate["duplicate"]
    assert duplicate["public_id"] == public_id
    assert duplicate["state"] == "booked"
    actual = json.loads(json_call(app, "GET", detail)[2])
    assert actual["state"] == "booked"
    assert actual["source"] == "webhook"
    assert [json.loads(e["detail"])["source"] for e in actual["events"]
            if e["event_type"] == "call.duplicate_received"] == ["csv", "webhook"]
    after = json.loads(json_call(app, "GET", path + "/dashboard")[2])
    assert after == before
    assert (after["total"], after["ever_connected_calls"], after["booked"]) == (1, 1, 1)


@pytest.mark.parametrize(("stamps", "newest", "gap", "alert"), [
    (("2026-10-23T12:00:00Z", "2026-10-23T15:00:00+10:00"),
     "2026-10-23T12:00:00+00:00", 6.0, False),
    (("2026-10-23T15:00:00+10:00", "2026-10-23T08:00:00-02:00"),
     "2026-10-23T08:00:00-02:00", 8.0, True),
])
def test_lag_report_uses_latest_instant_not_offset_text(conn, stamps, newest, gap, alert):
    for index, stamp in enumerate(stamps):
        mc.ingest_event(conn, {"timestamp": stamp, "caller_id": f"701555014{index}"}, now=T0)
    now = datetime(2026, 10, 23, 18, tzinfo=timezone.utc)
    report = mc.ingestion_lag_report(conn, now=now)
    assert report["newest_missed_at"] == newest
    assert report["gap_hours"] == gap
    assert report["alert"] is alert
