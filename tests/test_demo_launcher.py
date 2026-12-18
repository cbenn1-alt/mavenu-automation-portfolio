"""Rehearse the actual synthetic demo launcher on a local-only socket."""
from contextlib import closing
import csv
import io
import http.client
import json
from datetime import datetime, timezone
import queue
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import urlencode


from scripts.missed_call_demo_csv import write_fixture


ROOT = Path(__file__).resolve().parents[1]


class DemoLauncherTest(unittest.TestCase):
    def test_fixture_uses_prior_weekday_after_a_weekend(self):
        buf = io.StringIO()
        write_fixture(buf, now=datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc))
        rows = list(csv.DictReader(io.StringIO(buf.getvalue())))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["timestamp"], "2026-12-04T21:15:00+00:00")


    def test_actual_launcher_reports_loopback_and_serves_missed_call_demo(self):
        with tempfile.TemporaryDirectory() as tmp, subprocess.Popen(
            [sys.executable, "run.py", "--port", "0", "--db", str(Path(tmp) / "demo.db")],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        ) as process:
            output = queue.Queue()

            def read_output():
                for line in process.stdout:
                    output.put(line)
                output.put(None)

            reader = threading.Thread(target=read_output, daemon=True)
            reader.start()
            try:
                deadline = time.monotonic() + 8
                transcript = []
                while True:
                    try:
                        line = output.get(timeout=max(deadline - time.monotonic(), 0))
                    except queue.Empty:
                        self.fail(f"Demo did not report a listening port: {transcript}")
                    if line is None:
                        self.fail(f"Demo exited before startup: {transcript}")
                    transcript.append(line.rstrip())
                    found = re.search(r"http://127[.]0[.]0[.]1:([0-9]+)/", line)
                    if found:
                        break
                port = int(found[1])
                self.assertGreater(port, 0)
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    conn.request("GET", "/project_q01")
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertIn(b"SYNTHETIC DEMO DATA", response.read())

                    def request(method, path, *, status=200, payload=None, form=None):
                        headers, data = {}, None
                        if form is not None:
                            headers, data = {"Content-Type": "application/x-www-form-urlencoded"}, urlencode(form)
                        elif payload is not None:
                            headers, data = {"Content-Type": "application/json"}, json.dumps(payload)
                        conn.request(method, path, data, headers)
                        response = conn.getresponse()
                        body = response.read()
                        self.assertEqual(response.status, status, body)
                        content_type = response.getheader("Content-Type") or ""
                        return json.loads(body) if content_type.startswith("application/json") else None, body

                    fixture = subprocess.check_output(
                        [sys.executable, "scripts/missed_call_demo_csv.py"],
                        cwd=ROOT, encoding="utf-8", timeout=3,
                    )
                    endpoint = "/api/missed-calls"
                    request("POST", "/project_q01/import", status=303, form={"csv": fixture})
                    duplicate, _ = request("POST", endpoint + "/import", status=201, payload={"csv": fixture})
                    self.assertEqual((duplicate["accepted"], duplicate["duplicates"], duplicate["rejected"]), (0, 3, 0))

                    queued, body = request("GET", endpoint + "/queue")
                    self.assertEqual(queued["pending"], 3)
                    self.assertNotIn(b"7015550142", body)
                    first, second, _ = queued["queue"]
                    self.assertEqual([c["urgency_score"] for c in queued["queue"]], [0.75, 0.35, 0.3])
                    call = first["public_id"]

                    self.assertEqual(request("POST", endpoint + "/sla-sweep")[0]["escalated"], [call])
                    self.assertEqual(request("POST", endpoint + "/sla-sweep")[0]["escalated"], [])
                    request("POST", endpoint + "/" + second["public_id"] + "/outcome",
                            status=409, payload={"to_state": "booked"})
                    detail = "/project_q01/calls/" + call
                    booking_path = "/api/booking-agent/bookings"
                    bookings_before, _ = request("GET", booking_path)
                    request("POST", detail, status=303, form={
                        "action": "claim", "expected_assignee": "", "assignee": "Rosa",
                    })
                    stale, _ = request("GET", endpoint + "/" + call)
                    request("POST", detail, status=409, form={
                        "action": "outcome", "expected_assignee": "", "expected_state": "pending",
                        "to_state": "attempted",
                    })
                    self.assertEqual(request("GET", endpoint + "/" + call)[0], stale)
                    for before, after in (("pending", "attempted"), ("attempted", "connected"),
                                          ("connected", "booked")):
                        _, form_page = request("GET", detail)
                        self.assertIn(f'name="expected_state" value="{before}"'.encode(), form_page)
                        self.assertIn(b'name="expected_assignee" value="Rosa"', form_page)
                        request("POST", detail, status=303, form={
                            "action": "outcome", "expected_assignee": "Rosa",
                            "expected_state": before, "to_state": after,
                        })
                    final, _ = request("GET", endpoint + "/" + call)
                    self.assertEqual(final["state"], "booked")
                    self.assertEqual([event["event_type"] for event in final["events"][-3:]],
                                     ["call.attempted", "call.connected", "call.booked"])

                    dashboard, _ = request("GET", endpoint + "/dashboard")
                    self.assertEqual((dashboard["total"], dashboard["booked"], dashboard["escalated"]), (3, 1, 1))
                    self.assertEqual(dashboard["ever_connected_calls"], 1)
                    _, dashboard_page = request("GET", "/project_q01/dashboard")
                    self.assertIn(b"1 of 3 (33.3%)", dashboard_page)
                    self.assertIn(b"It does not create or verify an appointment.", dashboard_page)
                    self.assertEqual(request("GET", booking_path)[0], bookings_before)
                    with closing(sqlite3.connect(Path(tmp) / "demo.db")) as db:
                        self.assertEqual(db.execute("SELECT status FROM owner_notifications").fetchall(),
                                         [("queued-stub",)])

                    caller = "7015550155"
                    event = {"timestamp": datetime.now(timezone.utc).isoformat(),
                             "caller_id": caller, "ring_count": 9,
                             "transcript": "No heat in the house"}
                    headers = {"Content-Type": "application/json", "Idempotency-Key": "demo-event"}
                    for status in (201, 200):
                        conn.request("POST", "/api/missed-calls", json.dumps(event), headers)
                        response = conn.getresponse()
                        self.assertEqual(response.status, status)
                        response.read()

                    conn.request("GET", "/api/missed-calls/queue")
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    body = response.read()
                    self.assertNotIn(caller.encode(), body)
                    self.assertEqual(json.loads(body)["pending"], 3)
                finally:
                    conn.close()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
                reader.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
