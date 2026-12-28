"""Read, fill and submit an application form in a real browser page."""
from __future__ import annotations

import re
from pathlib import Path

from .answers import Field, norm

SCAN = (Path(__file__).parent / "scan.js").read_text()
OPTION = '[role="option"]:visible, .select__option:visible'
SUBMIT = re.compile(r"^\s*submit( application| your application)?\s*$", re.I)
DONE_TEXT = re.compile(r"thank(s| you) for (applying|your (application|interest))|application (was |has been )?"
                       r"(successfully )?(submitted|received)|successfully submitted|we('ve| have) received your application", re.I)
DONE_URL = re.compile(r"/confirmation|/thanks\b", re.I)
CODE_TEXT = re.compile(r"(security|verification) code", re.I)
CHALLENGE = ('iframe[src*="recaptcha"][src*="bframe"], iframe[src*="hcaptcha"][src*="challenge"],'
             ' iframe[title*="challenge" i]')


def loose(text: str) -> str:
    """Ignore punctuation: "University of California, Berkeley" is "University of California - Berkeley"."""
    return " ".join(re.findall(r"\w+", text.lower()))


class FormError(Exception):
    """The form could not be read or filled exactly as planned. Nothing was submitted."""


def read(page) -> list[Field]:
    """Every question on the page, with the choices each dropdown offers."""
    fields = []
    for raw in page.evaluate(SCAN):
        f = Field(**raw)
        if f.kind == "combobox":
            f.options = _peek(page, f)
        fields.append(f)
    return fields


def _peek(page, f: Field) -> list[str]:
    """Open a dropdown, note its choices, close it. Empty means it is a type-to-search box."""
    box = page.locator(f.selector)
    box.scroll_into_view_if_needed()
    box.click()
    try:
        page.locator(OPTION).first.wait_for(timeout=600)
        options = [re.sub(r"\s+", " ", t).strip() for t in page.locator(OPTION).all_inner_texts()]
    except Exception:
        options = []
    page.keyboard.press("Escape")
    page.wait_for_timeout(60)
    # Very long lists (schools, countries) load a page at a time, so what we saw is not the full set.
    return options if len(options) < 60 else []


def fill(page, fields: list[Field], answers: list[dict], resume: Path | None) -> list[str]:
    """Put the planned answers in, and return a note for each one the page did not take.

    `resume=None` leaves files alone (used for the preview)."""
    trouble: dict[str, str] = {}
    plan = {a["key"]: a for a in answers}
    # Files first: some forms read the résumé and overwrite other boxes with what they found.
    for f in sorted(fields, key=lambda f: f.kind != "file"):
        answer = plan.get(f.key)
        value = answer["value"] if answer else None
        if f.kind == "file":
            if value and resume:
                page.locator(f.selector).set_input_files(str(resume))
                page.get_by_text(resume.name).first.wait_for(timeout=30000)
                page.wait_for_timeout(1500)
            continue
        if value in (None, "", []) or _holds(page, f, value):
            continue
        try:
            _put(page, f, value)
        except FormError as err:
            trouble[f.key] = str(err)
        except Exception as err:
            trouble[f.key] = f"could not fill {f.label!r}: {str(err).splitlines()[0]}"
    page.wait_for_timeout(300)
    for f in fields:
        value = (plan.get(f.key) or {}).get("value")
        if f.kind != "file" and value not in (None, "", []) and f.key not in trouble and not _holds(page, f, value):
            trouble[f.key] = f"{f.label!r} did not keep the answer {value!r}"
    return list(trouble.values())


def _put(page, f: Field, value) -> None:
    box = page.locator(f.selector)
    if f.kind in ("text", "textarea", "date"):
        box.fill(value)
    elif f.kind == "select":
        box.select_option(label=value)
    elif f.kind == "checkbox":
        box.check(force=True)
    elif f.kind == "buttons":
        box.get_by_role("button", name=re.compile(rf"^\s*{re.escape(value)}\s*$", re.I)).click()
    elif f.kind in ("radio", "checkboxes"):
        for one in value if isinstance(value, list) else [value]:
            index = f.options.index(one)
            box.locator(f"input[type={'radio' if f.kind == 'radio' else 'checkbox'}]").nth(index).check(force=True)
    elif f.kind == "combobox":
        _pick(page, f, box, value)


def _pick(page, f: Field, box, value: str) -> None:
    box.scroll_into_view_if_needed()
    box.click()
    if not f.options or len(f.options) > 8:
        box.press_sequentially(value.split(",")[0], delay=25)
    options = page.locator(OPTION)
    try:
        options.first.wait_for(timeout=6000)
    except Exception:
        raise FormError(f"no choices appeared for {f.label!r}") from None
    for _ in range(12):  # search boxes keep refining for a moment
        texts = options.all_inner_texts()
        exact = [i for i, t in enumerate(texts) if loose(t) == loose(value)]
        # "Berkeley, California" may be offered as "Berkeley, California, United States".
        starts = [i for i, t in enumerate(texts) if loose(t).startswith(loose(value))]
        # "United States" should find "United States +1", not "United States Minor Outlying Islands".
        hit = exact or ([] if f.options else sorted(starts, key=lambda i: len(texts[i])))
        if hit:
            options.nth(hit[0]).click()
            box.evaluate("(el, t) => el.setAttribute('data-applybot-picked', t)", texts[hit[0]])
            return
        page.wait_for_timeout(250)
    page.keyboard.press("Escape")
    raise FormError(f"{value!r} is not offered for {f.label!r}")


def _holds(page, f: Field, value) -> bool:
    """Read the control back. Trust what the page shows, not what we typed."""
    box = page.locator(f.selector)
    if f.kind in ("text", "textarea", "date"):
        now = box.input_value()
        digits = re.sub(r"\D", "", value)
        if re.fullmatch(r"[\d\s()+.-]{7,}", value):  # phone boxes reformat
            return re.sub(r"\D", "", now).endswith(digits[-10:])
        return now.replace("\r\n", "\n").strip() == value.replace("\r\n", "\n").strip()
    if f.kind == "select":
        return norm(box.locator("option:checked").inner_text()) == norm(value)
    if f.kind == "checkbox":
        return box.is_checked()
    if f.kind in ("radio", "checkboxes"):
        want = set(value if isinstance(value, list) else [value])
        boxes = box.locator(f"input[type={'radio' if f.kind == 'radio' else 'checkbox'}]")
        return {o for i, o in enumerate(f.options) if boxes.nth(i).is_checked()} == want
    if f.kind == "buttons":
        return box.locator("input[type=checkbox]").first.is_checked() == (norm(value) == "yes") and bool(
            box.evaluate("""(el, v) => [...el.querySelectorAll('button')].some(b =>
                b.textContent.trim().toLowerCase() === v.toLowerCase() &&
                (b.getAttribute('aria-pressed') === 'true' || /active|selected/i.test(b.className)))""", value))
    # Dropdown widgets show the choice next to the input, or inside it.
    shown = box.evaluate("""el => { const c = el.closest('.select__control,[class*=control]');
        const v = c && c.querySelector('.select__single-value,[class*=single-value],[class*=singleValue]');
        return (v ? v.textContent : el.value) || '' }""")
    if loose(shown).startswith(loose(value)):
        return True
    # Greenhouse's country box shows only "+1" after you pick "United States +1".
    picked = box.get_attribute("data-applybot-picked") or ""
    return bool(shown.strip()) and loose(picked).startswith(loose(value)) and shown.strip() in picked


def challenged(page) -> bool:
    frames = page.locator(CHALLENGE)
    return any(frames.nth(i).is_visible() for i in range(frames.count()))


def press_submit(page, wait_ms: int = 25000) -> str:
    """Press submit once. Returns submitted, blocked (CAPTCHA or code), rejected, or unclear."""
    button = page.get_by_role("button", name=SUBMIT)
    if button.count() != 1:
        raise FormError(f"expected one submit button, found {button.count()}")
    # Postings often say "thank you for your interest" up front, so only new wording counts.
    before = page.locator("body").inner_text()
    said_done, said_code = DONE_TEXT.search(before), CODE_TEXT.search(before)
    button.click()
    for _ in range(wait_ms // 500):
        page.wait_for_timeout(500)
        if challenged(page):
            return "blocked"
        body = page.locator("body").inner_text()
        if DONE_URL.search(page.url) or (DONE_TEXT.search(body) and (not said_done or not button.count())):
            return "submitted"
        if CODE_TEXT.search(body) and not said_code:
            return "blocked"
        if button.count() and button.first.is_enabled() and page.locator('[aria-invalid="true"]:visible').count():
            return "rejected"
    return "unclear"
