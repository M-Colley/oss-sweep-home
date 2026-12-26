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

from . import consent as policy
from . import protocol, verify
from ._snapshot import validate_repo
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
    """Apply snapshot restrictions before the separate live permission check."""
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


class RepositoryPaused(ValueError):
    """Keep unfinished submissions in the client's outbox for a later retry."""


def _migrate(db):
    # Execute statements individually. executescript would commit the caller's lock.
    db.execute("CREATE TABLE paused (repo TEXT COLLATE NOCASE PRIMARY KEY NOT NULL)")
    db.execute(
        "CREATE TABLE exclusions (task TEXT NOT NULL REFERENCES tasks(id), "
        "name TEXT COLLATE NOCASE NOT NULL, until INTEGER, PRIMARY KEY(task,name))"
    )
    db.execute(
        "CREATE TABLE reviews (task TEXT PRIMARY KEY NOT NULL REFERENCES tasks(id), "
        "reviewer TEXT NOT NULL, verdict TEXT NOT NULL CHECK(verdict IN ('approved','rejected')), "
        "reviewed INTEGER NOT NULL, report BLOB, CHECK((verdict='approved')=(report IS NOT NULL)))"
    )
    db.execute("PRAGMA user_version=2")


def _migrate_grants(db):
    db.execute(
        "CREATE TABLE grants (repo TEXT COLLATE NOCASE PRIMARY KEY NOT NULL, "
        "url TEXT NOT NULL, actor INTEGER NOT NULL, expires INTEGER NOT NULL)"
    )
    db.execute("CREATE TABLE withdrawn (url TEXT PRIMARY KEY NOT NULL, revoked INTEGER NOT NULL)")
    db.execute("PRAGMA user_version=3")


def _name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", value):
        raise ValueError("Use a short pseudonym without spaces")


def _paused(db, repo):
    return db.execute("SELECT 1 FROM paused WHERE repo=?", (repo,)).fetchone() is not None


def _require_active(db, repo):
    if _paused(db, repo):
        raise RepositoryPaused("Repository is paused")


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
        with self._transaction():
            pass

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if db.execute("PRAGMA application_id").fetchone()[0] != APP_ID or version not in (1, 2, 3):
                raise ValueError("Expected an initialized OSS Sweep Home database")
            if version == 1:
                _migrate(db)
            if version < 3:
                _migrate_grants(db)
            yield db

    def authorize(self, repo, url):
        grant = policy.verify(repo, url)
        with self._transaction() as db:
            if db.execute("SELECT 1 FROM withdrawn WHERE url=?", (grant.url,)).fetchone():
                raise ValueError("This authorization was withdrawn. Use a new comment.")
            current = db.execute("SELECT url,actor,expires FROM grants WHERE repo=?", (repo,)).fetchone()
            if current and tuple(current) != grant:
                raise ValueError("Withdraw the previous grant before replacing it")
            db.execute("INSERT OR IGNORE INTO grants VALUES(?,?,?,?)", (repo, *grant))

    def withdraw(self, repo):
        with self._transaction() as db:
            grant = db.execute("SELECT url FROM grants WHERE repo=?", (validate_repo(repo),)).fetchone()
            if not grant:
                raise ValueError("No current authorization to withdraw")
            db.execute("INSERT INTO withdrawn VALUES(?,?)", (grant["url"], int(time.time())))
            db.execute("DELETE FROM grants WHERE repo=?", (repo,))
            db.execute(
                "UPDATE tasks SET member=NULL,lease=NULL,expires=NULL WHERE repo=? AND result IS NULL",
                (repo,),
            )

    def _permit(self, db, repo):
        _require_active(db, repo)
        grant = db.execute("SELECT url,actor,expires FROM grants WHERE repo=?", (repo,)).fetchone()
        if not grant or grant["expires"] <= time.time():
            raise RepositoryPaused("Project needs current verified maintainer consent")
        try:
            current = policy.verify(repo, grant["url"])
            if current != tuple(grant):
                raise ValueError("Authorization changed")
            return current
        except ValueError as exc:
            raise RepositoryPaused(str(exc)) from exc

    def invite(self, name):
        _name(name)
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

    def pause(self, repo):
        with self._transaction() as db:
            db.execute("INSERT OR IGNORE INTO paused(repo) VALUES(?)", (validate_repo(repo),))

    def resume(self, repo):
        with self._transaction() as db:
            if not db.execute("DELETE FROM paused WHERE repo=?", (validate_repo(repo),)).rowcount:
                raise ValueError("Repository is not paused")

    def status(self):
        with self._transaction() as db:
            rules = policy.exclusions()
            db.create_function("excluded", 1, lambda repo: policy.excluded(repo, rules))
            return dict(
                db.execute(
                    """
                    WITH held AS (
                        SELECT repo FROM paused UNION
                        SELECT t.repo FROM tasks t LEFT JOIN grants g ON t.repo=g.repo
                        WHERE g.repo IS NULL OR g.expires<=:now OR excluded(t.repo)
                    )
                    SELECT (SELECT count(*) FROM members WHERE revoked IS NULL) AS members,
                           (SELECT count(*) FROM held) AS paused_repositories,
                           count(p.repo) AS paused_tasks,
                           count(CASE WHEN p.repo IS NULL AND result IS NULL
                                           AND (expires IS NULL OR expires<=:now) THEN 1 END) AS queued,
                           count(CASE WHEN p.repo IS NULL AND result IS NULL
                                           AND expires>:now THEN 1 END) AS leased,
                           count(result) AS submitted,
                           count(CASE WHEN p.repo IS NULL AND result IS NOT NULL
                                           AND exported IS NULL THEN 1 END) AS awaiting_export,
                           count(result)-count(r.verdict) AS pending,
                           count(CASE WHEN r.verdict='approved' THEN 1 END) AS approved,
                           count(CASE WHEN r.verdict='rejected' THEN 1 END) AS rejected
                    FROM tasks t LEFT JOIN held p ON p.repo=t.repo
                                 LEFT JOIN reviews r ON r.task=t.id
                    """,
                    {"now": int(time.time())},
                ).fetchone()
            )

    def enqueue(self, task, *, consent, license_id):
        raw = _item(task)
        validate_admission(task)
        if consent is not True or task["license"] != license_id:
            raise ValueError("Confirm project consent and the exact supported SPDX license")
        with self._transaction() as db:
            self._permit(db, task["repository"])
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
                "SELECT id,name FROM members WHERE digest=? AND revoked IS NULL", (_digest(key),)
            ).fetchone()
            if not row:
                raise PermissionError
            now = int(time.time())
            if endpoint == "/claim" and body.keys() == {"repository"}:
                repo = validate_repo(body["repository"])
                packet = _claim(db, row, now, repo)
                if packet["task"] is not None:
                    self._permit(db, repo)
                return packet
            if endpoint == "/check" and body.keys() == {"lease", "task_id", "action"}:
                if body["action"] not in ("model", "delivery") or not isinstance(body["lease"], str):
                    raise ValueError("Invalid permission check")
                task = db.execute(
                    "SELECT id,repo,expires,result IS NOT NULL AS submitted FROM tasks WHERE member=? AND lease=?",
                    (row["id"], body["lease"]),
                ).fetchone()
                if (
                    not task
                    or task["id"] != body["task_id"]
                    or (task["submitted"] and body["action"] != "delivery")
                    or (not task["submitted"] and task["expires"] <= now)
                ):
                    raise LeaseConflict
                self._permit(db, task["repo"])
                return {"allowed": True}
            if endpoint == "/release" and body.keys() == {"lease", "reason"}:
                return _release(db, row, now, body["lease"], body["reason"])
            if endpoint == "/submit" and body.keys() == {"lease", "result"}:
                return _submit(db, row["id"], now, body["lease"], body["result"], self._permit)
            raise ValueError("Unexpected request")

    def review(self, task_id, *, reviewer, verdict, report=None, regression=None):
        _name(reviewer)
        if verdict not in ("approved", "rejected"):
            raise ValueError("Expected an approved or rejected verdict")
        raw = None
        if verdict == "approved":
            if not report or not regression or Path(regression).suffix != ".py":
                raise ValueError("Approval requires a verification report and a reviewer Python script")
            raw = verify._read(Path(report), MAX_PACKET)
            script = verify._read(Path(regression), verify._REGRESSION_LIMIT)
        elif report is not None or regression is not None:
            raise ValueError("Only approval accepts a verification report and script")
        with self._transaction() as db:
            row = db.execute(
                "SELECT t.repo,t.task,t.result,m.name FROM tasks t JOIN members m ON m.id=t.member "
                "WHERE t.id=? AND t.result IS NOT NULL AND t.exported IS NOT NULL",
                (task_id,),
            ).fetchone()
            if not row:
                raise ValueError("Select an exported proposal")
            self._permit(db, row["repo"])
            if reviewer.lower() == row["name"].lower():
                raise ValueError("The participant cannot review their own proposal")
            if raw is not None:
                _check_report(row, raw, script)
            if not db.execute(
                "INSERT INTO reviews(task,reviewer,verdict,reviewed,report) VALUES(?,?,?,?,?) "
                "ON CONFLICT(task) DO NOTHING",
                (task_id, reviewer, verdict, int(time.time()), raw),
            ).rowcount:
                raise ValueError("A verdict is already recorded")

    def export(self, dest, *, all_results=False):
        with self._transaction() as db:
            ids = db.execute(
                "SELECT id FROM tasks WHERE result IS NOT NULL AND (exported IS NULL OR ?) "
                "AND repo NOT IN (SELECT repo FROM paused)",
                (all_results,),
            ).fetchall()
        dest.mkdir(mode=0o700)
        count = 0
        # Release the write lock between exports so an operator can withdraw a grant.
        for candidate in ids:
            with self._transaction() as db:
                row = db.execute(
                    "SELECT t.*,m.name,r.verdict,r.reviewer,r.reviewed,r.report FROM tasks t "
                    "JOIN members m ON t.member=m.id LEFT JOIN reviews r ON r.task=t.id "
                    "WHERE t.id=? AND (exported IS NULL OR ?)",
                    (candidate["id"], all_results),
                ).fetchone()
                if not row:
                    continue
                try:
                    grant = self._permit(db, row["repo"])
                except RepositoryPaused:
                    continue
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
                metadata = {
                    "state": row["verdict"] or "pending_review",
                    "participant": row["name"],
                    "submitted": row["submitted"],
                    "consent_at": row["consent_at"],
                }
                if grant is not None:
                    metadata["permission"] = dict(grant._asdict(), scope=policy.SCOPE)
                if row["verdict"]:
                    metadata.update(reviewer=row["reviewer"], reviewed=row["reviewed"])
                if row["report"] is not None:
                    (folder / "report.json").write_bytes(row["report"])
                    metadata["report_sha256"] = verify._hash(row["report"])
                (folder / "review.json").write_bytes(_encode(metadata))
                db.execute(
                    "UPDATE tasks SET exported=? WHERE id=? AND exported IS NULL",
                    (int(time.time()), row["id"]),
                )
                count += 1
        return count


def _check_report(row, raw, script):
    """Match the current verifier format to the original, byte-exact export."""
    report = _decode(raw)
    if report.keys() != {
        "verified",
        "task_id",
        "repository",
        "base_sha",
        "image",
        "image_id",
        "os",
        "architecture",
        "sha256",
        "before",
        "after",
        "limitations",
    }:
        raise ValueError("Expected the complete verifier report")
    if not script or b"\0" in script:
        raise ValueError("Invalid reviewer script")
    script.decode("utf-8")
    task, result = _decode(row["task"]), _decode(row["result"])
    before, after = verify._snapshots(task, result)
    expected_hashes = {
        "task": verify._hash(row["task"]),
        "result": verify._hash(row["result"]),
        "reviewer": verify._hash(script),
        "before_snapshot": verify._hash(protocol.encode(before)),
        "after_snapshot": verify._hash(protocol.encode(after)),
    }
    if (
        report.get("verified") is not True
        or report.get("task_id") != task["id"]
        or report.get("repository") != task["repository"]
        or report.get("base_sha") != task["base_sha"]
        or report.get("sha256") != expected_hashes
        or report.get("os") != "linux"
        or report.get("architecture") not in ("amd64", "arm64")
        or not isinstance(report.get("image"), str)
        or not verify._IMAGE_REF.fullmatch(report["image"])
        or not isinstance(report.get("image_id"), str)
        or not verify._IMAGE_ID.fullmatch(report["image_id"])
        or report.get("limitations") != verify._LIMITATIONS
    ):
        raise ValueError("Supply the successful verifier report for this exact export and script")
    markers = set()
    for phase, code in (("before", 1), ("after", 0)):
        observed = report.get(phase)
        marker = observed.get("expected_marker") if isinstance(observed, dict) else None
        if not isinstance(marker, str) or not verify._MARKER.fullmatch(marker) or marker in markers:
            raise ValueError("The verification report needs two distinct markers")
        markers.add(marker)
        # Compare JSON types strictly. Python equality would allow true as the exit code 1.
        if _encode(observed) != _encode(
            {
                "state": "completed",
                "exit_code": code,
                "expected_exit_code": code,
                "expected_marker": marker,
                "marker_matched": True,
                "verified": True,
                "cleanup_completed": True,
            }
        ):
            raise ValueError("The regression must fail before the edit and pass afterwards")


def _claim(db, member, now, repo):
    if _paused(db, repo):
        return {"task": None}
    row = db.execute(
        "SELECT repo,task,lease FROM tasks WHERE member=? AND result IS NULL AND expires>?",
        (member["id"], now),
    ).fetchone()
    if row:
        if row["repo"].lower() != repo.lower():
            return {"task": None}
        return {"task": _decode(row["task"]), "lease": row["lease"]}
    row = db.execute(
        "SELECT id,task FROM tasks t WHERE repo=? AND result IS NULL "
        "AND (expires IS NULL OR expires<=?) AND NOT EXISTS ("
        "SELECT 1 FROM exclusions e WHERE e.task=t.id AND name=? AND (until IS NULL OR until>?)) "
        "ORDER BY rowid LIMIT 1",
        (repo, now, member["name"], now),
    ).fetchone()
    if not row:
        return {"task": None}
    lease = secrets.token_urlsafe(32)
    db.execute(
        "UPDATE tasks SET member=?,lease=?,expires=? WHERE id=?",
        (member["id"], lease, now + LEASE_SECONDS, row["id"]),
    )
    return {"task": _decode(row["task"]), "lease": lease}


class LeaseConflict(Exception):
    pass


def _release(db, member, now, lease, reason):
    if not isinstance(lease, str) or reason not in ("seen", "budget", "stop"):
        raise ValueError("Invalid release request")
    row = db.execute(
        "SELECT id FROM tasks WHERE member=? AND lease=? AND expires>? AND result IS NULL",
        (member["id"], lease, now),
    ).fetchone()
    if not row:
        raise LeaseConflict
    if reason != "stop":
        until = None if reason == "seen" else (now // 86400 + 1) * 86400
        db.execute(
            "INSERT INTO exclusions(task,name,until) VALUES(?,?,?) "
            "ON CONFLICT(task,name) DO UPDATE SET until=excluded.until",
            (row["id"], member["name"], until),
        )
    db.execute("UPDATE tasks SET member=NULL,lease=NULL,expires=NULL WHERE id=?", (row["id"],))
    return {"released": True}


def _submit(db, member, now, lease, result, permit):
    if not isinstance(lease, str) or not isinstance(result, dict):
        raise ValueError("Invalid submission")
    raw = _item(result)
    row = db.execute(
        "SELECT id,repo,task,expires,result FROM tasks WHERE member=? AND lease=?", (member, lease)
    ).fetchone()
    if not row:
        raise LeaseConflict
    if row["result"] is None and row["expires"] <= now:
        raise LeaseConflict
    permit(db, row["repo"])
    if row["result"] is not None:
        if raw != row["result"]:
            raise LeaseConflict
    else:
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
        if self.path not in ("/claim", "/submit", "/release", "/check"):
            return self.send_error(404)
        if self.path == "/claim" and h.get_all("X-Sweep-Consent") != ["1"]:
            return self.send_error(426)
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
        except RepositoryPaused:
            return self.send_error(503)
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
    commands.add_parser("status", help="Print aggregate queue and review counts as JSON")
    grant = commands.add_parser("authorize", help="Verify a maintainer's project permission")
    grant.add_argument("repository")
    grant.add_argument("comment_url")
    for action in ("pause", "resume", "withdraw"):
        commands.add_parser(action).add_argument("repository")
    for action in ("invite", "revoke"):
        commands.add_parser(action).add_argument("name")
    enqueue = commands.add_parser("enqueue")
    enqueue.add_argument("task", type=Path)
    enqueue.add_argument(
        "--consent",
        required=True,
        action="store_true",
        help="Confirm operator review of this task after authorizing the project",
    )
    enqueue.add_argument("--license", required=True, choices=LICENSES)
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8765)
    export = commands.add_parser("export")
    export.add_argument("directory", type=Path)
    export.add_argument("--all", action="store_true", help="Include previously exported proposals")
    review = commands.add_parser("review", help="Record an independent verdict for an exported task")
    review.add_argument("task_id")
    review.add_argument("--reviewer", required=True)
    review.add_argument("--verdict", required=True, choices=("approved", "rejected"))
    review.add_argument("--report", type=Path, help="Verifier JSON required for approval")
    review.add_argument("--regression", type=Path, help="Reviewer Python script required for approval")
    args = parser.parse_args(argv)
    queue = Coordinator(args.db)
    try:
        if args.command == "init":
            queue.init()
        elif args.command == "status":
            print(json.dumps(queue.status(), sort_keys=True))
        elif args.command == "authorize":
            queue.authorize(args.repository, args.comment_url)
        elif args.command == "withdraw":
            queue.withdraw(args.repository)
        elif args.command == "pause":
            queue.pause(args.repository)
        elif args.command == "resume":
            queue.resume(args.repository)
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
        elif args.command == "review":
            queue.review(
                args.task_id,
                reviewer=args.reviewer,
                verdict=args.verdict,
                report=args.report,
                regression=args.regression,
            )
            print(f"Recorded {args.verdict} verdict")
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
