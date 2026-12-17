"""Project Q05 — API + page tests (WSGI, stdlib only). All data synthetic."""
import io
import json

import pytest

from mavenu import reconcile
from tests.conftest import wsgi_call
from tests.test_reconciliation import EXPECTED, INVOICES_CSV, NOW, PAYMENTS_CSV


def wsgi_call_qs(app, method, path, query="", body=b"", content_type="application/json"):
    """wsgi_call variant that sets QUERY_STRING (the conftest client drops it)."""
    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "QUERY_STRING": query,
        "CONTENT_TYPE": content_type,
        "CONTENT_LENGTH": str(len(body)),
        "wsgi.input": io.BytesIO(body),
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


def api(app, method, path, payload=None, query=""):
    body = b""
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
    return wsgi_call_qs(app, method, path, query=query, body=body)


def load(app):
    status, _, body = api(app, "POST", "/api/reconciliation/upload",
                          {"kind": "invoices", "csv": INVOICES_CSV, "actor": "api-test"})
    assert status == 201, body
    status, _, body = api(app, "POST", "/api/reconciliation/upload",
                          {"kind": "payments", "csv": PAYMENTS_CSV, "actor": "api-test"})
    assert status == 201, body
    status, _, body = api(app, "POST", "/api/reconciliation/run-match",
                          {"actor": "api-test"})
    assert status == 200, body
    return json.loads(body)


def test_upload_invoices_and_payments(app):
    load(app)
    status, _, body = api(app, "GET", "/api/reconciliation/summary")
    assert status == 200
    summary = json.loads(body)
    assert summary["invoice_count"] == EXPECTED["invoice_count"]
    assert summary["payment_count"] == EXPECTED["payment_count"]
    assert summary["total_invoiced_cents"] == EXPECTED["total_invoiced_cents"]
    assert summary["outstanding_cents"] == EXPECTED["outstanding_cents"]
    assert summary["overpaid_cents"] == EXPECTED["overpaid_cents"]
    # Money serialized as strings (JSON has no Decimal).
    assert summary["outstanding"] == "3000.00"


def test_upload_invalid_kind_rejected(app):
    status, _, body = api(app, "POST", "/api/reconciliation/upload",
                          {"kind": "ledgers", "csv": "a\n"})
    assert status == 422
    assert json.loads(body)["error"]["code"] == "validation_failed"


def test_upload_reports_row_errors(app):
    bad = "invoice_id,customer,amount,issued_date,due_date\nINV-X,Nope,abc,2026-09-01,2026-10-01\n"
    status, _, body = api(app, "POST", "/api/reconciliation/upload",
                          {"kind": "invoices", "csv": bad})
    assert status == 201
    result = json.loads(body)
    assert result["inserted"] == 0
    assert len(result["errors"]) == 1


def test_run_match_stats(app):
    stats = load(app)
    assert stats["exact_matches"] == EXPECTED["exact_matches"]
    assert stats["fuzzy_matches"] == EXPECTED["fuzzy_matches"]
    assert stats["review_routed"] == EXPECTED["review_routed"]
    assert stats["exceptions_open"] == EXPECTED["open_exceptions"]


def test_exceptions_list_and_filter(app):
    load(app)
    status, _, body = api(app, "GET", "/api/reconciliation/exceptions")
    assert status == 200
    excs = json.loads(body)["exceptions"]
    assert len(excs) == EXPECTED["open_exceptions"]
    kinds = {e["kind"] for e in excs}
    assert kinds == {"partial_payment", "overpaid_invoice", "unmatched_invoice",
                     "unmatched_payment", "review_candidate", "duplicate_payment"}
    status, _, body = api(app, "GET", "/api/reconciliation/exceptions",
                          query="kind=partial_payment")
    assert status == 200
    partials = json.loads(body)["exceptions"]
    assert len(partials) == 2
    assert all(e["suggested_action"] for e in partials)


def test_exception_transition_flow(app):
    load(app)
    status, _, body = api(app, "GET", "/api/reconciliation/exceptions",
                          query="kind=unmatched_invoice")
    exc = json.loads(body)["exceptions"][0]
    exc_id = exc["id"]

    status, _, body = api(app, "GET", f"/api/reconciliation/exceptions/{exc_id}")
    assert status == 200
    assert len(json.loads(body)["history"]) == 1

    status, _, body = api(app, "POST", f"/api/reconciliation/exceptions/{exc_id}/transition",
                          {"to_state": "investigating", "actor": "api-test"})
    assert status == 200
    assert json.loads(body)["exception"]["state"] == "investigating"

    # Illegal: investigating -> open.
    status, _, body = api(app, "POST", f"/api/reconciliation/exceptions/{exc_id}/transition",
                          {"to_state": "open", "actor": "api-test"})
    assert status == 409

    status, _, body = api(app, "POST", f"/api/reconciliation/exceptions/{exc_id}/transition",
                          {"to_state": "resolved", "actor": "api-test"})
    assert status == 200

    status, _, body = api(app, "GET", f"/api/reconciliation/exceptions/{exc_id}")
    hist = json.loads(body)["history"]
    assert [(h["from_state"], h["to_state"]) for h in hist] == [
        (None, "open"), ("open", "investigating"), ("investigating", "resolved")]


def test_exception_transition_unknown_id(app):
    status, _, _ = api(app, "POST", "/api/reconciliation/exceptions/424242/transition",
                       {"to_state": "investigating"})
    assert status == 404


def test_aging_endpoint(app, monkeypatch):
    monkeypatch.setattr(reconcile, "_now_or", lambda now: NOW if now is None else now)
    load(app)
    status, _, body = api(app, "GET", "/api/reconciliation/aging")
    assert status == 200
    payload = json.loads(body)
    buckets = payload["aging"]
    assert buckets["current"]["outstanding_cents"] == 60_000
    assert buckets["1-30"]["outstanding_cents"] == 150_000
    assert buckets["31-60"]["outstanding_cents"] == 60_000
    assert buckets["61-90"]["outstanding_cents"] == 0
    assert buckets["90+"]["outstanding_cents"] == 30_000
    assert buckets["current"]["outstanding"] == "600.00"
    assert sum(b["outstanding_cents"] for b in buckets.values()) == 300_000


def test_pages_render(app):
    for path in ("/project_q05", "/project_q05/exceptions", "/project_q05/reports"):
        status, headers, body = wsgi_call(app, "GET", path)
        assert status == 200, path
        assert b"Q05" in body
    # Detail page for a real exception.
    load(app)
    status, _, body = api(app, "GET", "/api/reconciliation/exceptions",
                          query="state=open")
    exc_id = json.loads(body)["exceptions"][0]["id"]
    status, _, body = wsgi_call(app, "GET", f"/project_q05/exceptions/{exc_id}")
    assert status == 200
    assert b"Suggested next action" in body
    assert b"investigating" in body  # the legal next transition is offered


def test_form_upload_and_match_redirect(app):
    form = "kind=invoices&actor=web-test&csv=".replace("&", "&")
    import urllib.parse
    body = urllib.parse.urlencode({"kind": "invoices", "actor": "web-test",
                                   "csv": INVOICES_CSV}).encode()
    status, headers, _ = wsgi_call(app, "POST", "/project_q05/upload", body=body,
                                   content_type="application/x-www-form-urlencoded")
    assert status == 303
    assert headers["Location"] == "/project_q05/exceptions"


def test_hub_and_nav_link_q05(app):
    status, _, body = wsgi_call(app, "GET", "/")
    assert status == 200
    assert b"Q05" in body
    assert b"/project_q05/exceptions" in body


def test_reports_page_pins_all_totals_across_a_matching_commit(app, conn, settings, monkeypatch):
    from mavenu import matching
    from mavenu.db import get_connection

    invoices = "invoice_id,customer,amount,issued_date,due_date\nI-1,Fixture,10.00,2026-10-01,2026-10-23\n"
    payments = (
        "payment_id,invoice_ref,customer,amount,paid_date,note\n"
        "P-1,I-1,Fixture,10.00,2026-10-23,\n"
        "P-2,UNKNOWN,Other Fixture,25.00,2026-10-23,\n"
    )
    assert reconcile.ingest_invoices(conn, invoices, now=NOW)["inserted"] == 1
    monkeypatch.setattr(reconcile, "_now_or", lambda value: NOW if value is None else value)
    original = reconcile.reconciliation_summary
    writer = get_connection(settings.db_path)
    committed = False

    def summary_then_commit(reader):
        nonlocal committed
        summary = original(reader)
        if not committed:
            committed = True
            assert reconcile.ingest_payments(writer, payments, now=NOW)["inserted"] == 2
            assert matching.run_match(writer, now=NOW)["exact_matches"] == 1
        return summary

    monkeypatch.setattr(reconcile, "reconciliation_summary", summary_then_commit)
    try:
        status, _, before = api(app, "GET", "/project_q05/reports")
        assert status == 200 and committed
        assert b"<strong>10.00</strong>" in before
        assert b"<td>current</td><td>1</td><td>10.00</td>" in before
        assert b"<td>0-7 days</td><td>0</td>" in before
        status, _, after = api(app, "GET", "/project_q05/reports")
        assert status == 200
        assert b"<strong>0.00</strong>" in after
        assert b"<td>current</td><td>0</td><td>0.00</td>" in after
        assert b"<td>0-7 days</td><td>1</td>" in after
    finally:
        writer.close()


@pytest.mark.parametrize("browser", [False, True])
def test_exception_detail_keeps_state_and_history_together(app, settings, monkeypatch, browser):
    from mavenu.db import get_connection

    load(app)
    _, _, body = api(app, "GET", "/api/reconciliation/exceptions", query="kind=unmatched_invoice")
    exc_id = json.loads(body)["exceptions"][0]["id"]
    writer = get_connection(settings.db_path)
    original = reconcile.exception_history
    committed = False

    def history_after_transition(reader, requested_id):
        nonlocal committed
        if not committed:
            assert requested_id == exc_id
            committed = True
            reconcile.transition_exception(writer, exc_id, "investigating",
                                           actor="second-operator")
        return original(reader, requested_id)

    monkeypatch.setattr(reconcile, "exception_history", history_after_transition)
    prefix = "/project_q05/exceptions" if browser else "/api/reconciliation/exceptions"
    try:
        status, _, before = api(app, "GET", f"{prefix}/{exc_id}")
        assert status == 200 and committed
        status, _, after = api(app, "GET", f"{prefix}/{exc_id}")
        assert status == 200
        assert api(app, "GET", f"{prefix}/424242")[0] == 404
        if browser:
            assert b'class="state">open</span>' in before
            assert b'name="to_state" value="investigating"' in before
            assert b"second-operator" not in before
            assert b'class="state">investigating</span>' in after
            assert b'name="to_state" value="resolved"' in after
            assert b"<td>open</td><td>investigating</td><td>second-operator</td>" in after
        else:
            first, second = json.loads(before), json.loads(after)
            assert set(first) == set(second) == {"exception", "history"}
            assert first["exception"]["state"] == first["history"][-1]["to_state"] == "open"
            assert len(first["history"]) == 1
            assert second["exception"]["state"] == second["history"][-1]["to_state"] == "investigating"
            assert second["history"][-1]["actor"] == "second-operator"
    finally:
        writer.close()


def test_browser_exception_queue_filters_active_and_terminal_cases_without_mutation(app, conn):
    page = "/project_q05/exceptions"
    assert b"Queue is empty" in api(app, "GET", page)[2]
    empty = api(app, "GET", page, query="state=resolved")[2]
    assert b"No exceptions match the resolved filter." in empty and b"Queue is empty" not in empty
    load(app)
    path = "/api/reconciliation/exceptions"
    cases = json.loads(api(app, "GET", path)[2])["exceptions"]
    assert len(cases) >= 4
    cases = dict(zip(("open", "investigating", "resolved", "written_off"), cases))
    for state, case in cases.items():
        if state != "open":
            reconcile.transition_exception(conn, case["id"], "investigating", actor="fixture", now=NOW)
        if state in {"resolved", "written_off"}:
            reconcile.transition_exception(conn, case["id"], state, actor="fixture", now=NOW)
    before = list(conn.iterdump())

    def marker(case):
        return f'>{case["id"]}</a></td>'.encode()

    status, _, all_rows = api(app, "GET", page)
    assert status == 200 and all(marker(case) in all_rows for case in cases.values())
    for state, case in cases.items():
        status, _, filtered = api(app, "GET", page, query=f"state={state}")
        assert status == 200 and marker(case) in filtered
        assert all(marker(other) not in filtered for key, other in cases.items() if key != state)
    status, _, invalid = api(app, "GET", page, query="state=paused")
    assert status == 422 and b"Choose a valid exception state." in invalid
    assert list(conn.iterdump()) == before


def test_browser_csv_upload_reports_bounded_safe_details_and_keeps_valid_row(app):
    from urllib.parse import urlencode

    for kind, header, valid, invalid, safe in (
        ("invoices", "invoice_id,customer,amount,issued_date,due_date",
         "I1,Synthetic Customer,10.00,2026-10-01,2026-10-03",
         "I2,PRIVATE CUSTOMER,BAD-AMOUNT,2026-10-01,BAD-DATE", b"due date"),
        ("payments", "payment_id,invoice_ref,customer,amount,paid_date,note",
         "P1,I1,Synthetic Customer,10.00,2026-10-03,",
         "P2,I1,PRIVATE CUSTOMER,BAD-AMOUNT,BAD-DATE,", b"payment date"),
    ):
        def upload(csv):
            return wsgi_call(app, "POST", "/project_q05/upload",
                             body=urlencode({"kind": kind, "csv": csv}).encode(),
                             content_type="application/x-www-form-urlencoded")

        status, _, page = upload("\n".join([header, invalid, valid] + [invalid] * 11))
        assert status == 200
        assert b"Data record 1 (excluding header)" in page and b"12 issue(s); 1 inserted." in page
        assert b"2 additional issue(s) not shown." in page
        assert safe in page and b"currency amount" in page
        assert b"PRIVATE CUSTOMER" not in page and b"BAD-AMOUNT" not in page and b"BAD-DATE" not in page
        status, _, page = upload(header + ",PRIVATE HEADER,PRIVATE HEADER\n")
        assert status == 200 and b"Use each header name only once." in page
        assert b"PRIVATE HEADER" not in page


def test_browser_aging_label_matches_exact_90_and_91_day_boundary(app, conn, monkeypatch):
    from datetime import timedelta

    monkeypatch.setattr(reconcile, "_now_or", lambda now: NOW if now is None else now)
    csv = "invoice_id,customer,amount,issued_date,due_date\n"
    for days, amount in ((90, "10.25"), (91, "20.75")):
        due = NOW.date() - timedelta(days=days)
        csv += f"I-{days},Example,{amount},{due},{due}\n"
    assert reconcile.ingest_invoices(conn, csv, now=NOW)["inserted"] == 2

    status, _, body = api(app, "GET", "/project_q05/reports")
    assert status == 200
    assert b"<td>61-90</td><td>1</td><td>10.25</td>" in body
    assert b"<td>Over 90 days</td><td>1</td><td>20.75</td>" in body
    assert b"<td>90+</td>" not in body

    status, _, payload = api(app, "GET", "/api/reconciliation/aging")
    assert status == 200
    aging = json.loads(payload)["aging"]
    assert aging["61-90"]["outstanding_cents"] == 1025
    assert aging["90+"]["outstanding_cents"] == 2075
    assert "Over 90 days" not in aging


@pytest.mark.parametrize("include_invalid", [False, True])
def test_browser_payment_upload_reports_only_same_file_repeat_rows(app, conn, include_invalid):
    from urllib.parse import urlencode

    def upload(csv):
        return wsgi_call(app, "POST", "/project_q05/upload",
                         body=urlencode({"kind": "payments", "csv": csv}).encode(),
                         content_type="application/x-www-form-urlencoded")

    header = "payment_id,invoice_ref,customer,amount,paid_date,note\n"
    payment = "PRIV-KEY,I-1,PRIVATE CUSTOMER,10.25,2026-10-03,PRIVATE NOTE\n"
    other = "OTHER-KEY,I-2,Other test customer,2.00,2026-10-03,\n"
    invalid = "INVALID,I-1,PRIVATE REJECTION,invalid-amount,2026-10-03,\n"
    assert upload(header + other)[0] == 303
    status, _, page = upload(header + other + payment * 3 + (invalid if include_invalid else ""))
    assert status == 200
    assert b"Skipped 2 repeated payment row(s) in this upload." in page
    assert b'href="/project_q05/exceptions?state=open&amp;kind=duplicate_payment"' in page
    assert (b"1 issue(s); 1 inserted." in page) == include_invalid
    assert all(token not in page for token in (
        b"PRIV-KEY", b"PRIVATE CUSTOMER", b"PRIVATE NOTE", b"PRIVATE REJECTION", b"invalid-amount",
    ))
    cases = reconcile.list_exceptions(conn, state="open", kind="duplicate_payment")
    assert len(cases) == 1
    assert len(reconcile.exception_history(conn, cases[0]["id"])) == 1
    assert reconcile.reconciliation_summary(conn)["total_paid_cents"] == 1225
    status, headers, page = upload(header + payment)
    assert status == 303 and headers["Location"] == "/project_q05/exceptions" and not page
    assert reconcile.list_exceptions(conn, state="open", kind="duplicate_payment") == cases

    status, _, page = upload(header + payment * 2)
    assert status == 200 and b"Skipped 1 repeated payment row(s)" in page
    assert reconcile.list_exceptions(conn, state="open", kind="duplicate_payment") == cases
    assert len(reconcile.exception_history(conn, cases[0]["id"])) == 1


def test_browser_payment_repeat_notice_does_not_survive_csv_rollback(app, conn):
    from urllib.parse import urlencode

    header = "payment_id,invoice_ref,customer,amount,paid_date,note\n"
    row = "X,I,Synthetic,10.25,2026-10-03,\n"
    status, _, page = wsgi_call(
        app, "POST", "/project_q05/upload",
        body=urlencode({"kind": "payments", "csv": header + row * 2 + '"unterminated\n'}).encode(),
        content_type="application/x-www-form-urlencoded",
    )
    assert status == 200 and b"Check CSV quoting" in page
    assert b"repeated payment row(s)" not in page
    assert reconcile.reconciliation_summary(conn)["payment_count"] == 0
    assert not reconcile.list_exceptions(conn, kind="duplicate_payment")


def test_payment_upload_api_does_not_expose_browser_repeat_count(app):
    status, _, body = api(app, "POST", "/api/reconciliation/upload",
                          {"kind": "payments", "csv": PAYMENTS_CSV})
    assert status == 201
    result = json.loads(body)
    assert set(result) == {"kind", "inserted", "skipped_idempotent", "sanitized", "errors", "batch"}
    assert result["inserted"] == 10 and result["errors"] == []


def test_browser_filter_combines_state_and_kind_in_a_mixed_queue(app, conn):
    from urllib.parse import urlencode

    load(app)
    header = "payment_id,invoice_ref,customer,amount,paid_date,note\n"
    first = "demo-repeat-1,I-1,Example,1.25,2026-10-03,\n"
    second = "demo-repeat-2,I-1,Example,2.50,2026-10-03,\n"
    status, _, notice = wsgi_call(
        app, "POST", "/project_q05/upload",
        body=urlencode({"kind": "payments", "csv": header + first * 2 + second * 2}).encode(),
        content_type="application/x-www-form-urlencoded",
    )
    assert status == 200
    assert b'href="/project_q05/exceptions?state=open&amp;kind=duplicate_payment"' in notice
    assert b"demo-repeat-1" not in notice and b"demo-repeat-2" not in notice
    keep, closed = [e for e in reconcile.list_exceptions(conn, kind="duplicate_payment")
                    if e["ref_public_id"].startswith("demo-repeat-")]
    reconcile.transition_exception(conn, closed["id"], "investigating", actor="fixture", now=NOW)
    reconcile.transition_exception(conn, closed["id"], "resolved", actor="fixture", now=NOW)
    unrelated = next(e for e in reconcile.list_exceptions(conn, state="open")
                     if e["kind"] != "duplicate_payment")

    page = "/project_q05/exceptions"

    def marker(case):
        return f'>{case["id"]}</a></td>'.encode()

    before = list(conn.iterdump())
    status, _, combined = api(app, "GET", page, query="state=open&kind=duplicate_payment")
    assert status == 200 and marker(keep) in combined
    assert marker(closed) not in combined and marker(unrelated) not in combined
    assert b'state=resolved&amp;kind=duplicate_payment' in combined
    assert b'state=open&amp;kind=unmatched_invoice' in combined
    default = api(app, "GET", page)[2]
    assert all(marker(case) in default for case in (keep, closed, unrelated))
    state_only = api(app, "GET", page, query="state=open")[2]
    assert marker(keep) in state_only and marker(unrelated) in state_only
    assert marker(closed) not in state_only
    for query in ("kind=", "kind=bogus"):
        status, _, invalid = api(app, "GET", page, query=query)
        assert status == 422 and b"Choose a valid exception kind." in invalid
    assert list(conn.iterdump()) == before


def test_exception_navigation_keeps_valid_filters_through_transition(app):
    load(app)
    cases = json.loads(api(app, "GET", "/api/reconciliation/exceptions")[2])["exceptions"]
    case = next(e for e in cases if e["state"] == "open")
    page = "/project_q05/exceptions"
    detail = f"{page}/{case['id']}"
    query = f"state=open&kind={case['kind']}"
    html_query = query.replace("&", "&amp;")
    status, _, queue = api(app, "GET", page, query=query)
    assert status == 200 and f'href="{detail}?{html_query}"'.encode() in queue
    status, _, body = api(app, "GET", detail, query=query)
    assert status == 200
    assert f'href="{page}?{html_query}"'.encode() in body
    assert f'action="{detail}?{html_query}"'.encode() in body
    result = wsgi_call_qs(app, "POST", detail, query=query, body=b"to_state=investigating",
                          content_type="application/x-www-form-urlencoded")
    assert result[0] == 303 and result[1]["Location"] == f"{detail}?{query}"
    status, _, body = api(app, "GET", detail, query=query)
    assert status == 200 and b'class="state">investigating' in body
    assert f'href="{page}?{html_query}"'.encode() in body
    assert f'href="{detail}?{html_query}"'.encode() not in api(app, "GET", page, query=query)[2]
    status, _, body = api(app, "GET", detail, query="state=bogus&kind=&return=unrelated")
    assert status == 200 and f'href="{page}">← Back to queue'.encode() in body
    assert b"unrelated" not in body


def test_documented_duplicate_payment_walkthrough(app):
    """Run the copy-paste demo through its browser endpoints against an empty DB."""
    import html
    import re
    from pathlib import Path
    from urllib.parse import urlencode, urlsplit

    demo = Path(__file__).resolve().parents[1] / "projects/project_q05/DEMO.md"
    invoices, payments = re.findall(r"```csv\n(.*?)```", demo.read_text(encoding="utf-8"), re.S)

    def browser(method, url, form=None):
        target = urlsplit(url)
        return wsgi_call_qs(
            app, method, target.path, query=target.query,
            body=urlencode(form).encode() if form is not None else b"",
            content_type="application/x-www-form-urlencoded",
        )

    queue = "/project_q05/exceptions"
    status, headers, _ = browser("POST", "/project_q05/upload", {"kind": "invoices", "csv": invoices})
    assert status == 303 and headers["Location"] == queue
    status, _, notice = browser("POST", "/project_q05/upload", {"kind": "payments", "csv": payments})
    assert status == 200 and b"Skipped 1 repeated payment row(s) in this upload." in notice
    open_duplicates = queue + "?state=open&kind=duplicate_payment"
    assert html.escape(open_duplicates).encode() in notice

    def case_link(list_url):
        status, _, page = browser("GET", list_url)
        assert status == 200
        (link,) = re.findall(rb'href="(/project_q05/exceptions/[^"]+)"', page)
        return html.unescape(link.decode())

    case = case_link(open_duplicates)
    status, headers, _ = browser("POST", case, {"to_state": "investigating", "actor": "demo operator"})
    assert status == 303 and headers["Location"] == case
    status, _, page = browser("GET", case)
    assert status == 200 and html.escape(open_duplicates).encode() in page
    assert b"<td>open</td><td>investigating</td><td>demo operator</td>" in page
    assert b"No exceptions match the selected filters." in browser("GET", open_duplicates)[2]

    case = case_link(queue + "?state=investigating&kind=duplicate_payment")
    status, headers, _ = browser("POST", case, {"to_state": "resolved", "actor": "demo operator"})
    assert status == 303 and headers["Location"] == case
    assert b"<td>investigating</td><td>resolved</td><td>demo operator</td>" in browser("GET", case)[2]

    status, headers, _ = browser("POST", "/project_q05/run-match", {"actor": "demo operator"})
    assert status == 303 and headers["Location"] == queue
    assert b"partial_payment" in browser("GET", queue + "?state=open")[2]
    status, _, reports = browser("GET", "/project_q05/reports")
    assert status == 200
    assert b"<th>Total invoiced</th><td>100.00 (1)" in reports
    assert b"<th>Total paid</th><td>60.00 (1)" in reports
    assert b"<th>Matched payments</th><td>60.00" in reports
    assert b"<th>Outstanding</th><td><strong>40.00</strong>" in reports


def test_browser_empty_queue_does_not_ask_operator_to_repeat_successful_match(app, conn):
    invoices = "invoice_id,customer,amount,issued_date,due_date\nI-1,Example,12.34,2026-10-01,2026-10-31\n"
    payments = "payment_id,invoice_ref,customer,amount,paid_date,note\nP-1,I-1,Example,12.34,2026-10-03,\n"
    upload = "/api/reconciliation/upload"
    assert api(app, "POST", upload, {"kind": "invoices", "csv": invoices})[0] == 201
    assert api(app, "POST", upload, {"kind": "payments", "csv": payments})[0] == 201
    status, headers, _ = wsgi_call_qs(app, "POST", "/project_q05/run-match",
                                      content_type="application/x-www-form-urlencoded")
    assert status == 303 and headers["Location"] == "/project_q05/exceptions"
    before = list(conn.iterdump())
    status, _, page = api(app, "GET", headers["Location"])
    assert status == 200
    assert b"Queue is empty. Use Reports to verify reconciliation totals." in page
    assert b"ingest CSVs and run the matcher" not in page
    assert b'href="/project_q05/reports"' in page
    assert b"No exceptions match the open filter." in api(app, "GET", headers["Location"], query="state=open")[2]
    assert reconcile.reconciliation_summary(conn)["matched_payments_cents"] == 1234
    assert list(conn.iterdump()) == before


def test_browser_payment_reimport_explains_conflict_without_echoing_values(app, conn):
    from urllib.parse import urlencode

    header = "payment_id,invoice_ref,customer,amount,paid_date,note\n"

    def upload(row):
        return wsgi_call(app, "POST", "/project_q05/upload",
                         body=urlencode({"kind": "payments", "csv": header + row}).encode(),
                         content_type="application/x-www-form-urlencoded")

    assert upload("PRIV-ID,I-1,Example,10.25,2026-10-01,\n")[0] == 303
    status, _, page = upload("PRIV-ID,PRIV-REF,PRIV-NAME,15000.09,2026-10-03,PRIV-NOTE\n")
    assert status == 200 and b"Data record 1 (excluding header)" in page
    assert b"Payment ID already exists with different payment details; the original was kept." in page
    assert b"repeated payment row(s)" not in page
    assert not any(s in page for s in (b"PRIV-ID", b"PRIV-REF", b"PRIV-NAME", b"15000.09", b"PRIV-NOTE"))
    summary = reconcile.reconciliation_summary(conn)
    assert summary["total_paid_cents"] == 1025 and summary["payment_count"] == 1


def test_browser_invoice_reimport_explains_conflict_without_echoing_values(app, conn):
    from urllib.parse import urlencode

    header = "invoice_id,customer,amount,issued_date,due_date\n"

    def upload(row):
        return wsgi_call(app, "POST", "/project_q05/upload",
                         body=urlencode({"kind": "invoices", "csv": header + row}).encode(),
                         content_type="application/x-www-form-urlencoded")

    assert upload("PRIV-ID,Example,10.25,2026-10-01,2026-10-31\n")[0] == 303
    status, _, page = upload("PRIV-ID,PRIV-NAME,15000.09,2026-10-03,2026-11-03\n")
    assert status == 200 and b"Data record 1 (excluding header)" in page
    assert b"Invoice ID already exists with different invoice details; the original was kept." in page
    assert not any(s in page for s in (b"PRIV-ID", b"PRIV-NAME", b"15000.09", b"2026-11-03"))
    summary = reconcile.reconciliation_summary(conn)
    assert summary["total_invoiced_cents"] == 1025 and summary["invoice_count"] == 1


@pytest.mark.parametrize("kind,header,original,mixed,table", [
    ("invoices", "invoice_id,customer,amount,issued_date,due_date",
     "SYN-ORIGINAL,Test,10.25,2026-10-01,2026-10-31",
     "SYN-ORIGINAL,Changed,10.26,2026-10-01,2026-10-31\n"
     "SYN-NEW,Test,20.00,2026-10-01,2026-10-31", "recon_invoices"),
    ("payments", "payment_id,invoice_ref,customer,amount,paid_date,note",
     "SYN-ORIGINAL,I-1,Test,10.25,2026-10-15,Original note",
     "SYN-ORIGINAL,I-1,Changed,10.26,2026-10-15,Other note\n"
     "SYN-NEW,I-2,Test,20.00,2026-10-15,\n"
     "SYN-NEW,I-2,Test,20.00,2026-10-15,", "recon_payments"),
])
def test_browser_malformed_mixed_import_reports_file_rollback(app, conn, kind, header, original, mixed, table):
    from urllib.parse import urlencode

    def upload(rows):
        return wsgi_call(app, "POST", "/project_q05/upload",
                         body=urlencode({"kind": kind, "csv": header + "\n" + rows + "\n"}).encode(),
                         content_type="application/x-www-form-urlencoded")

    assert upload(original)[0] == 303
    saved = [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
    assert len(saved) == 1
    status, _, page = upload(mixed + '\n"unfinished')
    assert status == 200
    assert b"File rejected; no rows imported." in page
    assert b"Check CSV quoting and field separators." in page
    assert all(token not in page for token in (b"SYN-NEW", b"SYN-ORIGINAL", b"10.26", b"unfinished"))
    assert b"repeated payment row(s)" not in page
    assert b"already exists with different" not in page
    assert [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")] == saved
    assert not reconcile.list_exceptions(conn)
    assert conn.execute("SELECT COUNT(*) FROM recon_exception_events").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM recon_runs").fetchone()[0] == 2

    status, _, page = upload(mixed)
    assert status == 200 and b"1 issue(s); 1 inserted." in page
    assert len(conn.execute(f"SELECT * FROM {table}").fetchall()) == 2


@pytest.mark.parametrize("kind,header,conflict", [
    ("invoices", "invoice_id,customer,amount,issued_date,due_date",
     "I-1,Fixture,125.00,2026-10-01,2026-10-31"),
    ("payments", "payment_id,invoice_ref,customer,amount,paid_date,note",
     "P-1,I-1,Fixture,75.00,2026-10-15,Proposed edit"),
])
def test_rejected_correction_preserves_match_balance_and_review_history(app, conn, kind, header, conflict):
    from urllib.parse import urlencode

    def json_call(method, endpoint, payload=None, query=""):
        status, _, content = api(app, method, "/api/reconciliation/" + endpoint, payload, query=query)
        assert status in (200, 201)
        return json.loads(content)

    json_call("POST", "upload", {"kind": "invoices", "csv":
        "invoice_id,customer,amount,issued_date,due_date\nI-1,Fixture,100.00,2026-10-01,2026-10-31\n"})
    json_call("POST", "upload", {"kind": "payments", "csv":
        "payment_id,invoice_ref,customer,amount,paid_date,note\nP-1,I-1,Fixture,60.00,2026-10-15,Original\n"})
    assert json_call("POST", "run-match", {})["exact_matches"] == 1
    case, = json_call("GET", "exceptions", query="kind=partial_payment")["exceptions"]
    case_url = f"exceptions/{case['id']}"
    json_call("POST", case_url + "/transition", {"to_state": "investigating", "actor": "demo operator"})
    original_case = json_call("GET", case_url)
    assert original_case["history"][-1]["actor"] == "demo operator"
    assert original_case["history"][-1]["to_state"] == "investigating"

    def matches():
        return [tuple(row) for row in conn.execute("SELECT * FROM recon_matches ORDER BY id")]

    original_links = matches()
    assert len(original_links) == 1
    before = json_call("GET", "summary")
    assert (before["matched_payments_cents"], before["outstanding_cents"]) == (6000, 4000)
    data = {"kind": kind, "csv": header + "\n" + conflict + "\n"}
    status, _, page = wsgi_call(app, "POST", "/project_q05/upload",
                                body=urlencode(data).encode(),
                                content_type="application/x-www-form-urlencoded")
    assert status == 200 and b"1 issue(s); 0 inserted." in page
    assert b"Verify the correction against the source. Do not assign a new ID to force it through." in page
    rejected = json_call("POST", "upload", data)
    assert rejected["inserted"] == 0 and rejected["skipped_idempotent"] == 0
    assert set(rejected["errors"][0]) == {"row", "invoice_conflict" if kind == "invoices" else "payment_conflict"}
    assert json_call("POST", "run-match", {})["exact_matches"] == 0
    assert json_call("GET", "summary") == before
    assert json_call("GET", case_url) == original_case
    assert matches() == original_links
