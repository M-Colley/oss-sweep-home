"""One explicit volunteer session. All live spending passes through the local ledger."""

import hashlib
import json
import os
import secrets
import sqlite3
import sys
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import consent
from ._snapshot import validate_repo
from .coordinator import validate_admission
from .ledger import Ledger, LimitReached
from .network import (
    OUTPUT,
    Provider,
    SubmissionConflict,
    Team,
    TransportError,
    Unavailable,
    extract,
    request_for,
    usage,
)
from .protocol import build_result, encode, validate_result


def state_root():
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "OSS Sweep Home"
    legacy = (
        Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "oss-sweep-home"
    )
    if sys.platform == "darwin":
        # Preserve the ledger for people who ran earlier versions from source.
        current = Path.home() / "Library" / "Application Support" / "OSS Sweep Home"
        if not current.exists() and (legacy / "budget.sqlite3").is_file():
            return legacy
        return current
    return legacy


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

    def _check(self, lease, task_id, action):
        consent.require_allowed(self.repo)
        self.team.check(lease, task_id, action)
        consent.require_allowed(self.repo)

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
                self._check(lease, task_id, "delivery")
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

    @contextmanager
    def exclusive(self):
        """One queue consumer per PC profile. A crash releases the SQLite lock."""
        with closing(sqlite3.connect(self.db.with_name("worker.sqlite3"), timeout=0)) as lock:
            try:
                lock.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                raise ValueError("Check local storage or stop the other running queue worker.") from exc
            yield

    def process(self, packet, stop, log, *, automatic=False, available=None):
        """Process one lease. Automatic work has a fresh per-package allowance."""
        task = packet["task"]
        validate_admission(task)
        if task["repository"].lower() != self.repo.lower():
            raise ValueError("Coordinator returned another repository. Session stopped.")
        task_id = task["id"]
        lease = packet["lease"]

        def return_after_failure(reason):
            if automatic:
                try:
                    self.team.release(lease, reason)
                except TransportError:
                    log("Could not return the assignment. Its lease will expire.")

        def blocked():
            if stop.is_set() or (available and not available()):
                if automatic:
                    self.team.release(lease, "stop")
                return True
            return False

        if self.ledger.seen(task_id):
            if automatic:
                self.team.release(lease, "seen")
                return "duplicate"
            raise ValueError(
                "Already attempted on this PC. Ask the coordinator to review this assignment."
            )
        if blocked():
            return "paused"
        request = request_for(task)
        log(f"Checking input size at {task['base_sha'][:8]}.")
        try:
            self._check(lease, task_id, "model")
            tokens = self.provider.count(request)
            if type(tokens) is not int or not 1 <= tokens <= 200000:
                raise ValueError("Input tokens could not be verified.")
        except ValueError:
            return_after_failure("stop")
            raise
        if blocked():
            return "paused"
        if automatic:
            self.identifier = secrets.token_hex(16)
        try:
            self.ledger.reserve(
                task_id,
                tokens + OUTPUT,
                self.limits.daily,
                self.identifier,
                self.limits.session,
                daily_jobs=self.limits.jobs if automatic else None,
            )
        except LimitReached:
            if not automatic:
                raise
            self.team.release(lease, "budget")
            return "too_large"
        log(f"Reserved {tokens + OUTPUT:,} tokens. Requesting a single edit.")
        try:
            self._check(lease, task_id, "model")
        except ValueError:
            self.ledger.cancel_unstarted(task_id, self.identifier)
            raise
        try:
            reply = self.provider.generate(request)
        except Unavailable:
            # Generation can have succeeded remotely. Never retry a billable request.
            raise TransportError(
                "Generation interrupted. Reservation kept. Check provider usage."
            ) from None
        actual = usage(reply)
        self.ledger.settle(task_id, actual)
        log(f"Provider reported {actual:,} tokens. Checking the patch against the snapshot.")
        try:
            edit = extract(reply)
            if automatic and edit == {}:
                self.team.release(lease, "seen")
                return "declined"
            result = build_result(task, edit)
            validate_result(task, result)
        except TransportError:
            raise
        except ValueError:
            return_after_failure("seen")
            raise
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute(
                "INSERT INTO pending VALUES (?,?,?,?)",
                (self.identity, task_id, encode(result), lease),
            )
        self._send_pending(log)
        return "delivered"

    def run(self, stop, log):
        if self.started:
            raise ValueError("This session has ended.")
        self.started = True
        if stop.is_set():
            return 0
        with self.exclusive():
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
                if self.process(packet, stop, log) != "delivered":
                    break
                sent += 1
            return sent
