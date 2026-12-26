"""Public consent, withdrawal and egress boundaries without live GitHub or model requests."""

import json
import os
import sqlite3
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import Mock, patch

from sweep_home import consent, coordinator, network, packages, protocol
from sweep_home._snapshot import task_id
from sweep_home.session import Limits, Session
from tests.consent_fixture import comment
from tests.test_session import response


class ConsentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "home.db"
        self.queue = coordinator.Coordinator(self.path)
        self.queue.init()
        self.key = self.queue.invite("worker")
        self.task = protocol.sample_task()
        self.repo = self.task["repository"]
        self.item = comment()
        self.url = self.item["html_url"]
        self.api = self.enterContext(patch.object(consent, "_read_github", return_value=self.item))
        self.env = self.enterContext(patch.dict(os.environ, {}))
        self.env.pop("OSS_SWEEP_HOME_CONSENT", None)
        self.rules = self.root / "rules.json"
        self.env["OSS_SWEEP_POLICY_FILE"] = str(self.rules)
        self.exclude()

    def exclude(self, *names):
        self.rules.write_text(json.dumps({"exclude": list(names)}), encoding="utf-8")

    def add(self):
        self.queue.enqueue(self.task, consent=True, license_id="MIT")

    def start(self):
        server = self.enterContext(coordinator.Server(self.queue, 0))
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        self.port = server.server_port
        self.origin = f"http://127.0.0.1:{self.port}"
        return network.Team(self.origin, self.key)

    def cli(self, action, *extra):
        self.assertEqual(coordinator.main(["--db", str(self.path), action, self.repo, *extra]), 0)

    def test_require_exact_public_project_maintainer_scope_and_time(self):
        with self.assertRaises(coordinator.RepositoryPaused):
            self.add()
        for url in (
            self.url + ".",
            self.url.replace("github.com", "other.example"),
            self.url.replace("example/", "elsewhere/"),
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.queue.authorize(self.repo, url)
        self.api.assert_not_called()
        for changes in (
            {"user": {"id": 23, "type": "Bot"}},
            {"author_association": "CONTRIBUTOR"},
            {"id": 678},
            {"html_url": self.url.upper() + "x"},
            {"issue_url": "other"},
            {"body": "I agree"},
            {"body": self.item["body"] + "\nexcept on weekdays"},
            {"body": self.item["body"].replace("example", "elsewhere")},
            {"body": self.item["body"].replace("volunteer-proposals", "sweep-publication")},
            {"body": self.item["body"].replace("2099", "2009")},
        ):
            self.api.return_value = {**self.item, **changes}
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.queue.authorize(self.repo, self.url)
        for role in ("MEMBER", "OWNER", "COLLABORATOR"):
            self.api.return_value = {**self.item, "author_association": role}
            self.queue.authorize(self.repo.upper(), self.url)
        self.add()

    def test_withdraw_retires_comment_and_outstanding_lease_even_after_new_consent(self):
        self.cli("authorize", self.url)
        self.add()
        client = self.start()
        old = client.claim(self.repo)
        self.cli("withdraw")
        with self.assertRaises(ValueError):
            coordinator.Coordinator(self.path).authorize(self.repo.upper(), self.url)
        self.api.return_value = comment(number=777)
        self.cli("authorize", self.api.return_value["html_url"])
        self.assertNotEqual(client.claim(self.repo)["lease"], old["lease"])
        with self.assertRaises(network.SubmissionConflict):
            client.submit(old["lease"], protocol.sample_result())

    def test_live_exclusions_expiry_and_remote_revocation_hold_existing_leases_and_receipts(self):
        self.cli("authorize", self.url)
        self.add()
        client = self.start()
        lease = client.claim(self.repo)["lease"]
        self.exclude("EXAMPLE/*")
        self.assertEqual(self.queue.status()["paused_tasks"], 1)
        with self.assertRaisesRegex(ValueError, "excluded"):
            client.claim(self.repo)
        with self.assertRaises(coordinator.RepositoryPaused):
            self.queue.request(self.key, "/claim", {"repository": self.repo})
        with self.assertRaises(network.Unavailable):
            client.submit(lease, protocol.sample_result())
        self.exclude()
        self.api.return_value = {**self.item, "body": "Withdrawn"}
        with self.assertRaises(network.Unavailable):
            client.check(lease, self.task["id"], "model")
        with self.assertRaises(network.Unavailable):
            client.submit(lease, protocol.sample_result())
        self.api.return_value = self.item
        client.submit(lease, protocol.sample_result())
        self.exclude(self.repo.upper())
        with self.assertRaises(network.Unavailable):
            client.submit(lease, protocol.sample_result())
        self.assertEqual(self.queue.export(self.root / "held", all_results=True), 0)
        self.exclude()
        with patch("sweep_home.coordinator.time.time", return_value=4102444800):
            self.assertEqual(self.queue.export(self.root / "expired"), 0)
        self.assertEqual(self.queue.export(self.root / "released"), 1)
        self.cli("withdraw")
        with self.assertRaises(coordinator.RepositoryPaused):
            self.queue.review(self.task["id"], reviewer="other", verdict="rejected")
        self.assertEqual(self.queue.export(self.root / "again", all_results=True), 0)

    def test_invalid_or_missing_config_blocks_and_distinguishes_owner_prefixes(self):
        for raw in (
            b"{",
            b'{"exclude":["example/*"],"exclude":[]}',
            b'{"exclude":"owner/*"}',
            b'{"exclusions":[]}',
            b'{"exclude":["*/repo"]}',
            b'{"exclude":[1]}',
            b"\xff",
        ):
            self.rules.write_bytes(raw)
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.queue.authorize(self.repo, self.url)
        self.rules.unlink()
        with self.assertRaises(ValueError):
            self.queue.authorize(self.repo, self.url)
        self.api.assert_not_called()
        self.exclude("example2/*", "example/other")
        self.queue.authorize(self.repo, self.url)
        self.add()

    def test_windows_policy_file_and_shared_size_limit(self):
        self.rules.write_text('{"exclude":["example/*"]}', encoding="utf-8-sig")
        with self.assertRaisesRegex(ValueError, "excluded"):
            self.queue.authorize(self.repo, self.url)
        raw = b'{"exclude":[]}'.ljust(1024 * 1024)
        self.rules.write_bytes(raw + b" ")
        with self.assertRaises(ValueError):
            self.queue.authorize(self.repo, self.url)
        self.rules.write_bytes(raw)
        self.queue.authorize(self.repo, self.url)
        self.env["OSS_SWEEP_POLICY_FILE"] = "rules.json"
        with self.assertRaises(ValueError):
            self.add()

    def test_no_legacy_http_claim_can_download_source(self):
        self.cli("authorize", self.url)
        self.add()
        self.start()
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=4)) as conn:
            conn.request(
                "POST",
                "/claim",
                json.dumps({"repository": self.repo}),
                headers={"Authorization": "Bearer " + self.key, "Content-Type": "application/json"},
            )
            res = conn.getresponse()
            self.assertEqual(res.status, 426)
            self.assertNotIn(b"pages.py", res.read())
        self.assertEqual(self.queue.status()["queued"], 1)

    def test_client_rechecks_remote_permission_between_count_and_generation(self):
        self.cli("authorize", self.url)
        self.add()
        self.start()
        provider = Mock(spec=network.Provider)

        def count(_):
            self.api.return_value = {**self.item, "author_association": "NONE"}
            return 100

        provider.count.side_effect = count
        session = Session(
            self.origin, self.key, self.repo, "", Limits(), self.root / "state", provider=provider
        )
        with self.assertRaises(network.TransportError):
            session.run(Event(), lambda _: None)
        provider.generate.assert_not_called()
        self.assertEqual(session.ledger.today().tokens, 0)
        self.assertEqual(session.ledger.today().attempts, 0)
        self.api.return_value = self.item
        provider.count.side_effect = None
        provider.count.return_value = 100
        provider.generate.return_value = response()
        resumed = Session(
            self.origin, self.key, self.repo, "", Limits(), self.root / "state", provider=provider
        )
        self.assertEqual(resumed.run(Event(), lambda _: None), 1)
        provider.generate.assert_called_once()
        self.assertEqual(resumed.ledger.today().attempts, 1)

    def test_file_can_retry_after_permission_service_fails_before_generation(self):
        self.task["objective"] = "Different assignment"
        self.task["id"] = task_id(self.task)
        src, dest = self.root / "input", self.root / "result"
        src.write_bytes(protocol.encode(self.task))
        provider = Mock(spec=network.Provider)
        provider.count.return_value = 100
        provider.generate.return_value = response()

        def run():
            return packages.run_package(
                src, dest, provider, 6000, 12000, lambda _: None, root=self.root, consent_url=self.url
            )

        self.api.side_effect = [self.item, ValueError("Offline")]
        with self.assertRaisesRegex(ValueError, "Offline"):
            run()
        provider.generate.assert_not_called()
        self.assertFalse(dest.exists())
        self.api.side_effect = None
        run()
        self.assertTrue(dest.exists())
        self.assertEqual(provider.count.call_count, 2)
        provider.generate.assert_called_once()

    def test_local_package_confirmation_discloses_github_before_network_access(self):
        try:
            from sweep_home import desktop
        except ImportError as exc:
            if exc.name not in ("tkinter", "_tkinter"):
                raise
            self.skipTest("Tk unavailable")
        src = self.root / "input"
        window = Mock()
        window.model.get.return_value = "local"
        window.entries = {}
        for key, value in {
            "Work package": str(src),
            "Consent URL": self.url,
            "Package tokens": "6000",
            "Daily tokens (UTC)": "12000",
        }.items():
            window.entries[key] = Mock()
            window.entries[key].get.return_value = value
        self.enterContext(patch.object(desktop, "state_root", return_value=self.root))
        self.enterContext(patch.object(desktop, "LocalProvider"))
        self.enterContext(
            patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(self.root / "result"))
        )
        dialog = self.enterContext(patch.object(desktop.messagebox, "askokcancel", return_value=False))
        for real in (False, True):
            if real:
                self.task["objective"] = "Different assignment"
                self.task["id"] = task_id(self.task)
            src.write_bytes(protocol.encode(self.task))
            desktop.Window.start_package(window)
            self.assertEqual("GitHub" in dialog.call_args.args[1], real)
        self.assertEqual(dialog.call_count, 2)
        self.api.assert_not_called()

    def test_downloaded_package_requires_permission_and_rechecks_before_export(self):
        self.task["objective"] = "Different assignment"
        self.task["id"] = task_id(self.task)
        src, dest = self.root / "input", self.root / "result"
        src.write_bytes(protocol.encode(self.task))
        provider = Mock(spec=network.Provider)
        provider.count.return_value = 100

        def run():
            packages.run_package(src, dest, provider, 6000, 12000, lambda _: None, root=self.root)

        with self.assertRaises(ValueError):
            run()
        provider.count.assert_not_called()
        self.env["OSS_SWEEP_HOME_CONSENT"] = self.url

        def generate(_):
            self.exclude("example/*")
            return response()

        provider.generate.side_effect = generate
        with self.assertRaises(ValueError):
            run()
        self.assertFalse(dest.exists())
        self.exclude()
        run()
        provider.generate.assert_called_once()
        self.assertTrue(dest.exists())

    def test_upgrade_v2_blocks_preexisting_lease_until_consent(self):
        self.cli("authorize", self.url)
        self.add()
        client = self.start()
        packet = client.claim(self.repo)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("DROP TABLE grants; DROP TABLE withdrawn; PRAGMA user_version=2;")
        with self.assertRaises(network.Unavailable):
            client.submit(packet["lease"], protocol.sample_result())
        self.assertEqual(self.queue.status()["paused_tasks"], 1)
        self.cli("authorize", self.url)
        self.assertEqual(client.claim(self.repo), packet)

    def test_public_read_rejects_redirects_and_uses_no_credentials(self):
        self.api.side_effect = self._original_reader
        with patch("sweep_home.consent.HTTPSConnection") as https:
            conn = https.return_value
            reply = conn.getresponse.return_value.__enter__.return_value
            reply.status = 302
            with self.assertRaises(ValueError):
                self.queue.authorize(self.repo, self.url)
            https.assert_called_once_with("api.github.com", timeout=4)
            self.assertNotIn("Authorization", conn.request.call_args.kwargs["headers"])
            reply.read.assert_not_called()
            conn.close.assert_called_once()
            reply.status = 200
            reply.read.return_value = json.dumps(comment()).encode()
            self.queue.authorize(self.repo, self.url)
            self.add()
            self.assertEqual(
                conn.request.call_args.args, ("GET", "/repos/example/rounding/issues/comments/345")
            )

    _original_reader = staticmethod(consent._read_github)
