"""One explicit volunteer session. All live spending passes through the local ledger."""

import hashlib
import json
import os
import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from ._snapshot import validate_repo
from .coordinator import validate_admission
from .ledger import Ledger
from .network import OUTPUT, Provider, SubmissionConflict, Team, extract, request_for, usage
from .protocol import build_result, encode, validate_result


def state_root():
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "OSS Sweep Home"
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "oss-sweep-home"


@dataclass(frozen=True)
class Limits:
    daily: int = 12000
    session: int = 6000
    jobs: int = 1

    def __post_init__(self):
        for value, maximum in ((self.daily, 1000000), (self.session, 1000000), (self.jobs, 10)):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError(f"Choose a whole number from 1 to {maximum:,}.")
        if self.session > self.daily:
            raise ValueError("Session tokens must fit the daily limit.")


class Session:
    def __init__(self, url, invite, repo, key, limits, root=None, *, provider=None):
        self.team = Team(url, invite)
        if provider is not None and key:
            raise ValueError("Choose one model provider.")
        self.provider = provider if provider is not None else Provider(key)
        self.repo = validate_repo(repo)
        self.limits = limits
        self.identity = hashlib.sha256(encode([self.team.url, self.repo.lower(), invite])).hexdigest()
        self.identifier = secrets.token_hex(16)
        root = root or state_root()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.ledger = Ledger(root / "budget.sqlite3")
        self.db = root / "outbox.sqlite3"
        self.started = False
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS pending (team TEXT PRIMARY KEY, task TEXT, result BLOB, lease TEXT)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS quarantine (team TEXT NOT NULL, task TEXT NOT NULL, "
                "result BLOB NOT NULL, rejected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )

    def _send_pending(self, log):
        with closing(sqlite3.connect(self.db)) as conn:
            row = conn.execute(
                "SELECT task,result,lease FROM pending WHERE team=?", (self.identity,)
            ).fetchone()
            if row is None:
                return False
            task_id, raw, lease = row
            result = json.loads(raw)
            if (
                not isinstance(result, dict)
                or task_id != result.get("task_id")
                or not isinstance(result.get("repository"), str)
                or result["repository"].lower() != self.repo.lower()
            ):
                raise ValueError("Pending result belongs to another assignment.")
            log("Sending the saved proposal for independent review.")
            # A concurrent session can finish this delivery while the network call is in flight.
            remove = "DELETE FROM pending WHERE team=? AND task=? AND result=? AND lease=?"
            identity = (self.identity, task_id, raw, lease)
            try:
                self.team.submit(lease, result)
            except SubmissionConflict:
                with conn:
                    moved = conn.execute(remove, identity).rowcount
                    if moved:
                        conn.execute(
                            "INSERT INTO quarantine(team, task, result) VALUES (?,?,?)",
                            (self.identity, task_id, raw),
                        )
                if moved:
                    log(
                        "Proposal quarantined in outbox.sqlite3 for local review. Automatic retries stopped."
                    )
                raise
            with conn:
                conn.execute(remove, identity)
            log("Proposal received. Verification is pending.")
            return True

    def run(self, stop, log):
        if self.started:
            raise ValueError("This session has ended.")
        self.started = True
        if stop.is_set():
            return 0
        sent = int(self._send_pending(log))
        while sent < self.limits.jobs and not stop.is_set():
            day, session = self.ledger.usage(self.identifier)
            remaining = min(self.limits.daily - day, self.limits.session - session)
            if remaining <= OUTPUT:
                log("Insufficient tokens for one more proposal. No new task claimed.")
                break
            log("Requesting one assignment for " + self.repo + ".")
            packet = self.team.claim(self.repo)
            if packet is None:
                log("No assignments available. Session ended.")
                break
            task = packet["task"]
            validate_admission(task)
            if task["repository"].lower() != self.repo.lower():
                raise ValueError("Coordinator returned another repository. Session stopped.")
            task_id = task["id"]
            if self.ledger.seen(task_id):
                raise ValueError(
                    "Already attempted on this PC. Ask the coordinator to review this assignment."
                )
            if stop.is_set():
                break
            request = request_for(task)
            log(f"Checking input size at {task['base_sha'][:8]}.")
            tokens = self.provider.count(request)
            if type(tokens) is not int or not 1 <= tokens <= 200000:
                raise ValueError("Input tokens could not be verified.")
            if stop.is_set():
                break
            self.ledger.reserve(
                task_id, tokens + OUTPUT, self.limits.daily, self.identifier, self.limits.session
            )
            log(f"Reserved {tokens + OUTPUT:,} tokens. Requesting a single edit.")
            reply = self.provider.generate(request)
            actual = usage(reply)
            self.ledger.settle(task_id, actual)
            log(f"Provider reported {actual:,} tokens. Checking the patch against the snapshot.")
            result = build_result(task, extract(reply))
            validate_result(task, result)
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute(
                    "INSERT INTO pending VALUES (?,?,?,?)",
                    (self.identity, task_id, encode(result), packet["lease"]),
                )
            sent += int(self._send_pending(log))
        return sent
