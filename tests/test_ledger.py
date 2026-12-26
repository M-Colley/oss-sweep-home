import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from sweep_home.ledger import Ledger, LedgerError, OverageError


class LedgerTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state" / "ledger.sqlite3"
        day = patch("sweep_home.ledger._utc_day", return_value="2026-12-15")
        self.day = day.start()
        self.addCleanup(day.stop)
        self.ledger = Ledger(self.path)

    def test_preflight_cancellation_only_removes_own_unsettled_hold(self):
        self.ledger.reserve("task", 50, 80, "first", 50)
        with self.assertRaises(LedgerError):
            self.ledger.cancel_unstarted("task", "second")
        self.assertTrue(self.ledger.seen("task"))
        self.ledger.cancel_unstarted("task", "first")
        self.assertEqual(self.ledger.today().attempts, 0)
        self.ledger.reserve("task", 50, 80, "second", 50)
        self.ledger.settle("task", 0)
        with self.assertRaises(LedgerError):
            self.ledger.cancel_unstarted("task", "second")
        self.assertTrue(self.ledger.seen("task"))
        self.assertEqual(self.ledger.today().attempts, 1)

    def test_reservations_count_toward_both_limits(self):
        self.ledger.reserve("first", 50, 80, "one", 50)
        with self.assertRaisesRegex(LedgerError, "session token limit"):
            self.ledger.reserve("second", 1, 80, "one", 50)
        with self.assertRaisesRegex(LedgerError, "daily token limit"):
            self.ledger.reserve("second", 31, 80, "two", 80)
        self.assertFalse(self.ledger.seen("second"))
        self.ledger.reserve("second", 30, 80, "two", 80)
        self.assertEqual(self.ledger.usage("one"), (80, 50))
        self.assertEqual(self.ledger.usage("two"), (80, 30))

    def test_settlement_releases_the_difference_exactly_once(self):
        self.ledger.reserve("first", 80, 80, "one", 80)
        self.ledger.settle("first", 25)
        self.assertEqual(self.ledger.usage("one"), (25, 25))
        with self.assertRaisesRegex(LedgerError, "already been settled"):
            self.ledger.settle("first", 0)
        self.ledger.reserve("second", 55, 80, "one", 80)
        self.ledger.settle("second", 0)
        self.assertEqual(self.ledger.usage("one"), (25, 25))
        self.assertTrue(self.ledger.seen("second"))
        with self.assertRaisesRegex(LedgerError, "already has a reservation or charge"):
            self.ledger.reserve("second", 1, 80, "one", 80)
        with self.assertRaisesRegex(LedgerError, "no reservation"):
            self.ledger.settle("unknown", 0)

    def test_utc_rollover_resets_day_but_keeps_session_usage_and_identity(self):
        self.ledger.reserve("yesterday", 80, 80, "continuing", 100)
        self.day.return_value = "2026-12-16"
        self.assertEqual(self.ledger.usage("continuing"), (0, 80))
        with self.assertRaisesRegex(LedgerError, "already has a reservation or charge"):
            self.ledger.reserve("yesterday", 5, 80, "new", 80)
        with self.assertRaisesRegex(LedgerError, "session token limit"):
            self.ledger.reserve("today", 21, 80, "continuing", 100)
        self.ledger.reserve("today", 20, 80, "continuing", 100)
        self.ledger.settle("yesterday", 70)
        self.assertEqual(self.ledger.usage("continuing"), (20, 90))
        self.assertEqual(self.ledger.usage("new"), (20, 0))

    def test_provider_overage_records_full_usage_and_halts_future_reservations(self):
        maximum = 2**63 - 1
        self.ledger.reserve("prior", maximum - 4, maximum, "one", maximum)
        self.ledger.reserve("overage", 4, maximum, "one", maximum)
        with self.assertRaisesRegex(OverageError, "full charge was recorded"):
            self.ledger.settle("overage", 12)
        reopened = Ledger(self.path)
        self.assertEqual(reopened.usage("one"), (maximum + 8, maximum + 8))
        # Already-running tasks can report their usage after the halt.
        reopened.settle("prior", 0)
        self.assertEqual(reopened.usage("one"), (12, 12))
        self.day.return_value = "2026-12-16"
        with self.assertRaisesRegex(LedgerError, "halted after a provider overage"):
            reopened.reserve("new", 1, maximum, "next", maximum)
        self.assertFalse(reopened.seen("new"))

    def test_process_exit_keeps_ambiguous_reservation(self):
        code = """
import os
from pathlib import Path
import sys
from sweep_home import ledger

ledger._utc_day = lambda: sys.argv[2]
ledger.Ledger(Path(sys.argv[1])).reserve("crashed", 60, 100, "one", 100)
os._exit(4)
"""
        result = subprocess.run(
            [sys.executable, "-c", code, str(self.path), self.day.return_value],
            cwd=Path(__file__).resolve().parents[1],
            check=False,
            timeout=10,
            capture_output=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 4, result.stderr.decode(errors="replace"))
        reopened = Ledger(self.path)
        self.assertTrue(reopened.seen("crashed"))
        self.assertEqual(reopened.usage("one"), (60, 60))
        with self.assertRaisesRegex(LedgerError, "daily token limit"):
            reopened.reserve("different", 41, 100, "two", 100)

    def test_concurrent_starts_cannot_exceed_the_limit(self):
        ready = Barrier(2, timeout=5)

        def start(task_id):
            instance = Ledger(self.path)
            ready.wait()
            try:
                instance.reserve(task_id, 60, 100, "same", 100)
            except LedgerError as error:
                return str(error)
            return "reserved"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(start, ("first", "second")))
        self.assertEqual(results.count("reserved"), 1)
        self.assertEqual(results.count("The reservation exceeds the daily token limit."), 1)
        self.assertEqual(self.ledger.usage("same"), (60, 60))

    def test_concurrent_duplicate_claims_allow_only_one_reservation(self):
        ready = Barrier(2, timeout=5)

        def start(session_id):
            instance = Ledger(self.path)
            ready.wait()
            try:
                instance.reserve("duplicate", 30, 100, session_id, 100)
            except LedgerError as error:
                return str(error)
            return "reserved"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(start, ("one", "two")))
        self.assertEqual(results.count("reserved"), 1)
        self.assertEqual(results.count("This task already has a reservation or charge."), 1)
        daily, one = self.ledger.usage("one")
        _, two = self.ledger.usage("two")
        self.assertEqual(daily, 30)
        self.assertEqual(sorted([one, two]), [0, 30])

    def test_invalid_values_do_not_change_accounting(self):
        for task, tokens, daily, session, session_limit in (
            ("", 1, 10, "one", 10),
            ("task", 0, 10, "one", 10),
            ("task", True, 10, "one", 10),
            ("task", 1, -1, "one", 10),
            ("task", 1, 10, "one", "10"),
            ("task", 1, 10, " ", 10),
        ):
            with self.subTest(
                task=task, tokens=tokens, daily=daily, session=session, limit=session_limit
            ):
                with self.assertRaises(LedgerError):
                    self.ledger.reserve(task, tokens, daily, session, session_limit)
        self.assertEqual(self.ledger.usage("one"), (0, 0))
        self.ledger.reserve("task", 1, 10, "one", 10)
        with self.assertRaises(LedgerError):
            self.ledger.settle("task", -1)
        self.assertEqual(self.ledger.usage("one"), (1, 1))


if __name__ == "__main__":
    unittest.main()
