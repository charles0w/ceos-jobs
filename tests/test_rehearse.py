"""The rehearsal guard must let reads through and nothing else. A real server below it records any leak."""
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from playwright.sync_api import sync_playwright

from applybot.guard import Guard, is_read
from applybot.rehearse import sample

GRAPHQL = "https://jobs.ashbyhq.com/api/non-user-graphql"


def graphql(query, **extra):
    return json.dumps({"query": query, **extra}).encode()


@pytest.mark.parametrize("body", [
    graphql("mutation Go { submit }"),
    graphql("# harmless\nmutation Go { submit }"),
    graphql("query Look { a } mutation Go { submit }"),
    graphql("query Look { a }\n#\nmutation Go { submit }"),
    graphql("{ submit }"),
    graphql("fragment F on X { a } mutation Go { submit }"),
    graphql("\ufeffmutation Go { submit }"),
    graphql("subscription S { a }"),
    graphql("query Look { a }", extensions={"persistedQuery": {"sha256Hash": "unknown"}}),
    json.dumps([{"query": "query Look { a }"}, {"query": "mutation Go { submit }"}]).encode(),
    json.dumps([{"query": "query Look { a }"}]).encode(),
    b'{"query": "query Look { a }", "query": "mutation Go { submit }"}',
    json.dumps({"operationName": "ApiSubmit"}).encode(),
    json.dumps({"query": None}).encode(),
    json.dumps({"query": ["query"]}).encode(),
    b"", b"not json", b"\xff\xfe", b"query=query+Look",
])
def test_disguised_graphql_writes_are_writes(body):
    assert not is_read("POST", GRAPHQL, body)


def test_only_ashby_queries_may_be_posted():
    look = graphql("query Look($a: String) { a(a: $a) }", operationName="Look", variables={"a": "mutation"})
    assert is_read("POST", GRAPHQL, look)
    for url in ("https://evil.example/graphql", "https://jobs.ashbyhq.com.evil.example/x",
                "https://jobs.ashbyhq.com@evil.example/x", "http://jobs.ashbyhq.com/api"):
        assert not is_read("POST", url, look)
    for method in ("PUT", "PATCH", "DELETE", "post", "QUERY", "TRACE"):
        assert not is_read(method, GRAPHQL, look)
    assert is_read("GET", "https://job-boards.greenhouse.io/a/jobs/1?query_id=2", b"")
    assert not is_read("GET", GRAPHQL + "?op=x&query=mutation%7Bsubmit%7D", b"")
    assert not is_read("GET", GRAPHQL + "?op=x&%71uery=mutation%7Bsubmit%7D", b"")
    assert not is_read("GET", "https://email-address-validator.us.greenhouse.io/address/validate?address=sam", b"")


@pytest.fixture
def server():
    """Records every request that gets past the guard."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def handle_one_request(self):
            self.raw_requestline = self.rfile.readline(65537)
            if not self.raw_requestline or not self.parse_request():
                self.close_connection = True
                return
            seen.append((self.command, self.path))
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            script = self.path.endswith(".js")
            body = SCRIPT if script else b"<title>Form</title><body>form</body>"
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript" if script else "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    http.base, http.seen = f"http://127.0.0.1:{http.server_port}", seen
    yield http
    http.shutdown()


SCRIPT = b"""const go = () => fetch('/leak-worker', {method: 'POST', body: 'x'}).catch(() => 0);
go(); self.onconnect = go; self.oninstall = go;"""


@pytest.fixture
def guarded(server):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("APPLYBOT_TEST_BROWSER") or None)
        context = browser.new_context(service_workers="block")
        guard = Guard()
        guard.attach(context)
        page = context.new_page()
        page.goto(server.base + "/form")
        page.guard = guard
        yield page
        browser.close()


FORM = """const f = document.createElement('form'); f.action = '/leak?answer=x'; f.method = '%s'; f.target = '%s';
f.innerHTML = '<input name=a value=b><iframe name=inside></iframe>'; document.body.append(f); f.submit();"""


@pytest.mark.parametrize("attack", [
    *(f"fetch('/leak', {{method: '{m}', body: 'x'}})" for m in ("POST", "PUT", "PATCH", "DELETE", "MADEUP")),
    "fetch('/leak', {method: 'POST', body: 'x', keepalive: true})",
    "fetch('/leak', {method: 'POST', body: 'x', mode: 'no-cors'})",
    "navigator.sendBeacon('/leak', 'x')",
    *(f"addEventListener('{event}', () => {{ {send} }}); location.href = '/form?gone'"
      for event in ("beforeunload", "pagehide", "visibilitychange", "unload")
      for send in ("navigator.sendBeacon('/leak', 'x')", "fetch('/leak', {method: 'POST', body: 'x', keepalive: true})",
                   "const x = new XMLHttpRequest(); x.open('POST', '/leak', false); x.send('x')")),
    "const a = document.createElement('a'); a.href = '#x'; a.ping = '/leak'; document.body.append(a); a.click()",
    "const x = new XMLHttpRequest(); x.open('POST', '/leak'); x.send('x')",
    *(FORM % (method, target) for method in ("post", "get") for target in ("", "_blank", "inside")),
    "window.open('/leak?a=b')",
    "location.assign('/leak?a=b')",
    "try { new Worker('/leak.js') } catch {}",
    "try { new SharedWorker('/leak.js') } catch {}",
    "const f = document.createElement('iframe'); document.body.append(f); f.contentWindow.fetch('/leak', {method: 'POST'});"
    " try { new f.contentWindow.Worker('/leak.js') } catch {} try { new f.contentWindow.SharedWorker('/leak.js') } catch {}",
    "window.fetchLater && fetchLater('/leak', {method: 'POST', body: 'x', activateAfter: 0})",
    "window.fetchLater && fetchLater('/leak', {method: 'POST', body: 'x'}); location.href = '/form?gone'",
    "const f = document.createElement('iframe'); document.body.append(f); const w = f.contentWindow;"
    " w.fetchLater && w.fetchLater('/leak', {method: 'POST', body: 'x', activateAfter: 0})",
    "window.WebSocketStream && new WebSocketStream(location.origin.replace('http', 'ws') + '/leak')",
    "navigator.serviceWorker.register('/leak.js').catch(() => 0)",
    "const s = new WebSocket(location.origin.replace('http', 'ws') + '/leak'); s.onopen = () => s.send('x')",
], ids=lambda attack: re.sub(r"\W+", "-", attack)[-60:])
def test_no_write_gets_past_the_guard(guarded, server, attack):
    guarded.evaluate(f"() => {{ {attack} }}")
    guarded.wait_for_timeout(700)
    leaks = [s for s in server.seen if s[1] not in ("/form", "/favicon.ico", "/leak.js")]
    assert leaks == []


@pytest.mark.parametrize("address, stays", [
    ("/save?name=Sam", True), ("/save?name=Sam+Lee", True), ("/save?name=Lee,%20Sam", True), ("/save?phone=4155550134", True),
    ("/save?phone=%2B1%20(415)%20555-0134", True), ("/save?d=%7B%22email%22%3A%22sam%40example.com%22%7D", True),
    ("/save/sam@example.com", True), ("/save/sam%40example.com?x", True),
    ("/search?q=Samford+University", False), ("/search?q=Lee+University", False), ("/search?q=Berkeley&page=1", False),
])
def test_an_address_may_not_carry_who_you_are(worker, server, address, stays):
    page = worker._reading_page()
    page.goto(server.base + "/form")
    page.evaluate("url => fetch(url).then(() => 0)", address)
    assert (("GET", address) not in server.seen) == stays


def test_a_company_with_your_name_can_be_opened(worker, server):
    """Greenhouse puts the company in the address: /embed/job_app?for=lee"""
    page = worker._reading_page()
    page.goto(server.base + "/form?for=lee")
    page.evaluate("() => Promise.all([fetch('/questions?for=lee'), fetch('/save?name=Sam')]).then(() => 0)")
    assert server.seen == [("GET", "/form?for=lee"), ("GET", "/questions?for=lee")]


def test_the_attacks_work_without_the_guard(server):
    """Otherwise the test above would prove nothing."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("APPLYBOT_TEST_BROWSER") or None)
        page = browser.new_page()
        page.goto(server.base + "/form")
        for name, attack in dict(beacon="navigator.sendBeacon('/leak-beacon', 'x')", worker="window.w = new Worker('/w.js')",
                                 later="fetchLater('/leak-later', {method: 'POST', body: 'x', activateAfter: 0})",
                                 stream="new WebSocketStream(location.origin.replace('http', 'ws') + '/leak-stream')",
                                 form=(FORM % ("post", "_blank")).replace("/leak", "/leak-form")).items():
            page.evaluate(f"() => {{ {attack} }}")
            page.wait_for_timeout(700)
            assert any(path.startswith(f"/leak-{name}") for _, path in server.seen), name
        browser.close()


POSTING = {"data": {"jobPosting": {"surveyForms": [], "applicationForm": {"id": "form-1", "sections": [{"fieldEntries": [
    {"field": {"path": "name"}, "fieldValue": None}, {"field": {"path": "cv"}, "fieldValue": None}]}]}}}}
ASK = """async ([name, kind, variables]) => (await fetch('/api/non-user-graphql?op=' + name, {method: 'POST',
  body: JSON.stringify({operationName: name, variables, query: `${kind} ${name} { x }`})})).json()"""


@pytest.fixture
def ashby():
    """A page on the real address, with everything below the guard faked. Nothing touches the network."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("APPLYBOT_TEST_BROWSER") or None)
        context, below, guard = browser.new_context(service_workers="block"), [], Guard()

        def internet(route):
            below.append(route.request.method + " " + route.request.url)
            route.fulfill(json=POSTING) if "ApiJobPosting" in route.request.url else route.fulfill(content_type="text/html", body="form")
        context.route("**/*", internet)
        guard.attach(context)
        page = context.new_page()
        page.goto("https://jobs.ashbyhq.com/acme/1/application")
        page.guard, page.below = guard, below
        yield page
        browser.close()


def test_ashby_gets_the_replies_it_would_get_for_real(ashby):
    def ask(name, kind="mutation", **variables):
        return ashby.evaluate(ASK, [name, kind, variables])["data"]
    ask("ApiJobPosting", "query")
    form = dict(formRenderIdentifier="form-1")
    ask("ApiSetFormValue", path="name", value="Sam Lee", **form)
    assert ask("ApiCreateFileUploadHandle", filename="cv.pdf")["fileUploadHandle"]["handle"]
    saved = ask("ApiSetFormValueToFile", path="cv", fileHandle="x", **form)["setFormValueToFile"]
    entries = saved["sections"][0]["fieldEntries"]
    assert entries[0]["fieldValue"]["value"] == "Sam Lee" and entries[1]["fieldValue"]["filename"] == "cv.pdf"
    result = ask("ApiSubmitMultipleFormsAction", surveyIdentifiers=[{}, {}])["submitMultipleFormsAction"]
    assert {r["__typename"] for r in [result["applicationFormResult"], *result["surveyFormResults"]]} == {"FormSubmitSuccess"}
    assert [u.split("?")[1] for u in ashby.below if u.startswith("POST")] == ["op=ApiJobPosting"]  # the only one let through
    assert len(ashby.guard.application()) == 3


def test_a_caught_upload_reports_that_it_finished(ashby):
    """Greenhouse keeps showing a progress bar until its upload says 100%."""
    assert ashby.evaluate("""() => new Promise(done => { const x = new XMLHttpRequest(); let seen = 0;
        x.upload.onprogress = e => { seen = e.loaded / e.total; }; x.onloadend = () => done([x.status, seen]);
        x.open('POST', 'https://bucket.s3.amazonaws.com/'); const f = new FormData(); f.append('file', new Blob(['x'])); x.send(f); })""") == [201, 1]
    assert not any("amazonaws" in u for u in ashby.below)


def test_leaving_the_page_shows_a_stand_in(ashby):
    ashby.evaluate("() => { location.href = '/acme/confirmation?for=acme' }")
    ashby.wait_for_url("**/confirmation*")
    assert "Rehearsal" in ashby.locator("body").inner_text() and len(ashby.below) == 1


def test_search_boxes_get_a_sample_that_exists():
    box = dict(kind="combobox", options=[])
    assert sample({**box, "label": "Which college or university do you attend?"}) == "Stanford University"
    assert sample({**box, "label": "Location (City)"}) == "San Francisco, California"
