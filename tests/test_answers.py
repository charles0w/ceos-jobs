import pytest

from applybot.answers import Field, Resolver, choose, is_us

from conftest import PROFILE

YN = ["Yes", "No"]


def ask(label, kind="text", options=(), location="New York, NY", company="Acme", custom=(), saved=None, profile=PROFILE):
    f = Field(label, kind, True, list(options))
    return Resolver(profile, list(custom), saved or {}, company, location).answer(f).value


@pytest.mark.parametrize("label, want", [
    ("Are you legally authorized to work in the United States?", "Yes"),
    ("Are you legally eligible to work in the U.S.?", "Yes"),
    ("Will you now or in the future require visa sponsorship?", "No"),
    ("Do you require sponsorship to work in the US?", "No"),
    ("Are you authorized to work in the US without sponsorship?", "Yes"),
    ("Are you a U.S. citizen?", "Yes"),
    ("Are you a U.S. Person (citizen or permanent resident)?", "Yes"),
    ("Are you at least 18 years old?", "Yes"),
    ("Are you willing to relocate?", "Yes"),
    ("Have you previously been employed by Acme?", "No"),
    ("Have you ever worked here?", "No"),
    ("Will you now or in the future require sponsorship for employment visa status (e.g., H-1B)?", "No"),
])
def test_known_yes_no(label, want):
    assert ask(label, "select", YN) == want


@pytest.mark.parametrize("label", [
    "Do you have the right to work in the UK?",
    "Are you authorized to work in Canada?",
    "Are you unable to work in the United States without restriction?",
    "Are you not authorized to work in the United States?",
    "Are you under 18 years of age?",
    "Which countries are you a citizen of?",
    "If yes, what type of visa do you hold?",
    "Do you have any relatives employed by Acme?",
    "Are you a citizen of Cuba, Iran, North Korea or Syria?",
    "Did a friend refer you?",
    "What is your current visa status?",
    "Are you currently employed by a client, partner, or competitor of Acme?",
    "Have you ever worked for Acme or any of its affiliates?",
    "Have you previously worked at a government agency?",
])
def test_never_guesses(label):
    assert ask(label, "select", YN) is None


def test_generic_country_depends_on_where_the_job_is():
    q = "Are you authorized to work in the country where this job is located?"
    assert ask(q, "select", YN) == "Yes"
    assert ask(q, "select", YN, location="London, UK") is None
    assert ask(q, "select", YN, location="Remote") is None
    assert ask("Are you authorized to work?", "select", YN, location="Toronto, Canada") is None


def test_former_employer_is_left_to_you():
    q = "Have you previously worked at Initech?"
    assert ask(q, "select", YN, company="Initech") is None


@pytest.mark.parametrize("label, want", [
    ("First Name", "Sam"), ("Legal last name", "Lee"), ("Full name", "Sam Lee"), ("E-mail", "sam@example.com"),
    ("LinkedIn Profile", "linkedin.com/in/sam"), ("Postal Code", "94704"), ("GPA", "3.8"),
    ("Expected graduation date", "May 2028"), ("How did you hear about us?", "Company website"),
    ("Emergency contact phone", None), ("Name a project you are proud of", None), ("What was your high school GPA?", None),
    ("Reference email", None), ("GitHub", None),
])
def test_text(label, want):
    assert ask(label) == want


def test_dropdown_uses_offered_spelling_or_nothing():
    assert ask("Degree", "select", ["Bachelor's", "Master's"]) == "Bachelor's"
    assert ask("Degree", "select", ["Associate", "PhD"]) is None
    assert ask("Are you a U.S. citizen?", "select",
               ["Yes, I am a citizen", "Yes, I am a permanent resident", "No"]) is None


def test_choose_needs_exactly_one_match():
    assert choose(["Yes", "Yes, with help", "No"], True) == "Yes"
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


def test_never_ticks_a_consent_box():
    assert ask("Documentation, including proof of U.S. citizenship and a signed NDA, will be required", "checkbox") is None
    assert ask("I am authorized to work in the United States", "checkbox") is None


def test_school_dates_stay_out_of_work_history():
    from applybot.answers import drop_job_dates
    r = Resolver(PROFILE, [], {}, "Acme", "")
    alone = [r.answer(Field("End date year", "text"))]
    drop_job_dates(alone)
    assert alone[0].value == "2028"
    mixed = [r.answer(Field(x, "text")) for x in ("Company name", "End date year")]
    drop_job_dates(mixed)
    assert mixed[1].value is None
