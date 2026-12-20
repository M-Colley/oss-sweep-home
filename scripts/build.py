"""Build and smoke-test the standalone executable on the current OS."""

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "OSS-Sweep-Home"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="Artifact directory")
    args = parser.parse_args()
    if (
        sys.platform not in {"linux", "win32"}
        or platform.machine().lower() not in {"amd64", "x86_64"}
        or sys.maxsize < 2**32
    ):
        parser.error("Build on Windows or Linux with x86-64 Python.")
    executable_name = NAME + (".exe" if sys.platform == "win32" else "")
    output = args.output.resolve()

    with tempfile.TemporaryDirectory(prefix="oss-sweep-home-") as temp:
        work = Path(temp)
        dist = work / "dist"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "PyInstaller",
                "--noconfirm",
                "--clean",
                "--onefile",
                "--windowed",
                "--noupx",
                "--name",
                NAME,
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
        executable = dist / executable_name
        for smoke in ("--demo", "--trial", "--smoke-gui"):
            print(f"Testing {executable_name} {smoke}", flush=True)
            subprocess.run([str(executable), smoke], cwd=work, check=True, timeout=60)

        with executable.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        output.mkdir(parents=True, exist_ok=True)
        shutil.copy2(executable, output / executable_name)
        (output / f"{executable_name}.sha256").write_text(
            f"{digest}  {executable_name}\n", encoding="ascii", newline="\n"
        )
    print(f"{digest}  {output / executable_name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
