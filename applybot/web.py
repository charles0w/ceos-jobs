"""The review page. Only reachable from this computer."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import re
import secrets
import sqlite3
import threading
import time
from collections import Counter, defaultdict, deque
from pathlib import Path

from flask import Flask, abort, g, jsonify, make_response, redirect, render_template, request, send_file, url_for
from werkzeug.exceptions import HTTPException, InternalServerError

from . import finder, links, log, postings
from .answers import LONGEST, accept, as_list, files_to_add, missing, norm
from .config import Config
from .names import same_company
from .plan import may_read, refresh_waiting, without_question
from .store import BY_HAND, MAYBE_SENT, STATUS, Store, file_hash, midnight

EDITABLE = ("ready", "questions")
# Button: (label, where it leads, from where). Nothing here can interrupt a job that is being sent.
# None leads back to where its answers stand, so that nothing you typed is lost.
MOVES = {
    "next": ("Read this form next", "new", ("new",)),
    "edit": ("Stop, let me change it", None, ("approved",)),
    "retry": ("Read the form again", "new", ("failed", *EDITABLE)),
    "done": ("I applied myself", "submitted", ("yours", "check", "failed", *EDITABLE)),
    "undo": ("I did not apply, undo", None, ("submitted",)),
    "retry_unsent": ("It was not sent, start over", "new", ("check", "yours")),
    "restore": ("Bring it back", None, ("skipped",)),
    "skip": ("Skip this job", "skipped", ("new", "approved", "yours", "failed", "check", *EDITABLE)),
}
UNDO = {"skip": "restore", "done": "undo"}
SAID_SO = "You said you applied yourself."
PATIENCE = 15  # seconds a page waits for another program to let go of applybot's file
BUSY = "Another program is using applybot's file, so nothing was changed. Go back and try again in a moment."
# Agreeing to something, in whatever words and however the box is drawn.
CONSENT = re.compile(
    r"\b(consent|agree|certify|attest|acknowledge?ment|acknowledge|affirm|declare|authori[sz]e|opt[- ]?(in|out)|signature|sign|"
    r"accept|confirm|i understand|have read|(may|can) we|privacy (policy|notice)|terms (and|&|of))\b", re.I)
ERRORS = {
    401: "Open the link that applybot shows in its terminal window. It holds the key to this page.",
    403: "This page is out of date or was opened from somewhere else. Open the link in the terminal window again.",
    404: "There is nothing here.",
    413: "That was too much text to save.",
}
CHANGED = "This application changed since you opened it. Nothing was sent. Check it again, then approve."


def limit(label: str) -> tuple[int, str] | None:
    """The longest answer a question allows, when it says so: "(max 200 words)" gives (200, "words")."""
    if len(label) > LONGEST:
        return None
    for m in re.finditer(r"(\d{1,3}(?:[.,]\d{3})+|\d+)[\s-]*(word|char)(?:acter)?s?\b", label, re.I):
        least = re.search(r"\b(at least|(no|not) (less|fewer|shorter) than|min(imum)?\b[^\d.,;!?]*|must exceed|"
                          r"(?<!no )(?<!not )(over|(more|longer|greater) than))\W*(of )?$", label[:m.start()], re.I) \
            or re.match(r"\s*(min\b|minimum|at (least|minimum)|or (more|longer))", label[m.end():], re.I)
        if not least:
            return int(re.sub(r"\D", "", m[1])), "words" if m[2].lower() == "word" else "characters"
    return None


def input_type(answer: dict) -> str:
    # A date box shows nothing at all for text that is not a date, which would hide the answer.
    return "date" if answer["kind"] == "date" and re.fullmatch(r"(\d{4}-\d\d-\d\d)?", answer["value"] or "") else "text"


def memorable(answers: list[dict]) -> set[str]:
    """Questions whose answer may be reused. Consent is given each time, and a question that
    has no text, or appears twice on the form, cannot be told apart next time."""
    times = Counter(norm(a["label"]) for a in answers)
    return {a["key"] for a in answers if a["kind"] not in ("file", "checkbox") and len(a["options"]) != 1
            and not CONSENT.search(f"{a['label']} {a.get('help', '')}") and not any(re.match(r"(yes\W+)?i (agree|consent|accept|certify|acknowledge|"
                                                                    r"understand|confirm)\b", o, re.I) for o in a["options"])
            and not a["label"].startswith("(question with no label") and times[norm(a["label"])] == 1}


def names_company(text: str, company: str) -> bool:
    return any(same_company(word, company) for word in set(re.findall(r"[A-Z0-9][\w&.-]*", text)))


def alike(answers: list[dict]) -> str:
    """Why this can never be sent: answers go to boxes by key, so two boxes with one key would get the same answer."""
    times = Counter(a["key"] for a in answers)
    if labels := [repr(a["label"]) for a in answers if times[a["key"]] > 1]:
        return (f"Applybot cannot tell these questions apart: {', '.join(labels)}. It will not send this application. "
                'Open the posting, apply there, then press "I applied myself" below.')
    return ""


def standing(item: dict) -> str:
    """Where a job belongs, judging by the answers it already has."""
    if not item["answers"]:
        return "new" if links.can_fill(item["ats"], item["board"]) else "yours"
    return "questions" if missing(item["answers"]) else "ready"


def buttons(item: dict) -> dict[str, str]:
    """The moves this job allows, with their labels. What the site confirmed cannot be undone, what you said can."""
    return {do: label for do, (label, _, origin) in MOVES.items() if item["status"] in origin
            and (do != "next" or not (item["source"] == "you" or item["note"] or item["answers"]))  # those are next already
            and (do != "undo" or item["note"].startswith(SAID_SO))
            and (do != "retry_unsent" or item["answers"])}  # nothing was filled in, so nothing can start over


def ago(posted_at: float | None) -> str:
    if not posted_at:
        return ""
    days = max(0, math.ceil((midnight() - posted_at) / 86400))
    return "posted " + ("today" if days == 0 else "yesterday" if days == 1 else f"{days} days ago")


def short(location: str) -> str:
    """Some jobs name thirty places. The job's own page has them all."""
    places = location.split("; ")
    return "; ".join(places[:2]) + (f" and {len(places) - 2} more" if len(places) > 2 else "")


def mark(value) -> str:
    """Stands for what a box held when the page was shown, so that a refused save knows what you changed."""
    values = value if isinstance(value, list) else [value or ""]
    text = json.dumps(sorted(v.replace("\r\n", "\n").strip() for v in values if v.strip()))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def typed(answer: dict, i: int):
    """What the form says for question `i`, checked. Raises ValueError when it is not one of the choices."""
    if answer["kind"] == "checkboxes":
        return accept(answer, request.form.getlist(f"a{i}"))
    if answer["kind"] == "checkbox" and request.form.get(f"a{i}", "") not in ("", "yes"):
        raise ValueError(f"{answer['label']!r} can only be ticked or not")
    return accept(answer, request.form.get(f"a{i}", "").replace("\r\n", "\n"))


def put_back(item: dict) -> tuple[list[tuple[str, str]], dict[int, str]]:
    """Put what you changed back in the boxes of `item`, without saving it. Returns what no box can take
    any more, as (question, answer), and what you chose to remember."""
    places, lost, choices = defaultdict(list), [], {}
    for i in range(len(request.form)):
        if f"k{i}" in request.form:
            places[request.form[f"k{i}"]].append(i)

    for n, a in enumerate(item["answers"]):
        if a["kind"] == "file" or not places[a["key"]]:
            continue
        i = places[a["key"]].pop(0)
        choices[n] = request.form.get(f"r{i}", "")
        yours = request.form.getlist(f"a{i}")
        cleared = mark(yours) == mark(None)
        if mark(yours) in (request.form.get(f"was{i}"), mark(a["value"])):
            continue
        try:
            value = typed(a, i) if item["status"] in EDITABLE else None
        except ValueError:
            value = None
        if value or (cleared and item["status"] in EDITABLE):
            a["value"], a["source"] = value, "you" if value else "cleared"
        if not cleared and mark(value) != mark(yours):
            lost.append((a["label"], ", ".join(yours)))
    for key, rest in places.items():
        for i in rest:
            yours = request.form.getlist(f"a{i}")
            if mark(yours) not in (request.form.get(f"was{i}"), mark(None)):
                lost.append((key.rsplit("#", 1)[0], ", ".join(yours)))
    return lost, choices


def same(given: str, secret: str) -> bool:
    return secrets.compare_digest(given.encode("utf-8", "replace"), secret.encode())


def create(cfg: Config, store: Store, notes=list, once: str = "") -> Flask:
    """`notes` gives more to say at the top of the list. `once` is a key that opens the page a single time."""
    app = Flask(__name__, template_folder="templates", static_folder=None)
    serve = app.wsgi_app

    def patient(environ, start_response):
        with store.patience(PATIENCE):
            return serve(environ, start_response)
    app.wsgi_app = patient
    # Kept between runs, so a page left open over a restart can still be saved.
    token = store.meta("page_token")
    if not token:
        token = secrets.token_urlsafe(32)
        store.set_meta("page_token", token)
    port, unused = cfg.settings["port"], {once} - {""}
    cookie = f"applybot_{port}"  # a browser sends the cookies of one port to all the others
    allowed = {h + end for h in ("127.0.0.1", "localhost") for end in ([f":{port}"] + ([""] if int(port) == 80 else []))}
    messages: deque[str] = deque(maxlen=20)  # shown once, on the next page
    one_at_a_time = threading.Lock()  # around every read-then-write of a job, including the ones a save fills in
    logging.getLogger("werkzeug").setLevel(logging.WARNING)  # the page refreshes itself; do not log each one

    @app.before_request
    def only_this_page():
        # Any website can send requests to localhost. The host check and the token make sure
        # that an approval can only come from this page.
        g.nonce = secrets.token_urlsafe(16)
        if request.host not in allowed:
            abort(403)
        # And other accounts on this computer can open the page too. The key keeps them out.
        if key := request.args.get("key"):
            if same(key, token) or key in unused:
                unused.discard(key)
                answer = redirect(url_for("index"))  # so that the key does not stay in the address
                answer.set_cookie(cookie, token, max_age=365 * 86400, httponly=True, samesite="Strict")
                return answer
        if not same(request.cookies.get(cookie, ""), token):
            abort(401)
        if request.method == "POST" and not same(request.form.get("token", ""), token):
            abort(403)

    @app.after_request
    def protect(response):
        response.headers.update({
            "Cache-Control": "no-store",
            "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{g.nonce}'; style-src 'nonce-{g.nonce}'; "
                                       "img-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; "
                                       "frame-ancestors 'none'",
            "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin",
            "Cross-Origin-Resource-Policy": "same-origin", "Cross-Origin-Opener-Policy": "same-origin",
        })
        return response

    @app.errorhandler(HTTPException)
    def error(err):
        if cause := getattr(err, "original_exception", None):
            log.trouble("review page", cause)
        text = ERRORS.get(err.code, "Something went wrong. The details are in the terminal window. "
                                    "Look at the list before you try again.")
        return page("error.html", err.code or 500, text=text, messages=[], locked=err.code == 401)

    @app.errorhandler(sqlite3.OperationalError)
    def trouble(err):
        app.logger.error("applybot.db: %s", err)
        log.trouble("review page", err)
        if getattr(err, "sqlite_errorcode", 0) & 0xff != sqlite3.SQLITE_BUSY:
            return error(InternalServerError())
        return page("error.html", 503, text=BUSY, messages=[])

    def page(template: str, code: int = 200, **values):
        if "messages" not in values:  # the self-refresh must not use up a message meant for you
            values["messages"] = [] if "live" in request.args else [messages.popleft() for _ in range(len(messages))]
        html = render_template(template, nonce=g.nonce, STATUS=STATUS, **values)
        return make_response(html.encode("utf-8", "replace"), code)

    def find(job_id: int) -> dict:
        if job_id >= 2 ** 63:  # more than SQLite can hold
            abort(404)
        return store.get(job_id) or abort(404)

    def changed_since_shown(item: dict) -> bool:
        # `seen` stands right after the token in every form, so nothing this page sends can lack it.
        return request.form.get("seen", str(item["updated_at"])) != str(item["updated_at"])

    def show(job_id: int, code: int = 200, problem: str = "", keep_typing: bool = False):
        item = find(job_id)
        was = [mark(a["value"]) for a in item["answers"]]
        lost, choices = put_back(item) if keep_typing else ([], {})
        item["unused"] = without_question(dict(item, answers=[]), item["answers"])  # not what you have put in another box since
        numbered = list(enumerate(item["answers"]))
        need = {i for i, a in numbered if missing([a])}
        earlier = store.earlier(job_id) if item["status"] in EDITABLE else []
        others = {c for e in earlier for c in e["companies"] if not same_company(c, item["company"])}
        for e in earlier:  # the text may have been written for yet another company than it was last used for
            e["names"] = " and ".join(sorted(c for c in others if names_company(e["text"], c)))
        shots = [n for n in ("preview", "after") if (cfg.home / "screenshots" / f"{job_id}-{n}.png").exists()]
        return page("job.html", code, token=token, job=item, problem=problem, shots=shots, limit=limit,
                    input_type=input_type, memorable=memorable(item["answers"]), editable=item["status"] in EDITABLE,
                    files=files_to_add(item["answers"]), assisted=item["ats"] in links.ASSISTED, web_link=re.match(r"https?://", item["url"]),
                    was=was, lost=lost, choices=choices, alike=alike(item["answers"]),
                    questions=sorted(numbered, key=lambda q: (q[0] not in need, not q[1]["required"])), need=need,
                    moves=buttons(item).items(),
                    resume=Path(item["resume"]).name if item["resume"] else "",
                    attaches=any(a["kind"] == "file" and a["value"] for a in item["answers"]),
                    previous=store.applied_to(item["company"], job_id),
                    waiting=store.applied_to(item["company"], job_id, ("ready", "questions", "new", "yours")),
                    quotes=postings.chosen(item["posting"]), earlier=earlier)

    @app.get("/")
    def index(keep: str = ""):
        counts, s, today, waiting, everything = store.counts(), cfg.settings, midnight(), notes(), "all" in request.args
        waiting += [f"{ats.title()} forms are not working. The site may have changed. Look for a newer version of applybot."
                    for ats in store.failing_sites()]
        if counts.get("approved") and store.count_since("submitted_at", today) >= s["max_submitted_per_day"]:
            waiting.append(f"Daily limit reached ({s['max_submitted_per_day']} sent). Approved applications go out after midnight.")
        read, limit = store.count_since("prepared_at", today), s["max_prepared_per_day"]
        if (job := store.next("new")) and not may_read(job, read, limit):
            waiting.append(f"Daily limit reached ({read} forms read). " + (
                           "The rest are read after midnight." if read >= limit else
                           "New postings are still read today, older ones after midnight.") + " To have one read "
                           'now, open it under "Waiting to be read" and press "Read this form next", or paste its link.')

        def group(name: str, *statuses: str, most: int = 200, also: list[dict] | tuple = ()):
            jobs = [*also, *(store.list(*statuses, limit=-1 if everything else most, brief=True) if statuses else ())]
            return name, len(also) + sum(counts.get(x, 0) for x in statuses), jobs if everything else jobs[:most]

        yours = store.list("yours", brief=True)
        by_hand, later = ([j for j in yours if j["note"] == note] for note in (BY_HAND, finder.LATER))
        # What waits for you is open, and counted in the tab's title. The rest is folded away.
        open_now = [group("Ready to approve", "ready"),
                    group("Finish by hand", also=[j for j in yours if j["note"] not in (BY_HAND, finder.LATER)]),
                    group("Check these", "check"),
                    group("Needs your answers", "questions"),
                    group("Stopped before sending", "failed")]
        folded = [group("Waiting to be read", "new", most=50, also=later),
                  group("Apply by hand", also=by_hand),
                  group("Submitted", "submitted", most=100),
                  group("Skipped", "skipped", most=50)]
        attention = sum(count for _, count, _ in open_now)
        open_now.append(group("Being sent", "submitting", "approved"))
        return page("index.html", token=token, keep=keep, waiting=waiting, everything=everything, attention=attention,
                    ago=ago, short=short, groups=[(*x, False) for x in open_now if x[1]] + [(*x, True) for x in folded if x[1]])

    @app.post("/add")
    def add():
        added, by_hand, failed = 0, 0, []
        for word in request.form.get("links", "").split():
            try:
                job_id, message = finder.add_link(store, word)
            except ValueError as err:
                failed.append((word, str(err)))
            except Exception as err:  # one site being down must not lose the other links
                failed.append((word, f"{word}: could not be added ({type(err).__name__}). Check your connection and try again."))
            else:
                if message == "added":
                    if store.get(job_id)["note"] == BY_HAND:
                        by_hand += 1
                    else:
                        added += 1
                else:
                    messages.append(f"{word}: {message}")
        if added:
            messages.append(f"{added} job{'s' if added > 1 else ''} added. Applybot reads the form first, "
                            "then asks you here. Nothing is sent before you approve.")
        if by_hand:
            messages.append(f"{by_hand} job{'s' if by_hand > 1 else ''} added under Apply by hand. "
                            "Applybot can't fill in the forms of these sites.")
        messages.extend(text for _, text in failed[:5])
        if len(failed) > 5:
            messages.append(f"{len(failed) - 5} more were not added either.")
        # What did not work stays in the box, so you can fix it or press Add again.
        return index(keep="\n".join(word for word, _ in failed)) if failed else redirect(url_for("index"))

    @app.get("/favicon.ico")
    def favicon():
        return "", 204

    @app.get("/job/<int:job_id>")
    def job(job_id: int):
        if "live" in request.args:  # an open page asks every few seconds, and only whether its job changed
            return f'<div id="live" data-seen="{find(job_id)["updated_at"]}"></div>'
        return show(job_id)

    # A refused save or link leaves its own address in the browser. Opening that again must lead somewhere.
    app.get("/job/<int:job_id>/save", endpoint="old_save")(lambda job_id: redirect(url_for("job", job_id=job_id)))
    app.get("/job/<int:job_id>/move", endpoint="old_move")(lambda job_id: redirect(url_for("job", job_id=job_id)))
    app.get("/add", endpoint="old_add")(lambda: redirect(url_for("index")))

    @app.get("/shot/<int:job_id>/<name>")
    def shot(job_id: int, name: str):
        if name not in ("preview", "after"):
            abort(404)
        path = cfg.home / "screenshots" / f"{job_id}-{name}.png"
        return send_file(path) if path.exists() else abort(404)

    @app.post("/job/<int:job_id>/save")
    def save(job_id: int):
        with one_at_a_time:
            item, approve = find(job_id), request.form.get("do") == "approve"
            if item["status"] not in EDITABLE:
                if put_back(item)[0]:
                    return show(job_id, 409, f"Nothing was changed. This application is now: {STATUS[item['status']]}.",
                                keep_typing=True)
                if not (approve and item["status"] == "approved"):  # a double click is not news
                    messages.append(f"Nothing was changed. This application is now: {STATUS[item['status']]}.")
                return redirect(url_for("job", job_id=job_id))
            if changed_since_shown(item):
                return show(job_id, 409, CHANGED, keep_typing=True)
            before = item["answers"]
            answers = copy.deepcopy(before)
            try:
                for i, a in enumerate(answers):
                    if a["kind"] == "file":
                        continue
                    if (value := typed(a, i)) != a["value"]:
                        a["value"], a["source"] = value, "you" if value else "cleared"
                    elif approve and not value:
                        a["source"] = "cleared"  # you saw it blank and approved it, so it stays blank
            except ValueError as err:
                return show(job_id, 400, f"Nothing was saved. {err}", keep_typing=True)
            if approve and (problem := alike(answers)):
                return show(job_id, 400, f"Not approved. {problem}", keep_typing=True)
            left, change = missing(answers), dict(answers=answers)
            to = "questions" if left else "ready"
            if approve and not left:
                try:
                    resume_hash = file_hash(item["resume"] or "")
                except OSError:
                    return show(job_id, 400, f"Not approved. Your résumé is not where it was: {item['resume']}. Put it back, "
                                             "or fix profile.yaml, restart applybot and read the form again.", keep_typing=True)
                change["resume_hash"] = resume_hash
                if resume_hash == item["resume_hash"]:
                    to = "approved"
            try:
                moved = store.approve(item, answers, resume_hash, MAYBE_SENT if MAYBE_SENT in item["note"] else "") \
                    if to == "approved" else store.move(job_id, to, only_from=EDITABLE, as_of=item["updated_at"], **change)
            except sqlite3.OperationalError:
                return show(job_id, 503, "Nothing was saved, because another program is using applybot's file. "
                                         "Try again in a moment.", keep_typing=True)
            if not moved:
                return show(job_id, 409, CHANGED, keep_typing=True)
            try:
                if remember(item, answers):
                    refresh_waiting(cfg, store)
            except sqlite3.OperationalError:  # this application is safe, so say that and carry on
                messages.append("Another program is using applybot's file, so what you asked to remember "
                                "could not be used for other applications. Save it again on one of them.")
            if to == "approved":
                messages.append(f"Approved: {item['company']}, {item['title']}")
                return redirect(url_for("index"))
            if approve and not left:
                return show(job_id, 409, "Not approved yet. Your résumé file changed since this form was read. "
                                         "Make sure it is the one you want, then approve again.")
            messages.append(f"Saved, not sent. {len(left)} required answer{'s are' if len(left) > 1 else ' is'} still missing."
                            if left else "Saved, not sent. Approve it when you are ready.")
            return redirect(url_for("job", job_id=job_id))

    def remember(item: dict, answers: list[dict]) -> bool:
        """Returns whether anything was saved or forgotten, so that other applications need another look."""
        allowed_keys, changed = memorable(answers), False
        for i, a in enumerate(answers):
            company, everyone = f"{item['company'].lower()}|{norm(a['label'])}", f"*|{norm(a['label'])}"
            choice = request.form.get(f"r{i}", "")
            if choice == "forget":
                store.forget(company, everyone)
                changed = True
            elif choice in ("company", "all") and a["value"] and a["key"] in allowed_keys:
                if choice == "all" and names_company(" ".join(as_list(a["value"])), item["company"]):
                    choice = "company"
                    messages.append(f"Your answer to {a['label']!r} names {item['company']}, so it is remembered for {item['company']} only.")
                store.save_answer(company if choice == "company" else everyone, a["value"])
                changed = True
        return changed

    @app.post("/job/<int:job_id>/move")
    def move(job_id: int):
        do = request.form.get("do", "")
        if do not in MOVES:
            abort(404)
        on_the_list = "live" in request.args  # that page stays where it is and shows the outcome itself
        with one_at_a_time:
            item = find(job_id)
            to = MOVES[do][1] or standing(item)
            # Applybot had its form open. A job on any other site was never near being sent from here.
            by_hand = item["status"] == "check" or item["status"] == "yours" and bool(item["answers"])
            note = MAYBE_SENT if do != "retry_unsent" and (by_hand or MAYBE_SENT in item["note"]) else ""
            if do == "done":
                # It counts toward the daily limit only when it may have gone out through applybot.
                change = dict(note=f"{SAID_SO} {note}".strip(), submitted_at=time.time() if by_hand else None)
            else:
                change = dict(note=note or (BY_HAND if to == "yours" else ""), submitted_at=None)
            if do == "next":
                change["source"] = "you"  # as if you had pasted its link: first in line, and past the daily limit
            if do not in buttons(item) or changed_since_shown(item) \
                    or not store.move(job_id, to, only_from=MOVES[do][2], as_of=item["updated_at"], **change):
                text = f"Nothing was changed. This application is now: {STATUS[find(job_id)['status']]}."
                if on_the_list:
                    return jsonify(text=f"{item['company']}, {item['title']}: {text}"), 409
                messages.append(text)
                return redirect(url_for("job", job_id=job_id))
        text = f"{'Read next' if do == 'next' else STATUS[to]}: {item['company']}, {item['title']}"
        if on_the_list:
            return jsonify(text=text, undo=UNDO.get(do), seen=str(find(job_id)["updated_at"]))
        messages.append(text)
        return redirect(url_for("job", job_id=job_id) if to in EDITABLE else url_for("index"))

    return app
