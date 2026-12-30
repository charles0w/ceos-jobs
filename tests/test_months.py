"""What happens to a program that runs for months: no wifi, a busy site, a full disk, a second copy."""
import os
import re
import signal
import sqlite3
import subprocess
import time
from types import SimpleNamespace

import pytest

from conftest import instead_of_sleeping, visitor
from applybot import cli, worker as working
from applybot.config import ConfigError
from applybot.form import FormError
from applybot.links import Link
from applybot.plan import read_again_if_changed
from applybot.store import MAYBE_SENT, STEPS, NewerFile, Store, file_hash, midnight
from applybot.web import create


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
    worker.later[job_id] = (working.GIVE_UP, 0)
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


@pytest.mark.parametrize("err, site_failed", [
    (FormError("the site did not take My résumé.pdf"), True), (RuntimeError("no such element"), True),
    (working.Closed("this posting is closed"), False), (ConfigError("no résumé in profile.yaml fits this job"), False),
    (FileNotFoundError(2, "No such file", "resume.pdf"), False)])
def test_only_what_the_site_did_counts_as_a_broken_site(worker, store, add, monkeypatch, err, site_failed):
    def fails(page, job):
        raise err
    monkeypatch.setattr(working.Worker, "_open", staticmethod(fails))
    for n in range(4):
        add(f"greenhouse.html?{n}", "greenhouse")
        assert worker.step() == "failed"
    assert store.failing_sites() == (["greenhouse"] if site_failed else [])


@pytest.fixture
def clock(monkeypatch):
    """The worker's clock, with `ahead` seconds that nobody noticed passing."""
    clock = SimpleNamespace(ahead=0)
    monkeypatch.setattr(working, "time", SimpleNamespace(**{**vars(time), "time": lambda: time.time() + clock.ahead}))
    return clock


def test_a_weekend_asleep_is_not_a_weekend_of_trying(worker, store, add, monkeypatch, clock):
    job_id = add("greenhouse.html", "greenhouse")
    worker.step()
    approve(store, job_id)
    goto = working.Worker._open
    monkeypatch.setattr(working.Worker, "_open", staticmethod(lambda page, job: goto(page, dict(job, apply_url="http://127.0.0.1:9/"))))
    assert worker.step() == "later"
    clock.ahead = 3 * 86400  # and the wifi is not back yet
    assert worker.step() == "later" and store.get(job_id)["status"] == "approved"


@pytest.fixture
def found(store, site):
    """Queue a job as the search does, posted `days` ago."""
    def _found(page, days=0):
        url = f"{site.base}/{page}"
        return store.add(Link("greenhouse", "acme", "1", url, url), company="Acme", title="Intern", url=url, source="feed",
                         posted_at=time.time() - days * 86400)
    return _found


def test_a_busy_site_is_not_asked_for_every_job_in_the_queue(worker, found, site, monkeypatch, clock):
    asked = []

    def busy(self):
        asked.append(self.path)
        self.send_response(429)
        self.end_headers()
    for n in range(10):
        found(f"greenhouse.html?{n}")
    with monkeypatch.context() as m:
        m.setattr(site.RequestHandlerClass, "do_GET", busy)
        assert [worker.step() for _ in range(5)] == ["later"] * 3 + [None] * 2 and len(asked) == 3
        clock.ahead += 61
        assert [worker.step() for _ in range(2)] == ["later", None] and len(asked) == 4  # one try a minute
    clock.ahead += 61
    assert [worker.step() for _ in range(2)] == ["questions"] * 2  # and at full speed once it works again


def test_forms_read_again_do_not_use_up_the_day(worker, cfg, store, found):
    cfg.settings["max_prepared_per_day"] = 2
    found("greenhouse.html?1", 5), found("greenhouse.html?2", 4)
    assert [worker.step() for _ in range(3)] == ["questions", "questions", None]
    with store.db() as db:
        db.execute("UPDATE jobs SET prepared_at = prepared_at - 86400")  # that was yesterday
    read_again_if_changed(cfg, store)
    cfg.profile["education"]["gpa"] = 3.1
    assert read_again_if_changed(cfg, store) == 2
    fresh = found("greenhouse.html?3")
    assert [worker.step() for _ in range(3)] == ["questions"] * 3 and store.get(fresh)["status"] == "questions"


def test_new_postings_do_not_wait_for_the_backlog(worker, cfg, store, found):
    cfg.settings["max_prepared_per_day"] = 5
    for n in range(4):
        found(f"greenhouse.html?old{n}", 30 + n)
    assert [worker.step() for _ in range(4)] == ["questions"] * 3 + [None]
    client = visitor(create(cfg, store), store, base := f"http://localhost:{cfg.settings['port']}")
    assert "New postings are still read today" in client.get("/", base_url=base).get_data(as_text=True)
    for n in range(3):
        found(f"greenhouse.html?new{n}", 1)
    assert [worker.step() for _ in range(3)] == ["questions"] * 2 + [None]
    assert "The rest are read after midnight" in client.get("/", base_url=base).get_data(as_text=True)
    assert len(store.list("new")) == 2  # one of each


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
    app, base = create(worker.cfg, store), f"http://localhost:{worker.cfg.settings['port']}"
    page = visitor(app, store, base).get(f"/job/{jobs[0]}", base_url=base).get_data(as_text=True)
    assert all(f">{name}</button>" in page for name in re.findall('"(.+?)"', worker.notes()[0]))  # it names real buttons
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


def test_going_back_to_a_copy_sends_nothing_again(worker, store, add, site):
    job_id = add("greenhouse.html", "greenhouse")
    worker.step()
    approve(store, job_id)
    store.back_up_daily()  # as `run` does before it sends what waits
    assert worker.step() == "submitted"
    for end in ("", "-wal", "-shm"):  # as the README says
        if (file := store.path.with_name(store.path.name + end)).exists():
            file.rename(store.path.with_name("away" + end))
    store.copies()[0].rename(store.path)
    assert worker.step() is None and len(site.received) == 1
    assert store.get(job_id)["status"] == "ready" and store.get(job_id)["note"] == MAYBE_SENT


def test_a_damaged_file_never_replaces_a_good_copy(store, add):
    for n in range(300):
        add(f"x?{n}", "greenhouse")
    store.back_up()
    with store.db() as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    with open(store.path, "r+b") as file:
        file.seek(6 * 4096)
        file.write(b"\xff" * 4096)
    for _ in range(3):
        with pytest.raises(sqlite3.DatabaseError, match="malformed"):
            store.back_up()
    assert len(store.copies()) == 1 and Store(store.copies()[0]).counts() == {"new": 300}


def test_the_day_gets_its_copy_while_applybot_keeps_running(cfg, store, monkeypatch):
    store.back_up_daily()
    os.utime(store.copies()[0], (0, 0))
    monkeypatch.setattr(cli, "look_once", lambda *_: None)

    def keep_working(_):
        until = time.monotonic() + 20
        while len(store.copies()) < 2 and time.monotonic() < until:
            time.sleep(0.05)
        raise KeyboardInterrupt
    monkeypatch.setattr(cli, "keep_working", keep_working)
    monkeypatch.setenv("APPLYBOT_HEADLESS", "1")
    cfg.settings.update(port=0, feed_url="", watch_feed_boards=False)  # the search goes on after the test
    with pytest.raises(KeyboardInterrupt):
        cli._run(cfg, store)
    assert len(store.copies()) == 2


def test_a_clock_that_was_wrong_for_a_while(store, add):
    store.back_up()
    os.utime(store.copies()[0], (time.time() + 9e7,) * 2)
    store.back_up_daily()
    assert len(store.copies()) == 2
    later = add("x", "greenhouse")
    store.move(later, "submitted", submitted_at=time.time() + 9e7)
    assert store.count_since("submitted_at", midnight()) == 0  # or the daily limit would be reached every day until then


def test_an_update_from_the_first_version_notices_a_changed_profile(worker, cfg, store, add):
    add("greenhouse.html", "greenhouse")
    worker.step()
    read_again_if_changed(cfg, store)
    with store.db() as db:  # it only kept the first of the two, under another name
        db.execute("UPDATE meta SET name='filled_from', value=json_extract(value, '$[0]') WHERE name='filled_with'")
        db.execute("UPDATE meta SET value=json_quote(value) WHERE name='filled_from'")
    assert read_again_if_changed(cfg, store) == 1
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
