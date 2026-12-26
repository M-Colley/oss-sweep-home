"""Prepare one proposal from a downloaded OSS Sweep v1 task."""

import argparse
import json
import os
import secrets
import sqlite3
import sys
import warnings
from contextlib import closing
from getpass import GetPassWarning, getpass
from pathlib import Path

from . import consent, network, protocol
from .coordinator import read_task_file, validate_admission
from .ledger import Ledger, LedgerError
from .session import Limits, state_root


def load_package(path: Path) -> dict:
    """Preflight a public snapshot before sharing its contents with a model."""
    task = read_task_file(Path(path))
    validate_admission(task)
    return task


def _write_new(path, raw):
    # Check exclusivity at creation too. A model call can take several minutes.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags, 0o600), "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _propose(task, provider, limits, ledger, log, check):
    task_id = task["id"]
    session_id = secrets.token_hex(16)
    daily, _ = ledger.usage(session_id)
    if min(limits.session, limits.daily - daily) <= network.OUTPUT:
        raise LedgerError("Insufficient tokens to request a proposal. No input sent.")
    request = network.request_for(task)
    check()
    tokens = provider.count(request)
    if type(tokens) is not int or not 1 <= tokens <= 200000:
        raise ValueError("Input tokens could not be verified.")
    reserve = tokens + network.OUTPUT
    ledger.reserve(task_id, reserve, limits.daily, session_id, limits.session)
    log(f"Reserved {reserve:,} tokens for a single edit.")
    # Unknown usage permanently retains this reservation. Never replay generation.
    try:
        check()
    except ValueError:
        # No generation request left this PC. Record zero rather than an uncertain charge.
        ledger.settle(task_id, 0)
        raise
    reply = provider.generate(request)
    actual = network.usage(reply)
    ledger.settle(task_id, actual)
    log(f"Provider reported {actual:,} tokens. Checking the proposed edit.")
    return protocol.build_result(task, network.extract(reply))


def run_package(
    source: Path,
    destination: Path,
    provider,
    limit: int,
    daily_limit: int,
    log=print,
    *,
    root=None,
    expected_task_id=None,
    consent_url=None,
) -> dict:
    """Check the selected snapshot, generate once, then export without overwriting."""
    task = load_package(source)
    task_id = task["id"]
    if expected_task_id is not None and task_id != expected_task_id:
        raise ValueError("The selected task changed. Inspect it again before continuing.")
    grant = None

    def check():
        nonlocal grant
        repo = task["repository"]
        consent.require_allowed(repo)
        if task != protocol.sample_task():
            current = consent.verify(repo, consent_url or os.environ.get("OSS_SWEEP_HOME_CONSENT"))
            if grant is not None and current != grant:
                raise ValueError("Project permission changed. Inspect the task again.")
            grant = current

    limits = Limits(session=limit, daily=daily_limit)
    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("Choose a new result filename.")
    if not destination.parent.is_dir():
        raise FileNotFoundError("Choose an existing folder for the result.")
    root = Path(root) if root is not None else state_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    ledger = Ledger(root / "budget.sqlite3")
    with closing(sqlite3.connect(root / "outbox.sqlite3")) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS package_pending (task TEXT PRIMARY KEY, result BLOB NOT NULL)"
        )
        if ledger.seen(task_id):
            row = db.execute("SELECT result FROM package_pending WHERE task=?", (task_id,)).fetchone()
            if row is None:
                raise ValueError("Already attempted on this PC. No pending result to export.")
            raw = row[0]
            result = json.loads(raw)
            protocol.validate_result(task, result)
            log("Recovering a saved proposal without model calls.")
        else:
            result = _propose(task, provider, limits, ledger, log, check)
            raw = protocol.encode(result)
            with db:
                db.execute("INSERT INTO package_pending VALUES (?,?)", (task_id, raw))
        check()
        try:
            _write_new(destination, raw)
        except OSError as exc:
            raise ValueError("Proposal saved locally. Retry this task with a new result path.") from exc
        with db:
            db.execute("DELETE FROM package_pending WHERE task=? AND result=?", (task_id, raw))
    log("Proposal exported for independent review. Tests have not run.")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("sample", help="Write a synthetic task offline")
    sample.add_argument("destination", type=Path)
    run = commands.add_parser("run", help="Propose one edit and save its review packet")
    run.add_argument("source", type=Path)
    run.add_argument("destination", type=Path)
    run.add_argument("--provider", choices=("local", "openai"), default="local")
    run.add_argument("--limit", type=int, default=6000)
    run.add_argument("--daily-limit", type=int, default=12000)
    run.add_argument("--consent-url", help="Public maintainer permission comment for this project")
    run.add_argument("--task-id", help="Require a specific reviewed task ID")
    args = parser.parse_args(argv)
    try:
        if args.command == "sample":
            _write_new(args.destination, protocol.encode(protocol.sample_task()))
            return 0
        task = load_package(args.source)
        if args.task_id is not None and args.task_id != task["id"]:
            raise ValueError("The reviewed task ID does not match this file.")
        print(f"{task['repository']} at {task['base_sha']} (task {task['id']}, {task['license']})")
        if args.provider == "openai":
            print(
                "OpenAI receives source and issue context for counting and generation. Charges may apply."
            )
            with warnings.catch_warnings():
                warnings.simplefilter("error", GetPassWarning)
                try:
                    provider = network.Provider(getpass("OpenAI API key: "))
                except GetPassWarning:
                    raise ValueError("Use a terminal that can hide your API key.") from None
        else:
            from .local import LocalProvider

            provider = LocalProvider()
        run_package(
            args.source,
            args.destination,
            provider,
            args.limit,
            args.daily_limit,
            expected_task_id=task["id"],
            consent_url=args.consent_url,
        )
        return 0
    except (OSError, sqlite3.Error, ValueError, EOFError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
