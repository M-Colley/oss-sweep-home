"""Validate bounded OSS Sweep v1 packets and turn one precise edit into a diff."""

import hashlib
import json
import re
from difflib import unified_diff

from . import _snapshot as oss

MAX_PACKET = 128 * 1024
MAX_CONTEXT = 64 * 1024


def encode(value):
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
            "utf-8"
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("Invalid packet encoding.") from exc


def _bounded(value):
    if not isinstance(value, dict) or len(encode(value)) > MAX_PACKET:
        raise ValueError("Expected a JSON object of at most 128 KiB.")


def validate_task(task):
    _bounded(task)
    try:
        oss.validate_task(task, MAX_CONTEXT)
    except (TypeError, KeyError, RecursionError, ValueError) as exc:
        raise ValueError("Invalid task. Check the OSS Sweep snapshot and hashes.") from exc
    if not task.get("license") or task["license"] in ("NOASSERTION", "NONE"):
        raise ValueError("Ask the coordinator to verify the project license.")
    if (
        task.get("repository_url", f"https://github.com/{task['repository']}")
        != f"https://github.com/{task['repository']}"
    ):
        raise ValueError("The pilot supports GitHub tasks only.")
    if task.get("issue", {}).get("state", "open") != "open":
        raise ValueError("This issue is closed.")
    if any("has_pull_requests: false" in hint.lower() for hint in task.get("hints", [])):
        raise ValueError("This repository has disabled pull requests.")


def _editable(task, path):
    if not isinstance(path, str) or not re.fullmatch(r"[a-zA-Z0-9_./+-]{1,300}", path):
        raise ValueError("Use a plain, existing source path.")
    if any(part.startswith(".") for part in path.split("/")):
        raise ValueError("Hidden paths are excluded from the pilot.")
    for entry in task["files"]:
        if entry["path"] == path:
            src = entry["content"]
            if "\r" in src or not src.endswith("\n") or src.count("\n") > 4000:
                raise ValueError("Choose a short LF-terminated source file.")
            return src
    raise ValueError("The edited file must be present in the snapshot.")


def validate_result(task, result):
    validate_task(task)
    _bounded(result)
    if set(result) != {"repository", "task_id", "base_sha", "proposal", "validation_status"} or (
        result["repository"],
        result["task_id"],
        result["base_sha"],
        result["validation_status"],
    ) != (task["repository"], task["id"], task["base_sha"], "not_run"):
        raise ValueError("This proposal does not match the assigned snapshot.")
    proposal = result["proposal"]
    parsed = oss.parse_proposal(encode(proposal).decode())
    if proposal != parsed or parsed["validation_commands"]:
        raise ValueError("Commands and extra fields are forbidden in volunteer results.")
    diff = parsed["unified_diff"]
    if (
        len(parsed["summary"]) > 1800
        or len(parsed["risks"]) > 8
        or any(len(s) > 500 for s in parsed["risks"])
    ):
        raise ValueError("Keep the explanation and risks concise.")
    if (
        not diff
        or len(diff.encode()) > 48 * 1024
        or "\r" in diff
        or any(
            row.startswith(("new file mode ", "deleted file mode ", "\\ No newline"))
            for row in diff.split("\n")
        )
    ):
        raise ValueError("Only a small text edit to an existing file is supported.")
    check = oss.check_diff(task, diff)
    if check["status"] != "matches_snapshot" or len(check["files"]) != 1:
        raise ValueError("The proposed edit does not match the supplied source.")
    path = check["files"][0]
    _editable(task, path)
    changes = [s for s in diff.split("\n")[3:] if s.startswith(("+", "-"))]
    if not 1 <= len(changes) <= 160 or [s[1:] for s in changes if s[0] == "+"] == [
        s[1:] for s in changes if s[0] == "-"
    ]:
        raise ValueError("Expected a focused change of at most 160 added and removed lines.")


def build_result(task, edit):
    """Make line numbers locally. A model cannot choose command fields or URLs."""
    validate_task(task)
    if not isinstance(edit, dict) or set(edit) != {"path", "before", "after", "summary", "risks"}:
        raise ValueError("Expected one proposed replacement.")
    path = edit["path"]
    src = _editable(task, path)
    old, new = edit["before"], edit["after"]
    if (
        not isinstance(old, str)
        or not isinstance(new, str)
        or not old
        or old == new
        or src.count(old) != 1
    ):
        raise ValueError("The original text must match exactly once.")
    patched = src.replace(old, new, 1)
    if not patched.endswith("\n") or "\r" in patched or "\0" in patched:
        raise ValueError("The edit must preserve LF-terminated text.")

    def lines(s):
        return [line + "\n" for line in s.split("\n")[:-1]]

    a, b = "a/" + path, "b/" + path
    diff = f"diff --git {a} {b}\n" + "".join(
        unified_diff(lines(src), lines(patched), fromfile=a, tofile=b)
    )
    result = {
        "repository": task["repository"],
        "task_id": task["id"],
        "base_sha": task["base_sha"],
        "validation_status": "not_run",
        "proposal": {
            "summary": edit["summary"],
            "unified_diff": diff,
            "risks": edit["risks"],
            "validation_commands": [],
        },
    }
    validate_result(task, result)
    return result


def sample_task():
    source = "def pages(items, capacity):\n    return items // capacity\n"
    raw = source.encode()
    blob = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
    task = {
        "schema_version": 1,
        "repository": "example/rounding",
        "license": "MIT",
        "base_sha": "a" * 40,
        "kind": "bugfix",
        "target": "",
        "objective": "11 items with 10 per page need 2 pages. The last item disappears.",
        "files": [{"path": "pages.py", "content": source, "blob_sha": blob}],
        "validation_status": "not_run",
    }
    task["id"] = oss.task_id(task)
    return task


def sample_result():
    return build_result(
        sample_task(),
        {
            "path": "pages.py",
            "before": "items // capacity",
            "after": "(items + capacity - 1) // capacity",
            "summary": "Count the last partial page. Eleven items at ten per page now require two pages.",
            "risks": ["Assumes a positive capacity and a nonnegative item count."],
        },
    )


SAMPLE_REGRESSION = b"""
from pages import pages

if pages(11, 10) != 2:
    print("EXPECTED-FAIL")
    raise SystemExit(1)
print("EXPECTED-PASS")
"""
