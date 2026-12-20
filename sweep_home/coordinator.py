"""Invitation-only local queue. A trusted proxy handles TLS and limits traffic."""

import argparse
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .protocol import MAX_PACKET, validate_result, validate_task

LEASE_SECONDS = 3600
MAX_BODY = 2 * MAX_PACKET
LICENSES = ("MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "0BSD", "Zlib")
APP_ID = 0x4F535348


def _unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError("Duplicate JSON key")
    return dict(pairs)


def _decode(raw):
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _encode(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _item(value):
    raw = _encode(value)
    if len(raw) > MAX_PACKET:
        raise ValueError("Item exceeds 128 KiB")
    return raw


def _digest(key):
    return hashlib.sha256(key.encode("ascii")).digest()


def read_task_file(path: Path) -> dict:
    """Decode a size-bounded input file before checking admission."""
    if not path.is_file():
        raise ValueError("Select an OSS Sweep task file.")
    with path.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("Task file exceeds 1 MiB")
    try:
        return _decode(raw)
    except (ValueError, RecursionError):
        raise ValueError("Expected one UTF-8 JSON object with unique fields.") from None


def validate_admission(task: dict) -> None:
    """Apply snapshot restrictions. Operators verify consent and rights separately."""
    validate_task(task)
    if task["license"] not in LICENSES:
        raise ValueError("The project license is outside the pilot's supported list.")
    if re.search(
        r"has_pull_requests\s*[:=]\s*false|pull requests (?:are )?(?:turned off|disabled)"
        r"|collaborators_only|unrecognized pull_request_creation_policy",
        " ".join(task.get("hints", ())),
        re.I,
    ):
        raise ValueError("Repository restricts contributions or reports an unknown policy")
    if not re.fullmatch(r"[a-f0-9]{24}", task["id"]):
        raise ValueError("Expected a prepared OSS Sweep task ID")


class Coordinator:
    def __init__(self, path):
        self.path = Path(path).absolute()

    def init(self):
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(f"""
                BEGIN IMMEDIATE;
                CREATE TABLE members (
                    id INTEGER PRIMARY KEY, name TEXT COLLATE NOCASE NOT NULL,
                    digest BLOB UNIQUE NOT NULL, revoked INTEGER
                );
                CREATE UNIQUE INDEX active_member ON members(name) WHERE revoked IS NULL;
                CREATE TABLE tasks (
                    id TEXT PRIMARY KEY, repo TEXT COLLATE NOCASE NOT NULL,
                    task BLOB NOT NULL, consent_at INTEGER NOT NULL,
                    member INTEGER REFERENCES members(id), lease TEXT UNIQUE,
                    expires INTEGER, result BLOB, submitted INTEGER, exported INTEGER
                );
                CREATE INDEX available ON tasks(repo) WHERE result IS NULL;
                CREATE INDEX assignments ON tasks(member) WHERE result IS NULL;
                PRAGMA application_id = {APP_ID};
                PRAGMA user_version = 1;
                COMMIT;
            """)

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            if (
                db.execute("PRAGMA application_id").fetchone()[0] != APP_ID
                or db.execute("PRAGMA user_version").fetchone()[0] != 1
            ):
                raise ValueError("Expected an initialized OSS Sweep Home database")
            yield db

    def invite(self, name):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", name):
            raise ValueError("Use a short pseudonym without spaces")
        key = secrets.token_urlsafe(32)
        while key.startswith("sk-"):  # The desktop client reserves this prefix for provider keys.
            key = secrets.token_urlsafe(32)
        with self._transaction() as db:
            try:
                db.execute("INSERT INTO members(name,digest) VALUES(?,?)", (name, _digest(key)))
            except sqlite3.IntegrityError:
                raise ValueError("Active invitation exists. Revoke it before replacing it.") from None
        return key

    def revoke(self, name):
        with self._transaction() as db:
            member = db.execute(
                "SELECT id FROM members WHERE name=? AND revoked IS NULL", (name,)
            ).fetchone()
            if not member:
                raise ValueError("No active invitation with this name")
            db.execute("UPDATE members SET revoked=? WHERE id=?", (int(time.time()), member["id"]))
            db.execute(
                "UPDATE tasks SET member=NULL,lease=NULL,expires=NULL WHERE member=? AND result IS NULL",
                (member["id"],),
            )

    def enqueue(self, task, *, consent, license_id):
        raw = _item(task)
        validate_admission(task)
        if consent is not True or task["license"] != license_id:
            raise ValueError("Confirm project consent and the exact supported SPDX license")
        with self._transaction() as db:
            return bool(
                db.execute(
                    "INSERT INTO tasks(id,repo,task,consent_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(id) DO NOTHING",
                    (task["id"], task["repository"], raw, int(time.time())),
                ).rowcount
            )

    def request(self, key, endpoint, body):
        with self._transaction() as db:
            row = db.execute(
                "SELECT id FROM members WHERE digest=? AND revoked IS NULL", (_digest(key),)
            ).fetchone()
            if not row:
                raise PermissionError
            now = int(time.time())
            if endpoint == "/claim" and body.keys() == {"repository"}:
                repo = body["repository"]
                if not isinstance(repo, str) or not re.fullmatch(
                    r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}", repo
                ):
                    raise ValueError("Expected owner/repo")
                return _claim(db, row["id"], now, repo)
            if endpoint == "/submit" and body.keys() == {"lease", "result"}:
                return _submit(db, row["id"], now, body["lease"], body["result"])
            raise ValueError("Unexpected request")

    def export(self, dest, *, all_results=False):
        with self._transaction() as db:
            dest.mkdir(mode=0o700)
            count = 0
            for row in db.execute(
                "SELECT t.*,m.name FROM tasks t JOIN members m ON t.member=m.id "
                "WHERE result IS NOT NULL AND (exported IS NULL OR ?)",
                (all_results,),
            ):
                task, result = _decode(row["task"]), _decode(row["result"])
                validate_task(task)
                validate_result(task, result)
                if task["id"] != row["id"] or not re.fullmatch(r"[a-f0-9]{24}", row["id"]):
                    raise ValueError("Invalid stored identity")
                folder = dest / row["id"]
                folder.mkdir(mode=0o700)
                (folder / "task.json").write_bytes(row["task"])
                (folder / "result.json").write_bytes(row["result"])
                (folder / "proposal.json").write_bytes(_encode(result["proposal"]))
                (folder / "review.json").write_bytes(
                    _encode(
                        {
                            "state": "pending_review",
                            "participant": row["name"],
                            "submitted": row["submitted"],
                            "consent_at": row["consent_at"],
                        }
                    )
                )
                count += 1
            db.execute(
                "UPDATE tasks SET exported=? WHERE result IS NOT NULL AND exported IS NULL",
                (int(time.time()),),
            )
            return count


def _claim(db, member, now, repo):
    row = db.execute(
        "SELECT repo,task,lease FROM tasks WHERE member=? AND result IS NULL AND expires>?",
        (member, now),
    ).fetchone()
    if row:
        if row["repo"].lower() != repo.lower():
            return {"task": None}
        return {"task": _decode(row["task"]), "lease": row["lease"]}
    row = db.execute(
        "SELECT id,task FROM tasks WHERE repo=? AND result IS NULL "
        "AND (expires IS NULL OR expires<=?) ORDER BY rowid LIMIT 1",
        (repo, now),
    ).fetchone()
    if not row:
        return {"task": None}
    lease = secrets.token_urlsafe(32)
    db.execute(
        "UPDATE tasks SET member=?,lease=?,expires=? WHERE id=?",
        (member, lease, now + LEASE_SECONDS, row["id"]),
    )
    return {"task": _decode(row["task"]), "lease": lease}


class LeaseConflict(Exception):
    pass


def _submit(db, member, now, lease, result):
    if not isinstance(lease, str) or not isinstance(result, dict):
        raise ValueError("Invalid submission")
    raw = _item(result)
    row = db.execute(
        "SELECT id,task,expires,result FROM tasks WHERE member=? AND lease=?", (member, lease)
    ).fetchone()
    if not row:
        raise LeaseConflict
    if row["result"] is not None:
        if raw != row["result"]:
            raise LeaseConflict
    else:
        if row["expires"] <= now:
            raise LeaseConflict
        validate_result(_decode(row["task"]), result)
        db.execute("UPDATE tasks SET result=?,submitted=? WHERE id=?", (raw, now, row["id"]))
    return {"accepted": True}


class _Handler(BaseHTTPRequestHandler):
    timeout = 8

    def log_message(self, *args):
        # Never log request paths, headers, volunteer payloads or parser errors.
        pass

    def _reply(self, code, response):
        data = _encode(response)
        self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        self._reply(code, {"error": "Request rejected"})

    def do_POST(self):
        h = self.headers
        if h.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"] or "Origin" in h:
            return self.send_error(403)
        if self.path not in ("/claim", "/submit"):
            return self.send_error(404)
        auth = h.get_all("Authorization", [])
        token = re.fullmatch(r"Bearer ([A-Za-z0-9_-]{43})", auth[0]) if len(auth) == 1 else None
        if not token:
            return self.send_error(401)
        if "Transfer-Encoding" in h or "Content-Encoding" in h:
            return self.send_error(400)
        if len(h.get_all("Content-Type", [])) != 1 or h.get_content_type() != "application/json":
            return self.send_error(415)
        lengths = h.get_all("Content-Length", [])
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,9}", lengths[0]):
            return self.send_error(400)
        size = int(lengths[0])
        if size > MAX_BODY:
            return self.send_error(413)
        try:
            raw = self.rfile.read(size)
            if len(raw) != size:
                return self.send_error(400)
            reply = self.server.queue.request(token.group(1), self.path, _decode(raw))
        except PermissionError:
            return self.send_error(401)
        except LeaseConflict:
            return self.send_error(409)
        except (ValueError, RecursionError):
            return self.send_error(400)
        except sqlite3.Error:
            return self.send_error(503)
        self._reply(200, reply)


class Server(HTTPServer):
    """One buffered request at a time for a small, trusted proxy."""

    def __init__(self, queue, port=8765):
        self.queue = queue
        with queue._transaction():
            pass
        super().__init__(("127.0.0.1", port), _Handler)

    def handle_error(self, request, client_address):
        # Avoid leaking request data through errors from stdlib HTTP parsing.
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Create a new local database")
    for action in ("invite", "revoke"):
        commands.add_parser(action).add_argument("name")
    enqueue = commands.add_parser("enqueue")
    enqueue.add_argument("task", type=Path)
    enqueue.add_argument(
        "--consent",
        required=True,
        action="store_true",
        help="Confirm project permission to distribute this public task",
    )
    enqueue.add_argument("--license", required=True, choices=LICENSES)
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8765)
    export = commands.add_parser("export")
    export.add_argument("directory", type=Path)
    export.add_argument("--all", action="store_true", help="Include previously exported proposals")
    args = parser.parse_args(argv)
    queue = Coordinator(args.db)
    try:
        if args.command == "init":
            queue.init()
        elif args.command == "invite":
            print(queue.invite(args.name))
        elif args.command == "revoke":
            queue.revoke(args.name)
        elif args.command == "enqueue":
            added = queue.enqueue(
                read_task_file(args.task), consent=args.consent, license_id=args.license
            )
            print("Queued" if added else "Already queued or completed")
        elif args.command == "export":
            count = queue.export(args.directory, all_results=args.all)
            print(f"Exported {count} proposals for independent review")
        elif args.command == "serve":
            if not 1 <= args.port <= 65535:
                raise ValueError("Choose a TCP port from 1 through 65535")
            with Server(queue, args.port) as server:
                print(f"Listening on 127.0.0.1:{args.port}", flush=True)
                server.serve_forever()
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, sqlite3.Error, RecursionError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
