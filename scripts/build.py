"""Build, unpack and smoke-test the standalone desktop client on its target OS."""

import argparse
import hashlib
import os
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "OSS-Sweep-Home"
MAC_APP = "OSS Sweep Home"
BUNDLE_ID = "com.github.m-colley.oss-sweep-home"


def target(system, machine):
    machine = machine.lower()
    if system == "darwin" and machine in ("arm64", "x86_64"):
        return f"{NAME}-macos-{machine}.zip"
    if machine in ("amd64", "x86_64") and system in ("win32", "linux"):
        return NAME + (".exe" if system == "win32" else "")
    raise ValueError("Build on Windows or Linux x64, or macOS with arm64 or x86_64 Python.")


def run(*args, cwd):
    subprocess.run(args, cwd=cwd, check=True, timeout=120)


def mac_options(work, arch):
    iconset = work / "Home.iconset"
    iconset.mkdir()
    run("/usr/bin/swift", ROOT / "scripts" / "icon.swift", iconset, cwd=work)
    icon = work / "Home.icns"
    run("/usr/bin/iconutil", "-c", "icns", iconset, "-o", icon, cwd=work)
    return ["--onedir", "--target-arch", arch, "--osx-bundle-identifier", BUNDLE_ID, "--icon", str(icon)]


def archive_mac(work, bundle, archive, arch):
    plist = bundle / "Contents" / "Info.plist"
    info = plistlib.loads(plist.read_bytes())
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    if info["CFBundleIdentifier"] != BUNDLE_ID or info["CFBundleExecutable"] != MAC_APP:
        raise ValueError("Unexpected application metadata.")
    info.update(
        CFBundleShortVersionString=version,
        CFBundleVersion=version,
        CFBundleDisplayName=MAC_APP,
        NSHighResolutionCapable=True,
    )
    plist.write_bytes(plistlib.dumps(info))
    # PyInstaller signs nested binaries. Refresh the outer ad hoc signature after metadata changes.
    run("/usr/bin/codesign", "--force", "--sign", "-", bundle, cwd=work)
    run("/usr/bin/ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", bundle, archive, cwd=work)
    restored = work / "extracted"
    run("/usr/bin/ditto", "-x", "-k", archive, restored, cwd=work)
    app = restored / bundle.name
    run("/usr/bin/codesign", "--verify", "--strict", "--deep", "--verbose=2", app, cwd=work)
    binary = app / "Contents" / "MacOS" / MAC_APP
    # lipo treats all arguments following -verify_arch as architecture names.
    run("/usr/bin/lipo", binary, "-verify_arch", arch, cwd=work)
    return binary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="Artifact directory")
    args = parser.parse_args()
    arch = platform.machine().lower()
    try:
        artifact_name = target(sys.platform, arch)
    except ValueError as exc:
        parser.error(str(exc))
    if sys.maxsize < 2**32:
        parser.error("Use 64-bit Python.")
    output = args.output.resolve()
    mac = sys.platform == "darwin"

    with tempfile.TemporaryDirectory(prefix="oss-sweep-home-") as temp:
        work = Path(temp)
        dist = work / "dist"
        options = mac_options(work, arch) if mac else ["--onefile"]
        subprocess.run(
            [
                sys.executable,
                "-m",
                "PyInstaller",
                "--noconfirm",
                "--clean",
                *options,
                "--windowed",
                "--noupx",
                "--name",
                MAC_APP if mac else NAME,
                "--specpath",
                str(work),
                "--workpath",
                str(work / "build"),
                "--distpath",
                str(dist),
                str(ROOT / "launch.py"),
            ],
            cwd=ROOT,
            env={**os.environ, "PYINSTALLER_CONFIG_DIR": str(work / "cache")},
            check=True,
        )
        artifact = dist / artifact_name
        executable = archive_mac(work, dist / f"{MAC_APP}.app", artifact, arch) if mac else artifact
        for smoke in ("--demo", "--trial", "--smoke-gui"):
            print(f"Testing {artifact_name} {smoke}", flush=True)
            run(executable, smoke, cwd=work)

        with artifact.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        output.mkdir(parents=True, exist_ok=True)
        shutil.copy2(artifact, output / artifact_name)
        (output / f"{artifact_name}.sha256").write_text(
            f"{digest}  {artifact_name}\n", encoding="ascii", newline="\n"
        )
    print(f"{digest}  {output / artifact_name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
