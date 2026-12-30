import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from applybot import cli, config, form, worker
from applybot.links import Link
from applybot.store import STATUS, Store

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


@pytest.fixture(autouse=True)
def quick_pages(monkeypatch):
    """Local pages are ready at once. Real ones need the pauses."""
    monkeypatch.setattr(worker, "SETTLE", 100)
    monkeypatch.setattr(form, "LOOK", 100)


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
