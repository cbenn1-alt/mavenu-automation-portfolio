"""Rehearse the actual synthetic demo launcher on a local-only socket."""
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


ROOT = Path(__file__).resolve().parents[1]


class DemoLauncherTest(unittest.TestCase):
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

                    caller = "7015550142"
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
                    self.assertEqual(json.loads(body)["pending"], 1)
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
