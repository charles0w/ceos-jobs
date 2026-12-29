"""Read, fill and submit an application form in a real browser page."""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime
from pathlib import Path

from .answers import Field, norm

SCAN = (Path(__file__).parent / "scan.js").read_text()
OPTION = '[role="option"]:visible, .select__option:visible'
SUBMIT = re.compile(r"^\s*submit( application| your application)?\s*$", re.I)
DONE_TEXT = re.compile(r"thank(s| you) for (applying|your (application|interest))|application (was |has been )?"
                       r"(successfully )?(submitted|received)|successfully submitted|we('ve| have) received your application", re.I)
DONE_URL = re.compile(r"/confirmation|/thanks\b", re.I)
DONE_BOX = ".ashby-application-form-success-container:visible"  # employers can reword the message inside
CLOSED = re.compile(r"job you are looking for is no longer open|^\s*job not found", re.I | re.M)
BLANK = (None, "", [])
CODE_TEXT = re.compile(r"(security|verification) code|complete the re?captcha", re.I)
REFUSED = (".ashby-application-form-failure-container:visible, "
           ".ashby-application-form-blocked-application-container:visible")
REFUSED_TEXT = re.compile(r"we (couldn't|could not) submit your application[^\n]*|please try again when they're finished", re.I)
FLAGGED = ('[aria-invalid="true"]:visible, .helper-text--error:visible, [class*="validationError"]:visible,'
           ' [class*="errorsContainer"]:visible')
# Ashby stores each answer as it is typed, and Greenhouse uploads the résumé at once.
SAVES = re.compile(r"ApiSetFormValue|ApiCreateFileUpload|ApiAddManyFiles|ApiSubmitCandidate|amazonaws\.com|upload", re.I)
CHALLENGE = ('iframe[src*="recaptcha"][src*="bframe"], iframe[src*="hcaptcha"][src*="challenge"],'
             ' iframe[title*="challenge" i]')


def loose(text: str) -> str:
    """Ignore punctuation: "University of California, Berkeley" is "University of California - Berkeley"."""
    return " ".join(re.findall(r"\w+", text.lower()))


class FormError(Exception):
    """The form could not be read or filled exactly as planned. Nothing was submitted."""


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

    def settle(self, timeout: float = 30) -> None:
        """Wait until everything typed so far is stored. Raises when the site did not take something."""
        if not self.started and "ashbyhq.com" not in self.page.url:
            return
        self.last = time.monotonic()  # the last box may not have started saving yet
        end = time.monotonic() + timeout
        # Pages wait half a second after the last key before they save.
        while self.started > len(self.finished) + self.lost or time.monotonic() - self.last < 0.9:
            if time.monotonic() > end:
                raise FormError("the site is still saving your answers")
            self.page.wait_for_timeout(100)
        done, lost = self.finished, self.lost
        self.started, self.finished, self.lost = 0, [], 0
        if lost or any(self._refused(r) for r in done):
            raise FormError("the site could not save one of the answers")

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


def read(page) -> list[Field]:
    """Every question on the page, with the choices each dropdown offers."""
    fields = []
    for raw in page.evaluate(SCAN):
        f = Field(**raw)
        if f.kind == "combobox":
            f.options = _choices(page, f)
            if f.options and _is_multi(page, f):
                f.kind = "checkboxes"  # a dropdown that takes several answers
        fields.append(f)
    return fields


def _choices(page, f: Field) -> list[str]:
    """What a dropdown offers, looked up once per control while the page is open."""
    box = page.locator(f.selector)
    known = box.get_attribute("data-applybot-choices")
    if known is None:
        known = json.dumps(_peek(page, box))
        box.evaluate("(el, v) => el.setAttribute('data-applybot-choices', v)", known)
    return json.loads(known)


def _is_multi(page, f: Field) -> bool:
    return page.locator(f.selector).evaluate("el => el.matches('input') && !!el.closest('.select__value-container--is-multi')")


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


def _peek(page, box) -> list[str]:
    """Open a dropdown, note its choices, close it. Empty means it is a type-to-search box."""
    options = []
    if _open(page, box, 600):
        options = [re.sub(r"\s+", " ", t).strip() for t in page.locator(OPTION).all_inner_texts()]
    page.keyboard.press("Escape")
    page.wait_for_timeout(60)
    # Very long lists (schools, countries) load a page at a time, so what we saw is not the full set.
    return options if len(options) < 60 else []


def fill(page, fields: list[Field], answers: list[dict], resume: Path | None, saves: Saves) -> list[str]:
    """Put the planned answers in, and return a note for each one the page did not take.

    `resume=None` leaves files alone (used for the preview)."""
    trouble: dict[str, str] = {}
    plan = {a["key"]: a.get("value") for a in answers}
    has = lambda f: f.kind != "file" and plan.get(f.key) not in BLANK
    # Files first: some forms read the résumé and overwrite other boxes with what they found.
    for f in fields:
        if f.kind == "file" and plan.get(f.key) and resume and f.key not in saves.attached:
            _attach(page, f, resume)
            saves.attached.add(f.key)
    for f in fields:
        if not has(f) or _holds(page, f, plan[f.key]):
            continue
        try:
            _put(page, f, plan[f.key])
        except FormError as err:
            trouble[f.key] = str(err)
        except Exception as err:
            trouble[f.key] = f"could not fill {f.label!r}: {str(err).splitlines()[0]}"
    # Leaving a box makes Ashby save it. If pressing submit is what leaves it, the press is ignored.
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.wait_for_timeout(300)
    try:
        saves.settle()
    except FormError as err:
        trouble["saving"] = str(err)
    for f in fields:
        if has(f) and f.key not in trouble:
            if not _holds(page, f, plan[f.key]):
                trouble[f.key] = f"{f.label!r} did not keep the answer {plan[f.key]!r}"
            elif complaint := _complaint(page, f):
                trouble[f.key] = f"{f.label!r}: {complaint}"
        elif f.kind != "file" and f.key in plan and not has(f) and (extra := _shown(page, f)):
            trouble[f.key] = f"the site itself put {extra!r} in {f.label!r}, which you left blank"
    return list(trouble.values())


def _attach(page, f: Field, resume: Path) -> None:
    page.locator(f.selector).set_input_files(str(resume))
    shown = page.get_by_text(resume.name).first
    try:
        shown.wait_for(timeout=30000)
    except Exception:
        raise FormError(f"the site did not take {resume.name}") from None
    page.wait_for_timeout(1500 if "lever.co" in page.url else 300)  # Lever fills boxes from the file


def _complaint(page, f: Field) -> str:
    """The message a site puts under an answer it does not like, for example a link that is not a link."""
    return page.locator(f.selector).evaluate("""el => {
        const box = el.closest('[data-field-path],.field-wrapper,.field') || el;
        const bad = [...box.querySelectorAll('[class*=validationError],.helper-text--error')].find(e => e.offsetHeight && e.textContent.trim());
        return bad ? bad.textContent.trim() : '' }""")


def as_date(text: str) -> date | None:
    """A full calendar date, or None. "May 2028" is not one, and we never make up the day."""
    for style in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(str(text).strip(), style).date()
        except ValueError:
            pass
    return None


def _put(page, f: Field, value) -> None:
    box = page.locator(f.selector)
    if f.kind in ("text", "textarea"):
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
            box.locator(f"input[type={'radio' if f.kind == 'radio' else 'checkbox'}]").nth(index).check(force=True)
    elif f.kind == "combobox":
        _pick(page, f, box, value)


def _pick(page, f: Field, box, value: str) -> None:
    # Search boxes know places and schools by their first words better than by the whole answer.
    searches = [None] if f.options else list(dict.fromkeys([value.split(",")[0], value]))
    found = False
    for typed in searches:
        if typed is None:
            found = _open(page, box, 6000)
        else:
            box.scroll_into_view_if_needed()
            box.click()
            box.fill("")
            box.press_sequentially(typed, delay=25)
        for _ in range(24):  # search boxes keep refining for a moment
            texts = page.locator(OPTION).all_inner_texts()
            found = found or bool(texts)
            hit = _match(texts, value, whole=bool(f.options))
            if hit is not None:
                page.locator(OPTION).nth(hit).click()
                box.evaluate("(el, t) => el.setAttribute('data-applybot-picked', t)", texts[hit])
                return
            page.wait_for_timeout(250)
    page.keyboard.press("Escape")
    raise FormError(f"{value!r} is not clearly one of the choices for {f.label!r}" if found
                    else f"no choices appeared for {f.label!r}")


def _match(texts: list[str], value: str, whole: bool) -> int | None:
    """Which choice is meant, or None unless exactly one fits."""
    plain = [loose(re.sub(r"\s*\+\d+\s*$", "", t)) for t in texts]  # "United States +1"
    want = loose(value)
    hits = [i for i, t in enumerate(plain) if t == want]
    if not hits and not whole:
        # "Berkeley, California" may be offered as "Berkeley, California, United States".
        hits = [i for i, t in enumerate(plain) if t == want + " united states"] \
            or [i for i, t in enumerate(plain) if t.startswith(want + " ")]
    return hits[0] if hits and len({plain[i] for i in hits}) == 1 else None


def _shown(page, f: Field) -> str | list[str]:
    """Read the control back. Trust what the page shows, not what we typed. Empty when it is blank."""
    box = page.locator(f.selector)
    if f.kind in ("text", "textarea", "date"):
        return box.evaluate("el => el.value ?? el.innerText").replace("\r\n", "\n").strip()
    if f.kind == "select":
        return box.evaluate("el => el.value && el.selectedOptions.length ? el.selectedOptions[0].textContent.trim() : ''")
    if f.kind == "checkbox":
        return "yes" if box.is_checked() else ""
    if f.kind == "checkboxes" and _is_multi(page, f):
        return box.evaluate("""el => [...el.closest('.select__control').querySelectorAll('.select__multi-value__label')]
            .map(e => e.textContent.replace(/\\s+/g, ' ').trim())""")
    if f.kind in ("radio", "checkboxes"):
        boxes = box.locator(f"input[type={'radio' if f.kind == 'radio' else 'checkbox'}]")
        return [o for i, o in enumerate(f.options) if boxes.nth(i).is_checked()]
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
    if f.kind in ("text", "textarea"):
        if re.fullmatch(r"[\d\s()+.-]{7,}", value) and page.locator(f.selector).get_attribute("type") == "tel":
            return re.sub(r"\D", "", shown).endswith(re.sub(r"\D", "", value)[-10:])  # phone boxes reformat
        return shown == value.replace("\r\n", "\n").strip()
    if f.kind in ("radio", "checkboxes"):
        return set(shown) == set(value if isinstance(value, list) else [value])
    if f.kind == "checkbox":
        return shown == value
    if f.kind in ("select", "buttons"):
        return norm(shown) == norm(value)
    if loose(shown) == loose(value) or (not f.options and loose(shown).startswith(loose(value) + " ")):
        return True
    # Greenhouse's country box shows only "+1" after you pick "United States +1".
    picked = page.locator(f.selector).get_attribute("data-applybot-picked") or ""
    return bool(shown) and shown in picked and _match([picked], value, whole=bool(f.options)) == 0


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
        button.click(trial=True, timeout=5000)  # everything a click needs, without the click
    except Exception:
        if page.is_closed():
            raise
        raise FormError("the submit button cannot be pressed") from None
    return button


def press_submit(page, button, wait_ms: int = 25000) -> tuple[str, str]:
    """Press submit once. Returns what happened, and the site's own words where it gave any.

    submitted, blocked (CAPTCHA or code), rejected (answers flagged), refused, or unclear."""
    # Postings often say "thank you for your interest" up front, so only new wording counts.
    before, address = page.locator("body").inner_text(), page.url
    button.click()
    for _ in range(wait_ms // 500):
        page.wait_for_timeout(500)
        try:
            body = page.locator("body").inner_text(timeout=5000)
        except Exception:
            if page.is_closed():
                raise
            continue  # between two pages
        # Refusals can also say "thank you for your interest", so look for them first.
        said = REFUSED_TEXT.search(body)
        if page.locator(REFUSED).count() or (said and not REFUSED_TEXT.search(before)):
            words = page.locator(REFUSED).all_inner_texts() or [said[0]]
            return "refused", re.sub(r"\s+", " ", " ".join(words)).strip()[:300]
        if challenged(page):
            return "blocked", ""
        if (DONE_URL.search(page.url) and page.url != address) or page.locator(DONE_BOX).count() \
                or (DONE_TEXT.search(body) and not button.count()):
            return "submitted", ""
        if CODE_TEXT.search(body) and not CODE_TEXT.search(before):
            return "blocked", ""
        if button.count() and button.first.is_enabled() and (complaints := flagged(page)):
            return "rejected", "; ".join(filter(None, complaints))[:300]
    return "unclear", ""
