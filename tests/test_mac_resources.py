import ctypes
import sys
import time
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, call, patch

from sweep_home import mac_resources, resources


class DarwinTests(unittest.TestCase):
    def setUp(self):
        self.api = {}
        function = patch.object(mac_resources, "_function", side_effect=self._function)
        function.start()
        self.addCleanup(function.stop)
        self.platform = patch.object(resources.sys, "platform", "darwin")
        self.platform.start()
        self.addCleanup(self.platform.stop)

    def _function(self, path, name, returns, *args):
        return self.api[name]

    def test_idle_uses_active_console_and_releases_copied_values(self):
        elapsed = Mock(return_value=187.9)
        release = Mock()
        self.api.update(
            CGSessionCopyCurrentDictionary=Mock(return_value=11),
            CFStringCreateWithCString=Mock(return_value=12),
            CFDictionaryGetValue=Mock(return_value=13),
            CFBooleanGetValue=Mock(return_value=True),
            CGEventSourceSecondsSinceLastEventType=elapsed,
            CFRelease=release,
        )
        self.assertIsNone(resources.Gates(idle_minutes=3).blocked())
        elapsed.assert_called_once_with(0, 0xFFFFFFFF)
        self.assertEqual(release.call_args_list, [call(12), call(11)])
        for invalid in (float("inf"), float("nan"), sys.float_info.max, -1.0):
            with self.subTest(invalid=invalid):
                elapsed.return_value = invalid
                self.assertIn("idle time is unavailable", resources.Gates(idle_minutes=1).blocked())
        elapsed.reset_mock()
        self.api["CFBooleanGetValue"].return_value = False
        self.assertIsNone(mac_resources.Darwin.idle_seconds())
        self.api["CGSessionCopyCurrentDictionary"].return_value = None
        self.assertIsNone(mac_resources.Darwin.idle_seconds())
        elapsed.assert_not_called()

    def test_power_consumed_by_the_host_distinguishes_ac_battery_and_ups(self):
        release = Mock()
        self.api.update(
            IOPSCopyPowerSourcesInfo=Mock(return_value=201),
            IOPSGetProvidingPowerSourceType=Mock(return_value=202),
            CFRelease=release,
        )
        for name, result in (
            (b"AC Power", None),
            (b"Battery Power", "Waiting for AC power."),
            (b"UPS Power", "Waiting for AC power."),
            (b"Unknown", "AC power status is unavailable."),
        ):
            with self.subTest(name=name):

                def copy_value(_source, out, _capacity, _encoding):
                    out.value = name
                    return True

                self.api["CFStringGetCString"] = copy_value
                self.assertEqual(resources.Gates(ac_only=True).blocked(), result)
        self.assertEqual(release.call_args_list, [call(201)] * 4)
        self.api["IOPSCopyPowerSourcesInfo"].return_value = None
        self.assertIsNone(mac_resources.Darwin.on_ac())
        self.assertEqual(release.call_count, 4)

    def test_mach_cpu_and_memory_use_exact_sizes_and_recoverable_pages(self):
        def clock(port, flavor, target, count):
            self.assertEqual((port, flavor, count._obj.value), (7, 3, 4))
            target._obj[:] = (120, 80, 790, 10)
            return 0

        def page_size(port, output):
            self.assertEqual(port, 7)
            output._obj.value = 16384
            return 0

        def memory(port, flavor, target, count):
            self.assertEqual((port, flavor, count._obj.value), (7, 4, 24))
            stats = target._obj
            stats.free = 8192
            stats.purgeable = 16384
            stats.speculative = 2048
            stats.inactive = 16384
            return 0

        self.api.update(host_statistics=clock, host_page_size=page_size, host_statistics64=memory)
        self.assertEqual(ctypes.sizeof(mac_resources._MemoryStats), 96)
        self.assertEqual(mac_resources._MemoryStats.purgeable.offset, 88)
        with patch.object(mac_resources, "_host_port", side_effect=lambda: nullcontext(7)):
            self.assertEqual(mac_resources.Darwin.cpu_times(), (1000, 790))
            self.assertIsNone(resources.Gates(min_free_mb=384).blocked())
            self.assertIn("below your limit", resources.Gates(min_free_mb=385).blocked())
            self.api["host_statistics64"] = Mock(return_value=1)
            self.assertIn("memory is unknown", resources.Gates(min_free_mb=1).blocked())

    def test_missing_native_symbol_is_unavailable(self):
        with patch.object(mac_resources, "_function", side_effect=AttributeError("internal symbol")):
            self.assertEqual(resources.Gates(ac_only=True).blocked(), "AC power status is unavailable.")


@unittest.skipUnless(sys.platform == "darwin", "macOS native API smoke")
class DarwinSmokeTests(unittest.TestCase):
    def test_native_mach_iokit_and_quartz(self):
        backend = mac_resources.Darwin()
        memory = backend.available_bytes()
        self.assertIsInstance(memory, int)
        self.assertGreater(memory, 0)
        self.assertIn(type(backend.on_ac()), (bool, type(None)))
        idle = backend.idle_seconds()
        self.assertTrue(idle is None or idle >= 0)
        gate = resources.Gates(max_cpu_percent=100)
        self.assertIn("sample", gate.blocked())
        time.sleep(1.05)
        self.assertIsNone(gate.blocked())
