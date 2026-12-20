"""Interruptible volunteer loop. Only the local client decides when to spend."""

import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .ledger import LedgerError
from .network import OUTPUT, Unavailable


@dataclass(frozen=True)
class Poll:
    state: str
    seconds: int
    message: str


def _reset_delay():
    now = datetime.now(UTC)
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    # Recheck the computer clock periodically after suspend or clock changes.
    return min(3600, int((midnight - now).total_seconds()) + 1)


class Worker:
    """One explicitly authorized project. Keep the provider and all limits local."""

    def __init__(self, session, gates):
        if session.limits.session <= OUTPUT:
            raise ValueError(f"Allow more than {OUTPUT:,} tokens per package for the prompt and answer.")
        self.session = session
        self.gates = gates
        self.backoff = 30
        self.delivered = 0

    def _wait(self, state, message):
        delay = self.backoff + random.randrange(0, 10)
        self.backoff = min(self.backoff * 2, 600)
        return Poll(state, delay, message)

    def poll(self, stop, log):
        """One cycle, called under the worker lock. No retries inside this boundary."""
        s = self.session
        if stop.is_set():
            return Poll("stopped", 0, "Stopped.")
        try:
            if s._send_pending(log):
                outcome = "delivered"
            else:
                day = s.ledger.today()
                if day.halted:
                    raise LedgerError("Ledger halted after provider overuse. Check provider usage.")
                if day.attempts >= s.limits.jobs or day.tokens + OUTPUT >= s.limits.daily:
                    self.backoff = 30
                    return Poll(
                        "limit", _reset_delay(), "Daily allowance reached. Resumes at midnight UTC."
                    )
                reason = self.gates.blocked()
                if reason:
                    return Poll("waiting", 30, reason)
                ready = getattr(s.provider, "ready", None)
                if ready and not ready():
                    return self._wait("model", "Waiting for llama-server on 127.0.0.1:8080.")
                if stop.is_set():
                    return Poll("stopped", 0, "Stopped.")
                packet = s.team.claim(s.repo)
                if packet is None:
                    return self._wait("empty", "Waiting for an assignment from " + s.repo + ".")
                outcome = s.process(
                    packet, stop, log, automatic=True, available=lambda: self.gates.blocked() is None
                )
        except Unavailable:
            # process() turns interrupted generation into a terminal error.
            return self._wait("offline", "Service unavailable. Keeping saved work for delivery.")
        self.backoff = 30
        if outcome == "declined":
            return Poll(
                outcome, 30, "Model declined this task. Usage recorded. Returned for reassignment."
            )
        if outcome == "duplicate":
            return Poll(
                outcome, 10, "Returned a previously attempted assignment without spending tokens."
            )
        if outcome == "too_large":
            return Poll(outcome, 30, "Task exceeds the remaining budget. Returned for reassignment.")
        if outcome == "paused":
            return Poll(outcome, 30, "Returned the task because the computer is no longer available.")
        self.delivered += 1
        return Poll("delivered", 10, "Proposal received for independent review.")

    def run(self, stop, log, update):
        if self.session.started:
            raise ValueError("This worker has already started.")
        self.session.started = True
        with self.session.exclusive():
            while not stop.is_set():
                status = self.poll(stop, log)
                update(status, self.session.ledger.today(), self.delivered)
                if stop.wait(status.seconds):
                    break
        log("Stopped. Token reservations and any pending delivery are saved.")
