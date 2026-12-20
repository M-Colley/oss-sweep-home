import json
import os
import sys
from contextlib import redirect_stdout
from hashlib import sha1, sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase, skipUnless
from unittest.mock import patch

from sweep_home import coordinator, protocol, trial, verify
from sweep_home.resources import Gates
from sweep_home.session import Limits, Session
from sweep_home.worker import Worker

REVIEWER = protocol.SAMPLE_REGRESSION
IMAGE_ID = "sha256:" + "a" * 64


class SnapshotTests(TestCase):
    def test_exact_edit_including_multiple_hunks_and_a_diff_like_content_line(self):
        task = protocol.sample_task()
        result = protocol.sample_result()
        old, new = verify._snapshots(task, result)
        self.assertEqual(old["pages.py"], task["files"][0]["content"])
        self.assertIn("(items + capacity - 1) // capacity", new["pages.py"])

        original = "first\n" + "middle\n" * 12 + "last\n"
        data = original.encode()
        sha = sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        task["files"] = [{"path": "pages.py", "content": original, "blob_sha": sha}]
        task["id"] = protocol.oss.task_id(task)
        result["task_id"] = task["id"]
        result["proposal"]["unified_diff"] = (
            "diff --git a/pages.py b/pages.py\nindex abcdef1..abcdef2 100644\n"
            "--- a/pages.py\n+++ b/pages.py\n"
            "@@ -1 +1 @@\n-first\n+++ b/content\n@@ -14 +14 @@\n-last\n+end\n"
        )
        self.assertEqual(
            verify._snapshots(task, result)[1]["pages.py"],
            original.replace("first", "++ b/content").replace("last", "end"),
        )

    def test_wrong_baseline_is_rejected_before_docker(self):
        task = protocol.sample_task()
        result = protocol.sample_result()
        result["base_sha"] = "b" * 40
        with patch.object(verify, "_docker_host") as docker, self.assertRaises(ValueError):
            verify.verify(task, result, REVIEWER)
        docker.assert_not_called()


class PhaseTests(TestCase):
    def run_phase(self, observation):
        seen = []

        def run(command, **options):
            seen.append((command, options))
            if command[1] == "start":
                return observation
            return verify._Execution("completed", 0, b"")

        with patch.object(verify, "_bounded_process", side_effect=run):
            evidence = verify._phase(["docker"], IMAGE_ID, b"{}", 2, 1, "EXPECTED-FAIL", "EXPECTED-PASS")
        return evidence, seen

    def test_sandbox_arguments_and_stdin_transfer(self):
        evidence, commands = self.run_phase(verify._Execution("completed", 1, b"EXPECTED-FAIL\n"))
        self.assertTrue(evidence["verified"])
        create, start, remove = [command for command, _ in commands]
        for option, value in (
            ("--pull", "never"),
            ("--network", "none"),
            ("--cap-drop", "ALL"),
            ("--security-opt", "no-new-privileges=true"),
            ("--user", "65534:65534"),
        ):
            self.assertEqual(create[create.index(option) + 1], value)
        for option in ("--read-only", "--pids-limit", "--memory", "--cpus", "--tmpfs"):
            self.assertIn(option, create)
        self.assertNotIn("--mount", create)
        self.assertNotIn("--volume", create)
        self.assertEqual(commands[1][1], {"payload": b"{}", "timeout": 2})
        self.assertEqual(remove, ["docker", "rm", "--force", start[-1]])

    def test_timeout_and_output_limit_force_cleanup(self):
        for state in ("timeout", "output_limit"):
            evidence, commands = self.run_phase(verify._Execution(state, 1, b"EXPECTED-FAIL\n"))
            self.assertFalse(evidence["verified"])
            self.assertEqual(commands[-1][0][1:3], ["rm", "--force"])

    def test_unexpected_failure_cannot_verify(self):
        for code, output in (
            (1, b"generic failure\n"),
            (0, b"EXPECTED-FAIL\n"),
            (92, b"EXPECTED-FAIL\n"),
            (1, b"EXPECTED-FAIL\nEXPECTED-PASS\n"),
            (1, b"EXPECTED-FAIL\nEXPECTED-FAIL\n"),
        ):
            with self.subTest(code=code, output=output):
                evidence, _ = self.run_phase(verify._Execution("completed", code, output))
                self.assertFalse(evidence["verified"])

    def test_embedded_harness_parses(self):
        compile(verify._HELPER, "<helper>", "exec")
        compile(verify._REVIEWER, "<reviewer>", "exec")

    def test_run_captures_bounded_output_and_terminates_a_hung_process(self):
        command = [sys.executable, "-B", "-c"]
        result = verify._bounded_process(command + ["print('x' * 70000)"], timeout=5)
        self.assertEqual(result.state, "output_limit")
        self.assertEqual(len(result.stdout), 32 * 1024)
        result = verify._bounded_process(command + ["import time; time.sleep(20)"], timeout=0.2)
        self.assertEqual(result.state, "timeout")


def _exercise_review_loop(test, image):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        db = root / "queue.sqlite3"
        queue = coordinator.Coordinator(db)
        queue.init()
        task = protocol.sample_task()
        invite = queue.invite("volunteer")
        test.assertTrue(queue.enqueue(task, consent=True, license_id="MIT"))
        with coordinator.Server(queue, 0) as server:
            thread = Thread(target=server.serve_forever, args=(0.02,))
            thread.start()
            try:
                session = Session(
                    f"http://127.0.0.1:{server.server_port}",
                    invite,
                    task["repository"],
                    "",
                    Limits(3000, 2000, 1),
                    root=root / "worker",
                    provider=trial._Example(),
                )
                with session.exclusive():
                    status = Worker(session, Gates()).poll(Event(), lambda _message: None)
                test.assertEqual(status.state, "delivered")
            finally:
                server.shutdown()
                thread.join()

        export = root / "export"
        test.assertEqual(queue.export(export), 1)
        folder = export / task["id"]
        original = folder / "task.json"
        proposal = folder / "result.json"
        test.assertEqual(json.loads(original.read_bytes()), task)
        test.assertEqual(json.loads(proposal.read_bytes()), protocol.sample_result())
        test.assertEqual(json.loads((folder / "review.json").read_bytes())["state"], "pending_review")

        script = root / "reviewer.py"
        script.write_bytes(REVIEWER)
        output = StringIO()
        with redirect_stdout(output):
            status = verify.main([str(original), str(proposal), str(script), "--image", image])
        report = output.getvalue().encode("utf-8")
        test.assertEqual(status, 0, output.getvalue())
        evidence = json.loads(report)
        test.assertEqual(evidence["before"]["exit_code"], 1)
        test.assertEqual(evidence["after"]["exit_code"], 0)
        test.assertEqual(evidence["sha256"]["task"], sha256(original.read_bytes()).hexdigest())
        test.assertEqual(evidence["sha256"]["result"], sha256(proposal.read_bytes()).hexdigest())
        test.assertEqual(evidence["sha256"]["reviewer"], sha256(REVIEWER).hexdigest())

        report_file = root / "report.json"
        wrong_hashes = {**evidence["sha256"], "result": "0" * 64}
        report_file.write_bytes(protocol.encode({**evidence, "sha256": wrong_hashes}))
        with test.assertRaisesRegex(ValueError, "exact export"):
            queue.review(
                task["id"],
                reviewer="reviewer",
                verdict="approved",
                report=report_file,
                regression=script,
            )
        test.assertEqual(queue.status()["approved"], 0)

        report_file.write_bytes(report)
        with test.assertRaisesRegex(ValueError, "own proposal"):
            queue.review(
                task["id"],
                reviewer="volunteer",
                verdict="approved",
                report=report_file,
                regression=script,
            )
        with redirect_stdout(StringIO()):
            test.assertEqual(
                coordinator.main(
                    [
                        "--db",
                        str(db),
                        "review",
                        task["id"],
                        "--reviewer",
                        "reviewer",
                        "--verdict",
                        "approved",
                        "--report",
                        str(report_file),
                        "--regression",
                        str(script),
                    ]
                ),
                0,
            )
        test.assertEqual(queue.status()["approved"], 1)
        test.assertEqual(queue.status()["pending"], 0)
        approved = root / "approved"
        test.assertEqual(queue.export(approved, all_results=True), 1)
        folder = approved / task["id"]
        metadata = json.loads((folder / "review.json").read_bytes())
        test.assertEqual(metadata["state"], "approved")
        test.assertEqual(metadata["reviewer"], "reviewer")
        test.assertEqual((folder / "report.json").read_bytes(), report)
        test.assertEqual(metadata["report_sha256"], sha256(report).hexdigest())


class ReviewBindingTests(TestCase):
    def test_worker_export_and_verdict_without_docker(self):
        def fake_process(_command, **options):
            if "payload" in options:
                payload = json.loads(options["payload"])
                self.assertEqual(payload["reviewer"].encode(), REVIEWER)
                if "(items + capacity - 1) // capacity" in payload["files"]["pages.py"]:
                    return verify._Execution("completed", 0, b"EXPECTED-PASS\n")
                return verify._Execution("completed", 1, b"EXPECTED-FAIL\n")
            return verify._Execution("completed", 0, b"")

        with (
            patch.object(verify, "_docker_host", return_value="unix:///var/run/docker.sock"),
            patch.object(verify, "_image", return_value=(IMAGE_ID, "linux", "amd64")),
            patch.object(verify, "_bounded_process", side_effect=fake_process),
        ):
            _exercise_review_loop(self, verify.IMAGE)


@skipUnless(os.environ.get("SWEEP_HOME_VERIFY_IMAGE"), "Requires a locally pulled trusted Docker image")
class DockerSmokeTests(TestCase):
    def test_worker_export_and_verdict_using_real_containers(self):
        _exercise_review_loop(self, os.environ["SWEEP_HOME_VERIFY_IMAGE"])

    def test_demo_fails_then_passes_in_real_containers(self):
        evidence = verify.verify(
            protocol.sample_task(),
            protocol.sample_result(),
            REVIEWER,
            image=os.environ["SWEEP_HOME_VERIFY_IMAGE"],
        )
        self.assertTrue(evidence["verified"], json.dumps(evidence))
        self.assertEqual(evidence["before"]["exit_code"], 1)
        self.assertEqual(evidence["after"]["exit_code"], 0)
        self.assertEqual(evidence["os"], "linux")
        self.assertEqual(len(evidence["sha256"]["reviewer"]), 64)

    def test_recorded_local_candidate_and_independent_boundary_cases(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "rounding"
        evidence = verify.verify(
            json.loads((path / "task.json").read_bytes()),
            json.loads((path / "result.json").read_bytes()),
            (path / "reviewer.py").read_bytes(),
            image=os.environ["SWEEP_HOME_VERIFY_IMAGE"],
        )
        self.assertTrue(evidence["verified"], json.dumps(evidence))
        self.assertEqual(evidence["before"]["exit_code"], 1)
        self.assertEqual(evidence["after"]["exit_code"], 0)

    def test_unexpected_error_after_printing_marker_fails_verification(self):
        evidence = verify.verify(
            protocol.sample_task(),
            protocol.sample_result(),
            b'print("EXPECTED-FAIL")\nraise RuntimeError("unexpected")\n',
            image=os.environ["SWEEP_HOME_VERIFY_IMAGE"],
        )
        self.assertEqual(evidence["before"]["exit_code"], 92)
        self.assertFalse(evidence["verified"])
