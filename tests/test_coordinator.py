import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from pathlib import Path
from threading import Barrier, Thread
from unittest.mock import patch

from sweep_home import coordinator as c
from sweep_home._snapshot import task_id
from sweep_home.network import Team
from sweep_home.protocol import sample_result, sample_task
from tests.consent_fixture import authorize


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.path = self.root / "queue.sqlite3"
        self.queue = c.Coordinator(self.path)
        self.queue.init()
        authorize(self, self.queue, "example/other")
        self.key = self.queue.invite("ada")
        self.task = sample_task()
        self.claim = {"repository": self.task["repository"]}

    def enqueue(self, task=None):
        return self.queue.enqueue(task or self.task, consent=True, license_id="MIT")

    def test_consent_license_policy_hash_and_duplicate_checks(self):
        with self.assertRaises(FileExistsError):
            self.queue.init()
        for consent, license_id in [(False, "MIT"), (True, "ISC"), (True, "UNKNOWN")]:
            with self.assertRaises(ValueError):
                self.queue.enqueue(self.task, consent=consent, license_id=license_id)
        for hint in (
            "has_pull_requests: false",
            "collaborators_only",
            "GitHub reports an unrecognized pull_request_creation_policy value",
        ):
            blocked = dict(self.task, hints=[hint])
            blocked["id"] = task_id(blocked)
            with self.assertRaises(ValueError):
                self.enqueue(blocked)
        with self.assertRaises(ValueError):
            self.enqueue(dict(self.task, objective="tampered"))
        self.assertTrue(self.enqueue())
        self.assertFalse(self.enqueue(dict(self.task, created_at="2026-01-02T00:00:00Z")))

    def test_revocation_releases_work_and_disables_old_key(self):
        self.assertNotIn(self.key.encode(), self.path.read_bytes())
        with self.assertRaises(ValueError):
            self.queue.invite("ADA")
        self.enqueue()
        first = self.queue.request(self.key, "/claim", self.claim)
        self.queue.revoke("ada")
        other = self.queue.invite("ada")
        with self.assertRaises(PermissionError):
            self.queue.request(self.key, "/claim", self.claim)
        second = self.queue.request(other, "/claim", self.claim)
        self.assertNotEqual(first["lease"], second["lease"])
        self.assertEqual(second["task"], first["task"])
        with self.assertRaises(c.LeaseConflict):
            self.queue.request(other, "/submit", {"lease": first["lease"], "result": sample_result()})

    def test_concurrent_claims_and_retry_after_restart(self):
        self.enqueue()
        keys = [self.queue.invite(f"worker-{n}") for n in range(6)]
        start = Barrier(len(keys))

        def take(key):
            start.wait(timeout=5)
            return c.Coordinator(self.path).request(key, "/claim", self.claim)

        with ThreadPoolExecutor(max_workers=len(keys)) as pool:
            rows = list(pool.map(take, keys))
        winners = [(key, row) for key, row in zip(keys, rows) if row["task"] is not None]
        self.assertEqual(len(winners), 1)
        key, claim = winners[0]
        self.assertEqual(self.queue.request(key, "/claim", self.claim), claim)
        other = dict(self.task, repository="example/other")
        other["id"] = task_id(other)
        self.enqueue(other)
        self.assertEqual(
            self.queue.request(key, "/claim", {"repository": "example/other"}), {"task": None}
        )

    def test_expiry_reassignment_and_immutable_idempotent_submission(self):
        self.enqueue()
        other = self.queue.invite("bob")
        with patch.object(c.time, "time", return_value=0):
            first = self.queue.request(self.key, "/claim", self.claim)
        payload = {"lease": first["lease"], "result": sample_result()}
        with patch.object(c.time, "time", return_value=c.LEASE_SECONDS - 1):
            self.assertEqual(self.queue.request(self.key, "/claim", self.claim), first)
            with self.assertRaises(c.LeaseConflict):
                self.queue.request(other, "/submit", payload)
        with patch.object(c.time, "time", return_value=c.LEASE_SECONDS):
            with self.assertRaises(c.LeaseConflict):
                self.queue.request(self.key, "/submit", payload)
            lease = self.queue.request(other, "/claim", self.claim)["lease"]
            with self.assertRaises(c.LeaseConflict):
                self.queue.request(self.key, "/submit", payload)
            payload["lease"] = lease
            self.assertEqual(self.queue.request(other, "/submit", payload), {"accepted": True})
        reopened = c.Coordinator(self.path)
        payload["result"] = dict(reversed(payload["result"].items()))
        self.assertEqual(reopened.request(other, "/submit", payload), {"accepted": True})
        payload["result"]["proposal"]["summary"] = "changed"
        with self.assertRaises(c.LeaseConflict):
            reopened.request(other, "/submit", payload)
        self.assertEqual(reopened.request(self.key, "/claim", self.claim), {"task": None})
        self.assertFalse(self.enqueue())

    def start_server(self):
        server = c.Server(self.queue, 0)
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_address[0], "127.0.0.1")
        self.port = server.server_port
        worker = Thread(target=server.serve_forever, args=(0.01,))
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.shutdown)

    def post(self, endpoint, body, **overrides):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        headers = {
            "Authorization": "Bearer " + self.key,
            "Content-Type": "application/json",
            "X-Sweep-Consent": "1",
            **overrides,
        }
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request("POST", endpoint, data, headers)
            response = conn.getresponse()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, json.loads(response.read())

    def test_desktop_transport_can_claim_and_retry_with_issued_key(self):
        with patch.object(c.secrets, "token_urlsafe", side_effect=["sk-" + "a" * 40, "b" * 43]):
            key = self.queue.invite("desktop")
        self.enqueue()
        self.start_server()
        client = Team(f"http://127.0.0.1:{self.port}", key)
        packet = client.claim(self.task["repository"])
        self.assertEqual(packet["task"], self.task)
        for _ in range(2):
            client.submit(packet["lease"], sample_result())
        self.assertIsNone(client.claim(self.task["repository"]))

    def test_release_seen_survives_reissue_without_blocking_others(self):
        self.enqueue()
        second = dict(self.task, objective="Check a second issue")
        second["id"] = task_id(second)
        self.enqueue(second)
        first = self.queue.request(self.key, "/claim", self.claim)
        body = {"lease": first["lease"], "reason": "seen"}
        self.assertEqual(self.queue.request(self.key, "/release", body), {"released": True})
        self.queue.revoke("ada")
        new_key = self.queue.invite("ADA")
        reopened = c.Coordinator(self.path)
        self.assertEqual(reopened.request(new_key, "/claim", self.claim)["task"], second)
        self.assertEqual(
            reopened.request(self.queue.invite("bob"), "/claim", self.claim)["task"], self.task
        )

    def test_release_budget_until_next_utc_day_and_stop_immediate(self):
        self.enqueue()
        with patch.object(c.time, "time", return_value=86399):
            lease = self.queue.request(self.key, "/claim", self.claim)["lease"]
            self.queue.request(self.key, "/release", {"lease": lease, "reason": "budget"})
            self.assertIsNone(self.queue.request(self.key, "/claim", self.claim)["task"])
            other = self.queue.invite("other")
            reassigned = self.queue.request(other, "/claim", self.claim)
            self.assertEqual(reassigned["task"], self.task)
            self.queue.request(other, "/release", {"lease": reassigned["lease"], "reason": "stop"})
        with patch.object(c.time, "time", return_value=86400):
            next_lease = self.queue.request(self.key, "/claim", self.claim)["lease"]
            self.assertNotEqual(next_lease, lease)
            self.queue.request(self.key, "/release", {"lease": next_lease, "reason": "stop"})
            self.assertEqual(self.queue.request(self.key, "/claim", self.claim)["task"], self.task)

    def test_release_owner_expiry_completion_and_malformed_requests_over_http(self):
        self.enqueue()
        self.start_server()
        other = self.queue.invite("other")
        with patch.object(c.time, "time", return_value=123):
            lease = self.post("/claim", self.claim)[1]["lease"]
            body = {"lease": lease, "reason": "stop"}
            self.assertEqual(self.post("/release", body, Authorization="Bearer " + other)[0], 409)
            self.assertEqual(self.post("/release", body, Authorization="Bearer " + "x" * 43)[0], 401)
            for bad in (
                {"lease": lease},
                {**body, "extra": 1},
                {**body, "reason": "unknown"},
                {**body, "lease": []},
            ):
                self.assertEqual(self.post("/release", bad)[0], 400)
            self.assertEqual(self.post("/release", body), (200, {"released": True}))
            self.assertEqual(self.post("/release", body)[0], 409)
            self.assertEqual(self.post("/submit", {"lease": lease, "result": sample_result()})[0], 409)
            body["lease"] = self.post("/claim", self.claim)[1]["lease"]
        with patch.object(c.time, "time", return_value=123 + c.LEASE_SECONDS):
            self.assertEqual(self.post("/release", body)[0], 409)
            body["lease"] = self.post("/claim", self.claim)[1]["lease"]
            payload = {"lease": body["lease"], "result": sample_result()}
            self.assertEqual(self.post("/submit", payload)[0], 200)
            self.assertEqual(self.post("/release", body)[0], 409)
            self.queue.revoke("ada")
            self.assertEqual(self.post("/release", body)[0], 401)

    def test_pause_blocks_claim_and_holds_active_submission_until_resume(self):
        self.enqueue()
        self.start_server()
        repo = self.claim["repository"]
        lease = self.post("/claim", self.claim)[1]["lease"]
        payload = {"lease": lease, "result": sample_result()}
        self.queue.pause(repo.upper())
        self.assertEqual(self.post("/claim", self.claim), (200, {"task": None}))
        self.assertEqual(self.post("/submit", payload)[0], 503)
        self.assertEqual(self.queue.status()["submitted"], 0)
        self.queue.resume(repo)
        self.assertEqual(self.post("/claim", self.claim)[1]["lease"], lease)
        self.assertEqual(self.post("/submit", payload)[0], 200)
        self.queue.pause(repo)
        self.assertEqual(self.post("/submit", payload)[0], 503)
        self.assertEqual(self.queue.status()["submitted"], 1)

    def test_pause_does_not_extend_lease_or_prevent_release(self):
        self.enqueue()
        repo = self.claim["repository"]
        with patch.object(c.time, "time", return_value=1):
            lease = self.queue.request(self.key, "/claim", self.claim)["lease"]
            self.queue.pause(repo)
            self.queue.request(self.key, "/release", {"lease": lease, "reason": "seen"})
            self.queue.resume(repo)
            self.assertIsNone(self.queue.request(self.key, "/claim", self.claim)["task"])
            other = self.queue.invite("other")
            lease = self.queue.request(other, "/claim", self.claim)["lease"]
            self.queue.pause(repo)
        with patch.object(c.time, "time", return_value=1 + c.LEASE_SECONDS):
            with self.assertRaises(c.LeaseConflict):
                self.queue.request(other, "/submit", {"lease": lease, "result": sample_result()})
            self.queue.resume(repo)
            self.assertEqual(self.queue.status()["queued"], 1)

    def test_http_rejects_invalid_requests_without_logging_secrets(self):
        self.enqueue()
        self.start_server()
        log = io.StringIO()
        with redirect_stderr(log):
            for code, body, headers in (
                (401, self.claim, {"Authorization": "Bearer " + "x" * 43}),
                (403, self.claim, {"Host": "example.com"}),
                (403, self.claim, {"Origin": "https://example.org"}),
                (415, self.claim, {"Content-Type": "text/plain"}),
                (400, self.claim, {"Transfer-Encoding": "chunked"}),
                (413, b"", {"Content-Length": str(c.MAX_BODY + 1)}),
                (400, b'{"repository":"example/other","repository":"example/rounding"}', {}),
                (400, {"repository": "example/rounding", "extra": True}, {}),
                (400, b"\xff", {}),
            ):
                with self.subTest(code=code, headers=list(headers)):
                    self.assertEqual(self.post("/claim", body, **headers)[0], code)
            error, reply = self.post("/claim?token=" + self.key, self.claim)
            self.assertEqual(error, 404)
            self.assertNotIn(self.key, str(reply))
        self.assertEqual(log.getvalue(), "")
        self.assertEqual(self.post("/claim", self.claim)[1]["task"], self.task)

    def test_cli_http_roundtrip_and_repeatable_review_export(self):
        def cli(*args):
            capture = io.StringIO()
            with redirect_stdout(capture):
                self.assertEqual(c.main(["--db", str(self.path), *map(str, args)]), 0)
            return capture.getvalue().strip()

        self.key = cli("invite", "grace")
        path = self.root / "task.json"
        path.write_text(json.dumps(self.task), encoding="utf-8")
        cli("enqueue", path, "--consent", "--license", "MIT")
        self.start_server()
        status, assignment = self.post("/claim", self.claim)
        self.assertEqual(status, 200)
        payload = {"lease": assignment["lease"], "result": sample_result()}
        for field, value in (
            ("base_sha", "f" * 40),
            ("task_id", "0" * 24),
            ("validation_status", "passed"),
        ):
            bad = dict(payload, result={**sample_result(), field: value})
            self.assertEqual(self.post("/submit", bad)[0], 400)
        self.assertEqual(self.post("/submit", payload), (200, {"accepted": True}))
        cli("revoke", "grace")
        self.assertEqual(self.post("/submit", payload)[0], 401)
        dest = self.root / "review"
        with (
            patch.object(Path, "write_bytes", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            self.queue.export(self.root / "partial")
        cli("export", dest)
        folder = dest / self.task["id"]
        for filename, expected in (
            ("task", self.task),
            ("result", sample_result()),
            ("proposal", sample_result()["proposal"]),
        ):
            self.assertEqual(json.loads((folder / (filename + ".json")).read_bytes()), expected)
        self.assertEqual(json.loads((folder / "review.json").read_bytes())["state"], "pending_review")
        self.assertEqual(self.queue.export(self.root / "again"), 0)
        self.assertEqual(self.queue.export(self.root / "recovery", all_results=True), 1)
        with self.assertRaises(FileExistsError):
            self.queue.export(dest)
