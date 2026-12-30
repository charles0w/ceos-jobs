import json
import os
import sqlite3
import stat
import threading
import time
from datetime import datetime

import pytest

from conftest import force
from applybot import store as storing
from applybot.links import Link
from applybot.store import Permit, Store

# The schema of the first public version. Never edit this copy: it stands for files people already have.
FIRST_SCHEMA = """
CREATE TABLE jobs (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, ats TEXT NOT NULL, board TEXT, job_id TEXT,
  company TEXT NOT NULL, title TEXT NOT NULL, location TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL, apply_url TEXT NOT NULL, source TEXT NOT NULL,
  posted_at REAL, found_at REAL NOT NULL, updated_at REAL NOT NULL, prepared_at REAL, submitted_at REAL,
  status TEXT NOT NULL DEFAULT 'new', note TEXT NOT NULL DEFAULT '',
  answers TEXT NOT NULL DEFAULT '[]', approved_hash TEXT, resume TEXT, resume_hash TEXT);
CREATE INDEX jobs_status ON jobs (status);
CREATE TABLE saved (scope TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def put(store, key="k", **kw):
    link = Link("greenhouse", "acme", "1", "https://x.example", key)
    return store.add(link, **{**dict(company="Acme", title="Intern", url="https://x.example", source="you"), **kw})


def test_file_from_the_first_version_keeps_everything(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(FIRST_SCHEMA)
    old.execute("INSERT INTO jobs (id, key, ats, company, title, url, apply_url, source, found_at, updated_at, status,"
                " answers, approved_hash) VALUES (7,'k','ashby','Acmé','Intern','u','a','you',1,2,'approved','[{\"key\":\"q\"}]','h')")
    old.execute("INSERT INTO saved VALUES ('*|why', '\"because\"')")
    old.execute("INSERT INTO meta VALUES ('feed_at', '5')")
    old.commit()
    old.close()
    for _ in range(2):  # opening it twice changes nothing either
        store = Store(path)
    job = store.get(7)
    assert (job["company"], job["status"], job["answers"], job["approved_hash"]) == ("Acmé", "approved", [{"key": "q"}], "h")
    assert store.saved() == {"*|why": "because"} and store.meta("feed_at") == 5


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps the home folder private instead")
def test_only_you_can_read_the_file(tmp_path):
    before = os.umask(0o022)
    try:
        store = Store(tmp_path / "x.db")
        put(store)
        held = sqlite3.connect(store.path)  # keeps SQLite's side files on disk
        held.execute("SELECT * FROM jobs").fetchall()
        store.set_meta("a", 1)
        modes = {p.name: stat.S_IMODE(p.stat().st_mode) for p in tmp_path.iterdir()}
        held.close()
    finally:
        os.umask(before)
    assert len(modes) == 3 and set(modes.values()) == {0o600}, modes


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps the home folder private instead")
def test_file_is_private_from_the_first_moment(tmp_path, monkeypatch):
    seen = []
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda path, **kw: seen.append(stat.S_IMODE(os.stat(path).st_mode)) or real(path, **kw))
    Store(tmp_path / "x.db")
    assert seen[0] == 0o600


def test_a_job_without_a_name_is_kept_not_lost(store):
    job = store.get(put(store, company=None, title=None, location=None))
    assert job["company"] and job["title"] and job["location"] == ""


def test_a_name_with_characters_no_file_or_terminal_should_get(store):
    job = store.get(put(store, company="Acme\x1b]0;x\x07", title="Intern \ud83d\n2027", location="New\tYork"))
    assert (job["company"], job["title"], job["location"]) == ("Acme ]0;x", "Intern 2027", "New York")


def test_same_job_from_many_threads_is_added_once(store):
    got = []
    threads = [threading.Thread(target=lambda: got.append(put(store))) for _ in range(12)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert len(got) == 12 and len([g for g in got if g]) == 1


def approved(store, answers=(), key="k"):
    job_id = put(store, key)
    store.move(job_id, "ready")
    assert store.approve(store.get(job_id), list(answers), "resume")
    return job_id


def test_only_one_of_many_writers_passes_the_gate(store):
    job, won = store.get(approved(store)), []
    threads = [threading.Thread(target=lambda: won.append(store.claim(job, "resume"))) for _ in range(12)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert len([p for p in won if p]) == 1


def test_the_only_way_to_submitting_is_an_approval_that_holds(store):
    a = [dict(key="q#0", kind="text", options=[], value="yes")]
    first, second = approved(store, a), approved(store, a, "other")
    for to in ("approved", "submitting", "banana"):
        with pytest.raises(ValueError):
            store.move(first, to)
    with pytest.raises(ValueError):
        store.move(first, "ready", approved_hash=store.get(second)["approved_hash"])
    with pytest.raises(TypeError):
        Permit(first, None)
    assert not store.claim(store.get(first), "another resume")
    force(store, first, "approved", approved_hash=store.get(second)["approved_hash"])  # approved for another posting
    assert not store.claim(store.get(first), "resume")
    force(store, second, "approved", answers=[dict(a[0], value="no")])
    assert not store.claim(store.get(second), "resume")


def test_a_permit_works_once(store):
    permit = store.claim(store.get(approved(store)), "resume")
    permit.spend()
    with pytest.raises(RuntimeError):
        permit.spend()


def test_a_change_based_on_an_old_copy_is_refused(store):
    job_id = put(store)
    old = store.get(job_id)
    assert store.move(job_id, "ready", as_of=old["updated_at"], answers=[{"value": "new"}])
    assert not store.move(job_id, "ready", as_of=old["updated_at"], answers=[{"value": "old"}])
    assert store.get(job_id)["answers"] == [{"value": "new"}]


def test_every_change_gets_its_own_time_even_when_the_clock_stands_still_or_goes_back(store, monkeypatch):
    job_id = put(store)
    seen = [store.get(job_id)["updated_at"]]
    for now in (seen[0], seen[0], seen[0] - 3600):
        monkeypatch.setattr(time, "time", lambda now=now: now)
        store.move(job_id, "ready")
        seen.append(store.get(job_id)["updated_at"])
    assert seen == sorted(set(seen))


def test_waits_for_another_program_holding_the_file(store):
    job_id = put(store)
    other = sqlite3.connect(store.path, check_same_thread=False, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    threading.Timer(0.5, lambda: other.execute("COMMIT")).start()
    assert store.get(job_id)["status"] == "new"  # reading does not wait
    assert store.move(job_id, "ready")


def test_the_worker_waits_as_long_as_it_takes(store, monkeypatch, capsys):
    """Giving up would end the program, or lose that an application was sent."""
    from applybot import finder
    monkeypatch.setattr("applybot.store.TRY", 0.05)
    job_id = put(store)
    force(store, job_id, "submitting")
    other = sqlite3.connect(store.path, check_same_thread=False, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    threading.Timer(1, lambda: other.execute("COMMIT")).start()
    assert store.move(job_id, "submitted", submitted_at=1.0)
    assert store.get(job_id)["status"] == "submitted"
    assert capsys.readouterr().out.count("Another program") == 1  # says so, once
    other.execute("BEGIN IMMEDIATE")
    threading.Timer(0.5, lambda: other.execute("COMMIT")).start()
    finder.sweep(store, dict(feed_minutes=1e9, watch_minutes=30, watch={}))


def test_a_web_page_does_not_wait_forever(store, monkeypatch):
    monkeypatch.setattr("applybot.store.TRY", 0.05)
    job_id = put(store)
    other = sqlite3.connect(store.path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    with store.patience(0.2), pytest.raises(sqlite3.OperationalError):
        store.move(job_id, "ready")
    other.execute("COMMIT")
    assert store.move(job_id, "ready")


def test_starting_while_another_program_holds_the_file(store, monkeypatch):
    monkeypatch.setattr("applybot.store.TRY", 0.05)
    other = sqlite3.connect(store.path, check_same_thread=False, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    threading.Timer(0.5, lambda: other.execute("COMMIT")).start()
    assert Store(store.path).counts() == {}


def test_other_trouble_is_not_waited_for(store):
    with pytest.raises(sqlite3.OperationalError), store.db(write=True) as db:
        db.execute("SELECT * FROM nothing")


def test_an_approval_given_while_the_old_one_was_being_filled_in_is_not_used(store):
    """The worker fills in the answers it was handed. If you stop, correct and approve again meanwhile,
    what stands in the browser window is not what you approved."""
    q = dict(key="q#0", kind="text", options=[])
    job_id = approved(store, [dict(q, value="old")])
    handed_out = store.next("approved")
    store.move(job_id, "ready", as_of=handed_out["updated_at"])
    assert store.get(job_id)["approved_hash"] is None
    store.approve(store.get(job_id), [dict(q, value="new")], "resume")
    assert not store.claim(handed_out, "resume")
    for to in ("yours", "failed", "new"):
        assert not store.move(job_id, to, only_from=("approved",), as_of=handed_out["updated_at"])
    corrected = store.next("approved")
    assert corrected["answers"][0]["value"] == "new"
    assert store.claim(corrected, "resume")
    assert store.move(job_id, "submitted")


def test_brief_list_leaves_out_the_answers(store):
    store.move(put(store), "ready", answers=[{"a": 1}])
    assert store.list("ready")[0]["answers"] == [{"a": 1}]
    assert "answers" not in store.list("ready", brief=True)[0]


def test_counts(store):
    for i in range(3):
        put(store, f"k{i}")
    store.move(1, "ready")
    assert store.counts() == {"new": 2, "ready": 1}


def test_remembered_answers_can_be_forgotten(store):
    store.save_answer("*|q", ["a", "b"])
    store.save_answer("acme|q", "x")
    store.forget("*|q", "nothing|here")
    assert store.saved() == {"acme|q": "x"}


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot change the time zone of one program")
@pytest.mark.parametrize("day, hours", [((2027, 3, 14), 23), ((2027, 11, 7), 25), ((2027, 6, 1), 24)])
def test_daily_limits_reset_at_your_midnight_also_when_clocks_change(store, monkeypatch, day, hours):
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    try:
        start = datetime(*day).timestamp()

        def at(moment):
            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return datetime.fromtimestamp(moment)
            monkeypatch.setattr(storing, "datetime", Clock)
            return storing.midnight()
        for n, moment in enumerate((start - 1, start, start + hours * 3600 - 1, start + hours * 3600)):
            store.move(put(store, f"k{n}"), "submitted", submitted_at=moment)
        assert at(start + hours * 3600 - 1) == start and at(start - 1) < start
        assert at(start + hours * 3600) == start + hours * 3600
        assert store.count_since("submitted_at", start) == 3
        assert store.count_since("submitted_at", start + hours * 3600) == 1
    finally:
        monkeypatch.undo()
        time.tzset()


def test_answers_survive_any_text(store):
    text = "Zoë 😀 \u202e \x00 '; DROP TABLE jobs; --\n" + "x" * 200_000
    job_id = put(store, company=text[:40], title="Стажёр")
    store.move(job_id, "ready", answers=[{"value": text}])
    assert store.get(job_id)["answers"][0]["value"] == text
    assert json.dumps(store.get(job_id)["title"])
