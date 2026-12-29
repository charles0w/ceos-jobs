"""Behaviour seen on real Greenhouse and Ashby forms, and what the worker does when things go wrong."""
import pytest

from applybot import config, form
from applybot.store import file_hash, plan_hash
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
    store.move(job_id, "approved", answers=job["answers"], approved_hash=plan_hash(job["answers"], file_hash(job["resume"])))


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


@pytest.mark.parametrize("name", ["Sam's Résumé (final)  v2.1 [1] & 100%.pdf", "履歴書.pdf", "a" * 120 + ".pdf", '"quoted".pdf'])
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
        monkeypatch.setattr(form, "challenged", lambda page: store.move(job["id"], "submitting", only_from=("approved",)) and False or real(page))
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
