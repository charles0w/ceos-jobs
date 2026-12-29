from copy import deepcopy

import pytest

from applybot.answers import Field, Resolver, accept, choose, is_us, missing, span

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
    two = ["Yes, I am a citizen", "Yes, I am a permanent resident", "No"]
    assert ask("Are you a U.S. citizen?", "select", two) == "Yes, I am a citizen"
    assert ask("Do you live nearby?", "select", two) is None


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


# -- a hand-checked set of real questions, answered for very different people ----------------------------
DECLINE = ["Prefer not to say"]


def person(work, studies, availability=None, identity=None, self_id=None):
    p = deepcopy(PROFILE)
    p["identity"].update(identity or {})
    p.update(work=work, availability=availability or {}, self_id=self_id or {})
    p["education"] = {"school": "Example University", **studies}
    return p


def studies(degree, month, year, season, **more):
    return dict(degree=degree, graduation=[f"{month} {year}", f"{season} {year}"], graduation_month=month,
                graduation_year=year, enrolled=True, **more)


BACHELOR = ["Bachelor's Degree", "Bachelor's"]
PEOPLE = {
    "citizen": person(dict(us_authorized=True, us_citizen=True, needs_sponsorship=False, over_18=True),
                      studies(BACHELOR, "May", 2028, "Spring", gpa=3.8, gpa_scale=4.0),
                      dict(relocate=True, in_person=True, start_date="2027-05-24"), self_id=dict.fromkeys(
                          ("gender", "race", "hispanic", "veteran", "disability"), DECLINE)),
    # Studies in the US on F-1: may work now, needs sponsorship later.
    "f1": person(dict(us_authorized=True, us_citizen=False, permanent_resident=False, us_person=False,
                      needs_sponsorship=True, needs_sponsorship_now=False, over_18=True),
                 studies(BACHELOR, "December", 2027, "Fall", gpa=3.4, gpa_scale=4),
                 dict(relocate=False, in_person=True), dict(phone="+91 98450 12345", last_name="Rao-Iyer"),
                 dict(gender=["Female", "Woman"], race=["Asian"], hispanic=False, veteran=False, disability=False)),
    # The same student who filled in only the first version of the profile.
    "f1_brief": person(dict(us_authorized=True, us_citizen=False, needs_sponsorship=True, over_18=True),
                       studies(BACHELOR, "December", 2027, "Fall", gpa=3.4)),
    "green": person(dict(us_authorized=True, us_citizen=False, permanent_resident=True, needs_sponsorship=False, over_18=True),
                    studies(BACHELOR, "May", 2029, "Spring", gpa=3.0, gpa_scale=4.0),
                    identity=dict(first_name="José", last_name="Núñez")),
    "uk": person(dict(us_authorized=False, us_citizen=False, permanent_resident=False, us_person=False,
                      needs_sponsorship=True, over_18=True),
                 studies(["BSc"], "June", 2027, "Summer"), dict(relocate=True),
                 dict(first_name="Siân", last_name="ap Rhys", phone="+44 7911 123456", city="Leeds", state="West Yorkshire",
                      state_code=None, zip="LS2 9JT", country="United Kingdom")),
    "phd": person(dict(us_authorized=True, us_citizen=True, needs_sponsorship=False, over_18=True),
                  studies(["PhD", "Doctorate"], "May", 2030, "Spring", gpa=4.9, gpa_scale=5),
                  identity=dict(first_name="Madonna", last_name="")),
    "minor": person(dict(us_authorized=True, us_citizen=True, needs_sponsorship=False, over_18=False),
                    studies(BACHELOR, "May", 2030, "Spring", gpa=3.95, gpa_scale=4.0), dict(relocate=False, in_person=True)),
}
Y, N, ASK = "Yes", "No", None


def check(label, want, options=YN, **more):
    """`want` lists the answer for each person; anyone not listed must be asked."""
    kind = "select" if options else "text"
    got = {who: ask(label, kind, options, profile=p, **more) for who, p in PEOPLE.items()}
    assert got == {who: want.get(who) for who in PEOPLE}


def everyone(value, **but):
    return {**dict.fromkeys(PEOPLE, value), **but}


@pytest.mark.parametrize("label, want", [
    ("Are you legally authorized to work in the United States?", everyone(Y, uk=N)),
    ("Do you now, or will you in the future, require sponsorship for employment visa status (e.g., H-1B)?",
     everyone(N, f1=Y, f1_brief=Y, uk=Y)),
    # Now and later are different answers for a student visa.
    ("Do you now require visa sponsorship for employment?", everyone(N, f1_brief=ASK, uk=Y)),
    ("Do you currently require sponsorship for employment visa status (e.g. H-1B visa, F1 visa, CPT)?",
     everyone(N, f1=ASK, f1_brief=ASK, uk=Y)),
    ("Would you require visa sponsorship at any time in the future?", everyone(N, f1=Y, f1_brief=Y, uk=Y)),
    ("Do you require sponsorship for employment visa status?", everyone(N, f1=ASK, f1_brief=ASK, uk=Y)),
    ("Will you now or anytime after graduation require sponsorship for a work visa in the US?", everyone(N, f1=Y, f1_brief=Y, uk=Y)),
    ("Will you require visa sponsorship to work for Acme?", everyone(N, f1=ASK, f1_brief=ASK, uk=Y)),
    ("Are you currently eligible to work in the US on a long term basis?", everyone(Y, f1=ASK, f1_brief=ASK, uk=N)),
    ("Are you authorized to work in the United States without sponsorship?", everyone(Y, f1=ASK, f1_brief=ASK, uk=N)),
    ("Are you legally authorized to work in the United States without requiring current or future employer sponsorship?",
     everyone(Y, f1=N, f1_brief=N, uk=N)),
    ("Are you authorized to work in the United States, on a full time basis without restriction?",
     everyone(Y, f1=ASK, f1_brief=ASK, uk=N)),
    ("Are you legally authorized to work in the United States for any employer?", everyone(Y, f1=ASK, f1_brief=ASK, uk=N)),
    ("Are you a U.S. citizen? Note: This information is required by Federal contracts.",
     everyone(Y, f1=N, f1_brief=N, green=N, uk=N)),
    ("Are you a US citizen, US national, legal permanent resident, asylee, or refugee?",
     everyone(Y, f1=N, f1_brief=ASK, uk=N)),
    ("This position may require access to export-controlled information. Are you a U.S. Person as defined by U.S. law?",
     everyone(Y, f1=N, f1_brief=ASK, uk=N)),
    ("Will you require CPT (Curricular Practical Training) work authorization under an F-1 visa to work in this role?",
     everyone(N, f1=ASK, f1_brief=ASK, uk=ASK)),
    ("This position requires a U.S. security clearance. Are you currently a U. S. citizen?",
     everyone(Y, f1=N, f1_brief=N, green=N, uk=N)),
    ("Does your work authorization require Acme to sponsor or renew an employment-based visa now or in the future?",
     everyone(N, f1=Y, f1_brief=Y, uk=Y)),
    ("Are you able to provide proof of U.S. citizenship?", everyone(Y, f1=N, f1_brief=N, green=N, uk=N)),
    ("If hired, can you provide proof of citizenship or verification of your legal right to work in the U.S.?", everyone(Y, uk=ASK)),
    ("Do you now, or will you in the future, need sponsorship to live and work in the United States?",
     everyone(N, f1=Y, f1_brief=Y, uk=Y)),
    ("Will you require CPT Authorization from your school to work as an intern?", dict(citizen=N, green=N, phd=N, minor=N)),
    ("At the time of application, are you 18+ years of age?", everyone(Y, minor=N)),
    ("Are you over the age of 18 ?", everyone(Y, minor=N)),
    ("On June 1st, 2027, will you be at least 18 years of age?", everyone(Y, minor=ASK)),
    ("Are you currently enrolled in a PhD program?", everyone(N, phd=Y)),
    ("Are you currently enrolled in a Bachelors or Masters program?", everyone(Y, phd=N)),
    ("Are you graduating in Spring 2028 or later?", everyone(Y, f1=N, f1_brief=N, uk=N)),
    ("Are you currently enrolled in a bachelor's degree program with anticipated graduation between December 2027 and June 2028?",
     dict(citizen=Y, f1=Y, f1_brief=Y, green=N, uk=N, phd=N, minor=N)),
    ("Is your current GPA a 3.0 or above?", dict(citizen=Y, f1=Y, green=Y, minor=Y)),
    # The list means the same in any order.
    ("Are you a lawful permanent resident, refugee, asylee, or U.S. citizen?", everyone(Y, f1=N, f1_brief=ASK, uk=N)),
    ("Are you a refugee, asylee, lawful permanent resident or citizen of the United States?", everyone(Y, f1=N, f1_brief=ASK, uk=N)),
    ("Are you a protected individual as defined by 8 U.S.C. 1324b(a)(3) of U.S. law?", everyone(Y, f1=N, f1_brief=ASK, uk=N)),
    # An open last choice can still make a yes, but never a no.
    ("Are you a U.S. citizen, lawful permanent resident of the U.S., protected individual as defined by 8 U.S.C. 1324b(a)(3), or "
     "eligible to obtain the required authorizations from the U.S. Department of State as required to conform to U.S. Government "
     "space technology export regulations, including the International Traffic in Arms Regulations (ITAR)?",
     everyone(Y, f1=ASK, f1_brief=ASK, uk=ASK)),
    ("Are you a U.S. person or can you obtain an export authorization?", everyone(Y, f1=ASK, f1_brief=ASK, uk=ASK)),
    *((q, everyone(Y, f1=ASK, f1_brief=ASK, uk=N)) for q in (
        "Are you authorized to work in the US without CPT or OPT?",
        "Are you eligible to work in the US outside of CPT/OPT?",
        "Are you authorized to work in the US without the use of OPT or CPT?",
        "Are you authorized to work in the US without employer assistance?",
        "Are you authorized to work in the US without needing an H-1B?")),
    ("Will you require sponsorship within the next 6 months?", everyone(N, f1=ASK, f1_brief=ASK, uk=Y)),
    ("Do you need to renew your visa?", everyone(N, f1=ASK, f1_brief=ASK, uk=ASK)),
    ("Will you require green card sponsorship?", everyone(N, f1=ASK, f1_brief=ASK, uk=ASK)),
    ("Are you on a CPT/OPT/F1 visa?", dict(citizen=N, green=N, phd=N, minor=N)),
])
def test_yes_no_for_everyone(label, want):
    check(label, want)


@pytest.mark.parametrize("label", [
    "Do you require work authorization?",  # permission to work, or help to get it?
    "Are you a U.S. Citizen currently residing in the U.S.?",
    "Are you eligible to obtain and maintain a U.S. Government Clearance (Requires U.S Citizenship)?",
    "Have you ever relinquished, abandoned, or lost citizenship, nationality or permanent residence in the United States?",
    "Since obtaining your most recent citizenship, did you become a permanent resident in any other country/region?",
    "If under 18 years of age, can you furnish a work permit to authorize your employment",
    "Are you legally authorised to work in the US and able to work from the Houston office for the full internship?",
    "Are you authorized to work in the US? Will you need sponsorship?",
    "If your scope of work requires exposure to U.S. Controlled Technology and you are a Non-US Person, will you be able to help?",
    "If no, are you willing to relocate?",
    "Are you authorized to work in Elbonia?",
    "Work authorization under university programs (such as CPT) is granted solely by academic institutions.",
    "I hereby authorize Acme to contact my previous employers and universities.",
    "Do you attest to the following statement? Acme does not discriminate on account of citizenship status.",
    "I have read and understand the Export Control statement included in the job description above.",
    "Do you have 18 years of experience?",
    "Are you currently a student at an accredited university studying nursing?",
    "Is your eligibility based on a work visa?",
    "Are you a citizen of Cuba, Iran, Sudan or Syria?",
    "Are you a natural born U.S. citizen?",
    "Are you a U.S. citizen or eligible for citizenship?",
    "Are you authorized to work overtime in the US?",
    "Have you ever worked in the US without authorization?",
    "Have you ever required sponsorship in the US?",
    "Did you need visa sponsorship at your last job?",
    "Do you have any restrictions on your authorization to work in the United States?",
    "Is your authorization to work in the US temporary?",
    "Would you accept the job without visa sponsorship?",
    "Are you between 16 and 18 years of age?",
    "Were you at least 18 years old when you started college?",
    "Is your GPA at least 3.0 out of 5.0?",
    "Have you worked for Acme's competitors?",
    "Are you willing to work onsite and travel?",
    "Are you a full-time student?",
    "Can you provide documentary proof today that you will never require sponsorship from Acme?",
    "If hired for this position, are you willing to self-relocate?",
    "Please acknowledge the following: all new hires come onsite for orientation. Are you able to meet this requirement?",
    "Will you graduate after the internship and start full-time?",
    "Are you a non-U.S. person?",
    "Are you a non U.S. person?",
    "Are you considered a non-U.S. Person under ITAR?",
    "Are you a U.S. person who is not a citizen?",
    "Are you a U.S. citizen under 18?",
    "Are you a protected individual under U.S. law?",
    "Are you authorized to work in the US for the next 3 years?",
    "Are you authorized to work in the US for at least 24 months?",
    "Will you be authorized to work in the US in 2029?",
    "Are you authorized to work on ITAR-controlled technology in the US?",
    "Are you authorized to work in the United States on export-controlled projects?",
    "Are you eligible to work on U.S. government contracts?",
    "Are you authorized to work in the US as a contractor?",
    "Are you currently employed in the US without work authorization?",
    "Do you require sponsorship, or are you authorized to work in the US?",
    "Do you have US work authorization or require sponsorship?",
    "Do you have US work authorization, such as OPT or CPT?",
    "Do you require visa sponsorship or relocation assistance?",
    "Do you require visa sponsorship or any other assistance?",
    "Do you require relocation assistance or sponsorship?",
    "Do you require sponsorship or any workplace accommodations?",
    "Do you require support or sponsorship?",
    "Do you need sponsorship for housing in the US?",
    "Are you at least 18 years of age and able to lift 50 pounds?",
    "Are you at least 18 years old with a valid driver's license?",
    "Are you at least 18 years old and have a high school diploma?",
    "Are you 18 years or older and enrolled in a PhD program?",
    "Are you at least 18 years of age and a resident of California?",
    "Are you at least 18 or at least 21 years old?",
    "Are you able to work onsite, including night shifts?",
    "Are you able to work on-site 7 days a week?",
    "Are you willing to work onsite at least 5 days a week?",
    "Are you willing to work onsite or only remote?",
    "Do you prefer remote or are you open to in-person work?",
    "Are you comfortable working on-site in a facility with hazardous chemicals?",
    "Are you able to work on-site in Houston with your own transportation?",
    "Are you able to work onsite starting January 5?",
    "Are you able to work onsite immediately?",
    "Are you comfortable working from the office in Bangalore?",
    "Are you willing to work from our London office?",
    "Are you willing to work from our Nairobi office?",
    "This role requires night shifts onsite. Are you able to meet this requirement?",
    "Are you willing to relocate to Edinburgh?",
    "Are you willing to relocate now?",
    "Are you willing to relocate outside the US?",
    "Are you open to relocating our office?",
    "Are you able to work onsite every day?",
    "Are you willing to relocate or work remotely?",
    "Do you have experience working with refugees in the US?",
    "Do you have experience working with veterans?",
    "Have you worked with veterans before?",
    "Do you have experience teaching students with a disability?",
    "Do you live with a person with a disability?",
    "Are you related to a veteran?",
    "Are you a veteran developer?",
    "Do you speak to Hispanic customers?",
    "Is your current GPA at least 3.0 in your computer science courses?",
    "Did a recruiter ask about your disability accommodations at your last job in 2020 when you were employed by us as an intern?",
])
def test_nobody_is_answered(label):
    check(label, {})


@pytest.mark.parametrize("label", [
    "By typing my name below, I confirm that the facts in this application are true. I authorize Acme to verify them.",
    "I certify that the facts set forth in this Application for Employment are true and complete. The employer may check "
    "my authorization to work.",
    "Is there any other context you’d like to share about your U.S. Immigration sponsorship needs?",
    "If Citizenship Status Other, please explain:",
    "If you selected “Other” above, please enter your anticipated graduation month and year.",
    "Other: How did you hear about this opportunity?",
    "How did you hear about this role in more details",
    "How did you learn Python?",
    "How did you find your last internship?",
    "How soon after your graduation date can you start?",
    "What is your intended undergraduate minor, and when did you choose it?",
    "Please include where you will be located during the internship (city, state).",
    "Please include your earliest start date and latest end date.",
    "What is your permanent address?",
    "Legal name of employer",
    "Which university did you visit?",
    "When can you start school?",
    "When is the date of your graduation ceremony?",
    "What GPA do you expect?",
    "We are accepting candidates throughout the state of Oklahoma. Where do you live in Oklahoma?",
    "How did you find the assessment?",
    "How did you hear back from us last time?",
    "What gender studies classes have you taken?",
    "Race you have run",
    "What city and state is the college/university located in?",
    "If you're a current student please outline the program and expected year of graduation.",
    "Legal Name (if different than above)",
    "Highest degree currently held",
    "GPA in %",
    "Percentage GPA",
    "GPA / 100",
    "GPA out of 4.3",
    "Desired start date",
])
def test_text_boxes_nobody_should_fill(label):
    check(label, {}, options=())


STATUS = ["(a) U.S. citizen or national of the United States", "(b) U.S. lawful permanent resident",
          "(c) Refugee under 8 U.S.C. 1157", "(d) Asylee under 8 U.S.C. 1158", "None of the above"]
NOW_LATER = ["No – I am authorized to work and will not require sponsorship now or in the future (e.g., U.S. citizen)",
             "Yes – I am authorized to work now, but will require sponsorship in the future (e.g., H-1B, OPT)",
             "Yes – I am not currently authorized to work in the U.S. and will require sponsorship",
             "N/A – I am not located in the U.S."]
EMPLOYER = ["I am authorized to work in the United States for any employer",
            "I am authorized to work in the United States for my present employer only",
            "I require sponsorship to work in the United States", "I am not authorized to work in the United States",
            "My status to work in the United States is unknown"]
ATTAINED = ["High School Diploma", "Some College", "Associate's Degree", "Bachelor's Degree", "Master's Degree", "PhD"]
FOREIGN = ["Yes-I hold a temporary visa status that expires, and I will require sponsorship now or in the future",
           "No-I hold a visa status that provides work authorization and will never require sponsorship",
           "N/A-I am a US citizen or US Resident (Green Card holder)"]


@pytest.mark.parametrize("label, options, want", [
    ("Citizenship Status", STATUS, dict(citizen=0, phd=0, minor=0, green=1, f1=4, uk=4)),
    ("Do you currently, or will you in the future, require an employer to sponsor your employment authorization to work in the "
     "United States?", NOW_LATER, dict(citizen=0, phd=0, minor=0, green=0, f1=1, f1_brief=1)),
    ("Are you legally authorized to work in the United States?", EMPLOYER, dict(citizen=0, phd=0, minor=0, green=0)),
    ("Are you legally authorised to work full-time in the country where this job is based?",
     ["Yes, no restriction.", "Yes, but I will need sponsorship in the future.", "No, I need sponsorship now."],
     dict(citizen=0, phd=0, minor=0, green=0, f1=1, uk=2)),
    ("Which statement about your status in the US is true?",
     ["I am not a U.S. citizen", "I am a citizen of another country", "I am a U.S. citizen"], {}),
    ("Do you need visa sponsorship to work in the US?",
     ["I do not need sponsorship now, but will in the future", "I need sponsorship now", "I will never need sponsorship"],
     dict(citizen=2, phd=2, minor=2, green=2, f1=0, uk=1)),
    ("If you are a foreign national, will you now or in the future require sponsorship for employment visa status?", FOREIGN, {}),
    ("Are you currently eligible to work in the United States?",
     ["Yes, I am currently eligible to work in the location where this role is based.",
      "No, I am not currently eligible to work in the location where this role is based."], everyone(0, uk=1)),
    ("What is your GPA?", ["< 3.0", "3.0 - 3.4", "3.5 - 3.9", "4.0 - 4.4", "4.5 - 5.0", "Other / Not Applicable"],
     dict(citizen=2, f1=1, green=1, phd=4)),
    ("What is your GPA on a 4-point scale?", ["2.9 or Below", "3.0 - 3.4", "3.5 - 4.0"], dict(citizen=2, f1=1, green=1, minor=2)),
    ("What is your GPA?", ["Below 3.2", "3.21 - 3.5", "3.51+"], dict(citizen=2, f1=1, green=0, minor=2)),
    ("What is your expected graduation date?", ["Before Fall 2027", "Fall 2027", "Spring 2028", "Summer 2028", "After Summer 2028"],
     dict(citizen=2, f1=1, f1_brief=1, green=4, uk=0, phd=4, minor=4)),
    ("What is your expected graduation month and year?", ["December 2027", "May/June 2028", "January 2029 or later", "Other"],
     dict(citizen=1, f1=0, f1_brief=0, green=2, phd=2, minor=2)),
    ("When do you graduate?", ["Sept - Dec 2027", "Jan - April 2028", "May - Aug 2028", "Other"],
     dict(citizen=2, f1=0, f1_brief=0)),
    ("What is your anticipated graduation year?", ["2026 & earlier", "2027", "2028", "2029+", "Already graduated"],
     dict(citizen=2, f1=1, f1_brief=1, green=3, uk=1, phd=3, minor=3)),
    ("Please list your current cumulative GPA.", ["0-09", "10-19", "80 - 89", "90 - 100"], {}),
    ("Current Level of Education", ["Some College", "Pursuing Bachelors degree", "Bachelors Degree", "Masters Degree"],
     everyone(1, phd=ASK)),
    ("What state and country do you currently reside in?", ["United States", "United Kingdom", "USA-CA"], {}),
    # Someone still studying does not hold the degree yet.
    *((q, ATTAINED, {}) for q in (
        "What is the highest level of education you currently hold?", "What is the highest degree you currently have?",
        "What is your current level of education?", "What degree do you currently hold?",
        "What degree will you pursue after your internship?")),
    ("Are you authorized to work in the US?", ["Yes, authorized for at least 3 years", "No"], dict(uk=1)),
    ("When do you expect to graduate with your PhD?", ["2028", "2029", "2030"], dict(phd=2)),
    ("What degree are you currently pursuing?", ["Undergraduate", "Master's", "PhD", "Other"], everyone(0, phd=2)),
    ("What is your highest level of education completed?", ["High School Diploma/GED", "Bachelors Degree", "PHD"], {}),
    ("Please identify the highest degree currently in progress.", ["BA currently pursuing", "BS currently pursuing", "PhD received",
                                                                   "PhD currently pursuing"], dict(phd=3)),
    ("What country do you currently reside in?", ["Canada", "United Kingdom", "United States of America"],
     everyone(2, uk=1, f1=ASK)),  # his phone has an Indian code, and "Country" may be the code
    ("Gender", ["Male", "Female", "Decline To Self Identify"], dict(citizen=2, f1=1)),
    ("Veteran Status", ["I am not a protected veteran", "I identify as one or more of the classifications", "I don't wish to answer"],
     dict(citizen=2, f1=0)),
    ("Disability Status", ["Yes, I have a disability, or have had one in the past",
                           "No, I do not have a disability and have not had one in the past", "I do not want to answer"],
     dict(citizen=2, f1=1)),
    ("Will you require visa sponsorship from Acme to begin this internship?", ["Yes", "No", "Maybe/I don't know"],
     everyone(1, uk=0, f1_brief=ASK)),
])
def test_choices_for_everyone(label, options, want):
    check(label, {who: None if i is None else options[i] for who, i in want.items()}, options)


@pytest.mark.parametrize("label, want", [
    ("Undergraduate GPA", dict(citizen="3.8", f1="3.4", f1_brief="3.4", green="3.0", minor="3.95")),
    ("Graduation Date (MM/YYYY)", dict(citizen="05/2028", f1="12/2027", f1_brief="12/2027", green="05/2029", uk="06/2027",
                                       phd="05/2030", minor="05/2030")),
    ("If located in the US, in what city and state do you reside?", everyone("Berkeley, California", uk=ASK)),
    ("Please provide your full legal name as it appears on your government ID", {}),
    ("Family name", everyone("Lee", f1="Rao-Iyer", green="Núñez", uk="ap Rhys", phd=ASK)),
    ("Last Name", everyone("Lee", f1="Rao-Iyer", green="Núñez", uk="ap Rhys", phd=ASK)),
    ("Full Name", everyone("Sam Lee", f1="Sam Rao-Iyer", green="José Núñez", uk="Siân ap Rhys", phd="Madonna")),
])
def test_text_for_everyone(label, want):
    check(label, want, options=())


def test_office_needs_both_presence_and_moving():
    office = "This role requires you to work onsite 5 days a week at our San Jose location. Is that a requirement you can meet?"
    check(office, dict(citizen=Y))
    check("Are you willing to work onsite 5 days per week?", dict(citizen=Y))
    check("Are you able to work on-site at our office for 12 weeks this summer?", {})
    check("Are you able to commute to Seattle for an in-person internship?", {}, ["Yes", "No - willing to relocate"])


def test_relocation_no_means_the_job_is_elsewhere():
    q = "Are you willing to relocate?"
    check(q, dict(citizen=Y, uk=Y, f1=N, minor=N), location="Austin, TX")
    check(q, dict(citizen=Y, uk=Y), location="San Jose, CA")   # they may live near enough already
    check("Are you local or willing to relocate?", dict(citizen=Y, uk=Y), location="Austin, TX")
    check(q, {}, location="London, UK")
    # Someone who lives there should be able to pick the third choice.
    there = [*YN, "Not applicable, I wouldn't need to relocate"]
    check(q, {}, there, location="Berkeley, CA")
    check(q, dict(citizen=Y, f1=N, minor=N), there, location="Austin, TX")


@pytest.mark.parametrize("place", ["São Paulo", "Zürich", "Montréal, QC", "Kraków", "Edinburgh", "Nairobi", "New York, NY; London",
                                   "New York, NY, London", "New York, NY; Edinburgh", "Remote", ""])
def test_moving_is_agreed_to_only_within_the_us(place):
    check("Are you willing to relocate?", {}, location=place)
    check("Are you able to work onsite?", {}, location=place)
    check("Are you authorized to work in the country where this job is located?", {}, location=place)


def test_sponsor_names_are_not_mistaken_for_conditions():
    check("Will you require Gelber Group to sponsor you for a visa now or in the future?", everyone(N, f1=Y, f1_brief=Y, uk=Y))
    check("Are you authorized to work in the United States for Torc Robotics?", everyone(Y, uk=N))
    # Every Word Is Capitalized here, so capitals say nothing.
    check("Do You Require Sponsorship For Housing In The US?", {})


def test_agreeing_with_one_company_is_not_agreeing_with_the_next():
    saved = {"*|privacy policy": "yes", "acme|privacy policy": "yes"}
    assert ask("Privacy Policy", "checkbox", saved=saved) == "yes"
    assert ask("Privacy Policy", "checkbox", saved=saved, company="Other") is None


def test_office_abroad_or_unknown_is_asked():
    for where in ("London, UK; New York, NY", "Remote", "Bengaluru, IN"):
        check("Will you now or in the future require sponsorship?", {}, location=where)
    q = "Do you require visa sponsorship (e.g. H-1B in the US) to work in the country to which you are applying?"
    check(q, {}, location="London, UK")
    check("Will you require sponsorship in the country specified for this position? For example, in the U.S. an H-1B.", {},
          location="London, UK")
    assert ask("Are you authorized to work for US?", "select", YN, location="London, UK") is None


@pytest.mark.parametrize("place, want", [
    ("SF", True), ("NYC", True), ("Austin, Texas", True), ("Albuquerque, New Mexico", True), ("New York, NY; London, UK", None),
    ("London or New York", None), ("Bengaluru, IN", None), ("Tel Aviv, IL", None), ("Toronto, CA", None), ("Ontario, CA", True),
    ("Milan, Italy", False), ("Zug", False), ("Tbilisi, Georgia", None),
    ("São Paulo", False), ("Zürich", False), ("Kraków", False), ("New York, NY, London", None), ("Paris, TX", True),
    ("Austin", True),
])
def test_where_a_job_is(place, want):
    assert is_us(place) is want


def test_moving_abroad_is_never_assumed():
    assert ask("Are you willing to relocate to London?", "select", YN) is None
    assert ask("Are you willing to relocate?", "select", YN, location="New York, NY; London, UK") is None


def test_dates_from_month_and_year_alone():
    p = deepcopy(PROFILE)
    p["education"] = dict(graduation_month=5, graduation_year="2028")
    assert ask("Expected graduation date", profile=p) == "May 2028"
    assert ask("End date month", profile=p) == "May"
    assert ask("When do you graduate?", "select", ["Fall 2027", "Spring 2028"], profile=p) == "Spring 2028"


def test_statements_and_single_choices_are_yours():
    assert ask("How did you hear about us?", "select", ["Company website"]) is None
    assert ask("Are you a U.S. citizen?", "select", ["Yes"]) is None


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


def test_yes_with_extra_words():
    q = "Are you willing to relocate?"
    assert ask(q, "select", ["Yes, I am willing to relocate", "No"]) == "Yes, I am willing to relocate"
    assert ask(q, "select", ["Yes, and I live nearby", "No"]) is None
    assert ask("Have you worked at Acme?", "select", ["I have never worked at Acme", "I am a current Acme employee"]) \
        == "I have never worked at Acme"


def test_own_careers_page_is_the_company_website():
    q = "How did you hear about this job?"
    assert ask(q, "select", ["LinkedIn", "Acme Careers Page", "Acme employee", "Other"]) == "Acme Careers Page"
    assert ask(q, "select", ["LinkedIn", "University Careers Page", "Other"]) == "Other"


def test_preferred_name():
    named = deepcopy(PROFILE)
    named["identity"]["preferred_name"] = "Sammy"
    assert ask("Preferred First Name", profile=named) == "Sammy"
    assert ask("Preferred First Name") == "Sam"  # required, and no other name given
    optional = Resolver(PROFILE, [], {}, "Acme").answer(Field("Preferred First Name", "text"))
    assert optional.value is None


def test_date_box_gets_a_full_date_or_nothing():
    assert ask("What is your earliest start date?", "date", profile=PEOPLE["citizen"]) == "2027-05-24"
    assert ask("Expected graduation date", "date") is None
    assert ask("What is your earliest start date (MM/DD/YYYY)?", profile=PEOPLE["citizen"]) == "05/24/2027"
    assert ask("What is your earliest available start date?", "select", ["April 2027", "May 2027"],
               profile=PEOPLE["citizen"]) == "May 2027"


@pytest.mark.parametrize("text, want", [
    ("May/June 2028", (5, 6)), ("Sept - Dec 2028", (9, 12)), ("05/2028", (5, 5)), ("2028", (1, 12)), ("Fall/Winter 2028", (9, 12)),
])
def test_reading_dates(text, want):
    assert span(text)[:2] == tuple(2028 * 12 + m for m in want)


def test_dates_with_unknown_words_are_not_read():
    for text in ("Other", "December 2027 (honours only)", "Already graduated", "Spring", "2027 or 2028 or 2029"):
        assert span(text) is None


def test_only_a_resume_box_gets_the_resume():
    for label, want in (("Resume/CV", "résumé"), ("Résumé", "résumé"), ("Cover Letter", None), ("Transcript", None),
                        ("Resume and cover letter in one file", None)):
        assert ask(label, "file") == want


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


@pytest.mark.parametrize("label", [
    "School & Expected Graduation Date", "University and graduation year", "Graduation date and school", "Degree and expected graduation date",
    "Name of school / graduation year"])
def test_two_things_in_one_box_are_asked(label):
    """Answering only the date would leave out the school."""
    check(label, {}, options=())


@pytest.mark.parametrize("label, options, want", [
    ("Please select your State", ("California", "Michigan"), "California"), ("Please confirm your City and State", (), "Berkeley, California"),
    ("Please confirm which country you currently reside in", ("Albania", "United States"), "United States"),
    ("GitHub or portfolio link", (), "github.com/sam")])
def test_plain_facts_in_other_words(label, options, want):
    profile = {**PROFILE, "identity": {**PROFILE["identity"], "github": "github.com/sam"}}
    assert ask(label, "select" if options else "text", options, profile=profile) == want


@pytest.mark.parametrize("label, help, want", [
    ("Full Name", "What is your full name?", "Sam Lee"), ("Email", "What is your email address?", "sam@example.com"),
    ("Location", "Which office do you prefer?", None), ("Email", "Is this your school address?", None), ("Name", "Who referred you?", None)])
def test_a_question_under_the_label_must_agree_with_it(label, help, want):
    r = Resolver(PROFILE, [], {}, "Acme", "New York, NY")
    assert r.answer(Field(label, "text", True, help=help)).value == want


@pytest.mark.parametrize("label, want", [("Full Name (First Name & Last Name)", "Sam Lee"), ("Legal Surname", "Lee")])
def test_names_in_other_words(label, want):
    assert ask(label) == want
