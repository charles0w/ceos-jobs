"""The log is made to be shown to others, so what matters most is what is not in it."""
import errno
import os
import re
import sqlite3
import urllib.error

import pytest
import yaml
from test_real_forms import BUTTON, HEAD, NAME, RESUME, field

from conftest import instead_of_sleeping
from applybot import cli, config, finder, form, log
from applybot.links import Link
from applybot.store import Store, file_hash
from applybot.web import create
from applybot.worker import Worker

SECRET = dict(  # zqx is in everything that belongs to the person or the employer
    identity=dict(first_name="Zqxsam", last_name="Zqxlee", email="zqx@example.com", phone="+1 415 555 7391", linkedin="linkedin.com/in/zqx",
                  city="Zqxville", state="Zqxstate", street="7 Zqx Street", country="Zqxland", website="https://zqx.example"),
    education=dict(school="Zqx University", degree=["Zqx Degree"], major=["Zqx Studies"], gpa="3.7391", graduation="May 2028"),
    past_employers=["Zqx Capital"], how_heard=["Zqx Friend"], resumes=["Zqx resume.pdf"])
NEVER = re.compile(r"zqx|555\D?7391|3\.7391", re.I)


@pytest.fixture
def lines(cfg):
    log.start(cfg.home)
    yield lambda: (cfg.home / "applybot.log").read_text(encoding="utf-8")
    log.stop()


@pytest.fixture
def secret(tmp_path, monkeypatch):
    """A person and a private folder where every word can be recognized."""
    home = tmp_path / "Zqx home"
    monkeypatch.setenv("APPLYBOT_HOME", str(home))
    config.init()
    (home / "Zqx resume.pdf").write_bytes(b"%PDF-1.4 zqx")
    (home / "profile.yaml").write_text(yaml.safe_dump(SECRET), encoding="utf-8")
    (home / "answers.yaml").write_text("- match: zqx why\n  answer: Zqx reasons\n", encoding="utf-8")
    cfg = config.load()
    cfg.settings.update(browser_channel="", browser_path=os.environ.get("APPLYBOT_TEST_BROWSER", ""),
                        watch=dict(greenhouse=["zqxboard"], ashby=[], lever=[]))
    return cfg


def test_nothing_about_you_or_the_employer_is_ever_in_the_log(secret, site, monkeypatch, capsys):
    cfg, store = secret, Store(secret.home / "applybot.db")
    log.start(cfg.home)
    page = (NAME + RESUME + field("Zqx email*", '<input id="email" type="email">').replace("Zqx email", "Email")
            + field("Zqx why us?*", '<input id="why">') + BUTTON)
    count = iter(range(99))

    def job(html, path="page"):
        n = next(count)
        site.pages[f"zqx{n}"] = HEAD + html
        url = f"{site.base}/zqx{n}" if path == "page" else path
        return store.add(Link("greenhouse", "zqxboard", str(n), url, url), company="Zqx Corp", title="Zqx Intern", url=url,
                         source="you", location="Zqxville")

    def approve(job_id):
        ready = store.get(job_id)
        for a in ready["answers"]:
            a["value"] = a["value"] or "Zqx answer"
        assert store.approve(ready, ready["answers"], file_hash(ready["resume"]))

    def fails(*_, **__):
        raise RuntimeError("Zqx message")

    seen = []
    with Worker(cfg, store, headless=True) as worker:
        def step(patch=None, name="", to=fails):
            with monkeypatch.context() as m:
                if patch:
                    m.setattr(patch, name, to)
                seen.append(worker.step())

        # Reading a form.
        job("<p>The job you are looking for is no longer open.</p>"), step()
        job("<p>Zqx</p>", "http://127.0.0.1:9/zqx"), step()
        job(page), step(form, "read")
        job(page), step(form, "fill", lambda p, *_: p.locator("#nothing").fill("zqx@example.com", timeout=50))
        assert seen == ["failed", "later", "failed", "failed"]

        # Sending one.
        def ready():
            job_id = job(page)
            assert worker.step() in ("questions", "ready"), store.get(job_id)["note"]
            approve(job_id)
            return job_id
        del seen[:]
        ready(), step(form, "fill", lambda p, *_: p.locator("#nothing").fill("zqx@example.com", timeout=50))
        ready(), step(form, "press_submit")
        ready(), step(form, "fill", lambda *_: ["Zqx label did not keep Zqx answer"])
        ready(), step(form, "submit_button", lambda _: (_ for _ in ()).throw(form.FormError("the site already flags an answer: Zqx")))
        job_id = ready()
        os.replace(cfg.home / "Zqx resume.pdf", cfg.home / "Zqx away.pdf"), step()
        assert store.get(job_id)["status"] == "new"
        step()
        os.replace(cfg.home / "Zqx away.pdf", cfg.home / "Zqx resume.pdf")
        ready(), step()
        assert seen == ["failed", "check", "yours", "yours", "new", "failed", "submitted"]

        # Trouble that is nobody's job: what the loop itself writes down.
        full = sqlite3.OperationalError("zqx: database or disk is full")
        with monkeypatch.context() as m:
            m.setattr(worker, "step", lambda: (_ for _ in ()).throw(full))
            instead_of_sleeping(m, lambda _: (_ for _ in ()).throw(KeyboardInterrupt))
            with pytest.raises(KeyboardInterrupt):
                cli.keep_working(worker)

    # Looking for jobs.
    for err in (urllib.error.HTTPError("https://zqx.example", 429, "Zqx", {}, None), urllib.error.URLError("zqx"), KeyError("zqx"),
                PermissionError(errno.EACCES, "Zqx", "/home/zqx")):
        def trouble(*_, err=err, **__):
            raise err
        for name in ("fetch", "read_board", "queue"):
            with monkeypatch.context() as m, store.db() as db:
                m.setattr(finder, "fetch", lambda *_: ([], None))
                m.setattr(finder, "read_board", lambda *_: ([], None))
                m.setattr(finder, name, trouble)
                db.execute("DELETE FROM meta WHERE name LIKE 'pause%' OR name LIKE 'feed%'")
                db.execute("UPDATE boards SET next_at=0")
                cli.look_once(store, cfg.settings)
                if name == "queue":
                    finder._queue_all(store, [dict(company="Zqx Corp", title="Zqx Intern", url="https://zqx.example")], cli.search_trouble)
    monkeypatch.setattr(finder, "sweep", fails)
    cli.look_once(store, cfg.settings)

    # The review page.
    app = create(cfg, store)
    for name, err in (("get", RuntimeError("Zqx")), ("get", sqlite3.OperationalError("zqx"))):
        monkeypatch.setattr(store, name, lambda *_, err=err: (_ for _ in ()).throw(err))
        client = app.test_client()
        base = f"http://127.0.0.1:{cfg.settings['port']}"
        client.get(f"/?key={store.meta('page_token')}", base_url=base)
        assert client.get("/job/1", base_url=base).status_code == 500
    log.stop()

    text = (cfg.home / "applybot.log").read_text(encoding="utf-8")
    assert not (found := [x for x in text.splitlines() if NEVER.search(x)]), found
    assert store.meta("page_token") not in text and "Traceback" not in text and str(cfg.home.parent) not in text
    # And it does say what someone needs who has to find the mistake.
    for kind in ("greenhouse", "FormError", "RuntimeError", "TimeoutError", "OperationalError", "HTTPError 429", "KeyError",
                 "PermissionError 13", "worker.py:", "review page", "search"):
        assert kind in text, (kind, text)
    assert NEVER.search(capsys.readouterr().out)  # the terminal is yours, and does say it


def test_one_line_for_each_step(cfg, store, add, lines):
    with Worker(cfg, store, headless=True) as worker:
        job_id = add("greenhouse.html", "greenhouse")
        worker.step()
        assert worker.step() is None
    line, = lines().splitlines()
    assert re.fullmatch(rf"\d{{4}}-\d\d-\d\d \d\d:\d\d:\d\d job {job_id} greenhouse prepare: questions, \d+\.\d s", line)


def test_the_log_is_private_and_stays_small(cfg, monkeypatch):
    monkeypatch.setattr(log, "SIZE", 2000)
    log.start(cfg.home)
    for n in range(200):
        log.say(f"line {n}")
    log.stop()
    files = sorted(cfg.home.glob("applybot.log*"))
    assert [f.name for f in files] == ["applybot.log", "applybot.log.1", "applybot.log.2"]
    assert all(f.stat().st_size <= 2000 for f in files) and "line 199" in files[0].read_text(encoding="utf-8")
    if os.name != "nt":
        assert {f.stat().st_mode & 0o777 for f in files} == {0o600}


def test_a_full_disk_does_not_stop_the_work(cfg, capsys, lines, monkeypatch):
    monkeypatch.setattr(log.File, "shouldRollover", lambda *_: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left")))
    log.say("x")
    assert capsys.readouterr().err == ""


def test_endless_recursion_is_still_one_short_line(lines):
    def again():
        again()
    try:
        again()
    except RecursionError as err:
        log.trouble("step", err)
    assert "RecursionError" in lines() and len(lines()) < 2000
