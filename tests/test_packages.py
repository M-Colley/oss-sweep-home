import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import Mock, patch

from sweep_home import _snapshot, consent, coordinator, network, packages, protocol
from sweep_home.ledger import Ledger, LedgerError, OverageError
from tests.consent_fixture import comment


def reply():
    edit = {
        "path": "pages.py",
        "before": "items // capacity",
        "after": "(items + capacity - 1) // capacity",
        "summary": "Count the last partial page. Eleven items at ten per page now require two pages.",
        "risks": ["Assumes a positive capacity and a nonnegative item count."],
    }
    return {
        "status": "completed",
        "usage": {"input_tokens": 200, "output_tokens": 100, "total_tokens": 300},
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": json.dumps(edit)}],
            }
        ],
    }


class PackageTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name)
        self.root = directory / "state"
        self.source = directory / "task.json"
        self.dest = directory / "result.json"
        self.task = protocol.sample_task()
        self.source.write_bytes(protocol.encode(self.task))
        self.provider = Mock(spec=network.Provider)
        self.provider.count.return_value = 200
        self.provider.generate.return_value = reply()
        self.logs = []

    def run_task(self, limit=6000, daily=12000, **kwargs):
        return packages.run_package(
            self.source,
            self.dest,
            self.provider,
            limit,
            daily,
            self.logs.append,
            root=self.root,
            **kwargs,
        )

    def ledger(self):
        return Ledger(self.root / "budget.sqlite3")

    def rewrite(self, **fields):
        task = {**self.task, **fields}
        task["id"] = _snapshot.task_id(task)
        self.source.write_bytes(protocol.encode(task))
        return task

    def test_round_trip_exact_budget_and_duplicate_after_restart(self):
        self.assertEqual(packages.load_package(self.source), self.task)
        result = self.run_task(limit=200 + network.OUTPUT, expected_task_id=self.task["id"])
        self.assertEqual(result, protocol.sample_result())
        self.assertEqual(json.loads(self.dest.read_bytes()), result)
        self.assertEqual(self.ledger().usage("other"), (300, 0))
        self.assertNotIn(self.task["objective"], " ".join(self.logs))
        self.dest = self.dest.with_name("another.json")
        with self.assertRaisesRegex(ValueError, "Already attempted"):
            self.run_task()
        self.provider.count.assert_called_once_with(network.request_for(self.task))
        self.provider.generate.assert_called_once_with(network.request_for(self.task))
        self.assertFalse(self.dest.exists())

    def test_unsafe_input_before_count(self):
        valid = self.source.read_bytes()
        for raw in (
            b'{"license":"MIT",' + valid[1:],
            b"\xff",
            b"[" * 1500,
            b"null",
            valid + b" " * (1024 * 1024),
            valid.replace(b"items //", b"items /"),
        ):
            with self.subTest(prefix=raw[:12]), self.assertRaises(ValueError):
                self.source.write_bytes(raw)
                self.run_task()
        self.assertFalse(self.root.exists())
        self.provider.count.assert_not_called()

    def test_ineligible_snapshot_even_with_valid_hashes(self):
        queue = coordinator.Coordinator(self.source.parent / "queue.sqlite3")
        queue.init()
        issue = {
            "number": 123,
            "url": "https://github.com/example/rounding/issues/123",
            "title": "Missing page",
            "state": "closed",
            "body": "",
            "body_truncated": False,
            "updated_at": "2026-01-01T10:00:00Z",
            "labels": [],
            "comments": [],
            "comments_total": 0,
            "comments_complete": True,
        }
        for fields in (
            {"issue": issue},
            {"license": "GPL-3.0-only"},
            {"license": "NOASSERTION"},
            {"license": None},
            {"repository_url": "https://gitlab.com/example/rounding"},
            {"hints": ["Has_Pull_Requests = False"]},
            {"hints": ["Pull requests are turned off"]},
            {"hints": ["collaborators_only"]},
            {"hints": ["unrecognized pull_request_creation_policy"]},
        ):
            with self.subTest(fields=fields):
                task = self.rewrite(**fields)
                with self.assertRaises(ValueError):
                    self.run_task()
                with self.assertRaises(ValueError):
                    queue.enqueue(task, consent=True, license_id=task["license"])
        self.provider.count.assert_not_called()
        self.rewrite(issue={**issue, "state": "open"}, license="BSD-3-Clause")
        self.assertEqual(packages.load_package(self.source)["issue"]["state"], "open")

    def test_replacement_after_preview_rejected_and_after_count_ignored(self):
        expected = packages.load_package(self.source)["id"]
        self.rewrite(objective="Unexpected replacement")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.run_task(expected_task_id=expected)
        self.provider.count.assert_not_called()
        self.rewrite()

        def swap(request):
            self.rewrite(objective="Another replacement")
            return 200

        self.provider.count.side_effect = swap
        self.assertEqual(self.run_task(expected_task_id=expected), protocol.sample_result())
        self.provider.generate.assert_called_once_with(network.request_for(self.task))

    def test_no_overwrites_or_spending_on_invalid_destination(self):
        self.dest.write_bytes(b"untouched")
        with self.assertRaises(FileExistsError):
            self.run_task()
        self.assertEqual(self.dest.read_bytes(), b"untouched")
        self.dest = self.root / "missing" / "result.json"
        with self.assertRaises(FileNotFoundError):
            self.run_task()
        self.provider.count.assert_not_called()

    def test_competing_file_preserved_and_proposal_recovered(self):
        def competing_writer(request):
            self.dest.write_bytes(b"another program")
            return reply()

        self.provider.generate.side_effect = competing_writer
        with self.assertRaisesRegex(ValueError, "saved locally"):
            self.run_task()
        self.assertEqual(self.dest.read_bytes(), b"another program")
        self.dest = self.dest.with_name("recovered.json")
        self.assertEqual(self.run_task(), protocol.sample_result())
        self.assertEqual(json.loads(self.dest.read_bytes()), protocol.sample_result())
        self.provider.generate.assert_called_once()
        self.provider.count.assert_called_once()
        self.assertEqual(self.ledger().usage("any"), (300, 0))

    def test_invalid_limits_and_counts_never_reserve(self):
        for limit in (True, 0, 12001, network.OUTPUT):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                self.run_task(limit=limit)
        self.provider.count.assert_not_called()
        for count in (True, 0, None, 200001):
            self.provider.count.return_value = count
            with self.subTest(count=count), self.assertRaises(ValueError):
                self.run_task()
        self.assertFalse(self.ledger().seen(self.task["id"]))
        self.provider.generate.assert_not_called()

    def test_package_limit_and_shared_daily_limit(self):
        required = 200 + network.OUTPUT
        with self.assertRaisesRegex(LedgerError, "session"):
            self.run_task(limit=required - 1)
        ledger = self.ledger()
        ledger.reserve("team-task", 1, 12000, "team-session", 6000)
        with self.assertRaisesRegex(LedgerError, "daily"):
            self.run_task(limit=required, daily=required)
        self.provider.generate.assert_not_called()
        self.assertFalse(ledger.seen(self.task["id"]))
        self.run_task(limit=required, daily=required + 1)
        self.assertEqual(ledger.usage("team-session"), (301, 1))

    def test_uncertain_charge_survives_restart(self):
        def timeout(request):
            self.assertEqual(self.ledger().usage("any"), (network.OUTPUT + 200, 0))
            raise TimeoutError

        self.provider.generate.side_effect = timeout
        with self.assertRaises(TimeoutError):
            self.run_task()
        with self.assertRaisesRegex(ValueError, "Already attempted"):
            self.run_task()
        self.provider.generate.assert_called_once()
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.ledger().usage("any"), (network.OUTPUT + 200, 0))

    def test_invalid_usage_held_and_invalid_edit_charged_once(self):
        self.provider.generate.return_value = {}
        with self.assertRaisesRegex(ValueError, "Unknown provider usage"):
            self.run_task()
        self.enterContext(patch.object(consent, "_read_github", return_value=comment()))
        self.enterContext(patch.dict("os.environ", {"OSS_SWEEP_HOME_CONSENT": comment()["html_url"]}))
        self.rewrite(objective="A second task")
        self.provider.generate.return_value = {**reply(), "output": []}
        with self.assertRaisesRegex(ValueError, "no complete edit"):
            self.run_task()
        with self.assertRaisesRegex(ValueError, "Already attempted"):
            self.run_task()
        self.assertEqual(self.ledger().usage("other"), (network.OUTPUT + 500, 0))
        self.assertFalse(self.dest.exists())

    def test_overage_halts_further_requests(self):
        self.provider.generate.return_value["usage"] = {
            "input_tokens": 200,
            "output_tokens": network.OUTPUT + 1,
            "total_tokens": network.OUTPUT + 201,
        }
        with self.assertRaises(OverageError):
            self.run_task()
        self.enterContext(patch.object(consent, "_read_github", return_value=comment()))
        self.enterContext(patch.dict("os.environ", {"OSS_SWEEP_HOME_CONSENT": comment()["html_url"]}))
        self.rewrite(objective="A second task")
        with self.assertRaisesRegex(LedgerError, "halted"):
            self.run_task()
        self.provider.generate.assert_called_once()
        self.assertFalse(self.dest.exists())

    def test_concurrent_starts_allow_one_generation(self):
        barrier = Barrier(2, timeout=10)

        def count(request):
            barrier.wait()
            return 200

        self.provider.count.side_effect = count
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(self.run_task) for _ in range(2)]
        self.assertCountEqual([type(f.exception()) for f in futures], [type(None), LedgerError])
        self.provider.generate.assert_called_once()
        self.assertEqual(self.ledger().usage("other"), (300, 0))

    def test_cli_offline_sample_and_pinned_key_prompt(self):
        key = "sk-private-key-for-test-only"
        self.source.unlink()
        output = StringIO()
        argv = ["run", str(self.source), str(self.dest), "--provider", "openai", "--task-id"]
        with (
            redirect_stdout(output),
            redirect_stderr(output),
            patch.object(packages, "state_root", return_value=self.root),
            patch.object(packages, "getpass", return_value=key) as prompt,
            patch.object(network, "Provider", return_value=self.provider) as provider,
        ):
            self.assertEqual(packages.main(["sample", str(self.source)]), 0)
            self.assertEqual(packages.main(["sample", str(self.source)]), 2)
            self.assertEqual(packages.main([*argv, "wrong-id"]), 2)
            prompt.assert_not_called()
            self.assertEqual(packages.main([*argv, self.task["id"]]), 0)
        prompt.assert_called_once()
        provider.assert_called_once_with(key)
        self.assertNotIn(key, output.getvalue())
        self.assertEqual(json.loads(self.dest.read_bytes()), protocol.sample_result())

    def test_cli_defaults_to_local_without_secrets_or_cloud(self):
        with (
            redirect_stdout(StringIO()),
            patch.object(packages, "state_root", return_value=self.root),
            patch.object(packages, "getpass") as prompt,
            patch.object(network, "Provider") as cloud,
            patch("sweep_home.local.LocalProvider", return_value=self.provider),
        ):
            self.assertEqual(packages.main(["run", str(self.source), str(self.dest)]), 0)
        prompt.assert_not_called()
        cloud.assert_not_called()
        self.assertEqual(json.loads(self.dest.read_bytes()), protocol.sample_result())

    def test_cli_refuses_visible_secret_input(self):
        with (
            redirect_stdout(StringIO()),
            redirect_stderr(StringIO()),
            patch.object(packages, "state_root", return_value=self.root),
            patch.object(packages, "getpass", side_effect=packages.GetPassWarning),
            patch.object(network, "Provider") as cloud,
        ):
            self.assertEqual(
                packages.main(["run", str(self.source), str(self.dest), "--provider", "openai"]), 2
            )
        cloud.assert_not_called()
        self.assertFalse(self.dest.exists())
