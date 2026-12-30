"""What happens to a program that runs for months: no wifi, a busy site, a full disk, a second copy."""
import os
import sqlite3

import pytest

from applybot import cli, worker as working
from applybot.plan import read_again_if_changed
from applybot.store import STEPS, NewerFile, Store, file_hash
from applybot.worker import Worker


@pytest.fixture
def worker(cfg, store):
    with Worker(cfg, store, headless=True) as w:
        yield w


def approve(store, job_id):
    job = store.get(job_id)
    answers = [dict(a, value=a["value"] or ("No" if a["required"] else None)) for a in job["answers"]]
    assert store.approve(job, answers, file_hash(job["resume"]))


def test_no_connection_costs_no_job_and_no_approval(worker, store, add, site, monkeypatch):
    sent = add("greenhouse.html?1", "greenhouse")
    worker.step()
    approve(store, sent)
    waiting = add("greenhouse.html?2", "greenhouse")
    goto = working.Worker._open
    monkeypatch.setattr(working.Worker, "_open", staticmethod(
        lambda page, job: goto(page, dict(job, apply_url="http://127.0.0.1:9/"))))
    assert [worker.step() for _ in range(3)] == ["later", "later", None]  # each once, then it rests
    assert (store.get(sent)["status"], store.get(waiting)["status"]) == ("approved", "new")
    monkeypatch.setattr(working.Worker, "_open", staticmethod(goto))
    worker.later = {i: (since, 0) for i, (since, _) in worker.later.items()}
    assert [worker.step() for _ in range(2)] == ["submitted", "questions"] and len(site.received) == 1


def test_a_site_that_never_answers_is_given_up_on(worker, store, add):
    job_id = add("greenhouse.html", "greenhouse")
    store.move(job_id, "new", apply_url="http://127.0.0.1:9/")
    assert worker.step() == "later"
    worker.later[job_id] = (0, 0)
    assert worker.step() == "failed" and "could not be reached" in store.get(job_id)["note"]


def test_a_result_that_could_not_be_written_down_is_asked_about(worker, store, add, site, monkeypatch):
    job_id = add("greenhouse.html", "greenhouse")
    worker.step()
    approve(store, job_id)
    move = store.move

    def full(i, to, **fields):
        if to in ("submitted", "check"):
            raise sqlite3.OperationalError("database or disk is full")
        return move(i, to, **fields)
    monkeypatch.setattr(store, "move", full)
    with pytest.raises(sqlite3.OperationalError):
        worker.step()
    monkeypatch.undo()
    assert worker.step() is None and store.get(job_id)["status"] == "check" and len(site.received) == 1


def test_only_one_copy_runs_on_a_folder(cfg):
    held = cli.only_copy(cfg)
    with pytest.raises(cli.Stop, match="already running"):
        cli.only_copy(cfg)
    held.close()
    cli.only_copy(cfg).close()


# -- the file, over the years ---------------------------------------------------------------

def test_a_file_from_the_first_version_gets_the_new_columns(tmp_path):
    path = tmp_path / "x.db"
    with sqlite3.connect(path) as db:
        db.executescript(STEPS[0].replace("CREATE TABLE IF NOT EXISTS boards", "CREATE TABLE IF NOT EXISTS other"))
        db.execute("INSERT INTO jobs (key, ats, company, title, url, apply_url, source, found_at, updated_at, status)"
                   " VALUES ('k', 'other', 'Acme', 'Intern', 'u', 'u', 'you', 1, 1, 'submitted')")
    store = Store(path)
    assert store.by_key("k")["posting"] == "" and store.by_key("k")["status"] == "submitted"
    assert [p.name for p in store.copies()] == ["x.db.1"]  # as it was before the change
    assert Store(store.copies()[0]).by_key("k")["company"] == "Acme"
    Store(path)
    assert len(store.copies()) == 1


def test_a_file_from_a_newer_version_is_left_alone(tmp_path):
    path = tmp_path / "x.db"
    Store(path)
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=99")
    with pytest.raises(NewerFile, match="newer applybot"):
        Store(path)


def test_three_daily_copies_are_kept(store):
    for n in range(5):
        store.set_meta("day", n)
        store.back_up_daily()
        store.back_up_daily()  # once a day is enough
        for copy in store.copies():
            os.utime(copy, (0, 0))
    assert [Store(p).meta("day") for p in store.copies()] == [4, 3, 2]
    if os.name != "nt":
        assert {p.stat().st_mode & 0o777 for p in store.copies()} == {0o600}


def test_an_update_reads_waiting_forms_again_but_not_approved_ones(worker, cfg, store, add):
    waiting, approved = add("greenhouse.html?1", "greenhouse"), add("greenhouse.html?2", "greenhouse")
    worker.step(), worker.step()
    approve(store, approved)
    assert read_again_if_changed(cfg, store) == 0
    store.set_meta("filled_with", [store.meta("filled_with")[0], "an older applybot"])
    assert read_again_if_changed(cfg, store) == 1
    assert (store.get(waiting)["status"], store.get(approved)["status"]) == ("new", "approved")
