"""Behaviour seen on real Greenhouse and Ashby forms, and what the worker does when things go wrong."""
import json
import os

import pytest

from conftest import force
from applybot import config, form
from applybot.answers import missing
from applybot.store import file_hash, plan_hash
from applybot.plan import MAYBE_SENT, refresh_waiting
from applybot.worker import Worker

HEAD = """<!doctype html><title>Form</title><style>[hidden]{display:none}</style>
<script>
const $ = id => document.getElementById(id);
const post = (path, data) => fetch(path, {method: 'POST', body: JSON.stringify(data)});
const values = () => Object.fromEntries([...document.querySelectorAll('input[id],select[id],textarea[id]')]
  .map(e => [e.id, e.type === 'file' ? (e.files[0] || {}).name : e.type === 'checkbox' ? e.checked : e.value]));
const done = () => { document.body.innerHTML = '<h1>Thank you for applying</h1>'; };
let send = async () => { await post('/submitted', values()); done(); };
</script>"""
NAME = """<div class="field"><label for="first_name">First Name*</label><input id="first_name"></div>"""
RESUME = """<div class="field" role="group" aria-labelledby="rl" id="rbox"><div id="rl">Resume/CV*</div><input type="file" id="resume"></div>
<script>$('resume').onchange = e => { const s = document.createElement('p'); s.textContent = e.target.files[0].name; $('rbox').after(s); }</script>"""
BUTTON = """<button type="button" id="go" onclick="send()">Submit application</button>"""


def field(label, control):
    return f'<div class="field"><label for="{control.split(chr(34))[1]}">{label}</label>{control}</div>'


@pytest.fixture
def worker(cfg, store):
    with Worker(cfg, store, headless=True) as w:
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


def approve(store, job_id, **by_label):
    job = store.get(job_id)
    for a in job["answers"]:
        if a["label"] in by_label:
            a["value"], a["source"] = by_label[a["label"]], "you"
        if not a["value"]:
            a["source"] = "cleared"  # as the review page does
    force(store, job_id, "approved", answers=job["answers"], approved_hash=plan_hash(job["answers"], file_hash(job["resume"]), job["key"]))


# -- reading -------------------------------------------------------------------

def test_closed_posting_is_not_a_form(try_form):
    """A closed Greenhouse job leads to the company's job list, which has a search box."""
    job = try_form('<p>The job you are looking for is no longer open.</p><label for="q">Search</label><input id="q">')
    assert job["status"] == "failed" and "closed" in job["note"] and job["answers"] == []


def test_posting_closed_between_approval_and_submit(try_form, worker, site):
    def close_then_submit(job):
        site.pages["page.html"] = '<p>The job you are looking for is no longer open.</p><label for="q">First Name*</label><input id="q">'
        worker.submit(job)
    job = try_form(NAME + RESUME + BUTTON, step=close_then_submit)
    assert job["status"] == "failed" and try_form.sent() == []


MULTI = """<div class="field"><label id="ml" for="m">Languages*</label><div class="select__control">
<div class="select__value-container--is-multi"><span id="chips"></span><input id="m" role="combobox" aria-labelledby="ml"></div></div></div>
<script>let picked = [];
$('m').onclick = () => { document.querySelectorAll('.menu').forEach(m => m.remove());
  const menu = document.createElement('div'); menu.className = 'menu';
  for (const t of ['Python', 'Go', 'Rust'].filter(t => !picked.includes(t))) { const o = document.createElement('div');
    o.setAttribute('role', 'option'); o.textContent = t; menu.append(o);
    o.onclick = () => { picked.push(t); menu.remove(); $('chips').innerHTML = picked.map(p => `<b class="select__multi-value__label">${p}</b>`).join(''); }; }
  document.body.append(menu); };
document.addEventListener('keydown', e => e.key === 'Escape' && document.querySelectorAll('.menu').forEach(m => m.remove()));
send = async () => { await post('/submitted', {picked}); done(); };</script>"""


def test_dropdown_that_takes_several_answers(try_form):
    job = try_form(NAME + RESUME + MULTI + BUTTON, Languages=["Python", "Rust"])
    asked = next(a for a in try_form.prepared["answers"] if a["label"] == "Languages")
    assert (asked["kind"], asked["options"], asked["value"]) == ("checkboxes", ["Python", "Go", "Rust"], None)
    assert job["status"] == "submitted" and try_form.sent() == [{"picked": ["Python", "Rust"]}]


ARROW = """<fieldset data-field-path="h"><label class="ashby-application-form-question-title">How did you hear about us?</label>
<div><input id="h" role="combobox"><button type="button" id="arrow">v</button></div></fieldset>
<script>const shut = () => document.querySelectorAll('.menu').forEach(m => m.remove());
$('arrow').onclick = () => { shut(); const menu = document.createElement('div'); menu.className = 'menu';
  for (const t of ['LinkedIn', 'Company website']) { const o = document.createElement('div'); o.setAttribute('role', 'option');
    o.textContent = t; o.onclick = () => { $('h').value = t; shut(); }; menu.append(o); } document.body.append(menu); };
document.addEventListener('keydown', e => e.key === 'Escape' && shut());</script>"""


def test_list_that_opens_from_its_arrow(try_form):
    job = try_form(NAME + RESUME + ARROW + BUTTON, "ashby")
    heard = next(a for a in try_form.prepared["answers"] if a["label"].startswith("How did"))
    assert heard["options"] == ["LinkedIn", "Company website"] and heard["value"] == "Company website"
    assert job["status"] == "submitted" and try_form.sent()[0]["h"] == "Company website"


EDUCATION = """<div data-field-path="edu"><label class="ashby-application-form-question-title">Education History</label><div>
<div><label for="x-school">School</label><div><input id="school"></div></div>
<div><label for="x-end">End Date</label><div><select id="em"><option value="">Month</option><option>January</option><option>May</option></select>
<select id="ey"><option value="">Year</option><option>2027</option><option>2026</option></select></div></div></div></div>
<script>$('em').onchange = () => { if (!$('ey').value) $('ey').value = '2026'; };</script>"""


def test_captions_inside_a_question_and_no_half_dates(try_form):
    """Given a month alone, Ashby fills in the current year. 2028 is not offered, so both stay blank."""
    job = try_form(NAME + RESUME + EDUCATION + BUTTON, "ashby")
    values = {a["label"]: a["value"] for a in job["answers"]}
    assert values["School"] == "University of California, Berkeley"
    assert (values["End Date month"], values["End Date year"]) == (None, None)
    assert job["status"] == "submitted" and (try_form.sent()[0]["em"], try_form.sent()[0]["ey"]) == ("", "")


def test_something_the_site_filled_in_is_not_submitted(try_form):
    job = try_form(NAME + RESUME + EDUCATION + BUTTON, "ashby", **{"End Date month": "May"})
    assert job["status"] == "yours" and "'2026'" in job["note"] and try_form.sent() == []


def test_text_message_consent_is_named_and_left_to_you(try_form):
    job = try_form(NAME + RESUME + """<div data-field-path="p"><label class="_required_1 ashby-application-form-question-title" for="tel">Phone</label>
      <input id="tel" type="tel" required><div class="x-consent-description"><div class="_consentBody_1">Check Yes or No to receive texts.</div>
      <div class="_consentRadioGroup_1"><label><input type="radio" name="c">Yes</label><label><input type="radio" name="c">No</label></div></div></div>""" + BUTTON, "ashby")
    consent = next(a for a in try_form.prepared["answers"] if a["kind"] == "radio")
    assert consent["label"] == "Phone: Check Yes or No to receive texts." and consent["required"] and consent["value"] is None
    assert try_form.prepared["status"] == "questions"
    assert job["status"] == "new" and try_form.sent() == []  # approval without an answer does not count


DATE = """<div class="field"><label for="d">Expected graduation date*</label><div class="react-datepicker-wrapper"><input id="d"></div></div>
<script>$('d').oninput = e => { if (!/^\\d\\d\\/\\d\\d\\/\\d{4}$/.test(e.target.value)) e.target.value = ''; };</script>"""


def test_calendar_box_needs_a_day_and_never_gets_a_made_up_one(try_form):
    label = "Expected graduation date"
    job = try_form(NAME + RESUME + DATE + BUTTON, "ashby", **{label: "2028-05-31"})
    asked = next(a for a in try_form.prepared["answers"] if a["label"] == label)
    assert asked["kind"] == "date" and asked["value"] is None  # the profile only says "May 2028"
    assert job["status"] == "submitted" and try_form.sent()[0]["d"] == "05/31/2028"
    job = try_form(NAME + RESUME + DATE + BUTTON, "ashby", **{label: "next spring"})
    assert job["status"] == "yours" and "full date" in job["note"] and len(try_form.sent()) == 1


@pytest.mark.parametrize("texts, value, whole, hit", [
    (["Berkeley, California, United States", "Berkeley, Missouri, United States"], "Berkeley, California", False, 0),
    (["San Jose, California, United States", "San Jose, Costa Rica"], "San Jose", False, None),
    (["California City, California, United States", "California, United States"], "California", False, 1),
    (["United States Minor Outlying Islands +1", "United States +1"], "United States", False, 1),
    (["University of California - Berkeley", "University of California - Davis"], "University of California, Berkeley", False, 0),
    (["Yes, with a visa", "Yes"], "Yes", True, 1), (["Yes, with a visa"], "Yes", True, None), ([], "Yes", False, None),
])
def test_only_a_clear_match_is_picked(texts, value, whole, hit):
    assert form._match(texts, value, whole) == hit


def test_required_cover_letter_file_goes_to_you(try_form):
    job = try_form(NAME + RESUME + '<div class="field" role="group" aria-labelledby="cl"><div id="cl">Cover Letter*</div>'
                   '<input type="file" id="cover"></div>' + BUTTON)
    assert job["status"] == "yours" and "Cover Letter" in job["note"]


# -- filling and submitting ------------------------------------------------------

def test_resume_control_that_disappears_after_upload(try_form):
    """Greenhouse swaps the file control for the file's name."""
    vanish = "<script>const name0 = $('resume').onchange; $('resume').onchange = e => { name0(e); $('rbox').remove(); }</script>"
    assert try_form(NAME + RESUME + vanish + BUTTON)["status"] == "submitted"
    assert try_form.sent() == [{"first_name": "Sam"}]


AUTOSAVE = """<script>let open = 0;
const save = async e => { open++; await post('/ApiSetFormValue', {op: 'save', id: e.id, value: e.value});
  await new Promise(r => setTimeout(r, 400)); open--; };
document.querySelectorAll('input:not([type=file])').forEach(e => { let t;
  e.oninput = () => { clearTimeout(t); t = setTimeout(() => save(e), 500); };
  e.onblur = () => { clearTimeout(t); save(e); }; });
send = async () => { if (open) { document.body.append("We're updating your application, please try again when they're finished."); return; }
  await post('/submitted', values()); done(); };</script>"""


def test_answers_are_stored_only_after_approval_and_before_submit(try_form, site):
    job = try_form(RESUME + NAME + BUTTON + AUTOSAVE, "ashby")  # try_form checks nothing was sent before approval
    assert job["status"] == "submitted" and site.received[0] == {"op": "save", "id": "first_name", "value": "Sam"}
    assert "op" not in site.received[-1]


def test_an_answer_the_site_could_not_store_stops_the_submit(try_form, worker, site, monkeypatch):
    real = worker._submitting_page

    def failing_page():
        page = real()
        page.route("**/ApiSetFormValue*", lambda route: route.fulfill(status=500))
        return page
    monkeypatch.setattr(worker, "_submitting_page", failing_page)
    job = try_form(RESUME + NAME + BUTTON + AUTOSAVE, "ashby")
    assert job["status"] == "yours" and "could not save" in job["note"] and try_form.sent() == []


BLOCKED = """send = async () => { await post('/submitted', values()); document.body.innerHTML = '<div class="%s">%s</div>'; };"""


@pytest.mark.parametrize("box, words, status", [
    ("ashby-application-form-blocked-application-container",
     "We could not submit your application. Thank you for your interest in Acme. You applied recently.", "check"),
    ("ashby-application-form-failure-container", "We could not submit your application. Try later.", "check"),
    ("ashby-application-form-success-container", "All done! Our team says hi.", "submitted"),
    ("other", "Your application was submitted.", "submitted"),
    ("other", "Something else entirely.", "check"),
])
def test_how_the_answer_of_the_site_is_understood(try_form, monkeypatch, box, words, status):
    real = form.press_submit
    monkeypatch.setattr(form, "press_submit", lambda *a: real(*a, wait_ms=2000))
    job = try_form(f"{NAME}{RESUME}{BUTTON}<script>{BLOCKED % (box, words)}</script>", "ashby")
    assert job["status"] == status and len(try_form.sent()) == 1
    if "could not" in words:
        assert "could not submit your application" in job["note"]


def test_answers_flagged_after_pressing(try_form):
    job = try_form(NAME + RESUME + BUTTON + """<script>send = () => { $('first_name').setAttribute('aria-invalid', 'true');
      $('first_name').insertAdjacentHTML('afterend', '<p class="helper-text--error">First name is too short.</p>'); }</script>""")
    assert job["status"] == "yours" and "First name is too short." in job["note"] and try_form.sent() == []


def test_answer_flagged_while_filling_is_not_submitted(try_form):
    job = try_form(NAME + RESUME + BUTTON + """<script>$('first_name').oninput = () => $('first_name').insertAdjacentHTML('afterend',
      '<p class="_validationError_1">Please enter a valid name.</p>');</script>""")
    assert job["status"] == "yours" and "valid name" in job["note"] and try_form.sent() == []


@pytest.mark.parametrize("trap", ["<script>$('go').disabled = true</script>",
                                  '<div style="position:fixed;inset:0;z-index:9">We use cookies</div>'])
def test_button_that_cannot_be_pressed(try_form, trap):
    job = try_form(NAME + RESUME + BUTTON + trap)
    assert job["status"] == "yours" and "cannot be pressed" in job["note"] and try_form.sent() == []


def test_long_and_unusual_answers_arrive_unchanged(try_form):
    essay = "Zażółć gęślą jaźń. 我喜欢编程 \U0001f600 \"quotes\" <b>&amp;</b>\n\n" + "A long line about work. " * 900
    job = try_form(NAME + RESUME + field("Why us?*", '<textarea id="why"></textarea>')
                   + field("Nickname*", '<input id="nick">') + BUTTON, **{"Why us?": essay, "Nickname": "Zoë O'Neil-Ñandú"})
    assert job["status"] == "submitted"
    assert try_form.sent()[0]["why"].strip() == essay.strip() and try_form.sent()[0]["nick"] == "Zoë O'Neil-Ñandú"


@pytest.mark.parametrize("name", ["Sam's Résumé (final)  v2.1 [1] & 100%.pdf", "履歴書.pdf", "a" * 120 + ".pdf",
                                  pytest.param('"quoted".pdf', marks=pytest.mark.skipif(os.name == "nt", reason="not a Windows file name"))])
def test_odd_resume_file_names(cfg, try_form, name):
    (cfg.home / name).write_bytes(b"%PDF-1.4 test")
    cfg.profile["resumes"] = [{"path": name}]
    assert try_form(NAME + RESUME + BUTTON)["status"] == "submitted"
    assert try_form.sent()[0]["resume"] == name


def test_same_label_twice(try_form):
    job = try_form(RESUME + field("Year*", '<input id="y1">') + field("Year*", '<input id="y2">') + BUTTON,
                   step=lambda job: None)
    answers = job["answers"]
    assert [a["key"] for a in answers if a["label"] == "Year"] == ["year#0", "year#1"]

# -- exactly what was approved -------------------------------------------------------

SINGLE = """<div class="field"><label id="ml" for="m">Pick one*</label><div class="select__control">
<span id="one" class="select__single-value"></span><input id="m" role="combobox" aria-labelledby="ml"></div></div>
<script>let picked = '';
$('m').onclick = () => { shut(); const menu = document.createElement('div'); menu.className = 'menu';
  for (const t of %s) { const o = document.createElement('div'); o.setAttribute('role', 'option'); o.textContent = t; menu.append(o);
    o.onclick = () => { picked = t; shut(); $('one').textContent = t; }; }
  document.body.append(menu); };
const shut = () => document.querySelectorAll('.menu').forEach(m => m.remove());
document.addEventListener('keydown', e => e.key === 'Escape' && shut());
send = async () => { await post('/submitted', {picked}); done(); };</script>"""


@pytest.mark.parametrize("options, wanted", [
    (["C", "C++", "C#"], "C#"), (["Below 3.0", "< 3.0", "> 3.0"], "> 3.0"), (["<5", "5+"], "5+"), (["-1", "1"], "1"),
])
def test_choices_that_differ_only_in_symbols(try_form, options, wanted):
    job = try_form(NAME + RESUME + SINGLE % json.dumps(options) + BUTTON, **{"Pick one": wanted})
    assert job["status"] == "submitted" and try_form.sent() == [{"picked": wanted}]


def test_a_preselected_choice_that_only_looks_alike_is_replaced(try_form):
    job = try_form(NAME + RESUME + field("GPA band*", '<select id="s"><option>&lt; 3.0</option><option>&gt; 3.0</option></select>')
                   + BUTTON, **{"GPA band": "> 3.0"})
    assert job["status"] == "submitted" and try_form.sent()[0]["s"] == "> 3.0"


SEARCH = """<div class="field"><label for="m">Location</label><input id="m" role="combobox"></div><script>
const shut = () => document.querySelectorAll('.menu').forEach(m => m.remove());
const draw = list => { shut(); const menu = document.createElement('div'); menu.className = 'menu';
  for (const t of list) { const o = document.createElement('div'); o.setAttribute('role', 'option'); o.innerText = t;
    o.onclick = () => { $('m').value = t.split('\\n')[0]; shut(); }; menu.append(o); } document.body.append(menu); };
let later; $('m').oninput = () => { clearTimeout(later); if ($('m').value.length < 3) return;
  draw(%s); later = setTimeout(() => draw(%s), 700); };
document.addEventListener('keydown', e => e.key === 'Escape' && shut());</script>"""
HEIGHTS, CALIFORNIA = "Berkeley Heights, New Jersey, United States", "Berkeley, California, United States"


@pytest.mark.parametrize("first, then, wanted, sent", [
    ([HEIGHTS], [HEIGHTS, CALIFORNIA], "Berkeley", CALIFORNIA),                       # suggestions still loading
    ([CALIFORNIA], ["Berkeley, Missouri, United States", CALIFORNIA], "Berkeley", None),  # more than one fits
    ([HEIGHTS], [HEIGHTS], "Berkeley", None),
    ([HEIGHTS], [HEIGHTS, CALIFORNIA], "Berkeley, California", CALIFORNIA),
])
def test_search_box_waits_and_picks_the_right_place(try_form, first, then, wanted, sent):
    job = try_form(NAME + RESUME + SEARCH % (json.dumps(first), json.dumps(then)) + BUTTON, Location=wanted)
    assert [s["m"] for s in try_form.sent()] == ([sent] if sent else [])
    assert job["status"] == ("submitted" if sent else "yours")


def lookup(label, *offered):
    """A box that offers whatever contains the typed words."""
    return (SEARCH % ("found()", "found()")).replace("Location", label).replace(
        "<script>", f"<script>const found = () => {json.dumps(offered)}.filter(o => o.toLowerCase().includes($('m').value.toLowerCase()));")


BERKELEY = "University of California, Berkeley"


@pytest.mark.parametrize("offered, status, sent", [
    ([f"{BERKELEY}\nUnited States\nberkeley.edu", "University of California, Davis\nUnited States\nucdavis.edu"], "submitted", 1),
    ([f"{BERKELEY}\nUnited States\na.edu", f"{BERKELEY}\nCanada\nb.ca"], "questions", 0),  # which one?
    (["University of California, Davis\nUnited States\nucdavis.edu"], "questions", 0),
])
def test_school_lists_that_add_the_country(try_form, worker, offered, status, sent):
    page = NAME + RESUME + lookup("School*", *offered) + BUTTON
    job = try_form(page, step=lambda job: job["answers"][2]["value"] and worker.submit(job))
    assert try_form.prepared["status"] == ("ready" if sent else "questions") and len(try_form.sent()) == sent
    if sent:
        assert job["status"] == status and job["answers"][2]["value"] == BERKELEY


def test_another_of_your_spellings_is_tried(try_form, cfg):
    cfg.profile["education"]["major"] = ["Data Science", "Statistics"]
    job = try_form(NAME + RESUME + lookup("Discipline*", "Biology", "Statistics") + BUTTON)
    assert try_form.prepared["status"] == "ready" and job["status"] == "submitted"
    assert try_form.sent()[0]["m"] == "Statistics"


def test_when_nothing_fits_you_see_what_the_site_offers(try_form, cfg, store):
    cfg.profile["education"]["major"] = ["Statistics"]
    try_form(NAME + RESUME + lookup("Discipline*", "Statistics & Decision Theory", "Biology") + BUTTON, step=lambda job: None)
    asked = try_form.prepared["answers"][2]
    assert try_form.prepared["status"] == "questions" and asked["value"] is None
    assert asked["offers"] == ["Statistics & Decision Theory"]
    job_id = try_form.prepared["id"]
    store.move(job_id, "questions")
    refresh_waiting(cfg, store)  # you saved something else meanwhile
    assert store.get(job_id)["answers"][2]["value"] is None


def test_an_answer_that_makes_a_consent_required(try_form, cfg):
    """Greenhouse asks for consent once you answer a demographic question."""
    cfg.profile["self_id"] = {"gender": ["Woman"]}
    try_form(NAME + RESUME + field("Gender", '<input id="gender">')
             + '<div class="checkbox"><input type="checkbox" id="c"><label for="c">I consent to this<b id="star"></b></label></div>'
             + "<script>$('gender').oninput = () => { $('star').textContent = ' *'; };</script>" + BUTTON, step=lambda job: None)
    assert [a["label"] for a in missing(try_form.prepared["answers"])] == ["I consent to this"]


def with_help(label, text, control='<input id="x">'):
    return field(label, control).replace("</label>", f'</label><div class="question-description"><p>{text}</p></div>')


def test_text_under_a_question_reaches_you(try_form, worker, store, site):
    """ "Reference", and below it what is really asked. A changed text needs a new approval."""
    def reworded(job):
        site.pages["page.html"] = site.pages["page.html"].replace("by someone", "by an employee")
        assert worker.submit(job) == "new"
    job = try_form(NAME + RESUME + with_help("Reference*", "Were you referred by someone?") + BUTTON, step=reworded, Reference="No")
    assert try_form.prepared["answers"][2]["help"] == "Were you referred by someone?" and job["answers"] and try_form.sent() == []


def test_a_question_asked_under_its_label_is_not_guessed(try_form):
    page = NAME + RESUME + with_help("Location*", "Which of our offices do you prefer?") + BUTTON
    try_form(page, step=lambda job: None)
    assert try_form.prepared["answers"][2]["value"] is None and try_form.prepared["status"] == "questions"


@pytest.mark.parametrize("words, status", [
    ("Applications from automated application services will be automatically rejected.", "yours"),
    ("We do not accept applications submitted by bots.", "yours"),
    ("You will apply automation to our internal applications.", "ready"),
    ("Please do not use automated tools to apply.", "yours"),
    ("Projects might include a planning application, or automation that removes a manual review step.", "ready"),
    ("You will test applications using automated tools, and never accept a flaky test.", "ready"),
    ("Applications are not accepted by email.", "ready"),
])
def test_an_employer_that_refuses_automated_applications_is_left_to_you(try_form, words, status):
    try_form(f"<p>About us. {words} Join us!</p>" + NAME + RESUME + BUTTON, step=lambda job: None)
    assert try_form.prepared["status"] == status and (words in try_form.prepared["note"]) == (status == "yours")


def test_a_box_for_numbers(try_form):
    page = NAME + RESUME + field("GPA", '<input id="gpa" type="number" step="0.01">') + field("Months*", '<input id="m" type="number">') + BUTTON
    job = try_form(page, Months="3")
    assert {a["label"]: a["kind"] for a in job["answers"]}["Months"] == "number" and job["status"] == "submitted"
    assert (try_form.sent()[0]["gpa"], try_form.sent()[0]["m"]) == ("3.8", "3")


def test_an_unknown_school_does_not_leave_its_list_over_the_next_question(try_form):
    """Greenhouse opens the whole list again when the box is emptied."""
    page = NAME + RESUME + lookup("School*", "Elsewhere").replace("if ($('m').value.length < 3) return;", "") \
        + '<style>.menu { position: fixed; inset: 0; background: white; }</style>' + field("GPA", '<input id="gpa">') + BUTTON
    try_form(page, step=lambda job: None)
    assert try_form.prepared["answers"][3]["value"] == "3.8" and "GPA" not in try_form.prepared["note"]


YEARS = """<div class="field"><label for="a">Start date year</label><select id="a"></select></div>
<div class="field"><label for="b">End date year</label><select id="b"></select></div><script>
const list = (id, from, to) => { const old = $(id).value; $(id).innerHTML = '<option value="">Year</option>';
  for (let y = from; y <= to; y++) $(id).add(new Option(y, y)); $(id).value = old; };
const both = () => { const a = +$('a').value, b = +$('b').value; list('a', 2020, b || 2030); list('b', a || 2020, 2030); };
both(); $('a').onchange = $('b').onchange = both;</script>"""


def test_lists_that_depend_on_each_other(try_form, cfg):
    cfg.profile["education"].update(start_year=2024, graduation_year=2028)
    job = try_form(NAME + RESUME + YEARS + BUTTON)
    assert job["status"] == "submitted" and (try_form.sent()[0]["a"], try_form.sent()[0]["b"]) == ("2024", "2028")


CONSENTS = """<fieldset class="checkbox" id="qs"><legend>Topics*</legend><div><input type="checkbox" id="t1" name="q[]"><label for="t1">Imaging</label></div>
<div><input type="checkbox" id="t2" name="q[]"><label for="t2">Proteins</label></div></fieldset>
<div class="checkbox"><input type="checkbox" id="keep" name="retention" aria-required="false"><label for="keep">I agree to let Acme keep my data</label></div>
<div class="checkbox"><input type="checkbox" id="demo" name="demographic" aria-required="true"><label for="demo">I consent to demographic data</label></div>"""


def test_consent_boxes_outside_any_question_are_separate_questions(try_form):
    """Greenhouse puts its data consents straight into the form."""
    job = try_form(NAME + RESUME + CONSENTS + BUTTON, **{"Topics": ["Proteins"], "I consent to demographic data": "yes"})
    asked = {a["label"]: (a["kind"], a["required"], a["options"], a["value"]) for a in try_form.prepared["answers"][2:]}
    assert asked == {"Topics": ("checkboxes", True, ["Imaging", "Proteins"], None),
                     "I agree to let Acme keep my data": ("checkbox", False, [], None),
                     "I consent to demographic data": ("checkbox", True, [], None)}
    assert job["status"] == "submitted"
    assert {k: v for k, v in try_form.sent()[0].items() if v is True} == {"t2": True, "demo": True}


def test_two_groups_in_one_box(try_form, worker, store):
    job = try_form(NAME + RESUME + """<fieldset class="field"><legend>Work status*</legend>
      <label><input type="radio" name="a" id="a1">Yes</label><label><input type="radio" name="a" id="a2">No</label>
      <label><input type="radio" name="b" id="b1">Yes</label><label><input type="radio" name="b" id="b2">No</label></fieldset>
      <script>send = async () => { await post('/submitted', Object.fromEntries(['a1', 'a2', 'b1', 'b2'].map(i => [i, $(i).checked]))); done(); }</script>"""
                   + BUTTON, step=lambda job: None)
    for a, value in zip(job["answers"][2:], ("Yes", "No"), strict=True):
        a["value"] = value
    force(store, job["id"], "approved", answers=job["answers"], approved_hash=plan_hash(job["answers"], file_hash(job["resume"]), job["key"]))
    assert worker.submit(store.get(job["id"])) == "submitted"
    assert try_form.sent() == [{"a1": True, "a2": False, "b1": False, "b2": True}]


@pytest.mark.parametrize("delay", [300, 500, 600, 700, 900])
def test_values_the_page_changes_late_are_not_submitted(try_form, delay):
    """A form that reads the résumé and fills in boxes a moment later."""
    late = """<script>const name0 = $('resume').onchange; $('resume').onchange = e => { name0(e);
      setTimeout(() => { $('first_name').value = 'SAMUEL J'; $('salary').value = '50000'; }, %d); }</script>""" % delay
    job = try_form(NAME + RESUME + field("Expected salary", '<input id="salary">') + BUTTON + late)
    assert (job["status"] == "yours" and not try_form.sent()) or \
        {k: try_form.sent()[0][k] for k in ("first_name", "salary")} == {"first_name": "Sam", "salary": ""}


def test_a_change_between_the_last_look_and_the_click_stops_the_click(try_form, monkeypatch):
    real = form.press_submit

    def late(page, *rest):
        page.evaluate("$('first_name').value = 'SAMUEL J'")
        return real(page, *rest)
    monkeypatch.setattr(form, "press_submit", late)
    job = try_form(NAME + RESUME + BUTTON)
    assert job["status"] == "yours" and "last moment" in job["note"] and try_form.sent() == []


def test_values_changed_just_before_pressing_are_noticed(try_form, monkeypatch):
    real = form.submit_button

    def slow(page):
        page.evaluate("$('first_name').value = 'SAMUEL J'")
        return real(page)
    monkeypatch.setattr(form, "submit_button", slow)
    job = try_form(NAME + RESUME + BUTTON)
    assert job["status"] == "yours" and "First Name" in job["note"] and try_form.sent() == []


def test_question_that_shows_up_just_before_pressing(try_form, monkeypatch):
    real = form.submit_button

    def slow(page):
        page.evaluate("""$('go').insertAdjacentHTML('beforebegin', '<div class="field"><label for="n">New</label><input id="n"></div>')""")
        return real(page)
    monkeypatch.setattr(form, "submit_button", slow)
    job = try_form(NAME + RESUME + BUTTON)
    assert job["status"] == "new" and "changed" in job["note"] and try_form.sent() == []


CHAIN = "".join(f"""<div class="field" id="w{i}" {"hidden" if i else ""}><label for="q{i}">Q{i}</label>
<input id="q{i}" oninput="$('w{i + 1}') && ($('w{i + 1}').hidden = false)"></div>""" for i in range(7))


def test_long_chain_of_follow_up_questions(try_form, worker, store):
    job = try_form(NAME + RESUME + CHAIN + BUTTON, Q0="a")
    for i in range(1, 7):
        assert job["status"] == "ready" and [a["label"] for a in job["answers"]][-1] == f"Q{i}" and try_form.sent() == []
        approve(store, job["id"], **{f"Q{i}": "a"})
        worker.submit(store.get(job["id"]))
        job = store.get(job["id"])
    assert job["status"] == "submitted" and all(try_form.sent()[0][f"q{i}"] == "a" for i in range(7))


def test_answers_you_cleared_stay_cleared(try_form, worker, store, site):
    def changed(job):
        site.pages["page.html"] += field("New question", '<input id="new">')
        assert worker.submit(job) == "new"
        worker.prepare(store.get(job["id"]))
    job = try_form(NAME + RESUME + field("GPA", '<input id="gpa">') + BUTTON, step=changed, GPA=None)
    assert {a["label"]: a["value"] for a in try_form.prepared["answers"]}["GPA"] == "3.8"
    assert job["status"] == "ready" and {a["label"]: a["value"] for a in job["answers"]}["GPA"] is None


def test_questions_that_differ_only_in_punctuation_stay_apart(try_form):
    job = try_form(NAME + RESUME + field("If other, please specify", '<input id="o1">')
                   + field("If other please specify:", '<input id="o2">') + BUTTON,
                   **{"If other, please specify": "One", "If other please specify:": "Two"})
    assert len({a["key"] for a in job["answers"]}) == 4 and job["status"] == "submitted"
    assert "One" in str(try_form.sent()[0]) and "Two" in str(try_form.sent()[0])


def test_two_answers_under_one_key_are_never_sent(try_form, worker, store):
    def tamper(job):
        answers = job["answers"] + [dict(job["answers"][0], label="First-Name", value="Eve")]
        force(store, job["id"], "approved", answers=answers, approved_hash=plan_hash(answers, file_hash(job["resume"]), job["key"]))
        assert worker.submit(store.get(job["id"])) == "new"
    assert try_form(NAME + RESUME + BUTTON, step=tamper)["status"] == "new" and try_form.sent() == []


def test_a_job_that_may_have_been_sent_keeps_saying_so(try_form, worker, store, monkeypatch):
    def broken(job):
        force(store, job["id"], "approved", note=MAYBE_SENT)
        monkeypatch.setattr(form, "read", lambda *_: 1 / 0)
        assert worker.submit(store.get(job["id"])) == "failed"
    assert MAYBE_SENT in try_form(NAME + RESUME + BUTTON, step=broken)["note"]


# -- what the site says after pressing -------------------------------------------------

@pytest.fixture
def quick(monkeypatch):
    real = form.press_submit
    monkeypatch.setattr(form, "press_submit", lambda *a: real(*a, wait_ms=2500))


@pytest.mark.parametrize("posting", ["Thank you for your interest in Acme.", "Thank you for your application!",
                                     "Once your application has been received, we will write to you."])
def test_words_of_the_posting_are_not_a_confirmation(try_form, quick, posting):
    """While it sends, Greenhouse replaces the button's label with a spinner."""
    job = try_form(f"<p>{posting}</p>" + NAME + RESUME + BUTTON + """<script>send = () => {
      $('go').textContent = ''; $('rbox').insertAdjacentHTML('afterend', '<p>Sending...</p>'); }</script>""")
    assert job["status"] == "check" and job["submitted_at"] is None


@pytest.mark.parametrize("words, status, note", [
    ("Thank you for your interest in Acme. Unfortunately this job is no longer accepting applications.", "check", "no longer accepting"),
    ("Thank you for your interest in Acme. You have already applied to this job in the last 90 days, so this application was "
     "not submitted.", "check", "already applied"),
    ("Error: your application was not submitted. No application received.", "check", "not submitted"),
    ("Thank you for applying. Your application wasn’t submitted.", "check", "wasn't submitted"),
    ("Thank you for applying. Something went wrong.", "check", "no confirmation"),
    ("Thank you for your interest in Acme.", "check", "no confirmation"),
    ("Before your application is submitted, please verify your email.", "check", "no confirmation"),
    ("Once your application has been submitted, you cannot change it.", "check", "no confirmation"),
    ("Thank you for applying. Enter the verification code we sent you.", "yours", "code"),
    ("We’ve received your application. If there is a match, we will be in touch.", "submitted", ""),
    ("Thanks for applying to Acme! You will not hear from us before May.", "submitted", ""),
    ("Application submitted", "submitted", ""),
])
def test_only_a_clear_confirmation_counts(try_form, quick, words, status, note):
    job = try_form(NAME + RESUME + BUTTON + "<script>send = () => { document.body.innerHTML = '<p>%s</p>'; }</script>" % words)
    assert (job["status"], note in job["note"]) == (status, True)
    assert (job["submitted_at"] is not None) == (status == "submitted")


# -- the worker's states -----------------------------------------------------------

def test_what_you_typed_survives_reading_the_form_again(try_form, worker, store, site):
    def changed(job):
        site.pages["page.html"] += field("New question*", '<input id="new">')
        assert worker.submit(job) == "new"
        worker.prepare(store.get(job["id"]))
    job = try_form(NAME + RESUME + field("Why us?*", '<textarea id="why"></textarea>') + BUTTON, step=changed,
                   **{"Why us?": "Hours of work"})
    assert {a["label"]: a["value"] for a in job["answers"]}["Why us?"] == "Hours of work"
    assert job["status"] == "questions" and job["approved_hash"] is None and try_form.sent() == []


@pytest.mark.parametrize("where, status", [("read", "failed"), ("fill", "failed"), ("submit_button", "failed"),
                                           ("press_submit", "check")])
def test_window_closed_by_you(try_form, worker, monkeypatch, where, status):
    real = getattr(form, where)

    def submit(job):
        monkeypatch.setattr(form, where, lambda page, *args: page.close() or real(page, *args))
        worker.submit(job)
    job = try_form(NAME + RESUME + BUTTON, step=submit)
    assert job["status"] == status and "closed" in job["note"] and try_form.sent() == []


@pytest.mark.parametrize("where", ["read", "fill", "press_submit"])
def test_crash_at_each_step(cfg, store, try_form, worker, monkeypatch, where):
    """Pulled plug: whatever was not pressed is still approved, whatever may have been pressed is never repeated."""
    def crash(*_):
        raise SystemExit
    def submit(job):
        monkeypatch.setattr(form, where, crash)
        with pytest.raises(SystemExit):
            worker.submit(job)
    job = try_form(NAME + RESUME + BUTTON, step=submit)
    assert job["status"] == ("submitting" if where == "press_submit" else "approved")
    Worker(cfg, store)  # starting again
    assert store.get(job["id"])["status"] == ("check" if where == "press_submit" else "approved")


def test_database_trouble_after_pressing_is_never_a_retry(try_form, store, monkeypatch, worker):
    real = store.move

    def flaky(job_id, to, **kw):
        if to == "submitted":
            raise OSError("disk full")
        return real(job_id, to, **kw)
    monkeypatch.setattr(store, "move", flaky)
    job = try_form(NAME + RESUME + BUTTON)
    assert job["status"] == "check" and len(try_form.sent()) == 1
    assert worker.step() is None and len(try_form.sent()) == 1


def test_two_workers_press_once(try_form, store, worker, monkeypatch):
    """The step from approved to submitting can be won by one side only."""
    def submit(job):
        real = form.challenged
        monkeypatch.setattr(form, "challenged", lambda page: force(store, job["id"], "submitting") and False or real(page))
        assert worker.submit(job) == "skipped"
    try_form(NAME + RESUME + BUTTON, step=submit)
    assert try_form.sent() == []


def test_browser_that_does_not_start_keeps_the_job(cfg, store, add, tmp_path):
    cfg.settings["browser_path"] = str(tmp_path / "missing")
    job_id = add("greenhouse.html", "greenhouse")
    with Worker(cfg, store, headless=True) as worker, pytest.raises(config.ConfigError, match="did not start"):
        worker.step()
    assert store.get(job_id)["status"] == "new"


def test_window_is_closed_once_you_are_done_with_it(try_form, worker, store):
    job = try_form(NAME + RESUME + BUTTON, "lever")
    page = worker.open_pages[job["id"]]
    assert job["status"] == "yours" and not page.is_closed()
    store.move(job["id"], "submitted")
    worker.step()
    assert page.is_closed() and worker.open_pages == {}
