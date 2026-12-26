"""Live HTTP queue and SQLite profile, deterministic providers, no outside requests."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import Mock, patch

from sweep_home import coordinator, network, protocol
from sweep_home._snapshot import task_id
from sweep_home.ledger import LedgerError, LimitReached
from sweep_home.local import LocalProvider
from sweep_home.resources import Gates
from sweep_home.session import Limits, Session
from sweep_home.trial import _Example, run_trial
from sweep_home.worker import Worker
from tests.consent_fixture import authorize


class QueueTest(TestCase):
    def setUp(self):
        path = Path(self.enterContext(TemporaryDirectory()))
        self.root = path / "worker"
        self.queue = coordinator.Coordinator(path / "pilot.db")
        self.queue.init()
        authorize(self, self.queue)
        self.user = self.queue.invite("worker")
        self.repo = "example/rounding"
        server = self.enterContext(coordinator.Server(self.queue, 0))
        self.url = f"http://127.0.0.1:{server.server_port}"
        self.other = network.Team(self.url, self.queue.invite("other"))
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        self.enterContext(
            patch.object(network, "HTTPSConnection", side_effect=AssertionError("external request"))
        )
        self.stop = Event()
        self.messages = []
        self.provider = Mock(spec=_Example, wraps=_Example())
        self.gates = Gates()
        self.day = self.enterContext(patch("sweep_home.ledger._utc_day", return_value="2026-12-01"))

    def new(self, daily=12000, package=2000, jobs=3):
        session = Session(
            self.url,
            self.user,
            self.repo,
            "",
            Limits(daily, package, jobs),
            self.root,
            provider=self.provider,
        )
        return Worker(session, self.gates)

    def poll(self, worker):
        return worker.poll(self.stop, self.messages.append).state

    def enqueue(self, base="a"):
        task = protocol.sample_task()
        task["base_sha"] = base * 40
        task["id"] = task_id(task)
        self.assertTrue(self.queue.enqueue(task, consent=True, license_id="MIT"))
        return task["id"]

    def test_idle_wait_until_enqueue_and_recover_exact_receipt_before_new_claim(self):
        worker = self.new(jobs=1)
        self.assertEqual(self.poll(worker), "empty")
        self.enqueue()
        send = worker.session.team.submit

        def lose(lease, result):
            send(lease, result)
            raise network.Unavailable("lost receipt")

        with patch.object(worker.session.team, "submit", side_effect=lose):
            self.assertEqual(self.poll(worker), "offline")
        self.assertEqual(self.queue.status()["pending"], 1)
        self.enqueue("b")
        restarted = self.new(jobs=1)
        self.assertEqual(self.poll(restarted), "delivered")
        self.assertEqual(self.poll(restarted), "limit")
        self.provider.generate.assert_called_once()
        self.day.return_value = "2026-12-02"
        self.assertEqual(self.poll(restarted), "delivered")
        self.assertEqual(self.queue.status()["submitted"], 2)
        self.assertEqual(restarted.session.ledger.today().tokens, 300)

    def test_budget_refusal_returns_assignment_without_spending(self):
        task = self.enqueue()
        worker = self.new(package=1999)
        self.assertEqual(self.poll(worker), "too_large")
        self.assertEqual(self.poll(worker), "empty")
        self.assertEqual(self.other.claim(self.repo)["task"]["id"], task)
        self.assertFalse(worker.session.ledger.seen(task))
        self.provider.generate.assert_not_called()

    def test_daily_counter_is_atomic_across_packages_and_apps(self):
        task = self.enqueue()
        worker = self.new(jobs=1)
        ledger = worker.session.ledger

        def count(request):
            ledger.reserve("file-job", 2000, 12000, "file", 2000)
            return 200

        self.provider.count.side_effect = count
        self.assertEqual(self.poll(worker), "too_large")
        self.assertEqual(self.poll(worker), "limit")
        self.assertEqual(ledger.today().holds, 1)
        self.assertEqual(self.other.claim(self.repo)["task"]["id"], task)
        with self.assertRaises(LimitReached):
            ledger.reserve("new", 1, 12000, "new", 2000, daily_jobs=1)
        self.provider.generate.assert_not_called()

    def test_daily_tokens_and_task_limit_survive_restart(self):
        self.enqueue()
        self.enqueue("b")
        self.assertEqual(self.poll(self.new(daily=2100)), "delivered")
        self.assertEqual(self.poll(self.new(daily=2100)), "limit")
        self.assertEqual(self.poll(self.new(jobs=1)), "limit")
        self.assertEqual(self.queue.status()["queued"], 1)
        self.assertEqual(self.poll(self.new(daily=2300)), "delivered")
        self.assertEqual(self.new().session.ledger.today().tokens, 600)

    def test_seen_assignment_goes_to_another_worker(self):
        task = self.enqueue()
        worker = self.new()
        worker.session.ledger.reserve(task, 123, 1000, "previous", 200)
        self.assertEqual(self.poll(worker), "duplicate")
        self.assertEqual(self.poll(worker), "empty")
        self.assertEqual(self.other.claim(self.repo)["task"]["id"], task)
        self.provider.count.assert_not_called()

    def test_resource_change_between_measurement_and_generation(self):
        task = self.enqueue()
        worker = self.new()
        with patch.object(self.gates, "blocked", side_effect=["busy", None, None, "busy"]):
            self.assertEqual(self.poll(worker), "waiting")
            self.assertEqual(self.queue.status()["leased"], 0)
            self.assertEqual(self.poll(worker), "paused")
        self.assertEqual(self.other.claim(self.repo)["task"]["id"], task)
        self.provider.count.assert_called_once()
        self.provider.generate.assert_not_called()

    def test_stop_during_count_returns_lease(self):
        task = self.enqueue()
        self.provider.count.side_effect = lambda *a: self.stop.set() or 200
        self.assertEqual(self.poll(self.new()), "paused")
        self.assertEqual(self.other.claim(self.repo)["task"]["id"], task)
        self.provider.generate.assert_not_called()

    def test_lost_generation_is_terminal_and_cannot_repeat(self):
        self.enqueue()
        self.provider.generate.side_effect = network.Unavailable("ambiguous response")
        worker = self.new()
        with self.assertRaisesRegex(network.TransportError, "Reservation kept"):
            self.poll(worker)
        self.assertEqual(worker.session.ledger.today().tokens, 2000)
        self.assertEqual(self.poll(self.new()), "duplicate")
        self.provider.generate.assert_called_once()

    def test_overage_halt_checked_before_claim(self):
        self.enqueue()
        worker = self.new()
        book = worker.session.ledger
        book.reserve("too-much", 2, 3, "x", 3)
        with self.assertRaises(LedgerError):
            book.settle("too-much", 4)
        with self.assertRaisesRegex(LedgerError, "halted"):
            self.poll(worker)
        self.assertEqual(self.queue.status()["leased"], 0)

    def test_service_retry_backs_off_and_a_revoked_invitation_stops(self):
        worker = self.new()
        with patch.object(worker.session.team, "claim", side_effect=network.Unavailable()):
            waits = [worker.poll(self.stop, self.messages.append).seconds for _ in range(10)]
        self.assertLess(waits[0], waits[1])
        self.assertLessEqual(max(waits), 609)
        self.queue.revoke("worker")
        with self.assertRaisesRegex(network.TransportError, "401"):
            self.poll(worker)

    def test_user_stop_interrupts_backoff_and_worker_lock_excludes_other_sessions(self):
        worker = self.new()

        def update(status, day, sent):
            self.assertEqual(status.state, "empty")
            with self.assertRaisesRegex(ValueError, "other running"):
                self.new().session.run(self.stop, self.messages.append)
            self.stop.set()

        worker.run(self.stop, self.messages.append, update)
        with self.new().session.exclusive():
            pass
        self.provider.count.assert_not_called()

    def test_model_startup_does_not_hold_work(self):
        self.enqueue()
        worker = self.new()
        worker.session.provider = LocalProvider()
        with patch("sweep_home.local.HTTPConnection") as conn:
            conn.return_value.request.side_effect = OSError()
            self.assertEqual(self.poll(worker), "model")
        self.assertEqual(self.queue.status()["leased"], 0)

    def test_repeated_delivery_waits_for_project_resume(self):
        self.enqueue()
        worker = self.new()

        def pause(request):
            self.queue.pause(self.repo)
            return _Example().generate(request)

        self.provider.generate.side_effect = pause
        self.assertEqual(self.poll(worker), "offline")
        self.queue.resume(self.repo)
        self.assertEqual(self.poll(worker), "delivered")
        self.provider.generate.assert_called_once()

    def test_retryable_release_failure_preserves_fatal_error(self):
        self.enqueue()
        worker = self.new()
        self.provider.count.side_effect = network.TransportError("Invalid key")
        with patch.object(worker.session.team, "release", side_effect=network.Unavailable()):
            with self.assertRaisesRegex(network.TransportError, "Invalid key"):
                self.poll(worker)
        self.provider.generate.assert_not_called()

    def test_declined_edit_is_metered_and_reassigned(self):
        task = self.enqueue()
        worker = self.new()
        reply = _Example().generate({})
        reply["output"][0]["content"][0]["text"] = "{}"
        self.provider.generate.return_value = reply
        self.assertEqual(self.poll(worker), "declined")
        self.assertEqual(worker.session.ledger.today().tokens, 300)
        self.assertEqual(self.poll(worker), "empty")
        self.assertEqual(self.other.claim(self.repo)["task"]["id"], task)
        self.assertEqual(self.queue.status()["submitted"], 0)

    def test_packaged_trial(self):
        self.assertEqual(run_trial()["stages"], ["empty", "delivered", "limit"])
