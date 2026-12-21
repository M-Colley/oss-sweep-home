import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from sweep_home import profile

INVITE = "v" * 43
SETTINGS = {
    "url": "https://coordinator.example/",
    "repo": "example/project",
    "daily": 12000,
    "package": 6000,
    "jobs": 2,
    "idle_minutes": 5,
    "ac_only": True,
    "max_cpu_percent": 20,
    "min_free_mb": 1024,
}
LAUNCH_ARGS = [sys.executable, "--resume"]


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.root / profile.PROFILE_FILE
        self.secrets = {}
        self.startup = {}
        self.credentials = self.enterContext(patch.object(profile, "_credential", self.credential))
        self.read_startup = self.enterContext(patch.object(profile, "_read_startup", self.startup.get))
        self.write_startup = self.enterContext(patch.object(profile, "_write_startup", self.login))

    def credential(self, action, identifier, value=None):
        if action == "lookup":
            return self.secrets.get(identifier)
        if action == "clear":
            self.secrets.pop(identifier, None)
        else:
            self.secrets[identifier] = value
        return None

    def login(self, identifier, value):
        if value is None:
            self.startup.pop(identifier, None)
        else:
            self.startup[identifier] = value

    def test_round_trip_has_no_plaintext_invitation_and_signin_is_opt_in(self):
        profile.save(self.root, SETTINGS, INVITE, autostart=False)
        expected = {**SETTINGS, "url": "https://coordinator.example", "autostart": False}
        self.assertEqual(profile.load(self.root), (expected, INVITE))
        self.assertEqual(json.loads(self.file.read_bytes()), expected)
        self.assertNotIn(INVITE.encode(), self.file.read_bytes())
        self.assertEqual(self.startup, {})

        with patch.object(profile, "_launch_args", return_value=LAUNCH_ARGS):
            profile.save(self.root, SETTINGS, INVITE, autostart=True)
        self.assertTrue(profile.load(self.root)[0]["autostart"])
        command = next(iter(self.startup.values()))
        if isinstance(command, bytes):
            command = command.decode()
        self.assertIn("--resume", command)
        self.assertNotIn(INVITE, command)

        profile.save(self.root, SETTINGS, INVITE, autostart=False)
        self.assertEqual(self.startup, {})
        self.assertEqual(profile.load(self.root), (expected, INVITE))

    def test_changed_budget_or_destination_cannot_load_the_credential(self):
        profile.save(self.root, SETTINGS, INVITE, autostart=False)
        settings, _ = profile.load(self.root)
        for field, value in {
            "url": "https://different.example",
            "repo": "example/other",
            "daily": 50000,
            "package": 12000,
            "ac_only": False,
            "autostart": True,
        }.items():
            with self.subTest(field=field):
                self.file.write_text(json.dumps({**settings, field: value}), encoding="ascii")
                with self.assertRaisesRegex(profile.ProfileError, "settings changed"):
                    profile.load(self.root)

    def test_invalid_settings_are_rejected_before_credentials_or_login_changes(self):
        for overrides in (
            {"api_key": "ignored"},
            {"package": 1800},
            {"jobs": 11},
            {"url": "https://coordinator.example/path"},
            {"ac_only": "yes"},
            {"max_cpu_percent": 101},
            {"autostart": True},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                profile.save(self.root, {**SETTINGS, **overrides}, INVITE, autostart=False)
        with self.assertRaises(ValueError):
            profile.save(self.root, SETTINGS, "sk-" + "0" * 40, autostart=False)
        self.assertFalse(self.file.exists())
        self.assertFalse(self.secrets)
        self.assertFalse(self.startup)

    def test_credential_failure_does_not_save_profile_or_register_login(self):
        with (
            patch.object(profile, "_launch_args", return_value=LAUNCH_ARGS),
            patch.object(profile, "_credential", side_effect=profile.ProfileError("locked keyring")),
            self.assertRaisesRegex(profile.ProfileError, "locked keyring"),
        ):
            profile.save(self.root, SETTINGS, INVITE, autostart=True)
        self.assertFalse(self.file.exists())
        self.assertFalse(self.startup)

    def test_failed_registration_preserves_previous_settings_and_invitation(self):
        profile.save(self.root, SETTINGS, INVITE, autostart=False)
        previous = profile.load(self.root)
        with (
            patch.object(profile, "_launch_args", return_value=LAUNCH_ARGS),
            patch.object(profile, "_write_startup", side_effect=OSError("registration denied")),
            self.assertRaises(profile.ProfileError),
        ):
            profile.save(self.root, {**SETTINGS, "daily": 20000}, "w" * 43, autostart=True)
        self.assertEqual(profile.load(self.root), previous)
        self.assertEqual(self.startup, {})

    def test_failed_profile_write_rolls_back_new_secret_and_login_registration(self):
        with (
            patch.object(profile, "_launch_args", return_value=LAUNCH_ARGS),
            patch.object(profile, "_atomic", side_effect=OSError("disk full")),
            self.assertRaises(profile.ProfileError),
        ):
            profile.save(self.root, SETTINGS, INVITE, autostart=True)
        self.assertFalse(self.file.exists())
        self.assertFalse(self.secrets)
        self.assertFalse(self.startup)

    def test_forget_removes_settings_login_and_credential(self):
        with patch.object(profile, "_launch_args", return_value=LAUNCH_ARGS):
            profile.save(self.root, SETTINGS, INVITE, autostart=True)
        profile.forget(self.root)
        profile.forget(self.root)
        self.assertFalse(self.file.exists())
        self.assertFalse(self.secrets)
        self.assertFalse(self.startup)
        with self.assertRaisesRegex(profile.ProfileError, "No volunteer profile"):
            profile.load(self.root)

    def test_malformed_and_duplicate_profile_fields_fail_closed(self):
        profile.save(self.root, SETTINGS, INVITE, autostart=False)
        for raw in (b"[]", b'{"jobs":1,"jobs":2}', b"x" * 4097):
            self.file.write_bytes(raw)
            with self.subTest(raw=raw[:30]), self.assertRaises(profile.ProfileError):
                profile.load(self.root)

    def test_forget_disarms_profile_and_deletes_credential_if_login_removal_fails(self):
        profile.save(self.root, SETTINGS, INVITE, autostart=False)
        with (
            patch.object(profile, "_write_startup", side_effect=OSError("registration denied")),
            self.assertRaises(profile.ProfileError),
        ):
            profile.forget(self.root)
        self.assertFalse(self.file.exists())
        self.assertFalse(self.secrets)


class PlatformTests(unittest.TestCase):
    def test_linux_secret_tool_passes_secret_only_on_standard_input(self):
        success = subprocess.CompletedProcess([], 0, stdout=b"", stderr=b"")
        with (
            patch.object(profile.shutil, "which", return_value="/usr/bin/secret-tool"),
            patch.object(profile.subprocess, "run", return_value=success) as run,
        ):
            profile._linux_credential("store", "profile-id", INVITE)
        self.assertNotIn(INVITE, str(run.call_args.args))
        self.assertEqual(run.call_args.kwargs["input"], INVITE.encode())
        self.assertNotIn("shell", run.call_args.kwargs)

    def test_linux_keyring_absence_and_missing_secret_are_distinct(self):
        with patch.object(profile.shutil, "which", return_value=None):
            with self.assertRaisesRegex(profile.ProfileError, "secret-tool"):
                profile._linux_credential("lookup", "profile-id", None)
        with (
            patch.object(profile.shutil, "which", return_value="/usr/bin/secret-tool"),
            patch.object(
                profile.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, b"", b"")
            ),
        ):
            self.assertIsNone(profile._linux_credential("lookup", "profile-id", None))

    def test_desktop_exec_quotes_spaces_and_does_not_use_a_shell(self):
        value = profile._desktop_value(["/some path/python", "/app path/launch.py", "--resume"])
        self.assertIn(b'Exec="/some path/python" "/app path/launch.py" "--resume"\n', value)

    def test_launch_uses_absolute_source_entry_point_or_frozen_executable(self):
        with patch.object(profile.sys, "frozen", False, create=True):
            source = profile._launch_args()
        self.assertTrue(Path(source[0]).is_absolute())
        self.assertEqual(Path(source[-2]).name, "launch.py")
        self.assertEqual(source[-1], "--resume")
        with patch.object(profile.sys, "frozen", True, create=True):
            self.assertEqual(profile._launch_args(), [sys.executable, "--resume"])

    @unittest.skipUnless(sys.platform == "win32", "Native Windows Credential Manager read")
    def test_native_credential_lookup_of_unused_id(self):
        self.assertIsNone(profile._windows_credential("lookup", uuid4().hex, None))
