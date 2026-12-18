"""Project Q06 — API + page tests (WSGI, stdlib only). All data synthetic."""
import io
import json

from tests.conftest import wsgi_call
from tests.test_entity_resolution import A_ROWS, B_ROWS, make_csv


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
    """Upload two sources and run the pipeline through the API."""
    status, _, body = api(app, "POST", "/api/entity-resolution/sources/upload",
                          {"label": "sheet-a", "source_kind": "spreadsheet",
                           "csv": make_csv(A_ROWS[:4]), "actor": "api-test"})
    assert status == 201, body
    status, _, body = api(app, "POST", "/api/entity-resolution/sources/upload",
                          {"label": "form-b", "source_kind": "form",
                           "csv": make_csv(B_ROWS[:4]), "actor": "api-test"})
    assert status == 201, body
    status, _, body = api(app, "POST", "/api/entity-resolution/run",
                          {"actor": "api-test"})
    assert status == 200, body
    return json.loads(body)


def test_api_upload_and_run(app):
    stats = load(app)
    assert stats["pairs_total"] == 4
    assert stats["band_match"] == 4
    assert stats["proposals_created"] == 4
    assert stats["reduction_ratio"] > 0.8


def test_api_upload_rejects_bad_kind(app):
    status, _, body = api(app, "POST", "/api/entity-resolution/sources/upload",
                          {"label": "x", "source_kind": "nope", "csv": make_csv(A_ROWS[:1])})
    assert status == 409
    assert "source_kind" in body.decode()


def test_api_upload_rejects_missing_columns(app):
    status, _, body = api(app, "POST", "/api/entity-resolution/sources/upload",
                          {"label": "x", "source_kind": "spreadsheet", "csv": "name,phone\nA,1\n"})
    assert status == 409
    assert "missing required columns" in body.decode()


def test_api_stats(app):
    load(app)
    status, _, body = api(app, "GET", "/api/entity-resolution/stats")
    assert status == 200
    snap = json.loads(body)
    assert snap["sources"] == 2
    assert snap["active_contacts"] == 8
    assert snap["bands"] == {"match": 4, "review": 0, "no_match": 0}


def test_api_pairs_filter_band(app):
    load(app)
    status, _, body = api(app, "GET", "/api/entity-resolution/pairs", query="band=match")
    assert status == 200
    pairs = json.loads(body)["pairs"]
    assert len(pairs) == 4
    assert all(p["band"] == "match" for p in pairs)
    status, _, body = api(app, "GET", "/api/entity-resolution/pairs", query="band=bogus")
    assert status == 409


def test_api_pair_detail(app):
    load(app)
    status, _, body = api(app, "GET", "/api/entity-resolution/pairs", query="band=match")
    pair_id = json.loads(body)["pairs"][0]["id"]
    status, _, body = api(app, "GET", f"/api/entity-resolution/pairs/{pair_id}")
    assert status == 200
    detail = json.loads(body)
    assert detail["contact_a"]["id"] != detail["contact_b"]["id"]
    assert "components" in json.loads(detail["score_detail_json"])


def test_api_pair_not_found(app):
    load(app)
    status, _, _ = api(app, "GET", "/api/entity-resolution/pairs/99999")
    assert status == 409


def test_api_full_human_merge_loop(app):
    """propose (not needed — auto) -> confirm -> audit -> reverse, all via API."""
    load(app)
    status, _, body = api(app, "GET", "/api/entity-resolution/proposals",
                           query="state=proposed")
    assert status == 200
    proposals = json.loads(body)["proposals"]
    assert len(proposals) == 4
    pid = proposals[0]["id"]

    # system actor is rejected: the human stays in the loop
    status, _, body = api(app, "POST", f"/api/entity-resolution/proposals/{pid}/confirm",
                          {"actor": "system"})
    assert status == 409
    assert "human actor" in body.decode()

    # human confirms
    status, _, body = api(app, "POST", f"/api/entity-resolution/proposals/{pid}/confirm",
                          {"actor": "api-reviewer", "note": "verified by hand"})
    assert status == 200, body
    result = json.loads(body)
    assert result["state"] == "confirmed"
    assert result["audit_id"] > 0

    # audit view shows before/after
    status, _, body = api(app, "GET", f"/api/entity-resolution/proposals/{pid}/audit")
    assert status == 200
    audit = json.loads(body)
    assert audit["merged_by"] == "api-reviewer"
    assert audit["reversed_at"] is None
    assert len(audit["field_provenance"]) == 5

    # proposal detail carries the field plan + audit summary
    status, _, body = api(app, "GET", f"/api/entity-resolution/proposals/{pid}")
    assert status == 200
    assert json.loads(body)["state"] == "confirmed"

    # human reverses
    status, _, body = api(app, "POST", f"/api/entity-resolution/proposals/{pid}/reverse",
                          {"actor": "api-reviewer"})
    assert status == 200
    assert json.loads(body)["state"] == "reversed"
    status, _, body = api(app, "GET", f"/api/entity-resolution/proposals/{pid}/audit")
    assert json.loads(body)["reversed_by"] == "api-reviewer"


def test_api_reject_proposal(app):
    load(app)
    status, _, body = api(app, "GET", "/api/entity-resolution/proposals",
                           query="state=proposed")
    pid = json.loads(body)["proposals"][0]["id"]
    status, _, body = api(app, "POST", f"/api/entity-resolution/proposals/{pid}/reject",
                          {"actor": "api-reviewer", "note": "different people"})
    assert status == 200
    assert json.loads(body)["state"] == "rejected"


def test_api_propose_review_pair(app):
    """Human proposes a merge for a review-band pair through the API."""
    # twins fixture -> review band, no automatic proposal
    from tests.test_entity_resolution import A_ROWS as AR, B_ROWS as BR
    twins_a = [r for r in AR if r[0] == "Emma Carter"]
    twins_b = [r for r in BR if r[0] == "Emily Carter"]
    status, _, _ = api(app, "POST", "/api/entity-resolution/sources/upload",
                       {"label": "t1", "source_kind": "spreadsheet",
                        "csv": make_csv(twins_a), "actor": "api-test"})
    assert status == 201
    status, _, _ = api(app, "POST", "/api/entity-resolution/sources/upload",
                       {"label": "t2", "source_kind": "form",
                        "csv": make_csv(twins_b), "actor": "api-test"})
    assert status == 201
    status, _, _ = api(app, "POST", "/api/entity-resolution/run", {"actor": "api-test"})
    assert status == 200
    status, _, body = api(app, "GET", "/api/entity-resolution/pairs", query="band=review")
    pairs = json.loads(body)["pairs"]
    assert len(pairs) == 1
    pair_id = pairs[0]["id"]

    status, _, body = api(app, "POST", "/api/entity-resolution/proposals",
                          {"pair_id": pair_id, "actor": "api-reviewer",
                           "note": "owner confirmed same person"})
    assert status == 201, body
    pid = json.loads(body)["proposal_id"]
    status, _, body = api(app, "POST", f"/api/entity-resolution/proposals/{pid}/confirm",
                          {"actor": "api-reviewer"})
    assert status == 200


def test_api_propose_no_match_pair_rejected(app):
    load(app)
    # all pairs here are match-band; proposing again hits the duplicate guard
    status, _, body = api(app, "GET", "/api/entity-resolution/pairs", query="band=match")
    pair_id = json.loads(body)["pairs"][0]["id"]
    status, _, body = api(app, "POST", "/api/entity-resolution/proposals",
                          {"pair_id": pair_id, "actor": "api-reviewer"})
    assert status == 409
    assert "already has proposal" in body.decode()


def test_pages_render(app):
    load(app)
    for path in ("/project_q06", "/project_q06/pairs",
                 "/project_q06/pairs?band=match", "/project_q06/merges",
                 "/project_q06/merges?state=proposed"):
        base, _, qs = path.partition("?")
        status, headers, body = wsgi_call_qs(app, "GET", base, query=qs)
        assert status == 200, path
        assert b"SYNTHETIC DEMO DATA" in body
    # pair + proposal detail pages
    status, _, body = api(app, "GET", "/api/entity-resolution/pairs", query="band=match")
    pair_id = json.loads(body)["pairs"][0]["id"]
    status, _, body = wsgi_call_qs(app, "GET", f"/project_q06/pairs/{pair_id}")
    assert status == 200
    status, _, body = api(app, "GET", "/api/entity-resolution/proposals",
                           query="state=proposed")
    pid = json.loads(body)["proposals"][0]["id"]
    status, _, body = wsgi_call_qs(app, "GET", f"/project_q06/merges/{pid}")
    assert status == 200
    assert b"Human decision required" in body


def test_merge_form_reports_rejected_and_stale_actions_without_changing_the_decision(app):
    from urllib.parse import urlencode

    load(app)
    _, _, body = api(app, "GET", "/api/entity-resolution/proposals", query="state=proposed")
    pid = json.loads(body)["proposals"][0]["id"]
    page = f"/project_q06/merges/{pid}"
    endpoint = f"/api/entity-resolution/proposals/{pid}"

    def submit(**fields):
        return wsgi_call_qs(app, "POST", page, body=urlencode(fields).encode(),
                            content_type="application/x-www-form-urlencoded")

    before = api(app, "GET", endpoint)[2]
    status, _, body = submit(actor="Reviewer A")
    assert status == 422 and b"Choose confirm, reject, or reverse." in body
    assert api(app, "GET", endpoint)[2] == before
    status, headers, _ = submit(action="confirm", actor="Reviewer A")
    assert status == 303 and headers["Location"] == page
    after = api(app, "GET", endpoint)[2]
    status, _, body = submit(action="reject", actor="Reviewer B")
    assert status == 409 and b"confirmed" in body
    assert api(app, "GET", endpoint)[2] == after


def test_rebuilt_plan_requires_a_fresh_decision_from_the_browser_or_api(app):
    import re
    from urllib.parse import urlencode

    root = "/api/entity-resolution"
    rows = [
        ("Fixture Person", "7015550139", "fixture@example.com", address, "58102")
        for address in ("10 Fixture Ave", "10 Fixture Avenue Suite 21", "10 Fixture Ave")
    ]
    assert api(app, "POST", root + "/sources/upload",
               {"label": "overlap", "source_kind": "spreadsheet", "csv": make_csv(rows)})[0] == 201
    assert api(app, "POST", root + "/run", {"actor": "reviewer"})[0] == 200
    proposals = json.loads(api(app, "GET", root + "/proposals", query="state=proposed")[2])["proposals"]
    first, second = (next(row["id"] for row in proposals
                          if row["winner_id"] == 1 and row["loser_id"] == other) for other in (2, 3))
    endpoint = f"{root}/proposals/{second}"
    page = f"/project_q06/merges/{second}"

    def get():
        return json.loads(api(app, "GET", endpoint)[2])

    def submit(action, revision, actor="Reviewer"):
        return wsgi_call_qs(app, "POST", page,
                            body=urlencode({"action": action, "plan_revision": revision,
                                            "actor": actor}).encode(),
                            content_type="application/x-www-form-urlencoded")

    old = get()["plan_revision"]
    assert old == 0
    assert submit("refresh", old)[0] == 409
    assert api(app, "POST", f"{root}/proposals/{first}/confirm", {"actor": "Alice"})[0] == 200
    before = get()
    assert submit("refresh", old, actor="system")[0] == 409
    assert submit("refresh", old)[0] == 303
    current = get()
    assert current["state"] == "proposed" and current["audit"] == []
    assert (current["winner"], current["loser"]) == (before["winner"], before["loser"])
    status, _, visible = wsgi_call_qs(app, "GET", page)
    assert status == 200 and b"merge.plan_refreshed" in visible
    revision = int(re.search(rb'name="plan_revision" value="([0-9]+)"', visible)[1])
    assert revision == current["plan_revision"] > old
    assert submit("refresh", old)[0] == 409
    for action in ("confirm", "reject"):
        assert submit(action, old)[0] == 409
        assert api(app, "POST", endpoint + "/" + action, {"actor": "Reviewer"})[0] == 409
    assert get() == current
    assert submit("confirm", revision)[0] == 303
    final = get()
    assert final["state"] == "confirmed" and len(final["audit"]) == 1
    assert final["winner"]["raw_address"] == "10 Fixture Avenue Suite 21"

    _, _, audit_body = api(app, "GET", endpoint + "/audit")
    audit = json.loads(audit_body)
    assert audit["winner_pre_image"] == before["winner"]
    assert audit["loser_pre_image"] == before["loser"]
    source = next(row for row in audit["field_provenance"] if row["field"] == "address")
    assert source["from_contact_id"] == before["winner"]["id"]
    assert source["value"] == "10 Fixture Avenue Suite 21"
    _, _, page_after = wsgi_call_qs(app, "GET", page)
    assert b"Rebuilt fields: address" in page_after
    assert f"Reviewed plan revision #{revision}".encode() in page_after
    assert submit("reverse", revision)[0] == 303
    reversed_ = get()
    assert reversed_["state"] == "reversed"
    assert (reversed_["winner"], reversed_["loser"]) == (before["winner"], before["loser"])
    assert reversed_["audit"][0]["id"] == audit["audit_id"]
    assert reversed_["audit"][0]["reversed_by"] == "Reviewer"
    _, _, older = api(app, "GET", f"{root}/proposals/{first}")
    assert json.loads(older)["state"] == "confirmed"


def test_api_rejects_malformed_contact_csv_without_echoing_contents(app):
    endpoint = "/api/entity-resolution/sources/upload"
    data = {"label": "truncated-fixture", "csv": make_csv(A_ROWS[:1]) + 'Fixture,,,,,"private-fixture\n'}
    status, _, body = api(app, "POST", endpoint, data)
    assert status == 409
    assert b"CSV is malformed; no contacts imported" in body
    assert b"private-fixture" not in body
    status, _, body = api(app, "POST", endpoint, {**data, "csv": make_csv(A_ROWS[:1])})
    assert status == 201
    assert json.loads(body)["inserted"] == 1


def test_api_reports_wrong_width_rows_and_keeps_correct_rows(app):
    endpoint = "/api/entity-resolution/sources/upload"
    text = "name,phone,email,address,zip,notes\nFixture Extra,,,,,,discard-fixture\nFixture OK,,,,,\n"
    status, _, body = api(app, "POST", endpoint, {"label": "width-fixture", "csv": text})
    assert status == 201 and b"discard-fixture" not in body
    result = json.loads(body)
    assert result["inserted"] == 1
    assert result["errors"] == [{"row": 1, "error": "row has more cells than the header"}]


def test_contact_upload_form_identifies_rows_to_fix_and_retries_by_original_position(app):
    from urllib.parse import urlencode

    heading = "name,phone,email,address,zip,notes\n"
    original = heading + "Fixture First,,,,,\nFixture Second,,,,\nFixture Third,,,,,\n"

    def submit(text):
        payload = urlencode({"label": "fixture-correction", "csv": text}).encode()
        return wsgi_call_qs(app, "POST", "/project_q06/upload", body=payload,
                            content_type="application/x-www-form-urlencoded")

    status, _, page = submit(original)
    assert status == 200 and b"2 inserted" in page
    assert b"Data row 2: row has fewer cells than the header" in page
    assert b"same source label and row order" in page
    assert b"Fixture Second" not in page

    corrected = original.replace("Fixture Second,,,,\n", "Fixture Second,,,,,\n")
    assert submit(corrected)[0] == 303
    assert submit(corrected)[0] == 303
    conn = app._conn()
    try:
        rows = conn.execute("SELECT source_row, raw_name FROM er_contacts ORDER BY source_row")
        assert [tuple(row) for row in rows] == [
            (1, "Fixture First"), (2, "Fixture Second"), (3, "Fixture Third"),
        ]
    finally:
        conn.close()


def test_contact_upload_form_bounds_the_displayed_row_errors(app):
    from urllib.parse import urlencode

    text = "name,phone,email,address,zip,notes\n" + ("Fixture Short,,,,\n" * 12)
    payload = urlencode({"label": "fixture-overflow", "csv": text}).encode()
    status, _, page = wsgi_call_qs(app, "POST", "/project_q06/upload", body=payload,
                                  content_type="application/x-www-form-urlencoded")
    assert status == 200
    assert page.count(b"row has fewer cells than the header") == 10
    assert b"2 additional row(s) not shown" in page


def test_contact_upload_rejects_reusing_a_label_for_another_source_kind(app):
    endpoint = "/api/entity-resolution/sources/upload"
    old = {"label": "import-fixture", "source_kind": "spreadsheet", "csv": make_csv(A_ROWS[:1])}
    assert api(app, "POST", endpoint, old)[0] == 201
    other = {**old, "source_kind": "form", "csv": make_csv(A_ROWS[:2])}
    status, _, body = api(app, "POST", endpoint, other)
    assert status == 409 and b"select its original kind" in body.lower()
    status, _, body = api(app, "POST", endpoint, {**other, "label": "different-import"})
    assert status == 201
    assert json.loads(body)["inserted"] == 2


def test_contact_pair_page_labels_current_preview_and_recorded_score_separately(app):
    load(app)
    _, _, body = api(app, "GET", "/api/entity-resolution/pairs", query="band=match")
    pair = json.loads(body)["pairs"][0]
    status, _, page = wsgi_call_qs(app, "GET", f"/project_q06/pairs/{pair['id']}")
    assert status == 200
    assert b"Recorded score" in page
    assert b"Current demo score preview" in page
    assert b"it does not change the recorded score or any merge decision" in page


def test_contact_review_queues_label_recorded_score_and_link_to_the_preview(app):
    load(app)
    for path in ("/project_q06/pairs", "/project_q06/merges"):
        status, _, body = wsgi_call_qs(app, "GET", path)
        assert status == 200
        assert b"<th>Recorded score</th>" in body
        assert b"<th>Recorded band</th>" in body
    _, _, body = api(app, "GET", "/api/entity-resolution/proposals", query="state=proposed")
    p = json.loads(body)["proposals"][0]
    status, _, body = wsgi_call_qs(app, "GET", f"/project_q06/merges/{p['id']}")
    assert status == 200 and b"Recorded pair score" in body
    assert f'href="/project_q06/pairs/{p["pair_id"]}"'.encode() in body
    assert b"preview does not change this proposal" in body
