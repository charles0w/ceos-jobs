"""End to end in a real browser, against local copies of the forms."""
import time
from pathlib import Path

import pytest

from conftest import approve, force
from applybot.links import greenhouse
from applybot.store import file_hash, plan_hash
from applybot.worker import Worker


def form_data(job, **by_label):
    out = {}
    for i, a in enumerate(job["answers"]):
        value = by_label.get(a["label"], a["value"])
        if value is not None and a["kind"] != "file":
            out[f"a{i}"] = value
    return out


def index_of(job, label):
    return next(i for i, a in enumerate(job["answers"]) if a["label"] == label)


REL = "Do you have any relatives employed by Acme?"


@pytest.mark.real_waits
def test_greenhouse_asks_then_submits_only_after_approval(worker, store, client, add, site):
    job_id = add("greenhouse.html", "greenhouse")
    assert worker.step() == "questions"
    job = store.get(job_id)
    values = {a["label"]: a["value"] for a in job["answers"]}
    assert values["First Name"] == "Sam"
    assert values["Will you now or in the future require visa sponsorship to work in the United States?"] == "No"
    assert values[REL] is None
    assert "Leave this empty" not in values  # the hidden trap field

    client(f"/job/{job_id}/save", do="approve", **form_data(job))  # still incomplete: must not go through
    assert store.get(job_id)["status"] == "questions"
    client(f"/job/{job_id}/save", do="save", **form_data(job, **{REL: "No"}))
    assert store.get(job_id)["status"] == "ready"
    assert worker.step() is None and site.received == []  # ready is not approved

    client(f"/job/{job_id}/save", do="approve", **form_data(store.get(job_id)))
    assert worker.step() == "submitted"
    assert len(site.received) == 1
    sent = site.received[0]
    assert (sent["first_name"], sent["q1"], sent["q2"], sent["trap"], sent["resume"]) == ("Sam", "No", "No", "", "resume.pdf")
    assert worker.step() is None and len(site.received) == 1


@pytest.mark.real_waits
def test_ashby(worker, store, client, add, site):
    job_id = add("ashby.html", "ashby")
    assert worker.step() == "questions"
    job = store.get(job_id)
    assert [a["label"] for a in job["answers"] if a["required"] and not a["value"]] == ["Why Acme?"]
    data = form_data(job, **{"Why Acme?": "Real reasons."})
    data[f"a{index_of(job, 'Which languages do you use?')}"] = ["Python"]
    client(f"/job/{job_id}/save", do="approve", **data)
    assert worker.step() == "submitted"
    assert site.received == [dict(name="Sam Lee", email="sam@example.com", auth=True, year="2028", python=True, go=False,
                                  why="Real reasons.", resume="resume.pdf")]


def test_answer_that_reveals_a_new_question_comes_back_to_you(worker, store, client, add, site):
    job_id = add("greenhouse.html", "greenhouse")
    worker.step()
    client(f"/job/{job_id}/save", do="approve", **form_data(store.get(job_id), **{REL: "Yes"}))
    assert worker.step() == "questions" and site.received == []
    job = store.get(job_id)
    assert "another question" in job["note"] and job["approved_hash"] is None
    assert [a["label"] for a in job["answers"] if a["required"] and not a["value"]] == ["Name them"]
    assert job["answers"][index_of(job, REL)]["value"] == "Yes"  # what you typed is still there
    client(f"/job/{job_id}/save", do="approve", **form_data(job, **{"Name them": "Alex Lee"}))
    assert worker.step() == "submitted" and site.received[0]["q3"] == "Alex Lee"


def test_changed_form_is_not_submitted(worker, store, client, add, site):
    html = (Path(__file__).parent / "fixtures/greenhouse.html").read_text(encoding="utf-8")
    site.pages["live.html"] = html
    job_id = add("live.html", "greenhouse")
    worker.step()
    client(f"/job/{job_id}/save", do="approve", **form_data(store.get(job_id), **{REL: "No"}))
    site.pages["live.html"] = html.replace("relatives employed by Acme", "felony convictions")
    assert worker.step() == "new" and site.received == []
    assert store.get(job_id)["approved_hash"] is None


def test_changed_resume_or_answers_void_the_approval(cfg, worker, store, client, add, site):
    for tamper in ("resume", "answers"):
        job_id = add(f"greenhouse.html?{tamper}", "greenhouse")
        worker.step()
        client(f"/job/{job_id}/save", do="approve", **form_data(store.get(job_id), **{REL: "No"}))
        if tamper == "resume":
            (cfg.home / "resume.pdf").write_bytes(b"%PDF-1.4 different")
        else:
            answers = store.get(job_id)["answers"]
            answers[0]["value"] = "Mallory"
            force(store, job_id, "approved", answers=answers)
        assert worker.step() == "new" and site.received == []
        store.move(job_id, "skipped")


def test_no_confirmation_is_never_retried(worker, store, client, add, site, monkeypatch):
    from applybot import form
    real = form.press_submit
    monkeypatch.setattr(form, "press_submit", lambda *a: real(*a, wait_ms=1500))
    job_id = add("greenhouse.html?mode=silent", "greenhouse")
    worker.step()
    client(f"/job/{job_id}/save", do="approve", **form_data(store.get(job_id), **{REL: "No"}))
    assert worker.step() == "check"
    assert worker.step() is None and len(site.received) == 1


def test_emailed_code_is_handed_to_you(worker, store, client, add):
    job_id = add("greenhouse.html?mode=code", "greenhouse")
    worker.step()
    client(f"/job/{job_id}/save", do="approve", **form_data(store.get(job_id), **{REL: "No"}))
    assert worker.step() == "yours"


def test_lever_is_filled_but_never_submitted(worker, store, client, add, site):
    job_id = add("greenhouse.html", "lever")
    worker.step()
    client(f"/job/{job_id}/save", do="approve", **form_data(store.get(job_id), **{REL: "No"}))
    assert worker.step() == "yours" and site.received == []
    assert worker.open_pages[job_id].locator("#first_name").input_value() == "Sam"


def test_crash_during_submit_is_not_retried(cfg, store, add):
    job_id = add("greenhouse.html", "greenhouse")
    force(store, job_id, "submitting")
    Worker(cfg, store)
    assert store.get(job_id)["status"] == "check"


def test_daily_limit(cfg, worker, store, add, site):
    cfg.settings["max_submitted_per_day"] = 0
    job_id = add("greenhouse.html", "greenhouse")
    worker.step()
    job = store.get(job_id)
    force(store, job_id, "approved", approved_hash=plan_hash(job["answers"], file_hash(job["resume"]), job["key"]))
    assert worker.step() is None and site.received == []


def test_daily_limit_counts_what_may_have_been_sent(cfg, worker, store, add, site):
    cfg.settings["max_submitted_per_day"] = 1
    unclear, waiting = add("greenhouse.html?1", "greenhouse"), add("greenhouse.html?2", "greenhouse")
    worker.step(), worker.step()
    force(store, unclear, "check")
    approve(store, waiting, **{REL: "No"})
    assert worker.step() is None and site.received == []


@pytest.fixture
def quick(cfg, store, monkeypatch):
    """A worker that reads any form at once, and what it said."""
    said = []
    monkeypatch.setattr("applybot.worker.notify", said.append)

    class Quick(Worker):
        def prepare(self, job):
            status = "ready" if job["title"] == "Easy" else "questions"
            self.store.move(job["id"], status, only_from=("new",), prepared_at=time.time(), answers=[{"key": "x#0"}])
            return status

    def new(n, title="Easy", age=0, **kw):
        job_id = store.add(greenhouse("acme", str(n)), company=f"Co{n}", title=title, url="https://x.example", source="feed",
                           posted_at=time.time() - age)
        force(store, job_id, "new", **kw)
        return job_id
    worker = Quick(cfg, store, headless=True)
    worker.said, worker.new = said, new
    return worker


def test_a_company_can_not_give_options_to_the_notifier(quick, monkeypatch):
    """On a Mac the text goes to osascript, which runs what comes after "-e"."""
    job_id = quick.new(1)
    force(quick.store, job_id, "approved", company='-e do shell script "open -a Calculator" --')
    monkeypatch.setattr(quick, "submit", lambda job: "submitted")
    quick.step()
    assert quick.said == ['Submitted: -e do shell script "open -a Calculator" --, Easy']


def test_one_notification_for_all_that_was_read(quick, cfg, store):
    cfg.settings["max_prepared_per_day"] = 5
    for n in range(8):
        quick.new(n, "Easy" if n < 2 else "Hard", age=n)
    while quick.step():
        assert quick.said == []
    assert quick.said == ["5 to review, 2 need no answers"] and store.counts()["new"] == 3
    assert quick.step() is None and len(quick.said) == 1
    pasted = quick.new(20, "Hard")
    with store.db() as db:
        db.execute("UPDATE jobs SET source='you' WHERE id=?", (pasted,))
    quick.step(), quick.step()
    assert quick.said[1:] == ["Review: Co20, Hard"]


def test_what_you_did_meanwhile_is_not_news(quick, store):
    job_id = quick.new(1)
    quick.step()
    store.move(job_id, "skipped")
    assert quick.step() is None and quick.said == []


def test_a_form_to_read_again_does_not_wait_behind_the_daily_limit(quick, cfg, store):
    cfg.settings["max_prepared_per_day"] = 0
    quick.new(1)
    again = [quick.new(2, age=9e6, note="Filled in again, because you changed your profile."),
             quick.new(3, age=9e6, answers=[{"key": "x#0"}])]
    while quick.step():
        pass
    assert store.counts() == {"new": 1, "ready": 2} and {store.get(i)["status"] for i in again} == {"ready"}


def test_other_websites_cannot_approve(store, client, add):
    job_id = add("greenhouse.html", "greenhouse")
    store.move(job_id, "ready")
    path = f"/job/{job_id}/save"
    assert client.raw.post(path, data={"do": "approve"}, base_url=client.base).status_code == 403
    assert client.raw.get("/", base_url="http://evil.example:8765").status_code == 403
    assert store.get(job_id)["status"] == "ready"


def test_remembered_answer_completes_other_waiting_jobs(worker, store, client, add):
    first, second = add("greenhouse.html?1", "greenhouse"), add("greenhouse.html?2", "greenhouse")
    worker.step(), worker.step()
    job = store.get(first)
    client(f"/job/{first}/save", do="save", **{f"r{index_of(job, REL)}": "company"}, **form_data(job, **{REL: "No"}))
    assert store.get(second)["status"] == "ready"


def test_a_control_that_will_not_fill_goes_to_you(worker, store, client, add, site):
    html = (Path(__file__).parent / "fixtures/greenhouse.html").read_text(encoding="utf-8")
    site.pages["stuck.html"] = html.replace("value.textContent = t;", "")  # the dropdown ignores the choice
    job_id = add("stuck.html", "greenhouse")
    assert worker.step() == "questions"
    assert "did not keep" in store.get(job_id)["note"]
    client(f"/job/{job_id}/save", do="approve", **form_data(store.get(job_id), **{REL: "No"}))
    assert worker.step() == "yours" and site.received == []


def test_unreadable_question_is_never_an_optional_blank(worker, store, add, site):
    html = (Path(__file__).parent / "fixtures/ashby.html").read_text(encoding="utf-8")
    site.pages["bare.html"] = html.replace("Are you legally authorized to work in the United States?", "")
    job_id = add("bare.html", "ashby")
    assert worker.step() == "questions"
    bare = [a for a in store.get(job_id)["answers"] if "no label" in a["label"]]
    assert bare and bare[0]["required"] and bare[0]["value"] is None
