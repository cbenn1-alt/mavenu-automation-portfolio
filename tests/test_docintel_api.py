"""Project P03 — API + page tests (WSGI, stdlib only). All data synthetic."""
import json

import pytest

from tests.conftest import wsgi_call
from tests.test_docintel import DOCS_JSON, EXPECTED, NOW
from tests.test_reconciliation_api import wsgi_call_qs


def api(app, method, path, payload=None, query=""):
    body = b""
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
    return wsgi_call_qs(app, method, path, query=query, body=body)


def load(app):
    status, _, body = api(app, "POST", "/api/docintel/upload",
                          {"format": "json", "payload": DOCS_JSON, "actor": "api-test"})
    assert status == 201, body
    status, _, body = api(app, "POST", "/api/docintel/extract", {"actor": "api-test"})
    assert status == 200, body
    return json.loads(body)


def test_upload_and_extract(app):
    stats = load(app)
    assert stats["documents"] == EXPECTED["document_count"]
    assert stats["accepted"] == EXPECTED["accepted_docs"]
    assert stats["needs_review"] == EXPECTED["needs_review_docs"]
    assert stats["exceptions_raised"] == 4  # duplicate raised at ingest
    status, _, body = api(app, "GET", "/api/docintel/summary")
    assert status == 200
    summary = json.loads(body)
    assert summary["document_count"] == EXPECTED["document_count"]
    assert summary["fields_total"] == EXPECTED["fields_total"]
    assert summary["accepted_money_cents"] == EXPECTED["accepted_money_cents"]
    assert summary["accepted_money"] == "52422.89"
    assert len(summary["review_backlog"]) == 4


def test_upload_invalid_format_rejected(app):
    status, _, body = api(app, "POST", "/api/docintel/upload",
                          {"format": "xml", "payload": "<x/>"})
    assert status == 422
    assert json.loads(body)["error"]["code"] == "validation_failed"


def test_upload_reports_row_errors(app):
    bad = json.dumps([
        {"doc_id": "DOC-OK-001", "doc_type": "invoice", "text": "Vendor: X\nTotal: $10.00\n"},
        {"doc_id": "DOC-BAD-001", "doc_type": "ledger", "text": "Vendor: X\n"},
    ])
    status, _, body = api(app, "POST", "/api/docintel/upload",
                          {"format": "json", "payload": bad})
    assert status == 201
    result = json.loads(body)
    assert result["inserted"] == 1
    assert len(result["errors"]) == 1


def test_upload_reports_non_object_row_without_dropping_valid_row(app):
    payload = json.dumps([None, {"doc_id": "DOC-OK-001", "doc_type": "invoice",
                                 "text": "Vendor: X"}])
    status, _, body = api(app, "POST", "/api/docintel/upload",
                          {"format": "json", "payload": payload})
    assert status == 201
    result = json.loads(body)
    assert result["inserted"] == 1
    assert result["errors"] == [{"row": 1, "document": "Document must be an object."}]
    status, _, body = api(app, "GET", "/api/docintel/documents/DOC-OK-001")
    assert status == 200
    assert json.loads(body)["document"]["state"] == "ingested"


def test_documents_list_and_filter(app):
    load(app)
    status, _, body = api(app, "GET", "/api/docintel/documents")
    assert status == 200
    docs = json.loads(body)["documents"]
    assert len(docs) == EXPECTED["document_count"]
    status, _, body = api(app, "GET", "/api/docintel/documents", query="state=accepted")
    assert status == 200
    accepted = json.loads(body)["documents"]
    assert len(accepted) == EXPECTED["accepted_docs"]
    assert all(d["state"] == "accepted" for d in accepted)
    status, _, body = api(app, "GET", "/api/docintel/documents", query="doc_type=contract")
    assert len(json.loads(body)["documents"]) == 1


def test_document_detail_with_fields_and_history(app):
    load(app)
    status, _, body = api(app, "GET", "/api/docintel/documents/DOC-INV-002")
    assert status == 200
    payload = json.loads(body)
    doc = payload["document"]
    assert doc["state"] == "needs_review"
    assert doc["doc_confidence"] == "0.60"
    vendor = next(f for f in doc["fields"] if f["field_name"] == "vendor")
    assert vendor["status"] == "proposed"
    assert vendor["rule_id"] == "vendor_first_line"
    assert vendor["source_line"] == 1
    assert [(h["from_state"], h["to_state"]) for h in payload["history"]] == [
        ("ingested", "needs_review")]


def test_document_detail_unknown_id(app):
    status, _, body = api(app, "GET", "/api/docintel/documents/DOC-NOPE-001")
    assert status == 404


def test_field_review_flow(app):
    load(app)
    # Accept the proposed vendor field; the document becomes accepted and
    # its low_confidence exception resolves.
    status, _, body = api(
        app, "POST", "/api/docintel/documents/DOC-INV-002/fields/vendor/review",
        {"action": "accept", "actor": "api-test"})
    assert status == 200, body
    assert json.loads(body)["field"]["status"] == "accepted"
    status, _, body = api(app, "GET", "/api/docintel/documents/DOC-INV-002")
    assert json.loads(body)["document"]["state"] == "accepted"

    # Correct the missing due_date on INV-003.
    status, _, body = api(
        app, "POST", "/api/docintel/documents/DOC-INV-003/fields/due_date/review",
        {"action": "correct", "actor": "api-test", "corrected_value": "2026-10-17"})
    assert status == 200, body
    assert json.loads(body)["field"]["value_text"] == "2026-10-17"
    status, _, body = api(app, "GET", "/api/docintel/documents/DOC-INV-003")
    assert json.loads(body)["document"]["state"] == "accepted"


def test_field_review_illegal_actions(app):
    load(app)
    # Accept a missing field: nothing to accept.
    status, _, body = api(
        app, "POST", "/api/docintel/documents/DOC-INV-003/fields/due_date/review",
        {"action": "accept", "actor": "api-test"})
    assert status == 409
    # Correct an accepted, locked field.
    status, _, body = api(
        app, "POST", "/api/docintel/documents/DOC-INV-001/fields/vendor/review",
        {"action": "correct", "actor": "api-test", "corrected_value": "Other Co"})
    assert status == 409
    # Unknown action.
    status, _, body = api(
        app, "POST", "/api/docintel/documents/DOC-INV-002/fields/vendor/review",
        {"action": "shred", "actor": "api-test"})
    assert status == 409
    # Unknown field.
    status, _, body = api(
        app, "POST", "/api/docintel/documents/DOC-INV-002/fields/nope/review",
        {"action": "accept", "actor": "api-test"})
    assert status == 404


def test_document_reject_flow(app):
    load(app)
    status, _, body = api(app, "POST", "/api/docintel/documents/DOC-GARBAGE-001/reject",
                          {"actor": "api-test", "detail": "unreadable"})
    assert status == 200
    assert json.loads(body)["document"]["state"] == "rejected"
    # Rejecting again is illegal.
    status, _, body = api(app, "POST", "/api/docintel/documents/DOC-GARBAGE-001/reject",
                          {"actor": "api-test"})
    assert status == 409


def test_exceptions_list_and_transition(app):
    load(app)
    status, _, body = api(app, "GET", "/api/docintel/exceptions")
    assert status == 200
    excs = json.loads(body)["exceptions"]
    assert len(excs) == EXPECTED["open_exceptions"]
    kinds = {e["kind"] for e in excs}
    assert kinds == {"low_confidence", "missing_field", "validation_failed",
                     "duplicate_document", "unparseable_document"}
    status, _, body = api(app, "GET", "/api/docintel/exceptions",
                          query="kind=missing_field")
    assert status == 200
    missing = json.loads(body)["exceptions"]
    assert len(missing) == 1
    assert all(e["suggested_action"] for e in missing)

    exc_id = missing[0]["id"]
    status, _, body = api(app, "GET", f"/api/docintel/exceptions/{exc_id}")
    assert status == 200
    assert len(json.loads(body)["history"]) == 1

    # Illegal: open -> resolved is not a legal move.
    status, _, body = api(app, "POST", f"/api/docintel/exceptions/{exc_id}/transition",
                          {"to_state": "resolved", "actor": "api-test"})
    assert status == 409
    status, _, body = api(app, "POST", f"/api/docintel/exceptions/{exc_id}/transition",
                          {"to_state": "investigating", "actor": "api-test"})
    assert status == 200
    status, _, body = api(app, "POST", f"/api/docintel/exceptions/{exc_id}/transition",
                          {"to_state": "resolved", "actor": "api-test"})
    assert status == 200


def test_exception_transition_unknown_id(app):
    status, _, _ = api(app, "POST", "/api/docintel/exceptions/424242/transition",
                       {"to_state": "investigating"})
    assert status == 404


def test_pages_render(app):
    for path in ("/project03", "/project03/documents",
                 "/project03/exceptions", "/project03/reports"):
        status, headers, body = wsgi_call(app, "GET", path)
        assert status == 200, path
        assert b"P03" in body
    load(app)
    status, _, body = wsgi_call(app, "GET", "/project03/documents/DOC-INV-002")
    assert status == 200
    assert b"vendor" in body
    assert b"Accept" in body  # the legal next review action is offered
    status, _, body = api(app, "GET", "/api/docintel/exceptions",
                          query="state=open")
    exc_id = json.loads(body)["exceptions"][0]["id"]
    status, _, body = wsgi_call(app, "GET", f"/project03/exceptions/{exc_id}")
    assert status == 200
    assert b"Suggested next action" in body


def test_detail_page_offers_correction_only_for_flagged_accepted_field(app):
    load(app)
    # DOC-RCP-002: payment_method is accepted but flagged by an open
    # validation_failed exception — the Correct form must be offered.
    status, _, body = wsgi_call(app, "GET", "/project03/documents/DOC-RCP-002")
    assert status == 200
    assert b"flagged invalid" in body
    assert b"Correct" in body
    # DOC-INV-001: clean accepted document — every field locked, no
    # Correct form anywhere on the page.
    status, _, body = wsgi_call(app, "GET", "/project03/documents/DOC-INV-001")
    assert status == 200
    assert b"locked (accepted)" in body
    assert b"flagged invalid" not in body
    assert b"Correct" not in body


def test_form_upload_and_extract_redirect(app):
    import urllib.parse
    body = urllib.parse.urlencode({"format": "json", "actor": "web-test",
                                   "payload": DOCS_JSON}).encode()
    status, headers, _ = wsgi_call(app, "POST", "/project03/upload", body=body,
                                   content_type="application/x-www-form-urlencoded")
    assert status == 303
    assert headers["Location"] == "/project03/documents"
    body = urllib.parse.urlencode({"actor": "web-test"}).encode()
    status, headers, _ = wsgi_call(app, "POST", "/project03/extract", body=body,
                                   content_type="application/x-www-form-urlencoded")
    assert status == 303
    assert headers["Location"] == "/project03/documents"


def test_hub_and_nav_link_p03(app):
    status, _, body = wsgi_call(app, "GET", "/")
    assert status == 200
    assert b"P03" in body
    assert b"/project03/documents" in body
    assert b"Gate C" in body


def test_summary_preserves_exact_money_past_sqlite_aggregate_range(app):
    status, _, body = api(app, "GET", "/api/docintel/summary")
    assert status == 200, body
    assert json.loads(body)["accepted_money"] == "0.00"

    docs = [
        {"doc_id": f"DOC-LARGE-{index:03}", "doc_type": "invoice",
         "text": f"Vendor: Fixture LLC\nInvoice No: INV-2026-{index:04}\n"
                 "Invoice Date: 2026-09-01\nDue Date: 2026-10-01\n"
                 "Total: $999999999999999.99\n"}
        for index in range(100)
    ]
    status, _, body = api(app, "POST", "/api/docintel/upload",
                          {"format": "json", "payload": json.dumps(docs)})
    assert status == 201, body
    assert json.loads(body)["inserted"] == 100
    status, _, body = api(app, "POST", "/api/docintel/extract", {})
    assert status == 200, body
    assert json.loads(body)["accepted"] == 100
    status, _, body = api(app, "GET", "/api/docintel/summary")
    assert status == 200, body
    summary = json.loads(body)
    assert summary["accepted_money_cents"] == 9_999_999_999_999_999_900
    assert summary["accepted_money"] == "99999999999999999.00"


def test_field_correction_form_preserves_invalid_date_only_for_retryable_validation(app, conn):
    from urllib.parse import urlencode

    load(app)
    path = "/project03/documents/DOC-INV-003/fields/due_date"

    def submit(target, value):
        data = urlencode({"action": "correct", "corrected_value": value, "actor": "demo reviewer"})
        return wsgi_call(app, "POST", target, body=data.encode(),
                         content_type="application/x-www-form-urlencoded")

    before = list(conn.iterdump())
    status, _, page = submit(path, "  10/17 & notes  ")
    assert status == 409
    assert f'action="{path}"'.encode() in page
    assert b'name="corrected_value" value="  10/17 &amp; notes  "' in page
    assert list(conn.iterdump()) == before

    status, _, page = submit("/project03/documents/DOC-INV-001/fields/vendor", "Other Co")
    assert status == 409 and b'name="corrected_value"' not in page
    assert list(conn.iterdump()) == before

    assert submit(path, "2026-10-17")[0] == 303
    status, _, payload = api(app, "GET", "/api/docintel/documents/DOC-INV-003")
    assert status == 200
    document = json.loads(payload)["document"]
    assert document["state"] == "accepted"
    assert next(f for f in document["fields"] if f["field_name"] == "due_date")["value_text"] == "2026-10-17"


@pytest.mark.parametrize("browser", [False, True])
def test_document_detail_pins_review_fields_history_and_flags(app, conn, monkeypatch, browser):
    from mavenu import docintel as service

    load(app)
    doc_id = "DOC-RCP-002"
    path = ("/project03/documents/" if browser else "/api/docintel/documents/") + doc_id
    original = service.doc_history
    committed = False

    def history_after_review(reader, requested_id):
        nonlocal committed
        if not committed:
            committed = True
            service.review_field(conn, doc_id, "payment_method", "correct", actor="wal-reviewer",
                                 corrected_value="card", now=NOW)
        return original(reader, requested_id)

    monkeypatch.setattr(service, "doc_history", history_after_review)
    status, _, before = wsgi_call(app, "GET", path)
    assert status == 200 and committed
    status, _, after = wsgi_call(app, "GET", path)
    assert status == 200
    if browser:
        assert b"flagged invalid" in before and b"flagged invalid" not in after
        assert b"<td>crypto</td>" in before and b"<td>card</td>" in after
        assert b"wal-reviewer" not in before and b"wal-reviewer" in after
    else:
        for body, state, value, has_review in (
            (before, "needs_review", "crypto", False), (after, "accepted", "card", True),
        ):
            detail = json.loads(body)
            assert detail["document"]["state"] == state
            field = next(f for f in detail["document"]["fields"] if f["field_name"] == "payment_method")
            assert field["value_text"] == value
            assert any(event["actor"] == "wal-reviewer" for event in detail["history"]) is has_review


def test_document_detail_keeps_caller_owned_review_uncommitted(app, conn):
    from mavenu import docintel as service

    load(app)
    conn.execute("BEGIN")
    service.review_field(conn, "DOC-RCP-002", "payment_method", "correct",
                         actor="caller", corrected_value="card", now=NOW)
    doc, history, flags = service.document_detail(conn, "DOC-RCP-002", include_flags=True)
    assert doc["state"] == "accepted" and not flags and history[-1]["actor"] == "caller"
    assert conn.in_transaction
    conn.rollback()
    assert service.get_document(conn, "DOC-RCP-002")["state"] == "needs_review"


@pytest.mark.parametrize("browser", [False, True])
def test_extraction_report_pins_summary_backlog_and_aging_during_review(app, conn, monkeypatch, browser):
    from mavenu import docintel as service

    load(app)
    path = "/project03/reports" if browser else "/api/docintel/summary"
    doc_id = "DOC-RCP-002"
    monkeypatch.setattr(service, "_now_or", lambda now: NOW if now is None else now)
    status, _, baseline = wsgi_call(app, "GET", path)
    assert status == 200
    original = service.exception_aging
    committed = False

    def age_after_review(reader, **kwargs):
        nonlocal committed
        if not committed:
            committed = True
            service.review_field(conn, doc_id, "payment_method", "correct", actor="wal-reviewer",
                                 corrected_value="card", now=NOW)
        return original(reader, **kwargs)

    monkeypatch.setattr(service, "exception_aging", age_after_review)
    status, _, before = wsgi_call(app, "GET", path)
    assert status == 200 and committed and before == baseline
    status, _, after = wsgi_call(app, "GET", path)
    assert status == 200 and after != before
    if browser:
        assert doc_id.encode() in before and doc_id.encode() not in after
        assert b"'needs_review': 4" in before and b"'needs_review': 3" in after
    else:
        old, new = json.loads(before), json.loads(after)
        assert new["documents_by_state"]["needs_review"] == old["documents_by_state"]["needs_review"] - 1
        assert new["exceptions_by_state"]["open"] == old["exceptions_by_state"]["open"] - 1
        assert doc_id in {row["doc_id"] for row in old["review_backlog"]}
        assert doc_id not in {row["doc_id"] for row in new["review_backlog"]}
        def aging_count(report):
            return sum(bucket["exception_count"] for bucket in report["exception_aging"].values())
        assert aging_count(new) == aging_count(old) - 1


@pytest.mark.parametrize("browser", [False, True])
def test_exception_detail_pins_selected_case_and_audit_during_review(app, conn, monkeypatch, browser):
    from mavenu import docintel as service

    load(app)
    exc_id = service.list_exceptions(conn, state="open")[0]["id"]
    prefix = "/project03/exceptions/" if browser else "/api/docintel/exceptions/"
    path = prefix + str(exc_id)
    status, _, baseline = wsgi_call(app, "GET", path)
    assert status == 200
    assert wsgi_call(app, "GET", prefix + "424242")[0] == 404
    assert wsgi_call(app, "GET", prefix + str(2**63))[0] == 404
    original = service.exception_history
    committed = False

    def history_after_transition(reader, requested_id):
        nonlocal committed
        if not committed:
            committed = True
            service.transition_exception(conn, exc_id, "investigating", actor="wal-reviewer", now=NOW)
        return original(reader, requested_id)

    monkeypatch.setattr(service, "exception_history", history_after_transition)
    status, _, before = wsgi_call(app, "GET", path)
    assert status == 200 and committed and before == baseline
    status, _, after = wsgi_call(app, "GET", path)
    assert status == 200
    if browser:
        assert b'name="to_state" value="investigating"' in before
        assert b'name="to_state" value="investigating"' not in after
        assert b'name="to_state" value="resolved"' in after
        assert b"wal-reviewer" not in before and b"wal-reviewer" in after
    else:
        old, new = json.loads(before), json.loads(after)
        assert old["exception"]["state"] == "open"
        assert new["exception"]["state"] == "investigating"
        assert new["history"][:-1] == old["history"]
        assert new["history"][-1]["actor"] == "wal-reviewer"
        assert new["history"][-1]["to_state"] == "investigating"
