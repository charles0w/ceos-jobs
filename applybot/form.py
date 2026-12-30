"""Read, fill and submit an application form in a real browser page."""
from __future__ import annotations

import json
import re
import time
from collections import Counter
from pathlib import Path

from .answers import Field, as_date, norm

SCAN = (Path(__file__).parent / "scan.js").read_text(encoding="utf-8")
# Waits in ms, which real sites need. Most tests shorten them: see quick_pages in tests/conftest.py.
LOOK = 500    # between looks at the page after pressing submit
LIST = 1000   # for a dropdown to show its choices. One that shows none is a search box
KEY = 25      # between keys typed into a search box
SEARCH = 250  # between looks at what it offers
LEAVE = 300   # for a page to react when a box is left, or a file attached
PRESS = 5000  # for the submit button to become free, for example from under a banner
OPTION = '[role="option"]:visible, .select__option:visible'
SUBMIT = re.compile(r"^\s*submit( application| your application)?\s*$", re.I)
# "Thank you for your interest" is not here: refusals say it too.
DONE_TEXT = re.compile(r"\bthank(s| you) for (applying|(submitting )?your application)|\bapplication (was |has been )?"
                       r"(successfully )?(submitted|received)|successfully submitted|we('ve| have) received your application", re.I)
NOT_YET = re.compile(r"\b(no|not|before|once|after|when|until|if|unless)\b|n't\b", re.I)  # ahead of the words above
TROUBLE = re.compile(r"\berror\b|went wrong|unfortunately|unable to|verify your email"
                     r"|(not|n't) (been |be )?(submitted|received|sent|saved|processed)", re.I)  # anywhere
DONE_URL = re.compile(r"/confirmation|/thanks\b", re.I)
DONE_BOX = ".ashby-application-form-success-container:visible"  # employers can reword the message inside
CLOSED = re.compile(r"job you are looking for is no longer open|^\s*job not found", re.I | re.M)
BLANK = (None, "", [])
# "Applications sent by bots will be rejected", and not "build automation for our internal applications".
BY_MACHINE = re.compile(r"\bautomated (job )?(application|submission|apply)|\bauto-?(apply|applied|submit)|"
                        r"\b(applications?|applicants?|applied|apply|submissions?|submitted)\b.{0,60}\b(by|from|via|through|using|with|including)\b"
                        r".{0,60}\b(bots?|automated (tools?|services?|means|systems?|software)|automation (tools?|services?|software)|scripts?)\b"
                        r"|\b(bots?|automated \w+|scripts?)\b.{0,20}\bto (apply|submit)\b", re.I)
SOFTWARE = re.compile(r"\b(test|build|develop|design|deploy|maintain|support|writ|monitor|creat)\w*\b.{0,30}\bapplications?\b", re.I)
UNWELCOME = re.compile(r"\breject|disqualif|prohibit|\b(not|never)\b.{0,25}(accept|consider|permit|allow|review|tolerat)|"
                       r"do not use|please (don't|do not)", re.I)
CODE_TEXT = re.compile(r"(security|verification) code|complete the re?captcha", re.I)
REFUSED = (".ashby-application-form-failure-container:visible, "
           ".ashby-application-form-blocked-application-container:visible")
REFUSED_TEXT = re.compile(r"we (couldn't|could not|can't|cannot|were unable to) (submit|accept|process) your application"
                          r"|application (was|has|could)(n't| not) (been |be )?(submitted|received|accepted)"
                          r"|already applied (to|for) this|no longer accepting applications"
                          r"|please try again when they're finished", re.I)
FLAGGED = ('[aria-invalid="true"]:visible, .helper-text--error:visible, [class*="validationError"]:visible,'
           ' [class*="errorsContainer"]:visible')
# Ashby stores each answer as it is typed, and Greenhouse uploads the résumé at once.
SAVES = re.compile(r"ApiSetFormValue|ApiCreateFileUpload|ApiAddManyFiles|ApiSubmitCandidate|amazonaws\.com|upload", re.I)
STORES = re.compile(r"^https://jobs\.ashbyhq\.com/")  # its last request only names the stored form
# Everything the form holds right now, as one text.
CONTENTS = """() => JSON.stringify([...document.querySelectorAll(
  'input:not([type=hidden]),select,textarea,[contenteditable=true],[aria-pressed],.select__single-value,.select__multi-value__label')]
  .filter(e => e.getClientRects().length && !/captcha|turnstile/i.test((e.name || '') + e.id))
  .map(e => /^(checkbox|radio)$/.test(e.type) ? e.checked : e.getAttribute('aria-pressed') || (e.value ?? e.textContent)))"""
PLACE = re.compile(r"\b(locat\w*|city|town|where|address|resid\w*|liv(e|ing)|based|state|country)\b", re.I)
CHALLENGE = ('iframe[src*="recaptcha"][src*="bframe"], iframe[src*="hcaptcha"][src*="challenge"],'
             ' iframe[title*="challenge" i]')


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def loose(text: str) -> str:
    """Ignore separators only: "University of California, Berkeley" is "University of California - Berkeley",
    but C++ is not C#, "< 3.0" is not "> 3.0", and "3-5" is not "3.5"."""
    return " ".join(re.findall(r"(?<!\w)-?\d+(?:[.,/-]\d+)*|\w+|[^\w\s.,:;·/'\"’‘“”()–—-]", text.lower()))


class FormError(Exception):
    """The form could not be read or filled exactly as planned. Nothing was submitted."""

    def __init__(self, text: str, offers: list[str] | None = None):
        super().__init__(text)
        self.offers = offers  # what a search box offered instead. None when that is not the problem


class Saves:
    """Watches the page store answers while the form is being filled. Create before the page opens."""

    def __init__(self, page):
        self.attached: set[str] = set()  # file questions done; Greenhouse removes the control afterwards
        self.page, self.started, self.finished, self.lost = page, 0, [], 0
        self.last = 0.0
        page.on("request", lambda r: self._note(r, "started"))
        page.on("requestfinished", lambda r: self._note(r, "finished"))
        page.on("requestfailed", lambda r: self._note(r, "lost"))

    def _note(self, r, what: str) -> None:
        if r.method in ("GET", "HEAD", "OPTIONS") or not SAVES.search(r.url):
            return
        self.last = time.monotonic()
        if what == "finished":
            self.finished.append(r)
        else:
            setattr(self, what, getattr(self, what) + 1)

    def settle(self, given: bool, timeout: float = 30) -> None:
        """Wait until everything filled in so far is stored. Raises when the site did not take something. Also when it was
        `given` something and stored nothing: then we no longer know what it would send."""
        stores = STORES.search(self.page.url)
        if not self.started and not stores:
            return
        self.last = time.monotonic()  # the last box may not have started saving yet
        end = time.monotonic() + timeout
        # Pages wait half a second after the last key before they save.
        while self.started > len(self.finished) + self.lost or time.monotonic() - self.last < 0.9:
            if time.monotonic() > end:
                raise FormError("the site is still saving your answers")
            self.page.wait_for_timeout(100)
        seen, done, lost = self.started, self.finished, self.lost
        self.started, self.finished, self.lost = 0, [], 0
        if lost or any(self._refused(r) for r in done):
            raise FormError("the site could not save one of the answers")
        if stores and given and not seen:
            raise FormError("the site did not store what was filled in, so it may have changed")

    @staticmethod
    def _refused(request) -> bool:
        response = request.response()
        if response is None or response.status >= 400:
            return True
        if "graphql" not in request.url:
            return False
        try:
            return bool(json.loads(response.body()).get("errors"))
        except Exception:
            return False  # the page moved on and the body is gone; the status said it was fine


def read(page, plan: dict[str, dict] | None = None) -> list[Field]:
    """Every question on the page, with the choices each dropdown offers. A list that had choices when `plan`
    was made gets more time to show them."""
    fields, seen = [], Counter()
    for raw in page.evaluate(SCAN):
        f = Field(**raw)
        # Counted here, by the same text the key uses: "Other:" and "Other" must not become one question.
        f.n = seen[norm(f.label)]
        seen[norm(f.label)] += 1
        if f.kind == "combobox":
            f.options = _choices(page, f, 6000 if (plan or {}).get(f.key, {}).get("options") else LIST)
            if f.options and _is_multi(page, f):
                f.kind = "checkboxes"  # a dropdown that takes several answers
        fields.append(f)
    return fields


def _choices(page, f: Field, timeout: int) -> list[str]:
    """What a dropdown offers, looked up once per control while the page is open."""
    box = page.locator(f.selector)
    known = box.get_attribute("data-applybot-choices")
    if known is None:
        known = json.dumps(_peek(page, box, timeout))
        box.evaluate("(el, v) => el.setAttribute('data-applybot-choices', v)", known)
    return json.loads(known)


def _is_multi(page, f: Field) -> bool:
    return page.locator(f.selector).first.evaluate("el => el.matches('input') && !!el.closest('.select__value-container--is-multi')")


def _open(page, box, timeout: int) -> bool:
    """Show a dropdown's choices. Ashby's lists open from the arrow button, not from the box."""
    options = page.locator(OPTION).first
    box.scroll_into_view_if_needed()
    box.click()
    arrow = box.locator("xpath=following-sibling::button")
    if arrow.count() == 1 and not page.locator(OPTION).count():
        arrow.click()
    try:
        options.wait_for(timeout=timeout)
        return True
    except Exception:
        return False


def _peek(page, box, timeout: int) -> list[str]:
    """Open a dropdown, note its choices, close it. Empty means it is a type-to-search box."""
    options = []
    if _open(page, box, timeout):
        options = [clean(t) for t in page.locator(OPTION).all_inner_texts()]
    page.keyboard.press("Escape")
    page.wait_for_timeout(60)
    # Very long lists (schools, countries) load a page at a time, so what we saw is not the full set.
    return options if len(options) < 60 else []


def fill(page, fields: list[Field], answers: list[dict], resume: dict | None, saves: Saves) -> list[str]:
    """Put the planned answers in, and return a note for each one the page did not take.

    `resume` is the approved file itself (name, mimeType, buffer), as the one on disk may have changed since.
    `resume=None` is the preview. It leaves files alone, and settles search boxes: another of your spellings
    may be the one the site knows, and when none is, the question becomes yours, with what the site offers."""
    trouble: dict[str, str] = {}
    given = {a["key"]: a for a in answers}
    plan = {a["key"]: a.get("value") for a in answers}
    has = lambda f: f.kind != "file" and plan.get(f.key) not in BLANK

    def settle(put: bool) -> None:
        try:
            saves.settle(put)
        except FormError as err:
            trouble["saving"] = str(err)

    typed = attached = False
    # Files first: some forms read the résumé and overwrite other boxes with what they found.
    for f in fields:
        if f.kind == "file" and plan.get(f.key) and resume and f.key not in saves.attached:
            _attach(page, f, resume)
            saves.attached.add(f.key)
            attached = True
    if attached:
        settle(True)  # apart from the rest, or a stored file would hide that no answer is stored
    for f in fields:
        if not has(f) or _gone(page, f):
            continue
        try:
            if _holds(page, f, plan[f.key]):
                continue
            _put(page, f, plan[f.key])
            typed = True
        except FormError as err:
            if resume is None and err.offers is not None:
                if note := _settle_search(page, f, given[f.key], err.offers):
                    trouble[f.key] = note
                plan[f.key] = given[f.key]["value"]
            else:
                trouble[f.key] = str(err)
        except Exception as err:
            trouble[f.key] = f"could not fill {f.label!r}: {str(err).splitlines()[0]}"
    if resume is None:  # you approve the site's own wording: "Berkeley, California, United States"
        for f in fields:
            if f.kind == "combobox" and not f.options and plan.get(f.key) and not _gone(page, f) and \
                    (picked := page.locator(f.selector).get_attribute("data-applybot-picked")):
                given[f.key]["value"] = plan[f.key] = picked
    # Leaving a box makes Ashby save it. If pressing submit is what leaves it, the press is ignored.
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.wait_for_timeout(LEAVE)
    settle(typed)
    wrong = check(page, fields, answers)
    return list({**wrong, **trouble}.values())


def _settle_search(page, f: Field, answer: dict, offers: list[str]) -> str:
    """The site does not know this answer. Try your other spellings, else leave it to you. Returns a note then."""
    for other in answer.get("also", []):
        try:
            _put(page, f, other)
            answer["value"] = other
            return ""
        except FormError as err:
            offers = offers or err.offers or []
    try:
        page.locator(f.selector).fill("")
        page.keyboard.press("Escape")  # or its open list covers the next questions
    except Exception:
        pass  # check() says so if something is left in the box
    tried = answer["value"]
    answer.update(value=None, source="blank", tried=tried, offers=offers[:12])
    return f"the site does not know {tried!r} for {f.label!r}"


def check(page, fields: list[Field], answers: list[dict]) -> dict[str, str]:
    """Compare every question on the page with its planned answer. Returns what is wrong, by question."""
    trouble: dict[str, str] = {}
    plan = {a["key"]: a.get("value") for a in answers}
    for f in fields:
        if f.kind == "file" or f.key not in plan or _gone(page, f):
            continue
        value = plan[f.key]
        if value in BLANK:
            if extra := _shown(page, f):
                trouble[f.key] = f"the site itself put {extra!r} in {f.label!r}, which you left blank"
        elif not _holds(page, f, value):
            trouble[f.key] = f"{f.label!r} did not keep the answer {value!r}"
        elif complaint := _complaint(page, f):
            trouble[f.key] = f"{f.label!r}: {complaint}"
    return trouble


def _gone(page, f: Field) -> bool:
    """Answering one question can take another away. The next read of the form notices that."""
    return not page.locator(f.selector).count()


def _attach(page, f: Field, resume: dict) -> None:
    page.locator(f.selector).set_input_files(resume)
    shown = page.get_by_text(resume["name"]).first
    try:
        shown.wait_for(timeout=30000)
    except Exception:
        raise FormError(f"the site did not take {resume['name']}") from None
    page.wait_for_timeout(1500 if "lever.co" in page.url else LEAVE)  # Lever fills boxes from the file


def _complaint(page, f: Field) -> str:
    """The message a site puts under an answer it does not like, for example a link that is not a link."""
    return page.locator(f.selector).first.evaluate("""el => {
        const box = el.closest('[data-field-path],.field-wrapper,.field') || el;
        const bad = [...box.querySelectorAll('[class*=validationError],.helper-text--error')].find(e => e.offsetHeight && e.textContent.trim());
        return bad ? bad.textContent.trim() : '' }""")


def _put(page, f: Field, value) -> None:
    box = page.locator(f.selector)
    if f.kind in ("text", "textarea", "number"):
        box.fill(value)
    elif f.kind == "date":
        day = as_date(value)
        if day is None:
            raise FormError(f"{f.label!r} needs a full date like 2028-05-31, not {value!r}")
        box.fill(day.isoformat() if box.get_attribute("type") == "date" else f"{day:%m/%d/%Y}")
        if box.get_attribute("type") != "date":
            page.keyboard.press("Escape")  # close the calendar, which would cover the next question
    elif f.kind == "select":
        box.select_option(label=value)
    elif f.kind == "checkbox":
        box.check(force=True)
    elif f.kind == "buttons":
        box.get_by_role("button", name=re.compile(rf"^\s*{re.escape(value)}\s*$", re.I)).click()
    elif f.kind == "checkboxes" and _is_multi(page, f):
        for one in value:
            if one not in _shown(page, f):
                _pick(page, f, box, one)
    elif f.kind in ("radio", "checkboxes"):
        for one in value if isinstance(value, list) else [value]:
            index = f.options.index(one)
            box.nth(index).check(force=True)
    elif f.kind == "combobox":
        _pick(page, f, box, value)


def _pick(page, f: Field, box, value: str) -> None:
    # Search boxes know places and schools by their first words better than by the whole answer.
    searches = [None] if f.options else list(dict.fromkeys([value.split(",")[0], value]))
    found, offers = False, []
    for typed in searches:
        if typed is None:
            found = _open(page, box, 6000)
        else:
            box.scroll_into_view_if_needed()
            box.click()
            box.fill("")
            box.press_sequentially(typed, delay=KEY)
        texts, same = [], 0
        for _ in range(24):  # search boxes keep refining for a moment
            last, texts = texts, page.locator(OPTION).all_inner_texts()
            same = same + 1 if texts == last else 0
            found = found or bool(texts)
            # Some school lists add the country and web address on lines of their own.
            names = [clean(t) if f.options else clean(t.strip().split("\n")[0]) for t in texts]
            hit = _match(names, value, whole=bool(f.options), settled=same >= 4, place=bool(PLACE.search(f.label)))
            if hit is not None and names.count(names[hit]) > 1 and len({t for t, n in zip(texts, names, strict=True) if n == names[hit]}) > 1:
                hit = None  # one name, two countries
            if hit is not None and _click_option(page, hit, texts[hit]):
                box.evaluate("(el, t) => el.setAttribute('data-applybot-picked', t)", names[hit])
                return
            if typed is not None and same >= (8 if texts else 12):  # it has had its time
                break
            page.wait_for_timeout(SEARCH)
        if typed is not None:
            offers = offers or list(dict.fromkeys(names))
    page.keyboard.press("Escape")
    raise FormError(f"{value!r} is not clearly one of the choices for {f.label!r}" if found
                    else f"no choices appeared for {f.label!r}", None if f.options else offers)


def _click_option(page, index: int, text: str) -> bool:
    """Click a choice, unless the list was redrawn since we read it."""
    try:
        option = page.locator(OPTION).nth(index).element_handle(timeout=1000)
        if option.inner_text() != text:
            return False
        option.click(timeout=5000)
        return True
    except Exception:
        if page.is_closed():
            raise
        return False


def _means(text: str, value: str) -> bool:
    """The same words, give or take the country."""
    return bool(loose(value)) and loose(re.sub(r"\s\+\d+$", "", text)) in (loose(value), loose(value) + " united states")


def _match(texts: list[str], value: str, whole: bool, settled: bool = True, place: bool = True) -> int | None:
    """Which choice is meant, or None unless exactly one fits.

    When you picked from the list itself (`whole`), only that exact text will do. Search boxes may offer
    "Berkeley, California, United States" for "Berkeley", which is only clear once the list has settled. That goes for
    places only: "Queen's University, Ontario" is not simply "Queen's University"."""
    texts, value = [clean(t) for t in texts], clean(value)
    hits = [i for i, t in enumerate(texts) if t == value]
    if not whole:
        hits = hits or [i for i, t in enumerate(texts) if _means(t, value)]
        if not hits and settled and place and loose(value):
            hits = [i for i, t in enumerate(texts) if any(loose(t[:m.start()]) == loose(value) for m in re.finditer(",", t))]
    return hits[0] if hits and len({texts[i] for i in hits}) == 1 else None


def _shown(page, f: Field) -> str | list[str]:
    """Read the control back. Trust what the page shows, not what we typed. Empty when it is blank."""
    box = page.locator(f.selector)
    if f.kind in ("text", "textarea", "number", "date"):
        return box.evaluate("el => el.value ?? el.innerText").replace("\r\n", "\n").strip()
    if f.kind == "select":
        return box.evaluate("el => el.value && el.selectedOptions.length ? el.selectedOptions[0].textContent.trim() : ''")
    if f.kind == "checkbox":
        return "yes" if box.is_checked() else ""
    if f.kind == "checkboxes" and _is_multi(page, f):
        return box.evaluate("""el => [...el.closest('.select__control').querySelectorAll('.select__multi-value__label')]
            .map(e => e.textContent.replace(/\\s+/g, ' ').trim())""")
    if f.kind in ("radio", "checkboxes"):
        return [o for i, o in enumerate(f.options) if box.nth(i).is_checked()]
    if f.kind == "buttons":
        return box.evaluate("""el => [...el.querySelectorAll('button')].filter(b =>
            b.getAttribute('aria-pressed') === 'true' || /active|selected/i.test(b.className)).map(b => b.textContent.trim()).join(', ')""")
    # Dropdown widgets show the choice next to the input, or inside it.
    return box.evaluate("""el => { const c = el.closest('.select__control,[class*=control]');
        const v = c && c.querySelector('.select__single-value,[class*=single-value],[class*=singleValue]');
        return ((v ? v.textContent : el.value) || '').trim() }""")


def _holds(page, f: Field, value) -> bool:
    shown = _shown(page, f)
    if f.kind == "date":
        return as_date(value) is not None and as_date(shown) == as_date(value)
    if f.kind == "number":
        return shown != "" and float(shown) == float(value)
    if f.kind in ("text", "textarea"):
        if re.fullmatch(r"[\d\s()+.-]{7,}", value) and page.locator(f.selector).get_attribute("type") == "tel":
            return _same_phone(shown, value)
        return shown == value.replace("\r\n", "\n").strip()
    if f.kind in ("radio", "checkboxes"):
        return set(shown) == set(value if isinstance(value, list) else [value])
    if f.kind == "checkbox":
        return shown == value
    shown = clean(shown)
    if f.kind in ("select", "buttons") or shown == clean(value):
        return shown == clean(value)
    if shown in f.options or not shown:
        return False
    if not f.options and _means(shown, value):
        return True
    # Greenhouse's country box shows only "+1" after you pick "United States +1".
    picked = page.locator(f.selector).get_attribute("data-applybot-picked") or ""
    return shown in picked and _match([picked], value, whole=bool(f.options)) == 0


def _same_phone(shown: str, value: str) -> bool:
    """Phone boxes reformat, and may add or drop the country code."""
    a, b = (re.sub(r"\D", "", x) for x in (shown, value))
    return a == b or (len(b) == 10 and a == "1" + b) or (len(a) == 10 and b == "1" + a) \
        or (value.strip().startswith("+") and len(a) >= 7 and b.endswith(a) and len(b) - len(a) <= 3)


def forbids(page) -> str:
    """The sentence in which an employer says no to automated applications, or ""."""
    for s in _sentences(page.locator("body").inner_text()):
        if BY_MACHINE.search(s) and UNWELCOME.search(s) and not SOFTWARE.search(s):
            return s
    return ""


def challenged(page) -> bool:
    frames = page.locator(CHALLENGE)
    return any(frames.nth(i).is_visible() for i in range(frames.count()))


def flagged(page) -> list[str]:
    """What the site complains about right now, in its own words."""
    out = []
    for text in page.locator(FLAGGED).all_inner_texts():
        text = re.sub(r"\s+", " ", text).strip()
        if text not in out:
            out.append(text)
    return out


def submit_button(page):
    """The button to press, checked but not pressed. A FormError means it cannot be."""
    button = page.get_by_role("button", name=SUBMIT)
    if button.count() != 1:
        raise FormError(f"expected one submit button, found {button.count()}")
    if complaints := flagged(page):
        raise FormError(f"the site already flags an answer: {'; '.join(filter(None, complaints)) or 'see the window'}")
    try:
        button.click(trial=True, timeout=PRESS)  # everything a click needs, without the click
    except Exception:
        if page.is_closed():
            raise
        raise FormError("the submit button cannot be pressed") from None
    return button


def _sentences(text: str) -> list[str]:
    return [clean(s) for s in re.split(r"\n+|(?<=[.!?])\s+", text.replace("’", "'")) if s.strip()]


def _confirms(sentence: str) -> bool:
    return any(not NOT_YET.search(sentence[:m.start()]) for m in DONE_TEXT.finditer(sentence))


def contents(page) -> str:
    return page.evaluate(CONTENTS)


def press_submit(page, button, checked: str, permit, wait_ms: int = 25000) -> tuple[str, str]:
    """Press submit once. Returns what happened, and the site's own words where it gave any.

    submitted, blocked (CAPTCHA or code), rejected (answers flagged), refused, or unclear. Also "changed": the
    form no longer held what you `checked` when the click arrived, so the click was stopped before the site saw it."""
    page.evaluate("""checked => addEventListener('click', e => { if ((%s)() !== checked) {
        e.preventDefault(); e.stopImmediatePropagation(); document.documentElement.dataset.applybotStopped = 'yes'; } },
        {capture: true, once: true})""" % CONTENTS, checked)
    # Postings often say "thank you for your application" up front, so only new sentences count.
    before, address = clean(" ".join(_sentences(page.locator("body").inner_text()))), page.url
    permit.spend()
    button.click()
    try:
        if page.evaluate("document.documentElement.dataset.applybotStopped"):
            return "changed", ""
    except Exception:
        if page.is_closed():
            raise  # otherwise the press has already led to another page
    for _ in range(wait_ms // LOOK):
        page.wait_for_timeout(LOOK)
        try:
            body = page.locator("body").inner_text(timeout=5000)
        except Exception:
            if page.is_closed():
                raise
            continue  # between two pages
        if page.locator(REFUSED).count():
            return "refused", clean(" ".join(page.locator(REFUSED).all_inner_texts()))[:300]
        if challenged(page):
            return "blocked", ""
        if (DONE_URL.search(page.url) and page.url != address) or page.locator(DONE_BOX).count():
            return "submitted", ""
        new = [s for s in _sentences(body) if s not in before]
        if said := [s for s in new if REFUSED_TEXT.search(s)]:
            return "refused", " ".join(said)[:300]
        if any(CODE_TEXT.search(s) for s in new):
            return "blocked", ""
        if any(_confirms(s) for s in new) and not any(TROUBLE.search(s) for s in new) and not button.count():
            return "submitted", ""
        if button.count() and button.first.is_enabled() and (complaints := flagged(page)):
            return "rejected", "; ".join(filter(None, complaints))[:300]
    return "unclear", ""
