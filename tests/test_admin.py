import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sweep_home import coordinator as c
from sweep_home import protocol, verify
from sweep_home._snapshot import task_id
from tests.consent_fixture import authorize


class AdminTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "queue.sqlite3"
        self.queue = c.Coordinator(self.path)
        self.queue.init()
        authorize(self, self.queue, "elsewhere/project")
        self.key = self.queue.invite("proposer")
        self.task = protocol.sample_task()
        self.repo = self.task["repository"]
        self.identifier = self.task["id"]
        self.report = self.root / "evidence.json"
        self.regression = self.root / "reviewer.py"

    def cli(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(c.main(["--db", str(self.path), *map(str, args)]), 0)
        return output.getvalue().strip()

    def enqueue(self, task):
        self.queue.enqueue(task, consent=True, license_id="MIT")

    def submit(self, task):
        self.enqueue(task)
        lease = self.queue.request(self.key, "/claim", {"repository": task["repository"]})["lease"]
        result = dict(protocol.sample_result(), task_id=task["id"], repository=task["repository"])
        self.queue.request(self.key, "/submit", {"lease": lease, "result": result})

    def export_for_review(self):
        self.submit(self.task)
        directory = self.root / "for-review"
        self.queue.export(directory)
        folder = directory / self.identifier
        task, result = [(folder / name).read_bytes() for name in ("task.json", "result.json")]
        self.regression.write_bytes(protocol.SAMPLE_REGRESSION)
        responses = iter(((1, b"EXPECTED-FAIL\n"), (0, b"EXPECTED-PASS\n")))

        def fake_process(command, **kwargs):
            code, out = next(responses) if "start" in command else (0, b"")
            return verify._Execution("completed", code, out)

        # Exercise the actual verifier report format without running Docker.
        with (
            patch.object(verify, "_docker_host", return_value="unix:///tmp/fake.sock"),
            patch.object(verify, "_image", return_value=("sha256:" + "a" * 64, "linux", "amd64")),
            patch.object(verify, "_bounded_process", side_effect=fake_process),
        ):
            report = verify.verify(
                json.loads(task), json.loads(result), self.regression.read_bytes(), inputs=(task, result)
            )
        self.assertTrue(report["verified"])
        self.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report

    def approve(self, reviewer="independent"):
        self.queue.review(
            self.identifier,
            reviewer=reviewer,
            verdict="approved",
            report=self.report,
            regression=self.regression,
        )

    def test_v1_upgrade_preserves_accepted_work_keys_and_leases_and_refuses_other_databases(self):
        self.submit(self.task)
        second = dict(self.task, objective="Check another case")
        second["id"] = task_id(second)
        self.enqueue(second)
        claim = {"repository": self.repo}
        active = self.queue.request(self.key, "/claim", claim)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(
                "DROP TABLE grants; DROP TABLE withdrawn; DROP TABLE reviews; DROP TABLE paused; DROP TABLE exclusions; PRAGMA user_version=1;"
            )
            # A failed first transaction cannot partially migrate the database.
            with self.assertRaises(PermissionError):
                self.queue.request("wrong", "/claim", claim)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(json.loads(self.cli("status"))["pending"], 1)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
            with self.assertRaises(c.RepositoryPaused):
                self.queue.request(self.key, "/claim", claim)
            self.assertEqual(self.queue.export(self.root / "blocked"), 0)
            authorize(self, self.queue)
            self.assertEqual(self.queue.request(self.key, "/claim", claim), active)
            self.assertEqual(self.queue.export(self.root / "existing"), 1)
            for app, version in ((c.APP_ID, 99), (0, 1)):
                db.executescript(f"PRAGMA application_id={app}; PRAGMA user_version={version};")
                with self.assertRaises(ValueError):
                    self.queue.status()
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], version)

    def test_status_pause_and_resume_without_losing_exports_or_disclosing_identity(self):
        self.cli("pause", self.repo.upper())
        with self.assertRaises(c.RepositoryPaused):
            self.enqueue(self.task)
        self.cli("resume", self.repo)
        self.submit(self.task)
        other = dict(self.task, repository="elsewhere/project")
        other["id"] = task_id(other)
        self.submit(other)
        self.cli("pause", self.repo.upper())
        raw = self.cli("status")
        for secret in (self.key, "proposer", self.repo, self.identifier):
            self.assertNotIn(secret, raw)
        self.assertEqual(
            json.loads(raw),
            {
                "members": 1,
                "paused_repositories": 1,
                "paused_tasks": 1,
                "queued": 0,
                "leased": 0,
                "submitted": 2,
                "awaiting_export": 1,
                "pending": 2,
                "approved": 0,
                "rejected": 0,
            },
        )
        self.assertEqual(self.queue.export(self.root / "first"), 1)
        self.assertFalse((self.root / "first" / self.identifier).exists())
        self.assertEqual(self.queue.export(self.root / "all", all_results=True), 1)
        self.assertFalse((self.root / "all" / self.identifier).exists())
        self.cli("resume", self.repo)
        self.assertEqual(self.queue.export(self.root / "held"), 1)
        self.assertTrue((self.root / "held" / self.identifier).exists())
        self.assertEqual(self.queue.status()["awaiting_export"], 0)
        self.queue.revoke("proposer")
        self.assertEqual(self.queue.status()["members"], 0)

    def test_review_requires_export_and_rejection_is_final(self):
        self.submit(self.task)
        with self.assertRaisesRegex(ValueError, "exported"):
            self.queue.review(self.identifier, reviewer="maya", verdict="rejected")
        self.queue.export(self.root / "original")
        with self.assertRaisesRegex(ValueError, "own"):
            self.queue.review(self.identifier, reviewer="PROPOSER", verdict="rejected")
        self.cli("review", self.identifier, "--reviewer", "maya", "--verdict", "rejected")
        with self.assertRaisesRegex(ValueError, "already"):
            self.queue.review(self.identifier, reviewer="other", verdict="rejected")
        self.assertEqual(self.queue.status()["rejected"], 1)
        self.assertEqual(self.queue.status()["pending"], 0)
        self.cli("export", self.root / "again", "--all")
        folder = self.root / "again" / self.identifier
        self.assertEqual(json.loads((folder / "review.json").read_bytes())["state"], "rejected")
        self.assertFalse((folder / "report.json").exists())

    def test_approval_export_with_exact_report_and_independent_reviewer(self):
        self.export_for_review()
        self.queue.revoke("proposer")
        with self.assertRaisesRegex(ValueError, "own"):
            self.approve("PROPOSER")
        with self.assertRaises(ValueError):
            self.approve("invalid name")
        self.queue.pause(self.repo)
        with self.assertRaises(c.RepositoryPaused):
            self.approve()
        self.queue.resume(self.repo)
        self.cli(
            "review",
            self.identifier,
            "--reviewer",
            "maya",
            "--verdict",
            "approved",
            "--report",
            self.report,
            "--regression",
            self.regression,
        )
        status = json.loads(self.cli("status"))
        self.assertEqual((status["approved"], status["pending"]), (1, 0))
        self.cli("export", self.root / "final", "--all")
        folder = self.root / "final" / self.identifier
        metadata = json.loads((folder / "review.json").read_bytes())
        self.assertEqual(metadata["reviewer"], "maya")
        self.assertEqual(metadata["state"], "approved")
        self.assertEqual(metadata["participant"], "proposer")
        self.assertEqual(metadata["report_sha256"], sha256(self.report.read_bytes()).hexdigest())
        self.assertEqual((folder / "report.json").read_bytes(), self.report.read_bytes())

    def test_approval_rejects_missing_mismatched_and_incomplete_evidence(self):
        report = self.export_for_review()
        for evidence in ({}, {"report": self.report}, {"regression": self.regression}):
            with self.assertRaises(ValueError):
                self.queue.review(self.identifier, reviewer="maya", verdict="approved", **evidence)
        self.regression.write_bytes(b"# changed\n")
        with self.assertRaises(ValueError):
            self.approve()
        self.regression.write_bytes(protocol.SAMPLE_REGRESSION)
        for raw in (
            b'{"verified":true}',
            b" " * (protocol.MAX_PACKET + 1),
            b'{"verified":true,' + json.dumps(report).encode()[1:],
        ):
            self.report.write_bytes(raw)
            with self.assertRaises(ValueError):
                self.approve()
        for field, value in (
            ("verified", 1),
            ("unexpected", "unexpected"),
            ("task_id", "other"),
            ("base_sha", "f" * 40),
            ("repository", "other/project"),
            ("image", "latest"),
            ("image_id", "other"),
            ("architecture", "bad"),
            ("os", "windows"),
            ("before.exit_code", True),
            ("before.cleanup_completed", False),
            ("before.expected_marker", "EXPECTED-PASS"),
            ("before.marker_matched", False),
            ("after.exit_code", 1),
            ("after.verified", False),
            ("after.state", "timeout"),
            *((f"sha256.{name}", "0" * 64) for name in report["sha256"]),
        ):
            invalid = deepcopy(report)
            node, _, key = field.rpartition(".")
            (invalid[node] if node else invalid)[key] = value
            self.report.write_bytes(protocol.encode(invalid))
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.approve()
        self.assertEqual(self.queue.status()["pending"], 1)
