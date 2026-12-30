"""How answers are chosen. The questions themselves, with what each made-up person must answer, are in questions.yaml."""
import time
from copy import deepcopy

import pytest

from applybot.answers import Field, Resolver, accept, choose, is_us, missing, span

from conftest import PROFILE
from people import PEOPLE

YN = ["Yes", "No"]


def ask(label, kind="text", options=(), location="New York, NY", company="Acme", custom=(), saved=None, profile=PROFILE):
    f = Field(label, kind, True, list(options))
    return Resolver(profile, list(custom), saved or {}, company, location).answer(f).value


def test_choose_needs_exactly_one_match():
    # Two ways to say yes means the plain one may be wrong for you.
    assert choose(["Yes", "Yes, with help", "No"], True) is None
    assert choose(["Yes", "Yes, with help", "No"], False) == "No"
    assert choose(["Yes, now", "Yes, later"], True) is None


def test_your_answers_win_and_company_beats_general():
    q = "Why do you want to work here?"
    custom = [{"match": "^why .*here", "company": "Acme", "answer": "Because {company}."}]
    assert ask(q, "textarea", custom=custom) == "Because Acme."
    assert ask(q, "textarea", custom=custom, company="Other") is None
    saved = {"*|why do you want to work here": "general", "acme|why do you want to work here": "specific"}
    assert ask(q, "textarea", saved=saved) == "specific"
    assert ask(q, "textarea", saved=saved, company="Other") == "general"


def test_empty_profile_answers_nothing():
    for label in ("First Name", "Are you a U.S. citizen?", "Do you require sponsorship?", "GPA", "Are you 18 years old?"):
        assert ask(label, profile={}) is None


def test_is_us():
    assert is_us("San Francisco, CA") and is_us("Remote in USA")
    assert is_us("London, UK") is False and is_us("Toronto, ON, Canada") is False
    assert is_us("Remote") is None and is_us("") is None
    assert is_us("London") is False and is_us("Dublin, OH") is True and is_us("Vancouver, WA") is True


def test_school_dates_stay_out_of_work_history():
    from applybot.answers import drop_job_dates
    r = Resolver(PROFILE, [], {}, "Acme", "")
    alone = [r.answer(Field("End date year", "text"))]
    drop_job_dates(alone)
    assert alone[0].value == "2028"
    mixed = [r.answer(Field(x, "text")) for x in ("Company name", "End date year")]
    drop_job_dates(mixed)
    assert mixed[1].value is None


def test_agreeing_with_one_company_is_not_agreeing_with_the_next():
    saved = {"*|privacy policy": "yes", "acme|privacy policy": "yes"}
    assert ask("Privacy Policy", "checkbox", saved=saved) == "yes"
    assert ask("Privacy Policy", "checkbox", saved=saved, company="Other") is None


@pytest.mark.parametrize("place, want", [
    ("SF", True), ("NYC", True), ("Austin, Texas", True), ("Albuquerque, New Mexico", True), ("New York, NY; London, UK", None),
    ("London or New York", None), ("Bengaluru, IN", None), ("Tel Aviv, IL", None), ("Toronto, CA", None), ("Ontario, CA", True),
    ("Milan, Italy", False), ("Zug", False), ("Tbilisi, Georgia", None),
    ("São Paulo", False), ("Zürich", False), ("Kraków", False), ("New York, NY, London", None), ("Paris, TX", True),
    ("Austin", True),
])
def test_where_a_job_is(place, want):
    assert is_us(place) is want


def test_dates_from_month_and_year_alone():
    p = deepcopy(PROFILE)
    p["education"] = dict(graduation_month=5, graduation_year="2028")
    assert ask("Expected graduation date", profile=p) == "May 2028"
    assert ask("End date month", profile=p) == "May"
    assert ask("When do you graduate?", "select", ["Fall 2027", "Spring 2028"], profile=p) == "Spring 2028"


def test_profile_that_contradicts_itself_is_not_used():
    odd = deepcopy(PROFILE)
    odd["work"]["needs_sponsorship"] = True  # and a citizen
    for q in ("Are you a U.S. citizen?", "Do you now or in the future require sponsorship?"):
        assert ask(q, "select", YN, profile=odd) is None


def test_quoted_yes_and_no_in_the_profile():
    p = deepcopy(PROFILE)
    p["work"] = dict(us_authorized="yes", us_citizen="No", needs_sponsorship="no", over_18="maybe")
    assert ask("Are you a U.S. citizen?", "select", YN, profile=p) == "No"
    assert ask("Are you authorized to work in the US?", "select", YN, profile=p) == "Yes"
    assert ask("Are you at least 18 years old?", "select", YN, profile=p) is None


def test_second_box_with_the_same_name_is_another_question():
    r = Resolver(PROFILE, [], {"*|please explain": "first", "*|please explain#1": "second"}, "Acme", "")
    assert r.answer(Field("Please explain", "text")).value == "first"
    assert r.answer(Field("Please explain", "text", n=1)).value == "second"
    assert r.answer(Field("Please explain", "text", n=2)).value is None
    assert r.answer(Field("Email", "text", n=1)).value is None  # a reference's, perhaps


def test_saved_boxes_come_back_together_or_not_at_all():
    q, saved = "Which offices suit you?", {"*|which offices suit you": ["Austin", "Boston"]}
    assert ask(q, "checkboxes", ["Austin", "Boston", "Chicago"], saved=saved) == ["Austin", "Boston"]
    assert ask(q, "checkboxes", ["Austin", "Chicago"], saved=saved) is None


def test_your_answer_that_does_not_fit_is_never_replaced_by_ours():
    q = "Are you willing to relocate?"
    assert ask(q, "select", YN, saved={"*|are you willing to relocate": "Only to Boston"}) is None
    assert ask(q, "select", YN, custom=[{"match": "relocate", "answer": "Only to Boston"}]) is None


def test_saved_eligibility_does_not_cross_borders():
    q = "Will you now or in the future require sponsorship?"
    saved = {"*|will you now or in the future require sponsorship": "No"}
    assert ask(q, "select", YN, saved=saved) == "No"
    assert ask(q, "select", YN, saved=saved, location="London, UK") is None
    assert ask(q, "select", YN, saved=saved, profile=PEOPLE["uk"]) is None  # true in London, not in New York
    assert ask("Do you need sponsorship in the UK?", "select", YN, location="London, UK",
               saved={"*|do you need sponsorship in the uk": "No"}) == "No"


def test_preferred_name():
    named = deepcopy(PROFILE)
    named["identity"]["preferred_name"] = "Sammy"
    assert ask("Preferred First Name", profile=named) == "Sammy"
    assert ask("Preferred First Name") == "Sam"  # required, and no other name given
    optional = Resolver(PROFILE, [], {}, "Acme").answer(Field("Preferred First Name", "text"))
    assert optional.value is None


@pytest.mark.parametrize("text, want", [
    ("May/June 2028", (5, 6)), ("Sept - Dec 2028", (9, 12)), ("05/2028", (5, 5)), ("2028", (1, 12)), ("Fall/Winter 2028", (9, 12)),
])
def test_reading_dates(text, want):
    assert span(text)[:2] == tuple(2028 * 12 + m for m in want)


def test_dates_with_unknown_words_are_not_read():
    for text in ("Other", "December 2027 (honours only)", "Already graduated", "Spring", "2027 or 2028 or 2029"):
        assert span(text) is None


def test_accept_and_missing():
    box = dict(kind="select", options=YN, label="Q", value=None, required=True)
    assert accept(box, " Yes ") == "Yes" and accept(box, "") is None
    with pytest.raises(ValueError):
        accept(box, "yes")
    boxes = {**box, "kind": "checkboxes"}
    assert accept(boxes, ["Yes", "made up"]) == ["Yes"] and accept(boxes, []) is None
    with pytest.raises(ValueError):
        accept({**box, "kind": "date", "options": []}, "next May")
    assert missing([box, {**box, "value": []}, {**box, "value": "No"}, {**box, "required": False}]) == [box, {**box, "value": []}]


def test_a_github_link_is_given_when_the_profile_has_one():
    profile = {**PROFILE, "identity": {**PROFILE["identity"], "github": "github.com/sam"}}
    assert ask("GitHub or portfolio link", profile=profile) == "github.com/sam"


def test_very_long_choices_do_not_hold_up_the_worker():
    """All other jobs wait while one form is read."""
    start = time.monotonic()
    assert ask("Are you authorized to work in the US?", "select", [f"{word} {'sponsor not are you ' * 500}" for word in YN]) is None
    assert time.monotonic() - start < 1
