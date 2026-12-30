"""What the parts have to get right together: reading again, approving again, and what changes in between."""
import json

import pytest

from conftest import approve, force
from pages import BUTTON, HEAD, NAME, RESUME, SINGLE, field, lookup
from applybot import form
from applybot.answers import norm
from applybot.plan import read_again_if_changed, refresh_waiting, without_question
from applybot.store import MAYBE_SENT
from applybot.worker import Worker

nothing = lambda job: None
LINKEDIN = field("LinkedIn", '<input id="linked">')


def answers(job, label):
    return [a for a in job["answers"] if a["label"] == label]


def read_again(store, worker, job):
    store.move(job["id"], "new")
    worker.prepare(store.get(job["id"]))
    return store.get(job["id"])


# -- jobs that can never be sent ------------------------------------------------------

HIDES = LINKEDIN + """<div class="field" id="w"><label for="why">No LinkedIn? Say why</label><input id="why"></div>
<script>$('linked').oninput = e => { $('w').hidden = !!e.target.value; };</script>"""
RELAXES = LINKEDIN + """<div class="field"><label for="site">Website<b id="star"> *</b></label><input id="site"></div>
<script>$('linked').oninput = e => { $('star').textContent = e.target.value ? '' : ' *'; };</script>"""


@pytest.mark.parametrize("page", [HIDES, RELAXES], ids=["question that goes away", "required that becomes optional"])
def test_a_form_that_relaxes_while_it_is_filled_can_be_sent(try_form, worker, store, page):
    """submit() compares the EMPTY form with a plan that describes the FILLED form, so it calls the form changed, every time."""
    job = try_form(NAME + RESUME + page + BUTTON)
    seen = [(job["status"], job["note"])]
    for _ in range(2):  # you review and approve again, as asked
        if job["status"] == "new":
            worker.prepare(store.get(job["id"]))
            approve(store, job["id"])
            worker.submit(store.get(job["id"]))
            job = store.get(job["id"])
            seen.append((job["status"], job["note"]))
    assert job["status"] == "submitted", seen


# -- what you typed ---------------------------------------------------------------------

def test_what_you_typed_is_not_swapped_for_another_spelling_from_the_profile(try_form, cfg, store, worker):
    cfg.profile["education"]["major"] = ["Data Science", "Statistics"]
    job = try_form(NAME + RESUME + lookup("Discipline*", "Biology", "Statistics") + BUTTON, step=nothing, Discipline="Genetics")
    job = read_again(store, worker, job)
    got = answers(job, "Discipline")[0]
    assert (got["value"], got["source"]) != ("Statistics", "you"), "the page now says you typed Statistics"


# Greenhouse's boxes forget what was typed when you leave them without choosing.
FORGETS = "<script>$('m').addEventListener('blur', () => { if ($('m').value !== chosen) $('m').value = ''; }); let chosen = '';</script>"


def test_what_you_typed_is_not_lost_when_a_search_box_offers_nothing(try_form, store, worker):
    job = try_form(NAME + RESUME + lookup("Hometown", "Nowhere") + FORGETS + BUTTON, step=nothing, Hometown="Albany, California")
    job = read_again(store, worker, job)
    got = answers(job, "Hometown")[0]
    assert got["value"] or got["offers"] or "Hometown" in job["note"], f"gone without a word: {job['status']}, {got}, {job['note']!r}"


def test_applybots_own_typing_is_not_blamed_on_the_site(try_form, cfg):
    cfg.profile["education"]["major"] = ["Statistics"]
    try_form(NAME + RESUME + lookup("Discipline", "Statistics & Decision Theory") + BUTTON, step=nothing)
    assert "the site itself put" not in try_form.prepared["note"], try_form.prepared["note"]


@pytest.mark.parametrize("change", ["one more choice", "the list loads slowly"])
def test_your_choice_is_kept_when_the_list_changes_but_still_has_it(try_form, store, worker, site, change):
    ask = SINGLE.replace("Pick one*", "How did you hear about us?*")
    choices = ["LinkedIn", "Company website"]
    label = "How did you hear about us?"
    job = try_form(NAME + RESUME + ask % json.dumps(choices) + BUTTON, step=nothing, **{label: "LinkedIn"})
    if change == "one more choice":
        site.pages["page.html"] = HEAD + NAME + RESUME + ask % json.dumps([*choices, "TikTok"]) + BUTTON
    else:
        site.pages["page.html"] = site.pages["page.html"].replace(
            "$('m').onclick = () => { shut();", "$('m').onclick = async () => { shut(); await new Promise(r => setTimeout(r, 900));")
    again = worker.submit(store.get(job["id"]))
    assert again == "submitted"
    got = answers(store.get(job["id"]), label)[0]
    assert got["value"] == "LinkedIn", f"you chose LinkedIn, now it says {got['value']!r} from {got['source']}"


def test_a_failed_search_is_not_filled_in_again_by_saving_elsewhere(try_form, cfg, store):
    """The rule in refresh_waiting looks at `offers`, which is empty when the site found nothing at all."""
    cfg.profile["education"]["major"] = ["Statistics"]
    try_form(NAME + RESUME + lookup("Discipline*", "Biology") + BUTTON, step=nothing)
    job = try_form.prepared
    assert job["status"] == "questions" and answers(job, "Discipline")[0]["value"] is None
    store.move(job["id"], "questions", answers=job["answers"])
    refresh_waiting(cfg, store)
    assert store.get(job["id"])["status"] == "questions"


def test_edits_made_while_the_form_is_read_again_are_kept(try_form, store, worker, client, monkeypatch):
    """prepare() is the one place that writes answers without saying which copy it worked from."""
    job = try_form(NAME + RESUME + field("Why us?", '<textarea id="why"></textarea>') + BUTTON, step=nothing, **{"Why us?": "old text"})
    store.move(job["id"], "ready")
    real, path = form.fill, f"/job/{job['id']}"

    def meanwhile(*args):
        monkeypatch.setattr(form, "fill", real)
        client(path + "/move", do="skip"), client(path + "/move", do="restore")
        now = store.get(job["id"])
        client(path + "/save", do="save", **{f"a{i}": "new text" if a["label"] == "Why us?" else a["value"] or ""
                                             for i, a in enumerate(now["answers"]) if a["kind"] != "file"})
        assert answers(store.get(job["id"]), "Why us?")[0]["value"] == "new text"
        client(path + "/move", do="retry")
        assert store.get(job["id"])["status"] == "new"
        return real(*args)
    client(path + "/move", do="retry")
    monkeypatch.setattr(form, "fill", meanwhile)
    worker.prepare(store.get(job["id"]))
    assert answers(store.get(job["id"]), "Why us?")[0]["value"] == "new text"


# -- never a guess ----------------------------------------------------------------------------

@pytest.mark.parametrize("school, offered", [  # names from Greenhouse's own list of schools
    ("Queen's University", ["Queen's University of Belfast", "Queen's University, Ontario"]),
    ("National University of Ireland", ["National University of Ireland Maynooth", "National University of Ireland, Galway"]),
])
def test_one_of_two_schools_is_not_picked_because_its_name_has_a_comma(try_form, cfg, school, offered):
    """The rule for places ("Berkeley" is "Berkeley, California") also runs on schools."""
    cfg.profile["education"]["school"] = school
    try_form(NAME + RESUME + lookup("School*", *offered) + BUTTON)
    shown = answers(try_form.prepared, "School")[0]["value"]
    assert not try_form.sent() or try_form.sent()[0]["m"] == shown, f"you approved {shown!r}, sent was {try_form.sent()[0]['m']!r}"


# -- repeated labels ------------------------------------------------------------------------

EXPLAIN = """<div class="field"><label for="q1">Have you ever been convicted of a crime?</label><select id="q1"><option value="">Select</option><option>Yes</option><option>No</option></select></div>
<div class="field" id="w" hidden><label for="e1">If yes, please explain</label><input id="e1"></div>
<div class="field"><label for="q2">Do you know anyone at Acme?</label><select id="q2"><option value="">Select</option><option>Yes</option><option>No</option></select></div>
<div class="field"><label for="e2">If yes, please explain</label><input id="e2"></div>
<script>$('q1').onchange = e => { $('w').hidden = e.target.value !== 'Yes'; };</script>"""


def test_an_explanation_stays_with_its_question(try_form):
    job = try_form(NAME + RESUME + EXPLAIN + BUTTON, **{"Have you ever been convicted of a crime?": "Yes", "Do you know anyone at Acme?": "Yes",
                                                        "If yes, please explain": "My cousin Alex works in sales"})
    crime, anyone = answers(job, "If yes, please explain")
    assert crime["value"] is None, f"your cousin is now the explanation of the conviction, and the job is {job['status']}"


def test_a_tick_never_moves_to_another_consent(try_form, store, worker, site):
    tick = '<p>%s</p><div class="checkbox"><input type="checkbox" id="%s"><label for="%s">I agree</label></div>'
    privacy, marketing = tick % ("We keep your data for one year.", "privacy", "privacy"), tick % ("Text me marketing offers.", "ads", "ads")
    job = try_form(NAME + RESUME + privacy + BUTTON, step=nothing, **{"I agree": "yes"})
    site.pages["page.html"] = HEAD + NAME + RESUME + marketing + privacy + BUTTON
    assert worker.submit(store.get(job["id"])) == "new"
    worker.prepare(store.get(job["id"]))
    job = store.get(job["id"])
    assert answers(job, "I agree")[0]["value"] is None, f"marketing is ticked, {answers(job, 'I agree')[0]['source']}, {job['status']}"


# -- exactly what was approved -----------------------------------------------------------------

def test_the_resume_that_is_sent_is_the_one_you_approved(cfg, try_form, worker, monkeypatch):
    """The file is checked once, before the page opens. It is attached many seconds later."""
    def submit(job):
        real = form.read

        def while_you_export_a_new_version(page):
            monkeypatch.setattr(form, "read", real)
            (cfg.home / "resume.pdf").write_bytes(b"%PDF-1.4 half finished draft")
            return real(page)
        monkeypatch.setattr(form, "read", while_you_export_a_new_version)
        worker.submit(job)
    try_form(NAME + RESUME + "<script>send = async () => { await post('/submitted', {resume: await $('resume').files[0].text()}); done(); };</script>"
             + BUTTON, step=submit)
    assert all(s["resume"] == "%PDF-1.4 test" for s in try_form.sent()), try_form.sent()


@pytest.mark.parametrize("ending", ["rejected", "blocked", "changed"])
def test_a_job_that_may_have_been_sent_says_so_after_pressing_too(try_form, store, worker, monkeypatch, ending):
    def submit(job):
        force(store, job["id"], "approved", note=MAYBE_SENT)
        monkeypatch.setattr(form, "press_submit", lambda *a: (ending, ""))
        worker.submit(store.get(job["id"]))
    job = try_form(NAME + RESUME + BUTTON, step=submit)
    assert job["status"] == "yours" and MAYBE_SENT in job["note"], job["note"]


def test_a_clock_in_a_hidden_box_does_not_stop_every_submit(try_form):
    """Boxes nobody can see are not questions, are not checked, but do count for the last look."""
    job = try_form(NAME + RESUME + '<div style="display:none"><input id="elapsed"></div>' + BUTTON
                   + "<script>setInterval(() => { $('elapsed').value = Date.now(); }, 20)</script>")
    assert job["status"] == "submitted", job["note"]


# -- before approval ------------------------------------------------------------------------------

def test_answers_do_not_leave_in_the_address_before_approval(try_form, site, monkeypatch):
    seen, real = [], site.RequestHandlerClass.do_GET
    site.pages["autosave"] = "ok"
    monkeypatch.setattr(site.RequestHandlerClass, "do_GET", lambda self: seen.append(self.path) or real(self))
    try_form(NAME + RESUME + BUTTON + "<script>$('first_name').oninput = e => fetch('/autosave?first_name=' + e.target.value);</script>",
             step=nothing)
    assert not [p for p in seen if "Sam" in p], seen


# -- stopping and starting --------------------------------------------------------------------------------

def test_a_corrected_profile_reaches_the_jobs_that_wait(try_form, cfg, store, worker):
    page = NAME + RESUME + field("Phone*", '<input id="phone">') + field("Why us?*", '<textarea id="why"></textarea>') + BUTTON
    job = try_form(page, step=nothing, **{"Why us?": "Because"})
    assert read_again_if_changed(cfg, store) == 0 and read_again_if_changed(cfg, store) == 0
    cfg.profile["identity"]["phone"] = "(510) 555-0199"
    assert read_again_if_changed(cfg, store) == 1 and store.get(job["id"])["status"] == "new"
    worker.prepare(store.get(job["id"]))
    job = store.get(job["id"])
    assert (answers(job, "Phone")[0]["value"], answers(job, "Why us?")[0]["value"]) == ("(510) 555-0199", "Because")
    assert job["status"] == "ready" and job["approved_hash"] is None and "changed your profile" in job["note"]


@pytest.mark.parametrize("status, words", [("yours", "start it over"), ("check", "Check your email")])
def test_notes_do_not_point_to_a_window_that_is_gone(cfg, try_form, store, status, words):
    job = try_form(NAME + RESUME + BUTTON, step=nothing)
    force(store, job["id"], status, note=f"Finish in the browser window. {MAYBE_SENT}")
    Worker(cfg, store, headless=True)  # applybot starts again
    note = store.get(job["id"])["note"]
    assert words in note and "closed" in note and MAYBE_SENT in note and store.get(job["id"])["status"] == status

@pytest.mark.parametrize("label, typed, before, after", [
    # The profile knows this one, and would say Yes.
    ("Are you at least 18 years old?", "No", ["Yes", "No"], ["Yes", "No, I am younger"]),
    ("Why us?", "Because I love maps.", None, ["Culture", "Pay"])])
def test_your_words_stay_yours_however_often_the_form_is_read(try_form, store, worker, site, label, typed, before, after):
    ask = lambda choices: field(label + "*", '<select id="q"><option></option>' + "".join(f"<option>{c}</option>" for c in choices) + "</select>"
                                if choices else '<textarea id="q"></textarea>')
    job = try_form(NAME + RESUME + ask(before) + BUTTON, step=nothing, **{label: typed})
    site.pages["page.html"] = HEAD + NAME + RESUME + ask(after) + BUTTON
    for _ in range(3):  # the form changed, applybot was updated, you changed your profile
        job = read_again(store, worker, job)
        got = answers(job, label)[0]
        assert (job["status"], got["value"], got["tried"], job["unused"]) == ("questions", None, typed, [])
    refresh_waiting(cfg=worker.cfg, store=store)  # you saved something else meanwhile
    assert answers(store.get(job["id"]), label)[0]["value"] is None
    store.save_answer(f"*|{norm(label)}", after[1])  # your own words for it, so these may
    refresh_waiting(cfg=worker.cfg, store=store)
    assert answers(store.get(job["id"]), label)[0]["value"] == after[1]


def test_what_a_search_box_refused_is_still_yours_later(try_form, cfg, store, worker, site):
    cfg.profile["education"]["major"] = ["Statistics"]
    job = try_form(NAME + RESUME + lookup("Discipline*", "Biology", "Statistics") + BUTTON, step=nothing, Discipline="Bio-Genetics")
    for _ in range(3):
        job = read_again(store, worker, job)
        got = answers(job, "Discipline")[0]
        assert (job["status"], got["value"], got["tried"]) == ("questions", None, "Bio-Genetics")
    site.pages["page.html"] = HEAD + NAME + RESUME + BUTTON
    assert read_again(store, worker, job)["unused"] == [{"label": "Discipline", "value": "Bio-Genetics"}]


def test_a_tick_is_no_text_to_keep_and_no_text_is_kept_twice():
    say = lambda label, value, kind="text": dict(label=label, kind=kind, source="you", value=value)
    job = dict(unused=[dict(label="Why us?", value="Maps.")],
               answers=[say("I agree", "yes", "checkbox"), say("I agree", "yes", "checkbox"), say("Why us?", "Maps.")])
    assert without_question(job, []) == job["unused"]
