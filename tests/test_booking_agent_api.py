"""Q04 — Conversational Booking Agent: web/API tests (WSGI, stdlib only)."""
import json

from tests.conftest import wsgi_call

HAPPY = ["i need hvac", "58102", "tuesday morning", "Dana Rivera",
         "7015550142", "yes"]


def _post(app, path, payload):
    body = json.dumps(payload).encode()
    return wsgi_call(app, "POST", path, body=body)


def _get(app, path):
    return wsgi_call(app, "GET", path)


def _start(app):
    status, _, body = _post(app, "/api/booking-agent/conversations", {})
    assert status == 201, body
    return json.loads(body)


def test_api_start_conversation_identifies_as_automated(app):
    data = _start(app)
    assert data["public_id"].startswith("CONV-")
    assert data["state"] == "service"
    assert "automated" in data["agent_message"].lower()
    assert data["handoff"] is False


def test_api_full_chat_to_booking(app):
    data = _start(app)
    pid = data["public_id"]
    for msg in HAPPY:
        status, _, body = _post(
            app, f"/api/booking-agent/conversations/{pid}/turns", {"text": msg})
        assert status == 200, body
        data = json.loads(body)
    assert data["state"] == "booked"
    assert data["agent_message"].startswith("You're booked!")


def test_api_turn_validation_errors(app):
    data = _start(app)
    pid = data["public_id"]
    status, _, _ = _post(
        app, f"/api/booking-agent/conversations/{pid}/turns", {"text": "   "})
    assert status == 422
    status, _, _ = _post(
        app, "/api/booking-agent/conversations/CONV-999999/turns", {"text": "hi"})
    assert status == 404


def test_api_turn_on_terminal_conversation_conflicts(app):
    data = _start(app)
    pid = data["public_id"]
    for msg in HAPPY:
        status, _, body = _post(
            app, f"/api/booking-agent/conversations/{pid}/turns", {"text": msg})
        assert status == 200
    booked = json.loads(body)
    assert booked["state"] == "booked"
    status, _, transcript = _get(app, f"/api/booking-agent/conversations/{pid}")
    assert status == 200
    ref = json.loads(transcript)["booking_ref"]
    assert ref and f"confirmation reference is {ref}." in booked["agent_message"]
    assert "This conversation is closed." in booked["agent_message"]
    assert "reply here" not in booked["agent_message"].lower()
    status, _, body = _post(
        app, f"/api/booking-agent/conversations/{pid}/turns", {"text": "hello?"})
    assert status == 409


def test_api_get_transcript(app):
    data = _start(app)
    pid = data["public_id"]
    _post(app, f"/api/booking-agent/conversations/{pid}/turns", {"text": "hvac"})
    status, _, body = _get(app, f"/api/booking-agent/conversations/{pid}")
    assert status == 200
    convo = json.loads(body)
    assert convo["public_id"] == pid
    assert convo["slots"]["service"] == "hvac"
    assert [t["turn"] for t in convo["turns"]] == [0, 1, 2]
    status, _, _ = _get(app, "/api/booking-agent/conversations/CONV-999999")
    assert status == 404


def test_api_handoffs_queue_and_status(app):
    data = _start(app)
    _post(app, f"/api/booking-agent/conversations/{data['public_id']}/turns",
          {"text": "gibberish xyz"})
    status, _, body = _get(app, "/api/booking-agent/handoffs")
    assert status == 200
    queue = json.loads(body)["handoffs"]
    assert len(queue) == 1
    hid = queue[0]["id"]
    assert queue[0]["reason"] == "low_confidence"
    assert isinstance(queue[0]["transcript"], list)
    status, _, body = _post(app, f"/api/booking-agent/handoffs/{hid}",
                            {"status": "claimed"})
    assert status == 200
    assert json.loads(body)["status"] == "claimed"
    status, _, _ = _post(app, f"/api/booking-agent/handoffs/{hid}",
                         {"status": "bogus"})
    assert status == 422
    status, _, _ = _post(app, "/api/booking-agent/handoffs/999999",
                         {"status": "claimed"})
    assert status == 404


def test_api_bookings_list(app):
    status, _, body = _get(app, "/api/booking-agent/bookings")
    assert status == 200
    assert json.loads(body)["bookings"] == []
    data = _start(app)
    for msg in HAPPY:
        _post(app, f"/api/booking-agent/conversations/{data['public_id']}/turns",
              {"text": msg})
    status, _, body = _get(app, "/api/booking-agent/bookings")
    bookings = json.loads(body)["bookings"]
    assert len(bookings) == 1
    assert bookings[0]["booking_ref"].startswith("QB-")
    assert bookings[0]["adapter_name"] == "demo-booking-q04"


def test_pages_render(app):
    for path, marker in [
        ("/project_q04", "Conversational Booking Agent"),
        ("/project_q04/handoffs", "handoff queue"),
        ("/project_q04/bookings", "Adapter-confirmed bookings"),
        ("/", "Q04 — Conversational Booking Agent"),
    ]:
        status, headers, body = _get(app, path)
        assert status == 200, path
        assert marker in body.decode("utf-8"), path
    # synthetic-data banner present on the chat page
    _, _, body = _get(app, "/project_q04")
    assert "SYNTHETIC DEMO DATA" in body.decode("utf-8")
    # nav links present
    assert "/project_q04/handoffs" in body.decode("utf-8")
    assert b'id="chatrecovery" hidden' in body
    assert b'href="/project_q04/bookings">Demo bookings</a>' in body


def test_booking_operator_table_displays_adapter_labels_as_literal_text(app):
    ref = 'N & S <July> "42"'
    adapter_name = "North & South <Desk>"
    display = 'Tuesday 10:00 AM & "North" <Local>'

    class FixtureAdapter:
        name = adapter_name

        def get_availability(self, window_hint):
            return [{"slot_id": "synthetic-slot", "when": display}]

        def create_booking(self, payload):
            return ref

    app.q04_booking_adapter = FixtureAdapter()
    pid = _start(app)["public_id"]
    for msg in HAPPY:
        status, _, body = _post(app, f"/api/booking-agent/conversations/{pid}/turns", {"text": msg})
        assert status == 200, body
    assert json.loads(body)["state"] == "booked"
    status, _, body = _get(app, "/project_q04/bookings")
    assert status == 200
    assert b'N &amp; S &lt;July&gt; &quot;42&quot;' in body
    assert b'North &amp; South &lt;Desk&gt;' in body
    assert b'Tuesday 10:00 AM &amp; &quot;North&quot; &lt;Local&gt;' in body
    status, _, body = _get(app, "/api/booking-agent/bookings")
    booking = json.loads(body)["bookings"][0]
    assert status == 200
    assert (booking["booking_ref"], booking["adapter_name"], booking["slot_when"]) == (
        ref, adapter_name, display,
    )


def test_booking_turn_above_limit_leaves_session_unchanged(app):
    from mavenu.booking_agent import MAX_CALLER_TURN_LENGTH

    pid = _start(app)["public_id"]
    detail_path = f"/api/booking-agent/conversations/{pid}"
    before = _get(app, detail_path)
    base = "hvac service requested " + ("fixture note " * MAX_CALLER_TURN_LENGTH)
    status, _, body = _post(
        app, detail_path + "/turns", {"text": base[:MAX_CALLER_TURN_LENGTH + 1]},
    )
    assert status == 422 and b"2000 characters" in body
    assert _get(app, detail_path) == before
    status, _, _ = _post(app, detail_path + "/turns", {"text": base[:MAX_CALLER_TURN_LENGTH]})
    assert status == 200


def test_browser_chat_serializes_turns_and_stops_on_unknown_outcome(app):
    import re
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is needed to execute the emitted demo script")
    status, _, page = _get(app, "/project_q04")
    assert status == 200
    if isinstance(page, bytes):
        page = page.decode()
    scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
    script = next(script for script in scripts if "async function sendTurn" in script)
    harness = r"""
const vm = require('node:vm');
const assert = require('node:assert/strict');
class Element {
  constructor() { this.children = []; this.style = {}; this.value = ""; }
  appendChild(element) { this.children.push(element); }
  scrollIntoView() {}
  focus() {}
}
const elements = new Map();
const document = {
  createElement() { return new Element(); },
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  },
};
const requests = [];
const fetch = (url, options) => new Promise((resolve, reject) => {
  requests.push({url, options, resolve, reject});
});
const timers = new Map();
const ctx = vm.createContext({
  document, fetch, AbortController,
  setTimeout(callback, delay) {
    assert.equal(delay, 15000);
    const token = Symbol();
    timers.set(token, callback);
    return token;
  },
  clearTimeout(token) { timers.delete(token); },
});
const response = (request, status, body) =>
  request.resolve({status, ok: status < 300, json: async () => body});
const greeting = {public_id: "CONV-000001", agent_message: "Hello", state: "service", handoff: false};
(async () => {
  const start = vm.runInContext(require("node:fs").readFileSync(0, "utf8"), ctx);
  response(requests[0], 201, greeting);
  await start;
  const input = document.getElementById("chatinput");
  const send = document.getElementById("chatsend");
  const transcript = document.getElementById("chat");
  const notice = document.getElementById("chatstatus");
  const submit = () => ctx.sendTurn({preventDefault() {}});
  input.value = "I need HVAC";
  const first = submit();
  assert.equal(send.disabled, true);
  await submit();
  assert.equal(requests.length, 2);
  assert.equal(JSON.parse(requests[1].options.body).text, "I need HVAC");
  response(requests[1], 422, {error: {message: "Please shorten your reply."}});
  await first;
  assert.equal(input.value, "I need HVAC");
  assert.equal(transcript.children.length, 1);
  assert.equal(send.disabled, false);
  assert.match(notice.textContent, /shorten/);

  const second = submit();
  response(requests[2], 200, {agent_message: "What is your ZIP?", state: "location", handoff: false});
  await second;
  assert.equal(input.value, "");
  assert.equal(transcript.children.length, 3);
  assert.equal(send.disabled, false);

  input.value = "58102";
  const last = submit();
  // Headers arrived, but the response body never finished. Fire the time
  // budget deterministically while reading it, not before headers.
  const signal = requests[3].options.signal;
  requests[3].resolve({status: 200, ok: true, json: () => new Promise((_, reject) => {
    signal.addEventListener("abort", () => reject(new Error("demo wait elapsed")));
  })});
  await Promise.resolve();
  assert.equal(timers.size, 1);
  timers.values().next().value();
  assert.equal(signal.aborted, true);
  await last;
  assert.equal(input.value, "58102");
  assert.equal(transcript.children.length, 3);
  assert.equal(send.disabled, true);
  assert.match(notice.textContent, /outcome is unknown for demo conversation CONV-000001/);
  assert.match(notice.textContent, /before starting another chat/);
  assert.doesNotMatch(notice.textContent, /You're booked/);
  assert.equal(document.getElementById("chatrecovery").hidden, false);
  await submit();
  assert.equal(requests.length, 4);
  assert.equal(timers.size, 0);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run([node, "-e", harness], input=script, text=True, check=True, timeout=10)


def test_handoff_operator_can_find_same_case_after_claim_and_resolution(app):
    def get_status(path, status):
        return _get(lambda environ, start: app(
            {**environ, "QUERY_STRING": "status=" + status}, start,
        ), path)

    def handoff():
        pid = _start(app)["public_id"]
        status, _, body = _post(app, f"/api/booking-agent/conversations/{pid}/turns",
                                {"text": "gibberish xyz"})
        assert status == 200 and json.loads(body)["handoff"]
        return pid

    first = handoff()
    second = handoff()
    api_path, page_path = "/api/booking-agent/handoffs", "/project_q04/handoffs"
    status, _, body = _get(app, api_path)
    assert status == 200 and set(json.loads(body)) == {"handoffs"}
    initial = json.loads(body)["handoffs"]
    assert [r["conversation_public_id"] for r in initial] == [second, first]
    handoff_id = initial[1]["id"]

    for next_status in ("claimed", "resolved"):
        status, _, body = _post(app, f"{api_path}/{handoff_id}", {"status": next_status})
        assert status == 200 and json.loads(body) == {"id": handoff_id, "status": next_status}
        status, _, body = _get(app, api_path)
        assert status == 200
        assert [r["conversation_public_id"] for r in json.loads(body)["handoffs"]] == [second]
        status, _, body = get_status(api_path, next_status)
        assert status == 200 and [r["id"] for r in json.loads(body)["handoffs"]] == [handoff_id]
        status, _, body = get_status(page_path, next_status)
        assert status == 200 and first.encode() in body and second.encode() not in body

    status, _, body = get_status(api_path, "claimed")
    assert status == 200 and json.loads(body) == {"handoffs": []}
    status, _, body = get_status(api_path, "pending")
    assert status == 422 and json.loads(body)["error"]["code"] == "validation_failed"
    status, _, body = get_status(page_path, "pending")
    assert status == 422 and b"Invalid handoff status" in body


def test_handoff_expected_status_prevents_stale_operator_update(app):
    pid = _start(app)["public_id"]
    _post(app, f"/api/booking-agent/conversations/{pid}/turns", {"text": "gibberish xyz"})
    queue = "/api/booking-agent/handoffs"
    observed_a = json.loads(_get(app, queue)[2])["handoffs"][0]
    observed_b = json.loads(_get(app, queue)[2])["handoffs"][0]
    assert observed_a["id"] == observed_b["id"] and observed_a["status"] == observed_b["status"] == "open"
    path = f"{queue}/{observed_a['id']}"
    assert _post(app, path, {"status": "claimed", "expected_status": observed_a["status"]})[0] == 200
    status, _, body = _post(app, path, {"status": "resolved", "expected_status": observed_b["status"]})
    assert status == 409 and json.loads(body)["error"]["code"] == "conflict"
    status, _, body = _post(app, path, {"status": "open", "expected_status": None})
    assert status == 422 and json.loads(body)["error"]["code"] == "validation_failed"
    assert _post(app, f"{queue}/999999", {"status": "resolved", "expected_status": "open"})[0] == 404

    assert _post(app, path, {"status": "resolved", "expected_status": "claimed"})[0] == 200
    assert _post(app, path, {"status": "open"})[0] == 200
    assert json.loads(_get(app, queue)[2])["handoffs"][0]["status"] == "open"


def test_browser_handoff_actions_send_displayed_state_and_never_retry(app):
    import re
    import shutil
    import subprocess

    import pytest

    pid = _start(app)["public_id"]
    _post(app, f"/api/booking-agent/conversations/{pid}/turns", {"text": "gibberish xyz"})
    queue = "/api/booking-agent/handoffs"
    page_path = "/project_q04/handoffs"
    hid = json.loads(_get(app, queue)[2])["handoffs"][0]["id"]
    def get_status(status):
        return _get(lambda environ, start: app(
            {**environ, "QUERY_STRING": "status=" + status}, start,
        ), page_path)

    bodies = []
    for shown, target, label in [("open", "claimed", "Claim"), ("claimed", "resolved", "Resolve")]:
        status, _, page = get_status(shown)
        assert status == 200
        page = page.decode() if isinstance(page, bytes) else page
        assert (f'data-handoff-id="{hid}" data-expected-status="{shown}" '
                f'data-next-status="{target}">{label}</button>') in page
        bodies.append(page)
        assert _post(app, f"{queue}/{hid}", {"status": target, "expected_status": shown})[0] == 200
    assert b"<button type=\"button\" data-handoff-id=" not in get_status("resolved")[2]

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is needed to execute the emitted handoff script")
    script = next(s for s in re.findall(r"<script>(.*?)</script>", bodies[0], re.S)
                  if "async function updateHandoff" in s)
    harness = r"""
const vm = require("node:vm");
const assert = require("node:assert/strict");
const id = process.argv[1];
const code = require("node:fs").readFileSync(0, "utf8");
async function scenario(expectedStatus, nextStatus, response, message, timesOut = false, destination = null) {
  let requests = 0;
  const note = {textContent: "", children: [], appendChild(x) { this.children.push(x); }};
  const button = {
    disabled: false, dataset: {handoffId: id, expectedStatus, nextStatus},
    nextElementSibling: note,
    addEventListener(name, handler) { assert.equal(name, "click"); this.click = handler; }
  };
  const document = {
    querySelectorAll() { return [button]; },
    createElement(tag) { assert.equal(tag, "a"); return {}; }
  };
  async function fetch(url, options) {
    requests++;
    assert.equal(url, "/api/booking-agent/handoffs/" + id);
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), {status: nextStatus, expected_status: expectedStatus});
    return response(options.signal);
  }
  let expire;
  vm.runInNewContext(code, {
    document, fetch, AbortController,
    setTimeout(callback, delay) { assert.equal(delay, 15000); expire = callback; return 1; },
    clearTimeout(token) { assert.equal(token, 1); expire = null; }
  });
  const pending = button.click();
  assert.equal(note.textContent, "Saving…");
  await button.click();
  if (timesOut) {
    // The success status arrived but its body never finishes.
    await Promise.resolve();
    assert.equal(typeof expire, "function");
    expire();
  }
  await pending;
  assert.equal(expire, null);
  assert.equal(note.textContent, message);
  assert.equal(note.children.length, destination ? 1 : 0);
  if (destination) {
    assert.equal(note.children[0].href, "/project_q04/handoffs?status=" + destination);
    assert.equal(note.children[0].textContent, "Open " + destination + " handoffs");
  }
  assert.equal(button.disabled, true);
  await button.click();
  assert.equal(requests, 1);
}
(async () => {
  await scenario("open", "claimed", () => ({status: 409}),
    "Status changed since this page loaded. Refresh and check Claimed or Resolved before acting.");
  await scenario("claimed", "resolved", () => ({status: 200, json: async () => ({id: +id, status: "resolved"})}),
    "Saved. ", false, "resolved");
  await scenario("open", "claimed", () => ({status: 200, json: async () => ({id: +id, status: "claimed"})}),
    "Saved. ", false, "claimed");
  await scenario("claimed", "resolved", () => ({status: 200, json: async () => ({id: +id, status: "claimed"})}),
    "Save not confirmed. It may already be recorded. Refresh and check the queue before acting.");
  await scenario("open", "claimed", signal => ({status: 200,
    json: () => new Promise((_, reject) => {
      signal.addEventListener("abort", () => reject(Error("demo wait elapsed")));
    })}),
    "Save not confirmed. It may already be recorded. Refresh and check the queue before acting.", true);
  await scenario("open", "claimed", () => { throw Error("network unavailable"); },
    "Save not confirmed. It may already be recorded. Refresh and check the queue before acting.");
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run([node, "-e", harness, str(hid)], input=script, text=True, check=True, timeout=10)


def test_terminal_booking_changes_return_shared_guidance_without_mutation(app, conn):
    pid = _start(app)["public_id"]
    path = f"/api/booking-agent/conversations/{pid}/turns"
    for text in HAPPY:
        status, _, body = _post(app, path, {"text": text})
        assert status == 200
    guidance = "This conversation is closed. Contact the business directly if you need to make a change."
    assert json.loads(body)["agent_message"].endswith(guidance)
    before = list(conn.iterdump())
    for text in ("Can I cancel?", "Can I reschedule?"):
        status, _, body = _post(app, path, {"text": text})
        assert status == 409
        assert json.loads(body)["error"]["message"].endswith(guidance)
        assert list(conn.iterdump()) == before


def test_handoff_queue_shows_captured_work_context_without_contact_details(app, conn):
    class NoAvailabilityFixture:
        name = "local synthetic fixture"

        def get_availability(self, window_hint):
            return []

        def create_booking(self, payload):
            raise AssertionError("No availability should never reach booking.")

    app.q04_booking_adapter = NoAvailabilityFixture()
    pid = _start(app)["public_id"]
    path = f"/api/booking-agent/conversations/{pid}/turns"
    for text in HAPPY[:-1]:
        status, _, body = _post(app, path, {"text": text})
        assert status == 200
    assert json.loads(body)["handoff"] is True
    before = list(conn.iterdump())
    status, _, page = _get(app, "/project_q04/handoffs")
    assert status == 200
    assert b"Captured context" in page
    assert b"Service: hvac" in page
    assert b"ZIP captured" in page and b"58102" not in page
    assert b"Contact captured" in page and b"Transcript entries:" in page
    assert b"Window: Tuesday morning" in page or b"Window: tuesday morning" in page
    assert HAPPY[3].encode() not in page and HAPPY[4].encode() not in page
    assert list(conn.iterdump()) == before


def test_demo_handoff_disclaims_outreach_without_changing_queue_contract(app):
    start = _start(app)
    assert "won't contact staff" in start["agent_message"]
    pid = start["public_id"]
    status, _, body = _post(app, f"/api/booking-agent/conversations/{pid}/turns",
                            {"text": "gibberish xyz"})
    assert status == 200
    turn = json.loads(body)
    assert turn["state"] == "handoff" and turn["handoff"] is True
    assert turn["handoff_reason"] == "low_confidence"
    assert turn["agent_message"] == (
        "No booking was confirmed in this demo. This conversation is closed, "
        "and the demo does not call or message staff. Please contact the "
        "business directly if you need help booking.")
    claims = json.loads(_get(app, "/api/booking-agent/handoffs")[2])["handoffs"]
    case, = claims
    assert case["conversation_public_id"] == pid and case["reason"] == "low_confidence"
    assert json.loads(_get(app, "/api/booking-agent/bookings")[2])["bookings"] == []
    assert _post(app, f"/api/booking-agent/conversations/{pid}/turns",
                 {"text": "hello?"})[0] == 409
    status, _, page = _get(app, "/project_q04")
    assert status == 200 and b"handoff recorded in the demo" in page


def test_handoff_status_audit_records_only_committed_state_changes(app, conn):
    from datetime import datetime, timezone
    import sqlite3
    import pytest
    from mavenu import booking_agent as ba

    pid = _start(app)["public_id"]
    assert _post(app, f"/api/booking-agent/conversations/{pid}/turns",
                 {"text": "gibberish xyz"})[0] == 200
    queue = "/api/booking-agent/handoffs"
    hid = json.loads(_get(app, queue)[2])["handoffs"][0]["id"]
    path = f"{queue}/{hid}"

    def evidence():
        return [tuple(row) for row in conn.execute(
            "SELECT handoff_id, from_status, to_status, created_at "
            "FROM booking_handoff_status_events ORDER BY id")]

    assert _post(app, path, {"status": "claimed", "expected_status": "open"})[0] == 200
    first, = evidence()
    assert first[:3] == (hid, "open", "claimed")
    assert datetime.fromisoformat(first[3]).tzinfo == timezone.utc
    assert _post(app, path, {"status": "claimed", "expected_status": "claimed"})[0] == 200
    assert _post(app, path, {"status": "resolved", "expected_status": "open"})[0] == 409
    assert evidence() == [first]

    conn.execute("CREATE TABLE caller_handoff_work (note TEXT)")
    conn.execute("BEGIN")
    conn.execute("INSERT INTO caller_handoff_work VALUES ('synthetic work')")
    conn.execute("""
        CREATE TEMP TRIGGER fail_handoff_audit BEFORE INSERT ON booking_handoff_status_events
        BEGIN SELECT RAISE(ABORT, 'handoff audit failed'); END
    """)
    with pytest.raises(sqlite3.IntegrityError, match="handoff audit failed"):
        ba.set_handoff_status(conn, hid, "resolved", expected_status="claimed")
    assert ba.handoff_queue(conn, status="claimed")[0]["id"] == hid
    assert evidence() == [first]
    assert conn.in_transaction and conn.execute("SELECT COUNT(*) FROM caller_handoff_work").fetchone()[0] == 1
    conn.execute("DROP TRIGGER fail_handoff_audit")
    ba.set_handoff_status(conn, hid, "resolved", expected_status="claimed")
    assert evidence()[-1][:3] == (hid, "claimed", "resolved")
    conn.rollback()
    assert evidence() == [first]
    assert ba.handoff_queue(conn, status="claimed")[0]["id"] == hid


def test_handoff_browser_shows_latest_status_move_without_changing_json_or_data(app, conn):
    pid = _start(app)["public_id"]
    assert _post(app, f"/api/booking-agent/conversations/{pid}/turns",
                 {"text": "gibberish xyz"})[0] == 200
    queue = "/api/booking-agent/handoffs"
    hid = json.loads(_get(app, queue)[2])["handoffs"][0]["id"]

    def view(path, status):
        return _get(lambda environ, start: app({**environ, "QUERY_STRING": "status=" + status}, start), path)

    browser = "/project_q04/handoffs"
    assert b"No recorded status move" in view(browser, "open")[2]
    for prior, current in (("open", "claimed"), ("claimed", "resolved")):
        assert _post(app, f"{queue}/{hid}", {"status": current, "expected_status": prior})[0] == 200
        before = list(conn.iterdump())
        status, _, page = view(browser, current)
        assert status == 200 and f"{prior} → {current}".encode() in page
        assert "Latest status move (UTC)".encode() in page
        at = conn.execute(
            "SELECT created_at FROM booking_handoff_status_events WHERE handoff_id = ? ORDER BY id DESC LIMIT 1",
            (hid,),
        ).fetchone()[0]
        assert at.endswith("+00:00") and at.encode() in page
        if current == "resolved":
            assert "open → claimed".encode() not in page
        assert "latest_status_move" not in json.loads(view(queue, current)[2])["handoffs"][0]
        assert list(conn.iterdump()) == before


def test_documented_declined_slot_operator_handoff(app):
    """Rehearse the published demo turns and the resulting operator workflow."""
    import re
    from pathlib import Path

    demo = Path(__file__).resolve().parents[1] / "projects/project_q04/DEMO.md"
    fixture, = re.findall(r"```text\n(.*?)```", demo.read_text(encoding="utf-8"), re.S)
    turns = fixture.strip().splitlines()
    pid = _start(app)["public_id"]
    for text in turns:
        status, _, body = _post(app, f"/api/booking-agent/conversations/{pid}/turns", {"text": text})
        assert status == 200
    reply = json.loads(body)
    assert reply["state"] == "handoff" and reply["handoff_reason"] == "slot_declined"
    assert "No booking was confirmed" in reply["agent_message"]
    assert "does not call or message staff" in reply["agent_message"]
    api_path, page_path = "/api/booking-agent/handoffs", "/project_q04/handoffs"
    case, = json.loads(_get(app, api_path)[2])["handoffs"]
    assert case["conversation_public_id"] == pid
    queue = _get(app, page_path)[2]
    assert b"Service: hvac" in queue and b"window: tuesday morning" in queue.lower()
    assert b"ZIP captured" in queue and b"Contact captured" in queue
    assert all(turns[i].encode() not in queue for i in (1, 3, 4))

    for prior, current in (("open", "claimed"), ("claimed", "resolved")):
        status, _, body = _post(app, f"{api_path}/{case['id']}",
                                {"status": current, "expected_status": prior})
        assert status == 200 and json.loads(body) == {"id": case["id"], "status": current}
        visible = _get(lambda env, start: app({**env, "QUERY_STRING": "status=" + current}, start), page_path)
        assert visible[0] == 200 and pid.encode() in visible[2]
        assert f"{prior} → {current}".encode() in visible[2]
    assert json.loads(_get(app, "/api/booking-agent/bookings")[2])["bookings"] == []


def test_two_operator_views_do_not_duplicate_handoff_audit_or_booking(app, conn):
    pid = _start(app)["public_id"]
    assert _post(app, f"/api/booking-agent/conversations/{pid}/turns",
                 {"text": "gibberish xyz"})[0] == 200
    queue = "/api/booking-agent/handoffs"
    case, = json.loads(_get(app, queue)[2])["handoffs"]
    endpoint = f"{queue}/{case['id']}"
    board = "/project_q04/handoffs"

    def view(state):
        status, _, page = _get(lambda env, start: app(
            {**env, "QUERY_STRING": "status=" + state}, start,
        ), board)
        assert status == 200
        return page

    for expected, target in (("open", "claimed"), ("claimed", "resolved")):
        shown_a = view(expected)
        shown_b = view(expected)
        marker = (f'data-handoff-id="{case["id"]}" data-expected-status="{expected}" '
                  f'data-next-status="{target}"').encode()
        assert marker in shown_a and marker in shown_b
        update = {"status": target, "expected_status": expected}
        assert _post(app, endpoint, update)[0] == 200
        after_a = list(conn.iterdump())
        status, _, body = _post(app, endpoint, update)
        assert status == 409 and json.loads(body)["error"]["code"] == "conflict"
        assert list(conn.iterdump()) == after_a
        assert marker not in view(expected)
        assert pid.encode() in view(target)
        assert f"{expected} → {target}".encode() in view(target)
    moves = conn.execute(
        "SELECT from_status, to_status FROM booking_handoff_status_events "
        "WHERE handoff_id=? ORDER BY id", (case["id"],),
    ).fetchall()
    assert [tuple(move) for move in moves] == [("open", "claimed"), ("claimed", "resolved")]
    assert json.loads(_get(app, "/api/booking-agent/bookings")[2])["bookings"] == []


def test_handoff_recovery_after_committed_response_is_lost(app, conn):
    pid = _start(app)["public_id"]
    assert _post(app, f"/api/booking-agent/conversations/{pid}/turns",
                 {"text": "gibberish xyz"})[0] == 200
    queue = "/api/booking-agent/handoffs"
    case, = json.loads(_get(app, queue)[2])["handoffs"]
    path = f"{queue}/{case['id']}"

    def get_status(endpoint, state):
        return _get(lambda env, start: app(
            {**env, "QUERY_STRING": "status=" + state}, start,
        ), endpoint)

    for expected, target in (("open", "claimed"), ("claimed", "resolved")):
        update = {"status": target, "expected_status": expected}
        # The service commits, but the operator never receives the response.
        _post(app, path, update)
        after_commit = list(conn.iterdump())
        assert json.loads(get_status(queue, expected)[2])["handoffs"] == []
        recovered, = json.loads(get_status(queue, target)[2])["handoffs"]
        assert recovered["id"] == case["id"] and recovered["conversation_public_id"] == pid
        status, _, page = get_status("/project_q04/handoffs", target)
        assert status == 200 and pid.encode() in page and f"{expected} → {target}".encode() in page
        assert _post(app, path, update)[0] == 409
        assert list(conn.iterdump()) == after_commit
    assert conn.execute("SELECT COUNT(*) FROM booking_handoff_status_events").fetchone()[0] == 2
    assert json.loads(_get(app, "/api/booking-agent/bookings")[2])["bookings"] == []


def test_discarded_confirmation_is_recoverable_by_conversation_without_duplicate(app):
    pid = _start(app)["public_id"]
    turns = f"/api/booking-agent/conversations/{pid}/turns"
    for turn in HAPPY[:-1]:
        assert _post(app, turns, {"text": turn})[0] == 200
    # The adapter and service commit, but the caller never reads the reply.
    assert _post(app, turns, {"text": HAPPY[-1]})[0] == 200
    bookings_path = "/api/booking-agent/bookings"
    saved, = json.loads(_get(app, bookings_path)[2])["bookings"]
    assert saved["conversation_public_id"] == pid
    page = _get(app, "/project_q04/bookings")[2]
    assert pid.encode() in page and saved["booking_ref"].encode() in page
    assert _post(app, turns, {"text": HAPPY[-1]})[0] == 409
    assert json.loads(_get(app, bookings_path)[2])["bookings"] == [saved]
    assert json.loads(_get(app, "/api/booking-agent/handoffs")[2])["handoffs"] == []


def test_confirmation_adapter_failure_is_actionable_without_exposing_details(app):
    from mavenu.booking_agent import BookingError, DemoBookingAdapter

    class ConfirmFailure(DemoBookingAdapter):
        def create_booking(self, payload):
            raise BookingError("synthetic internal diagnostic, not for display")

    app.q04_booking_adapter = ConfirmFailure()
    pid = _start(app)["public_id"]
    turns = f"/api/booking-agent/conversations/{pid}/turns"
    for turn in HAPPY[:-1]:
        assert _post(app, turns, {"text": turn})[0] == 200
    status, _, body = _post(app, turns, {"text": HAPPY[-1]})
    assert status == 200
    reply = json.loads(body)
    assert reply["state"] == "handoff" and reply["handoff_reason"] == "booking_failed"
    assert "No booking was confirmed" in reply["agent_message"]
    assert "does not call or message staff" in reply["agent_message"]
    page = _get(app, "/project_q04/handoffs")[2]
    assert pid.encode() in page
    assert b"Confirmation unavailable. Check the booking system before trying again." in page
    assert b"synthetic internal diagnostic" not in body + page
    assert all(turn.encode() not in page for turn in HAPPY[1:2] + HAPPY[3:5])
    assert json.loads(_get(app, "/api/booking-agent/bookings")[2])["bookings"] == []
    assert _post(app, turns, {"text": HAPPY[-1]})[0] == 409
    handoff, = json.loads(_get(app, "/api/booking-agent/handoffs")[2])["handoffs"]
    assert handoff["conversation_public_id"] == pid and handoff["status"] == "open"


def test_lost_offered_slot_never_books_an_available_alternative(app):
    from mavenu.booking_agent import BookingError

    first = {"slot_id": "offered", "when": "Tuesday 9:00 AM"}
    alternative = {"slot_id": "alternative", "when": "Tuesday 11:00 AM"}

    class ChangingCalendar:
        name = "synthetic-changing-calendar"

        def __init__(self):
            self.available = [first, alternative]
            self.lookups = []
            self.attempts = []
            self.reservations = []

        def get_availability(self, window_hint):
            self.lookups.append(window_hint)
            return self.available.copy()

        def create_booking(self, payload):
            slot_id, when = payload["slot_id"], payload["slot_when"]
            self.attempts.append((slot_id, when))
            candidate = {"slot_id": slot_id, "when": when}
            if candidate not in self.available:
                raise BookingError("synthetic provider rejected the exact slot")
            self.reservations.append(candidate)
            return "SYNTHETIC-CONFIRMATION"

    adapter = ChangingCalendar()
    app.q04_booking_adapter = adapter
    pid = _start(app)["public_id"]
    turns = f"/api/booking-agent/conversations/{pid}/turns"
    for message in HAPPY[:-1]:
        status, _, body = _post(app, turns, {"text": message})
        assert status == 200, body
    offer = json.loads(body)
    assert offer["state"] == "confirm"
    assert first["when"] in offer["agent_message"]
    assert alternative["when"] not in offer["agent_message"]

    adapter.available.remove(first)
    status, _, body = _post(app, turns, {"text": "yes"})
    assert status == 200
    reply = json.loads(body)
    assert reply["state"] == "handoff"
    assert reply["handoff_reason"] == "booking_failed"
    assert "No booking was confirmed" in reply["agent_message"]
    assert alternative["when"] not in reply["agent_message"]
    assert _post(app, turns, {"text": "yes"})[0] == 409
    assert adapter.lookups == ["tuesday morning"]
    assert adapter.attempts == [("offered", "Tuesday 9:00 AM")]
    assert adapter.reservations == []
    assert json.loads(_get(app, "/api/booking-agent/bookings")[2])["bookings"] == []
    handoff, = json.loads(_get(app, "/api/booking-agent/handoffs")[2])["handoffs"]
    assert handoff["conversation_public_id"] == pid
    assert handoff["slots"]["window"] == "tuesday morning"
    status, _, page = _get(app, "/project_q04/handoffs")
    assert status == 200 and pid.encode() in page
    assert b"Confirmation unavailable. Check the booking system before trying again." in page


def test_demo_no_matching_opening_preserves_requested_window_without_booking(app):
    pid = _start(app)["public_id"]
    turns = f"/api/booking-agent/conversations/{pid}/turns"
    script = [*HAPPY[:2], "thursday evening", *HAPPY[3:-1]]
    for message in script:
        status, _, body = _post(app, turns, {"text": message})
        assert status == 200
    turn = json.loads(body)
    assert turn["state"] == "handoff" and turn["handoff_reason"] == "booking_failed"
    assert "No booking was confirmed" in turn["agent_message"]
    assert "Please contact the business directly" in turn["agent_message"]
    assert not turn["extracted"]
    assert json.loads(_get(app, "/api/booking-agent/bookings")[2])["bookings"] == []
    handoff, = json.loads(_get(app, "/api/booking-agent/handoffs")[2])["handoffs"]
    assert handoff["conversation_public_id"] == pid
    status, _, page = _get(app, "/project_q04/handoffs")
    assert status == 200
    assert b"window: thursday evening" in page.lower()
    assert b"No opening was returned." in page
    assert _post(app, turns, {"text": "yes"})[0] == 409


def test_ambiguous_confirmation_never_calls_the_booking_adapter(app):
    from mavenu.booking_agent import DemoBookingAdapter

    class CountingAdapter(DemoBookingAdapter):
        def __init__(self):
            super().__init__()
            self.booking_attempts = 0

        def create_booking(self, payload):
            self.booking_attempts += 1
            return super().create_booking(payload)

    app.q04_booking_adapter = adapter = CountingAdapter()
    for reply in ("yes, no", "yes if the price is right", "not sure",
                  "don't book it", "can you book it?"):
        pid = _start(app)["public_id"]
        path = f"/api/booking-agent/conversations/{pid}/turns"
        for message in HAPPY[:-1]:
            status, _, body = _post(app, path, {"text": message})
            assert status == 200
        assert json.loads(body)["state"] == "confirm"
        status, _, body = _post(app, path, {"text": reply})
        assert status == 200
        turn = json.loads(body)
        assert turn["state"] == "handoff"
        assert "No booking was confirmed" in turn["agent_message"]
        assert adapter.booking_attempts == 0

    assert json.loads(_get(app, "/api/booking-agent/bookings")[2])["bookings"] == []
    assert len(json.loads(_get(app, "/api/booking-agent/handoffs")[2])["handoffs"]) == 5
