"""Temporary loopback coordinator, real local accounting and a simulated provider."""

import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import patch

from sweep_home import coordinator, network
from sweep_home._snapshot import task_id
from sweep_home.ledger import LedgerError, OverageError
from sweep_home.protocol import sample_task
from sweep_home.session import Limits, Session
from tests.consent_fixture import authorize

KEY = "sk-" + "p" * 40
REPO = "example/rounding"
INPUTS = 200
RESERVED = INPUTS + network.OUTPUT
CHARGED = INPUTS + 100


def response():
    edit = {
        "path": "pages.py",
        "before": "items // capacity",
        "after": "(items + capacity - 1) // capacity",
        "summary": "Count a partially filled page.",
        "risks": ["A positive capacity is required."],
    }
    return {
        "status": "completed",
        "usage": {"input_tokens": INPUTS, "output_tokens": 100, "total_tokens": CHARGED},
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": json.dumps(edit)}],
            }
        ],
    }


class SessionTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.root = Path(directory) / "client"
        self.day = self.enterContext(patch("sweep_home.ledger._utc_day", return_value="2026-12-15"))
        self.clock = self.enterContext(patch.object(coordinator, "time"))
        self.clock.time.return_value = 1_800_000_000
        self.queue = coordinator.Coordinator(Path(directory) / "operator.sqlite3")
        self.queue.init()
        authorize(self, self.queue)
        self.invite = self.queue.invite("one")
        server = self.enterContext(coordinator.Server(self.queue, 0))
        self.url = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        self.count = self.enterContext(patch.object(network.Provider, "count", return_value=INPUTS))
        self.generate = self.enterContext(
            patch.object(network.Provider, "generate", return_value=response())
        )
        self.enterContext(
            patch.object(network, "HTTPSConnection", side_effect=AssertionError("Offline test"))
        )
        self.stop = Event()
        self.logs = []
        self.task = self.enqueue(hints=["private operator hint"])

    def enqueue(self, **changes):
        task = {**sample_task(), **changes}
        task["id"] = task_id(task)
        self.assertTrue(self.queue.enqueue(task, consent=True, license_id="MIT"))
        return task

    def new(self, *, invite=None, repo=REPO, **limits):
        return Session(self.url, invite or self.invite, repo, KEY, Limits(**limits), root=self.root)

    def run_session(self, session):
        return session.run(self.stop, self.logs.append)

    def outbox(self, sql):
        with closing(sqlite3.connect(self.root / "outbox.sqlite3")) as conn:
            return conn.execute(sql).fetchall()

    def interrupt_delivery(self, *, after_acceptance):
        session = self.new()
        send = session.team.submit

        def lose_response(lease, result):
            if after_acceptance:
                send(lease, result)
            raise network.TransportError("Delivery interrupted")

        with patch.object(session.team, "submit", side_effect=lose_response):
            with self.assertRaisesRegex(network.TransportError, "interrupted"):
                self.run_session(session)
        self.assertEqual(session.ledger.usage(session.identifier), (CHARGED, CHARGED))
        rows = self.outbox("SELECT task,result,lease FROM pending")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], self.task["id"])
        return rows[0]

    def test_lost_ack_replays_exact_result_after_restart_even_after_expiry(self):
        _, raw, lease = self.interrupt_delivery(after_acceptance=True)
        self.clock.time.return_value += coordinator.LEASE_SECONDS + 1
        restarted = self.new(daily=1, session=1)
        with patch.object(restarted.team, "submit", wraps=restarted.team.submit) as send:
            self.assertEqual(self.run_session(restarted), 1)
            send.assert_called_once_with(lease, json.loads(raw))
        self.assertEqual(restarted.ledger.usage(restarted.identifier), (CHARGED, 0))
        self.assertEqual(self.outbox("SELECT task FROM pending"), [])
        self.assertEqual(self.outbox("SELECT task FROM quarantine"), [])
        self.assertEqual(self.queue.export(self.root.parent / "review"), 1)
        self.count.assert_called_once()
        self.generate.assert_called_once()

    def test_expired_unaccepted_submission_is_quarantined_and_frees_the_outbox(self):
        task, raw, _ = self.interrupt_delivery(after_acceptance=False)
        self.clock.time.return_value += coordinator.LEASE_SECONDS
        with self.assertRaisesRegex(network.SubmissionConflict, "409"):
            self.run_session(self.new())
        self.assertEqual(self.outbox("SELECT task FROM pending"), [])
        self.assertEqual(self.outbox("SELECT task,result FROM quarantine"), [(task, raw)])
        self.assertIn("quarantined", self.logs[-1])
        self.count.assert_called_once()
        self.generate.assert_called_once()
        # A different participant reclaims the expired task. The original PC can take new work.
        other = network.Team(self.url, self.queue.invite("two"))
        self.assertEqual(other.claim(REPO)["task"]["id"], task)
        self.enqueue(objective="Check the final page of a second example.")
        self.assertEqual(self.run_session(self.new()), 1)
        self.assertEqual(self.generate.call_count, 2)
        self.assertEqual(self.outbox("SELECT task FROM quarantine"), [(task,)])

    def test_quarantine_failure_rolls_back_the_pending_delete(self):
        saved = self.interrupt_delivery(after_acceptance=False)
        self.clock.time.return_value += coordinator.LEASE_SECONDS
        self.outbox(
            "CREATE TRIGGER reject BEFORE INSERT ON quarantine BEGIN "
            "SELECT RAISE(ABORT, 'storage failure'); END"
        )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "storage failure"):
            self.run_session(self.new())
        self.assertEqual(self.outbox("SELECT task,result,lease FROM pending"), [saved])
        self.generate.assert_called_once()

    def test_409_only_quarantines_a_coordinator_submission(self):
        for base, path in ((network.OPENAI, "/v1/responses"), ("https://pilot.example", "/claim")):
            with self.subTest(path=path), patch.object(network, "HTTPSConnection") as connection:
                conn = connection.return_value
                conn.getresponse.return_value.__enter__.return_value.status = 409
                with self.assertRaises(network.TransportError) as error:
                    network.post(base, path, "unused", {})
                self.assertNotIsInstance(error.exception, network.SubmissionConflict)

    def test_pending_proposal_cannot_cross_invitations_or_repositories(self):
        saved = self.interrupt_delivery(after_acceptance=False)
        self.assertEqual(self.run_session(self.new(invite=self.queue.invite("two"))), 0)
        self.assertEqual(self.run_session(self.new(repo="example/other")), 0)
        self.assertEqual(self.outbox("SELECT task,result,lease FROM pending"), [saved])
        self.assertEqual(self.run_session(self.new()), 1)
        self.generate.assert_called_once()

    def test_reserve_before_generation_and_minimize_data_sent_or_stored(self):
        session = self.new()

        def generate(request):
            self.assertEqual(session.ledger.usage(session.identifier), (RESERVED, RESERVED))
            self.assertEqual(request, self.count.call_args.args[0])
            data = json.loads(request["input"])
            self.assertEqual(set(data), {"repository", "kind", "objective", "target", "files"})
            self.assertEqual(data["files"], {"pages.py": self.task["files"][0]["content"]})
            for secret in (KEY, self.invite, self.url, "private operator hint", self.task["id"]):
                self.assertNotIn(secret, json.dumps(request))
            return response()

        self.generate.side_effect = generate
        self.assertEqual(self.run_session(session), 1)
        self.assertEqual(session.ledger.usage(session.identifier), (CHARGED, CHARGED))
        for secret in (KEY, self.invite):
            self.assertNotIn(secret, str(self.logs))
            for file in self.root.glob("*.sqlite3"):
                self.assertNotIn(secret.encode(), file.read_bytes())
        with self.assertRaisesRegex(ValueError, "ended"):
            self.run_session(session)
        self.generate.assert_called_once()

    def test_session_cap_blocks_second_generation_and_keeps_new_task_available(self):
        second = self.enqueue(objective="Count the final page.")
        first = self.new(jobs=2, session=RESERVED + CHARGED - 1)
        with self.assertRaisesRegex(LedgerError, "session token limit"):
            self.run_session(first)
        self.assertFalse(first.ledger.seen(second["id"]))
        self.assertEqual(self.count.call_count, 2)
        self.generate.assert_called_once()
        self.assertEqual(self.run_session(self.new()), 1)
        self.assertEqual(self.generate.call_count, 2)

    def test_daily_cap_survives_restart_and_resets_at_utc_midnight(self):
        self.enqueue(objective="A second task in the same day.")
        limit = RESERVED + CHARGED - 1
        self.assertEqual(self.run_session(self.new(daily=limit, session=limit)), 1)
        with self.assertRaisesRegex(LedgerError, "daily token limit"):
            self.run_session(self.new(daily=limit, session=limit))
        self.generate.assert_called_once()
        self.day.return_value = "2026-12-16"
        self.assertEqual(self.run_session(self.new(daily=limit, session=limit)), 1)
        self.assertEqual(self.generate.call_count, 2)

    def test_bad_input_counts_and_stop_before_generation_leave_no_reservation(self):
        for invalid in (None, 0, -1, True, 1.0, "100", 200001):
            self.count.return_value = invalid
            with self.subTest(value=invalid), self.assertRaisesRegex(ValueError, "Input tokens"):
                self.run_session(self.new())
        self.count.side_effect = lambda request: self.stop.set() or INPUTS
        session = self.new()
        self.assertEqual(self.run_session(session), 0)
        self.assertFalse(session.ledger.seen(self.task["id"]))
        self.generate.assert_not_called()

    def test_foreign_assignment_and_insufficient_budget_make_no_provider_calls(self):
        too_low = self.new(session=network.OUTPUT)
        with patch.object(too_low.team, "claim") as claim:
            self.assertEqual(self.run_session(too_low), 0)
            claim.assert_not_called()
        other = self.new(repo="example/other")
        with patch.object(other.team, "claim", return_value={"task": self.task, "lease": "x" * 43}):
            with self.assertRaisesRegex(ValueError, "another repository"):
                self.run_session(other)
        self.count.assert_not_called()
        self.generate.assert_not_called()

    def test_unknown_generation_cost_keeps_reservation_and_prevents_paid_retry(self):
        self.generate.side_effect = network.TransportError("No response")
        original = self.new()
        with self.assertRaises(network.TransportError):
            self.run_session(original)
        restarted = self.new()
        self.assertEqual(restarted.ledger.usage(original.identifier), (RESERVED, RESERVED))
        with self.assertRaisesRegex(ValueError, "Already attempted"):
            self.run_session(restarted)
        self.count.assert_called_once()
        self.generate.assert_called_once()
        self.assertEqual(self.outbox("SELECT task FROM pending"), [])

    def test_rejected_edit_is_charged_once_and_never_submitted(self):
        self.generate.return_value = dict(response(), status="incomplete")
        session = self.new()
        with patch.object(session.team, "submit") as submit:
            with self.assertRaisesRegex(ValueError, "complete edit"):
                self.run_session(session)
            submit.assert_not_called()
        self.assertEqual(session.ledger.usage(session.identifier), (CHARGED, CHARGED))
        with self.assertRaisesRegex(ValueError, "Already attempted"):
            self.run_session(self.new())
        self.generate.assert_called_once()

    def test_excess_usage_is_charged_and_stops_submission(self):
        self.generate.return_value["usage"] = {
            "input_tokens": INPUTS,
            "output_tokens": network.OUTPUT + 1,
            "total_tokens": RESERVED + 1,
        }
        session = self.new()
        with patch.object(session.team, "submit") as submit:
            with self.assertRaises(OverageError):
                self.run_session(session)
            submit.assert_not_called()
        self.assertEqual(session.ledger.usage(session.identifier), (RESERVED + 1, RESERVED + 1))
