"""Local job queue. One SQLite file in your private folder."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime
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
STATUS = {
    "new": "Waiting to be read", "questions": "Needs your answers", "ready": "Ready to approve",
    "approved": "Approved, waiting its turn", "submitting": "Being sent now", "submitted": "Submitted",
    "yours": "Finish by hand", "check": "May or may not have been sent", "failed": "Stopped before sending",
    "skipped": "Skipped",
}
# Where a job may come from, by where it goes. approved and submitting are missing on purpose: approve() and claim()
# are the only ways in.
FROM = {
    "new": ("new", "questions", "ready", "approved", "failed", "yours", "check", "submitted", "skipped"),
    "questions": ("new", "questions", "ready", "approved", "submitted", "skipped"),
    "ready": ("new", "questions", "ready", "approved", "submitted", "skipped"),
    "yours": ("new", "approved", "submitting", "submitted", "yours", "skipped"),
    "failed": ("new", "questions", "ready", "approved"),
    "check": ("submitting", "check"),
    "submitted": ("new", "questions", "ready", "approved", "submitting", "yours", "check", "failed", "skipped"),
    "skipped": ("new", "questions", "ready", "approved", "yours", "failed", "check"),
}
# How the file came to look as it does. Only ever add a step at the end: people have files of every age.
STEPS = ("""CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, ats TEXT NOT NULL, board TEXT, job_id TEXT,
  company TEXT NOT NULL, title TEXT NOT NULL, location TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL, apply_url TEXT NOT NULL, source TEXT NOT NULL,
  posted_at REAL, found_at REAL NOT NULL, updated_at REAL NOT NULL, prepared_at REAL, submitted_at REAL,
  status TEXT NOT NULL DEFAULT 'new', note TEXT NOT NULL DEFAULT '',
  answers TEXT NOT NULL DEFAULT '[]', approved_hash TEXT, resume TEXT, resume_hash TEXT);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs (status);
CREATE TABLE IF NOT EXISTS saved (scope TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS boards (
  ats TEXT NOT NULL, board TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', own_name TEXT NOT NULL DEFAULT '',
  fed INTEGER NOT NULL DEFAULT 0, probe TEXT, etag TEXT,
  checked_at REAL NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0, fails INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (ats, board));
CREATE TABLE IF NOT EXISTS feed_refused (key TEXT PRIMARY KEY);
""", """
ALTER TABLE jobs ADD COLUMN posting TEXT NOT NULL DEFAULT '';
""", """
ALTER TABLE jobs ADD COLUMN site_failed INTEGER NOT NULL DEFAULT 0;
""", """
ALTER TABLE jobs ADD COLUMN unused TEXT NOT NULL DEFAULT '[]';
""")
# What the review page says about a job on any other site than those applybot fills in.
BY_HAND = "This site is not supported yet. Open it and apply by hand."
MAYBE_SENT = "This may already have been sent. Check your email before you apply again."
SENT = ("approved", "submitting", "submitted", "check")  # counts as applied, to a company that limits how often you may
LONG = 80  # characters that make an answer worth offering again
COPIES = 3  # how many earlier copies of the file are kept, at most one a day
TRY = 1  # seconds between looks at a file that another program holds


def midnight() -> float:
    return datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def file_hash(path: str | Path) -> str:
    return bytes_hash(Path(path).read_bytes())


def bytes_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def one_line(text: str) -> str:
    """A name as sites give it, without the characters that steer a terminal or can't be saved."""
    return re.sub("[\\s\x00-\x1f\x7f-\x9f\ud800-\udfff]+", " ", text).strip()


def plan_hash(answers: list[dict], resume_hash: str, job_key: str) -> str:
    """Fingerprint of exactly what you approved: the posting, every question with the text under it, every answer,
    and the résumé file."""
    body = [[a["key"], a["kind"], a["options"], a.get("help", ""), a["value"]] for a in answers]
    return hashlib.sha256(json.dumps([job_key, body, resume_hash]).encode()).hexdigest()


_CLAIMED = object()


class Permit:
    """Permission to press Submit on one job, once. Only Store.claim() makes one, and form.press_submit() needs one."""
    def __init__(self, job_id: int, made_by: object):
        if made_by is not _CLAIMED:
            raise TypeError("only Store.claim() gives permission to submit")
        self.job_id, self._used = job_id, False

    def spend(self) -> None:
        if self._used:
            raise RuntimeError("Submit is never pressed twice")
        self._used = True


def holds(job: dict, resume_hash: str) -> bool:
    """Whether your approval still covers this job as it is now."""
    return job["status"] == "approved" and bool(job["approved_hash"]) \
        and plan_hash(job["answers"], resume_hash, job["key"]) == job["approved_hash"]


def still(job: dict, note: str) -> str:
    """A job that may already have gone out keeps saying so, whatever happens to it next."""
    return f"{note} {MAYBE_SENT}" if MAYBE_SENT in job["note"] else note


class NewerFile(Exception):
    """The file has columns this version does not know."""


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.local = threading.local()  # how long this thread waits for another program
        path.touch(mode=0o600)  # private before anything is written; SQLite's side files copy this
        path.chmod(0o600)
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            used = db.execute("SELECT 1 FROM sqlite_master WHERE name='jobs'").fetchone()
        if version > len(STEPS):
            raise NewerFile(f"{path} was made by a newer applybot. Update this one: run `git pull` and `uv sync`.")
        if version < len(STEPS):
            if used:
                self.back_up()
            with self.db(write=True) as db:
                version = db.execute("PRAGMA user_version").fetchone()[0]  # another program may have been faster
                for step in STEPS[version:]:
                    for statement in filter(str.strip, step.split(";")):
                        db.execute(statement)
                db.execute(f"PRAGMA user_version={len(STEPS)}")

    def copies(self) -> list[Path]:
        """Earlier copies of the file, newest first."""
        return [p for n in range(1, COPIES + 1) if (p := self.path.with_name(f"{self.path.name}.{n}")).exists()]

    def back_up(self) -> None:
        """What you applied to and the answers you saved exist nowhere else. A copy never holds an approval: when you
        go back to it, that application may have been sent long ago."""
        fresh = self.path.with_name(self.path.name + ".new")
        fresh.unlink(missing_ok=True)
        fresh.touch(mode=0o600)
        source, target = sqlite3.connect(self.path), sqlite3.connect(fresh)
        try:
            source.backup(target)
            with target:
                target.execute("UPDATE jobs SET status='ready', approved_hash=NULL, note=? WHERE status='approved'", (MAYBE_SENT,))
            if target.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":  # or damage would replace the good copies
                raise sqlite3.DatabaseError("database disk image is malformed")
        finally:
            source.close()
            target.close()
        for n in range(COPIES, 1, -1):
            older = self.path.with_name(f"{self.path.name}.{n - 1}")
            if older.exists():
                os.replace(older, self.path.with_name(f"{self.path.name}.{n}"))
        os.replace(fresh, self.path.with_name(self.path.name + ".1"))

    def back_up_daily(self) -> None:
        if not (last := self.copies()) or not 0 <= time.time() - last[0].stat().st_mtime < 86400:
            self.back_up()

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
        job["answers"], job["unused"] = json.loads(job["answers"]), json.loads(job["unused"])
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
                (link.key, link.ats, link.board, link.job_id, one_line(company or "") or link.board or "Unknown company",
                 one_line(title or "") or "Unknown role", one_line(location or ""), url, link.apply_url, source, posted_at, now, now))
            return cur.lastrowid if cur.rowcount else None

    def get(self, job_id: int) -> dict | None:
        with self.db() as db:
            return self._job(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    def by_key(self, key: str) -> dict | None:
        with self.db() as db:
            return self._job(db.execute("SELECT * FROM jobs WHERE key=?", (key,)).fetchone())

    def list(self, *statuses: str, limit: int = -1, brief: bool = False) -> list[dict]:
        """Last changed first, all of them unless `limit` says otherwise. `brief` is for the list page: it counts the open
        questions and leaves out the answers, which are most of the size. What waits for you then comes with the least
        work first, and after that the newest postings."""
        marks = ",".join("?" * len(statuses))
        columns, order = "*", "updated_at DESC"
        if brief:  # `open` counts the same answers as missing()
            columns = """id, company, title, location, status, note, url, posted_at, updated_at,
                CASE status WHEN 'questions' THEN (SELECT COUNT(*) FROM json_each(answers)
                    WHERE json_extract(value, '$.required') AND json_extract(value, '$.kind') != 'file' AND COALESCE(json_extract(value, '$.value'), '') IN ('', '[]'))
                ELSE 0 END AS open"""
            order = """open, CASE WHEN status IN ('new', 'questions', 'ready', 'yours') THEN COALESCE(posted_at, found_at)
                       ELSE updated_at END DESC, updated_at DESC"""
        with self.db() as db:
            rows = db.execute(f"SELECT {columns} FROM jobs WHERE status IN ({marks}) ORDER BY {order} LIMIT ?",
                              (*statuses, limit)).fetchall()
        return [dict(r) if brief else self._job(r) for r in rows]

    def counts(self) -> dict[str, int]:
        with self.db() as db:
            return dict(db.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall())

    def next(self, status: str, but_not: list[int] | tuple = ()) -> dict | None:
        """Links you pasted come first, then forms to read once more, then the newest postings."""
        with self.db() as db:
            return self._job(db.execute(
                "SELECT * FROM jobs WHERE status=? AND id NOT IN (SELECT value FROM json_each(?))"
                " ORDER BY source='you' DESC, note!='' OR answers!='[]' DESC, COALESCE(posted_at, found_at) DESC LIMIT 1",
                (status, json.dumps(list(but_not)))).fetchone())

    def move(self, job_id: int, to: str, *, only_from: tuple[str, ...] | None = None,
             as_of: float | None = None, **fields) -> bool:
        """Change status in one atomic step. False when the job was no longer where we thought.

        `as_of` is the `updated_at` of the copy you worked from. It also refuses when anything changed since:
        while the worker fills in a form, you may stop it, correct an answer and approve again."""
        if to not in FROM or "approved_hash" in fields or not set(only_from or ()) <= set(FROM[to]):
            raise ValueError(f"a job can't be moved to {to!r} like this (from {only_from})")
        # An approval ends when the job goes anywhere else, and so does the blame for a failure.
        return self._update(job_id, only_from or FROM[to], as_of,
                            {"site_failed": False, **fields, "status": to, "approved_hash": None})

    def approve(self, job: dict, answers: list[dict], resume_hash: str, note: str = "") -> bool:
        """You approved exactly these answers and this résumé, for this posting. Only the review page calls this."""
        return self._update(job["id"], ("questions", "ready"), job["updated_at"], dict(
            status="approved", answers=answers, resume_hash=resume_hash, note=note,
            approved_hash=plan_hash(answers, resume_hash, job["key"])))

    def claim(self, job: dict, resume_hash: str) -> Permit | None:
        """The gate. Turns an approval that still holds into permission to press Submit once."""
        now = self.get(job["id"])  # the row as it is, not the copy that was handed in
        if not now or now["updated_at"] != job["updated_at"] or not holds(now, resume_hash) \
                or not self._update(job["id"], ("approved",), now["updated_at"], dict(status="submitting")):
            return None
        return Permit(job["id"], _CLAIMED)

    def _update(self, job_id: int, only_from: tuple[str, ...], as_of: float | None, fields: dict) -> bool:
        fields = {k: json.dumps(v) if k in ("answers", "unused") else v for k, v in fields.items()}
        # Never the same time twice, so `updated_at` works as a version number.
        sets = ",".join(f"{name}=?" for name in fields) + ", updated_at=MAX(?, updated_at + 0.00001)"
        where = f"id=? AND status IN ({','.join('?' * len(only_from))})"
        args = [*fields.values(), time.time(), job_id, *only_from]
        if as_of is not None:
            where += " AND updated_at=?"
            args.append(as_of)
        with self.db(write=True) as db:
            return db.execute(f"UPDATE jobs SET {sets} WHERE {where}", args).rowcount == 1

    def count_since(self, column: str, since: float) -> int:
        """How many in the day from `since`. A later time was written while the clock was wrong. What may have been
        sent counts as sent."""
        assert column in ("prepared_at", "submitted_at")
        with self.db() as db:
            return db.execute(f"SELECT COUNT(*) FROM jobs WHERE {column} BETWEEN ?1 AND ?2" + (
                " AND source != 'you'" if column == "prepared_at" else " OR status = 'check' AND updated_at BETWEEN ?1 AND ?2"),
                (since, since + 25 * 3600)).fetchone()[0]  # the day the clocks go back has 25 hours

    def failing_sites(self) -> list[str]:
        """Sites where 4 of the last 5 forms could not be read or sent. `site_failed` tells their failures from a closed
        posting and from what lies with you, such as a missing file or no connection."""
        with self.db() as db:
            return [r[0] for r in db.execute(
                "SELECT ats FROM (SELECT ats, status, ROW_NUMBER() OVER (PARTITION BY ats ORDER BY updated_at DESC) n FROM jobs"
                " WHERE status IN ('questions','ready','yours','submitted','check','failed') AND source != 'past'"
                " AND (status != 'failed' OR site_failed))"
                " WHERE n <= 5 GROUP BY ats HAVING SUM(status IN ('check','failed')) >= 4")]

    def applied_to(self, company: str, except_id: int, statuses: tuple[str, ...] = SENT) -> list[dict]:
        """Other roles at this company that you applied to or approved, or those in `statuses`."""
        with self.db() as db:
            return [dict(r) for r in db.execute(
                "SELECT id, title, status FROM jobs WHERE lower(company)=lower(?) AND id!=?"
                f" AND status IN ({','.join('?' * len(statuses))}) ORDER BY COALESCE(posted_at, found_at) DESC",
                (company, except_id, *statuses))]

    def earlier(self, except_id: int, most: int = 20) -> list[dict]:
        """Long answers you typed for other jobs, newest first, each text once."""
        with self.db() as db:
            rows = db.execute(
                "SELECT jobs.company, json_extract(a.value, '$.label') AS question, json_extract(a.value, '$.value') AS text"
                " FROM jobs, json_each(jobs.answers) AS a WHERE jobs.id != ? AND json_extract(a.value, '$.source') = 'you'"
                " AND json_extract(a.value, '$.kind') IN ('text', 'textarea') AND length(json_extract(a.value, '$.value')) >= ?"
                " ORDER BY jobs.updated_at DESC", (except_id, LONG)).fetchall()
        found: dict[str, dict] = {}
        for r in rows:
            found.setdefault(r["text"], dict(r, companies=set()))["companies"].add(r["company"])
        return list(found.values())[:most]

    def saved(self) -> dict[str, str | list[str]]:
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
