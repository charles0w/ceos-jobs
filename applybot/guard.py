"""Decides what may leave this computer before you approve.

Every request that could write anything is caught, recorded, and answered with a stand-in. Anything
this module does not recognize as a plain read is treated as a write, so new site behaviour is blocked
by default. It protects every reading of a form, and whole applications in a rehearsal.
"""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qsl, unquote, urlparse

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


def squeeze(text: str) -> str:
    """Without what may be written differently: "(415) 555-0134" and "415+555.0134" are one phone number."""
    return re.sub(r"[^\w@]", "", unquote(text).lower())


def who_you_are(identity: dict) -> set[str]:
    """What no address may carry before you approve."""
    told = {k: str(v) for k, v in identity.items() if v}
    first, last = told.get("first_name", ""), told.get("last_name", "")
    texts = [first, last, first + last, last + first, *(told.get(k, "") for k in ("legal_name", "email", "street"))]
    phone = re.sub(r"\D", "", told.get("phone", ""))[-10:]  # sites add and drop the country code
    return {squeeze(t) for t in (*texts, phone)} - {""}


class Guard:
    """Attach to a browser context before any page opens."""

    def __init__(self):
        self.caught: list[dict] = []
        self.postings: list = []           # replies that hold an Ashby form
        self.forms: dict[str, dict] = {}   # those forms, with what has been filled in so far
        self.upload_name = ""
        self.private: set[str] = set()     # your name, email and so on: see who_you_are()
        self.opened: set[str] = set()      # the parts of the address we opened ourselves, before anything was typed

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
        ours = r.is_navigation_request() and self._first_load(r)
        if ours:
            self.opened = {squeeze(part) for part in re.split(r"[/?&=]", r.url)}
        if re.search(r"recaptcha|hcaptcha", r.url):
            if r.resource_type == "script":
                return route.fulfill(status=200, content_type="application/javascript", body=BOT_CHECK)
            return route.abort()
        if is_read(r.method, r.url, body) and not self._tells(r.url):
            if r.is_navigation_request() and not ours:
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
        """An address can carry what was typed as well: /autosave?name=Sam+Lee. A name counts only when it is all there is,
        because "Lee University" is a search, and not when the company has it too: /job_app?for=lee."""
        values = {squeeze(v) for _, v in parse_qsl(urlparse(url).query)} - self.opened
        telling = [p for p in self.private if len(p) > 6 and re.search(r"[@\d]", p)]  # email, phone, street
        return bool(values & self.private) or any(p in squeeze(url) for p in telling)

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
