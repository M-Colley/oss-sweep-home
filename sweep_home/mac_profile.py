"""Use the macOS user Keychain and an opt-in Aqua LaunchAgent."""

import ctypes
import os
import plistlib
import re
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path
from xml.parsers.expat import ExpatError

from .profile import _PROFILE_MAX, ProfileError, _atomic

_SERVICE = b"org.oss-sweep.home.volunteer"
_ITEM_NOT_FOUND = -25300
_DUPLICATE_ITEM = -25299
_KEYCHAIN_HELP = "Unlock your macOS Keychain and allow OSS Sweep Home to access its invitation."
_REF = ctypes.c_void_p
_INDEX = ctypes.c_long
_STATUS = ctypes.c_int32
_UTF8 = 0x08000100


class _KeychainError(ProfileError):
    def __init__(self, status):
        super().__init__(_KEYCHAIN_HELP)
        self.status = status


def _framework(name, signatures):
    library = ctypes.CDLL(f"/System/Library/Frameworks/{name}.framework/{name}")
    for symbol, (result, *args) in signatures.items():
        function = getattr(library, symbol)
        function.restype = result
        function.argtypes = args
    return library


def _constant(library, name):
    return _REF.in_dll(library, name).value


class _Keychain:
    def __init__(self):
        self.cf = _framework(
            "CoreFoundation",
            {
                "CFRelease": (None, _REF),
                "CFStringCreateWithCString": (_REF, _REF, ctypes.c_char_p, ctypes.c_uint32),
                "CFDataCreate": (_REF, _REF, ctypes.c_char_p, _INDEX),
                "CFDataGetLength": (_INDEX, _REF),
                "CFDataGetBytePtr": (_REF, _REF),
                "CFGetTypeID": (ctypes.c_ulong, _REF),
                "CFDataGetTypeID": (ctypes.c_ulong,),
                "CFDictionaryCreate": (
                    _REF,
                    _REF,
                    ctypes.POINTER(_REF),
                    ctypes.POINTER(_REF),
                    _INDEX,
                    _REF,
                    _REF,
                ),
            },
        )
        self.sec = _framework(
            "Security",
            {
                "SecItemCopyMatching": (_STATUS, _REF, ctypes.POINTER(_REF)),
                "SecItemAdd": (_STATUS, _REF, ctypes.POINTER(_REF)),
                "SecItemUpdate": (_STATUS, _REF, _REF),
                "SecItemDelete": (_STATUS, _REF),
            },
        )

    @contextmanager
    def _attributes(self, identifier=None, *, value=None, lookup=False):
        fields = {}
        with ExitStack() as stack:
            if identifier is not None:
                fields["kSecClass"] = _constant(self.sec, "kSecClassGenericPassword")
                for key, text in (
                    ("kSecAttrService", _SERVICE),
                    ("kSecAttrAccount", identifier.encode("ascii")),
                ):
                    ref = self.cf.CFStringCreateWithCString(None, text, _UTF8)
                    if not ref:
                        raise ProfileError(_KEYCHAIN_HELP)
                    stack.callback(self.cf.CFRelease, ref)
                    fields[key] = ref
            if value is not None:
                raw = value.encode("ascii")
                ref = self.cf.CFDataCreate(None, raw, len(raw))
                if not ref:
                    raise ProfileError(_KEYCHAIN_HELP)
                stack.callback(self.cf.CFRelease, ref)
                fields["kSecValueData"] = ref
            if lookup:
                fields["kSecReturnData"] = _constant(self.cf, "kCFBooleanTrue")
            keys = (_REF * len(fields))(*(_constant(self.sec, key) for key in fields))
            values = (_REF * len(fields))(*fields.values())
            key_callbacks = ctypes.c_byte.in_dll(self.cf, "kCFTypeDictionaryKeyCallBacks")
            value_callbacks = ctypes.c_byte.in_dll(self.cf, "kCFTypeDictionaryValueCallBacks")
            ref = self.cf.CFDictionaryCreate(
                None,
                keys,
                values,
                len(fields),
                ctypes.byref(key_callbacks),
                ctypes.byref(value_callbacks),
            )
            if not ref:
                raise ProfileError(_KEYCHAIN_HELP)
            stack.callback(self.cf.CFRelease, ref)
            yield ref

    def lookup(self, identifier):
        result = _REF()
        with self._attributes(identifier, lookup=True) as query:
            status = self.sec.SecItemCopyMatching(query, ctypes.byref(result))
        if status == _ITEM_NOT_FOUND:
            return None
        if status or not result:
            raise _KeychainError(status)
        try:
            if self.cf.CFGetTypeID(result) != self.cf.CFDataGetTypeID():
                raise ProfileError("The invitation credential is invalid. Save the profile again.")
            size = self.cf.CFDataGetLength(result)
            if not 0 < size <= 256:
                raise ProfileError("The invitation credential is invalid. Save the profile again.")
            data = self.cf.CFDataGetBytePtr(result)
            if not data:
                raise ProfileError("The invitation credential is invalid. Save the profile again.")
            return ctypes.string_at(data, size).decode("ascii")
        except UnicodeError:
            raise ProfileError("The invitation credential is invalid. Save the profile again.") from None
        finally:
            self.cf.CFRelease(result)

    def store(self, identifier, value):
        with self._attributes(identifier) as query, self._attributes(value=value) as changes:
            status = self.sec.SecItemUpdate(query, changes)
            if status == _ITEM_NOT_FOUND:
                with self._attributes(identifier, value=value) as attributes:
                    status = self.sec.SecItemAdd(attributes, None)
                if status == _DUPLICATE_ITEM:
                    status = self.sec.SecItemUpdate(query, changes)
        if status:
            raise _KeychainError(status)

    def clear(self, identifier):
        with self._attributes(identifier) as query:
            status = self.sec.SecItemDelete(query)
        if status not in (0, _ITEM_NOT_FOUND):
            raise _KeychainError(status)


def credential(action, identifier, value=None):
    try:
        keychain = _Keychain()
    except (OSError, AttributeError, ValueError):
        raise ProfileError("The macOS Security framework is unavailable.") from None
    if action == "lookup":
        return keychain.lookup(identifier)
    if action == "store":
        return keychain.store(identifier, value)
    return keychain.clear(identifier)


def _label(identifier):
    if not re.fullmatch(r"[a-f0-9]{24}", identifier):
        raise ProfileError("The macOS volunteer profile identifier is invalid.")
    return f"org.oss-sweep.home.volunteer.{identifier}"


def _valid_command(args):
    if (
        not isinstance(args, list)
        or not all(isinstance(arg, str) and arg.isprintable() for arg in args)
        or len(args) < 2
        or not Path(args[0]).is_absolute()
        or args[-1] != "--resume"
    ):
        return False
    return (
        len(args) == 2
        or len(args) == 4
        and args[1] == "-E"
        and Path(args[2]).is_absolute()
        or args[1:] == ["-I", "-m", "sweep_home", "--resume"]
    )


def _agent(identifier, args):
    if not _valid_command(args):
        raise ProfileError("Choose a valid application path to resume at sign-in.")
    return {
        "Label": _label(identifier),
        "LimitLoadToSessionType": "Aqua",
        "ProgramArguments": args,
        "RunAtLoad": True,
    }


def startup_value(identifier, args):
    content = plistlib.dumps(_agent(identifier, args))
    if len(content) > _PROFILE_MAX:
        raise ProfileError("Move the application to a shorter path to launch it at sign-in.")
    return content


def _agent_path(identifier):
    home = Path.home()
    agents = home / "Library" / "LaunchAgents"
    if not agents.resolve().is_relative_to(home.resolve()):
        raise ProfileError("The macOS LaunchAgents folder must be in your home directory.")
    try:
        info = agents.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ProfileError("The macOS LaunchAgents folder must be a private, user-owned directory.")
    return agents / f"{_label(identifier)}.plist"


def read_startup(identifier):
    path = _agent_path(identifier)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ProfileError("The macOS sign-in entry must be a regular, user-owned file.")
    with path.open("rb") as stream:
        raw = stream.read(_PROFILE_MAX + 1)
    try:
        data = plistlib.loads(raw) if len(raw) <= _PROFILE_MAX else None
        if (
            isinstance(data, dict)
            and data.get("RunAtLoad") is True
            and data == _agent(identifier, data.get("ProgramArguments"))
        ):
            return raw
    except (ValueError, KeyError, OverflowError, plistlib.InvalidFileException, ExpatError):
        pass
    raise ProfileError("The macOS sign-in entry has changed. Inspect it in your LaunchAgents folder.")


def write_startup(identifier, value):
    path = _agent_path(identifier)
    # Check that an existing file uses this application's LaunchAgent schema.
    read_startup(identifier)
    if value is None:
        path.unlink(missing_ok=True)
    else:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _atomic(path, value)
