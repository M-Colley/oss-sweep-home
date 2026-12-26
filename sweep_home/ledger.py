"""Durable UTC and session token accounting for a single volunteer PC."""

import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

_MAX_TOKENS = 2**63 - 1


class LedgerError(ValueError):
    """A request the ledger cannot accept."""


class LimitReached(LedgerError):
    """The local profile cannot start this assignment within its limits."""


@dataclass(frozen=True)
class Today:
    tokens: int
    attempts: int
    holds: int
    halted: bool


class OverageError(LedgerError):
    """The provider exceeded the reservation and the ledger has halted."""


def _utc_day() -> str:
    return datetime.now(UTC).date().isoformat()


def _validate_id(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise LedgerError(f"{name} must be a nonempty string.")


def _validate_tokens(value: int, name: str, *, minimum: int = 0) -> None:
    if type(value) is not int or not minimum <= value <= _MAX_TOKENS:
        raise LedgerError(f"{name} must be a whole number from {minimum} to {_MAX_TOKENS}.")


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.executescript(
                """
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS reservations (
                    task_id TEXT PRIMARY KEY NOT NULL,
                    reserved_day TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    reserved_tokens INTEGER NOT NULL CHECK (reserved_tokens > 0),
                    used_tokens INTEGER CHECK (used_tokens >= 0)
                );
                CREATE INDEX IF NOT EXISTS reservations_by_day ON reservations(reserved_day);
                CREATE INDEX IF NOT EXISTS reservations_by_session ON reservations(session_id);
                CREATE INDEX IF NOT EXISTS reservation_overages ON reservations(task_id)
                    WHERE used_tokens > reserved_tokens;
                """
            )

    @contextmanager
    def _connection(self):
        with (
            closing(
                sqlite3.connect(
                    self.path,
                    timeout=10,
                    isolation_level=None,
                    autocommit=sqlite3.LEGACY_TRANSACTION_CONTROL,
                )
            ) as db,
            db,
        ):
            db.execute("PRAGMA synchronous = FULL")
            yield db

    @staticmethod
    def _usage(db, day: str, session_id: str) -> tuple[int, int]:
        daily = db.execute(
            "SELECT COALESCE(used_tokens, reserved_tokens) FROM reservations WHERE reserved_day = ?",
            (day,),
        )
        session = db.execute(
            "SELECT COALESCE(used_tokens, reserved_tokens) FROM reservations WHERE session_id = ?",
            (session_id,),
        )
        # An overage can put a total beyond SQLite's integer SUM range.
        return sum(tokens for (tokens,) in daily), sum(tokens for (tokens,) in session)

    def reserve(
        self,
        task_id: str,
        tokens: int,
        daily_limit: int,
        session_id: str,
        session_limit: int,
        *,
        daily_jobs: int | None = None,
    ) -> None:
        """Persist the maximum charge before starting a task."""
        if daily_jobs is not None:
            _validate_tokens(daily_jobs, "Daily task limit", minimum=1)
        _validate_id(task_id, "Task ID")
        _validate_id(session_id, "Session ID")
        _validate_tokens(tokens, "Reservation", minimum=1)
        _validate_tokens(daily_limit, "Daily limit")
        _validate_tokens(session_limit, "Session limit")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM reservations WHERE used_tokens > reserved_tokens LIMIT 1"
            ).fetchone():
                raise LedgerError("Token ledger is halted after a provider overage.")
            if db.execute("SELECT 1 FROM reservations WHERE task_id = ?", (task_id,)).fetchone():
                raise LedgerError("This task already has a reservation or charge.")
            day = _utc_day()
            if (
                daily_jobs is not None
                and db.execute(
                    "SELECT COUNT(*) FROM reservations WHERE reserved_day=?", (day,)
                ).fetchone()[0]
                >= daily_jobs
            ):
                raise LimitReached("Daily task limit reached.")
            daily, session = self._usage(db, day, session_id)
            if daily + tokens > daily_limit:
                raise LimitReached("The reservation exceeds the daily token limit.")
            if session + tokens > session_limit:
                raise LimitReached("The reservation exceeds the session token limit.")
            db.execute(
                """
                INSERT INTO reservations(task_id, reserved_day, session_id, reserved_tokens)
                VALUES (?, ?, ?, ?)
                """,
                (task_id, day, session_id, tokens),
            )

    def cancel_unstarted(self, task_id: str, session_id: str) -> None:
        """Release this session's hold only when preflight failed before generation."""
        _validate_id(task_id, "Task ID")
        _validate_id(session_id, "Session ID")
        with self._connection() as db:
            cancelled = db.execute(
                "DELETE FROM reservations WHERE task_id=? AND session_id=? AND used_tokens IS NULL",
                (task_id, session_id),
            )
            if cancelled.rowcount != 1:
                raise LedgerError("No outstanding reservation for this task and session.")

    def settle(self, task_id: str, used: int) -> None:
        """Replace the reserved charge once with confirmed provider usage."""
        _validate_id(task_id, "Task ID")
        _validate_tokens(used, "Provider usage")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT reserved_tokens, used_tokens FROM reservations WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if row is None:
                raise LedgerError("This task has no reservation.")
            reserved, previous_usage = row
            if previous_usage is not None:
                raise LedgerError("This task has already been settled.")
            db.execute(
                "UPDATE reservations SET used_tokens = ? WHERE task_id = ?",
                (used, task_id),
            )
        if used > reserved:
            raise OverageError(
                "Provider usage exceeded the reservation. The full charge was recorded and the ledger is halted."
            )

    def usage(self, session_id: str) -> tuple[int, int]:
        """Return charges for the current UTC day and for the entire session."""
        _validate_id(session_id, "Session ID")
        with self._connection() as db:
            db.execute("BEGIN")
            return self._usage(db, _utc_day(), session_id)

    def today(self) -> Today:
        """All attempts on this profile count, including file and one-off sessions."""
        with self._connection() as db:
            db.execute("BEGIN")
            halted = bool(
                db.execute(
                    "SELECT 1 FROM reservations WHERE used_tokens > reserved_tokens LIMIT 1"
                ).fetchone()
            )
            tokens = attempts = holds = 0
            for reserved, used in db.execute(
                "SELECT reserved_tokens, used_tokens FROM reservations WHERE reserved_day=?",
                (_utc_day(),),
            ):
                tokens += reserved if used is None else used
                attempts += 1
                holds += used is None
            return Today(tokens, attempts, holds, halted)

    def seen(self, task_id: str) -> bool:
        """Return whether the task has ever been reserved."""
        _validate_id(task_id, "Task ID")
        with self._connection() as db:
            return (
                db.execute("SELECT 1 FROM reservations WHERE task_id = ?", (task_id,)).fetchone()
                is not None
            )
