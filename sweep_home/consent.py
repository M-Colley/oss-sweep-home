"""Read-only, project-scoped permission for sharing public snapshots with volunteers."""

import json
import os
import re
import time
from datetime import datetime
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from typing import NamedTuple

from ._snapshot import validate_repo

SCOPE = "volunteer-proposals"
_MAX = 1024 * 1024


class Grant(NamedTuple):
    url: str
    actor: int
    expires: int


def _unique(items):
    if len(items) != len(dict(items)):
        raise ValueError("Duplicate JSON field")
    return dict(items)


def _json(raw):
    if len(raw) > _MAX:
        raise ValueError("Oversized response")
    obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ValueError("Expected a JSON object")
    return obj


def exclusions():
    """Never cache operator policy. A configured file must be readable and valid."""
    filename = os.environ.get("OSS_SWEEP_POLICY_FILE")
    if filename is None:
        return set()
    try:
        path = Path(filename)
        if not path.is_absolute() or not path.is_file():
            raise ValueError
        with path.open("rb") as stream:
            obj = _json(stream.read(_MAX + 1))
        if obj.keys() != {"exclude"} or not isinstance(obj["exclude"], list):
            raise ValueError
        result = set()
        for item in obj["exclude"]:
            if not isinstance(item, str):
                raise ValueError
            validate_repo(item[:-1] + "any" if item.endswith("/*") else item)
            result.add(item.lower())
        return result
    except (OSError, ValueError, RecursionError):
        raise ValueError("Check OSS_SWEEP_POLICY_FILE. Project operations are blocked.") from None


def excluded(repo, rules):
    name = validate_repo(repo).lower()
    return name in rules or name.split("/")[0] + "/*" in rules


def require_allowed(repo):
    if excluded(repo, exclusions()):
        raise ValueError("Project excluded by OSS_SWEEP_POLICY_FILE")


def _read_github(path):
    # Fixed origin, public endpoint, no redirects, proxy credentials or tokens.
    connection = HTTPSConnection("api.github.com", timeout=4)
    try:
        connection.request(
            "GET",
            path,
            headers={"User-Agent": "oss-sweep-home", "Accept": "application/vnd.github+json"},
        )
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError
            return _json(response.read(_MAX + 1))
    except (HTTPException, OSError, ValueError, RecursionError):
        raise ValueError(
            "Could not verify the public GitHub consent comment. Work is on hold."
        ) from None
    finally:
        connection.close()


def verify(repo, url):
    """Match the canonical issue comment, public author association and exact grant text."""
    require_allowed(repo)
    link = re.fullmatch(
        rf"https://github\.com/{re.escape(repo)}/issues/([1-9][0-9]{{0,18}})#issuecomment-([1-9][0-9]{{0,18}})",
        url if isinstance(url, str) else "",
        flags=re.ASCII | re.I,
    )
    if not link:
        raise ValueError("Use a GitHub issue comment URL from the same project")
    issue, number = link.groups()
    item = _read_github(f"/repos/{repo}/issues/comments/{number}")
    actor = item.get("user")
    if (
        item.get("id") != int(number)
        or type(item.get("id")) is not int
        or not isinstance(item.get("html_url"), str)
        or item["html_url"].lower() != url.lower()
        or not isinstance(item.get("issue_url"), str)
        or item["issue_url"].lower() != f"https://api.github.com/repos/{repo}/issues/{issue}".lower()
        or item.get("author_association") not in ("OWNER", "MEMBER", "COLLABORATOR")
        or not isinstance(actor, dict)
        or actor.get("type") != "User"
        or type(actor.get("id")) is not int
        or actor["id"] <= 0
        or not isinstance(item.get("body"), str)
    ):
        raise ValueError(
            "Expected a matching issue comment from a project owner, member or collaborator"
        )
    grant = re.fullmatch(
        rf"OSS Sweep consent v1 (?i:{re.escape(repo)}) {SCOPE} ([0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T[0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}Z)",
        item["body"].strip(),
        re.ASCII,
    )
    if not grant:
        raise ValueError("Expected an explicit volunteer-proposals consent comment with UTC expiry")
    expires = int(datetime.fromisoformat(grant[1]).timestamp())
    if expires <= time.time():
        raise ValueError("Project permission has expired")
    require_allowed(repo)
    return Grant(url.lower(), actor["id"], expires)
