"""Local preflight checks for starting a volunteer task."""

import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

from .mac_resources import Darwin

_PROC = Path("/proc")
_POWER_SUPPLIES = Path("/sys/class/power_supply")
_MIB = 1024**2


class _Linux:
    @staticmethod
    def idle_seconds():
        result = subprocess.run(
            [
                "/usr/bin/loginctl",
                "show-session",
                "self",
                "--no-pager",
                "--property=Active,Remote,Type,IdleHint,IdleSinceHintMonotonic",
            ],
            env={"LC_ALL": "C", "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/run/dbus/system_bus_socket"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="ascii",
            check=True,
            timeout=2,
        )
        properties = dict(line.split("=", 1) for line in result.stdout.splitlines())
        if (
            properties.get("Active") != "yes"
            or properties.get("Remote") != "no"
            or properties.get("Type") not in {"x11", "wayland", "mir"}
        ):
            return None
        hint = properties.get("IdleHint")
        if hint == "no":
            return 0
        if hint != "yes":
            return None
        since = int(properties.get("IdleSinceHintMonotonic", "0"))
        now = time.monotonic_ns() // 1000
        return (now - since) // 1_000_000 if 0 < since <= now else None

    @staticmethod
    def on_ac():
        offline = False
        for supply in _POWER_SUPPLIES.iterdir():
            try:
                kind = (supply / "type").read_text(encoding="ascii").strip()
                if kind not in {"Mains", "Wireless", "USB"} and not kind.startswith("USB_"):
                    continue
                try:
                    scope = (supply / "scope").read_text(encoding="ascii").strip()
                except FileNotFoundError:
                    scope = "Unknown"
                if scope != "System" and (kind != "Mains" or scope != "Unknown"):
                    continue
                online = (supply / "online").read_text(encoding="ascii").strip()
            except (OSError, UnicodeError):
                continue
            if online in {"1", "2"}:
                return True
            offline |= online == "0"
        return False if offline else None

    @staticmethod
    def cpu_times():
        with (_PROC / "stat").open(encoding="ascii") as stream:
            label, *fields = stream.readline().split()
        if label != "cpu" or len(fields) < 8:
            return None
        # Guest and guest_nice after the first eight fields already count in user and nice.
        ticks = [int(value) for value in fields[:8]]
        if min(ticks) < 0:
            return None
        return sum(ticks), ticks[3] + ticks[4]

    @staticmethod
    def available_bytes():
        with (_PROC / "meminfo").open(encoding="ascii") as stream:
            for line in stream:
                if line.startswith("MemAvailable:"):
                    _, amount, unit = line.split()
                    value = int(amount)
                    return value * 1024 if unit == "kB" and value >= 0 else None
        return None


class _InputInfo(ctypes.Structure):
    _fields_ = [("length", wintypes.UINT), ("tick", wintypes.DWORD)]


class _PowerStatus(ctypes.Structure):
    _fields_ = [
        ("ac", wintypes.BYTE),
        ("battery_flag", wintypes.BYTE),
        ("battery_percent", wintypes.BYTE),
        ("battery_saver", wintypes.BYTE),
        ("battery_seconds", wintypes.DWORD),
        ("full_battery_seconds", wintypes.DWORD),
    ]


class _MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.DWORD),
        ("load", wintypes.DWORD),
        ("total_physical", ctypes.c_uint64),
        ("available_physical", ctypes.c_uint64),
        ("total_page_file", ctypes.c_uint64),
        ("available_page_file", ctypes.c_uint64),
        ("total_virtual", ctypes.c_uint64),
        ("available_virtual", ctypes.c_uint64),
        ("available_extended_virtual", ctypes.c_uint64),
    ]


def _filetime(value):
    return (value.dwHighDateTime << 32) | value.dwLowDateTime


class _Windows:
    def __init__(self):
        self.kernel = ctypes.WinDLL("kernel32")
        self.user = ctypes.WinDLL("user32")
        self.kernel.GetTickCount64.restype = ctypes.c_uint64
        self.kernel.GetActiveProcessorGroupCount.restype = wintypes.WORD
        self.kernel.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]

    def idle_seconds(self):
        session = wintypes.DWORD()
        if (
            not self.kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
            or session.value == 0
        ):
            return None
        stamp = _InputInfo(length=ctypes.sizeof(_InputInfo))
        if not self.user.GetLastInputInfo(ctypes.byref(stamp)):
            return None
        uptime = self.kernel.GetTickCount64()
        elapsed = (uptime - stamp.tick) & 0xFFFFFFFF
        # A future input timestamp can otherwise look like 49 days of inactivity.
        return elapsed // 1000 if elapsed <= min(uptime, 0x7FFFFFFF) else None

    def on_ac(self):
        status = _PowerStatus()
        if self.kernel.GetSystemPowerStatus(ctypes.byref(status)) and status.ac in {0, 1}:
            return status.ac == 1
        return None

    def cpu_times(self):
        # GetSystemTimes only covers the current processor group on systems with multiple groups.
        if self.kernel.GetActiveProcessorGroupCount() != 1:
            return None
        idle = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        if self.kernel.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return _filetime(kernel) + _filetime(user), _filetime(idle)
        return None

    def available_bytes(self):
        status = _MemoryStatus(length=ctypes.sizeof(_MemoryStatus))
        if self.kernel.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.available_physical
        return None


def _probe(backend, name):
    if backend is None:
        return None
    try:
        return getattr(backend, name)()
    except (AttributeError, OSError, ValueError, subprocess.SubprocessError):
        return None


class Gates:
    """Check only enabled gates and sample CPU across successive polls."""

    def __init__(self, idle_minutes=0, ac_only=False, max_cpu_percent=0, min_free_mb=0):
        for name, value in (
            ("idle_minutes", idle_minutes),
            ("max_cpu_percent", max_cpu_percent),
            ("min_free_mb", min_free_mb),
        ):
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer.")
        if max_cpu_percent > 100:
            raise ValueError("max_cpu_percent must be between 0 and 100.")
        if type(ac_only) is not bool:
            raise ValueError("ac_only must be a boolean.")
        self._idle_seconds = idle_minutes * 60
        self._ac_only = ac_only
        self._max_cpu_percent = max_cpu_percent
        self._min_free_bytes = min_free_mb * _MIB
        self._cpu_sample = None
        self._cpu_observation = None
        self._backend = None
        if any((idle_minutes, ac_only, max_cpu_percent, min_free_mb)):
            if sys.platform == "win32":
                try:
                    self._backend = _Windows()
                except (AttributeError, OSError):
                    pass
            elif sys.platform == "linux":
                self._backend = _Linux()
            elif sys.platform == "darwin":
                self._backend = Darwin()

    def _cpu_block(self):
        now = time.monotonic()
        if self._cpu_observation is not None and now - self._cpu_observation[0] < 3:
            return self._cpu_observation[1]
        self._cpu_observation = None
        sample = _probe(self._backend, "cpu_times")
        previous, self._cpu_sample = self._cpu_sample, (sample, now) if sample is not None else None
        if sample is None:
            return "CPU usage is unavailable."
        if previous is None or now - previous[1] > 120:
            return "Waiting for a recent CPU usage sample."
        (previous_total, previous_idle), _ = previous
        total, idle = sample[0] - previous_total, sample[1] - previous_idle
        if total <= 0 or not 0 <= idle <= total:
            return "Waiting for a recent CPU usage sample."
        reason = (
            "CPU usage exceeds your limit."
            if (total - idle) * 100 > total * self._max_cpu_percent
            else None
        )
        self._cpu_observation = now, reason
        return reason

    def blocked(self) -> str | None:
        """Return the first selected reason to wait, or None when work can start."""
        cpu_reason = self._cpu_block() if self._max_cpu_percent else None
        if self._ac_only:
            ac = _probe(self._backend, "on_ac")
            if ac is None:
                return "AC power status is unavailable."
            if not ac:
                return "Waiting for AC power."
        if self._idle_seconds:
            idle = _probe(self._backend, "idle_seconds")
            if idle is None:
                return "Desktop idle time is unavailable."
            if idle < self._idle_seconds:
                return "Waiting for the desktop to become idle."
        if self._min_free_bytes:
            available = _probe(self._backend, "available_bytes")
            if available is None:
                return "Available physical memory is unknown."
            if available < self._min_free_bytes:
                return "Available physical memory is below your limit."
        return cpu_reason
