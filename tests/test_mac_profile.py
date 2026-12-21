import os
import plistlib
import subprocess
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

from sweep_home import mac_profile, profile

ID = "a" * 24
INVITE = "v" * 43


class KeychainTests(unittest.TestCase):
    def test_native_calls_are_used_for_credential_actions(self):
        keychain = Mock()
        keychain.lookup.return_value = INVITE
        with patch.object(mac_profile, "_Keychain", return_value=keychain):
            self.assertEqual(mac_profile.credential("lookup", ID), INVITE)
            mac_profile.credential("store", ID, INVITE)
            mac_profile.credential("clear", ID)
        keychain.lookup.assert_called_once_with(ID)
        keychain.store.assert_called_once_with(ID, INVITE)
        keychain.clear.assert_called_once_with(ID)

    def test_update_adds_only_when_item_is_absent_and_retries_duplicates(self):
        keychain = object.__new__(mac_profile._Keychain)
        keychain.sec = Mock()
        keychain.sec.SecItemUpdate.side_effect = [mac_profile._ITEM_NOT_FOUND, 0]
        keychain.sec.SecItemAdd.return_value = mac_profile._DUPLICATE_ITEM
        with patch.object(keychain, "_attributes", side_effect=lambda *a, **k: nullcontext(object())):
            keychain.store(ID, INVITE)
        self.assertEqual(keychain.sec.SecItemUpdate.call_count, 2)
        self.assertEqual(keychain.sec.SecItemAdd.call_count, 1)

    def test_keychain_denial_reports_help_without_returning_the_invitation(self):
        keychain = object.__new__(mac_profile._Keychain)
        keychain.sec = Mock()
        keychain.sec.SecItemCopyMatching.return_value = -25308
        with (
            patch.object(keychain, "_attributes", return_value=nullcontext(object())),
            self.assertRaisesRegex(profile.ProfileError, "Unlock your macOS Keychain") as error,
        ):
            keychain.lookup(ID)
        self.assertNotIn(INVITE, str(error.exception))

    @unittest.skipUnless(sys.platform == "darwin", "Native macOS Security.framework read")
    def test_native_keychain_lookup_for_unused_account(self):
        try:
            self.assertIsNone(mac_profile.credential("lookup", uuid4().hex[:24]))
        except mac_profile._KeychainError as error:
            if error.status in {-25291, -25308}:
                self.skipTest("Runner has no accessible macOS user Keychain")
            raise


class LaunchAgentFormatTests(unittest.TestCase):
    def test_source_and_app_commands_preserve_paths_without_a_shell(self):
        executable = str(Path(sys.executable).absolute())
        root = Path(executable).parent / "Some Folder & App.app"
        bundled = str(root / "Contents" / "MacOS" / "OSS-Sweep-Home")
        for args in (
            [bundled, "--resume"],
            [executable, "-E", str(root / "launch.py"), "--resume"],
        ):
            with self.subTest(args=args):
                raw = mac_profile.startup_value(ID, args)
                self.assertNotIn(INVITE.encode(), raw)
                self.assertEqual(
                    plistlib.loads(raw),
                    {
                        "Label": "org.oss-sweep.home.volunteer." + ID,
                        "LimitLoadToSessionType": "Aqua",
                        "ProgramArguments": args,
                        "RunAtLoad": True,
                    },
                )

    def test_invalid_or_secret_arguments_are_rejected(self):
        for args in (
            ["python", "--resume"],
            [sys.executable, "--resume", INVITE],
            [sys.executable, "-c", "anything", "--resume"],
        ):
            with self.subTest(args=args), self.assertRaises(profile.ProfileError):
                mac_profile.startup_value(ID, args)


@unittest.skipUnless(os.name == "posix", "LaunchAgents require POSIX ownership and mode checks")
class LaunchAgentFileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(mac_profile.Path, "home", return_value=self.root))
        self.path = self.root / "Library" / "LaunchAgents" / f"org.oss-sweep.home.volunteer.{ID}.plist"
        self.raw = mac_profile.startup_value(ID, [sys.executable, "--resume"])

    def test_enable_and_forget_use_only_the_temporary_user_launchagents_directory(self):
        self.assertIsNone(mac_profile.read_startup(ID))
        self.assertFalse(self.path.parent.exists())
        mac_profile.write_startup(ID, self.raw)
        self.assertEqual(mac_profile.read_startup(ID), self.raw)
        if sys.platform == "darwin":
            subprocess.run(
                ["/usr/bin/plutil", "-lint", str(self.path)],
                check=True,
                capture_output=True,
                timeout=10,
            )
        mac_profile.write_startup(ID, None)
        mac_profile.write_startup(ID, None)
        self.assertIsNone(mac_profile.read_startup(ID))

    def test_refuses_to_change_foreign_files_or_follow_symlinks(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b"foreign launch agent")
        with self.assertRaisesRegex(profile.ProfileError, "has changed"):
            mac_profile.write_startup(ID, None)
        with self.assertRaisesRegex(profile.ProfileError, "has changed"):
            mac_profile.write_startup(ID, self.raw)
        self.assertEqual(self.path.read_bytes(), b"foreign launch agent")
        outside = self.root / "another.plist"
        outside.write_bytes(self.raw)
        self.path.unlink()
        self.path.symlink_to(outside)
        with self.assertRaisesRegex(profile.ProfileError, "regular, user-owned"):
            mac_profile.write_startup(ID, None)
        self.assertEqual(outside.read_bytes(), self.raw)

    def test_refuses_a_launchagents_directory_writable_by_other_users(self):
        self.path.parent.mkdir(parents=True)
        self.path.parent.chmod(0o777)
        with self.assertRaisesRegex(profile.ProfileError, "private, user-owned"):
            mac_profile.write_startup(ID, self.raw)
        self.assertFalse(self.path.exists())
