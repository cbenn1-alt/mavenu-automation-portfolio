"""Rehearse the actual synthetic demo launcher on a local-only socket."""
import csv
import io
import http.client
import json
from datetime import datetime, timezone
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path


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

                    def request(method, path, *, status=200, payload=None):
                        headers = {"Content-Type": "application/json"} if payload is not None else {}
                        conn.request(method, path, json.dumps(payload) if payload is not None else None, headers)
                        response = conn.getresponse()
                        body = response.read()
                        self.assertEqual(response.status, status, body)
                        return json.loads(body), body

                    fixture = subprocess.check_output(
                        [sys.executable, "scripts/missed_call_demo_csv.py"],
                        cwd=ROOT, encoding="utf-8", timeout=3,
                    )
                    endpoint = "/api/missed-calls"
                    payload = {"csv": fixture}
                    imported, _ = request("POST", endpoint + "/import", status=201, payload=payload)
                    self.assertEqual((imported["accepted"], imported["duplicates"], imported["rejected"]), (3, 0, 0))
                    duplicate, _ = request("POST", endpoint + "/import", status=201, payload=payload)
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
                    claimed, _ = request("POST", endpoint + "/" + call + "/claim", payload={"assignee": "Rosa"})
                    self.assertEqual((claimed["assigned_to"], claimed["state"]), ("Rosa", "pending"))
                    for state in ("attempted", "connected", "booked"):
                        result, _ = request("POST", endpoint + "/" + call + "/outcome", payload={"to_state": state})
                        self.assertEqual(result["state"], state)

                    dashboard, _ = request("GET", endpoint + "/dashboard")
                    self.assertEqual((dashboard["total"], dashboard["booked"], dashboard["escalated"]), (3, 1, 1))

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
