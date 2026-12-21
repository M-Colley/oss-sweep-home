"""Local macOS resource probes using the system libraries."""

import ctypes
from contextlib import contextmanager
from functools import cache

_FRAMEWORKS = "/System/Library/Frameworks"
_CORE = f"{_FRAMEWORKS}/CoreFoundation.framework/CoreFoundation"
_GRAPHICS = f"{_FRAMEWORKS}/CoreGraphics.framework/CoreGraphics"
_IOKIT = f"{_FRAMEWORKS}/IOKit.framework/IOKit"
_SYSTEM = "/usr/lib/libSystem.B.dylib"
_COMBINED_SESSION_STATE = 0
_ANY_INPUT_EVENT = 0xFFFFFFFF
_CF_STRING_ASCII = 0x0600
_HOST_CPU_LOAD_INFO = 3
_HOST_VM_INFO64 = 4
_CPU_STATE_IDLE = 2


class _MemoryStats(ctypes.Structure):
    # HOST_VM_INFO64_REV0 ends just before decompressions in vm_statistics64.
    _fields_ = [
        ("free", ctypes.c_uint32),
        ("active", ctypes.c_uint32),
        ("inactive", ctypes.c_uint32),
        ("wired", ctypes.c_uint32),
        ("events", ctypes.c_uint64 * 9),
        ("purgeable", ctypes.c_uint32),
        ("speculative", ctypes.c_uint32),
    ]


@cache
def _library(path):
    return ctypes.CDLL(path)


def _function(path, name, returns, *args):
    function = getattr(_library(path), name)
    function.restype = returns
    function.argtypes = args
    return function


@contextmanager
def _owned_cf(value):
    try:
        yield value
    finally:
        if value:
            _function(_CORE, "CFRelease", None, ctypes.c_void_p)(value)


@contextmanager
def _host_port():
    native = _library(_SYSTEM)
    task = ctypes.c_uint32.in_dll(native, "mach_task_self_").value
    acquire = _function(_SYSTEM, "mach_host_self", ctypes.c_uint32)
    release = _function(_SYSTEM, "mach_port_deallocate", ctypes.c_int, ctypes.c_uint32, ctypes.c_uint32)
    host = acquire()
    try:
        yield host
    finally:
        if host:
            release(task, host)


def _statistics(name, host, flavor, target):
    fetch = _function(
        _SYSTEM,
        name,
        ctypes.c_int,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint32),
    )
    expected = ctypes.sizeof(target) // ctypes.sizeof(ctypes.c_int32)
    count = ctypes.c_uint32(expected)
    return (
        fetch(host, flavor, ctypes.byref(target), ctypes.byref(count)) == 0 and count.value == expected
    )


class Darwin:
    """Use native probes with no subprocesses or privileged access."""

    @staticmethod
    def idle_seconds():
        current = _function(_GRAPHICS, "CGSessionCopyCurrentDictionary", ctypes.c_void_p)
        key_from_text = _function(
            _CORE,
            "CFStringCreateWithCString",
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_uint32,
        )
        get_value = _function(
            _CORE, "CFDictionaryGetValue", ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p
        )
        get_bool = _function(_CORE, "CFBooleanGetValue", ctypes.c_ubyte, ctypes.c_void_p)
        with _owned_cf(current()) as session:
            if not session:
                return None
            with _owned_cf(key_from_text(None, b"kCGSessionOnConsoleKey", _CF_STRING_ASCII)) as key:
                on_console = get_value(session, key) if key else None
                if not on_console or not get_bool(on_console):
                    return None
            elapsed = _function(
                _GRAPHICS,
                "CGEventSourceSecondsSinceLastEventType",
                ctypes.c_double,
                ctypes.c_int32,
                ctypes.c_uint32,
            )
            seconds = elapsed(_COMBINED_SESSION_STATE, _ANY_INPUT_EVENT)
        return int(seconds) if 0 <= seconds < 2**31 else None

    @staticmethod
    def on_ac():
        snapshot = _function(_IOKIT, "IOPSCopyPowerSourcesInfo", ctypes.c_void_p)
        providing = _function(
            _IOKIT, "IOPSGetProvidingPowerSourceType", ctypes.c_void_p, ctypes.c_void_p
        )
        get_text = _function(
            _CORE,
            "CFStringGetCString",
            ctypes.c_ubyte,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_char),
            ctypes.c_long,
            ctypes.c_uint32,
        )
        with _owned_cf(snapshot()) as power:
            source = providing(power) if power else None
            buffer = ctypes.create_string_buffer(32)
            if not source or not get_text(source, buffer, len(buffer), _CF_STRING_ASCII):
                return None
            if buffer.value == b"AC Power":
                return True
            if buffer.value in {b"Battery Power", b"UPS Power"}:
                return False
        return None

    @staticmethod
    def cpu_times():
        ticks = (ctypes.c_uint32 * 4)()
        with _host_port() as host:
            if host and _statistics("host_statistics", host, _HOST_CPU_LOAD_INFO, ticks):
                return sum(ticks), ticks[_CPU_STATE_IDLE]
        return None

    @staticmethod
    def available_bytes():
        page_size = ctypes.c_size_t()
        stats = _MemoryStats()
        get_page_size = _function(
            _SYSTEM, "host_page_size", ctypes.c_int, ctypes.c_uint32, ctypes.POINTER(ctypes.c_size_t)
        )
        with _host_port() as host:
            if not host or get_page_size(host, ctypes.byref(page_size)) != 0 or not page_size.value:
                return None
            if _statistics("host_statistics64", host, _HOST_VM_INFO64, stats):
                # The free count already contains speculative pages.
                return (stats.free + stats.purgeable) * page_size.value
        return None
