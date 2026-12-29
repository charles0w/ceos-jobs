"""Practice run on a real form. Presses the real Submit button, but nothing leaves this computer.

Every request that could write anything is caught, recorded, and answered with a stand-in. Anything
this module does not recognize as a plain read is treated as a write, so new site behaviour is blocked
by default.
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from . import finder
from .answers import missing
from .config import Config
from .store import Store, file_hash, plan_hash

# The bot check has nothing to check here. This stand-in exists only inside a rehearsal.
BOT_CHECK = """(() => { const g = {ready: f => f && f(), execute: async () => 'rehearsal', render: () => 0,
  getResponse: () => 'rehearsal', reset() {}}; window.grecaptcha = {...g, enterprise: g};
  const cb = new URL(document.currentScript.src).searchParams.get('onload'); if (cb && window[cb]) window[cb](); })()"""
UPLOAD_KEY = "rehearsal/not-uploaded"
S3_REPLY = f'<?xml version="1.0"?><PostResponse><Location>https://rehearsal.invalid/x</Location><Key>{UPLOAD_KEY}</Key></PostResponse>'


def is_read(method: str, url: str, body: bytes) -> bool:
    if method in ("GET", "HEAD", "OPTIONS"):
        return True
    # Ashby loads its forms with GraphQL queries sent as POST. Mutations are writes.
    if method == "POST" and urlparse(url).hostname == "jobs.ashbyhq.com":
        try:
            sent = json.loads(body)
            return isinstance(sent, dict) and re.match(r"\s*query\b", sent["query"]) is not None \
                and not re.search(r"\b(mutation|subscription)\b", sent["query"])
        except (ValueError, KeyError, TypeError):
            return False
    return False


class Guard:
    """Attach to a browser context before any page opens."""

    def __init__(self):
        self.caught: list[dict] = []

    def attach(self, context) -> None:
        context.route("**/*", self._handle)
        context.route_web_socket("**/*", lambda ws: ws.close())

    def _handle(self, route) -> None:
        r = route.request
        body = r.post_data_buffer or b""
        if re.search(r"recaptcha|hcaptcha", r.url):
            if r.resource_type == "script":
                return route.fulfill(status=200, content_type="application/javascript", body=BOT_CHECK)
            return route.abort()
        if is_read(r.method, r.url, body):
            return route.continue_()
        self.caught.append(dict(method=r.method, url=r.url, type=r.headers.get("content-type", ""),
                                body=body.decode("utf-8", "replace")))
        host = urlparse(r.url).hostname or ""
        if host.endswith("amazonaws.com"):
            return route.fulfill(status=201, content_type="application/xml", body=S3_REPLY,
                                 headers={"access-control-allow-origin": "*"})
        if "ApiCreateFileUploadHandle" in r.url:
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"data": {
                "fileUploadHandle": dict(handle=UPLOAD_KEY, url="https://jobs.ashbyhq.com/rehearsal-upload", fields={},
                                         __typename="FileUploadHandle")}}))
        return route.fulfill(status=200, content_type="application/json", body="{}",
                             headers={"access-control-allow-origin": "*"})

    def application(self) -> list[dict]:
        """The caught requests that carry the application itself, without uploads and page analytics."""
        return [c for c in self.caught if re.search(r"ApiSubmit|/jobs/\d+|/applications?\b", c["url"])]


def sample(answer: dict):
    """A stand-in for a question you have not answered. Only ever used in a rehearsal."""
    if answer["kind"] == "checkbox":
        return "yes"
    if answer["kind"] == "checkboxes":
        return answer["options"][:1]
    if answer["options"]:
        return answer["options"][0]
    if answer["kind"] == "date":
        return "2027-06-01"
    return "https://example.com" if re.search(r"url|link|website|github|portfolio", answer["label"], re.I) else "Sample answer"


def run(cfg: Config, url: str) -> dict:
    """Read, fill and submit one job inside the guard. Uses a throwaway queue, never your real one."""
    from .worker import Worker

    with tempfile.TemporaryDirectory() as folder:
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
                    report["result"] = worker.submit(store.get(job_id))
                    job = store.get(job_id)
                    if report["result"] != "new":
                        break
                    worker.prepare(job)
                    job = store.get(job_id)
                report["note"] = job["note"]
            report["answers"] = [{k: a[k] for k in ("label", "kind", "required", "value", "source")} for a in job["answers"]]
            report["would_send"] = guard.application()
            report["other_blocked"] = sorted({f"{c['method']} {urlparse(c['url']).hostname}" for c in guard.caught
                                              if c not in report["would_send"]})
        return report
