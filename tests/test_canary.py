"""scripts/canary.py, the weekly practice run. No real site is asked here."""
import importlib.util
from pathlib import Path

import pytest

from applybot import config, finder, links, rehearse

spec = importlib.util.spec_from_file_location("canary", Path(__file__).parent.parent / "scripts/canary.py")
canary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(canary)

RESUME = dict(label="Resume", kind="file", required=True, value="résumé", source="profile")
NAME = dict(label="Name", kind="text", required=True, value="Sam Lee", source="profile")
APPLICATION = {"url": "https://boards.greenhouse.io/acme/jobs/1"}
SAVED = {"url": "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiSetFormValue"}


def report(answers=(NAME, RESUME), sent=(APPLICATION,), result="check"):
    return dict(answers=list(answers), would_send=list(sent), prepared="ready", result=result)


@pytest.mark.parametrize("found, said", [
    (report(), None),
    (report([]), "no questions found"),
    (report([RESUME, dict(NAME, label="(question with no label, see the preview)")]), "1 without a label"),
    (report([NAME]), "nowhere to put the résumé"),
    (report([NAME, dict(RESUME, label="Transcript", value=None)]), "nowhere to put the résumé"),
    (report(sent=[], result="yours"), "no application to catch"),
    (report(sent=[SAVED], result="yours"), "no application to catch"),  # filled in, but never pressed
])
def test_what_counts_as_a_changed_site(found, said):
    assert (canary.problems(found) == []) == (said is None) and (said or "") in " ".join(canary.problems(found))


@pytest.mark.parametrize("reports, works, tried", [
    ([report()], True, 1), ([report([]), OSError("offline"), report()], True, 3), ([report([])] * 5, False, 3)])
def test_one_odd_posting_is_not_a_changed_site(monkeypatch, capsys, reports, works, tried):
    found = [links.greenhouse(f"acme{n}", str(n)) for n in range(9)]
    left = list(reports)

    def run(cfg, url):
        got = left.pop(0)
        if isinstance(got, Exception):
            raise got
        return got
    monkeypatch.setattr(rehearse, "run", run)
    monkeypatch.setattr(finder, "read_board", lambda ats, board: ([{"key": links.greenhouse(board, board[4:]).key}] if board != "acme0" else [], None))
    assert canary.look(None, "greenhouse", found) is works
    said = capsys.readouterr().out
    assert len(reports) - len(left) == tried and "Sam" not in said and "acme0" not in said and ("FAILED  greenhouse" in said) != works


def test_postings_come_from_the_feed_one_per_company(monkeypatch):
    ashby = "https://jobs.ashbyhq.com/acme/%s1111111-1111-1111-1111-111111111111"
    row = dict(active=True, company_name="Acme", title="Software Engineer Intern", category="Software", locations=["New York, NY"], terms=["Fall 2031"])
    urls = [ashby % 1, ashby % 2, "https://job-boards.greenhouse.io/newco/jobs/5", "https://careers.example/jobs?gh_jid=6", "https://jobs.lever.co/a/b"]
    monkeypatch.setattr(finder, "fetch", lambda url: ([{**row, "url": u} for u in urls], None))
    assert [(link.ats, link.board) for link in canary.postings(config.USUAL)] == [("ashby", "acme"), ("greenhouse", "newco")]


def test_the_made_up_person_is_a_complete_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLYBOT_HOME", "")  # so that it is put back afterwards
    cfg = canary.made_up(tmp_path)
    assert cfg.profile["identity"]["first_name"] == "Sam" and cfg.resume_for("Intern").is_file() and cfg.home == tmp_path
