"""Run a reviewer-authored Python regression on two bounded Linux snapshots."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from . import protocol

IMAGE = "python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e"
_IMAGE_REF = re.compile(r"(?:docker\.io/library/)?python:3\.14(?:\.\d+)?-slim@(sha256:[a-f0-9]{64})")
_IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")
_MARKER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")
_CAP = 32 * 1024
_REGRESSION_LIMIT = 32 * 1024
_PYTHON = "/usr/local/bin/python"
_LIMITATIONS = [
    "Only supplied snapshot files and one reviewer-chosen case were run.",
    "This evidence applies to the recorded Linux image and architecture.",
    "An untrusted change can manipulate a test. An independent reviewer still needs to inspect it.",
    "The report carries no publication authority.",
]

_REVIEWER = """
import runpy
import sys

sys.path.insert(0, "/work/snapshot")
try:
    runpy.run_path("/work/reviewer.py", run_name="__main__")
except SystemExit as exc:
    if type(exc.code) is not int or exc.code not in (0, 1):
        sys.exit(91)
    raise
except BaseException:
    sys.exit(92)
"""

_HELPER = (
    """
import json
import os
from pathlib import Path
import sys

try:
    packet = json.loads(sys.stdin.buffer.read(256 * 1024 + 1))
    root = Path("/work/snapshot")
    root.mkdir()
    for name, content in packet["files"].items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as destination:
            destination.write(content.encode("utf-8"))
    Path("/work/reviewer.py").write_bytes(packet["reviewer"].encode("utf-8"))
    os.chdir(root)
except (OSError, ValueError, KeyError):
    sys.exit(90)
os.execv(sys.executable, [sys.executable, "-I", "-S", "-B", "-c", """
    + repr(_REVIEWER)
    + """])
"""
)


class VerifyError(ValueError):
    """Verification cannot start with the supplied inputs or Docker configuration."""


@dataclass
class _Execution:
    state: str
    code: int | None
    stdout: bytes


def _bounded_process(command, *, payload=b"", timeout=15):
    """Drain both output pipes while bounding retained data and wall time."""
    try:
        env = os.environ.copy()
        if "--host" in command[:5]:
            # Use only the selected local endpoint and clean --config directory.
            # Ignore inherited platform overrides, credentials and custom headers.
            env = {key: value for key, value in env.items() if not key.startswith("DOCKER_")}
        process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env
        )
    except OSError as error:
        raise VerifyError("Docker CLI could not start.") from error
    overflow = threading.Event()
    output = bytearray()

    def read(pipe, target):
        received = 0
        with pipe:
            while chunk := pipe.read1(4096):
                remaining = _CAP - received
                if target is not None:
                    target.extend(chunk[:remaining])
                received += len(chunk)
                if received > _CAP:
                    overflow.set()
                    break

    def send():
        try:
            with process.stdin:
                process.stdin.write(payload)
        except OSError:
            pass

    workers = [
        threading.Thread(target=read, args=(process.stdout, output), daemon=True),
        threading.Thread(target=read, args=(process.stderr, None), daemon=True),
        threading.Thread(target=send, daemon=True),
    ]
    for worker in workers:
        worker.start()
    deadline = time.monotonic() + timeout
    while process.poll() is None and not overflow.is_set() and time.monotonic() < deadline:
        overflow.wait(0.025)
    state = "completed"
    if process.poll() is None:
        state = "output_limit" if overflow.is_set() else "timeout"
        process.kill()
        process.wait(timeout=5)
    for worker in workers:
        worker.join(timeout=0.5)
    if overflow.is_set():
        state = "output_limit"
    return _Execution(state, process.returncode, bytes(output))


def _docker_cli():
    if sys.platform == "darwin":
        # A Finder launch may have a shorter PATH than the user's login shell.
        search = os.pathsep.join(
            (
                "/Applications/Docker.app/Contents/Resources/bin",
                str(Path.home() / ".docker" / "bin"),
                "/usr/local/bin",
                "/opt/homebrew/bin",
            )
        )
        return shutil.which("docker", path=search) or "docker"
    return "docker"


def _docker_host(cli=None):
    cli = cli or _docker_cli()
    current = _bounded_process([cli, "context", "show"])
    if current.state != "completed" or current.code != 0:
        raise VerifyError("Docker did not report its current context.")
    name = current.stdout.decode("utf-8", "replace").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name):
        raise VerifyError("Docker did not identify a usable context.")
    result = _bounded_process(
        [cli, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}", name]
    )
    host = result.stdout.decode("utf-8", "replace").strip()
    if (
        result.state != "completed"
        or result.code != 0
        or not (
            re.fullmatch(r"unix:///(?!/)[^\x00-\x1f\x7f?#]+", host)
            or sys.platform == "win32"
            and re.fullmatch(r"npipe:////\./pipe/[A-Za-z0-9_.-]+", host)
        )
    ):
        raise VerifyError("Choose a Docker context with a local Unix socket or a local Windows pipe.")
    if sys.platform == "darwin" and not Path(host.removeprefix("unix://")).is_socket():
        raise VerifyError("Start Docker Desktop and check the local desktop-linux context.")
    return host


def _image(docker, reference):
    digest = _IMAGE_REF.fullmatch(reference)
    if not digest:
        raise VerifyError("Use a digest-pinned official Python 3.14 slim image.")
    result = _bounded_process(
        docker
        + [
            "image",
            "inspect",
            "--format",
            "{{.Id}} {{.Os}} {{.Architecture}}",
            "docker.io/library/python@" + digest[1],
        ]
    )
    values = result.stdout.decode("utf-8", "replace").split()
    if result.state != "completed" or result.code != 0 or len(values) != 3:
        raise VerifyError("The pinned Python image is unavailable in the local Docker image store.")
    identity, operating_system, architecture = values
    if (
        not _IMAGE_ID.fullmatch(identity)
        or operating_system != "linux"
        or architecture not in ("amd64", "arm64")
    ):
        raise VerifyError("Verification requires the local Linux Python image on amd64 or arm64.")
    return identity, operating_system, architecture


def _phase(docker, image_id, payload, timeout, expected_exit, marker, opposite):
    name = f"sweep-home-verify-{uuid4().hex}"
    create = [
        "create",
        "--name",
        name,
        "--pull",
        "never",
        "--interactive",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges=true",
        "--user",
        "65534:65534",
        "--pids-limit",
        "48",
        "--memory",
        "192m",
        "--memory-swap",
        "192m",
        "--cpus",
        "0.75",
        "--log-driver",
        "none",
        "--tmpfs",
        "/work:rw,nosuid,nodev,noexec,size=16m,mode=1777",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,size=4m,mode=1777",
        "--env",
        "HOME=/tmp",
        "--workdir",
        "/work",
        "--entrypoint",
        _PYTHON,
        image_id,
        "-I",
        "-S",
        "-B",
        "-c",
        _HELPER,
    ]
    try:
        created = _bounded_process(docker + create)
        if created.state == "completed" and created.code == 0:
            result = _bounded_process(
                docker + ["start", "--attach", "--interactive", name],
                payload=payload,
                timeout=timeout,
            )
        else:
            result = _Execution("create_" + created.state, created.code, b"")
    finally:
        cleanup = _bounded_process(docker + ["rm", "--force", name], timeout=10)
    lines = result.stdout.splitlines()
    found = lines.count(marker.encode("ascii")) == 1 and opposite.encode("ascii") not in lines
    clean = cleanup.state == "completed" and cleanup.code == 0
    return {
        "state": result.state,
        "exit_code": result.code,
        "expected_exit_code": expected_exit,
        "expected_marker": marker,
        "marker_matched": found,
        "verified": result.state == "completed" and result.code == expected_exit and found and clean,
        "cleanup_completed": clean,
        **({"container_to_inspect": name} if not clean else {}),
    }


def _snapshots(task, result):
    protocol.validate_result(task, result)
    before = {entry["path"]: entry["content"] for entry in task["files"]}
    rows = result["proposal"]["unified_diff"].split("\n")[:-1]
    path = rows[0][len("diff --git a/") :].split(" b/", 1)[0]
    source = before[path].split("\n")[:-1]
    position, output = 0, []
    # The validator already checked the headers, offsets, and exact old text.
    first_hunk = 4 if rows[1].startswith("index ") else 3
    for row in rows[first_hunk:]:
        if row.startswith("@@ "):
            start_text, _, count_text = row.split()[1][1:].partition(",")
            start, count = int(start_text), int(count_text or "1")
            offset = start if count == 0 else start - 1
            output.extend(source[position:offset])
            position = offset
        else:
            if row[0] in " +":
                output.append(row[1:])
            if row[0] in " -":
                position += 1
    output.extend(source[position:])
    return before, {**before, path: "".join(line + "\n" for line in output)}


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def verify(
    task,
    result,
    reviewer,
    *,
    image=IMAGE,
    fail_marker="EXPECTED-FAIL",
    pass_marker="EXPECTED-PASS",
    timeout=30,
    inputs=None,
):
    """Return evidence for one explicit reviewer-selected regression."""
    if (
        not (_MARKER.fullmatch(fail_marker) and _MARKER.fullmatch(pass_marker))
        or fail_marker == pass_marker
    ):
        raise VerifyError("Use two distinct nonempty ASCII marker lines.")
    if type(timeout) is not int or not 1 <= timeout <= 120:
        raise VerifyError("Use a timeout between 1 and 120 seconds per container.")
    if (
        not isinstance(reviewer, bytes)
        or not 1 <= len(reviewer) <= _REGRESSION_LIMIT
        or b"\0" in reviewer
    ):
        raise VerifyError("Use a nonempty UTF-8 Python script of at most 32 KiB.")
    try:
        script = reviewer.decode("utf-8")
    except UnicodeError:
        raise VerifyError("Use a UTF-8 Python script.") from None
    before, after = _snapshots(task, result)
    payloads = [protocol.encode({"files": files, "reviewer": script}) for files in (before, after)]
    if any(len(payload) > 256 * 1024 for payload in payloads):
        raise VerifyError("The verification snapshot is too large.")
    cli = _docker_cli()
    host = _docker_host(cli)
    # An empty Docker configuration prevents CLI proxy settings from entering the containers.
    with TemporaryDirectory(prefix="sweep-home-docker-") as directory:
        docker = [cli, "--config", directory, "--host", host]
        image_id, system, architecture = _image(docker, image)
        first = _phase(docker, image_id, payloads[0], timeout, 1, fail_marker, pass_marker)
        second = _phase(docker, image_id, payloads[1], timeout, 0, pass_marker, fail_marker)
    task_input, result_input = inputs or (protocol.encode(task), protocol.encode(result))
    return {
        "verified": first["verified"] and second["verified"],
        "task_id": task["id"],
        "repository": task["repository"],
        "base_sha": task["base_sha"],
        "image": image,
        "image_id": image_id,
        "os": system,
        "architecture": architecture,
        "sha256": {
            "task": _hash(task_input),
            "result": _hash(result_input),
            "reviewer": _hash(reviewer),
            "before_snapshot": _hash(protocol.encode(before)),
            "after_snapshot": _hash(protocol.encode(after)),
        },
        "before": first,
        "after": second,
        "limitations": _LIMITATIONS,
    }


def _read(path, limit):
    with path.open("rb") as stream:
        value = stream.read(limit + 1)
    if len(value) > limit:
        raise VerifyError("A verification input exceeds its size limit.")
    return value


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise VerifyError("A verification packet contains a duplicate field.")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", type=Path)
    parser.add_argument("result", type=Path)
    parser.add_argument("reviewer", type=Path)
    parser.add_argument("--image", default=IMAGE)
    parser.add_argument("--fail-marker", default="EXPECTED-FAIL")
    parser.add_argument("--pass-marker", default="EXPECTED-PASS")
    parser.add_argument("--timeout", type=int, default=30)
    args = parser.parse_args(argv)
    try:
        task = _read(args.task, protocol.MAX_PACKET)
        result = _read(args.result, protocol.MAX_PACKET)
        if args.reviewer.suffix != ".py":
            raise VerifyError("Select the reviewer-authored .py file.")
        evidence = verify(
            json.loads(task, object_pairs_hook=_unique_object),
            json.loads(result, object_pairs_hook=_unique_object),
            _read(args.reviewer, _REGRESSION_LIMIT),
            image=args.image,
            timeout=args.timeout,
            fail_marker=args.fail_marker,
            pass_marker=args.pass_marker,
            inputs=(task, result),
        )
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"verified": False, "error": str(error)}))
        return 2
    print(json.dumps(evidence, indent=2))
    return 0 if evidence["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
