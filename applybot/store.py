"""Local job queue. One SQLite file in your private folder."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

# new        found or pasted, form not read yet
# questions  read, but some required answers are missing
# ready      complete, waiting for your approval
# approved   you approved this exact set of answers
# submitting the button is about to be, or has been, pressed
# submitted  the site confirmed it (or you said so)
# yours      open the page and finish by hand
# check      submit was pressed but no confirmation was seen. Never retried by itself.
# failed     something broke before submitting; safe to retry
# skipped    you said no, or a filter did
SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, ats TEXT NOT NULL, board TEXT, job_id TEXT,
  company TEXT NOT NULL, title TEXT NOT NULL, location TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL, apply_url TEXT NOT NULL, source TEXT NOT NULL,
  posted_at REAL, found_at REAL NOT NULL, updated_at REAL NOT NULL, prepared_at REAL, submitted_at REAL,
  status TEXT NOT NULL DEFAULT 'new', note TEXT NOT NULL DEFAULT '',
  answers TEXT NOT NULL DEFAULT '[]', approved_hash TEXT, resume TEXT, resume_hash TEXT);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs (status);
CREATE TABLE IF NOT EXISTS saved (scope TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
TRY = 1  # seconds between looks at a file that another program holds


def file_hash(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def plan_hash(answers: list[dict], resume_hash: str) -> str:
    """Fingerprint of exactly what you approved: every question, answer, and the résumé file."""
    body = [[a["key"], a["kind"], a["options"], a["value"]] for a in answers]
    return hashlib.sha256(json.dumps([body, resume_hash]).encode()).hexdigest()


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.local = threading.local()  # how long this thread waits for another program
        self.handed_out: dict[int, float] = {}  # approved jobs the worker took, and as of when
        path.touch(mode=0o600)  # private before anything is written; SQLite's side files copy this
        path.chmod(0o600)
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
        with self.db(write=True) as db:
            for statement in SCHEMA.split(";"):
                db.execute(statement)

    @contextmanager
    def db(self, write: bool = False):
        conn = sqlite3.connect(self.path, timeout=TRY if write else 15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            if write:
                self._wait_for_turn(conn)
            with conn:
                yield conn
        finally:
            conn.close()

    def _wait_for_turn(self, conn) -> None:
        """Wait while another program is writing. The worker waits as long as it takes: giving up
        would end it, or lose that an application was sent."""
        give_up, told = time.monotonic() + getattr(self.local, "wait", math.inf), False
        while True:
            try:
                conn.execute("BEGIN IMMEDIATE")
                return
            except sqlite3.OperationalError as err:
                if err.sqlite_errorcode & 0xff != sqlite3.SQLITE_BUSY or time.monotonic() >= give_up:
                    raise
            if not told:
                print(f"Another program is using {self.path}. Waiting for it to finish.")
                told = True

    @contextmanager
    def patience(self, seconds: float):
        """Inside this block, a write gives up after `seconds`. For a person who is waiting for a page."""
        self.local.wait = seconds
        try:
            yield
        finally:
            del self.local.wait

    @staticmethod
    def _job(row) -> dict | None:
        if row is None:
            return None
        job = dict(row)
        job["answers"] = json.loads(job["answers"])
        return job

    def add(self, link, *, company: str | None, title: str | None, url: str, source: str,
            location: str | None = "", posted_at: float | None = None) -> int | None:
        """Queue a job. Returns None when it is already known."""
        now = time.time()
        with self.db(write=True) as db:
            cur = db.execute(
                "INSERT INTO jobs (key, ats, board, job_id, company, title, location, url, apply_url,"
                " source, posted_at, found_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT (key) DO NOTHING",
                (link.key, link.ats, link.board, link.job_id, company or link.board or "Unknown company",
                 title or "Unknown role", location or "", url, link.apply_url, source, posted_at, now, now))
            return cur.lastrowid if cur.rowcount else None

    def get(self, job_id: int) -> dict | None:
        with self.db() as db:
            return self._job(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    def by_key(self, key: str) -> dict | None:
        with self.db() as db:
            return self._job(db.execute("SELECT * FROM jobs WHERE key=?", (key,)).fetchone())

    def list(self, *statuses: str, limit: int = -1, brief: bool = False) -> list[dict]:
        """Newest first, all of them unless `limit` says otherwise. `brief` leaves out the answers, which are most of the size."""
        marks = ",".join("?" * len(statuses))
        columns = "id, company, title, location, status, note" if brief else "*"
        with self.db() as db:
            rows = db.execute(f"SELECT {columns} FROM jobs WHERE status IN ({marks}) ORDER BY updated_at DESC LIMIT ?",
                              (*statuses, limit)).fetchall()
        return [dict(r) if brief else self._job(r) for r in rows]

    def counts(self) -> dict[str, int]:
        with self.db() as db:
            return dict(db.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall())

    def next(self, status: str) -> dict | None:
        """Links you pasted come first, then the newest postings."""
        with self.db() as db:
            job = self._job(db.execute(
                "SELECT * FROM jobs WHERE status=? ORDER BY source='you' DESC, COALESCE(posted_at, found_at) DESC"
                " LIMIT 1", (status,)).fetchone())
        if job and status == "approved":
            self.handed_out[job["id"]] = job["updated_at"]
        return job

    def move(self, job_id: int, to: str, *, only_from: tuple[str, ...] | None = None,
             as_of: float | None = None, **fields) -> bool:
        """Change status in one atomic step. False when the job was no longer where we thought.

        `as_of` is the `updated_at` of the copy you worked from. It also refuses when anything changed since.
        Without it, an approved job must still be the copy that `next` handed out: the worker may be filling in
        answers that you stopped, corrected and approved again in the meantime."""
        fields = {**fields, "status": to}
        if "answers" in fields:
            fields["answers"] = json.dumps(fields["answers"])
        # Never the same time twice, so `updated_at` works as a version number.
        sets = ",".join(f"{name}=?" for name in fields) + ", updated_at=MAX(?, updated_at + 0.00001)"
        where, args = "id=?", [*fields.values(), time.time(), job_id]
        if only_from:
            where += f" AND status IN ({','.join('?' * len(only_from))})"
            args += only_from
        if as_of is not None:
            where += " AND updated_at=?"
            args.append(as_of)
        elif job_id in self.handed_out:
            where += " AND (status!='approved' OR updated_at=?)"
            args.append(self.handed_out[job_id])
        with self.db(write=True) as db:
            return db.execute(f"UPDATE jobs SET {sets} WHERE {where}", args).rowcount == 1

    def count_since(self, column: str, since: float) -> int:
        assert column in ("prepared_at", "submitted_at")
        with self.db() as db:
            return db.execute(f"SELECT COUNT(*) FROM jobs WHERE {column} >= ? AND source != 'you'"
                              if column == "prepared_at" else
                              f"SELECT COUNT(*) FROM jobs WHERE {column} >= ?", (since,)).fetchone()[0]

    def applied_to(self, company: str, except_id: int) -> list[dict]:
        with self.db() as db:
            return [dict(r) for r in db.execute(
                "SELECT id, title, status FROM jobs WHERE lower(company)=lower(?) AND id!=?"
                " AND status IN ('submitted','check','submitting')", (company, except_id))]

    def saved(self) -> dict:
        with self.db() as db:
            return {r["scope"]: json.loads(r["value"]) for r in db.execute("SELECT * FROM saved")}

    def save_answer(self, scope: str, value) -> None:
        with self.db(write=True) as db:
            db.execute("INSERT OR REPLACE INTO saved VALUES (?,?)", (scope, json.dumps(value)))

    def forget(self, *scopes: str) -> None:
        with self.db(write=True) as db:
            db.executemany("DELETE FROM saved WHERE scope=?", [(s,) for s in scopes])

    def meta(self, name: str, default=None):
        with self.db() as db:
            row = db.execute("SELECT value FROM meta WHERE name=?", (name,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_meta(self, name: str, value) -> None:
        with self.db(write=True) as db:
            db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (name, json.dumps(value)))
