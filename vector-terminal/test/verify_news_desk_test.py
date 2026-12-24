import json
from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))
from task_reports import load_task_runs  # noqa: E402
from verify_news_desk import CHECK_IDS, blocked, build_report, check, exercise, publish, verify_api  # noqa: E402


def fixture_report(outcome, run_id):
    details = [{"id": key, "outcome": outcome, "detail": "Fixture evidence."} for key in CHECK_IDS]
    return build_report(details, datetime.now(timezone.utc), run_id)


class NewsReceiptTests(unittest.TestCase):
    def test_required_checks_roundtrip_and_latest_dedup(self):
        first = fixture_report("passed", "news-first")
        second = fixture_report("blocked", "news-second")
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "tasks"
            publish(first, root)
            publish(second, root)
            loaded = load_task_runs(root)
            self.assertEqual(loaded["state"], "ready")
            self.assertEqual(loaded["runs"], [second, first])
            self.assertEqual(json.loads((root / "news-desk-verification.json").read_bytes()), second)
            history = root / "history" / "news-desk-verification"
            self.assertEqual(json.loads((history / "news-first.json").read_bytes()), first)

    def test_duplicate_history_cannot_replace_previous_run(self):
        first = fixture_report("passed", "news-same")
        changed = fixture_report("blocked", "news-same")
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            publish(first, root)
            with self.assertRaises(FileExistsError):
                publish(changed, root)
            self.assertEqual(load_task_runs(root)["runs"], [first])
            self.assertFalse(list(root.rglob(".task-run-*")))

    def test_failure_wins_over_blocked(self):
        checks = blocked(CHECK_IDS[:-1], "An intentionally blocked prerequisite.")
        checks.append(check(CHECK_IDS[-1], False, "Pass.", "Observed failure."))
        self.assertEqual(build_report(checks)["outcome"], "failed")

    def test_missing_checkout_is_blocked_not_a_pass(self):
        with tempfile.TemporaryDirectory() as scratch:
            result = exercise(Path(scratch) / "not-there")
        self.assertEqual(result["outcome"], "blocked")
        self.assertEqual([item["id"] for item in result["checks"]], list(CHECK_IDS))

    def test_bad_filter_fails_and_does_not_issue_refresh(self):
        fake = [{"source_id": "fed-monetary"}, {"source_id": "ecb-press"}]
        with patch("verify_news_desk.request", side_effect=[fake, fake, []]) as request:
            result = list(verify_api(8123, []))
        self.assertEqual(request.call_count, 3)
        self.assertEqual([item["outcome"] for item in result], ["failed", "blocked", "blocked", "blocked"])


if __name__ == "__main__":
    unittest.main()
