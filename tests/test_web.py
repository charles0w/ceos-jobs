"""The review page: what other websites can do to it, and that you only ever approve what it showed you."""
import re
import socket
import sqlite3
import threading
import time
from html.parser import HTMLParser

import pytest
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from conftest import force, visitor
from applybot import finder, form
from applybot.links import Link
from applybot.store import BY_HAND, file_hash, midnight, plan_hash
from applybot.web import SAID_SO, ago, create, limit
from applybot.worker import Worker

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
        force(store, job_id, status, **{**dict(answers=ANSWERS if answers is None else answers, resume=str(resume),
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
        client = visitor(app, store, base)

        def new_tab(self):
            return visitor(app, store, self.base)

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
    assert visitor(create(cfg, store), store, "http://localhost").get("/", base_url="http://localhost").status_code == 200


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


# -- other accounts on this computer --------------------------------------------

def test_the_page_opens_only_with_the_key(cfg, store, put):
    job_id = put(company="Secretcorp")
    base, stranger = f"http://127.0.0.1:{cfg.settings['port']}", create(cfg, store).test_client()
    for path in ("/", f"/job/{job_id}", f"/shot/{job_id}/preview", "/?live=1", "/?key=", "/?key=wrong", "/?key=%ff", "/nothing-here"):
        res = stranger.get(path, base_url=base)
        said = res.get_data(as_text=True)
        assert res.status_code == 401 and "Set-Cookie" not in res.headers, path
        assert "<a " not in said  # it would lead back to this same page
        assert "Open the link" in said and "Secretcorp" not in said and store.meta("page_token") not in said
    # Even someone who learned the token can do nothing without having opened the link.
    assert stranger.post(f"/job/{job_id}/move", data={"token": store.meta("page_token"), "do": "skip"}, base_url=base).status_code == 401
    assert store.get(job_id)["status"] == "ready"

    res = stranger.get(f"/?key={store.meta('page_token')}", base_url=base)
    cookie = res.headers["Set-Cookie"]
    assert res.status_code == 302 and res.headers["Location"] == "/"
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and str(cfg.settings["port"]) in cookie.split("=")[0]
    assert "Secretcorp" in stranger.get("/", base_url=base).get_data(as_text=True)


def test_the_key_is_no_use_under_another_name(cfg, store):
    res = create(cfg, store).test_client().get(f"/?key={store.meta('page_token')}", base_url="http://evil.example:8765")
    assert res.status_code == 403 and "Set-Cookie" not in res.headers


def test_the_key_that_other_accounts_could_see_works_once(cfg, store):
    app, base = create(cfg, store, once="abc"), f"http://127.0.0.1:{cfg.settings['port']}"
    mine, other = app.test_client(), app.test_client()
    assert mine.get("/?key=abc", base_url=base).status_code == 302 and mine.get("/", base_url=base).status_code == 200
    assert other.get("/?key=abc", base_url=base).status_code == 401 and other.get("/", base_url=base).status_code == 401
    assert mine.get("/?key=abc", base_url=base).status_code == 200


# -- approving ---------------------------------------------------------------

def test_approval_is_for_what_the_page_showed(cfg, web, put, store):
    job_id = put()
    data = {**web.form(job_id).data, "a1": "Line one\r\nZoë 😀"}
    assert web.post(job_id, data, "approve").status_code == 302
    job = store.get(job_id)
    assert job["status"] == "approved"
    assert [a["value"] for a in job["answers"]] == ["Sam", "Line one\nZoë 😀", "No", ["C"], None, "résumé"]
    assert job["approved_hash"] == plan_hash(job["answers"], file_hash(cfg.home / "resume.pdf"), job["key"])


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


def test_old_tab_keeps_what_you_cleared_and_what_changed_elsewhere(web, put, store):
    job_id = put("ready", [q("Nickname", value="old", required=False), q("City", value="Berkeley")])
    tab = {**web.form(job_id).data, "a0": ""}
    store.move(job_id, "ready", answers=[q("Nickname", value="old", required=False), q("City", value="Oakland")])
    shown = Form(web.post(job_id, tab, "approve").get_data(as_text=True), "save").data
    assert (shown["a0"], shown["a1"]) == ("", "Oakland")  # you cleared one, and never touched the other


def test_typing_for_a_question_that_is_gone_is_shown_to_copy(web, put, store):
    job_id = put("ready", [q("Why us", "textarea"), q("Pick", "select", "A", ["A", "B"]), q("City")])
    tab = {**web.form(job_id).data, "a0": "My long essay", "a1": "B", "a2": "Berkeley"}
    store.move(job_id, "ready", answers=[q("Pick", "select", "C", ["C"]), q("City", "checkbox", required=False)])
    page = web.post(job_id, tab, "approve").get_data(as_text=True)
    copy = page.split('id="lost"')[1].split("</section>")[0]
    assert "My long essay" in copy and ">B<" in copy and "Berkeley" in copy
    assert "a1" not in Form(page, "save").data  # words in a text box never tick a consent box


@pytest.mark.parametrize("status", [s for s in STATUSES if s not in ("ready", "questions")])
@pytest.mark.parametrize("do", ["save", "approve"])
def test_typing_survives_when_the_job_moved_on(web, put, store, status, do):
    job_id = put()
    tab = {**web.form(job_id).data, "a1": "My long essay"}
    force(store, job_id, status)
    before = store.get(job_id)
    page = web.post(job_id, tab, do).get_data(as_text=True)
    assert "My long essay" in page and "Nothing was changed" in page and store.get(job_id) == before
    page = web.post(job_id, {**tab, "a0": "", "a1": ""}, do).get_data(as_text=True)
    assert 'id="lost"' not in page  # nothing typed, nothing to copy


def test_a_refused_save_keeps_what_you_chose_to_remember(web, put, store):
    job_id = put("questions")
    res = web.post(job_id, {**web.form(job_id).data, "a1": "My essay", "r1": "all", "a2": "Maybe"}, "save")
    assert res.status_code == 400
    assert Form(res.get_data(as_text=True), "save").data["r1"] == "all"


@pytest.mark.parametrize("path", ["save", "move"])
def test_opening_the_address_of_a_refused_save_shows_the_job(web, put, path):
    job_id = put()
    assert web.get(f"/job/{job_id}/{path}").headers["Location"] == f"/job/{job_id}"
    assert web.get("/add").headers["Location"] == "/"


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
        tabs = [threading.Thread(target=web.new_tab().post, args=(f"/job/{job_id}/save",),
                                 kwargs=dict(data={**data, "a0": name, "a1": name, "do": "approve"}, base_url=web.base))
                for name in ("Ann", "Bob")]
        [t.start() for t in tabs], [t.join() for t in tabs]
        job = store.get(job_id)
        assert job["status"] == "approved" and job["answers"][0]["value"] == job["answers"][1]["value"]
        assert job["approved_hash"] == plan_hash(job["answers"], job["resume_hash"], job["key"])


def test_losing_the_race_never_says_approved(web, put, store, monkeypatch):
    job_id = put()
    data = {**web.form(job_id).data, "a1": "x"}
    monkeypatch.setattr(store, "approve", lambda *a, **k: False)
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
        answers.append(web.new_tab().post(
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


def test_questions_that_look_the_same_to_applybot_cannot_be_approved(web, put, store):
    """Answers are matched to boxes by key. With one key for two boxes, both would get the second answer."""
    same = [q("If other, please specify"), q("If other, please specify:"), q("City", value="Berkeley")]
    same[1]["key"] = same[0]["key"]
    job_id = put("questions", same)
    page = web.text(f"/job/{job_id}")
    assert "apart" in page and Form(page, "save").buttons == ["save"]
    data = {**web.form(job_id).data, "a0": "FIRST", "a1": "SECOND"}
    res = web.post(job_id, data, "approve")
    assert res.status_code == 400 and store.get(job_id)["status"] == "questions" and not store.get(job_id)["approved_hash"]
    shown = Form(res.get_data(as_text=True), "save").data
    assert (shown["a0"], shown["a1"]) == ("FIRST", "SECOND")  # and the typing is not mixed up either
    web.post(job_id, data, "save")
    assert [a["value"] for a in store.get(job_id)["answers"]] == ["FIRST", "SECOND", "Berkeley"]


@pytest.mark.parametrize("status", [s for s in STATUSES if s not in ("ready", "questions")])
def test_answers_cannot_be_edited_or_approved_in_other_states(web, put, store, status):
    job_id = put()
    data = {**web.form(job_id).data, "a0": "Mallory", "a1": "x"}
    force(store, job_id, status)
    before = store.get(job_id)
    for do in ("approve", "save", "", "nonsense"):
        web.post(job_id, data, do)
    assert store.get(job_id) == before and web.form(job_id).data == {}


ALLOWED = {
    ("new", "skip"): "skipped", ("questions", "skip"): "skipped", ("ready", "skip"): "skipped",
    ("approved", "skip"): "skipped", ("approved", "edit"): "questions", ("yours", "skip"): "skipped", ("failed", "skip"): "skipped", ("check", "skip"): "skipped",
    ("failed", "retry"): "new", ("questions", "retry"): "new", ("ready", "retry"): "new",
    ("yours", "done"): "submitted", ("check", "done"): "submitted", ("questions", "done"): "submitted",
    ("ready", "done"): "submitted", ("failed", "done"): "submitted",
    ("check", "retry_unsent"): "new", ("yours", "retry_unsent"): "new", ("skipped", "restore"): "questions",
}


@pytest.mark.parametrize("status", STATUSES)
def test_every_button_in_every_state(web, put, store, status):
    token = Form(web.text(), "/add").data["token"]
    for do in ("skip", "retry", "done", "undo", "retry_unsent", "restore", "edit", "approve", ""):
        job_id = put(status, approved_hash="h")
        offered = do in web.form(job_id, "move").buttons
        web.post(job_id, {"token": token}, do, "move")
        job = store.get(job_id)
        assert job["status"] == ALLOWED.get((status, do), status), do
        assert offered == ((status, do) in ALLOWED), f"button {do} shown in {status}: {offered}"
        if status != job["status"] in ("new", "ready", "questions"):
            assert job["approved_hash"] is None
        # Only what may have gone out through applybot counts toward the daily limit.
        assert bool(job["submitted_at"]) == (do == "done" and status in ("yours", "check"))


def test_old_tab_cannot_restart_a_job_that_was_submitted_since(web, put, store):
    job_id = put("yours")
    old = web.form(job_id, "move").data
    force(store, job_id, "check", note="Pressed submit")
    web.post(job_id, old, "retry_unsent", "move")
    assert store.get(job_id)["status"] == "check"


def test_skipping_and_restoring_still_warns_that_submit_may_have_been_pressed(web, put, store):
    job_id = put("check", note="Pressed submit but saw no confirmation.")
    web.post(job_id, web.form(job_id, "move").data, "skip", "move")
    web.post(job_id, web.form(job_id, "move").data, "restore", "move")
    assert "may already have been sent" in store.get(job_id)["note"]


def test_the_warning_that_it_may_have_been_sent_stays(web, put, store):
    job_id = put("check", note="Pressed submit but saw no confirmation.")
    for do in ("skip", "restore", "skip", "restore", "retry", "skip", "restore", "done", "undo"):
        web.post(job_id, web.form(job_id, "move").data, do, "move")
        assert "may already have been sent" in store.get(job_id)["note"], do
    assert store.get(job_id)["status"] == "questions"
    web.post(job_id, {**web.form(job_id).data, "a1": "Essay"}, "approve")
    web.post(job_id, web.form(job_id, "move").data, "edit", "move")
    assert store.get(job_id)["status"] == "ready" and "may already have been sent" in store.get(job_id)["note"]


@pytest.mark.parametrize("path", [("skip", "restore"), ("edit",)])
def test_an_approved_job_can_be_corrected_without_typing_it_all_again(web, put, store, path):
    job_id = put()
    web.post(job_id, {**web.form(job_id).data, "a1": "My essay"}, "approve")
    for do in path:
        web.post(job_id, web.form(job_id, "move").data, do, "move")
    job = store.get(job_id)
    assert (job["status"], job["answers"][1]["value"], job["approved_hash"]) == ("ready", "My essay", None)


def test_a_correction_while_the_form_is_being_filled_in_never_sends_the_old_answers(cfg, web, add, store, site, monkeypatch):
    job_id = add("greenhouse.html", "greenhouse")

    def approve(name):
        answers = store.get(job_id)["answers"]
        data = web.form(job_id).data
        for i, a in enumerate(answers):
            data[f"a{i}"] = {"First Name": name, "Do you have any relatives employed by Acme?": "No"}.get(a["label"], data.get(f"a{i}"))
        data = {k: v for k, v in data.items() if v is not None}
        assert web.post(job_id, data, "approve").status_code == 302 and store.get(job_id)["status"] == "approved"

    real, turns = form.challenged, []

    def meanwhile(page):  # the form is filled in and the button is next
        if not turns:
            turns.append(1)
            web.post(job_id, web.form(job_id, "move").data, "edit", "move")
            approve("Samuel")
        return real(page)
    monkeypatch.setattr(form, "challenged", meanwhile)
    with Worker(cfg, store, headless=True) as worker:
        worker.step()
        approve("Sam")
        worker.step()
        assert turns and site.received == [] and store.get(job_id)["status"] == "approved"
        assert worker.step() == "submitted" and [sent["first_name"] for sent in site.received] == ["Samuel"]


@pytest.mark.parametrize("status", STATUSES)
def test_no_two_buttons_look_the_same(web, put, status):
    labels = re.findall(r"<button[^>]*>\s*([^<]*?)\s*</button>", web.text(f"/job/{put(status, note=SAID_SO)}"))
    assert len(labels) == len(set(labels)) and all(labels)


def test_a_job_that_was_never_read_is_restored_to_be_read(web, put, store):
    job_id = put("skipped", [])
    web.post(job_id, web.form(job_id, "move").data, "restore", "move")
    assert store.get(job_id)["status"] == "new"


def test_a_misclick_on_applied_can_be_undone(web, put, store):
    job_id = put()
    web.post(job_id, {**web.form(job_id).data, "a1": "My essay"}, "save")
    web.post(job_id, web.form(job_id, "move").data, "done", "move")
    assert store.get(job_id)["status"] == "submitted" and store.get(job_id)["submitted_at"] is None
    web.post(job_id, web.form(job_id, "move").data, "undo", "move")
    job = store.get(job_id)
    assert (job["status"], job["answers"][1]["value"], job["note"]) == ("ready", "My essay", "")
    sent = put("submitted")  # confirmed by the site
    assert web.form(sent, "move").buttons == []


def test_what_you_cleared_is_not_filled_in_again(web, put, store, cfg):
    """Saving any application fills in the others that wait. It must not undo what you decided."""
    waiting = put("questions", [q("Email", value="sam@example.com"), q("GPA"), q("Why us", "textarea")])
    untouched = put("questions", [q("GPA"), q("Why us", "textarea")])
    web.post(waiting, {**web.form(waiting).data, "a0": "", "a2": "Because", "r2": "company"}, "save")
    assert [a["value"] for a in store.get(waiting)["answers"]] == [None, "3.8", "Because"]
    web.post(untouched, {**web.form(untouched).data, "a1": "", "a0": ""}, "save")
    assert store.get(untouched)["answers"][0]["value"] is None  # cleared there as well
    untouched = put("questions", [q("GPA"), q("Why us", "textarea")])
    web.post(waiting, {**web.form(waiting).data, "r2": "company"}, "save")
    assert store.get(waiting)["answers"][0]["source"] == "cleared"
    assert store.get(untouched)["answers"][0]["value"] == "3.8"


def test_the_page_shows_the_text_under_a_question(web, put):
    terms = dict(q("Arbitration", "radio", options=["Yes", "No"]), help=f"I agree to waive a jury trial. {EVIL}")
    page = web.text(f"/job/{put('questions', [terms])}")
    assert "I agree to waive a jury trial." in page and EVIL not in page and "Remember for every company" not in page


def test_the_page_shows_what_a_search_box_offers(web, put):
    page = web.text(f"/job/{put('questions', [dict(q('School', 'combobox'), tried='Michigan', offers=['Ann Arbor', EVIL])])}")
    assert '<option value="Ann Arbor">' in page and 'does not take "Michigan". It offers: Ann Arbor;' in page and EVIL not in page


def test_text_without_a_question_is_shown_until_you_use_it(web, put, store):
    job_id = put("questions", [q("Why this team?", "textarea"), q("GPA")])
    store.move(job_id, "questions", unused=[dict(label="Why us?", value=f"I love maps. {EVIL}")])
    page = web.text(f"/job/{job_id}")
    assert "has no place for this text of yours" in page and "I love maps." in page and EVIL not in page
    web.post(job_id, {**web.form(job_id).data, "a0": f"I love maps. {EVIL}"}, "save")
    assert "has no place for this text of yours" not in web.text(f"/job/{job_id}")


def test_a_blank_you_approve_stays_blank(web, put, store):
    job_id = put()
    web.post(job_id, {**web.form(job_id).data, "a1": "My essay"}, "approve")
    blank = [a for a in store.get(job_id)["answers"] if not a["value"]]
    assert blank and all(a["source"] == "cleared" for a in blank)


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
    assert job["status"] == "approved" and job["approved_hash"] == plan_hash(job["answers"], file_hash(resume), job["key"])


def test_busy_database_keeps_your_typing(web, put, store, monkeypatch):
    job_id = put()
    data = {**web.form(job_id).data, "a1": "Essay"}

    def busy(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(store, "approve", busy)
    res = web.post(job_id, data, "approve")
    assert res.status_code == 503 and Form(res.get_data(as_text=True), "save").data["a1"] == "Essay"


def test_nothing_saved_means_nothing_remembered(web, put, store, monkeypatch):
    job_id = put()
    data = {**web.form(job_id).data, "a1": "Essay", "r1": "all"}

    def busy(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(store, "move", busy)
    assert web.post(job_id, data, "save").status_code == 503 and store.saved() == {}


@pytest.mark.parametrize("broken", ["save_answer", "list"])
def test_trouble_after_approving_does_not_hide_that_it_was_approved(web, put, store, monkeypatch, broken):
    job_id = put()
    data = {**web.form(job_id).data, "a1": "Essay", "r1": "all"}

    def busy(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    with monkeypatch.context() as m:
        m.setattr(store, broken, busy)
        assert web.post(job_id, data, "approve").status_code == 302
    page = web.text()
    assert "Approved: Acme" in page and "could not be used for other applications" in page


def test_a_page_waits_only_so_long_for_another_program(web, put, store, monkeypatch):
    monkeypatch.setattr("applybot.web.PATIENCE", 0.1)
    job_id = put()
    token = web.form(job_id, "move").data
    other = sqlite3.connect(store.path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    res = web.post(job_id, token, "skip", "move")
    other.close()
    assert res.status_code == 503 and "Another program" in res.get_data(as_text=True)


def test_a_file_only_you_can_add_does_not_stop_approval(web, put, store):
    job_id = put("ready", [q("Transcript", "file"), q("Resume", "file", "résumé")])
    page = web.text(f"/job/{job_id}")
    assert "You add this file yourself" in page and "You add Transcript and press submit there" in page
    assert "Approve and open the form" in page and "Approve and send" not in page
    web.post(job_id, web.form(job_id).data, "approve")
    assert store.get(job_id)["status"] == "approved"


def test_long_answers(web, put, store):
    job_id = put()
    essay = "Ünïcode words " * 14_000  # about 200 KB
    web.post(job_id, {**web.form(job_id).data, "a1": essay}, "approve")
    assert store.get(job_id)["answers"][1]["value"] == essay.strip()


def test_broken_characters_do_not_break_the_page(web, put):
    assert web.get(f"/job/{put(answers=[q('Half an emoji ' + chr(0xd83d))])}").status_code == 200


# -- remembering -------------------------------------------------------------

def test_an_answer_that_names_the_company_is_not_remembered_for_others(web, put, store):
    mine, other = put("questions", [q("Why us", "textarea")], company="Initech"), put("questions", [q("Why us", "textarea")], company="Globex")
    page = web.post(mine, {**web.form(mine).data, "a0": "I love Initech.", "r0": "all"}, "save")
    assert "names Initech" in web.text(page.location)
    assert store.saved() == {"initech|why us": "I love Initech."} and store.get(other)["status"] == "questions"


def test_a_waiting_job_can_be_read_next(web, put, store):
    waits = [put("new", [], source="feed", posted_at=1e9 - i) for i in range(2)]
    web.post(waits[1], web.form(waits[1], "move").data, "next", "move")
    assert store.next("new")["id"] == waits[1] and "next" not in web.form(waits[1], "move").buttons


def test_consent_and_unreadable_questions_cannot_be_remembered(web, put, store):
    answers = [q("I agree to the terms", "checkbox"), q("(question with no label, see the preview)"),
               q("Employer"), q("Employer", n=1), q("Fine")]
    job_id = put("questions", answers)
    data = web.form(job_id).data
    assert [k for k in data if k.startswith("r")] == ["r4"]
    web.post(job_id, {**data, "a0": "yes", **{f"a{i}": "x" for i in (1, 2, 3, 4)}, **{f"r{i}": "all" for i in range(5)}}, "save")
    assert store.saved() == {"*|fine": "x"}


@pytest.mark.parametrize("consent", [
    q("Do you consent to our processing of your data?", "combobox", options=["I consent"]),
    q("I certify this is true", "select", options=["Yes", "No"]), q("Data notice", "checkboxes", options=["Read it"]),
    q("Data notice", "radio", options=["I agree", "I do not agree"]), q("Do you authorize us to run a background check?"),
    q("May we contact you by text message?", "buttons", options=["Yes", "No"]), q("Electronic signature"),
    q("Do you accept the terms and conditions?", "select", options=["Yes", "No"]), q("I have read the Privacy Policy"),
])
def test_consent_is_never_remembered_however_it_is_drawn(web, put, store, consent):
    job_id = put("questions", [consent])
    data = web.form(job_id).data
    assert "r0" not in data
    web.post(job_id, {**data, "a0": (consent["options"] or ["Yes"])[0], "r0": "all"}, "save")
    assert store.get(job_id)["answers"][0]["value"] and store.saved() == {}


@pytest.mark.parametrize("label", ["Are you legally authorized to work in the United States?", "Are you bound by a non-compete agreement?",
                                   "Why us?", "Do you have experience with contract terms?"])
def test_other_questions_can_be_remembered(web, put, label):
    assert "r0" in web.form(put("questions", [q(label, "select", options=["Yes", "No"])])).data


def test_a_consent_remembered_before_can_be_forgotten(web, put, store):
    store.save_answer("*|i certify this is true", "Yes")
    job_id = put(answers=[q("I certify this is true", "select", "Yes", ["Yes", "No"], source="saved")])
    page = web.text(f"/job/{job_id}")
    assert "Forget" in page and "every company" not in page
    web.post(job_id, {**web.form(job_id).data, "r0": "forget"}, "save")
    assert store.saved() == {}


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
    def look_up(store, link, company):
        if "a.example" in link.apply_url:
            raise OSError("no network")
        return link, True
    monkeypatch.setattr(finder, "resolve_board", look_up)
    token = Form(web.text(), "/add").data["token"]
    links = "https://a.example/jobs?gh_jid=777 hello https://job-boards.greenhouse.io/acme/jobs/1"
    monkeypatch.setattr(finder, "describe", lambda link: None)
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
    assert store.counts() == {"yours": 120} and "120 jobs added under Apply by hand" in page and "reads the form" not in page
    page = web.client.post("/add", data=dict(token=token, links="no " * 30), base_url=web.base).get_data(as_text=True)
    assert page.count("not a web link") == 5 and "25 more were not added" in page


def test_page_opened_before_a_restart_still_works(cfg, web, put, store):
    job_id = put()
    data = {**web.form(job_id).data, "a1": "My essay"}
    web.client.application = create(cfg, store)  # the same browser, with the same cookie
    assert web.client.post(f"/job/{job_id}/save", data={**data, "do": "save"}, base_url=web.base).status_code == 302
    assert store.get(job_id)["answers"][1]["value"] == "My essay"


# -- the list ----------------------------------------------------------------

def test_every_job_is_on_the_list_and_says_where_it_stands(web, put):
    for status in STATUSES:
        put(status, company=f"Co-{status}")
    page = web.text()
    assert all(f"Co-{s}<" in page for s in STATUSES)


def test_the_list_says_when_it_is_cut_short(web, store):
    with store.db() as db:
        db.executemany("INSERT INTO jobs (key, ats, company, title, url, apply_url, source, found_at, updated_at, status)"
                       " VALUES (?, 'x', ?, 't', 'u', 'u', 'you', 1, ?, 'questions')",
                       [(f"k{i}", f"Co-{i}.", i) for i in range(250)])
    page = web.text()
    assert "Co-249." in page and "Co-0." not in page and "first 200" in page
    link = re.search(r'href="([^"]*all[^"]*)"', page)[1]
    page = web.text(link)
    assert page.count('href="/job/') == 250 and "first 200" not in page
    assert "all=1" in page.split("<script")[1]  # the self-refresh keeps showing all


def section(page, name):
    """One part of the list, or "" when it is not there."""
    found = re.search(rf'<(section|details) id="{name.replace(" ", "-")}">(.*?)</\1>', page, re.S)
    return found[2] if found else ""


def test_the_list_says_how_much_work_each_job_is(web, put):
    now = time.time()
    put("questions", [q("Fine", value="x")] + [q(f"Q{i}") for i in range(3)], company="Three")
    put("questions", [q("Fine", value="x"), q("Langs", "checkboxes", [], ["C"]), q("Maybe", required=False)], company="One")
    put("ready", company="Easy", posted_at=now - 6 * 86400, location="Austin, TX; Boston, MA; Provo, UT; Remote")
    page = web.text()
    part = section(page, "Needs your answers")
    assert part.index("One<") < part.index("1 to answer") < part.index("Three<") < part.index("3 to answer")
    assert "Austin, TX; Boston, MA and 2 more · posted 6 days ago" in page
    assert page.index("Easy<") < page.index("One<") and "<title>(3) Applications</title>" in page


def test_a_job_by_hand_stays_in_view_only_when_there_is_something_to_say(web, put):
    put("yours", [], company="Plain", note=BY_HAND, url="https://x.example/plain")
    put("yours", [], company="Later", note=finder.LATER)
    put("yours", company="Window", note="Filled in and waiting in the browser window.")
    page = web.text()
    plain = section(page, "Apply by hand")
    assert "Plain<" in plain and 'href="https://x.example/plain"' in plain and BY_HAND not in page
    assert "Skip" in plain and "Skip" not in section(page, "Finish by hand")  # it would close the filled-in window
    assert "Window<" in section(page, "Finish by hand") and "waiting in the browser window" in page
    assert "Later<" in section(page, "Waiting to be read")
    assert "<details" in page.split('id="Apply-by-hand"')[0][-12:] and "<title>(1) " in page


@pytest.mark.parametrize("do, status", [("skip", "skipped"), ("done", "submitted")])
def test_a_job_applybot_never_touched_goes_back_where_it_was(web, put, store, do, status):
    job_id = put("yours", [], ats="workday", note=BY_HAND)
    web.post(job_id, web.form(job_id, "move").data, do, "move")
    job = store.get(job_id)
    assert (job["status"], job["submitted_at"]) == (status, None) and "may already have been sent" not in job["note"]
    web.post(job_id, web.form(job_id, "move").data, {"skip": "restore", "done": "undo"}[do], "move")
    assert (store.get(job_id)["status"], store.get(job_id)["note"]) == ("yours", BY_HAND)


def test_other_roles_at_the_company(web, put):
    job_id = put(company="Acme", title="This one")
    waiting = put("questions", company="ACME", title="Waiting")
    assert "already applied" not in web.text(f"/job/{job_id}")
    put("approved", company="acme", title="Approved one")
    put("skipped", company="Acme", title="Skipped one")
    page = web.text(f"/job/{job_id}")
    assert "already applied to Acme or approved a role there" in page and "Approved one (approved" in page
    assert f'href="/job/{waiting}">Waiting</a>' in page and "Skipped one" not in page


@pytest.mark.parametrize("hours, says", [(-5, "today"), (0, "today"), (24, "yesterday"), (50, "days ago"), (None, "")])
def test_age(hours, says):
    assert says in ago(None if hours is None else midnight() + 3600 - hours * 3600)
    assert ago(midnight() - 1) == "posted yesterday" and ago(midnight()) == "posted today"


def test_a_remembered_answer_reaches_every_waiting_job(web, put, store):
    for _ in range(205):
        put("questions", [q("Fine")])
    job_id = put("questions", [q("Fine")])
    web.post(job_id, {**web.form(job_id).data, "a0": "x", "r0": "all"}, "save")
    assert store.counts() == {"ready": 206}


def test_list_says_when_a_daily_limit_holds_things_up(cfg, web, put):
    cfg.settings["max_submitted_per_day"] = 1
    put("submitted", submitted_at=__import__("time").time())
    assert "limit" not in web.text()
    put("approved")
    assert "limit" in web.text()


def test_the_list_says_when_the_forms_of_a_site_stopped_working(web, put):
    broken = "not working"
    for _ in range(3):
        put("failed", ats="ashby", site_failed=True)
    for _ in range(4):  # nobody's fault, or yours
        put("failed", ats="ashby")
        put("skipped", ats="ashby")
    assert broken not in web.text()
    put("check", ats="ashby")
    assert "Ashby forms are not working" in web.text() and web.text().count(broken) == 1
    put("ready", ats="ashby")
    assert broken in web.text()  # 4 of the last 5
    put("ready", ats="ashby")
    assert broken not in web.text()


def test_an_open_page_asks_only_whether_its_job_changed(web, put, store, monkeypatch):
    """It asks every 4 seconds. Looking up your earlier answers again each time took 0.1 s with 5,000 jobs."""
    job_id = put("questions", [q("Why?", "textarea")])
    monkeypatch.setattr(store, "earlier", None)
    seen = f'id="live" data-seen="{store.get(job_id)["updated_at"]}"'
    assert seen in web.text(f"/job/{job_id}?live=1") and web.get("/job/99?live=1").status_code == 404


def test_the_list_shows_what_the_worker_has_to_say(cfg, store):
    app, base = create(cfg, store, lambda: ["Trouble since 03:12: <the disk is full>"]), f"http://localhost:{cfg.settings['port']}"
    said = visitor(app, store, base).get("/", base_url=base).get_data(as_text=True)
    assert "Trouble since 03:12: &lt;the disk is full&gt;" in said.split('id="live"')[1]


@pytest.mark.parametrize("label, want", [
    ("Why us? (max 500 characters)", (500, "characters")), ("In 200 words or less, why?", (200, "words")),
    ("Describe a project (100-200 words)", (200, "words")), ("Up to 1,500 characters", (1500, "characters")),
    ("150 – 250 words", (250, "words")), ("Max 1 page", None), ("At least 100 words", None),
    ("minimum 50 words, maximum 300 words", (300, "words")), ("Write 3 words that describe you", (3, "words")),
    ("250-word limit", (250, "words")), ("What are your 2027 plans?", None), ("Minimum of 100 words", None),
    ("No less than 100 words", None), ("Write no fewer than 100 words", None), ("More than 50 words please", None),
    ("Minimum length: 100 words", None), ("Over 100 words", None), ("100 words or longer", None), ("Max 2.000 characters", (2000, "characters")),
    ("No more than 50 words", (50, "words")), ("Less than 100 words", (100, "words")), ("Not over 100 words", (100, "words")),
    ("No longer than 100 words", (100, "words")), ("Must not exceed 80 words", (80, "words")), ("Between 100 and 200 words", (200, "words")),
    ("No minimum GPA. Max 90 words", (90, "words")), ("In 1.5 pages or 300 words", (300, "words")), ("500 character limit", (500, "characters")), ("limit 300 chars", (300, "characters")),
])
def test_limit_in_a_question(label, want):
    assert limit(label) == want


@pytest.mark.parametrize("piece", ["111,", "1", "1 word at least "])
def test_a_very_long_question_does_not_hold_up_the_page(piece):
    start = time.monotonic()
    limit(piece * (20_000 // len(piece)))
    assert time.monotonic() - start < 1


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
        page.clock.install()
        page.base, page.stop_server = f"http://localhost:{cfg.settings['port']}", server.shutdown
        page.goto(f"{page.base}/?key={store.meta('page_token')}")
        yield page
        browser.close()
    server.shutdown()
    server.server_close()


def look_again(page):
    """The page asks every few seconds whether something changed. Skip that wait."""
    page.clock.fast_forward(5000)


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
    look_again(live)
    live.get_by_role("link", name="Newco").wait_for()
    box = live.get_by_label("Paste job links")
    assert box.input_value() == "https://half.typed" and box.evaluate("el => el === document.activeElement")
    live.get_by_role("link", name="Newco").focus()
    put("questions", company="Third")
    look_again(live)
    live.get_by_role("link", name="Third").wait_for()
    assert "Newco" in live.evaluate("document.activeElement.textContent")
    assert live.errors == []


def rows(live):
    return live.locator("#Needs-your-answers li:visible")


def test_skipping_from_the_list_keeps_your_place(live, put, store):
    ids = [put("questions", company=f"Co{i:02}", posted_at=1e9 - i) for i in range(40)]
    live.goto(live.base)
    live.get_by_label("Paste job links").fill("https://half.typed")
    live.get_by_role("button", name="Skip: Co20,").scroll_into_view_if_needed()
    before = live.evaluate("scrollY")
    for n in (20, 21, 22):
        live.get_by_role("button", name=f"Skip: Co{n},").click()
    live.get_by_text("Skipped: Co22").wait_for()
    assert before > 500 and abs(live.evaluate("scrollY") - before) < 5
    assert {i for i in ids if store.get(i)["status"] == "skipped"} == set(ids[20:23])
    live.wait_for_function("document.title === '(37) Applications'")  # it comes with the next look at the list
    assert rows(live).count() == 37
    assert live.get_by_label("Paste job links").input_value() == "https://half.typed"
    live.get_by_role("button", name="Undo").click()
    live.get_by_role("button", name="Skip: Co22,").wait_for()
    assert store.get(ids[22])["status"] == "questions"
    live.goto(live.base)
    assert live.get_by_text("Skipped: Co").count() == 0  # nothing left over for the next page
    assert live.errors == []


def test_skipping_with_the_keyboard_moves_to_the_next_row(live, put, store):
    ids = [put("questions", company=f"Co{i}", posted_at=1e9 - i) for i in range(4)]
    live.goto(live.base)
    live.get_by_role("button", name="Skip: Co1,").focus()
    live.keyboard.press("Enter")
    live.get_by_text("Skipped: Co1").wait_for()
    live.wait_for_function("document.activeElement.ariaLabel?.startsWith('Skip: Co2,')")
    live.keyboard.press("Enter")
    live.get_by_text("Skipped: Co2").wait_for()
    live.keyboard.press("Enter")  # the last one, so the row before it is next
    live.get_by_text("Skipped: Co3").wait_for()
    assert "Co0" in live.evaluate("document.activeElement.ariaLabel")
    assert [store.get(i)["status"] for i in ids] == ["questions", "skipped", "skipped", "skipped"]


def test_a_refused_skip_brings_the_row_back(live, put, store):
    job_id = put("questions", company="Moved")
    live.goto(live.base)
    store.move(job_id, "questions", note="Changed meanwhile")  # the page still shows the older version
    live.get_by_role("button", name="Skip: Moved").click()
    live.get_by_text("Nothing was changed").wait_for()
    rows(live).filter(has_text="Changed meanwhile").wait_for()
    store_was = live.locator("#live").inner_html()
    live.route("**/move*", lambda r: r.fulfill(status=403, content_type="text/html", body="x"))
    live.get_by_role("button", name="Skip: Moved").click()  # and also when the list itself has not changed
    live.get_by_text("did not work").wait_for()
    assert rows(live).count() == 1 and live.locator("#live").inner_html() == store_was
    live.unroute("**/move*")
    live.stop_server()
    live.route("**/*", lambda r: r.abort())
    live.get_by_role("button", name="Skip: Moved").click()
    live.get_by_text("Applybot is not running").wait_for()
    assert rows(live).count() == 1 and store.get(job_id)["status"] == "questions"


def test_new_rows_above_do_not_push_the_list_away(live, put):
    for i in range(30):
        put("questions", company=f"Co{i:02}", posted_at=1e9 - i)
    live.goto(live.base)
    live.locator("details").evaluate_all("all => all.forEach(d => d.open = true)")
    row = live.get_by_role("link", name="Co20")
    row.scroll_into_view_if_needed()
    was = row.bounding_box()["y"]
    put("ready", company="Fresh")
    live.get_by_role("link", name="Fresh").wait_for(timeout=9000)
    assert abs(row.bounding_box()["y"] - was) < 3


def test_a_new_row_does_not_move_another_job_under_the_mouse(live, put):
    for i in range(20):
        put("questions", company=f"Co{i:02}", posted_at=1e9 - i)
    live.goto(live.base)
    at = live.get_by_role("button", name="Skip: Co03,").bounding_box()
    live.mouse.move(at["x"] + 5, at["y"] + 5)
    put("ready", company="Fresh")
    look_again(live)
    live.get_by_role("link", name="Fresh").wait_for()
    assert "Co03" in live.evaluate("([x, y]) => document.elementFromPoint(x, y).ariaLabel", [at["x"] + 5, at["y"] + 5])


def test_an_open_job_says_when_it_changed_or_applybot_stopped(live, put, store):
    job_id = put()
    live.goto(f"{live.base}/job/{job_id}")
    live.get_by_role("textbox", name="Why us").fill("My essay")
    store.move(job_id, "ready", note="x")
    look_again(live)
    live.get_by_text("changed since you opened it").wait_for()
    live.stop_server()
    look_again(live)
    live.get_by_text("Applybot is not running").wait_for()
    live.get_by_role("button", name="Approve").click()  # would lose the essay to a browser error page
    assert live.get_by_role("textbox", name="Why us").input_value() == "My essay"


@pytest.mark.parametrize("status", ["new", "approved", "skipped"])
def test_the_page_keeps_its_promise_that_nothing_you_type_is_lost(live, put, store, status):
    job_id = put()
    live.goto(f"{live.base}/job/{job_id}")
    live.get_by_role("textbox", name="Why us").fill("My long essay")
    force(store, job_id, status)
    look_again(live)
    live.get_by_text("Nothing you type is lost").wait_for()
    live.get_by_role("button", name="Save, do not send").click()
    live.get_by_text("My long essay").wait_for()
    store.move(job_id, "ready")  # moving on by itself would take the essay away again
    look_again(live)
    live.get_by_text("changed again").wait_for()
    assert live.get_by_text("My long essay").is_visible()


def test_a_job_page_moves_on_by_itself(live, put, store):
    job_id = put("approved")
    live.goto(f"{live.base}/job/{job_id}")
    store.move(job_id, "submitted")
    look_again(live)
    live.get_by_text("Submitted", exact=False).first.wait_for()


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


# -- what the posting says, and what you wrote before ----------------------------

ESSAY = "I like how Initech Robotics tests its arms in the open, and I built a small one myself last summer."


def test_the_posting_is_quoted_above_the_questions(web, put):
    said = "Rising juniors only, graduating in 2028. This position is ineligible for visa sponsorship."
    page = web.text(f"/job/{put(posting=f'About us{EVIL}{chr(10)}{said}')}")
    assert page.index("The posting says") < page.index("ineligible for visa sponsorship.") < page.index("The whole posting") < page.index("First name")
    assert "It can miss some" in page and "Year of study or graduation:" in page and EVIL not in page
    assert "found no sentence" in web.text(f"/job/{put(posting='We build things.')}")
    assert "The posting says" not in web.text(f"/job/{put()}")
    done = web.text(f"/job/{put('submitted', posting=said)}")  # nothing left to decide
    assert "The posting says" not in done and "The whole posting" in done
    assert "The posting says" in web.text(f"/job/{put('yours', [], posting=said)}")


def test_earlier_long_answers_are_offered_under_an_empty_box(web, put, store):
    essay = lambda text, source="you": dict(q("Why us", "textarea", text), source=source)
    first = put("submitted", [essay(ESSAY)], company="Initech Robotics")
    put("submitted", [essay(ESSAY), q("Bio", "textarea", "Not typed by you. " * 9)], company="Globex")  # newer, the same words
    put("skipped", [essay("Short."), essay(EVIL * 3), dict(q("City", "select", "x" * 99, ["x" * 99]), source="you")], company="Hooli")
    assert [e["company"] for e in store.earlier(0)] == ["Hooli", "Globex"] and store.earlier(0, most=1)[0]["company"] == "Hooli"
    page = web.text(f"/job/{put()}")
    assert "Your earlier answers (2)" in page and EVIL not in page and "Not typed by you" not in page
    assert "Your earlier answers" not in web.text(f"/job/{put(answers=[essay('Mine already')])}")
    assert "Your earlier answers" not in web.text(f"/job/{put('submitted')}")
    assert store.earlier(first)[1]["text"] == ESSAY


@pytest.mark.parametrize("company, text, warned", [
    ("Initech Robotics", ESSAY, True), ("Initech, Inc.", ESSAY, True), ("initechrobotics", ESSAY, True),
    ("Robotics Research Inc", ESSAY.replace("Initech ", ""), True), ("Globex", ESSAY, False), ("Smart Tech Labs", ESSAY, False),
])
def test_an_earlier_answer_that_names_the_other_company(web, put, company, text, warned):
    put("submitted", [dict(q("Why us", "textarea", text), source="you")], company=company)
    assert (f"This text names {company}" in web.text(f"/job/{put()}")) == warned
    assert "This text names" not in web.text(f"/job/{put(company=company)}")
    put("submitted", [dict(q("Why us", "textarea", text), source="you")], company="Hooli")  # sent there unchanged
    assert (f"This text names {company}" in web.text(f"/job/{put()}")) == warned


def test_an_earlier_answer_goes_in_the_box_and_is_not_saved(live, put, store):
    put("submitted", [dict(q("Why us", "textarea", ESSAY + "\n\nBye"), source="you")], company="Initech")
    job_id = put(answers=[q("Why us (40 words max)", "textarea")])
    live.goto(f"{live.base}/job/{job_id}")
    box = live.get_by_role("textbox", name="Why us")
    assert not live.get_by_role("button", name="Put this in the box").is_visible()
    live.get_by_text("Your earlier answers (1)").click()
    live.get_by_role("button", name="Put this in the box").click()
    assert box.input_value() == ESSAY + "\n\nBye" and live.get_by_text(f"{len(ESSAY.split()) + 1} of 40 words").is_visible()
    box.fill("My own words")
    live.get_by_role("button", name="Put this in the box").click()
    assert box.input_value() == "My own words\n\n" + ESSAY + "\n\nBye"  # what you typed is never replaced
    assert store.get(job_id)["answers"][0]["value"] is None and store.get(job_id)["status"] == "ready"
    assert live.errors == []


def test_a_long_posting_fits_a_phone(live, put):
    live.set_viewport_size({"width": 360, "height": 800})
    word = "W" * 300
    put("submitted", [dict(q(word, "textarea", ESSAY + word), source="you")], company=word)
    live.goto(f"{live.base}/job/{put(posting=f'Must be authorized to work in {word}.{chr(10)}' + word * 9)}")
    for summary in live.locator(".earlier summary").all():
        summary.click()
    assert live.evaluate("document.documentElement.scrollWidth") <= 360
