"""Practice run on a real form. Presses the real Submit button, but nothing is sent to the employer.

Every request that could write anything is caught, recorded, and answered with a stand-in. Anything
this module does not recognize as a plain read is treated as a write, so new site behaviour is blocked
by default.
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

from . import finder
from .answers import missing
from .config import Config
from .store import Store, file_hash, plan_hash

# The bot check has nothing to check here. This stand-in exists only inside a rehearsal.
BOT_CHECK = """(() => { const g = {ready: f => f && f(), execute: async () => 'rehearsal', render: () => 0,
  getResponse: () => 'rehearsal', reset() {}}; window.grecaptcha = {...g, enterprise: g};
  const cb = new URL(document.currentScript.src).searchParams.get('onload'); if (cb && window[cb]) window[cb](); })()"""
# Two holes a request filter cannot see are closed inside the page: connections that workers, WebRTC and
# streams make on their own, and messages sent while a page is closing (sendBeacon, keepalive, fetchLater).
# Greenhouse also waits for its upload to report 100%, which a caught upload never does by itself.
PAGE_SETUP = """(() => {
  for (const name of ['Worker', 'SharedWorker', 'WebTransport', 'RTCPeerConnection', 'webkitRTCPeerConnection',
                      'WebSocketStream', 'fetchLater'])
    Object.defineProperty(window, name, {get: () => undefined, set() {}, configurable: false});
  let closing = false;
  addEventListener('pagehide', () => { closing = true; }, true);
  const {fetch} = window, {send} = XMLHttpRequest.prototype, never = new Promise(() => {});
  window.fetch = async (what, how) => closing ? never : fetch(new Request(what, {...how, keepalive: false}));
  Object.defineProperty(Navigator.prototype, 'sendBeacon', {value: (url, body) => {
    window.fetch(url, {method: 'POST', body, mode: 'no-cors'}).catch(() => 0); return true; }});
  XMLHttpRequest.prototype.send = function (...args) {
    if (closing) return;
    this.addEventListener('load', () => this.upload.dispatchEvent(
      new ProgressEvent('progress', {lengthComputable: true, loaded: 1, total: 1})));
    return send.apply(this, args);
  };
})()"""
UPLOAD_KEY = "rehearsal/not-uploaded"
S3_REPLY = f'<?xml version="1.0"?><PostResponse><Location>https://rehearsal.invalid/x</Location><Key>{UPLOAD_KEY}</Key></PostResponse>'


def is_read(method: str, url: str, body: bytes) -> bool:
    parts = urlparse(url)
    if method in ("GET", "HEAD", "OPTIONS"):
        # GraphQL can also be sent in the address, and an email checker is told your address.
        return not {"query", "extensions"} & {k for k, _ in parse_qsl(parts.query, keep_blank_values=True)} \
            and "email-address-validator" not in url
    # Ashby loads its forms with GraphQL queries sent as POST. Mutations are writes.
    if method == "POST" and parts.scheme == "https" and parts.hostname == "jobs.ashbyhq.com":
        try:
            sent = json.loads(body)
            return isinstance(sent, dict) and set(sent) <= {"operationName", "variables", "query"} \
                and re.match(r"\s*query\b", sent["query"]) is not None \
                and not re.search(r"\b(mutation|subscription)\b", sent["query"])
        except (ValueError, KeyError, TypeError):
            return False
    return False


class Guard:
    """Attach to a browser context before any page opens."""

    def __init__(self):
        self.caught: list[dict] = []
        self.postings: list = []           # replies that hold an Ashby form
        self.forms: dict[str, dict] = {}   # those forms, with what has been filled in so far
        self.upload_name = ""
        self.private: set[str] = set()     # your name, email and so on, in lower case

    def attach(self, context) -> None:
        context.add_init_script(PAGE_SETUP)
        context.route("**/*", self._handle)
        context.route_web_socket("**/*", lambda ws: ws.close())
        context.on("response", lambda r: self.postings.append(r) if r.url.endswith("op=ApiJobPosting") else None)

    @staticmethod
    def _first_load(r) -> bool:
        """The page we opened ourselves, as opposed to a pop-up, a frame, or a form sending us elsewhere."""
        try:
            frame = r.frame
            return frame.parent_frame is None and frame.url in ("", "about:blank") and frame.page.opener() is None
        except Exception:  # a pop-up that is only just opening
            return False

    def _handle(self, route) -> None:
        r = route.request
        body = r.post_data_buffer or b""
        if re.search(r"recaptcha|hcaptcha", r.url):
            if r.resource_type == "script":
                return route.fulfill(status=200, content_type="application/javascript", body=BOT_CHECK)
            return route.abort()
        if is_read(r.method, r.url, body) and not self._tells(r.url):
            if r.is_navigation_request() and not self._first_load(r):
                return route.fulfill(status=200, content_type="text/html", body="<p>Rehearsal: the page moved on.</p>")
            return route.fallback()
        self.caught.append(dict(method=r.method, url=r.url, type=r.headers.get("content-type", ""),
                                body=body.decode("utf-8", "replace")))
        cors = {"access-control-allow-origin": r.headers.get("origin", "*"), "access-control-allow-credentials": "true"}
        if (urlparse(r.url).hostname or "").endswith("amazonaws.com"):
            return route.fulfill(status=201, content_type="application/xml", body=S3_REPLY, headers=cors)
        return route.fulfill(status=200, content_type="application/json", body=json.dumps(self._reply(r.url, body)),
                             headers=cors)

    def _tells(self, url: str) -> bool:
        """An address can carry what was typed as well: /autosave?name=Sam."""
        return any(v.strip().lower() in self.private for _, v in parse_qsl(urlparse(url).query))

    def _reply(self, url: str, body: bytes) -> dict:
        """What the site itself would answer, so the page carries on as it would for real."""
        try:
            sent = json.loads(body) if urlparse(url).hostname == "jobs.ashbyhq.com" else {}
            name, given = sent["operationName"], sent["variables"]
            if name == "ApiCreateFileUploadHandle":
                self.upload_name = given["filename"]
                return {"data": {"fileUploadHandle": dict(
                    handle=UPLOAD_KEY, url="https://jobs.ashbyhq.com/rehearsal-upload", fields={},
                    __typename="FileUploadHandle")}}
            if name in ("ApiSetFormValue", "ApiSetFormValueToFile"):
                form = self._form(given["formRenderIdentifier"])
                for entry in (e for section in form["sections"] for e in section["fieldEntries"]):
                    if entry["field"]["path"] == given["path"]:
                        entry["fieldValue"] = (
                            dict(__typename="JSONBox", value=given["value"]) if name == "ApiSetFormValue" else
                            dict(__typename="File", id=UPLOAD_KEY, filename=self.upload_name))
                return {"data": {name[3].lower() + name[4:]: form}}
            if name.startswith("ApiSubmit"):
                done = dict(__typename="FormSubmitSuccess", _=True)
                result = dict(__typename="FormSubmitResults", applicationFormResult=done, messages=None,
                              surveyFormResults=[done for _ in given.get("surveyIdentifiers") or []])
                return {"data": {"submitMultipleFormsAction": result, "submitApplicationFormAction": result}}
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        return {}

    def _form(self, form_id: str) -> dict:
        while self.postings:
            posting = self.postings.pop(0).json()["data"]["jobPosting"]
            for form in [posting["applicationForm"], *(posting["surveyForms"] or [])]:
                self.forms[form["id"]] = form
        return self.forms[form_id]

    def application(self) -> list[dict]:
        """The caught requests that carry the application itself, without uploads and page analytics.

        Ashby saves each answer as it is typed, and its final request only names the saved form."""
        return [c for c in self.caught if re.search(r"ApiSubmit|ApiSetFormValue|/jobs/\d+|/applications?\b", c["url"])]


def sample(answer: dict):
    """A stand-in for a question you have not answered. Only ever used in a rehearsal."""
    label = answer["label"]
    if answer["kind"] == "checkbox":
        return "yes"
    if answer["kind"] == "checkboxes":
        return answer["options"][:1]
    if answer["options"] or answer.get("offers"):
        return (answer["options"] or answer["offers"])[0]
    if answer["kind"] == "number":
        return "2025" if re.search(r"\byear\b(?!s)", label, re.I) else "3"
    if answer["kind"] == "date":
        return "2027-06-01"
    if answer["kind"] == "combobox":  # a search box, for schools or places
        if re.search(r"school|universit|college", label, re.I):
            return "Stanford University"
        return "California" if re.search(r"\bstate\b", label, re.I) else "San Francisco, California"
    if re.search(r"\byear$|how many|number of", label, re.I):
        return "2025"
    return "https://example.com" if re.search(r"url|link|website|github|portfolio", label, re.I) else "Sample answer"


def run(cfg: Config, url: str) -> dict:
    """Read, fill and submit one job inside the guard. Uses a throwaway queue, never your real one."""
    from .worker import Worker

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        private = Config(Path(folder), cfg.profile, cfg.answers, cfg.settings)
        for entry in cfg.profile.get("resumes") or []:  # keep relative résumé paths working
            entry_path = Path(entry["path"]).expanduser()
            entry["path"] = str(entry_path if entry_path.is_absolute() else cfg.home / entry_path)
        store, guard = Store(Path(folder) / "rehearsal.db"), Guard()
        job_id, note = finder.add_link(store, url)
        with Worker(private, store, headless=True, guard=guard) as worker:
            status = worker.prepare(store.get(job_id))
            job = store.get(job_id)
            report = dict(company=job["company"], title=job["title"], url=url, prepared=status, note=job["note"],
                          asked=[a["label"] for a in missing(job["answers"])])
            if status in ("ready", "questions"):
                for _ in range(3):  # a sample answer can reveal a follow-up question
                    answers = job["answers"]
                    for a in missing(answers):
                        if a["kind"] != "file":
                            a["value"], a["source"] = sample(a), "sample"
                    store.move(job_id, "approved", answers=answers,
                               approved_hash=plan_hash(answers, file_hash(job["resume"])))
                    guard.caught.clear()  # reading the form also tries to save answers
                    report["result"] = worker.submit(store.get(job_id))
                    job = store.get(job_id)
                    if report["result"] == "new":
                        worker.prepare(job)
                        job = store.get(job_id)
                    elif report["result"] not in ("questions", "ready"):
                        break
                report["note"] = job["note"]
            report["answers"] = [{k: a[k] for k in ("label", "kind", "required", "value", "source")} for a in job["answers"]]
            report["would_send"] = guard.application()
            report["other_blocked"] = sorted({f"{c['method']} {urlparse(c['url']).hostname}" for c in guard.caught
                                              if c not in report["would_send"]})
        return report
