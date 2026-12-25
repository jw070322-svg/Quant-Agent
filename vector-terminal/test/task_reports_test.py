import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import serve_dashboard as dashboard
from task_reports import REQUIRED_CHECKS, TASK_ID, load_task_runs, validate

NOW = datetime(2026, 12, 12, 9, 15, tzinfo=timezone.utc)


def report(run_id="run-2", stamp="2026-12-12T09:00:00Z", state="passed"):
    return dict(schema_version=1, task_id=TASK_ID, run_id=run_id, finished_at=stamp,
                outcome=state, summary="Offline fixture, not live feed health",
                checks=[dict(id=check, outcome=state, detail="Checked fixture")
                        for check in sorted(REQUIRED_CHECKS)])


class TaskReportsTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("QUANT_TASK_REPORT_SOURCE", None)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "tasks"
        self.root.mkdir()
        self.latest = self.root / (TASK_ID + ".json")

    def put(self, value, path=None):
        target = path or self.latest
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(value), encoding="utf-8")

    def test_no_report_or_history_is_missing(self):
        self.assertEqual(load_task_runs(self.root, NOW),
                         dict(schema_version=1, state="missing", runs=[]))

    def test_sorted_distinct_history_including_blocked(self):
        latest = report(state="blocked")
        self.put(latest)
        directory = self.root / "history" / TASK_ID
        self.put(latest, directory / "run-2.json")
        self.put(report("run-1", "2026-12-11T09:00:00Z"), directory / "run-1.json")
        result = load_task_runs(self.root, NOW)
        self.assertEqual(result["state"], "ready")
        self.assertEqual([(r["run_id"], r["outcome"]) for r in result["runs"]],
                         [("run-2", "blocked"), ("run-1", "passed")])

    def test_conflicting_run_id_is_invalid(self):
        self.put(report())
        self.put(report(state="failed"), self.root / "history" / TASK_ID / "run-2.json")
        self.assertEqual(load_task_runs(self.root, NOW)["state"], "invalid")

    def test_bad_payload_does_not_display_old_pass_as_current(self):
        self.put(report(), self.root / "history" / TASK_ID / "run-2.json")
        for data in (b"{", b" " * 16385, b'{"schema_version":1,"schema_version":1}',
                     b"\xff"):
            with self.subTest(data=data[:12]):
                self.latest.write_bytes(data)
                self.assertEqual(load_task_runs(self.root, NOW),
                                 dict(schema_version=1, state="invalid", runs=[]))

    def test_future_or_unrelated_or_inconsistent_report_rejected(self):
        for option in (dict(task_id="quote-freshness"), dict(schema_version=True),
                       dict(finished_at="2026-12-13T00:00:00Z"),
                       dict(finished_at="2026-02-30T00:00:00Z"),
                       dict(unexpected="unvalidated"), dict(outcome="failed")):
            with self.subTest(option=option), self.assertRaises(ValueError):
                validate({**report(), **option}, NOW)

    def test_partial_pass_is_not_an_accepted_receipt(self):
        row = report()
        row["checks"].pop()
        with self.assertRaises(ValueError):
            validate(row, NOW)

    def test_history_returns_at_most_25(self):
        for i in range(30):
            name = f"run-{i:02d}"
            self.put(report(name, f"2026-12-12T08:{i:02d}:00Z"),
                     self.root / "history" / TASK_ID / (name + ".json"))
        runs = load_task_runs(self.root, NOW)["runs"]
        self.assertEqual(len(runs), 25)
        self.assertEqual((runs[0]["run_id"], runs[-1]["run_id"]), ("run-29", "run-05"))

    def test_http_read_has_no_market_side_effect_and_no_write_route(self):
        self.put(report("local-a", "2026-01-01T00:00:00Z"))
        with patch.object(dashboard, "REPORT_ROOT", self.root), \
                patch.object(dashboard, "snapshot", side_effect=AssertionError("market API reached")) as market:
            with ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Dashboard) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    client = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    client.request("GET", "/api/tasks/runs")
                    reply = client.getresponse()
                    self.assertEqual(reply.status, 200)
                    self.assertEqual(reply.getheader("Cache-Control"), "no-store")
                    self.assertEqual(json.load(reply)["runs"][0]["run_id"], "local-a")
                    client.request("POST", "/api/tasks/runs")
                    reply = client.getresponse()
                    self.assertEqual(reply.status, 501)
                    reply.read()
                    client.close()
                    market.assert_not_called()
                finally:
                    server.shutdown()
                    thread.join()


class SharedReportsTest(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        worktrees = Path(scratch).resolve() / "worktrees"
        terminal = worktrees / "tasks-react" / "vector-terminal"
        self.local = terminal / "artifacts" / "tasks"
        self.shared = worktrees / "frontend" / "vector-terminal" / "artifacts" / "tasks"
        self.latest = self.shared / (TASK_ID + ".json")
        self.enterContext(patch.dict(os.environ, QUANT_TASK_REPORT_SOURCE="frontend"))
        self.enterContext(patch.object(dashboard, "REPORT_ROOT", self.local))
        self.enterContext(patch.object(dashboard, "SOURCE", terminal / "src"))
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Dashboard))
        self.port = server.server_port
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def get(self, path="/api/tasks/runs", headers=None, status=200):
        client = HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            client.request("GET", path, headers=headers or {})
            reply = client.getresponse()
            self.assertEqual(reply.status, status)
            body = reply.read()
            self.assertNotIn(b"worktrees", body)
            if status == 200:
                self.assertEqual(reply.getheader("Cache-Control"), "no-store")
                return json.loads(body)
            self.assertNotIn(b"private-fixture", body)
        finally:
            client.close()

    def test_opt_in_reads_existing_history_without_copying_or_changing_it(self):
        older = report("old", "2026-01-01T00:00:00Z", "failed")
        current = report("latest", datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
        history = self.shared / "history" / TASK_ID / "old.json"
        history.parent.mkdir(parents=True)
        history.write_text(json.dumps(older), encoding="utf-8")
        self.latest.write_text(json.dumps(current), encoding="utf-8")
        before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in (self.latest, history)}
        self.assertEqual(self.get(), dict(schema_version=1, state="ready", runs=[current, older]))
        self.assertFalse(self.local.exists())
        self.assertEqual(before, {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in before})
        del os.environ["QUANT_TASK_REPORT_SOURCE"]
        self.assertEqual(self.get(), dict(schema_version=1, state="missing", runs=[]))

    def test_missing_invalid_or_stale_shared_evidence_never_uses_a_local_pass(self):
        self.local.mkdir(parents=True)
        (self.local / self.latest.name).write_text(json.dumps(report("local")), encoding="utf-8")
        self.assertEqual(self.get(), dict(schema_version=1, state="missing", runs=[]))
        self.shared.mkdir(parents=True)
        self.latest.write_text("private-fixture", encoding="utf-8")
        self.assertEqual(self.get(), dict(schema_version=1, state="invalid", runs=[]))
        stale = report("old", "2026-01-01T00:00:00Z")
        self.latest.write_text(json.dumps(stale), encoding="utf-8")
        self.assertEqual(self.get(), dict(schema_version=1, state="ready", runs=[stale]))
        del os.environ["QUANT_TASK_REPORT_SOURCE"]
        self.assertEqual(self.get()["runs"][0]["run_id"], "local")

    def test_unsafe_selectors_and_unrecognized_layout_fail_closed(self):
        with patch.object(dashboard, "load_task_runs") as read:
            for value in ("", "../frontend", str(self.shared), r"\\host\share"):
                os.environ["QUANT_TASK_REPORT_SOURCE"] = value
                self.assertEqual(self.get(), dict(schema_version=1, state="invalid", runs=[]))
            os.environ["QUANT_TASK_REPORT_SOURCE"] = "frontend"
            with patch.object(dashboard, "REPORT_ROOT", self.local.parent):
                self.assertEqual(self.get(), dict(schema_version=1, state="invalid", runs=[]))
            read.assert_not_called()

    def test_foreign_hosts_origins_and_raw_paths_cannot_read_reports(self):
        self.shared.mkdir(parents=True)
        self.latest.write_text(json.dumps(report("private-fixture")), encoding="utf-8")
        with patch.object(dashboard, "load_task_runs") as read:
            for headers in ({"Host": "external.invalid"}, {"Origin": "https://external.invalid"},
                            {"Sec-Fetch-Site": "cross-site"}):
                self.get(headers=headers, status=403)
            self.get("/api/tasks/runs?source=frontend", status=404)
            self.get("/artifacts/tasks/" + self.latest.name, status=404)
            read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
