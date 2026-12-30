"""The text of a posting and the sentences quoted from it. No network: the sites' replies are written out here."""
import html
import json
import re
import time

import pytest
import yaml

from applybot import form, postings, worker as worker_module
from applybot.answers import Field, Resolver
from applybot.config import TEMPLATES
from conftest import FIXTURES

LABELLED = yaml.safe_load((FIXTURES / "postings.yaml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("topic, sentence", [(t, s) for t, all_of in LABELLED.items() for s in all_of])
def test_real_sentences(topic, sentence):
    assert postings.quotes(sentence) == ([] if topic == "Not quoted" else [(topic, sentence)])


def test_quotes_are_whole_sentences():
    text = ("About us\nWe build things. Applicants must be authorized to work in the U.S. Citizens of other countries may need a visa "
            "for the U.S. That is all.\nRequirements\n- Bachelor’s degree in Physics\n- Curiosity")
    said = [s for _, s in postings.quotes(text)]
    assert "Bachelor’s degree in Physics" in said and not any(s.endswith("in the") for s in said)
    assert all(re.search(r"(^|[\n -])" + re.escape(s), text) for s in said)


def test_a_wish_is_not_a_requirement():
    text = "Preferred Qualifications\n- Active TS/SCI clearance\n- Master's degree in Physics\nRequirements\n- Bachelor's degree in Physics"
    assert postings.quotes(text) == [("Degree", "Bachelor's degree in Physics")]


def test_every_topic_gets_a_place_before_any_gets_two():
    text = "\n".join([f"Bachelor's degree in subject number {n}" for n in range(9)] + ["This position is ineligible for visa sponsorship."])
    assert [t for t, _ in postings.chosen(text)] == ["Visa or work permit"] + ["Degree"] * 5


@pytest.mark.parametrize("text", ["apply visa sponsor " * 6000, "U.S. " * 20000, "a, " * 30000, "x. A" * 25000, "", "...\n-\n*"])
def test_odd_text_does_not_hold_up_the_page(text):
    start = time.monotonic()
    postings.chosen(text)
    assert time.monotonic() - start < 3


def test_plain_text_only():
    page = ("<style>p{}</style><h2>Who&nbsp;you are</h2><ul><li><p>Pursuing a <b>Bachelor</b>'s&#8203; degree</p></li><li>1 &lt; 2</li></ul>"
            "<script>alert(1)</script><p>One<br>Two</p>")
    assert postings.plain(page) == "Who you are\n- Pursuing a Bachelor's degree\n- 1 < 2\nOne\nTwo"


REPLIES = {
    "https://boards-api.greenhouse.io/v1/boards/acme/jobs/7": {"content": html.escape("<p>Hello &amp; welcome</p>")},
    "https://api.lever.co/v0/postings/acme/7?mode=json": {
        "description": "<div>Hello</div>", "lists": [{"text": "You have", "content": "<li>a <i>cat</i></li>"}], "additional": "<p>Bye</p>"},
    "https://api.ashbyhq.com/posting-api/job-board/acme": {"jobs": [{"id": "6"}, {"id": "7", "descriptionHtml": "<p>Hello</p>"}]},
}


@pytest.mark.parametrize("ats, text", [("greenhouse", "Hello & welcome"), ("lever", "Hello\nYou have\n- a cat\nBye"), ("ashby", "Hello")])
def test_one_request_reads_the_text(monkeypatch, ats, text):
    asked = []
    monkeypatch.setattr(postings, "fetch", lambda url: (asked.append(url) or REPLIES[url], None))
    assert postings.read(dict(ats=ats, board="acme", job_id="7")) == text and len(asked) == 1


@pytest.fixture
def bot(cfg, store):
    with worker_module.Worker(cfg, store, headless=True) as w:
        yield w


def test_the_text_is_kept_with_the_job(bot, store, add, monkeypatch):
    monkeypatch.setattr(postings, "read", lambda job: "Applications close on January 31, 2027.")
    job_id = add("ashby.html", "ashby")
    bot.prepare(store.get(job_id))
    assert store.get(job_id)["posting"] == "Applications close on January 31, 2027."
    # Later the site does not answer. The form is read all the same, and the text stays.
    monkeypatch.setattr(postings, "read", lambda job: {}["gone"])
    store.move(job_id, "new")
    assert bot.prepare(store.get(job_id)) == "questions"
    assert store.get(job_id)["posting"] == "Applications close on January 31, 2027."


def test_half_a_character_in_a_posting_does_not_stop_the_job(bot, store, add, monkeypatch):
    """A site that cuts a text off in the middle of an emoji sends this."""
    monkeypatch.setattr(postings, "read", lambda job: postings.plain(json.loads('"<p>Build robots \\ud83d</p>"')))
    job_id = add("greenhouse.html", "greenhouse")
    assert bot.prepare(store.get(job_id)) in ("ready", "questions") and store.get(job_id)["posting"] == "Build robots"


def test_a_refusal_that_only_the_posting_has(bot, store, add, monkeypatch):
    """Ashby shows the form without the description."""
    words = "We do not accept applications submitted by bots."
    monkeypatch.setattr(postings, "read", lambda job: f"About us.\n{words}")
    job_id = add("ashby.html", "ashby")
    assert bot.prepare(store.get(job_id)) == "yours" and words in store.get(job_id)["note"]
    assert form.forbids("Bachelor's degree required.\nYou will test applications using automated tools.") == ""


# -- the ready entries in answers.yaml ------------------------------------------

def ready_entries():
    lines = (TEMPLATES / "answers.yaml").read_text(encoding="utf-8").partition("# What pay")[2].splitlines()
    return yaml.safe_load("\n".join(line[2:] for line in lines if re.match(r"# (- match| +answer)", line)))


PAY, KNOWN, BOUND = range(3)


@pytest.mark.parametrize("entry, label", [
    (PAY, "Salary Requirements"), (PAY, "Desired Pay"), (PAY, "Desired Salary or Hourly Rate"), (PAY, "Desired Total Compensation?"),
    (PAY, "What are your compensation expectations for this role?"), (PAY, "What is your target salary or salary range?"),
    (PAY, "The pay for this internship is $50 per hour. What is your expected hourly pay?"),
    (PAY, "To make sure we agree, what base salary are you targeting?"),
    (KNOWN, "Are you a relative of any employee at Acme?"), (KNOWN, "Do you have any relatives employed by Acme?"),
    (KNOWN, "Do you know anyone who has been or is still employed by our organization?"), (KNOWN, "Related Employee(s)"),
    (KNOWN, "Are you acquainted with or related to any employee(s) of the company?"),
    (KNOWN, "Do you currently know anyone who works for Acme? If yes, please list their name."),
    (BOUND, "Are you subject to any agreements that may hinder your ability to work (e.g. non-compete)?"),
    (BOUND, "Do you have any contractual restrictions on your employment?"),
    (BOUND, "Are you subject to any restrictive covenants (e.g., non\u2011compete or non-solicitation agreements)?"),
    (BOUND, "Are you now (or will you be) subject to any agreement containing restrictions or covenants regarding non- competition?"),
    # Each of these asks something else, or something more.
    (None, "Does the compensation range stated in the job posting align with your expectations for this position?"),
    (None, "This is a paid internship with an hourly rate of $30. Would you be comfortable moving forward at this rate?"),
    (None, "If you are a relative to an employee at Acme, please list their name."),
    (None, "Were you referred by a current or previous Acme employee?"),
    (None, "Are you a current or former Acme employee?"),
    (None, "Are you a Government Official or a family member of a Government Official?"),
    (None, "Do you or anyone in your family have a personal and/or client connection to Acme?"),
    (None, "Are you currently bound by any non-compete or employment agreement?"),
    (None, "Do you have any agreements with prior employers (for example, non-compete or confidentiality agreements)?"),
    (None, "I agree to be bound by the terms set forth in the Applicant Non-Disclosure Agreement."),
    (None, "Do you have the unrestricted right to work in the United States?"),
])
def test_ready_entries_match_only_their_question(entry, label):
    entries = ready_entries()
    assert [i for i, e in enumerate(entries) if re.search(e["match"], label, re.I)] == ([] if entry is None else [entry])


def test_ready_entries_are_off_until_you_turn_them_on_and_never_force_a_choice():
    assert yaml.safe_load((TEMPLATES / "answers.yaml").read_text(encoding="utf-8")) is None
    ask = lambda label, kind, options: Resolver({}, ready_entries(), {}, "Acme").answer(Field(label, kind, True, options, 0)).value
    assert ask("Do you have any relatives employed by Acme?", "select", ["Yes", "No"]) == "No"
    assert ask("What are your desired hourly pay expectations?", "select", ["$30 - $39", "$40 - $49"]) is None
