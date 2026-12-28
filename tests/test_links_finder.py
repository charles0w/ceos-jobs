import time

import pytest

from applybot import finder, links

U = "7e0dafe8-3eec-442e-aa76-a4d84d779fb1"


@pytest.mark.parametrize("url, ats, board", [
    ("https://job-boards.greenhouse.io/clear/jobs/8501848?utm_source=Simplify", "greenhouse", "clear"),
    ("https://boards.greenhouse.io/embed/job_app?for=clear&token=8501848", "greenhouse", "clear"),
    ("https://stripe.com/jobs/search?gh_jid=8501848", "greenhouse", None),
    (f"https://jobs.ashbyhq.com/replit/{U}/application?embed=true", "ashby", "replit"),
    (f"https://jobs.lever.co/palantir/{U}/apply", "lever", "palantir"),
    ("https://intel.wd1.myworkdayjobs.com/External/job/x_1", "workday", None),
    ("https://example.com/careers/1", "other", None),
])
def test_parse(url, ats, board):
    link = links.parse(url)
    assert (link.ats, link.board) == (ats, board)


def test_same_job_has_one_identity():
    a = links.parse("https://job-boards.greenhouse.io/clear/jobs/8501848?utm_source=Simplify")
    assert a.key == links.parse("https://clear.example/jobs?gh_jid=8501848").key
    assert links.parse("https://x.com/j?id=1&utm_source=a").key == links.parse("https://x.com/j?id=1").key


@pytest.mark.parametrize("bad", ["", "hello", "javascript:alert(1)", "file:///etc/passwd", "https://jobs.ashbyhq.com/sierra"])
def test_rejects_non_links(bad):
    with pytest.raises(ValueError):
        links.parse(bad)


def test_feed_filter(cfg, store):
    def row(**kw):
        return {**dict(active=True, is_visible=True, terms=["Summer 2027"], category="Software", degrees=["Bachelor's"],
                       company_name="Acme", title="Software Intern", url=f"https://jobs.ashbyhq.com/acme/{U}",
                       locations=["Austin, TX"], date_posted=time.time() - 3600), **kw}
    keep = finder.from_feed([row()], cfg.settings)
    assert len(keep) == 1
    for change in (dict(active=False), dict(terms=["Fall 2026"]), dict(category="Hardware"), dict(degrees=["PhD"]),
                   dict(locations=["London, UK"]), dict(date_posted=time.time() - 9 * 86400), dict(title="PhD Research Intern")):
        assert finder.from_feed([row(**change)], cfg.settings) == [], change
    assert finder.queue(store, keep[0]) and finder.queue(store, keep[0]) is None  # never queued twice


def test_one_bad_source_does_not_stop_the_rest(cfg, store, monkeypatch):
    seen = []
    monkeypatch.setattr(finder, "fetch", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    monkeypatch.setattr(finder, "from_board", lambda ats, board, s: seen.append(board) or [])
    cfg.settings["watch"] = {"greenhouse": ["a", "b"]}
    assert finder.sweep(store, cfg.settings, log=lambda _: None) == 0
    assert seen == ["a", "b"]


def test_eu_greenhouse_stays_on_the_eu_site():
    assert links.parse("https://job-boards.eu.greenhouse.io/imc/jobs/49").apply_url.startswith(
        "https://job-boards.eu.greenhouse.io/")


def test_past_applications_are_never_queued_again(store):
    url = f"https://jobs.ashbyhq.com/acme/{U}"
    finder.record_past(store, [url])
    finder.record_past(store, [url])
    job_id, message = finder.add_link(store, url + "/application")
    assert "submitted" in message and store.get(job_id)["status"] == "submitted"
