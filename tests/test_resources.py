import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sweep_home import resources


class GatesTests(unittest.TestCase):
    def setUp(self):
        self.platform = patch.object(resources.sys, "platform", "linux")
        self.platform.start()
        self.addCleanup(self.platform.stop)
        self.linux = patch.object(resources, "_Linux")
        self.host = self.linux.start().return_value
        self.addCleanup(self.linux.stop)

    def test_validate_settings(self):
        for kwargs in (
            {"idle_minutes": -1},
            {"idle_minutes": True},
            {"ac_only": 1},
            {"max_cpu_percent": 101},
            {"max_cpu_percent": 12.5},
            {"min_free_mb": "256"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                resources.Gates(**kwargs)

    def test_disabled_probes_do_not_run(self):
        self.assertIsNone(resources.Gates().blocked())
        self.assertEqual(self.host.mock_calls, [])
        self.host.available_bytes.return_value = 128 * 1024**2
        self.assertIsNone(resources.Gates(min_free_mb=128).blocked())
        self.host.available_bytes.assert_called_once_with()
        self.host.cpu_times.assert_not_called()
        self.host.idle_seconds.assert_not_called()
        self.host.on_ac.assert_not_called()

    def test_all_enabled_constraints_must_pass(self):
        gate = resources.Gates(idle_minutes=5, ac_only=True, max_cpu_percent=50, min_free_mb=128)
        self.host.cpu_times.side_effect = [(100, 50), (200, 100), (300, 150), (400, 200)]
        self.host.on_ac.return_value = False
        self.assertIn("AC power", gate.blocked())
        self.host.on_ac.return_value = True
        self.host.idle_seconds.return_value = 299
        self.assertIn("idle", gate.blocked())
        self.host.idle_seconds.return_value = 300
        self.host.available_bytes.return_value = 128 * 1024**2 - 1
        self.assertIn("below your limit", gate.blocked())
        self.host.available_bytes.return_value += 1
        self.assertIsNone(gate.blocked())

    def test_rapid_preflights_reuse_cpu_but_recheck_other_gates(self):
        gate = resources.Gates(idle_minutes=1, ac_only=True, max_cpu_percent=50, min_free_mb=1)
        self.host.cpu_times.side_effect = [(100, 50), (200, 100), (300, 101)]
        self.host.on_ac.side_effect = [True, True, True, False, True]
        self.host.idle_seconds.return_value = 61
        self.host.available_bytes.return_value = 1024**2
        with patch.object(resources.time, "monotonic", side_effect=[0, 30, 30.1, 30.2, 33]):
            self.assertIn("sample", gate.blocked())
            self.assertIsNone(gate.blocked())
            self.assertIsNone(gate.blocked())
            self.assertIn("AC power", gate.blocked())
            self.assertIn("CPU usage exceeds", gate.blocked())
        self.assertEqual(self.host.cpu_times.call_count, 3)
        self.assertEqual(self.host.on_ac.call_count, 5)
        self.assertEqual(self.host.idle_seconds.call_count, 4)
        self.assertEqual(self.host.available_bytes.call_count, 4)

    def test_selected_missing_metrics_fail_closed(self):
        for kwargs, probe, reason in (
            ({"idle_minutes": 1}, "idle_seconds", "idle"),
            ({"ac_only": True}, "on_ac", "AC power"),
            ({"max_cpu_percent": 99}, "cpu_times", "CPU usage"),
            ({"min_free_mb": 1}, "available_bytes", "memory"),
        ):
            with self.subTest(probe=probe):
                method = getattr(self.host, probe)
                method.return_value = None
                self.assertIn(reason, resources.Gates(**kwargs).blocked())
                method.side_effect = OSError("private host details")
                self.assertIn(reason, resources.Gates(**kwargs).blocked())
                self.assertNotIn("private", resources.Gates(**kwargs).blocked())

    def test_unsupported_platform_blocks_only_selected_gates(self):
        with patch.object(resources.sys, "platform", "other"):
            self.assertIsNone(resources.Gates().blocked())
            self.assertIn("AC power status is unavailable", resources.Gates(ac_only=True).blocked())

    def test_cpu_uses_deltas_and_recovers_after_missing_or_stale_sample(self):
        gate = resources.Gates(max_cpu_percent=25)
        self.host.cpu_times.side_effect = [
            (100, 100),
            (200, 174),
            (300, 249),
            None,
            (500, 399),
            (600, 474),
            (10, 4),
            (110, 79),
        ]
        with patch.object(resources.time, "monotonic", side_effect=[0, 30, 60, 90, 120, 241, 271, 301]):
            self.assertIn("sample", gate.blocked())
            self.assertIn("exceeds", gate.blocked())
            self.assertIsNone(gate.blocked())
            self.assertIn("unavailable", gate.blocked())
            self.assertIn("sample", gate.blocked())
            self.assertIn("sample", gate.blocked())
            self.assertIn("sample", gate.blocked())
            self.assertIsNone(gate.blocked())


class LinuxProbesTests(unittest.TestCase):
    def test_proc_cpu_and_reclaimable_memory(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(resources, "_PROC", Path(folder)):
            (Path(folder) / "stat").write_text(
                "cpu  10 5 2 80 3 1 4 5 40 77\ncpu0 2 1\n", encoding="ascii"
            )
            (Path(folder) / "meminfo").write_text(
                "MemFree: 1 kB\nMemAvailable: 3141 kB\n", encoding="ascii"
            )
            self.assertEqual(resources._Linux.cpu_times(), (110, 83))
            self.assertEqual(resources._Linux.available_bytes(), 3141 * 1024)
            (Path(folder) / "meminfo").write_text("MemFree: 1 kB\n", encoding="ascii")
            self.assertIsNone(resources._Linux.available_bytes())

    def test_power_needs_an_external_system_supply(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(resources, "_POWER_SUPPLIES", Path(folder)),
        ):
            root = Path(folder)
            for name, kind, scope in (("battery", "Battery", "System"), ("peripheral", "USB", "Device")):
                supply = root / name
                supply.mkdir()
                (supply / "type").write_text(kind, encoding="ascii")
                (supply / "scope").write_text(scope, encoding="ascii")
                (supply / "online").write_text("1", encoding="ascii")
            self.assertIsNone(resources._Linux.on_ac())
            supply = root / "adapter"
            supply.mkdir()
            (supply / "type").write_text("Mains", encoding="ascii")
            for online, expected in (("0", False), ("1", True), ("confused", None)):
                with self.subTest(online=online):
                    (supply / "online").write_text(online, encoding="ascii")
                    self.assertIs(resources._Linux.on_ac(), expected)
            (supply / "type").write_text("USB_PD", encoding="ascii")
            (supply / "scope").write_text("System", encoding="ascii")
            (supply / "online").write_text("2", encoding="ascii")
            self.assertIs(resources._Linux.on_ac(), True)

    def test_logind_reads_current_active_local_graphical_session(self):
        status = "Active=yes\nRemote=no\nType=wayland\nIdleHint=yes\nIdleSinceHintMonotonic=5000000\n"
        with (
            patch.object(resources.subprocess, "run", return_value=Mock(stdout=status)) as run,
            patch.object(resources.time, "monotonic_ns", return_value=15_500_000_000),
        ):
            self.assertEqual(resources._Linux.idle_seconds(), 10)
            self.assertEqual(run.call_args.args[0][:3], ["/usr/bin/loginctl", "show-session", "self"])
            self.assertEqual(run.call_args.kwargs["timeout"], 2)
            self.assertIn("unix:", run.call_args.kwargs["env"]["DBUS_SYSTEM_BUS_ADDRESS"])
            for modified in (
                status.replace("Active=yes", "Active=no"),
                status.replace("Remote=no", "Remote=yes"),
                status.replace("wayland", "tty"),
                status.replace("5000000", "0"),
                status.replace("5000000", "999000000"),
            ):
                run.return_value.stdout = modified
                self.assertIsNone(resources._Linux.idle_seconds())
            run.return_value.stdout = status.replace("IdleHint=yes", "IdleHint=no")
            self.assertEqual(resources._Linux.idle_seconds(), 0)
            run.side_effect = subprocess.TimeoutExpired("loginctl", 2)
            self.assertIsNone(resources._probe(resources._Linux(), "idle_seconds"))


@unittest.skipUnless(sys.platform == "win32", "Windows native API smoke")
class WindowsSmokeTests(unittest.TestCase):
    def test_live_native_probes(self):
        windows = resources._Windows()
        memory = windows.available_bytes()
        self.assertIsInstance(memory, int)
        self.assertGreaterEqual(memory, 0)
        self.assertIn(windows.on_ac(), (True, False, None))
        idle = windows.idle_seconds()
        self.assertTrue(idle is None or idle >= 0)
        if windows.kernel.GetActiveProcessorGroupCount() == 1:
            gate = resources.Gates(max_cpu_percent=100)
            self.assertIn("sample", gate.blocked())
            time.sleep(0.25)
            self.assertIsNone(gate.blocked())
        else:
            self.assertIn("unavailable", resources.Gates(max_cpu_percent=100).blocked())
