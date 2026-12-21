"""Persist an explicitly enabled local-model profile for the signed-in user."""

import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

from ._snapshot import validate_repo
from .coordinator import _decode
from .network import OUTPUT, Team
from .session import Limits

PROFILE_FILE = "volunteer-profile.json"
_FIELDS = {
    "url",
    "repo",
    "daily",
    "package",
    "jobs",
    "idle_minutes",
    "ac_only",
    "max_cpu_percent",
    "min_free_mb",
}
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_PROFILE_MAX = 4096


class ProfileError(ValueError):
    """A safe message about unavailable or invalid volunteer settings."""


def _settings(value, invite, *, autostart):
    from .resources import Gates

    if (
        not isinstance(value, dict)
        or set(value) - {"autostart"} != _FIELDS
        or type(autostart) is not bool
        or "autostart" in value
        and value["autostart"] is not autostart
        or not isinstance(invite, str)
    ):
        raise ProfileError("Choose valid local-model volunteer settings.")
    team = Team(value["url"], invite)
    repo = validate_repo(value["repo"])
    limits = Limits(daily=value["daily"], session=value["package"], jobs=value["jobs"])
    if limits.session <= OUTPUT:
        raise ProfileError(f"Package tokens must exceed the {OUTPUT:,}-token output allowance.")
    Gates(
        idle_minutes=value["idle_minutes"],
        ac_only=value["ac_only"],
        max_cpu_percent=value["max_cpu_percent"],
        min_free_mb=value["min_free_mb"],
    )
    return {**value, "url": team.url, "repo": repo, "autostart": autostart}


def _encoded(item):
    return json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _identifier(root):
    name = os.path.normcase(str(root.resolve()))
    return hashlib.sha256(os.fsencode(name)).hexdigest()[:24]


def _atomic(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(temporary, path)
        finally:
            if not stream.closed:
                stream.close()
            temporary.unlink(missing_ok=True)


@contextmanager
def _locked(root):
    if sys.platform not in {"win32", "linux", "darwin"}:
        raise ProfileError("Saved volunteer profiles require Windows, Linux or macOS.")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / "volunteer-profile.lock").open("a+b") as lock:
        # Closing the descriptor releases the lock, including after a crash.
        if sys.platform == "win32":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(wintypes.BYTE)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


def _windows_credential(action, identifier, value):
    api = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
    target = f"OSS Sweep Home/Volunteer/{identifier}"
    generic_credential, persist_on_this_pc, not_found = 1, 2, 1168
    pointer = ctypes.POINTER(_Credential)
    if action == "lookup":
        api.CredReadW.argtypes = (
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(pointer),
        )
        api.CredReadW.restype = wintypes.BOOL
        api.CredFree.argtypes = (ctypes.c_void_p,)
        api.CredFree.restype = None
        result = pointer()
        if not api.CredReadW(target, generic_credential, 0, ctypes.byref(result)):
            if ctypes.get_last_error() == not_found:
                return None
            raise ProfileError("Windows Credential Manager could not read the invitation.")
        try:
            entry = result.contents
            if not 0 < entry.CredentialBlobSize <= 256:
                raise ProfileError("The invitation credential is invalid. Save the profile again.")
            return ctypes.string_at(entry.CredentialBlob, entry.CredentialBlobSize).decode("ascii")
        except UnicodeError:
            raise ProfileError("The invitation credential is invalid. Save the profile again.") from None
        finally:
            api.CredFree(result)
    if action == "clear":
        api.CredDeleteW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD)
        api.CredDeleteW.restype = wintypes.BOOL
        if not api.CredDeleteW(target, generic_credential, 0) and ctypes.get_last_error() != not_found:
            raise ProfileError("Windows Credential Manager could not remove the invitation.")
        return None
    api.CredWriteW.argtypes = (pointer, wintypes.DWORD)
    api.CredWriteW.restype = wintypes.BOOL
    raw = value.encode("ascii")
    blob = (wintypes.BYTE * len(raw)).from_buffer_copy(raw)
    entry = _Credential(
        Type=generic_credential,
        TargetName=target,
        CredentialBlobSize=len(raw),
        CredentialBlob=blob,
        Persist=persist_on_this_pc,
        UserName="OSS Sweep Home",
    )
    try:
        if not api.CredWriteW(ctypes.byref(entry), 0):
            raise ProfileError("Windows Credential Manager could not save the invitation.")
    finally:
        ctypes.memset(blob, 0, len(raw))
    return None


def _linux_credential(action, identifier, value):
    unavailable = "Install secret-tool and unlock a Secret Service keyring in your desktop session."
    tool = shutil.which("secret-tool")
    if not tool:
        raise ProfileError(unavailable)
    if action == "clear" and _linux_credential("lookup", identifier, None) is None:
        return None
    args = [tool, action]
    if action == "store":
        args += ["--label=OSS Sweep Home invitation"]
    args += ["application", "oss-sweep-home-volunteer", "profile", identifier]
    try:
        result = subprocess.run(
            args,
            input=value.encode("ascii") if value is not None else b"",
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ProfileError(unavailable) from None
    if action == "lookup" and result.returncode == 1 and not result.stderr:
        return None
    if result.returncode != 0:
        raise ProfileError(unavailable)
    if action == "lookup":
        try:
            text = result.stdout.decode("ascii").strip()
        except UnicodeError:
            raise ProfileError("The invitation credential is invalid. Save the profile again.") from None
        if not 0 < len(text) <= 256:
            raise ProfileError("The invitation credential is invalid. Save the profile again.")
        return text
    return None


def _credential(action, identifier, value=None):
    if sys.platform == "darwin":
        from . import mac_profile

        return mac_profile.credential(action, identifier, value)
    backend = _windows_credential if sys.platform == "win32" else _linux_credential
    return backend(action, identifier, value)


def _launch_args():
    python = Path(sys.executable).absolute()
    if getattr(sys, "frozen", False):
        return [str(python), "--resume"]
    if sys.platform == "win32" and python.with_name("pythonw.exe").is_file():
        python = python.with_name("pythonw.exe")
    checkout = Path(__file__).resolve().parents[1]
    launcher = checkout / "launch.py"
    if launcher.is_file() and (checkout / "pyproject.toml").is_file():
        return [str(python), "-E", str(launcher), "--resume"]
    return [str(python), "-I", "-m", "sweep_home", "--resume"]


def _desktop_value(args):
    quoted = []
    for arg in args:
        if not arg.isprintable():
            raise ProfileError("Choose an application path without control characters.")
        arg = arg.replace("%", "%%")
        for char in ("\\", '"', "$", chr(96)):
            arg = arg.replace(char, "\\" + char)
        quoted.append('"' + arg.replace("\\", "\\\\") + '"')
    return (
        "[Desktop Entry]\nType=Application\nName=OSS Sweep Home\nExec=" + " ".join(quoted) + "\n"
    ).encode()


def _startup_value(args, identifier):
    if sys.platform == "win32":
        command = subprocess.list2cmdline(args)
        if len(command) > 259 or not command.isprintable():
            raise ProfileError("Move the application to a shorter path to launch it at sign-in.")
        return command
    if sys.platform == "darwin":
        from . import mac_profile

        return mac_profile.startup_value(identifier, args)
    return _desktop_value(args)


def _desktop_path(identifier):
    config = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not config.is_absolute():
        config = Path.home() / ".config"
    return config / "autostart" / f"oss-sweep-home-{identifier}.desktop"


def _read_startup(identifier):
    if sys.platform == "darwin":
        from . import mac_profile

        return mac_profile.read_startup(identifier)
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
                value, kind = winreg.QueryValueEx(key, f"OSS Sweep Home {identifier}")
        except FileNotFoundError:
            return None
        if kind != winreg.REG_SZ:
            raise ProfileError("The OSS Sweep Home sign-in entry uses an unsupported value type.")
        return value
    path = _desktop_path(identifier)
    if path.is_symlink() or path.exists() and not path.is_file():
        raise ProfileError("The OSS Sweep Home sign-in entry must be a regular file.")
    try:
        with path.open("rb") as stream:
            value = stream.read(_PROFILE_MAX + 1)
    except FileNotFoundError:
        return None
    if len(value) > _PROFILE_MAX:
        raise ProfileError("The OSS Sweep Home sign-in entry is too large.")
    return value


def _write_startup(identifier, value):
    if sys.platform == "darwin":
        from . import mac_profile

        mac_profile.write_startup(identifier, value)
        return
    if sys.platform == "win32":
        import winreg

        name = f"OSS Sweep Home {identifier}"
        if value is None:
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, _RUN_KEY, access=winreg.KEY_SET_VALUE
                ) as key:
                    winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass
        else:
            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER, _RUN_KEY, access=winreg.KEY_SET_VALUE
            ) as key:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
    else:
        path = _desktop_path(identifier)
        if value is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _atomic(path, value)


def save(root: Path, settings: dict, invite: str, *, autostart: bool) -> None:
    """Save confirmed settings and register sign-in only when explicitly selected."""
    root = Path(root)
    values = _settings(settings, invite, autostart=autostart)
    raw = _encoded(values)
    secret = f"{hashlib.sha256(raw).hexdigest()}:{invite}"
    identifier = _identifier(root)
    startup = _startup_value(_launch_args(), identifier) if autostart else None
    try:
        with _locked(root):
            old_secret = _credential("lookup", identifier)
            old_startup = _read_startup(identifier)
            _credential("store", identifier, secret)
            startup_changed = False
            try:
                if startup != old_startup:
                    _write_startup(identifier, startup)
                    startup_changed = True
                _atomic(root / PROFILE_FILE, raw + b"\n")
            except (OSError, ProfileError):
                try:
                    if startup_changed:
                        _write_startup(identifier, old_startup)
                finally:
                    _credential("store" if old_secret is not None else "clear", identifier, old_secret)
                raise
    except OSError:
        raise ProfileError("Could not save the local volunteer profile or its sign-in entry.") from None


def load(root: Path) -> tuple[dict, str]:
    """Load only the settings approved with the stored invitation."""
    root = Path(root)
    path = root / PROFILE_FILE
    if not path.is_file():
        raise ProfileError("No volunteer profile is saved.")
    try:
        with _locked(root):
            with path.open("rb") as stream:
                raw = stream.read(_PROFILE_MAX + 1)
            if len(raw) > _PROFILE_MAX:
                raise ProfileError("The volunteer profile is invalid. Save it again.")
            settings = _decode(raw)
            secret = _credential("lookup", _identifier(root))
            if secret is None:
                raise ProfileError("No invitation is stored. Save the volunteer profile again.")
            binding, _, invite = secret.partition(":")
            if binding != hashlib.sha256(_encoded(settings)).hexdigest():
                raise ProfileError("The volunteer settings changed. Confirm and save them again.")
            return _settings(settings, invite, autostart=settings.get("autostart")), invite
    except OSError:
        raise ProfileError("Could not read the saved volunteer profile.") from None
    except ProfileError:
        raise
    except (TypeError, KeyError, ValueError, RecursionError):
        raise ProfileError("The volunteer profile is invalid. Save it again.") from None


def forget(root: Path) -> None:
    """Remove sign-in and the profile's stored invitation."""
    root = Path(root)
    identifier = _identifier(root)
    try:
        with _locked(root):
            try:
                (root / PROFILE_FILE).unlink(missing_ok=True)
            finally:
                try:
                    _write_startup(identifier, None)
                finally:
                    _credential("clear", identifier)
    except OSError:
        raise ProfileError("Could not remove the volunteer profile or its sign-in entry.") from None
