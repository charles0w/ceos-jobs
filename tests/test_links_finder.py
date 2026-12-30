import gzip
import json
import threading
import time
import urllib.error
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import force
from applybot import filters, finder, links, names, net
from applybot.store import BY_HAND

U = "7e0dafe8-3eec-442e-aa76-a4d84d779fb1"
U2 = "8e0dafe8-3eec-442e-aa76-a4d84d779fb2"
SUMMER = "Summer 2027"


# -- links ---------------------------------------------------------------------
@pytest.mark.parametrize("url, ats, board", [
    ("https://job-boards.greenhouse.io/clear/jobs/8501848?utm_source=Simplify", "greenhouse", "clear"),
    ("https://boards.greenhouse.io/embed/job_app?for=clear&token=8501848", "greenhouse", "clear"),
    ("https://boards.greenhouse.io/embed/job_app?token=8501848", "greenhouse", None),
    ("https://boards.greenhouse.io/clear?gh_jid=8501848", "greenhouse", "clear"),
    ("https://job-boards.greenhouse.io/Clear/jobs/8501848/confirmation#app", "greenhouse", "clear"),
    ("https://stripe.com/jobs/search?gh_jid=8501848", "greenhouse", None),
    (f"https://jobs.ashbyhq.com/replit/{U}/application?embed=true", "ashby", "replit"),
    (f"http://jobs.ashbyhq.com/Replit/{U.upper()}", "ashby", "replit"),
    (f"https://jobs.ashbyhq.com/the%20browser%20company/{U}", "ashby", "the browser company"),
    (f"https://jobs.lever.co/palantir/{U}/apply", "lever", "palantir"),
    (f"https://jobs.eu.lever.co/cirrus/{U}/apply?lever-source=x", "lever", "eu/cirrus"),
    ("https://intel.wd1.myworkdayjobs.com/External/job/x_1", "workday", None),
    ("https://example.com/careers/1", "other", None),
    (f"https://jobs.clever.co/acme/{U}", "other", None),              # not lever.co
    ("https://evilgreenhouse.io/acme/jobs/12", "other", None),        # not greenhouse.io
    ("https://jobs.lever.co@example.com/acme/1", "other", None),      # really example.com
])
def test_parse(url, ats, board):
    link = links.parse(url)
    assert (link.ats, link.board) == (ats, board)


@pytest.mark.parametrize("one, other", [
    ("https://job-boards.greenhouse.io/clear/jobs/8501848?utm_source=Simplify", "https://clear.example/jobs?gh_jid=8501848"),
    ("https://boards.greenhouse.io/embed/job_app?token=8501848", "https://job-boards.eu.greenhouse.io/clear/jobs/8501848"),
    (f"https://jobs.ashbyhq.com/Etched/{U}", f"http://jobs.ashbyhq.com/etched/{U.upper()}/application?embed=true"),
    (f"https://jobs.lever.co/acme/{U}", f"https://jobs.lever.co/acme/{U}/apply?lever-source=LinkedIn"),
    ("https://x.com/j?id=1&utm_source=a", "http://www.x.com/j/?id=1&gh_src=b"),
    ("https://a.wd1.myworkdayjobs.com/en-US/Ext/job/R_1", "https://a.wd1.myworkdayjobs.com/Ext/job/R_1"),
])
def test_same_job_has_one_identity(one, other):
    assert links.parse(one).key == links.parse(other).key


def test_different_jobs_on_a_one_page_site_stay_apart():
    assert links.parse("https://x.com/careers#/job/12").key != links.parse("https://x.com/careers#/job/13").key


@pytest.mark.parametrize("bad", ["", "hello", "javascript:alert(1)", "file:///etc/passwd", "https://", "http://[bad", "http://x.com:port/",
                                 "https://jobs.ashbyhq.com/sierra", "https://jobs.eu.lever.co/cirrus",
                                 "https://job-boards.greenhouse.io/clear"])
def test_rejects_non_links(bad):
    with pytest.raises(ValueError):
        links.parse(bad)


def test_european_jobs_stay_on_the_european_site():
    assert links.parse("https://job-boards.eu.greenhouse.io/imc/jobs/49").apply_url.startswith("https://job-boards.eu.greenhouse.io/")
    assert links.parse(f"https://jobs.eu.lever.co/cirrus/{U}").apply_url == f"https://jobs.eu.lever.co/cirrus/{U}/apply"


# -- filters. Titles and places are from real boards, December 2026 -------------
@pytest.mark.parametrize("title, ok", [
    ("Software Engineer Intern", True),                               # says nothing, so you decide
    ("Software Engineer Intern (Summer '27)", True),
    ("Software Engineer Intern - Winter 2027", False),
    ("Spring Intern, Data", False),
    ("Software Engineering Intern 2026", False),
    ("Engineering Intern (Spring/Summer '27)", True),
    ("R&D Intern (Fall 2026/Spring-Summer 2027)", True),
    ("Intern, Automation Engineer (Fall 2027, Spring/Summer 2028)", False),
    ("2027 Summer Intern, Agentic Browser Research Engineer", True),
    ("2026-2027 Technical Growth Intern/Co-op", True),
    ("Quant Research Intern 2026/27", True),
    ("Summer Internship, 2026-2027", True),
    ("Undergrad Software Engineering Intern (Grad Year: Spring 2028)", True),
    ("Software Engineering Intern, 2028 Grads", True),
    ("Software Engineering Intern - Vehicle Controls (May/June - December 2027)", True),
    ("Embedded Software Intern (January- August 2027)", False),
    ("Decision Science Intern 2027", True),                           # "Dec" is not December here
    ("Marketing Data Intern 2027", True),
])
def test_season(title, ok):
    assert filters.right_season(title, SUMMER) is ok


@pytest.mark.parametrize("title, ok", [
    ("Quantitative Research Intern (PhD) - Summer 2027", False),
    ("Quantitative Research Intern (BS/MS) - Summer 2027", True),
    ("Data Science Intern, Masters or PHD Summer 2027", False),
    ("AI Product Manager - MBA Intern", False),
    ("Master Data Management Intern", True),
    ("Scrum Master Intern", True),
    ("Software Intern (Jackson, MS)", True),
    ("Software Intern, Boston, MA/Remote", True),
    ("Software Engineering Intern (B.S./M.S./Ph.D.)", True),
    ("Software Intern - BS, MS or PhD", True),
    ("Research Intern, B.S. or Ph.D.", True),
    ("SWE Intern (BA/MA/PhD)", True),
    ("Intern, All Degrees (Including PhD)", True),
    ("Research Intern (M.S. or Ph.D.)", False),
])
def test_degree(title, ok):
    assert filters.right_degree(title, "Bachelor's") is ok


@pytest.mark.parametrize("title", ["Intern (B.S./M.S.)", "Intern - BS, MS or PhD", "Intern (BA/MA/PhD)", "Intern, MSc", "Intern, M.S. or Ph.D."])
def test_masters_students_are_recognised_too(title):
    assert filters.right_degree(title, "Master's")


@pytest.mark.parametrize("title, ok", [
    ("Member of Technical Staff, Intern", True), ("Embedded Systems Intern", True), ("Cybersecurity Intern", True),
    ("Business Intelligence Intern", True), ("Trading Intern", True), ("Engineering Intern", True), ("Firmware Intern", True),
    ("Technology Intern - New York - 2027", True), ("Salesforce Engineer Intern", True),
    ("Mechanical Engineering Intern", False), ("Intern/Co-op - Site/Civil Engineering", False), ("Sales Engineer Intern", False),
    ("Business Development Intern", False), ("Legal Intern", False), ("Biotechnologist Intern", False),
])
def test_field(title, ok):
    assert filters.right_field(title, ["Software", "AI/ML/Data", "Quant"]) is ok


@pytest.mark.parametrize("change", [dict(degree="bachelors"), dict(categories=["software"]), dict(term="summer 2027"), dict(term="")])
def test_settings_need_not_be_spelled_exactly(cfg, change):
    assert len(finder.from_feed([row()], {**cfg.settings, **change})) == 1


def test_an_empty_term_does_not_make_every_job_an_internship():
    assert not filters.is_internship({"title": "Senior Software Engineer"}, "")


def test_field_follows_your_categories():
    assert filters.right_field("Mechanical Engineering Intern", ["Hardware"])
    assert filters.right_field("Product Management Intern", ["Product Management"])  # the feed's older name for it
    assert not filters.right_field("Quantitative Trading Internship", ["Hardware"])


@pytest.mark.parametrize("title, kind, ok", [
    ("Software Engineering Co-op", "", True), ("Software Co Op", "", True), ("2027 Quantitative Summer Analyst", "", True),
    ("Student Researcher, Machine Learning", "", True), ("Engramme Visionary Explorers", "Intern", True),
    ("Process Improvement", "Internship/Co-op", True), ("Flight Software Associate (Summer 2027)", "", True),
    ("Software Engineer, Internal Tools", "FullTime", False), ("International Data Analyst", "", False),
    ("Internet Engineer", "", False), ("Software Engineer, New Grad (Summer 2027)", "", False),
    ("Software Engineer I, Entry-Level (Graduation Date: Fall 2026-Summer 2027)", "", False),
    ("Intern Program Manager", "", False), ("Technical Recruiter, Internships", "", False),
])
def test_what_counts_as_an_internship(title, kind, ok):
    assert filters.is_internship({"title": title, "type": kind}, SUMMER) is ok


@pytest.mark.parametrize("place, verdict", [
    ("San Francisco, CA", True), ("New York", True), ("Remote in the U.S.", True), ("Indianapolis, Indiana", True),
    ("Albuquerque, New Mexico", True), ("Paris, Texas", True), ("Melbourne, Florida", True), ("Ontario, CA", True),
    ("London, New York", True), ("Toronto; Boston", True), ("Athens, GA", True),
    ("Toronto, ON", False), ("Toronto, CA", False), ("Berlin, DE", False), ("Bangalore, IN", False), ("Ghent, Belgium", False),
    ("Bogotá", False), ("Sparwood, BC", False), ("London", False), ("Ontario", False), ("Dublin, Ireland", False),
    ("Remote, Belarus", False), ("Reykjavik, Iceland", False), ("Remote in Moldova", False), ("Osaka", False),
    ("Toronto, ON, CA", False), ("Pune, Maharashtra, IN", False), ("Munich, BY, DE", False),
    ("Lebanon, NH", True), ("San Jose, Santa Clara, CA", True), ("Vancouver, WA, USA", True),
    ("Remote", None), ("", None), ("Georgia", None), ("Manchester", None),
])
def test_places(place, verdict):
    assert filters.in_us(place) is verdict


def test_country_from_the_board_is_added_to_the_place():
    assert finder._place("Smallville", "US") == "Smallville, United States"
    assert finder._place("Toronto", "CA") == "Toronto, Canada"
    assert finder._place("Austin, TX", "United States") == "Austin, TX"
    assert filters.in_us(finder._place("Baku", "AZ")) is False  # Azerbaijan, not Arizona


# -- the feed ------------------------------------------------------------------
def row(**kw):
    return {**dict(active=True, is_visible=True, terms=[SUMMER], category="Software", degrees=["Bachelor's"],
                   company_name="Acme", title="Software Intern", url=f"https://jobs.ashbyhq.com/acme/{U}",
                   locations=["Austin, TX"], date_posted=time.time() - 3600), **kw}


def test_feed_filter(cfg, store):
    keep = finder.from_feed([row()], cfg.settings)
    assert len(keep) == 1
    for change in (dict(active=False), dict(terms=["Fall 2026"]), dict(category="Hardware"), dict(degrees=["PhD"]),
                   dict(locations=["London, UK"]), dict(date_posted=time.time() - 99 * 86400), dict(title="PhD Research Intern")):
        assert finder.from_feed([row(**change)], cfg.settings) == [], change
    assert finder.queue(store, keep[0]) and finder.queue(store, keep[0]) is None  # never queued twice


def test_jobs_applybot_can_fill_in_may_be_older(cfg):
    old, by_hand = time.time() - 60 * 86400, "https://acme.wd1.myworkdayjobs.com/x/job/y_1"
    rows = [row(date_posted=old), row(date_posted=old, url=by_hand), row(url=by_hand)]
    assert [i["posted_at"] == old for i in finder.from_feed(rows, cfg.settings)] == [True, False]
    del cfg.settings["max_age_days_fillable"]  # a settings file from before it existed
    assert len(finder.from_feed(rows, cfg.settings)) == 2
    cfg.settings.update(max_age_days_fillable=7, max_age_days=90)
    assert [i["url"] for i in finder.from_feed(rows, cfg.settings)] == [by_hand, by_hand]


def test_a_job_on_another_site_never_waits_to_be_read(cfg, store):
    item = finder.from_feed([row(url="https://acme.wd1.myworkdayjobs.com/x/job/y_1")], cfg.settings)[0]
    pasted, _ = finder.add_link(store, "https://jobs.example.com/77")
    for job_id in (finder.queue(store, item), pasted):
        assert (store.get(job_id)["status"], store.get(job_id)["note"]) == ("yours", BY_HAND)


def test_jobs_with_no_stated_season_are_kept_unless_you_say_otherwise(cfg):
    rows = [row(terms=["N/A"]), row(terms=[]), row(terms=["N/A"], title="Software Intern, Fall 2026")]
    assert len(finder.from_feed(rows, cfg.settings)) == 2
    cfg.settings["unknown_season"] = False
    assert finder.from_feed(rows, cfg.settings) == []


def test_malformed_rows_are_left_out_and_the_rest_kept(cfg):
    bad = [None, "x", {}, row(url=None), row(url="https://jobs.ashbyhq.com/acme"), row(title=None), row(date_posted="soon"),
           row(locations=5), row(company_name=None)]
    assert len(finder.from_feed([*bad, row(), row(locations=None, degrees=None, date_posted=None)], cfg.settings)) == 2


@pytest.mark.parametrize("rows", [{"jobs": []}, "text", [{"name": "x"}, {"name": "y"}]])
def test_a_new_feed_format_is_reported_not_ignored(cfg, rows):
    with pytest.raises(OSError, match="new format"):
        finder.from_feed(rows, cfg.settings)


def test_skipped_companies_match_however_they_are_written(cfg):
    cfg.settings["skip_companies"] = ["acme inc", 42]
    assert finder.from_feed([row(company_name="Acme, Inc.")], cfg.settings) == []


def test_one_unclear_place_keeps_a_job(cfg):
    """Real rows say "SF; Toronto". Leaving those out would lose jobs in San Francisco."""
    assert finder.from_feed([row(locations=["Smallville", "Toronto, ON, Canada"])], cfg.settings)
    assert not finder.from_feed([row(locations=["Paris, France", "Remote in Belarus"])], cfg.settings)


@pytest.mark.parametrize("change", [
    dict(skip_companies="Jane Street"), dict(skip_companies=[""]), dict(skip_companies=[None, "!"]), dict(skip_companies=None),
    dict(categories="Software"), dict(categories="Software, Quant"), dict(max_age_days="2"), dict(max_age_days=None),
    dict(term=2027), dict(title_exclude=None), dict(degree=None),
])
def test_settings_typed_loosely_still_find_jobs(cfg, change):
    s = {**cfg.settings, **change}
    assert [i["company"] for i in finder.from_feed([row()], s)] == ["Acme"]


def test_a_company_skipped_without_a_list_is_skipped(cfg):
    s = {**cfg.settings, "skip_companies": "Jane Street"}
    assert [i["company"] for i in finder.from_feed([row(), row(company_name="Jane Street")], s)] == ["Acme"]


@pytest.mark.parametrize("key, value, says", [
    ("max_age_days", "soon", "must be a number"), ("title_exclude", "(manager", "not a valid search pattern"),
    ("us_only", "maybe", "must be true or false"), ("categories", [], "is empty"), ("watch", "stripe", "company names under"),
    ("watch", {"workday": ["x"]}, "company names under"),
])
def test_a_mistake_in_settings_is_named_once_and_no_site_is_blamed(boards, cfg, store, key, value, says):
    boards.pages["/feed"] = [row(url=f"https://jobs.ashbyhq.com/{b}/{U}", active=False) for b in "abcd"]
    cfg.settings[key] = value
    assert boards.sweep() == 0 and boards.sweep() == 0
    said, = boards.log
    assert key in said and says in said and boards.asked == [] and not store.meta("pause_ashby")


def test_the_feed_may_label_a_degree_we_do_not_know(cfg):
    assert finder.from_feed([row(degrees=["Incomplete"])], cfg.settings)


# -- company names. Real pairs: (the board's title, the feed's name) ------------
@pytest.mark.parametrize("own, feed, name", [
    ("MORSE Corp Co-op Opportunities", "Meridian Partners", "MORSE Corp"),  # the feed is wrong
    ("Kaon", "Echo Neurotechnologies", "Kaon"),
    ("Baltimore Orioles", "Major League Baseball", "Baltimore Orioles"),
    ("Internships", "E-gineering", "E-gineering"),                          # the title says nothing
    ("Join Our Talent Community", "Axon", "Axon"),
    ("2027 Summer Intern Program", "Endeavour", "Endeavour"),
    ("DRW - University Jobs", "DRW", "DRW"),                                # the same, better written
    ("CTC Campus - External, Not Advertised", "Chicago Trading Company", "Chicago Trading Company"),
    ("KBRA", "Kroll Bond Rating Agency", "Kroll Bond Rating Agency"),
    ("ŌURA", "Oura", "Oura"), ("Stack AV", "StackAV", "StackAV"),
    ("Barnes & Thornburg Jobs", "", "Barnes & Thornburg"), ("Internships at Echodyne", "", "Echodyne"),
    ("Rice University", "", "Rice University"), ("The Browser Company", "", "The Browser Company"),
    ("", "Acme", "Acme"), ("Internships", "", ""),
])
def test_company_names(own, feed, name):
    assert names.proper_name(own, feed) == name


# -- reading over the network --------------------------------------------------
@pytest.fixture
def web():
    """A local site. `web.pages[path]` is JSON, or a function that answers the request itself."""
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            super().setup()
            server.connections += 1

        def do_GET(self):
            server.asked.append(self.path)
            page = server.pages.get(self.path)
            if callable(page):
                return page(self)
            self.reply(404 if page is None else 200, json.dumps(page).encode())

        def reply(self, status, body=b"", **headers):
            self.send_response(status)
            for name, value in {"Content-Length": len(body), **headers}.items():
                self.send_header(name.replace("_", "-"), str(value))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.pages, server.asked, server.connections = {}, [], 0
    server.base = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


def test_fetch_unzips_reuses_the_connection_and_asks_only_for_news(web):
    def page(h):
        if h.headers.get("If-None-Match") == '"v1"':
            return h.reply(304)
        assert h.headers["Accept-Encoding"] == "gzip"
        h.reply(200, gzip.compress(b'{"jobs": [1]}'), Content_Encoding="gzip", ETag='"v1"')
    web.pages["/a"] = page
    assert finder.fetch(web.base + "/a") == ({"jobs": [1]}, '"v1"')
    assert finder.fetch(web.base + "/a", '"v1"') == (None, '"v1"')
    assert web.connections == 1


def test_fetch_survives_a_connection_closed_while_idle(web):
    def closes(h):
        h.reply(200, b"[1]")
        h.close_connection = True  # without saying so
    web.pages["/a"] = closes
    assert finder.fetch(web.base + "/a")[0] == [1]
    time.sleep(0.1)
    assert finder.fetch(web.base + "/a")[0] == [1]


def test_fetch_follows_a_moved_feed_but_not_forever(web):
    web.pages["/old"] = lambda h: h.reply(301, Location="/new")
    web.pages["/new"] = [1]
    web.pages["/loop"] = lambda h: h.reply(302, Location="/loop")
    assert finder.fetch(web.base + "/old")[0] == [1]
    with pytest.raises(OSError):
        finder.fetch(web.base + "/loop")


@pytest.mark.parametrize("answer", [
    lambda h: h.reply(200, b"<html>maintenance</html>"),
    lambda h: h.reply(200, b'[{"title": "Softw'),
    lambda h: (h.reply(200, b'[1, 2', Content_Length=500), setattr(h, "close_connection", True)),
    lambda h: h.reply(200, gzip.compress(b"[" + b"1," * 5000 + b"1]")[:-20], Content_Encoding="gzip"),
    lambda h: h.reply(200, b"not gzip", Content_Encoding="gzip"),
    lambda h: h.reply(500),
])
def test_a_broken_answer_is_a_network_error(web, answer):
    web.pages["/a"] = answer
    with pytest.raises(OSError):
        finder.fetch(web.base + "/a")


def test_a_huge_answer_is_cut_off(web, monkeypatch):
    web.pages["/bomb"] = lambda h: h.reply(200, gzip.compress(b" " * 5_000_000), Content_Encoding="gzip")
    with pytest.raises(OSError, match="too much"):
        net.get(web.base + "/bomb", None, limit=100_000)


# -- company boards ------------------------------------------------------------
NOW = lambda: datetime.now(timezone.utc).isoformat()


def gh(job_id=1, title="Software Engineer Intern", **kw):
    return {**dict(id=job_id, title=title, company_name="Acme Inc", location={"name": "Austin, TX"}, first_published=NOW(),
                   absolute_url=f"https://job-boards.greenhouse.io/acme/jobs/{job_id}"), **kw}


def ash(uuid=U, title="Software Engineer Intern", **kw):
    return {**dict(id=uuid, title=title, isListed=True, jobUrl=f"https://jobs.ashbyhq.com/acme/{uuid}", publishedAt=NOW(),
                   location="Smallville", address={"postalAddress": {"addressCountry": "United States"}}), **kw}


RESOLVE = finder.resolve_board


@pytest.fixture
def boards(web, cfg, store, monkeypatch):
    """The three sites and the feed, at `web`. No waiting between requests."""
    monkeypatch.setattr(finder, "PAUSE", 0)
    monkeypatch.setattr(finder, "WAIT", 60)
    monkeypatch.setattr(finder, "_board_url", lambda ats, board: f"{web.base}/{ats}/{board}")
    web.titles = {}
    monkeypatch.setattr(finder, "company_name", lambda ats, board: web.titles.get(board, board.title()))
    monkeypatch.setattr(finder, "resolve_board", lambda store, link, company: (link, True))
    cfg.settings["feed_url"] = web.base + "/feed"
    web.pages["/feed"] = [row()]
    web.log = []
    web.sweep = lambda: finder.sweep(store, cfg.settings, log=web.log.append)

    def later(minutes=60):
        with store.db() as db:
            db.execute("UPDATE boards SET next_at=next_at-?", (minutes * 60,))
        store.set_meta("feed_at", store.meta("feed_at", 0) - minutes * 60)
    web.later = later
    return web


def test_boards_seen_in_the_feed_are_checked_directly(boards, store):
    boards.pages["/feed"] = [row(active=False, title="Old Intern", company_name="Acme Corp")]  # even from closed jobs
    boards.pages["/ashby/acme"] = {"jobs": [ash()]}
    assert boards.sweep() == 1
    job = store.list("new")[0]
    assert (job["company"], job["location"], job["source"]) == ("Acme Corp", "Smallville, United States", "watch")
    assert boards.sweep() == 0 and boards.asked.count("/ashby/acme") == 1  # not due yet
    boards.pages["/ashby/acme"]["jobs"].append(ash(U2))
    boards.later()
    assert boards.sweep() == 1


def test_checking_feed_boards_can_be_turned_off(boards, cfg):
    cfg.settings["watch_feed_boards"] = False
    boards.sweep()
    assert boards.asked == ["/feed"]


def test_a_job_in_the_feed_and_on_the_board_is_queued_once(boards, store):
    boards.pages["/ashby/acme"] = {"jobs": [ash(), ash()]}
    assert boards.sweep() == 1
    assert finder.add_link(store, f"https://jobs.ashbyhq.com/Acme/{U}/application")[1].startswith("already")


def test_unchanged_boards_are_not_read_again(boards):
    def page(h):
        h.reply(304) if h.headers.get("If-None-Match") else h.reply(200, json.dumps({"jobs": [ash()]}).encode(), ETag='"1"')
    boards.pages["/ashby/acme"], boards.pages["/feed"] = page, [row(active=False)]
    assert boards.sweep() == 1
    boards.later()
    assert boards.sweep() == 0 and boards.asked.count("/ashby/acme") == 2 and boards.log == []


def test_changing_a_filter_reads_everything_again(boards, cfg):
    def answer(body):
        return lambda h: h.reply(304) if h.headers.get("If-None-Match") else h.reply(200, json.dumps(body).encode(), ETag='"1"')
    boards.pages["/feed"] = answer([row(locations=["London, UK"])])
    boards.pages["/ashby/acme"] = answer({"jobs": [ash(U2, address=None, location="Paris")]})
    assert boards.sweep() == 0
    cfg.settings["us_only"] = False
    assert boards.sweep() == 2


def test_a_missing_board_is_asked_for_less_and_less(boards, store):
    waits = []
    for _ in range(9):
        boards.sweep()
        with store.db() as db:
            made = db.execute("SELECT next_at-checked_at FROM boards").fetchone()[0]
        waits.append(made / 3600)
        boards.later(8 * 24 * 60)
    assert waits[0] == 1 and waits == sorted(waits) and waits[-1] == 7 * 24
    assert boards.log == []  # you did not choose this board, so it is not your problem


def test_one_bad_board_does_not_stop_the_rest(boards, cfg):
    cfg.settings["watch"] = {"greenhouse": ["gone", "broken", "https://job-boards.greenhouse.io/Good/"], "ashby": "acme"}
    boards.pages["/feed"] = lambda h: h.reply(500)
    boards.pages["/greenhouse/broken"] = {"jobs": [{"x": 1}]}
    boards.pages["/greenhouse/good"] = {"jobs": [{"bad": "row"}, gh(1), gh(2, location=None), gh(3, first_published=None)]}
    boards.pages["/ashby/acme"] = {"jobs": [ash()]}
    assert boards.sweep() == 4
    said = "\n".join(boards.log)
    assert "feed: " in said and "greenhouse/gone: no such board" in said and "greenhouse/broken: " in said


@pytest.fixture
def waiting(boards, store):
    """Four jobs from one board that wait for you, one of them pasted."""
    boards.pages["/feed"] = [row(active=False)]
    boards.jobs = [gh(n) for n in range(1, 5)]
    boards.tag = False
    boards.pages["/greenhouse/acme"] = lambda h: h.reply(304) \
        if boards.tag and h.headers.get("If-None-Match") == f'"{len(boards.jobs)}"' else \
        h.reply(200, json.dumps({"jobs": boards.jobs}).encode(), ETag=f'"{len(boards.jobs)}"')
    boards.pages["/feed"].append(row(active=False, url="https://job-boards.greenhouse.io/acme/jobs/9"))
    boards.sweep()
    with store.db() as db:
        db.execute("UPDATE jobs SET source='you' WHERE key='greenhouse:4'")
    for n, status in enumerate(("questions", "ready", "approved", "ready"), 1):
        force(store, store.by_key(f"greenhouse:{n}")["id"], status, answers=[{"key": "x#0", "value": "Mine"}])

    def look():
        boards.later()
        boards.sweep()
        return "".join(store.by_key(f"greenhouse:{n}")["status"][0] for n in range(1, 5))
    boards.look = look
    return boards


def test_a_posting_that_was_taken_down_is_said_after_two_looks(waiting, store):
    assert waiting.look() == "qrar"
    waiting.jobs = []
    assert waiting.look() == "qrar"
    assert waiting.look() == "ffar"  # never one you approved or pasted
    job = store.by_key("greenhouse:1")
    assert job["note"] == finder.TAKEN_DOWN and job["answers"][0]["value"] == "Mine"
    store.move(job["id"], "new")  # you had its form read again, and it is open after all
    store.move(job["id"], "questions")
    assert waiting.look() == waiting.look() == "qfar"
    assert waiting.log == []


def test_a_posting_missing_for_a_moment_is_left_alone(waiting):
    all_of_them = waiting.jobs
    for _ in range(3):
        waiting.jobs = []
        assert waiting.look() == "qrar"
        waiting.jobs = all_of_them
        assert waiting.look() == "qrar"
    waiting.pages["/greenhouse/acme"] = lambda h: h.reply(503)
    assert waiting.look() == waiting.look() == "qrar"


def test_the_same_list_again_counts_as_a_look(waiting):
    waiting.look()
    waiting.tag, waiting.jobs = True, waiting.jobs[1:]
    with_one_less = waiting.look()  # a new list, then "nothing changed"
    assert (with_one_less, waiting.look()) == ("qrar", "frar")


def test_a_job_the_site_names_but_we_cannot_read_is_not_gone(waiting):
    waiting.jobs = [{"id": 1}, *waiting.jobs[1:]]
    assert waiting.look() == waiting.look() == waiting.look() == "qrar"


def test_a_busy_site_is_left_alone(boards, cfg, store):
    cfg.settings["watch"] = {"greenhouse": ["a", "b", "c"]}
    for name in "abc":
        boards.pages[f"/greenhouse/{name}"] = lambda h: h.reply(429, Retry_After=600)
    boards.pages["/ashby/acme"] = {"jobs": [ash(U2)]}
    assert boards.sweep() == 2  # the other sites go on
    boards.sweep()
    assert sum("greenhouse" in p for p in boards.asked) == 1
    assert 500 < store.meta("pause_greenhouse") - time.time() <= 600


def test_being_offline_is_not_held_against_a_board(boards, cfg, store, monkeypatch):
    cfg.settings["watch"] = {"greenhouse": [f"b{n}" for n in range(20)]}
    asked = []

    def offline(url, etag=None):
        asked.append(url)
        raise ConnectionRefusedError("offline")
    monkeypatch.setattr(finder, "fetch", offline)
    boards.sweep()
    assert len(asked) == 1 + 3  # the feed, then it gives up on the site quickly
    with store.db() as db:
        assert db.execute("SELECT SUM(fails) FROM boards").fetchone()[0] == 0


def test_a_clock_set_back_does_not_stop_the_search(boards, store):
    boards.pages["/ashby/acme"] = {"jobs": []}
    boards.sweep()
    with store.db() as db:
        db.execute("UPDATE boards SET checked_at=checked_at+1e6, next_at=next_at+1e6")
    store.set_meta("feed_at", time.time() + 1e6)
    boards.sweep()
    assert boards.asked.count("/feed") == 2 and boards.asked.count("/ashby/acme") == 2


def test_the_feed_says_when_it_moved_or_has_nothing_for_your_term(boards, cfg):
    cfg.settings["term"] = "Sumer 2027"
    boards.sweep()
    assert "Check `term`" in boards.log[0]
    boards.pages["/feed"] = lambda h: h.reply(404)
    boards.later()
    boards.sweep()
    assert "moved" in boards.log[-1]


def test_a_failure_to_queue_is_tried_again(boards, store, monkeypatch):
    boards.pages["/feed"] = lambda h: h.reply(304) if h.headers.get("If-None-Match") else \
        h.reply(200, json.dumps([row(), row(url=f"https://jobs.ashbyhq.com/b/{U2}")]).encode(), ETag='"1"')
    real, failed = finder.queue, []

    def flaky(store, item):
        if not failed:
            failed.append(item)
            raise RuntimeError("database is locked")
        return real(store, item)
    monkeypatch.setattr(finder, "queue", flaky)
    assert boards.sweep() == 1
    boards.later()
    assert boards.sweep() == 1


def test_a_first_run_with_a_thousand_matches_is_quick(boards, cfg, store):
    boards.pages["/feed"] = [row(url=f"https://example.com/jobs/{n}") for n in range(1000)]
    began, found = time.monotonic(), 0
    while found < 1000 and time.monotonic() - began < 60:  # a slow disk may need more than one sweep
        found += boards.sweep()
    assert found == 1000


@pytest.mark.parametrize("ats, job, url, places", [
    ("greenhouse", gh(7, absolute_url="https://job-boards.eu.greenhouse.io/acme/jobs/7"),
     "https://job-boards.eu.greenhouse.io/acme/jobs/7", ["Austin, TX"]),
    ("greenhouse", gh(7, absolute_url="https://acme.com/jobs?gh_jid=7"), "https://job-boards.greenhouse.io/acme/jobs/7", ["Austin, TX"]),
    ("ashby", ash(secondaryLocations=[{"location": "London", "address": {"postalAddress": {"addressCountry": "UK"}}}]),
     f"https://jobs.ashbyhq.com/acme/{U}", ["Smallville, United States", "London, United Kingdom"]),
    ("lever", dict(text="Data Intern", hostedUrl=f"https://jobs.lever.co/acme/{U}", createdAt=time.time() * 1000, country="US",
                   categories=dict(location="Smallville", allLocations=["Smallville", "Toronto"], commitment="Intern")),
     f"https://jobs.lever.co/acme/{U}", ["Smallville, United States", "Toronto"]),
])
def test_reading_each_kind_of_board(boards, cfg, ats, job, url, places):
    boards.pages[f"/{ats}/acme"] = [job] if ats == "lever" else {"jobs": [job]}
    item, = finder.from_board(ats, "acme", cfg.settings)
    assert (item["url"], item["places"]) == (url, places) and time.time() - item["posted_at"] < 3600


def test_an_unlisted_job_is_not_offered(boards, cfg):
    boards.pages["/ashby/acme"] = {"jobs": [ash(isListed=False)]}
    assert finder.from_board("ashby", "acme", cfg.settings) == []


def test_company_name_comes_from_the_board_page(monkeypatch):
    pages = {"https://jobs.ashbyhq.com/bt": b"<title>Barnes &amp; Thornburg Jobs</title>", "https://jobs.eu.lever.co/cirrus": b"<title>Cirrus</title>"}
    monkeypatch.setattr(finder, "get", lambda url, etag, limit=0: (200, {}, pages[url]) if url in pages else (404, {}, b""))
    name = lambda ats, board: finder._name_without_feed(ats, board, "")
    assert name("ashby", "bt") == "Barnes & Thornburg"
    assert name("lever", "eu/cirrus") == "Cirrus"
    assert name("ashby", "relay-fi") == "Relay Fi"


# -- company pages that hide the board -----------------------------------------
def test_greenhouse_names_the_board_behind_a_company_page(store, monkeypatch):
    def get(url, etag, limit=0):
        assert url == "https://boards.greenhouse.io/embed/job_app?token=8059837"
        return 301, {"Location": "https://job-boards.greenhouse.io/embed/job_app?for=wehrtyou&token=8059837"}, b""
    monkeypatch.setattr(finder, "get", get)
    monkeypatch.setattr(finder, "fetch", lambda url, etag=None: ({"id": 8059837}, None))
    link, _ = finder.resolve_board(store, links.parse("https://www.hudsonrivertrading.com/careers/job/?gh_jid=8059837"), "HRT")
    assert link.board == "wehrtyou" and "for=wehrtyou&token=8059837" in link.apply_url


def test_a_guessed_board_must_really_have_the_job(store, monkeypatch):
    monkeypatch.setattr(finder, "get", lambda url, etag, limit=0: (404, {}, b""))
    asked = []

    def fetch(url, etag=None):
        asked.append(url)
        if "/janestreet/" in url:
            return {"id": 5}, None
        return {"id": 6}, None
    monkeypatch.setattr(finder, "fetch", fetch)
    link = links.parse("https://www.janestreet.com/apply?gh_jid=5")
    assert finder.resolve_board(store, link, "Jane Street")[0].board == "janestreet"
    assert finder.resolve_board(store, link, "Somebody Else") == (link, True)


def test_the_newest_job_in_the_feed_is_queued_first(boards, store):
    """The worker starts reading while the feed is still being queued, and the feed has its oldest jobs first."""
    boards.pages["/feed"] = [row(url=f"https://jobs.ashbyhq.com/a{n}/{U[:-1]}{n}", date_posted=time.time() - (9 - n) * 86400) for n in range(4)]
    boards.sweep()
    assert [store.get(i)["key"][-1] for i in range(1, 5)] == ["3", "2", "1", "0"]


def test_pasting_a_job_that_waits_to_be_read_puts_it_first(cfg, store):
    jobs = [finder.queue(store, finder.from_feed([row(url=f"https://jobs.ashbyhq.com/acme/{U[:-1]}{n}")], cfg.settings)[0]) for n in range(2)]
    old = next(i for i in jobs if i != store.next("new")["id"])
    job_id, said = finder.add_link(store, store.get(old)["url"])
    assert job_id == old and "read next" in said
    assert store.next("new")["id"] == old and store.next("new")["source"] == "you"  # which no daily limit holds up


def test_boards_behind_company_pages_are_learned_too(boards, store, monkeypatch):
    boards.pages["/feed"] = [row(url="https://hrt.example/jobs?gh_jid=77", company_name="HRT", terms=["Fall 2026"])]
    boards.pages["/greenhouse/wehrtyou"] = {"jobs": [gh(78)]}
    monkeypatch.setattr(finder, "find_board", lambda job_id, company: links.greenhouse("wehrtyou", job_id))
    assert boards.sweep() == 1  # finds the name, then reads the board
    assert store.list("new")[0]["company"] == "Acme Inc"  # the board's own name wins over one it shares nothing with


def test_a_busy_greenhouse_is_left_alone_while_learning_names(boards, store, monkeypatch):
    boards.pages["/feed"] = [row(url=f"https://c{n}.example/jobs?gh_jid=7{n}", company_name=f"C{n}") for n in range(9)]
    asked = []
    monkeypatch.setattr(finder, "get", lambda url, etag: asked.append(url) or (429, {"Retry-After": "900"}, b""))
    boards.sweep()
    assert len(asked) == 1 and store.meta("pause_greenhouse") > time.time() + 800


HIDDEN = [row(url=f"https://hrt.example/jobs?gh_jid=7{n}", company_name="HRT") for n in range(8)]


@pytest.fixture
def greenhouse(boards, monkeypatch):
    """Greenhouse's redirect from a job number to its board. `greenhouse.answer` is what it says now."""
    monkeypatch.setattr(finder, "resolve_board", RESOLVE)
    boards.answer, boards.redirects = (429, {"Retry-After": "900"}, b""), []

    def get(url, etag, limit=0):
        boards.redirects.append(url)
        if isinstance(boards.answer, Exception):
            raise boards.answer
        return boards.answer
    monkeypatch.setattr(finder, "get", get)

    def recover():
        boards.answer = 301, {"Location": "https://job-boards.greenhouse.io/embed/job_app?for=hrt&token=1"}, b""
        for n in range(8):
            boards.pages[f"/greenhouse/hrt/7{n}"] = {"id": int(f"7{n}")}
        boards.pages["/greenhouse/hrt"] = {"jobs": [gh(int(f"7{n}")) for n in range(8)]}
    boards.recover = recover
    return boards


@pytest.mark.parametrize("trouble", [(429, {"Retry-After": "900"}, b""), (503, {}, b""), TimeoutError("timed out")])
def test_a_job_whose_board_could_not_be_looked_up_is_repaired(greenhouse, cfg, store, trouble):
    greenhouse.pages["/feed"], greenhouse.answer = HIDDEN, trouble
    assert greenhouse.sweep() == 8
    assert {j["note"] for j in store.list("yours")} == {finder.LATER} and not store.list("new")
    if trouble != (503, {}, b"") and not isinstance(trouble, Exception):
        assert len(greenhouse.redirects) == 1 and store.meta("pause_greenhouse") > time.time() + 800
    greenhouse.recover()
    store.set_meta("pause_greenhouse", 0)
    greenhouse.later()
    assert greenhouse.sweep() == 0
    jobs = store.list("new")
    assert len(jobs) == 8 and {(j["board"], j["note"]) for j in jobs} == {("hrt", "")}
    assert all("for=hrt" in j["apply_url"] for j in jobs)
    with store.db() as db:
        assert not db.execute("SELECT 1 FROM boards WHERE board LIKE '#%'").fetchone()


def test_a_pasted_link_is_repaired_even_without_feed_boards(greenhouse, cfg, store):
    cfg.settings.update(watch_feed_boards=False, feed_url="")
    job_id, _ = finder.add_link(store, HIDDEN[0]["url"])
    assert store.get(job_id)["status"] == "yours"
    greenhouse.recover()
    store.set_meta("pause_greenhouse", 0)
    greenhouse.sweep()
    assert (store.get(job_id)["status"], store.get(job_id)["board"]) == ("new", "hrt")


def test_a_repair_leaves_a_job_you_finished_alone(greenhouse, cfg, store):
    job_id, _ = finder.add_link(store, HIDDEN[0]["url"])
    store.move(job_id, "submitted")
    greenhouse.recover()
    store.set_meta("pause_greenhouse", 0)
    greenhouse.sweep()
    assert store.get(job_id)["status"] == "submitted"


def test_a_board_that_can_not_be_found_goes_to_you(greenhouse, cfg, store):
    cfg.settings["feed_url"] = ""
    job_id, _ = finder.add_link(store, HIDDEN[0]["url"])
    greenhouse.answer = 404, {}, b""
    store.set_meta("pause_greenhouse", 0)
    greenhouse.sweep()
    assert (store.get(job_id)["status"], store.get(job_id)["note"]) == ("yours", BY_HAND)


def test_the_wrong_company_in_the_feed_does_not_reach_your_answers(boards, cfg, store):
    link = "https://job-boards.greenhouse.io/morsecorpcoop/jobs/"
    boards.pages["/feed"] = [row(url=link + "1", company_name="Meridian Partners")]
    boards.pages["/greenhouse/morsecorpcoop"] = {"jobs": [gh(2, company_name="MORSE Corp Co-op Opportunities")]}
    boards.titles["morsecorpcoop"] = "MORSE Corp Co-op Opportunities"
    assert boards.sweep() == 2
    assert {j["company"] for j in store.list("new")} == {"MORSE Corp"}


def test_two_feed_names_for_one_board_ask_the_board(boards, store):
    boards.pages["/feed"] = [row(url=f"https://jobs.ashbyhq.com/pivotal/{U}", company_name="Pivotal Aero", active=False),
                             row(url=f"https://jobs.ashbyhq.com/pivotal/{U}", company_name="Pivotal Software", active=False)]
    boards.pages["/ashby/pivotal"] = {"jobs": [ash()]}
    assert boards.sweep() == 1
    assert store.list("new")[0]["company"] == "Pivotal"


@pytest.mark.parametrize("skip", ["Meridian Partners", "MORSE Corp", "morse"])
def test_skipping_works_under_either_name(boards, cfg, skip):
    cfg.settings["skip_companies"] = [skip]
    boards.pages["/feed"] = [row(url="https://job-boards.greenhouse.io/morse/jobs/1", company_name="Meridian Partners")]
    boards.pages["/greenhouse/morse"], boards.titles["morse"] = {"jobs": [gh(2, company_name="MORSE Corp")]}, "MORSE Corp"
    assert boards.sweep() == 0


def test_a_name_we_had_to_guess_is_not_remembered(boards, cfg, store, monkeypatch):
    cfg.settings.update(feed_url="", watch={"ashby": ["bt"]})
    boards.pages["/ashby/bt"] = {"jobs": [ash()]}
    answers = [TimeoutError("timed out"), "Barnes & Thornburg Jobs"]

    def title(ats, board):
        if isinstance(answer := answers.pop(0), Exception):
            raise answer
        return answer
    monkeypatch.setattr(finder, "company_name", title)
    boards.sweep()
    boards.pages["/ashby/bt"]["jobs"].append(ash(U2))
    boards.later()
    boards.sweep()
    boards.pages["/ashby/bt"]["jobs"].append(ash("9" + U[1:]))
    boards.later()
    boards.sweep()  # a third question would find `answers` empty
    assert sorted(j["company"] for j in store.list("new")) == ["Barnes & Thornburg", "Barnes & Thornburg", "Bt"]


def test_labels_in_the_feed_also_count_on_the_board(boards, cfg, store):
    ids = [f"{n}{U[1:]}" for n in range(5)]
    boards.pages["/feed"] = [row(url=f"https://jobs.ashbyhq.com/acme/{i}", **labels) for i, labels in zip(ids[:4], (
        dict(degrees=["PhD"]), dict(terms=["Fall 2027"]), dict(category="Hardware"), dict(active=False)), strict=True)]
    boards.pages["/ashby/acme"] = {"jobs": [ash(i) for i in ids]}
    assert boards.sweep() == 2
    assert {j["job_id"] for j in store.list("new")} == set(ids[3:])
    cfg.settings["degree"] = "PhD"  # what is left out follows your settings
    assert boards.sweep() == 1


def test_unknown_season_counts_on_boards_too(boards, cfg):
    cfg.settings["unknown_season"] = False
    boards.pages["/feed"] = [row(active=False)]
    boards.pages["/ashby/acme"] = {"jobs": [ash(U), ash(U2, title="Software Intern, Summer 2027")]}
    assert boards.sweep() == 1


def test_a_company_you_stop_watching_is_not_asked_again(boards, cfg):
    cfg.settings.update(feed_url="", watch={"ashby": ["acme"]})
    boards.sweep()
    cfg.settings["watch"] = {}
    boards.later()
    boards.sweep()
    assert boards.asked.count("/ashby/acme") == 1


def test_a_slow_site_does_not_hold_up_the_others(boards, cfg, monkeypatch):
    monkeypatch.setattr(finder, "WAIT", 2)
    cfg.settings["watch"] = {"ashby": ["acme"]}
    go_on = threading.Event()
    boards.pages["/feed"] = [row(url=f"https://jobs.lever.co/slow/{U2}", active=False)]
    boards.pages["/lever/slow"] = lambda h: (go_on.wait(20), h.reply(200, json.dumps([dict(
        text="Software Intern", hostedUrl=f"https://jobs.lever.co/slow/{U2}", createdAt=time.time() * 1000)]).encode()))
    boards.pages["/ashby/acme"] = {"jobs": []}
    began = time.monotonic()
    boards.sweep()
    boards.pages["/ashby/acme"] = {"jobs": [ash()]}
    boards.later()
    assert boards.sweep() == 1 and time.monotonic() - began < 12
    assert boards.asked.count("/ashby/acme") == 2 and boards.asked.count("/feed") == 2
    assert boards.asked.count("/lever/slow") == 1  # never asked twice at once
    go_on.set()
    monkeypatch.setattr(finder, "WAIT", 5)
    for _ in range(50):
        if boards.sweep():  # what the slow one found is counted when it comes
            break
        time.sleep(0.1)
    else:
        pytest.fail("the slow site's job never came")


def test_your_companies_come_before_the_rest_of_the_same_site(boards, cfg, monkeypatch):
    cfg.settings["watch"] = {"lever": ["mine"]}
    boards.pages["/feed"] = [row(url=f"https://jobs.lever.co/l{n}/{U}", active=False) for n in range(4)]
    boards.sweep()
    asked = [p for p in boards.asked if "lever" in p]
    assert len(asked) == 5 and asked[0] == "/lever/mine"


def test_a_site_that_fails_every_other_time_is_left_alone(boards, monkeypatch):
    boards.pages["/feed"] = [row(url=f"https://jobs.lever.co/l{n:02}/{U}", active=False) for n in range(40)]
    real, asked = finder.read_board, []

    def read(ats, board, etag=None):
        if ats != "lever":
            return real(ats, board, etag)
        asked.append(board)
        if len(asked) % 2:
            raise TimeoutError("timed out")
        return [], None
    monkeypatch.setattr(finder, "read_board", read)
    boards.sweep()
    assert len(asked) < 12 and "lever: not reachable" in boards.log[-1]


def test_our_own_mistake_is_not_blamed_on_the_site(boards, store, monkeypatch):
    boards.pages["/feed"] = [row(url=f"https://jobs.ashbyhq.com/{b}/{U}", active=False) for b in "abcde"]
    for b in "abcde":
        boards.pages[f"/ashby/{b}"] = {"jobs": [ash()]}
    monkeypatch.setattr(finder, "pick", lambda items, s: 1 / 0)
    boards.sweep()
    assert len(boards.log) == 5 and all("ZeroDivisionError" in line for line in boards.log)
    assert not store.meta("pause_ashby")


def test_requests_to_one_site_are_spaced_out_across_threads(monkeypatch):
    monkeypatch.setattr(finder, "PAUSE", 0.05)
    monkeypatch.setitem(finder._free_at, "lever", 0.0)
    times = []
    threads = [threading.Thread(target=lambda: (finder._take_turn("lever"), times.append(time.monotonic()))) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert max(times) - min(times) >= 0.19


# -- links you give ------------------------------------------------------------
def test_past_applications_are_never_queued_again(store):
    url = f"https://jobs.ashbyhq.com/acme/{U}"
    finder.record_past(store, [url])
    finder.record_past(store, url)  # one link without a list is fine too
    job_id, message = finder.add_link(store, url + "/application")
    assert "submitted" in message and store.get(job_id)["status"] == "submitted"


def test_listing_a_job_as_applied_takes_it_out_of_the_queue(store, cfg):
    item = finder.from_feed([row()], cfg.settings)[0]
    job_id = finder.queue(store, item)
    force(store, job_id, "approved", approved_hash="x")
    finder.record_past(store, [item["url"]])
    job = store.get(job_id)
    assert (job["status"], job["approved_hash"]) == ("submitted", None)


def test_a_bad_link_in_already_applied_says_where(store):
    with pytest.raises(ValueError, match="already_applied"):
        finder.record_past(store, ["acme"])


@pytest.mark.parametrize("answer", [None, {}, {"title": None}, {"title": "X", "location": 5}])
def test_pasting_a_link_works_when_the_details_do_not(store, monkeypatch, answer):
    monkeypatch.setattr(finder, "fetch", lambda url, etag=None: (answer, None))
    job_id, message = finder.add_link(store, "https://job-boards.greenhouse.io/acme/jobs/9")
    assert message == "added" and store.get(job_id)["title"] == "Unknown role"


def test_pasting_a_link_the_finder_queues_meanwhile(store, monkeypatch):
    def describe(link):
        store.add(link, company="Acme", title="Intern", url="https://x.example", source="feed")
    monkeypatch.setattr(finder, "describe", describe)
    job_id, message = finder.add_link(store, f"https://jobs.ashbyhq.com/acme/{U}")
    assert job_id and message.startswith("already")


def test_waiting_as_long_as_a_busy_site_asks():
    def wait(value):
        return finder._wait_asked(urllib.error.HTTPError("", 429, "", {"Retry-After": value} if value else {}, None))
    assert wait("120") == 120 and wait("1") == 60 and wait(None) == 300 and wait("soon") == 300 and wait("9999999") == 86400
    assert wait("Mon, 01 Jan 2024 00:00:00 GMT") == 60
