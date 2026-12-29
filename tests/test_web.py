"""The review page: what other websites can do to it, and that you only ever approve what it showed you."""
import re
import socket
import sqlite3
import threading
from html.parser import HTMLParser

import pytest
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from applybot import finder
from applybot.links import Link
from applybot.store import file_hash, plan_hash
from applybot.web import create, limit

EVIL = "\"'><script>alert(1)</script><img src=x onerror=alert(1)>{{7*7}}"
STATUSES = ["new", "questions", "ready", "approved", "submitting", "submitted", "yours", "check", "failed", "skipped"]


def q(label, kind="text", value=None, options=(), required=True, n=0, source="profile"):
    return dict(key=f"{label.lower()}#{n}", label=label, kind=kind, required=required, options=list(options),
                value=value, source=source if value else "blank")


ANSWERS = [q("First name", value="Sam"), q("Why us", "textarea"),
           q("Sponsorship", "select", "No", ["Yes", "No"]), q("Languages", "checkboxes", ["C"], ["C", "Go"], False),
           q("I agree", "checkbox", required=False), q("Resume", "file", "résumé")]


@pytest.fixture
def put(cfg, store):
    count = iter(range(1, 999))

    def _put(status="ready", answers=None, company="Acme", title="Intern", url="https://x.example/1", ats="greenhouse", **kw):
        n = next(count)
        job_id = store.add(Link(ats, "acme", str(n), url, f"k{n}"), company=company, title=title, url=url, source="you")
        resume = cfg.home / "resume.pdf"
        store.move(job_id, status, **{**dict(answers=ANSWERS if answers is None else answers, resume=str(resume),
                                             resume_hash=file_hash(resume)), **kw})
        return job_id
    return _put


class Form(HTMLParser):
    """The first form that posts to `action`, as the fields a browser would send."""
    def __init__(self, html, action):
        super().__init__()
        self.action, self.on, self.data, self.buttons, self.area, self.select = action, False, {}, [], None, None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.on = a.get("action", "").endswith(self.action)
        if not self.on:
            return
        name = a.get("name")
        if tag == "button" and name:
            self.buttons.append(a["value"])
        elif tag == "textarea":
            self.area, self.data[name] = name, ""
        elif tag == "select":
            self.select, self.data[name] = name, ""
        elif tag == "option" and "selected" in a:
            self.data[self.select] = a["value"]
        elif tag == "input" and name:
            if a["type"] != "checkbox":
                self.data[name] = a.get("value") or ""
            elif "checked" in a:
                self.data.setdefault(name, []).append(a["value"])

    def handle_endtag(self, tag):
        if tag == "textarea":
            self.area = None

    def handle_data(self, text):
        if self.on and self.area:  # browsers drop the first line break
            self.data[self.area] += text if self.data[self.area] else text.removeprefix("\n")


@pytest.fixture
def web(cfg, store):
    app = create(cfg, store)

    class Web:
        base = f"http://localhost:{cfg.settings['port']}"
        client = app.test_client()

        def get(self, path="/", **kw):
            return self.client.get(path, **{"base_url": self.base, **kw})

        def text(self, path="/"):
            return self.get(path).get_data(as_text=True)

        def form(self, job_id, action="save"):
            return Form(self.text(f"/job/{job_id}"), action)

        def post(self, job_id, data, do, action="save"):
            return self.client.post(f"/job/{job_id}/{action}", data={**data, "do": do}, base_url=self.base)
    return Web()


# -- other websites ----------------------------------------------------------

def test_pages_cannot_be_framed_cached_or_run_foreign_scripts(cfg, web, put):
    job_id = put()
    (cfg.home / "screenshots").mkdir()
    (cfg.home / "screenshots" / f"{job_id}-preview.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    for path in ("/", f"/job/{job_id}", f"/shot/{job_id}/preview", "/nothing-here"):
        h = web.get(path).headers
        assert h["Cache-Control"] == "no-store", path
        assert h["X-Frame-Options"] == "DENY" and h["X-Content-Type-Options"] == "nosniff"
        assert h["Cross-Origin-Resource-Policy"] == "same-origin"  # other sites cannot embed your screenshots
        policy = h["Content-Security-Policy"]
        assert "frame-ancestors 'none'" in policy and "default-src 'none'" in policy and "unsafe" not in policy
        assert "Set-Cookie" not in h


def test_script_nonce_is_new_every_time(web):
    seen = {re.search(r"script-src 'nonce-([^']+)'", web.get().headers["Content-Security-Policy"])[1] for _ in range(3)}
    assert len(seen) == 3 and all(len(n) > 15 for n in seen)


def test_text_from_job_sites_is_never_markup(web, put):
    evil = [q(EVIL, "select", EVIL, [EVIL, "No"]), q(EVIL + "2", "textarea", "</textarea>" + EVIL),
            q(EVIL + "3", "checkboxes", [EVIL], [EVIL]), q(EVIL + "4", "text", EVIL), q(EVIL + "5", "checkbox")]
    for status in STATUSES:
        job_id = put(status, evil, company=EVIL, title=EVIL, note=EVIL)
        page = web.text(f"/job/{job_id}")
        for html in (page, web.text()):
            assert "<script>alert" not in html and "<img src=x" not in html and "49" not in html.split("onerror")[1][:20]
    assert Form(page, "move").on is not None


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x", " JavaScript:alert(1)", "file:///etc/passwd"])
def test_only_web_links_are_clickable(web, put, url):
    assert "Open the posting" not in web.text(f"/job/{put(url=url)}")


def test_a_wrong_token_is_refused_whatever_it_contains(web, put, store):
    job_id = put()
    for token in ("", "x", "é", "\udce9", "x" * 100_000):
        assert web.client.post(f"/job/{job_id}/save", data={"token": token.encode("utf-8", "surrogateescape"), "do": "approve"},
                               base_url=web.base).status_code == 403
    assert store.get(job_id)["status"] == "ready"


def test_messages_are_not_shown_to_other_host_names(web, put):
    job_id = put(company="Secretcorp")
    web.post(job_id, web.form(job_id, "move").data, "skip", "move")
    assert b"Secretcorp" not in web.get("/", base_url="http://evil.example:8765").data
    assert "Secretcorp" not in web.text("/?live=1").split('id="live"')[0]  # nor used up by the self-refresh
    assert "Skipped: Secretcorp" in web.text()


@pytest.mark.parametrize("host", ["evil.example:8765", "localhost:9999", "localhost.evil.example:8765", "127.0.0.1.nip.io:8765", "localhost"])
def test_other_host_names_are_refused(web, put, host):
    put(company="Secretcorp")
    res = web.get("/", base_url=f"http://{host}")
    assert res.status_code == 403 and b"Secretcorp" not in res.data and b"token" not in res.data


def test_port_80_works(cfg, store):
    cfg.settings["port"] = 80
    assert create(cfg, store).test_client().get("/", base_url="http://localhost").status_code == 200


def test_strange_addresses_are_not_found(cfg, web, put):
    job_id = put()
    (cfg.home / "screenshots").mkdir()
    for path in (f"/shot/{job_id}/..%2f..%2fprofile.yaml", f"/shot/{job_id}/../../profile.yaml", f"/shot/{job_id}/preview",
                 "/job/99999999999999999999999", "/shot/99999999999999999999999/preview", "/job/-1", "/job/0", "/static/x"):
        assert web.get(path).status_code == 404, path


def test_errors_say_nothing_private(cfg, web, put, store, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError(f"secret path {cfg.home}")
    monkeypatch.setattr(store, "counts", broken)
    monkeypatch.setattr(store, "list", broken)
    res = web.get()
    assert res.status_code == 500 and b"secret" not in res.data and b"Traceback" not in res.data
    assert b"terminal" in res.data and res.headers["Cache-Control"] == "no-store"


# -- approving ---------------------------------------------------------------

def test_approval_is_for_what_the_page_showed(cfg, web, put, store):
    job_id = put()
    data = {**web.form(job_id).data, "a1": "Line one\r\nZoë 😀"}
    assert web.post(job_id, data, "approve").status_code == 302
    job = store.get(job_id)
    assert job["status"] == "approved"
    assert [a["value"] for a in job["answers"]] == ["Sam", "Line one\nZoë 😀", "No", ["C"], None, "résumé"]
    assert job["approved_hash"] == plan_hash(job["answers"], file_hash(cfg.home / "resume.pdf"))


def test_opening_and_saving_changes_nothing(web, put, store):
    text = "First\n\n  second & <third>\tend"
    options = ["a  b", " c", "Ünï “quoted”", 'say "hi" & <b>']
    answers = [q("Essay", "textarea", text, source="saved"), q("Pick", "select", options[2], options),
               q("Many", "checkboxes", options[2:], options), q("Name", value="O'Neil \"Sam\" <Lee>")]
    job_id = put("ready", answers)
    web.post(job_id, web.form(job_id).data, "save")
    assert store.get(job_id)["answers"] == answers and store.get(job_id)["status"] == "ready"


def test_old_tab_cannot_approve_after_the_questions_moved(web, put, store):
    """The boxes are numbered. After the form is read again, box 0 can be a different question."""
    job_id = put("ready", [q("City", value="Berkeley"), q("Are you a felon", value="No")])
    old = web.form(job_id).data
    store.move(job_id, "ready", answers=[q("Are you a felon", value="No"), q("City", value="Berkeley")])
    res = web.post(job_id, old, "approve")
    job = store.get(job_id)
    assert job["status"] == "ready" and [a["value"] for a in job["answers"]] == ["No", "Berkeley"]
    assert res.status_code == 409 and "changed" in res.get_data(as_text=True)


def test_old_tab_keeps_your_typing_and_can_be_approved_after_you_look(web, put, store):
    job_id = put("questions")
    tab = {**web.form(job_id).data, "a1": "My long essay", "a2": "Yes"}
    changed = [q("New question", value="x"), *ANSWERS]
    store.move(job_id, "questions", answers=changed)
    shown = Form(web.post(job_id, tab, "approve").get_data(as_text=True), "save").data
    assert (shown["a0"], shown["a1"], shown["a2"], shown["a3"]) == ("x", "Sam", "My long essay", "Yes")
    assert store.get(job_id)["answers"] == changed  # nothing was saved yet
    web.post(job_id, shown, "approve")
    assert store.get(job_id)["status"] == "approved" and store.get(job_id)["answers"][2]["value"] == "My long essay"


def test_old_tab_with_a_choice_that_no_longer_exists(web, put, store):
    job_id = put("ready", [q("Pick", "select", "A", ["A", "B"]), q("Many", "checkboxes", ["A", "B"], ["A", "B"])])
    tab = web.form(job_id).data
    store.move(job_id, "ready", answers=[q("Pick", "select", "C", ["C", "D"]), q("Many", "checkboxes", ["B"], ["B", "C"])])
    shown = Form(web.post(job_id, tab, "approve").get_data(as_text=True), "save").data
    assert (shown["a0"], shown["a1"]) == ("C", ["B"]) and store.get(job_id)["status"] == "ready"


def test_a_value_outside_the_choices_is_refused_without_losing_the_rest(web, put, store):
    job_id = put("questions")
    data = {**web.form(job_id).data, "a1": "My essay", "a2": "Maybe"}
    res = web.post(job_id, data, "approve")
    assert res.status_code == 400 and store.get(job_id)["status"] == "questions"
    assert Form(res.get_data(as_text=True), "save").data["a1"] == "My essay"


def test_two_tabs_at_once_approve_one_of_the_two(web, put, store):
    for _ in range(8):
        job_id = put()
        data = web.form(job_id).data
        tabs = [threading.Thread(target=web.client.application.test_client().post, args=(f"/job/{job_id}/save",),
                                 kwargs=dict(data={**data, "a0": name, "a1": name, "do": "approve"}, base_url=web.base))
                for name in ("Ann", "Bob")]
        [t.start() for t in tabs], [t.join() for t in tabs]
        job = store.get(job_id)
        assert job["status"] == "approved" and job["answers"][0]["value"] == job["answers"][1]["value"]
        assert job["approved_hash"] == plan_hash(job["answers"], job["resume_hash"])


def test_losing_the_race_never_says_approved(web, put, store, monkeypatch):
    job_id = put()
    data = {**web.form(job_id).data, "a1": "x"}
    monkeypatch.setattr(store, "move", lambda *a, **k: False)
    web.post(job_id, data, "approve")
    assert "Approved" not in web.text()


def test_remembering_does_not_undo_what_another_tab_saved(web, put, store, monkeypatch):
    """Saving in one tab also fills in other waiting jobs. That must not overwrite an essay saved meanwhile."""
    from applybot import web as module
    essay = put("questions", [q("Why us", "textarea"), q("Sponsor", "select", None, ["Yes", "No"]), q("Last one")])
    other = put("questions", [q("Sponsor", "select", None, ["Yes", "No"])])
    essay_form, other_form = web.form(essay).data, web.form(other).data
    real, tab, answers = module.refresh_waiting, [], []

    def save_essay():
        answers.append(web.client.application.test_client().post(
            f"/job/{essay}/save", data={**essay_form, "a0": "My essay", "do": "save"}, base_url=web.base))

    def slow(cfg, s):
        monkeypatch.setattr(module, "refresh_waiting", real)
        real_list = s.list

        def listed(*a, **k):
            rows = real_list(*a, **k)
            s.list = real_list
            tab.append(threading.Thread(target=save_essay))
            tab[0].start(), tab[0].join(0.5)  # the other tab saves right now, if it can
            return rows
        s.list = listed
        real(cfg, s)
    monkeypatch.setattr(module, "refresh_waiting", slow)
    web.post(other, {**other_form, "a0": "No", "r0": "all"}, "save")
    tab[0].join()
    values = [a["value"] for a in store.get(essay)["answers"]]
    if answers[0].status_code == 302:  # it said saved
        assert values[0] == "My essay"
    else:  # it said look again, and kept the typing
        assert answers[0].status_code == 409 and "My essay" in answers[0].get_data(as_text=True)


def test_double_click_on_approve(web, put, store):
    job_id = put()
    data = {**web.form(job_id).data, "a1": "x"}
    web.post(job_id, data, "approve"), web.post(job_id, data, "approve")
    page = web.text()
    assert store.get(job_id)["status"] == "approved"
    assert "Approved: Acme" in page and "Nothing was changed" not in page


@pytest.mark.parametrize("status", [s for s in STATUSES if s not in ("ready", "questions")])
def test_answers_cannot_be_edited_or_approved_in_other_states(web, put, store, status):
    job_id = put()
    data = {**web.form(job_id).data, "a0": "Mallory", "a1": "x"}
    store.move(job_id, status)
    before = store.get(job_id)
    for do in ("approve", "save", "", "nonsense"):
        web.post(job_id, data, do)
    assert store.get(job_id) == before and web.form(job_id).data == {}


ALLOWED = {
    ("new", "skip"): "skipped", ("questions", "skip"): "skipped", ("ready", "skip"): "skipped",
    ("approved", "skip"): "skipped", ("yours", "skip"): "skipped", ("failed", "skip"): "skipped", ("check", "skip"): "skipped",
    ("failed", "retry"): "new", ("questions", "retry"): "new", ("ready", "retry"): "new",
    ("yours", "done"): "submitted", ("check", "done"): "submitted", ("questions", "done"): "submitted",
    ("ready", "done"): "submitted", ("failed", "done"): "submitted",
    ("check", "retry_unsent"): "new", ("yours", "retry_unsent"): "new", ("skipped", "restore"): "new",
}


@pytest.mark.parametrize("status", STATUSES)
def test_every_button_in_every_state(web, put, store, status):
    token = Form(web.text(), "/add").data["token"]
    for do in ("skip", "retry", "done", "retry_unsent", "restore", "approve", ""):
        job_id = put(status, approved_hash="h")
        offered = do in web.form(job_id, "move").buttons
        web.post(job_id, {"token": token}, do, "move")
        job = store.get(job_id)
        assert job["status"] == ALLOWED.get((status, do), status), do
        assert offered == ((status, do) in ALLOWED), f"button {do} shown in {status}: {offered}"
        if job["status"] == "new" and status != "new":
            assert job["approved_hash"] is None
        assert bool(job["submitted_at"]) == (job["status"] == "submitted" != status)


def test_old_tab_cannot_restart_a_job_that_was_submitted_since(web, put, store):
    job_id = put("yours")
    old = web.form(job_id, "move").data
    store.move(job_id, "check", note="Pressed submit")
    web.post(job_id, old, "retry_unsent", "move")
    assert store.get(job_id)["status"] == "check"


def test_skipping_and_restoring_still_warns_that_submit_may_have_been_pressed(web, put, store):
    job_id = put("check", note="Pressed submit but saw no confirmation.")
    web.post(job_id, web.form(job_id, "move").data, "skip", "move")
    web.post(job_id, web.form(job_id, "move").data, "restore", "move")
    assert "may already have been sent" in store.get(job_id)["note"]


def test_missing_or_changed_resume(cfg, web, put, store):
    job_id = put()
    data = {**web.form(job_id).data, "a1": "Essay"}
    resume = cfg.home / "resume.pdf"
    resume.rename(cfg.home / "renamed.pdf")
    res = web.post(job_id, data, "approve")
    assert "resume.pdf" in res.get_data(as_text=True) and store.get(job_id)["status"] == "ready"
    assert Form(res.get_data(as_text=True), "save").data["a1"] == "Essay"
    resume.write_bytes(b"%PDF-1.4 other")
    res = web.post(job_id, data, "approve")
    assert store.get(job_id)["status"] == "ready" and res.status_code == 409
    shown = Form(res.get_data(as_text=True), "save").data
    web.post(job_id, shown, "approve")
    job = store.get(job_id)
    assert job["status"] == "approved" and job["approved_hash"] == plan_hash(job["answers"], file_hash(resume))


def test_busy_database_keeps_your_typing(web, put, store, monkeypatch):
    job_id = put()
    data = {**web.form(job_id).data, "a1": "Essay"}

    def busy(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(store, "move", busy)
    res = web.post(job_id, data, "approve")
    assert res.status_code == 503 and Form(res.get_data(as_text=True), "save").data["a1"] == "Essay"


def test_a_file_only_you_can_attach_is_explained(web, put):
    job_id = put("questions", [q("Transcript", "file")])
    page = web.text(f"/job/{job_id}")
    assert "I applied myself" in page and "cannot attach" in page


def test_long_answers(web, put, store):
    job_id = put()
    essay = "Ünïcode words " * 14_000  # about 200 KB
    web.post(job_id, {**web.form(job_id).data, "a1": essay}, "approve")
    assert store.get(job_id)["answers"][1]["value"] == essay.strip()


def test_broken_characters_do_not_break_the_page(web, put):
    assert web.get(f"/job/{put(answers=[q('Half an emoji ' + chr(0xd83d))])}").status_code == 200


# -- remembering -------------------------------------------------------------

def test_consent_and_unreadable_questions_cannot_be_remembered(web, put, store):
    answers = [q("I agree to the terms", "checkbox"), q("(question with no label, see the preview)"),
               q("Employer"), q("Employer", n=1), q("Fine")]
    job_id = put("questions", answers)
    data = web.form(job_id).data
    assert [k for k in data if k.startswith("r")] == ["r4"]
    web.post(job_id, {**data, "a0": "yes", **{f"a{i}": "x" for i in (1, 2, 3, 4)}, **{f"r{i}": "all" for i in range(5)}}, "save")
    assert store.saved() == {"*|fine": "x"}


def test_forget_a_remembered_answer(web, put, store):
    store.save_answer("*|why us", "old")
    store.save_answer("acme|why us", "old")
    job_id = put(answers=[q("Why us", value="old", source="saved"), q("Other", value="x")])
    assert web.text(f"/job/{job_id}").count("Forget") == 1
    web.post(job_id, {**web.form(job_id).data, "r0": "forget"}, "save")
    assert store.saved() == {}


def test_nothing_is_remembered_when_nothing_was_saved(web, put, store):
    job_id = put()
    data = {**web.form(job_id).data, "r0": "all"}
    store.move(job_id, "submitted")
    web.post(job_id, data, "approve")
    assert store.saved() == {}


# -- adding links ------------------------------------------------------------

def test_one_bad_link_does_not_lose_the_others(web, store, monkeypatch):
    def fetch(url, etag=None):
        raise OSError("no network")
    monkeypatch.setattr(finder, "fetch", fetch)
    token = Form(web.text(), "/add").data["token"]
    links = "https://a.example/jobs?gh_jid=777 hello https://intel.wd1.myworkdayjobs.com/job/x_1"
    page = web.client.post("/add", data=dict(token=token, links=links), base_url=web.base).get_data(as_text=True)
    assert store.counts() == {"new": 1} and "1 job added" in page and "Check your connection" in page
    # What failed stays in the box, ready to fix or try again.
    assert Form(page, "/add").data["links"].split() == ["https://a.example/jobs?gh_jid=777", "hello"]
    assert "hello" not in web.text()  # messages are shown once


def test_many_links_still_get_an_answer(web, store):
    token = Form(web.text(), "/add").data["token"]
    links = "\n".join(f"https://careers.example.com/some/long/path/to/a/job/{i}" for i in range(120))
    web.client.post("/add", data=dict(token=token, links=links), base_url=web.base)
    page = web.text()
    assert store.counts() == {"new": 120} and "120 jobs added" in page
    page = web.client.post("/add", data=dict(token=token, links="no " * 30), base_url=web.base).get_data(as_text=True)
    assert page.count("not a web link") == 5 and "25 more were not added" in page


def test_page_opened_before_a_restart_still_works(cfg, web, put, store):
    job_id = put()
    data = {**web.form(job_id).data, "a1": "My essay"}
    again = create(cfg, store).test_client()
    assert again.post(f"/job/{job_id}/save", data={**data, "do": "save"}, base_url=web.base).status_code == 302
    assert store.get(job_id)["answers"][1]["value"] == "My essay"


# -- the list ----------------------------------------------------------------

def test_every_job_is_on_the_list_and_says_where_it_stands(web, put):
    for status in STATUSES:
        put(status, company=f"Co-{status}")
    page = web.text()
    assert all(f"Co-{s}<" in page for s in STATUSES)


def test_list_says_when_a_daily_limit_holds_things_up(cfg, web, put):
    cfg.settings["max_submitted_per_day"] = 1
    put("submitted", submitted_at=__import__("time").time())
    assert "limit" not in web.text()
    put("approved")
    assert "limit" in web.text()


@pytest.mark.parametrize("label, want", [
    ("Why us? (max 500 characters)", (500, "characters")), ("In 200 words or less, why?", (200, "words")),
    ("Describe a project (100-200 words)", (200, "words")), ("Up to 1,500 characters", (1500, "characters")),
    ("150 – 250 words", (250, "words")), ("Max 1 page", None), ("At least 100 words", None),
    ("minimum 50 words, maximum 300 words", (300, "words")), ("Write 3 words that describe you", (3, "words")),
    ("250-word limit", (250, "words")), ("What are your 2027 plans?", None), ("Minimum of 100 words", None),
    ("500 character limit", (500, "characters")), ("limit 300 chars", (300, "characters")),
])
def test_limit_in_a_question(label, want):
    assert limit(label) == want


# -- in a real browser -------------------------------------------------------

@pytest.fixture
def live(cfg, store):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        cfg.settings["port"] = s.getsockname()[1]
    server = make_server("127.0.0.1", cfg.settings["port"], create(cfg, store), threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    path = cfg.settings["browser_path"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**({"executable_path": path} if path else {}))
        page = browser.new_page()
        page.errors = []
        page.on("console", lambda m: page.errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        page.base, page.stop_server = f"http://localhost:{cfg.settings['port']}", server.shutdown
        yield page
        browser.close()
    server.shutdown()
    server.server_close()


def test_enter_in_a_text_box_never_approves(live, put, store):
    job_id = put(answers=[q("First name", value="Sam"), q("City", value="Berkeley")])
    live.goto(f"{live.base}/job/{job_id}")
    live.get_by_role("textbox", name="City").press("Enter")
    live.wait_for_timeout(500)
    assert store.get(job_id)["status"] == "ready"


def test_what_you_see_is_what_you_approve(live, put, store):
    job_id = put()
    live.goto(f"{live.base}/job/{job_id}")
    live.get_by_role("textbox", name="Why us").fill("One\nTwo")
    live.get_by_label("Sponsorship", exact=True).select_option("Yes")
    live.get_by_role("group", name="Languages").get_by_label("Go").check()
    live.get_by_role("group", name="I agree").get_by_role("checkbox").check()
    live.get_by_role("button", name="Approve").dblclick()
    live.wait_for_url(live.base + "/")
    job = store.get(job_id)
    assert job["status"] == "approved"
    assert [a["value"] for a in job["answers"]] == ["Sam", "One\nTwo", "Yes", ["C", "Go"], "yes", "résumé"]
    live.go_back()
    live.get_by_text("Approved").first.wait_for()
    assert live.get_by_role("button", name="Approve").count() == 0
    assert live.errors == []


def test_the_list_refreshes_without_losing_what_you_type(live, put, store):
    live.goto(live.base)
    live.get_by_label("Paste job links").fill("https://half.typed")
    put("questions", company="Newco")
    live.get_by_role("link", name="Newco").wait_for(timeout=9000)
    box = live.get_by_label("Paste job links")
    assert box.input_value() == "https://half.typed" and box.evaluate("el => el === document.activeElement")
    live.get_by_role("link", name="Newco").focus()
    put("questions", company="Third")
    live.get_by_role("link", name="Third").wait_for(timeout=9000)
    assert "Newco" in live.evaluate("document.activeElement.textContent")
    assert live.errors == []


def test_an_open_job_says_when_it_changed_or_applybot_stopped(live, put, store):
    job_id = put()
    live.goto(f"{live.base}/job/{job_id}")
    live.get_by_role("textbox", name="Why us").fill("My essay")
    store.move(job_id, "ready", note="x")
    live.get_by_text("changed since you opened it").wait_for(timeout=9000)
    live.stop_server()
    live.get_by_text("Applybot is not running").wait_for(timeout=9000)
    live.get_by_role("button", name="Approve").click()  # would lose the essay to a browser error page
    assert live.get_by_role("textbox", name="Why us").input_value() == "My essay"


def test_a_job_page_moves_on_by_itself(live, put, store):
    job_id = put("approved")
    live.goto(f"{live.base}/job/{job_id}")
    store.move(job_id, "submitted")
    live.get_by_text("Submitted", exact=False).first.wait_for(timeout=9000)


def test_word_limit_counts_as_you_type(live, put):
    live.goto(f"{live.base}/job/{put('questions', [q('Why us? (3 words max)', 'textarea')])}")
    live.get_by_role("textbox", name="Why us?").fill("one two three four")
    live.get_by_text("4 of 3 words").wait_for()
    assert "over the limit" in live.locator(".limit").inner_text()


@pytest.mark.parametrize("width", [360, 1280])
def test_nothing_sticks_out_sideways(live, put, width):
    live.set_viewport_size({"width": width, "height": 800})
    long = "W" * 200
    job_id = put(answers=[q(long, "select", long, [long]), q(long + "2", "checkboxes", [long], [long])], company=long, title=long)
    for path in ("/", f"/job/{job_id}"):
        live.goto(live.base + path)
        assert live.evaluate("document.documentElement.scrollWidth") <= width
