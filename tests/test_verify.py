import json
import os
import socket
import sys
from contextlib import redirect_stdout
from hashlib import sha1, sha256
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from sweep_home import coordinator, protocol, trial, verify
from sweep_home.resources import Gates
from sweep_home.session import Limits, Session
from sweep_home.worker import Worker
from tests.consent_fixture import authorize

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


class DockerDesktopTests(TestCase):
    @skipUnless(sys.platform in ("darwin", "linux"), "Requires POSIX executable and socket paths")
    def test_user_cli_and_local_socket_without_system_symlinks(self):
        # Keep the temporary socket path shorter than the macOS Unix address limit.
        with TemporaryDirectory(dir="/tmp") as directory, socket.socket(socket.AF_UNIX) as endpoint:
            home = Path(directory)
            cli = home / ".docker/bin/docker"
            cli.parent.mkdir(parents=True)
            cli.touch(mode=0o700)
            path = home / ".docker/run/docker.sock"
            path.parent.mkdir()
            endpoint.bind(str(path))
            responses = [
                verify._Execution("completed", 0, raw.encode())
                for raw in ("desktop-linux", f"unix://{path}")
            ]
            with (
                patch.object(verify.sys, "platform", "darwin"),
                patch.object(Path, "home", return_value=home),
                patch.object(verify, "_bounded_process", side_effect=responses),
            ):
                if not Path("/Applications/Docker.app/Contents/Resources/bin/docker").exists():
                    self.assertEqual(verify._docker_cli(), str(cli))
                self.assertEqual(verify._docker_host(), f"unix://{path}")

    def test_finder_launch_uses_docker_app_and_user_socket_for_the_whole_run(self):
        executable = "/Applications/Docker.app/Contents/Resources/bin/docker"
        host = "unix:///Users/Volunteer Mac/.docker/run/docker.sock"
        commands = []
        phases = iter(((1, b"EXPECTED-FAIL\n"), (0, b"EXPECTED-PASS\n")))

        def fake_process(command, **kwargs):
            commands.append(command)
            code, out = 0, b""
            if command[1:3] == ["context", "show"]:
                out = b"desktop-linux\n"
            elif command[1:3] == ["context", "inspect"]:
                self.assertEqual(command[-1], "desktop-linux")
                out = (host + "\n").encode()
            else:
                self.assertEqual(command[1], "--config")
                self.assertEqual(list(Path(command[2]).iterdir()), [])
                self.assertEqual(command[3:5], ["--host", host])
                if command[5] == "image":
                    out = f"{IMAGE_ID} linux arm64\n".encode()
                elif command[5] == "start":
                    code, out = next(phases)
            return verify._Execution("completed", code, out)

        with (
            patch.object(verify.sys, "platform", "darwin"),
            patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}),
            patch.object(verify.shutil, "which", return_value=executable) as which,
            patch.object(Path, "is_socket", return_value=True) as socket,
            patch.object(verify, "_bounded_process", side_effect=fake_process),
        ):
            report = verify.verify(protocol.sample_task(), protocol.sample_result(), REVIEWER)
        which.assert_called_once()
        search = which.call_args.kwargs["path"].split(os.pathsep)
        self.assertIn("/Applications/Docker.app/Contents/Resources/bin", search)
        self.assertIn(str(Path.home() / ".docker" / "bin"), search)
        self.assertIn("/usr/local/bin", search)
        socket.assert_called_once()
        self.assertEqual(len(commands), 9)
        self.assertTrue(all(c[0] == executable for c in commands))
        self.assertEqual(report["architecture"], "arm64")
        self.assertTrue(report["verified"])

    def test_macos_rejects_missing_socket_and_nonlocal_contexts(self):
        for endpoint in (
            "unix:///var/run/docker.sock",
            "unix://server/var/run/docker.sock",
            "unix:///tmp/socket\nunexpected",
            "unix:///tmp/socket?address=remote",
            "tcp://localhost:2375",
            "ssh://example.org",
            "npipe:////./pipe/docker_engine",
        ):
            responses = [
                verify._Execution("completed", 0, raw.encode()) for raw in ("desktop-linux", endpoint)
            ]
            with (
                self.subTest(endpoint=endpoint),
                patch.object(verify.sys, "platform", "darwin"),
                patch.object(Path, "is_socket", return_value=False) as socket,
                patch.object(verify, "_bounded_process", side_effect=responses) as run,
                self.assertRaises(verify.VerifyError),
            ):
                verify._docker_host("/Applications/Docker.app/Contents/Resources/bin/docker")
            self.assertEqual(run.call_count, 2)
            self.assertEqual(socket.call_count, int(endpoint == "unix:///var/run/docker.sock"))

    def test_windows_pipe_and_linux_socket_stay_supported(self):
        for platform, host in (
            ("win32", "npipe:////./pipe/dockerDesktopLinuxEngine"),
            ("linux", "unix:///var/run/docker.sock"),
        ):
            responses = [verify._Execution("completed", 0, raw.encode()) for raw in ("default", host)]
            with (
                self.subTest(platform=platform),
                patch.object(verify.sys, "platform", platform),
                patch.object(verify, "_bounded_process", side_effect=responses),
            ):
                self.assertEqual(verify._docker_host(), host)

    def test_explicit_host_ignores_docker_credentials_and_platform_override(self):
        overrides = {
            "DOCKER_AUTH_CONFIG": "private",
            "DOCKER_CONTEXT": "other",
            "DOCKER_DEFAULT_PLATFORM": "linux/amd64",
            "DOCKER_HOST": "tcp://example.org:2375",
            "DOCKER_CONFIG": "/private",
            "DOCKER_CUSTOM_HEADERS": "private",
        }
        process = Mock(returncode=0, stdin=BytesIO(), stdout=BytesIO(), stderr=BytesIO())
        process.poll.return_value = 0
        with (
            patch.dict(os.environ, overrides),
            patch.object(verify.subprocess, "Popen", return_value=process) as run,
        ):
            verify._bounded_process(
                ["docker", "--config", "clean", "--host", "unix:///tmp/docker.sock", "image", "inspect"]
            )
        self.assertTrue(overrides.keys().isdisjoint(run.call_args.kwargs["env"]))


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
        authorize(test, queue)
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
