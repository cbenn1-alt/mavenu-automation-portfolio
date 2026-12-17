"""Q02 web + API tests: pages, JSON endpoints, error envelopes.

All fixture data is synthetic.
"""
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import pytest

from mavenu import cadence
from mavenu import estimates as es
from tests.conftest import wsgi_call

T0 = datetime(2026, 10, 23, 12, 0, 0, tzinfo=timezone.utc)

GOOD_JSON = {
    "customer_name": "Acme Test Co",
    "service_type": "hvac",
    "estimator": "Rosa",
    "amount_cents": 125000,
}


def api(app, method, path, payload=None, headers=None):
    body = json.dumps(payload).encode() if payload is not None else b""
    return wsgi_call(app, method, path, body=body, headers=headers)


def create_sent(app, settings, days_ago=10):
    from mavenu.db import get_connection
    conn = get_connection(settings.db_path)
    try:
        sent_at = T0 - timedelta(days=days_ago)
        e = es.create_estimate(conn, GOOD_JSON, actor="test", now=sent_at)
        return es.transition_estimate(conn, e["public_id"], "sent", "test", now=sent_at)
    finally:
        conn.close()


# -- pages -----------------------------------------------------------------------------------

def test_hub_lists_q02(app):
    status, _, body = wsgi_call(app, "GET", "/")
    assert status == 200
    assert b"/project_q02" in body


def test_q02_pages_render(app):
    for path in ("/project_q02", "/project_q02/outbox", "/project_q02/reports",
                 "/project_q02/templates"):
        status, _, body = wsgi_call(app, "GET", path)
        assert status == 200, path
        assert b"SYNTHETIC" in body or b"synthetic" in body


def test_q02_form_create_redirects_to_detail(app):
    form = urlencode({
        "customer_name": "Acme Test Co", "service": "plumbing",
        "estimator": "Theo", "amount": "99.99", "notes": "",
        "idempotency_key": "form-key-1",
    })
    status, headers, _ = wsgi_call(app, "POST", "/project_q02/estimates",
                                  body=form.encode(),
                                  content_type="application/x-www-form-urlencoded")
    assert status == 303
    assert headers["Location"].startswith("/project_q02/estimates/EST-")
    status, _, body = wsgi_call(app, "GET", headers["Location"])
    assert status == 200
    assert b"Acme Test Co" in body


def test_q02_form_validation_error_rerenders(app):
    form = urlencode({"customer_name": "", "service": "hvac",
                      "estimator": "", "amount": "0"})
    status, _, body = wsgi_call(app, "POST", "/project_q02/estimates",
                                body=form.encode(),
                                content_type="application/x-www-form-urlencoded")
    assert status == 422
    assert b"customer_name" in body


def test_q02_detail_transition_form(app, settings):
    e = create_sent(app, settings, days_ago=1)
    form = urlencode({"action": "transition", "to_state": "viewed", "actor": "Rosa"})
    status, headers, _ = wsgi_call(app, "POST", f"/project_q02/estimates/{e['public_id']}",
                                  body=form.encode(),
                                  content_type="application/x-www-form-urlencoded")
    assert status == 303
    status, _, body = wsgi_call(app, "GET", f"/project_q02/estimates/{e['public_id']}")
    assert b"viewed" in body


def test_q02_run_cadence_and_flush_buttons(app, settings):
    create_sent(app, settings, days_ago=10)
    status, headers, _ = wsgi_call(app, "POST", "/project_q02/cadence-run")
    assert status == 303 and headers["Location"] == "/project_q02/outbox"
    status, _, body = wsgi_call(app, "GET", "/project_q02/outbox")
    assert b"est:1:step:1" in body
    status, headers, _ = wsgi_call(app, "POST", "/project_q02/outbox/flush")
    assert status == 303
    status, _, body = wsgi_call(app, "GET", "/project_q02/outbox")
    assert b"stub-logged" in body


# -- estimate API ------------------------------------------------------------------------------

def test_api_create_estimate_201(app):
    status, _, body = api(app, "POST", "/api/estimates", GOOD_JSON)
    assert status == 201
    data = json.loads(body)
    assert data["public_id"] == "EST-000001"
    assert data["state"] == "draft"


def test_api_create_idempotent_replay(app):
    status, _, body = api(app, "POST", "/api/estimates", GOOD_JSON,
                          headers={"Idempotency-Key": "api-k1"})
    assert status == 201
    status, _, body = api(app, "POST", "/api/estimates", GOOD_JSON,
                          headers={"Idempotency-Key": "api-k1"})
    assert status == 200
    assert json.loads(body)["replayed"] is True


def test_api_create_invalid_payload_422(app):
    status, _, body = api(app, "POST", "/api/estimates",
                          {"customer_name": "", "service_type": "hvac",
                           "estimator": "R", "amount_cents": -5})
    assert status == 422
    fields = json.loads(body)["error"]["fields"]
    assert "customer_name" in fields and "amount_cents" in fields


def test_api_get_estimate_includes_transitions_and_events(app, settings):
    e = create_sent(app, settings, days_ago=1)
    status, _, body = api(app, "GET", f"/api/estimates/{e['public_id']}")
    assert status == 200
    data = json.loads(body)
    assert sorted(data["allowed_transitions"]) == ["accepted", "declined", "expired",
                                                  "followed_up", "viewed"]
    assert any(ev["event_type"] == "estimate.sent" for ev in data["events"])


def test_api_get_unknown_estimate_404(app):
    status, _, body = api(app, "GET", "/api/estimates/EST-999999")
    assert status == 404
    assert json.loads(body)["error"]["code"] == "not_found"


def test_api_transition_and_illegal_transition(app, settings):
    e = create_sent(app, settings, days_ago=1)
    status, _, body = api(app, "POST", f"/api/estimates/{e['public_id']}/transition",
                          {"to_state": "viewed", "actor": "Rosa"})
    assert status == 200
    assert json.loads(body)["state"] == "viewed"
    status, _, body = api(app, "POST", f"/api/estimates/{e['public_id']}/transition",
                          {"to_state": "draft"})
    assert status == 409


def test_api_decline_requires_reason(app, settings):
    e = create_sent(app, settings, days_ago=1)
    status, _, body = api(app, "POST", f"/api/estimates/{e['public_id']}/transition",
                          {"to_state": "declined"})
    assert status == 422
    status, _, body = api(app, "POST", f"/api/estimates/{e['public_id']}/transition",
                          {"to_state": "declined", "decline_reason": "timing"})
    assert status == 200
    assert json.loads(body)["state"] == "declined"


def test_api_unsubscribe_stops_cadence(app, settings):
    e = create_sent(app, settings, days_ago=20)
    status, _, body = api(app, "POST", f"/api/estimates/{e['public_id']}/unsubscribe",
                          {"actor": "Rosa"})
    assert status == 200
    assert json.loads(body)["unsubscribed"] == 1
    status, _, body = api(app, "POST", "/api/cadence/run")
    assert json.loads(body)["queued"] == []


# -- templates API -------------------------------------------------------------------------------

def test_api_templates_list_create_test_send(app):
    status, _, body = api(app, "GET", "/api/estimate-templates")
    assert status == 200
    names = [t["name"] for t in json.loads(body)["templates"]]
    assert "followup_step1" in names
    status, _, body = api(app, "POST", "/api/estimate-templates",
                          {"name": "web_nudge", "subject": "Hi {{customer_name}}",
                           "body": "Estimate {{estimate_id}}: {{amount}}."})
    assert status == 201
    assert json.loads(body)["version"] == 1
    ctx = {"customer_name": "Acme Test Co", "estimate_id": "EST-000001",
           "amount": "$10.00"}
    status, _, body = api(app, "POST", "/api/estimate-templates/web_nudge/test-send",
                          {"context": ctx})
    assert status == 200
    assert json.loads(body)["subject"] == "Hi Acme Test Co"
    # Missing variable -> 409, never queued.
    status, _, body = api(app, "POST", "/api/estimate-templates/web_nudge/test-send",
                          {"context": {"customer_name": "x"}})
    assert status == 409


# -- cadence API -----------------------------------------------------------------------------------

def test_api_cadence_rules_get_and_replace(app):
    status, _, body = api(app, "GET", "/api/cadence/rules")
    assert status == 200
    assert len(json.loads(body)["rules"]) == 3
    status, _, body = api(app, "POST", "/api/cadence/rules",
                          {"rules": [{"step_index": 1, "days_after_sent": 1,
                                      "template_name": "followup_step1"}]})
    assert status == 200
    assert len(json.loads(body)["rules"]) == 1
    status, _, body = api(app, "POST", "/api/cadence/rules", {"rules": []})
    assert status == 422


def test_api_cadence_run_queues_due_steps(app, settings, monkeypatch):
    monkeypatch.setattr(cadence, "_now_or", lambda now: T0 if now is None else now)
    create_sent(app, settings, days_ago=10)
    status, _, body = api(app, "POST", "/api/cadence/run")
    assert status == 200
    data = json.loads(body)
    assert len(data["queued"]) == 2
    # Replay: nothing new.
    status, _, body = api(app, "POST", "/api/cadence/run")
    assert json.loads(body)["queued"] == []


def test_api_outbox_and_flush(app, settings):
    create_sent(app, settings, days_ago=20)
    api(app, "POST", "/api/cadence/run")
    status, _, body = api(app, "GET", "/api/estimates/outbox")
    assert status == 200
    assert len(json.loads(body)["outbox"]) == 3
    status, _, body = api(app, "POST", "/api/cadence/flush")
    assert status == 200
    assert len(json.loads(body)["flushed"]) == 3
    status, _, body = api(app, "GET", "/api/estimates/outbox")
    data = json.loads(body)
    assert all(r["status"] == "sent" for r in data["outbox"])
    assert len(data["send_log"]) == 3


# -- reports API -------------------------------------------------------------------------------------

def test_api_reports_reconcile(app, settings):
    create_sent(app, settings, days_ago=10)
    for path in ("/api/estimates/reports/aging",
                 "/api/estimates/reports/win-loss",
                 "/api/estimates/reports/effectiveness"):
        status, _, body = api(app, "GET", path)
        assert status == 200, path
    aging = json.loads(wsgi_call(app, "GET", "/api/estimates/reports/aging")[2])
    assert aging["open_count"] == 1
    assert sum(b["count"] for b in aging["buckets"]) == 1


def test_api_cadence_rules_rejects_nonfinite_and_oversized_delays(app):
    status, _, original = api(app, "GET", "/api/cadence/rules")
    assert status == 200
    for days in ("Infinity", "NaN", 10**400):
        status, _, body = api(app, "POST", "/api/cadence/rules", {"rules": [
            {"step_index": 1, "days_after_sent": days, "template_name": "followup_step1"},
        ]})
        assert status == 422
        assert b"rules[0].days_after_sent" in body
    status, _, current = api(app, "GET", "/api/cadence/rules")
    assert status == 200 and current == original


@pytest.mark.parametrize("amount", [True, 12.75, 12.0, 2**63, "12.75", "1e2"])
def test_api_estimate_rejects_noninteger_or_out_of_range_amount_without_writes(app, settings, amount):
    from mavenu.db import get_connection

    conn = get_connection(settings.db_path)
    try:
        before = list(conn.iterdump())
        status, _, body = api(app, "POST", "/api/estimates", {**GOOD_JSON, "amount_cents": amount})
        assert status == 422
        assert "amount_cents" in json.loads(body)["error"]["fields"]
        assert list(conn.iterdump()) == before
    finally:
        conn.close()


def test_api_estimate_accepts_exact_integer_string_at_storage_limit(app):
    cents = 2**63 - 1
    status, _, body = api(app, "POST", "/api/estimates", {**GOOD_JSON, "amount_cents": str(cents)})
    assert status == 201
    public_id = json.loads(body)["public_id"]
    status, _, body = api(app, "GET", f"/api/estimates/{public_id}")
    assert status == 200
    assert json.loads(body)["amount_cents"] == cents
    assert es.format_amount(cents) == "$92,233,720,368,547,758.07"
    assert es.format_amount(1) == "$0.01"


def test_q02_browser_money_preserves_largest_cent_in_detail_list_and_aging(app):
    form = urlencode({
        "customer_name": "Exact Synthetic Customer", "service": "hvac",
        "estimator": "Theo", "amount": "92233720368547758.07",
    })
    status, headers, _ = wsgi_call(
        app, "POST", "/project_q02/estimates", body=form.encode(),
        content_type="application/x-www-form-urlencoded",
    )
    assert status == 303
    detail_path = headers["Location"]
    status, _, body = wsgi_call(app, "GET", detail_path)
    assert status == 200 and b"$92,233,720,368,547,758.07" in body
    status, _, body = wsgi_call(app, "GET", "/project_q02")
    assert status == 200 and b"$92,233,720,368,547,758.07" in body
    pid = detail_path.rsplit("/", 1)[1]
    conn = app._conn()
    try:
        assert es.get_estimate(conn, pid)["amount_cents"] == 2**63 - 1
        es.transition_estimate(conn, pid, "sent", "test", now=T0)
    finally:
        conn.close()
    status, _, body = wsgi_call(app, "GET", "/project_q02/reports")
    assert status == 200 and body.count(b"$92,233,720,368,547,758.07") >= 2
    conn = app._conn()
    try:
        es.transition_estimate(conn, pid, "accepted", "test", now=T0)
    finally:
        conn.close()
    status, _, body = wsgi_call(app, "GET", "/project_q02/reports")
    assert status == 200 and body.count(b"$92,233,720,368,547,758.07") >= 2


def test_q02_browser_rejects_subcent_and_out_of_range_without_writes(app):
    for amount in ("19.995", "92233720368547758.08", "9" * 80):
        form = urlencode({
            "customer_name": "Invalid Synthetic Customer", "service": "hvac",
            "estimator": "Theo", "amount": amount, "idempotency_key": "bad-exact-amount",
        })
        status, _, body = wsgi_call(
            app, "POST", "/project_q02/estimates", body=form.encode(),
            content_type="application/x-www-form-urlencoded",
        )
        assert status == 422 and b"amount_cents" in body
    conn = app._conn()
    try:
        assert es.list_estimates(conn) == []
        assert conn.execute("SELECT COUNT(*) FROM estimate_idempotency_keys").fetchone()[0] == 0
    finally:
        conn.close()


def test_q02_browser_labels_render_as_literal_text(app):
    form = {
        "customer_name": 'A & B <Service> "North"',
        "service": "plumbing",
        "estimator": 'Field & Desk <Team>',
        "notes": 'Use "east" & <west> doors.',
        "amount": "50.00",
    }
    status, _, invalid = wsgi_call(
        app, "POST", "/project_q02/estimates",
        body=urlencode({**form, "amount": "invalid"}).encode(),
        content_type="application/x-www-form-urlencoded",
    )
    assert status == 422
    assert b'value="A &amp; B &lt;Service&gt; &quot;North&quot;"' in invalid
    assert b'Use &quot;east&quot; &amp; &lt;west&gt; doors.' in invalid

    status, headers, _ = wsgi_call(
        app, "POST", "/project_q02/estimates", body=urlencode(form).encode(),
        content_type="application/x-www-form-urlencoded",
    )
    assert status == 303
    status, _, listing = wsgi_call(app, "GET", "/project_q02")
    assert status == 200
    assert b"A &amp; B &lt;Service&gt;" in listing and b"<Service>" not in listing
    status, _, detail = wsgi_call(app, "GET", headers["Location"])
    assert status == 200
    assert b'Use &quot;east&quot; &amp; &lt;west&gt; doors.' in detail
    assert b"<Service>" not in detail

    pid = headers["Location"].rsplit("/", 1)[1]
    conn = app._conn()
    try:
        es.transition_estimate(conn, pid, "sent", "Reviewer & <Ops>", now=T0)
    finally:
        conn.close()
    status, _, detail = wsgi_call(app, "GET", headers["Location"])
    assert status == 200 and b"Reviewer &amp; &lt;Ops&gt;" in detail
    status, _, report = wsgi_call(app, "GET", "/project_q02/reports")
    assert status == 200 and b"Field &amp; Desk &lt;Team&gt;" in report
    status, _, body = api(app, "GET", f"/api/estimates/{pid}")
    assert status == 200 and json.loads(body)["customer_name"] == form["customer_name"]


@pytest.mark.parametrize("stop,reason", [
    ("unsubscribe", b"Customer opted out."),
    ("accepted", b"Estimate is no longer open."),
])
def test_q02_browser_labels_only_durably_suppressed_rows(app, settings, stop, reason):
    suppressed = create_sent(app, settings, days_ago=3)
    legacy = create_sent(app, settings, days_ago=3)
    conn = app._conn()
    try:
        queued = cadence.run_cadence(conn, now=T0)["queued"]
        assert len(queued) == 2
        conn.execute("UPDATE estimate_outbox SET status = 'failed' WHERE estimate_id = ?",
                     (legacy["id"],))
        conn.commit()
        if stop == "unsubscribe":
            es.set_unsubscribed(conn, suppressed["public_id"], "reviewer", now=T0)
        else:
            es.transition_estimate(conn, suppressed["public_id"], "accepted", "reviewer", now=T0)
        assert cadence.flush_outbox(conn, now=T0) == []
        assert cadence.send_log(conn) == []
    finally:
        conn.close()

    status, _, outbox = wsgi_call(app, "GET", "/project_q02/outbox")
    assert status == 200
    assert outbox.count(b">Suppressed</span> " + reason) == 1
    assert outbox.count(b">failed</span>") == 1
    for estimate, label in [(suppressed, b">Suppressed</span>"), (legacy, b">failed</span>")]:
        status, _, detail = wsgi_call(app, "GET", f"/project_q02/estimates/{estimate['public_id']}")
        assert status == 200 and label in detail
    status, _, body = api(app, "GET", "/api/estimates/outbox")
    assert status == 200
    assert [row["status"] for row in json.loads(body)["outbox"]] == ["failed", "failed"]


@pytest.mark.parametrize("operator_view", [False, True])
def test_q02_outbox_reads_queue_and_attempt_together(app, settings, monkeypatch, operator_view):
    from mavenu.db import get_connection

    create_sent(app, settings, days_ago=3)
    reader = app._conn()
    writer = get_connection(settings.db_path)
    try:
        assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert len(cadence.run_cadence(writer, now=T0)["queued"]) == 1
        original_outbox = cadence.outbox
        flushed = []

        def interleave(conn, **options):
            rows = original_outbox(conn, **options)
            if conn is reader and not flushed:
                flushed.extend(cadence.flush_outbox(writer, now=T0))
            return rows

        monkeypatch.setattr(cadence, "outbox", interleave)
        rows, log, labels, rules = cadence.read_outbox(reader, operator_view=operator_view)
        assert len(flushed) == 1
        assert [row["status"] for row in rows] == ["queued"]
        assert log == [] and labels == {}
        assert bool(rules) == operator_view
        assert not reader.in_transaction
        rows, log, _, _ = cadence.read_outbox(reader, operator_view=operator_view)
        assert [row["status"] for row in rows] == ["sent"]
        assert [row["outbox_id"] for row in log] == [rows[0]["id"]]
    finally:
        reader.close()
        writer.close()


def test_q02_outbox_reads_preserve_caller_transaction(app, settings):
    estimate = create_sent(app, settings, days_ago=3)
    conn = app._conn()
    try:
        conn.execute("BEGIN")
        es.set_unsubscribed(conn, estimate["public_id"], "test", now=T0)
        assert cadence.read_outbox(conn, operator_view=True)[:3] == ([], [], {})
        assert conn.in_transaction
        conn.rollback()
        assert not es.get_estimate(conn, estimate["public_id"])["unsubscribed"]
    finally:
        conn.close()


def test_q02_browser_decline_reason_requires_an_explicit_choice(app, settings):
    estimate = create_sent(app, settings, days_ago=1)
    pid = estimate["public_id"]
    path = f"/project_q02/estimates/{pid}"
    detail_path = f"/api/estimates/{pid}"
    status, _, page = wsgi_call(app, "GET", path)
    assert status == 200
    assert b'<select name="decline_reason"><option value="" selected>' in page

    def submit(state, reason):
        form = urlencode({"action": "transition", "to_state": state, "decline_reason": reason})
        return wsgi_call(app, "POST", path, body=form.encode(),
                         content_type="application/x-www-form-urlencoded")

    before = json.loads(api(app, "GET", detail_path)[2])
    status, _, _ = submit("declined", "")
    assert status == 400
    assert json.loads(api(app, "GET", detail_path)[2]) == before

    assert submit("viewed", "")[0] == 303
    assert json.loads(api(app, "GET", detail_path)[2])["state"] == "viewed"
    assert submit("declined", "timing")[0] == 303
    result = json.loads(api(app, "GET", detail_path)[2])
    assert result["state"] == "declined"
    assert result["decline_reason"] == "timing"


def test_q02_create_validation_preserves_submitted_trade_and_draft(app):
    path = "/project_q02/estimates"
    draft = {"customer_name": "West & East", "service": "roofing", "estimator": "Rosa",
             "notes": "Front porch & garage", "amount": "12.345"}

    def submit():
        return wsgi_call(app, "POST", path, body=urlencode(draft).encode(),
                         content_type="application/x-www-form-urlencoded")

    status, _, page = submit()
    assert status == 422
    assert b'<option value="roofing" selected>' in page
    assert b'value="West &amp; East"' in page
    assert b'value="Rosa"' in page
    assert b'value="12.345"' in page
    assert b'Front porch &amp; garage</textarea>' in page
    assert b'No estimates yet.' in page

    draft["amount"] = "12.34"
    status, headers, _ = submit()
    assert status == 303
    pid = headers["Location"].rsplit("/", 1)[-1]
    status, _, payload = api(app, "GET", f"/api/estimates/{pid}")
    assert status == 200
    estimate = json.loads(payload)
    assert estimate["service_type"] == "roofing"
    assert estimate["amount_cents"] == 1234


def test_q02_browser_lifecycle_transition_requires_explicit_target(app, settings):
    pid = create_sent(app, settings, days_ago=1)["public_id"]
    page_path = f"/project_q02/estimates/{pid}"
    detail_path = f"/api/estimates/{pid}"
    status, _, page = wsgi_call(app, "GET", page_path)
    assert status == 200
    assert b'<select name="to_state" required><option value="" selected>' in page
    assert b'<option value="accepted">accepted</option>' in page

    def submit(target):
        form = urlencode({"action": "transition", "to_state": target, "decline_reason": ""})
        return wsgi_call(app, "POST", page_path, body=form.encode(),
                         content_type="application/x-www-form-urlencoded")

    before = json.loads(api(app, "GET", detail_path)[2])
    assert before["state"] == "sent"
    assert submit("")[0] == 400
    assert json.loads(api(app, "GET", detail_path)[2]) == before

    assert submit("accepted")[0] == 303
    after = json.loads(api(app, "GET", detail_path)[2])
    assert after["state"] == "accepted"
    assert len(after["events"]) == len(before["events"]) + 1
    assert after["events"][-1]["event_type"] == "estimate.accepted"


def test_estimate_opt_out_replay_across_browser_and_json_keeps_single_audit(app, settings):
    pid = create_sent(app, settings, days_ago=1)["public_id"]
    json_path = f"/api/estimates/{pid}"
    status, _, _ = wsgi_call(
        app, "POST", f"/project_q02/estimates/{pid}",
        body=urlencode({"action": "unsubscribe", "actor": "demo operator"}).encode(),
        content_type="application/x-www-form-urlencoded",
    )
    assert status == 303
    before = json.loads(api(app, "GET", json_path)[2])
    assert before["unsubscribed"] == 1
    assert sum(e["event_type"] == "estimate.unsubscribed" for e in before["events"]) == 1
    status, _, body = api(app, "POST", f"{json_path}/unsubscribe", {"actor": "demo retry"})
    assert status == 200
    assert json.loads(body) == {"public_id": pid, "unsubscribed": 1}
    assert json.loads(api(app, "GET", json_path)[2]) == before


@pytest.mark.parametrize("bad_action", [None, "", "save"])
def test_q02_browser_rejects_implicit_lifecycle_action_without_mutation(app, settings, bad_action):
    pid = create_sent(app, settings, days_ago=1)["public_id"]
    browser_path = f"/project_q02/estimates/{pid}"
    json_path = f"/api/estimates/{pid}"
    before = json.loads(api(app, "GET", json_path)[2])

    def submit(data):
        return wsgi_call(app, "POST", browser_path, body=urlencode(data).encode(),
                         content_type="application/x-www-form-urlencoded")

    form = {"to_state": "accepted", "actor": "demo operator"}
    if bad_action is not None:
        form["action"] = bad_action
    status, _, page = submit(form)
    assert status == 400 and b"Choose a valid estimate action." in page
    assert json.loads(api(app, "GET", json_path)[2]) == before

    form["action"] = "transition"
    assert submit(form)[0] == 303
    after = json.loads(api(app, "GET", json_path)[2])
    assert after["state"] == "accepted"
    assert [e["event_type"] for e in after["events"][len(before["events"]):]] == ["estimate.accepted"]


def test_q02_browser_transition_checks_rendered_state_but_opt_out_still_applies(app, settings):
    pid = create_sent(app, settings, days_ago=1)["public_id"]
    browser_path = f"/project_q02/estimates/{pid}"
    json_path = f"/api/estimates/{pid}"
    status, _, page = wsgi_call(app, "GET", browser_path)
    assert status == 200
    assert b'name="expected_state" value="sent"' in page
    assert api(app, "POST", f"{json_path}/transition", {"to_state": "viewed"})[0] == 200
    before = json.loads(api(app, "GET", json_path)[2])

    def submit(**fields):
        return wsgi_call(app, "POST", browser_path, body=urlencode(fields).encode(),
                         content_type="application/x-www-form-urlencoded")

    status, _, body = submit(action="transition", expected_state="sent", to_state="accepted")
    assert status == 409 and b"Refresh before applying a transition" in body
    assert json.loads(api(app, "GET", json_path)[2]) == before
    assert submit(action="unsubscribe", expected_state="sent")[0] == 303
    opted_out = json.loads(api(app, "GET", json_path)[2])
    assert opted_out["unsubscribed"] == 1 and opted_out["state"] == "viewed"
    assert submit(action="transition", expected_state="viewed", to_state="accepted")[0] == 303
    assert json.loads(api(app, "GET", json_path)[2])["state"] == "accepted"
