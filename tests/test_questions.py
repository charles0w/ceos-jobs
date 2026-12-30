"""Every question in questions.yaml, asked for every made-up person in people.py."""
from pathlib import Path

import pytest
import yaml

from applybot.answers import Field, Resolver, norm

from people import PEOPLE

# BaseLoader leaves every word as written. Otherwise Yes would become True, and 2028 a number.
ROWS = yaml.load((Path(__file__).parent / "questions.yaml").read_text(encoding="utf-8"), yaml.BaseLoader)
KNOWN = {"label", "help", "kind", "options", "place", "company", "answer", "why"}


def field(row):
    kind = row.get("kind", "select")
    return Field(row["label"], kind, True, row.get("options", ["Yes", "No"] if kind == "select" else []), help=row.get("help", ""))


def places(row):
    place = row.get("place", "New York, NY")
    return place if isinstance(place, list) else [place]


def wanted(answer, who):
    if isinstance(answer, dict):
        answer = answer.get(who, answer.get("everyone", "ask"))
    return None if answer == "ask" else answer


@pytest.mark.parametrize("row", ROWS, ids=lambda row: row["label"][:60].encode("ascii", "ignore").decode())
def test_question(row):
    answer = row["answer"]
    assert set(row) <= KNOWN, "a word that means nothing here"
    assert isinstance(answer, str) or set(answer) <= {"everyone", *PEOPLE}, "someone who is not in people.py"
    for place in places(row):
        got = {who: Resolver(p, [], {}, row.get("company", "Acme"), place).answer(field(row)).value for who, p in PEOPLE.items()}
        assert got == {who: wanted(answer, who) for who in PEOPLE}, place


def topics(row):
    """Which topics have something to say about a question, for anyone. A topic is one rule of Resolver._known."""
    f, q, found = field(row), norm(row["label"]), set()
    for p in PEOPLE.values():
        r = Resolver(p, [], {}, row.get("company", "Acme"), places(row)[0])
        found |= {name for name, claimed in {
            "eligibility": r._is_eligibility(q), "age": r._age(q, f)[0], "self_id": r._self_id(q, f)[0],
            **{name: getattr(r, f"_{name}")(q, f) is not None for name in ("identity", "education", "logistics")}}.items() if claimed}
    return found


def test_no_question_belongs_to_two_topics():
    """The rules are tried in order. While no two want the same question, that order cannot decide an answer,
    so a new rule in one topic cannot take a question from another."""
    both = {row["label"]: found for row in ROWS if len(found := topics(row)) > 1}
    assert not both
