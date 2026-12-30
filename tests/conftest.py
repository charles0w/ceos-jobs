import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from applybot import cli, config, form, net, postings, worker as working
from applybot.links import Link
from applybot.store import STATUS, Store, file_hash, plan_hash
from applybot.web import create

from pages import HEAD

connect = net._connect


def only_here(scheme, netloc):
    """Tests never ask a real site. Not a fixture, because a search can outlive its test, in its own thread."""
    if netloc.split(":")[0] not in ("127.0.0.1", "localhost"):
        raise OSError("no network in tests")
    return connect(scheme, netloc)


net._connect = only_here
FIXTURES = Path(__file__).parent / "fixtures"

PROFILE = {
    "identity": dict(first_name="Sam", last_name="Lee", email="sam@example.com", phone="(415) 555-0134",
                     linkedin="linkedin.com/in/sam", city="Berkeley", state="California", state_code="CA",
                     zip=94704, country="United States"),
    "work": dict(us_authorized=True, us_citizen=True, needs_sponsorship=False, over_18=True),
    "education": dict(school="University of California, Berkeley", degree=["Bachelor's Degree", "Bachelor's"],
                      major=["Computer Science"], gpa=3.8, graduation=["May 2028", "Spring 2028"],
                      graduation_month="May", graduation_year=2028, gpa_scale=4.0, enrolled=True),
    "availability": dict(relocate=True, in_person=True),
    "past_employers": ["Initech Capital"],
    "how_heard": ["Company website", "Other"],
    "self_id": {},
    "resumes": [{"path": "resume.pdf"}],
}


def force(store, job_id, status, **fields):
    """Put a job in any state, past the rules, to test what happens from there."""
    return store._update(job_id, tuple(STATUS), None, {**fields, "status": status})


def instead_of_sleeping(monkeypatch, do):
    """Only where the loop waits. Threads left over from other tests sleep too."""
    monkeypatch.setattr(cli, "time", SimpleNamespace(**{**vars(time), "sleep": do}))


def visitor(app, store, base):
    """A browser that has opened the link from the terminal."""
    client = app.test_client()
    assert client.get(f"/?key={store.meta('page_token')}", base_url=base).status_code == 302
    return client


def approve(store, job_id, **by_label):
    job = store.get(job_id)
    for a in job["answers"]:
        if a["label"] in by_label:
            a["value"], a["source"] = by_label[a["label"]], "you"
        if not a["value"]:
            a["source"] = "cleared"  # as the review page does
    force(store, job_id, "approved", answers=job["answers"], approved_hash=plan_hash(job["answers"], file_hash(job["resume"]), job["key"]))


@pytest.fixture(autouse=True)
def quick_pages(monkeypatch, request):
    """Local pages are ready at once, real ones need the waits. Tests about timing, and one of each kind of
    form from start to end, keep them: @pytest.mark.real_waits."""
    if not request.node.get_closest_marker("real_waits"):
        monkeypatch.setattr(working, "SETTLE", 100)
        for name, ms in dict(LOOK=100, LIST=200, KEY=0, SEARCH=50, LEAVE=100).items():
            monkeypatch.setattr(form, name, ms)


@pytest.fixture(autouse=True)
def no_postings(monkeypatch):
    """Preparing a job asks the site for the posting's text. The tests never ask a real one."""
    def offline(url, etag=None):
        raise OSError("no network in tests")
    monkeypatch.setattr(postings, "fetch", offline)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLYBOT_HOME", str(tmp_path / "home"))
    config.init()
    home = config.home()
    (home / "profile.yaml").write_text(yaml.safe_dump(PROFILE), encoding="utf-8")
    settings = yaml.safe_load((home / "settings.yaml").read_text(encoding="utf-8"))
    (home / "settings.yaml").write_text(yaml.safe_dump({**settings, "browser_channel": "",
                                                        "browser_path": os.environ.get("APPLYBOT_TEST_BROWSER", "")}))
    (home / "resume.pdf").write_bytes(b"%PDF-1.4 test")
    return config.load()


@pytest.fixture
def store(cfg):
    return Store(cfg.home / "applybot.db")


@pytest.fixture
def site():
    """A local stand-in for the application sites. Records what was submitted."""
    received = []
    pages = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            name = self.path.split("?")[0].strip("/")
            if name == "favicon.ico":
                self.send_error(404)
                return
            body = pages.get(name) or (FIXTURES / name).read_text(encoding="utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.base, server.received, server.pages = f"http://127.0.0.1:{server.server_port}", received, pages
    yield server
    server.shutdown()


@pytest.fixture
def add(store, site):
    def _add(page: str, ats: str, location="New York, NY", company="Acme"):
        url = f"{site.base}/{page}"
        return store.add(Link(ats, "acme", "1", url, url), company=company, title="Software Engineer Intern",
                         url=url, source="you", location=location)
    return _add


@pytest.fixture
def worker(cfg, store):
    with working.Worker(cfg, store, headless=True) as w:
        yield w


@pytest.fixture
def try_form(worker, store, add, site):
    """Prepare a page, fill in what you would answer, approve, submit. Returns the job and what was sent."""
    def run(html, ats="greenhouse", step=worker.submit, **answers):
        site.pages["page.html"] = HEAD + html
        job_id = add(f"page.html?{len(store.list('new', 'yours', 'check', 'submitted', 'failed'))}", ats)
        worker.prepare(store.get(job_id))
        run.prepared = store.get(job_id)
        assert site.received == run.already, "something was sent before approval"
        if run.prepared["status"] in ("ready", "questions"):
            approve(store, job_id, **answers)
            step(store.get(job_id))
            run.already = list(site.received)
        return store.get(job_id)
    run.already = []
    run.sent = lambda: [r for r in site.received if "op" not in r]
    return run


@pytest.fixture
def client(cfg, store):
    base = f"http://localhost:{cfg.settings['port']}"
    client = visitor(create(cfg, store), store, base)
    page = client.get("/", base_url=base).get_data(as_text=True)
    token = page.split('name="token" value="')[1].split('"')[0]

    def post(path, **data):
        return client.post(path, data={"token": token, **data}, base_url=base)
    post.raw, post.base = client, base
    return post
