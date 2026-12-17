"""API + web tests for Q07 — Multi-Location KPI Rollup Pipeline.

All data is synthetic fixture data. Uses the shared WSGI test client from
conftest (plus a query-string variant, since the conftest client drops
QUERY_STRING — same workaround as the Q06 API tests).
"""
import io
import json
from decimal import Decimal

import pytest

from tests.conftest import wsgi_call
from mavenu import kpi_defs, kpi_pipeline as kp


def wsgi_call_qs(app, method, path, query="", body=b"",
                 content_type="application/json"):
    """wsgi_call variant that sets QUERY_STRING."""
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

NORTH_MAP = {
    "job_id": "ticket_id", "completed_date": "date", "revenue": "rev_usd",
    "costs": "cost_usd", "is_callback": "callback_flag",
    "tech_days": "tech_days",
}
NORTH_CSV = (
    "ticket_id,date,rev_usd,cost_usd,callback_flag,tech_days\n"
    "T-100,2026-09-03,450.00,180.00,N,1.0\n"
    "T-101,2026-09-05,275.50,120.00,Y,0.5\n"
)
SOUTH_MAP = {
    "job_id": "Job #", "completed_date": "Service Date", "revenue": "Amount",
    "costs": "Expenses", "is_callback": "CB", "tech_days": "CrewDays",
}
SOUTH_CSV = (
    "Job #,Service Date,Amount,Expenses,CB,CrewDays\n"
    "9001,2026-09-04,300.00,90.00,no,0.5\n"
    "9002,2026-09-07,525.25,210.00,yes,1.0\n"
)
PERIOD = "2026-09"


def post_json(app, path, payload):
    return wsgi_call(app, "POST", path, json.dumps(payload).encode())


@pytest.fixture
def api_seed(app, settings):
    from mavenu.db import get_connection
    conn = get_connection(settings.db_path)
    try:
        kp.register_location(conn, "north", "North Shop", NORTH_MAP,
                             actor="tester")
        kp.register_location(conn, "south", "South Shop", SOUTH_MAP,
                             actor="tester")
        kpi_defs.seed_default_definitions(conn, actor="tester")
    finally:
        conn.close()
    return app


def test_api_register_location(app):
    status, _, body = post_json(app, "/api/kpi/locations", {
        "code": "west", "name": "West Shop",
        "schema_map": {"job_id": "id", "completed_date": "completed",
                       "revenue": "total", "costs": "parts_labor",
                       "is_callback": "return_visit", "tech_days": "days"},
        "actor": "tester"})
    assert status == 201
    assert json.loads(body)["location_id"] > 0


def test_api_register_location_rejects_bad_map(app):
    status, _, body = post_json(app, "/api/kpi/locations", {
        "code": "x", "name": "X", "schema_map": {"job_id": "id"}})
    assert status == 422
    assert "missing canonical" in json.loads(body)["error"]["message"]


def test_api_locations_list(api_seed):
    status, _, body = wsgi_call(api_seed, "GET", "/api/kpi/locations")
    assert status == 200
    codes = {l["code"] for l in json.loads(body)["locations"]}
    assert {"north", "south"} <= codes


def test_api_upload_and_compute_roundtrip(api_seed):
    status, _, body = post_json(api_seed, "/api/kpi/upload", {
        "location_code": "north", "period": PERIOD, "csv": NORTH_CSV,
        "actor": "tester"})
    assert status == 200
    stats = json.loads(body)
    assert stats["staged"] == 2 and stats["deduped"] is False
    status, _, body = post_json(api_seed, "/api/kpi/upload", {
        "location_code": "south", "period": PERIOD, "csv": SOUTH_CSV,
        "actor": "tester"})
    assert status == 200
    status, _, body = post_json(api_seed, "/api/kpi/compute",
                                {"period": PERIOD, "actor": "tester"})
    assert status == 200
    values = json.loads(body)["values"]
    # north: 450.00+275.50 = 725.50 revenue over 2 jobs
    assert Decimal(values["north"]["revenue"]) == Decimal("725.50")
    # rollup: 725.50 + 825.25 = 1550.75
    assert Decimal(values["__rollup__"]["revenue"]) == Decimal("1550.75")
    assert Decimal(values["__rollup__"]["average_ticket"]) == Decimal("387.69")


def test_api_upload_dedupes_reupload(api_seed):
    post_json(api_seed, "/api/kpi/upload",
              {"location_code": "north", "period": PERIOD, "csv": NORTH_CSV})
    status, _, body = post_json(api_seed, "/api/kpi/upload", {
        "location_code": "north", "period": PERIOD, "csv": NORTH_CSV})
    assert status == 200
    assert json.loads(body)["deduped"] is True


def test_api_upload_bad_period_rejected(api_seed):
    status, _, body = post_json(api_seed, "/api/kpi/upload", {
        "location_code": "north", "period": "Sept", "csv": NORTH_CSV})
    assert status == 422


def test_api_dashboard_and_lineage(api_seed):
    post_json(api_seed, "/api/kpi/upload",
              {"location_code": "north", "period": PERIOD, "csv": NORTH_CSV})
    post_json(api_seed, "/api/kpi/compute", {"period": PERIOD})
    status, _, body = wsgi_call_qs(api_seed, "GET", "/api/kpi/dashboard",
                                     query=f"period={PERIOD}")
    assert status == 200
    payload = json.loads(body)
    assert payload["periods"] == [PERIOD]
    rollup_ids = [v["id"] for v in payload["values"]
                  if v["location_code"] is None]
    assert len(rollup_ids) == 5
    status, _, body = wsgi_call(
        api_seed, "GET", f"/api/kpi/values/{rollup_ids[0]}/lineage")
    assert status == 200
    dd = json.loads(body)
    assert len(dd["rows"]) == 2
    assert {r["job_id"] for r in dd["rows"]} == {"T-100", "T-101"}


def test_api_lineage_404(api_seed):
    status, _, body = wsgi_call(api_seed, "GET",
                                "/api/kpi/values/999999/lineage")
    assert status == 404


def test_api_quarantine_and_alerts(api_seed):
    drifted = ("ticket_id,date,rev_usd,cost_usd,callback_flag,tech_days,extra\n"
               "T-1,2026-09-01,100.00,40.00,N,1.0,z\n")
    status, _, body = post_json(api_seed, "/api/kpi/upload", {
        "location_code": "north", "period": PERIOD, "csv": drifted})
    assert status == 200
    assert json.loads(body)["alerts"] == 1
    status, _, body = wsgi_call_qs(api_seed, "GET", "/api/kpi/quarantine",
                                     query=f"period={PERIOD}")
    assert status == 200
    rows = json.loads(body)["quarantine"]
    assert any(r["reason"] == "unknown_column:extra" for r in rows)
    status, _, body = wsgi_call(api_seed, "GET", "/api/kpi/alerts")
    assert status == 200
    alerts = json.loads(body)["alerts"]
    assert len(alerts) == 1 and alerts[0]["alert_type"] == "schema_drift"


def test_api_definitions_and_restate(api_seed):
    post_json(api_seed, "/api/kpi/upload",
              {"location_code": "north", "period": PERIOD, "csv": NORTH_CSV})
    post_json(api_seed, "/api/kpi/compute", {"period": PERIOD})
    status, _, body = wsgi_call(api_seed, "GET", "/api/kpi/definitions")
    assert status == 200
    assert len(json.loads(body)["definitions"]) == 5
    status, _, body = post_json(api_seed, "/api/kpi/definitions", {
        "name": "gross_margin", "new_version": "v2",
        "formula": kpi_defs.V2_GROSS_MARGIN_DOC[0],
        "includes": kpi_defs.V2_GROSS_MARGIN_DOC[1],
        "excludes": kpi_defs.V2_GROSS_MARGIN_DOC[2],
        "actor": "tester"})
    assert status == 201
    status, _, body = post_json(api_seed, "/api/kpi/restate", {
        "period": PERIOD, "reason": "test restatement", "actor": "tester"})
    assert status == 200
    result = json.loads(body)
    assert result["restatements"] == 3  # north + south + rollup gross_margin
    # v2 margin for north: (725.50 - 300.00 - 50.00*1) / 725.50
    expected = ((Decimal("375.50")) / Decimal("725.50")).quantize(
        Decimal("0.000001"))
    assert Decimal(result["recomputed"]["north"]["gross_margin"]) == expected


def test_api_restate_requires_reason(api_seed):
    status, _, body = post_json(api_seed, "/api/kpi/restate",
                                {"period": PERIOD, "reason": ""})
    assert status == 422


def test_web_pages_render(api_seed):
    for path in ("/project_q07", "/project_q07/locations",
                 "/project_q07/quarantine", "/project_q07/kpi",
                 "/project_q07/restatements"):
        status, headers, body = wsgi_call(api_seed, "GET", path)
        assert status == 200, path
        assert b"SYNTHETIC DEMO DATA" in body, path


def test_web_kpi_detail_renders(api_seed):
    post_json(api_seed, "/api/kpi/upload",
              {"location_code": "north", "period": PERIOD, "csv": NORTH_CSV})
    post_json(api_seed, "/api/kpi/compute", {"period": PERIOD})
    _, _, body = wsgi_call_qs(api_seed, "GET", "/api/kpi/dashboard",
                                query=f"period={PERIOD}")
    value_id = json.loads(body)["values"][0]["id"]
    status, _, page = wsgi_call(api_seed, "GET", f"/project_q07/kpi/{value_id}")
    assert status == 200
    assert b"drill-down lineage" in page


def test_web_upload_form_roundtrip(api_seed):
    form = ("location_code=north&period=2026-09&csv="
            "ticket_id%2Cdate%2Crev_usd%2Ccost_usd%2Ccallback_flag%2Ctech_days"
            "%0AT-1%2C2026-09-01%2C100.00%2C40.00%2CN%2C1.0")
    status, _, body = wsgi_call(api_seed, "POST", "/project_q07/upload",
                                form.encode(),
                                content_type="application/x-www-form-urlencoded")
    assert status == 200
    assert b"Staged 1" in body


def test_web_compute_form_redirects(api_seed):
    post_json(api_seed, "/api/kpi/upload",
              {"location_code": "north", "period": PERIOD, "csv": NORTH_CSV})
    status, headers, _ = wsgi_call(
        api_seed, "POST", "/project_q07/compute", b"period=2026-09",
        content_type="application/x-www-form-urlencoded")
    assert status == 303
    assert headers["Location"] == "/project_q07/kpi?period=2026-09"


@pytest.mark.parametrize("period", ["2026-00", "2026-13", "2026-9", "0000-01", "２０２６-09"])
def test_invalid_reporting_period_does_not_write_kpi_state(api_seed, period):
    conn = api_seed._conn()
    try:
        before = list(conn.iterdump())
        for endpoint, payload in [
            ("upload", {"location_code": "north", "csv": NORTH_CSV}),
            ("compute", {}),
            ("restate", {"reason": "fixture recomputation"}),
        ]:
            status, _, body = post_json(api_seed, f"/api/kpi/{endpoint}", {
                **payload, "period": period,
            })
            assert status == 422, (endpoint, body)
            assert "YYYY-MM" in json.loads(body)["error"]["message"]
        assert list(conn.iterdump()) == before
    finally:
        conn.close()


@pytest.mark.parametrize("extra_header,extra_value", [
    ("rev_usd", "1.00"), ("unused,unused", "old,new"),
])
def test_duplicate_header_is_rejected_without_writing(
    api_seed, extra_header, extra_value,
):
    csv_text = (
        f"ticket_id,date,rev_usd,cost_usd,callback_flag,tech_days,{extra_header}\n"
        f"T-100,2026-09-03,450.00,180.00,N,1.0,{extra_value}\n"
    )
    conn = api_seed._conn()
    try:
        before = list(conn.iterdump())
        status, _, body = post_json(api_seed, "/api/kpi/upload", {
            "location_code": "north", "period": PERIOD, "csv": csv_text,
        })
        assert status == 422, body
        assert "duplicate" in json.loads(body)["error"]["message"].lower()
        assert list(conn.iterdump()) == before
    finally:
        conn.close()


@pytest.mark.parametrize("csv_text", [
    'ticket_id,date,rev_usd,cost_usd,callback_flag,tech_days\n'
    'T-100,2026-09-03,450.00,180.00,N,"1.0',
    '"ticket_id,date,rev_usd,cost_usd,callback_flag,tech_days',
])
def test_unterminated_csv_quote_is_rejected_without_writing(api_seed, csv_text):
    conn = api_seed._conn()
    try:
        before = list(conn.iterdump())
        status, _, body = post_json(api_seed, "/api/kpi/upload", {
            "location_code": "north", "period": PERIOD, "csv": csv_text,
        })
        assert status == 422, body
        assert "csv" in json.loads(body)["error"]["message"].lower()
        assert list(conn.iterdump()) == before
    finally:
        conn.close()

def test_valid_quoted_csv_preserves_delimiters_and_multiline_cells(api_seed):
    csv_text = ('ticket_id,date,rev_usd,cost_usd,callback_flag,tech_days,note\r\n'
                '"JOB, 1",2026-09-03,"1,450.00",180.00,N,1.0,"line 1\r\nline 2"\r\n')
    status, _, body = post_json(api_seed, "/api/kpi/upload", {
        "location_code": "north", "period": PERIOD, "csv": csv_text,
    })
    assert status == 200, body
    stats = json.loads(body)
    assert (stats["staged"], stats["quarantined"], stats["alerts"]) == (1, 0, 1)
    conn = api_seed._conn()
    try:
        job = conn.execute("SELECT job_id, revenue FROM kpi_staging").fetchone()
        assert tuple(job) == ("JOB, 1", "1450.00")
        entry, = kp.list_quarantine(conn, period=PERIOD)
        assert json.loads(entry["raw_json"])["sample_values"] == ["line 1\r\nline 2"]
    finally:
        conn.close()


@pytest.mark.parametrize("browser_form", [False, True])
def test_compute_refresh_rolls_back_location_values_when_rollup_fails(
    api_seed, monkeypatch, browser_form,
):
    status, _, _ = post_json(api_seed, "/api/kpi/upload", {
        "location_code": "north", "period": PERIOD, "csv": NORTH_CSV,
    })
    assert status == 200
    conn = api_seed._conn()
    record_event = kp._record_event

    def request_refresh():
        if browser_form:
            return wsgi_call(
                api_seed, "POST", "/project_q07/compute",
                body=f"period={PERIOD}".encode(),
                content_type="application/x-www-form-urlencoded",
            )
        return post_json(api_seed, "/api/kpi/compute", {"period": PERIOD})

    def fail_rollup(connection, entity_type, entity_id, event_type, actor, detail, clock):
        if event_type == "kpi_value.computed" and detail["location_id"] is None:
            raise ValueError("synthetic rollup audit failure")
        return record_event(connection, entity_type, entity_id, event_type, actor, detail, clock)

    try:
        before = list(conn.iterdump())
        with monkeypatch.context() as patch:
            patch.setattr(kp, "_record_event", fail_rollup)
            status, _, body = request_refresh()
        assert status == 422, body
        assert list(conn.iterdump()) == before
        status, _, body = request_refresh()
        assert status == (303 if browser_form else 200), body
        rows = kp.dashboard_values(conn, PERIOD)
        revenue = {
            row["location_code"]: row["value"]
            for row in rows if row["kpi_name"] == "revenue"
        }
        assert revenue == {"north": "725.50", "south": "0.00", None: "725.50"}
    finally:
        conn.close()


@pytest.mark.parametrize("invalid", [
    {"code": {"bad": "code"}},
    {"schema_map": dict(NORTH_MAP, revenue=12)},
    {"schema_version": False},
])
def test_location_registration_reports_invalid_config(app, invalid):
    args = dict(code="north", name="North Shop", schema_map=NORTH_MAP)
    args.update(invalid)
    status, _, body = post_json(app, "/api/kpi/locations", args)
    assert status == 422, body


def test_location_registration_version_conflict_returns_error_without_rename(app):
    initial = dict(code="north", name="North Shop", schema_map=NORTH_MAP)
    assert post_json(app, "/api/kpi/locations", initial)[0] == 201
    conflict = dict(initial, name="Unexpected Rename", schema_map=dict(NORTH_MAP, revenue="new_revenue"))
    status, _, body = post_json(app, "/api/kpi/locations", conflict)
    assert status == 422 and b"use a new version" in body
    _, _, body = wsgi_call(app, "GET", "/api/kpi/locations")
    north, = json.loads(body)["locations"]
    assert north["name"] == "North Shop"


@pytest.mark.parametrize("path", ["/project_q07", "/project_q07/kpi", "/api/kpi/dashboard"])
def test_dashboard_period_options_and_scores_share_snapshot(api_seed, conn, monkeypatch, path):
    kp.ingest_csv(conn, "north", PERIOD, NORTH_CSV, actor="fixture")
    kp.compute_period_kpis(conn, PERIOD, actor="fixture")
    next_period = "2026-10"
    csv_text = (
        "ticket_id,date,rev_usd,cost_usd,callback_flag,tech_days\n"
        "T-OCT,2026-10-28,111.00,20.00,0,1\n"
    )
    original = kp.dashboard_values
    added = False

    def values_after_new_month(reader, period):
        nonlocal added
        if not added:
            added = True
            assert kp.ingest_csv(conn, "north", next_period, csv_text, actor="fixture")["staged"] == 1
            kp.compute_period_kpis(conn, next_period, actor="fixture")
        return original(reader, period)

    monkeypatch.setattr(kp, "dashboard_values", values_after_new_month)
    status, _, before = wsgi_call_qs(api_seed, "GET", path, query=f"period={next_period}")
    assert status == 200 and added
    status, _, after = wsgi_call_qs(api_seed, "GET", path, query=f"period={next_period}")
    assert status == 200
    status, _, default = wsgi_call_qs(api_seed, "GET", path)
    assert status == 200
    if path.startswith("/api"):
        assert json.loads(before) == {"periods": [PERIOD], "values": []}
        result = json.loads(after)
        assert result["periods"] == [next_period, PERIOD]
        assert result["values"] and {v["period"] for v in result["values"]} == {next_period}
        assert json.loads(default) == {"periods": [next_period, PERIOD], "values": []}
    else:
        assert b'<option value="2026-10"' not in before and b">111.00</td>" not in before
        assert b'<option value="2026-10" selected>' in after and b">111.00</td>" in after
        assert b'<option value="2026-10" selected>' in default and b">111.00</td>" in default
        _, _, explicit_old = wsgi_call_qs(api_seed, "GET", path, query=f"period={PERIOD}")
        assert b'<option value="2026-09" selected>' in explicit_old and b">111.00</td>" not in explicit_old
