"""What happens to a program that runs for months: no wifi, a busy site, a full disk, a second copy."""
import os
import signal
import sqlite3
import subprocess
import time

import pytest

from conftest import instead_of_sleeping
from applybot import cli, worker as working
from applybot.plan import MAYBE_SENT, read_again_if_changed
from applybot.store import STEPS, NewerFile, Store, file_hash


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
    worker.later = {i: (tries, 0) for i, (tries, _) in worker.later.items()}
    assert [worker.step() for _ in range(2)] == ["submitted", "questions"] and len(site.received) == 1


def test_a_site_that_never_answers_is_given_up_on(worker, store, add):
    job_id = add("greenhouse.html", "greenhouse")
    store.move(job_id, "new", apply_url="http://127.0.0.1:9/")
    assert worker.step() == "later"
    worker.later[job_id] = (working.TRIES, 0)
    assert worker.step() == "failed" and "could not be reached" in store.get(job_id)["note"]


def test_a_laptop_that_slept_for_days_keeps_the_approval(worker, store, add, monkeypatch):
    job_id = add("greenhouse.html", "greenhouse")
    worker.step()
    approve(store, job_id)
    goto, now = working.Worker._open, time.time()
    monkeypatch.setattr(working.Worker, "_open", staticmethod(
        lambda page, job: goto(page, dict(job, apply_url="http://127.0.0.1:9/"))))
    assert worker.step() == "later"
    monkeypatch.setattr(working.time, "time", lambda: now + 3 * 86400)  # opened on Monday, before the wifi is back
    assert worker.step() == "later" and store.get(job_id)["status"] == "approved"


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


def run_until(worker, monkeypatch, steps):
    """The loop of `run`, with the results of its steps given, until Ctrl+C. Returns how long it waited after each."""
    waits, told, steps = [], [], iter(steps)

    def step():
        for result in steps:
            if isinstance(result, Exception):
                raise result
            return result
        raise KeyboardInterrupt

    def sleep(seconds):
        waits.append(seconds)
        told.append(worker.notes())
    with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
        m.setattr(worker, "step", step)
        instead_of_sleeping(m, sleep)
        cli.keep_working(worker)
    return waits, told


def test_trouble_never_ends_the_program(worker, monkeypatch):
    full = sqlite3.OperationalError("database or disk is full")
    waits, told = run_until(worker, monkeypatch, [full] * 7 + ["ready", None, AssertionError(), full])
    assert waits == [30, 60, 120, 240, 480, 600, 600, 2, 30, 60]
    assert all("Trouble since " in t[0] and "disk is full" in t[0] for t in told[:7]) and told[7] == []
    assert "AssertionError" in told[8][0]


def test_trouble_says_which_day_it_started(worker):
    worker.trouble = time.mktime((2026, 3, 1, 3, 12, 0, 0, 0, -1)), "No space."
    assert "Trouble since March 01, 03:12: No space." in worker.notes()[0]


def test_a_resume_that_cannot_be_read_holds_up_only_its_own_job(worker, store, add, cfg, site):
    job_id = add("greenhouse.html?1", "greenhouse")
    worker.step()
    approve(store, job_id)
    other = add("greenhouse.html?2", "greenhouse")
    (cfg.home / "resume.pdf").unlink()
    (cfg.home / "resume.pdf").mkdir()  # there, but reading it fails, on every system and for every account
    assert worker.step() == "new" and site.received == []
    (cfg.home / "other.pdf").write_bytes(b"%PDF-1.4 other")
    cfg.profile["resumes"] = [dict(path="resume.pdf", match="nothing"), dict(path="other.pdf")]
    assert {worker.step(), worker.step()} == {"questions"}
    assert (store.get(other)["status"], store.get(job_id)["status"]) == ("questions", "questions")


def test_the_list_says_how_many_forms_wait_for_the_connection(worker, store, add):
    first, second = add("greenhouse.html?1", "greenhouse"), add("greenhouse.html?2", "greenhouse")
    for job_id in (first, second):
        store.move(job_id, "new", apply_url="http://127.0.0.1:9/")
    assert worker.notes() == []
    worker.step(), worker.step()
    assert worker.notes()[0].startswith("2 forms could not be reached")
    store.move(first, "skipped")
    assert worker.notes()[0].startswith("1 form could not be reached")


def test_the_list_says_how_many_windows_are_open(worker, store, add):
    jobs = []
    for n in range(3):
        jobs.append(add(f"greenhouse.html?{n}", "lever"))
        worker.step()
        approve(store, jobs[n])
        assert worker.step() == "yours"
    assert worker.notes()[0].startswith("3 browser windows with a filled-in form are open")
    store.move(jobs[0], "submitted")
    worker.step()
    assert worker.notes()[0].startswith("2 browser windows")
    page = worker.open_pages[jobs[1]]
    page.context.new_cdp_session(page).send("Page.close")  # as when you close it yourself
    for _ in range(50):
        worker.step()
        if worker.notes()[0].startswith("1 "):
            break
        time.sleep(0.1)
    assert worker.notes()[0].startswith("1 browser window with a filled-in form is open")


@pytest.mark.skipif(os.name == "nt", reason="sends a Unix signal")
def test_the_helper_program_of_the_browser_can_die(worker, store, add, monkeypatch):
    _, second = add("greenhouse.html?1", "greenhouse"), add("greenhouse.html?2", "greenhouse")
    assert worker.step() == "questions"
    ours = subprocess.run(["pgrep", "-P", str(os.getpid())], capture_output=True, text=True).stdout.split()
    [os.kill(int(pid), signal.SIGKILL) for pid in ours]
    step, results = worker.step, []
    monkeypatch.setattr(worker, "step", lambda: results.append(step()) or results[-1])

    def sleep(seconds):
        if seconds == 2:
            raise KeyboardInterrupt
    instead_of_sleeping(monkeypatch, sleep)
    with pytest.raises(KeyboardInterrupt):
        cli.keep_working(worker)
    assert results == ["questions", None] and store.get(second)["status"] == "questions"


def test_old_pictures_are_deleted(cfg, store, add):
    shots = cfg.home / "screenshots"
    shots.mkdir()
    done, skipped, waiting, fresh = (add(f"x?{n}", "greenhouse") for n in range(4))
    for job_id, status in ((done, "submitted"), (skipped, "skipped"), (waiting, "ready"), (fresh, "submitted")):
        store.move(job_id, status)
        for name in ("preview", "after"):
            (shots / f"{job_id}-{name}.png").write_bytes(b"x")
            if job_id != fresh:
                os.utime(shots / f"{job_id}-{name}.png", (0, 0))
    (shots / "mine-preview.png").write_bytes(b"x")
    working.Worker(cfg, store)
    assert {p.name for p in shots.iterdir()} == {f"{j}-after.png" for j in (done, skipped, waiting, fresh)} \
        | {f"{waiting}-preview.png", f"{fresh}-preview.png", "mine-preview.png"}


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


def test_a_program_that_never_stops_still_makes_copies(store, cfg, monkeypatch):
    store.back_up_daily()
    os.utime(store.copies()[0], (0, 0))
    monkeypatch.setattr(cli.finder, "sweep", lambda *_, **__: 0)
    cli.look_once(store, cfg.settings)
    assert len(store.copies()) == 2


def test_going_back_to_a_copy_sends_nothing_a_second_time(worker, store, add, site):
    job_id = add("greenhouse.html", "greenhouse")
    worker.step()
    approve(store, job_id)
    store.back_up_daily()
    assert worker.step() == "submitted"
    os.replace(store.copies()[0], store.path)  # its side files are gone, as no program has it open
    worker.store = Store(store.path)
    job = worker.store.get(job_id)
    assert (job["status"], job["approved_hash"], job["note"]) == ("ready", None, MAYBE_SENT)
    assert worker.step() is None and len(site.received) == 1


def test_a_changed_profile_reaches_every_job_when_it_was_interrupted(cfg, store, add, monkeypatch):
    jobs = [add(f"x?{n}", "greenhouse") for n in range(2)]
    for job_id in jobs:
        store.move(job_id, "ready")
        store.approve(store.get(job_id), [], "resume")
    read_again_if_changed(cfg, store)
    cfg.profile["identity"]["first_name"] = "Samuel"
    move, left = store.move, [1]

    def killed(*args, **fields):
        if not left:
            raise SystemExit
        return left.pop() and move(*args, **fields)
    with monkeypatch.context() as m, pytest.raises(SystemExit):
        m.setattr(store, "move", killed)
        read_again_if_changed(cfg, store)
    read_again_if_changed(cfg, store)
    assert [store.get(job_id)["status"] for job_id in jobs] == ["new", "new"]


def test_an_update_reads_waiting_forms_again_but_not_approved_ones(worker, cfg, store, add):
    waiting, approved = add("greenhouse.html?1", "greenhouse"), add("greenhouse.html?2", "greenhouse")
    worker.step(), worker.step()
    approve(store, approved)
    assert read_again_if_changed(cfg, store) == 0
    store.set_meta("filled_with", [store.meta("filled_with")[0], "an older applybot"])
    assert read_again_if_changed(cfg, store) == 1
    assert (store.get(waiting)["status"], store.get(approved)["status"]) == ("new", "approved")
