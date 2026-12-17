"""Q03 web + API tests: pages render, endpoints work, errors are clean."""
import io
import json
from datetime import datetime, timezone
from urllib.parse import urlencode

from tests.conftest import wsgi_call

NOW_ISO = "2026-10-23T12:00:00+00:00"


def _post(app, path, payload):
    return wsgi_call(app, "POST", path, json.dumps(payload).encode())


def _get(app, path):
    return wsgi_call(app, "GET", path)


def _get_qs(app, path, params):
    """GET with a real QUERY_STRING (conftest's wsgi_call passes PATH_INFO
    through verbatim, so query strings need their own helper)."""
    environ = {
        "REQUEST_METHOD": "GET",
        "PATH_INFO": path,
        "QUERY_STRING": urlencode(params),
        "CONTENT_TYPE": "application/json",
        "CONTENT_LENGTH": "0",
        "wsgi.input": io.BytesIO(b""),
        "wsgi.url_scheme": "http",
        "SERVER_NAME": "test",
        "SERVER_PORT": "80",
    }
    captured = {}

    def start_response(status, response_headers):
        captured["status"] = status
        captured["headers"] = dict(response_headers)

    out = b"".join(app(environ, start_response))
    return int(captured["status"].split()[0]), captured["headers"], out


def _json_body(resp):
    return json.loads(resp[2].decode())


def _seed_customer(app):
    status, _, body = _post(app, "/api/reactivation/customers",
                            {"customer_name": "Acme Test Co"})
    assert status == 201
    customer = json.loads(body.decode())
    job_payload = {
        "job_ref": "JOB-1", "service_type": "hvac",
        "job_date": "2025-06-01T10:00:00+00:00", "amount_cents": 45000,
    }
    status, _, _ = _post(
        app, f"/api/reactivation/customers/{customer['public_id']}/jobs",
        job_payload)
    assert status == 201
    return customer


def test_pages_render(app):
    for path in ("/project_q03", "/project_q03/segments",
                 "/project_q03/outbox", "/project_q03/attribution",
                 "/project_q03/suppression"):
        status, headers, body = _get(app, path)
        assert status == 200, path
        assert b"Q03" in body


def test_hub_links_q03(app):
    status, _, body = _get(app, "/")
    assert status == 200
    assert b"/project_q03" in body


def test_create_customer_validation(app):
    status, _, body = _post(app, "/api/reactivation/customers",
                            {"customer_name": "   "})
    assert status == 422
    assert "validation_failed" in body.decode()


def test_full_demo_flow_through_api(app):
    customer = _seed_customer(app)
    pid = customer["public_id"]

    # Score.
    status, _, body = _post(app, "/api/reactivation/score", {})
    assert status == 200
    scored = _json_body((status, {}, body))["scored"]
    assert scored[0]["segment"] == "churned"
    assert scored[0]["dormancy_score"] == 0.925

    # Segments report.
    status, _, body = _get(app, "/api/reactivation/segments")
    segs = {s["segment"]: s for s in _json_body((status, {}, body))["segments"]}
    assert segs["churned"]["customers"] == 1

    # Win-back run queues step 1.
    status, _, body = _post(app, "/api/reactivation/winback-run", {})
    result = _json_body((status, {}, body))
    assert len(result["queued"]) == 1
    assert result["queued"][0]["public_id"] == pid

    # Outbox view.
    status, _, body = _get(app, "/api/reactivation/outbox")
    outbox = _json_body((status, {}, body))["outbox"]
    assert len(outbox) == 1 and outbox[0]["status"] == "queued"

    # Flush (stub).
    status, _, body = _post(app, "/api/reactivation/outbox/flush", {})
    flushed = _json_body((status, {}, body))["flushed"]
    assert flushed[0]["status"] == "stub-logged"

    # Customer detail carries jobs, touches, events.
    status, _, body = _get(app, f"/api/reactivation/customers/{pid}")
    detail = _json_body((status, {}, body))
    assert len(detail["jobs"]) == 1
    assert len(detail["touches"]) == 1
    assert any(e["event_type"] == "customer.scored" for e in detail["events"])


def test_suppression_endpoints_block_touches(app):
    customer = _seed_customer(app)
    pid = customer["public_id"]
    status, _, _ = _post(app, f"/api/reactivation/customers/{pid}/suppression",
                         {"do_not_contact": True})
    assert status == 200
    _post(app, "/api/reactivation/score", {})
    status, _, body = _post(app, "/api/reactivation/winback-run", {})
    assert _json_body((status, {}, body))["queued"] == []
    status, _, body = _get(app, "/api/reactivation/suppression-audit")
    audit = _json_body((status, {}, body))
    assert audit["suppressed_count"] == 1
    assert audit["suppressed_customers"][0]["reason"] == "do_not_contact"


def test_complaint_endpoint(app):
    customer = _seed_customer(app)
    pid = customer["public_id"]
    status, _, _ = _post(app, f"/api/reactivation/customers/{pid}/complaint", {})
    assert status == 200
    status, _, body = _get(app, "/api/reactivation/suppression-audit")
    assert _json_body((status, {}, body))["suppressed_customers"][0][
        "reason"] == "recent_complaint"


def test_holdout_and_attribution_endpoints(app):
    c1 = _seed_customer(app)
    _post(app, "/api/reactivation/score", {})
    status, _, body = _post(app, "/api/reactivation/holdout",
                            {"run_name": "demo-1", "holdout_pct": 50,
                             "customer_ids": [1]})
    assert status == 200
    payload = _json_body((status, {}, body))
    assert payload["treated"] + payload["control"] == 1

    status, _, body = _get_qs(app, "/api/reactivation/attribution", {
        "run_name": "demo-1",
        "window_start": "2026-10-01T00:00:00+00:00",
        "window_end": "2026-10-31T23:59:59+00:00",
    })
    assert status == 200
    report = _json_body((status, {}, body))
    assert "SYNTHETIC-DATA ILLUSTRATION" in report["label"]
    assert report["treated"]["total"] + report["control"]["total"] == 1


def test_attribution_requires_params(app):
    status, _, body = _get(app, "/api/reactivation/attribution")
    assert status == 422


def test_scoring_info_endpoint(app):
    status, _, body = _get(app, "/api/reactivation/scoring-info")
    info = _json_body((status, {}, body))
    assert info["weights"] == {"recency": 0.5, "frequency": 0.3, "monetary": 0.2}
    assert info["scorer"] == "deterministic-rfm-v1"


def test_unknown_customer_404(app):
    status, _, body = _get(app, "/api/reactivation/customers/CUS-999999")
    assert status == 404
    status, _, body = _post(app, "/api/reactivation/customers/CUS-999999/jobs",
                            {"job_ref": "J", "service_type": "hvac",
                             "job_date": NOW_ISO, "amount_cents": 100})
    assert status == 404


def test_html_forms_submit(app):
    _seed_customer(app)
    status, headers, _ = wsgi_call(app, "POST", "/project_q03/score")
    assert status == 303 and headers["Location"] == "/project_q03"
    status, headers, _ = wsgi_call(app, "POST", "/project_q03/winback-run")
    assert status == 303 and headers["Location"] == "/project_q03/outbox"
    status, headers, _ = wsgi_call(app, "POST", "/project_q03/outbox/flush")
    assert status == 303


def test_holdout_response_counts_its_own_assignments_during_replacement(app, settings, monkeypatch):
    from mavenu import attribution as attr
    from mavenu.db import get_connection

    first = _seed_customer(app)
    second = _seed_customer(app)
    original = attr.split_holdout

    def interleave(conn, run_name, customer_ids, **options):
        assignments = original(conn, run_name, customer_ids, **options)
        writer = get_connection(settings.db_path)
        try:
            original(writer, run_name, [first["id"], second["id"]], **options)
        finally:
            writer.close()
        return assignments

    monkeypatch.setattr(attr, "split_holdout", interleave)
    response = _post(app, "/api/reactivation/holdout", {
        "run_name": "cohort-response", "holdout_pct": 50,
        "customer_ids": [first["id"]],
    })
    assert response[0] == 200
    data = _json_body(response)
    assert [row["customer_id"] for row in data["assignments"]] == [first["id"]]
    assert data["control"] == sum(row["group"] == "control" for row in data["assignments"])
    assert data["treated"] + data["control"] == 1
    reader = get_connection(settings.db_path)
    try:
        current = attr.holdout_groups(reader, "cohort-response")
    finally:
        reader.close()
    assert set(current["treated"] + current["control"]) == {first["id"], second["id"]}


def test_attribution_api_reports_bad_timestamp_as_validation_error(app):
    response = _get_qs(app, "/api/reactivation/attribution", {
        "run_name": "fixture-time-window",
        "window_start": "invalid",
        "window_end": "2026-10-31T23:59:59Z",
    })
    assert response[0] == 422
    assert b"window_start" in response[2]


def test_attribution_browser_preserves_literal_holdout_label(app):
    label = 'North & South <Seasonal> "Demo"'
    customer = _seed_customer(app)
    created = _post(app, "/api/reactivation/holdout", {
        "run_name": label, "customer_ids": [customer["id"]],
    })
    assert created[0] == 200 and _json_body(created)["run_name"] == label
    query = {
        "run_name": label,
        "window_start": "2026-10-01T00:00:00+00:00",
        "window_end": "2026-10-31T23:59:59Z",
    }
    status, _, body = _get_qs(app, "/project_q03/attribution", query)
    assert status == 200
    escaped = b"North &amp; South &lt;Seasonal&gt; &quot;Demo&quot;"
    assert b"Holdout report " in body and escaped in body
    assert b'value="' + escaped + b'"' in body
    status, _, body = _get_qs(app, "/api/reactivation/attribution", query)
    assert status == 200 and json.loads(body)["run_name"] == label


def test_holdout_browser_redirect_preserves_every_character_of_run_name(app):
    from urllib.parse import parse_qs, urlsplit

    label = "North & South + Fall #1 = Demo"
    _seed_customer(app)
    assert _post(app, "/api/reactivation/score", {})[0] == 200
    status, headers, _ = wsgi_call(
        app, "POST", "/project_q03/holdout",
        urlencode({"run_name": label, "holdout_pct": "50"}).encode(),
        content_type="application/x-www-form-urlencoded",
    )
    assert status == 303
    target = urlsplit(headers["Location"])
    assert target.path == "/project_q03/attribution" and not target.fragment
    assert parse_qs(target.query) == {"run_name": [label]}
    status, _, body = _get_qs(app, target.path, {
        "run_name": label, "window_start": "2026-10-01T00:00:00Z",
        "window_end": "2026-10-31T23:59:59Z",
    })
    assert status == 200 and b"North &amp; South + Fall #1 = Demo" in body


def test_holdout_rejects_invalid_percentages_without_replacing_existing_cohort(app, settings):
    from mavenu import attribution as attr
    from mavenu.db import get_connection

    customer = _seed_customer(app)
    run_name = "keep-existing-cohort"
    assert _post(app, "/api/reactivation/holdout", {
        "run_name": run_name, "holdout_pct": "25", "customer_ids": [customer["id"]],
    })[0] == 200
    # Browser selects scored customers by default; with no score it would clear
    # this existing cohort if an invalid percentage silently fell back to 20.
    reader = get_connection(settings.db_path)
    try:
        initial = attr.holdout_groups(reader, run_name)
        assert sum(map(len, initial.values())) == 1
        for pct in ("not numeric", "nan", "inf", "0", "100", "-1"):
            status, _, body = wsgi_call(
                app, "POST", "/project_q03/holdout",
                urlencode({"run_name": run_name, "holdout_pct": pct}).encode(),
                content_type="application/x-www-form-urlencoded",
            )
            assert status == 422 and b"holdout_pct" in body
            assert attr.holdout_groups(reader, run_name) == initial
        for pct in (False, True, None, [], "nan", "inf", 0, 100, -1, "not numeric"):
            status, _, body = _post(app, "/api/reactivation/holdout", {
                "run_name": run_name, "holdout_pct": pct, "customer_ids": [],
            })
            assert status == 422 and b"holdout_pct" in body
            assert attr.holdout_groups(reader, run_name) == initial
    finally:
        reader.close()


def test_holdout_validation_keeps_saved_cohort_and_reports_bad_fields(app):
    customer = _seed_customer(app)
    saved = "saved-cohort"
    base = {"run_name": saved, "customer_ids": [customer["id"], customer["id"], 999]}
    status, _, body = _post(app, "/api/reactivation/holdout", base)
    assert status == 200
    assert [row["customer_id"] for row in json.loads(body)["assignments"]] == [customer["id"]]
    for bad in ("1", {"id": 1}, [False], [0], [-1], [1.0], ["1"], [2**63]):
        status, _, body = _post(app, "/api/reactivation/holdout", {**base, "customer_ids": bad})
        assert status == 422 and b"customer_ids" in body
    for bad in (None, False, 17, "", "   "):
        status, _, body = _post(app, "/api/reactivation/holdout", {**base, "run_name": bad})
        assert status == 422 and b"run_name" in body
    status, _, body = wsgi_call(
        app, "POST", "/project_q03/holdout",
        urlencode({"run_name": "   ", "holdout_pct": "50"}).encode(),
        content_type="application/x-www-form-urlencoded",
    )
    assert status == 422 and b"run_name" in body
    status, _, body = _get_qs(app, "/api/reactivation/attribution", {
        "run_name": saved, "window_start": "2026-10-01T00:00:00Z",
        "window_end": "2026-10-31T23:59:59Z",
    })
    assert status == 200
    report = json.loads(body)
    assert report["treated"]["total"] + report["control"]["total"] == 1


def test_job_amount_validation_preserves_exact_whole_cents_without_partial_writes(app):
    customer = _seed_customer(app)
    pid = customer["public_id"]
    jobs_url = f"/api/reactivation/customers/{pid}/jobs"
    detail_url = f"/api/reactivation/customers/{pid}"
    before = _json_body(_get(app, detail_url))
    valid = {"job_ref": "EXACT-CENTS", "service_type": "roofing", "job_date": "2026-10-01"}
    for amount in (True, False, 12.99, 12.0, 0, -1, 2**63, "Infinity", "12.00", "1_000", "9" * 80):
        status, _, body = _post(app, jobs_url, {**valid, "amount_cents": amount})
        assert status == 422 and b"amount_cents" in body
        after = _json_body(_get(app, detail_url))
        assert after["jobs"] == before["jobs"] and after["events"] == before["events"]

    status, _, body = _post(app, jobs_url, {**valid, "amount_cents": " +0009223372036854775807 "})
    assert status == 201 and json.loads(body)["amount_cents"] == 2**63 - 1
    status, _, body = _post(app, jobs_url, {**valid, "job_ref": "EXACT-ONE", "amount_cents": 1})
    assert status == 201 and json.loads(body)["amount_cents"] == 1
    amounts = [row["amount_cents"] for row in _json_body(_get(app, detail_url))["jobs"]]
    assert 2**63 - 1 in amounts and 1 in amounts


def test_customer_detail_uses_one_snapshot_for_job_history_and_audit(app, settings, monkeypatch):
    from mavenu import reactivation as rx
    from mavenu.db import get_connection

    customer = _seed_customer(app)
    path = f"/api/reactivation/customers/{customer['public_id']}"
    before = _json_body(_get(app, path))
    original = rx.customer_jobs

    def interleave(reader, customer_id):
        rows = original(reader, customer_id)
        writer = get_connection(settings.db_path)
        try:
            rx.add_job(writer, customer_id, job_ref="SYNTH-LATE", service_type="hvac",
                       job_date="2026-10-20T12:00:00Z", amount_cents=55001)
        finally:
            writer.close()
        return rows

    with monkeypatch.context() as patch:
        patch.setattr(rx, "customer_jobs", interleave)
        response = _get(app, path)
        assert response[0] == 200 and _json_body(response) == before
    after = _json_body(_get(app, path))
    assert [row["job_ref"] for row in after["jobs"]] == ["JOB-1", "SYNTH-LATE"]
    assert len(after["events"]) == len(before["events"]) + 1
    assert any(row["event_type"] == "job.recorded" and "SYNTH-LATE" in row["detail"]
               for row in after["events"])


def test_customer_detail_keeps_caller_transaction_open(app):
    from mavenu import reactivation as rx

    customer = _seed_customer(app)
    conn = app._conn()
    try:
        conn.execute("BEGIN")
        rx.add_job(conn, customer["id"], job_ref="SYNTH-PENDING", service_type="hvac",
                   job_date="2026-10-20T12:00:00Z", amount_cents=55001)
        assert len(rx.customer_detail(conn, customer["public_id"])["jobs"]) == 2
        assert conn.in_transaction
        conn.rollback()
        assert len(rx.customer_detail(conn, customer["public_id"])["jobs"]) == 1
    finally:
        conn.close()


def test_job_requires_text_reference_and_representable_timestamp_before_writes(app):
    customer = _seed_customer(app)
    path = f"/api/reactivation/customers/{customer['public_id']}"
    before = _get(app, path)
    valid = {"job_ref": "   JOB-TEXT  ", "service_type": "hvac",
             "job_date": "2026-10-20T12:00:00-04:00", "amount_cents": 55001}
    for field, value in [
        ("job_ref", 42), ("job_ref", []), ("job_ref", "   "),
        ("job_date", 42), ("job_date", "not a date"),
        ("job_date", "0001-01-01T00:00:00+14:00"),
    ]:
        status, _, body = _post(app, path + "/jobs", {**valid, field: value})
        assert status == 422 and field.encode() in body
        assert _get(app, path) == before
    status, _, body = _post(app, path + "/jobs", valid)
    assert status == 201
    assert json.loads(body)["job_ref"] == "JOB-TEXT"
    assert json.loads(body)["job_date"] == valid["job_date"]


def test_outbox_matches_attempt_history_when_a_flush_interleaves(app, settings, monkeypatch):
    from mavenu import reactivation as rx
    from mavenu.db import get_connection

    _seed_customer(app)
    assert _post(app, "/api/reactivation/score", {})[0] == 200
    queued = _json_body(_post(app, "/api/reactivation/winback-run", {}))["queued"]
    assert len(queued) == 1
    path = "/api/reactivation/outbox"
    before = _json_body(_get(app, path))
    assert [row["status"] for row in before["outbox"]] == ["queued"]
    assert before["send_log"] == []
    original = rx.outbox
    saw_flush = []

    def interleave(reader, **options):
        rows = original(reader, **options)
        if not options:
            writer = get_connection(settings.db_path)
            try:
                saw_flush.extend(rx.flush_outbox(writer))
            finally:
                writer.close()
        return rows

    with monkeypatch.context() as patch:
        patch.setattr(rx, "outbox", interleave)
        assert _json_body(_get(app, path)) == before
    assert len(saw_flush) == 1 and saw_flush[0]["status"] == "stub-logged"
    after = _json_body(_get(app, path))
    assert [row["status"] for row in after["outbox"]] == ["sent"]
    assert [row["outbox_id"] for row in after["send_log"]] == [queued[0]["outbox_id"]]
    assert _get(app, "/project_q03/outbox")[0] == 200


def test_customer_detail_keeps_recent_suppression_audit_with_bounded_order(app, conn):
    from mavenu import reactivation as rx

    customer = _seed_customer(app)
    pid = customer["public_id"]
    cid = rx.get_customer_by_public_id(conn, pid)["id"]
    conn.executemany(
        "INSERT INTO reactivation_events "
        "(customer_id, event_type, actor, created_at) VALUES (?, 'fixture.history', 'fixture', ?)",
        ((cid, "2026-10-23T12:00:00+00:00") for _ in range(205)),
    )
    conn.commit()
    oldest = rx.customer_events(conn, cid)
    path = f"/api/reactivation/customers/{pid}"
    assert _post(app, path + "/suppression", {"do_not_contact": True})[0] == 200
    assert _post(app, path + "/complaint", {})[0] == 200
    status, _, payload = _get(app, path)
    assert status == 200
    entries = json.loads(payload)["events"]
    all_ids = [row["id"] for row in conn.execute(
        "SELECT id FROM reactivation_events WHERE customer_id = ? ORDER BY id", (cid,),
    )]
    assert len(entries) == 200 and [event["id"] for event in entries] == all_ids[-200:]
    assert [event["event_type"] for event in entries[-2:]] == [
        "customer.suppression_set", "customer.complaint_recorded",
    ]
    assert rx.customer_events(conn, cid) == oldest


def test_browser_outbox_shows_current_suppression_only_for_affected_queued_customer(app):
    blocked = _seed_customer(app)
    eligible = _seed_customer(app)
    assert _post(app, "/api/reactivation/score", {})[0] == 200
    assert _post(app, "/api/reactivation/winback-run", {})[0] == 200
    assert _post(app, f"/api/reactivation/customers/{blocked['public_id']}/suppression",
                 {"do_not_contact": True})[0] == 200
    api_path = "/api/reactivation/outbox"
    before = _json_body(_get(app, api_path))
    assert before["send_log"] == []
    status, _, page = _get(app, "/project_q03/outbox")
    assert status == 200
    for customer, warning in ((blocked, True), (eligible, False)):
        row = next(row for row in before["outbox"] if row["customer_id"] == customer["id"])
        key = row["idempotency_key"].encode()
        rendered = next(item for item in page.split(b"</tr>") if key in item)
        assert b">queued</span>" in rendered
        assert (b"Currently suppressed: Do not contact" in rendered) is warning
    assert _json_body(_get(app, api_path)) == before
