"""Very different made-up people. Every question in questions.yaml is asked for each of them."""
from copy import deepcopy

from conftest import PROFILE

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
    "sam": PROFILE,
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
