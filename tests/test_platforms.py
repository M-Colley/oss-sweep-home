"""Packaging names and platform-specific profile selection."""

import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import build
from sweep_home import session


class PackagingTests(unittest.TestCase):
    def test_artifacts_for_public_builds_are_distinct(self):
        for os_name, arch, suffix in [
            ("darwin", "arm64", "-macos-arm64.zip"),
            ("darwin", "x86_64", "-macos-x86_64.zip"),
            ("win32", "AMD64", ".exe"),
            ("linux", "x86_64", ""),
        ]:
            with self.subTest(os=os_name, arch=arch):
                self.assertEqual(build.target(os_name, arch), "OSS-Sweep-Home" + suffix)
        for os_name, arch in [
            ("win32", "arm64"),
            ("darwin", "i386"),
            ("linux", "i686"),
            ("freebsd", "amd64"),
        ]:
            with self.assertRaises(ValueError):
                build.target(os_name, arch)

    def test_mac_state_retains_existing_source_ledger(self):
        with TemporaryDirectory() as temp:
            home = Path(temp)
            current = home / "Library" / "Application Support" / "OSS Sweep Home"
            legacy = home / ".local" / "state" / "oss-sweep-home"
            with (
                patch.object(session, "os", name="posix", environ={}) as fake_os,
                patch.object(sys, "platform", "darwin"),
                patch.object(Path, "home", return_value=home),
            ):
                fake_os.name = "posix"
                self.assertEqual(session.state_root(), current)
                legacy.mkdir(parents=True)
                (legacy / "budget.sqlite3").touch()
                self.assertEqual(session.state_root(), legacy)
                current.mkdir(parents=True)
                self.assertEqual(session.state_root(), current)

    @unittest.skipUnless(sys.platform == "darwin", "Native macOS CI")
    def test_mac_desktop_uses_aqua_and_supports_sign_in(self):
        import tkinter as tk

        from sweep_home.desktop import Window

        with (
            TemporaryDirectory() as temp,
            patch.object(Path, "home", return_value=Path(temp)),
            patch.dict(os.environ, {"XDG_STATE_HOME": temp}),
        ):
            root = tk.Tk()
            root.withdraw()
            try:
                view = Window(root)
                self.assertTrue(view.mac)
                view.volunteer()
                root.update_idletasks()
                self.assertEqual(str(view.go["state"]), "normal")
                self.assertTrue(root.tk.call("info", "commands", "tk::mac::Quit"))
                self.assertEqual(
                    session.state_root(),
                    Path(temp) / "Library" / "Application Support" / "OSS Sweep Home",
                )
            finally:
                root.destroy()
