"""Find new postings: the shared Simplify feed, plus company boards checked directly.

The feed lists a job a few hours after the employer posts it, but its links name hundreds of company
boards. Those are remembered and checked directly, which finds a new job within minutes.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import threading
import time
import urllib.error
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urlsplit

import yaml

from . import links
from .answers import is_us, norm
from .config import TEMPLATES
from .filters import (DEGREES, category_name, degree_name, in_us, is_internship, right_degree, right_field, right_season,
                      states_season)
from .names import proper_name
from .plan import still
from .store import BY_HAND, STATUS
from .net import TROUBLE, BadReply, fetch, get

BAD_ROW = (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError)


# -- settings ------------------------------------------------------------------
USUAL = yaml.safe_load((TEMPLATES / "settings.yaml").read_text(encoding="utf-8"))
FILTERS = ("term", "unknown_season", "categories", "degree", "us_only", "max_age_days",
           "max_age_days_fillable", "title_include", "title_exclude", "skip_companies", "feed_url")
TIMES = ("feed_minutes", "feed_boards_minutes", "watch_minutes")


def tidy(s: dict) -> dict:
    """The settings the search uses, each in the shape the code expects. A ValueError says what to correct.

    Without this a typing mistake looks like trouble at every site, because each job then fails."""
    out = dict(s)
    for key in (*FILTERS, *TIMES, "watch_feed_boards", "watch"):
        usual, value, wrong = USUAL[key], s.get(key, USUAL[key]), None
        if isinstance(usual, bool):
            value = usual if value is None else value
            wrong = None if isinstance(value, bool) else "must be true or false"
        elif isinstance(usual, (int, float)):
            try:
                value = float(usual if value is None else value)
                wrong = None if value >= 0 else "can't be below zero"
            except (TypeError, ValueError):
                wrong = "must be a number"
        elif isinstance(usual, str):
            value = "" if value is None else str(value)
            if key.startswith("title_"):
                try:
                    re.compile(value)
                except re.error as err:
                    wrong = f"is not a valid search pattern ({err})"
        elif key == "watch":
            if not isinstance(value or {}, dict) or set(value or {}) - set(usual):
                wrong = f"needs company names under {', '.join(usual)}"
            else:
                value = {ats: _listed(boards) for ats, boards in (value or {}).items()}
        else:
            value = _listed(value)
            if key == "categories":
                value = [c.strip() for text in value for c in text.split(",") if c.strip()]
                wrong = None if value else f"is empty, so no job would fit. Use some of {', '.join(usual)}"
        if wrong:
            raise ValueError(f"`{key}` in settings.yaml {wrong}" + (f": {value!r}" if value else ""))
        out[key] = value
    return out


def _listed(value) -> list[str]:
    """One name without a list is fine too. Blank entries are dropped."""
    return [str(v).strip() for v in (value if isinstance(value, list) else [value]) if v is not None and str(v).strip()]


# -- filters -------------------------------------------------------------------
def when(value) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e11 else float(value)
    made = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (made if made.tzinfo else made.replace(tzinfo=timezone.utc)).timestamp()


def skipped(names: list[str], s: dict) -> bool:
    """Whether you skip this company, under any name it goes by."""
    return bool({norm(n) for n in names} & {norm(c) for c in s["skip_companies"]} - {""})


def right_time(title: str, s: dict) -> bool:
    return right_season(title, s["term"]) and (s["unknown_season"] or not s["term"] or states_season(title))


def wanted(item: dict, s: dict) -> bool:
    """The filters from settings.yaml. Links you paste skip all of these."""
    title = item["title"]
    if skipped([item["company"], item.get("board") or ""], s):
        return False
    if s["title_include"] and not re.search(s["title_include"], title, re.I):
        return False
    if s["title_exclude"] and re.search(s["title_exclude"], title, re.I):
        return False
    if not right_degree(title, s["degree"]):
        return False
    fillable = links.parse(item["url"]).ats in links.AUTO | links.ASSISTED
    days = s["max_age_days_fillable" if fillable else "max_age_days"]
    if item["posted_at"] and time.time() - item["posted_at"] > days * 86400:
        return False
    # Unclear locations are kept. You see the location before approving.
    return not (s["us_only"] and item["places"] and all(in_us(p) is False for p in item["places"]))


# -- the shared feed -----------------------------------------------------------
def _each(rows, make) -> list:
    """Convert every row, leaving out the ones that are malformed. All of them malformed is an error."""
    if not isinstance(rows, list):
        raise BadReply("the job list has a new format")
    out, bad = [], 0
    for row in rows:
        try:
            out.append(make(row))
        except BAD_ROW:
            bad += 1
    if bad and not out:
        raise BadReply("the job list has a new format")
    return [x for x in out if x is not None]


def labels_fit(row: dict, s: dict) -> bool:
    """Whether the feed's own labels for a job allow it: its field, season and degrees."""
    if category_name(row["category"]) not in {category_name(c) for c in s["categories"]}:
        return False
    term, terms = s["term"].lower(), {t.lower() for t in row.get("terms") or []} - {"n/a"}
    # A third of the feed has no season. Then the title decides. "2027" alone means any season of that year.
    if term and not any(term in t for t in terms) and (terms or not right_time(row["title"], s)):
        return False
    degrees = {degree_name(d) for d in row.get("degrees") or []} & {"Associate's", *DEGREES}  # some say "Incomplete"
    return not (degrees and s["degree"]) or degree_name(s["degree"]) in degrees


def from_feed(rows: list[dict], s: dict) -> list[dict]:
    s = tidy(s)

    def make(row):
        if not row["active"] or not row.get("is_visible", True) or not labels_fit(row, s):
            return None
        item = dict(company=row["company_name"].strip(), title=row["title"].strip(), url=row["url"], source="feed",
                    places=[p for p in row.get("locations") or [] if p], posted_at=when(row.get("date_posted")))
        links.parse(item["url"])  # an unusable link is a malformed row
        return item if wanted(item, s) else None
    return _each(rows, make)


# -- company boards ------------------------------------------------------------
COUNTRIES = {"US": "United States", "CA": "Canada", "GB": "United Kingdom", "UK": "United Kingdom", "IE": "Ireland",
             "DE": "Germany", "FR": "France", "IN": "India", "SG": "Singapore", "AU": "Australia", "JP": "Japan",
             "CN": "China", "HK": "Hong Kong",
             "IL": "Israel", "NL": "Netherlands", "CH": "Switzerland", "PL": "Poland", "ES": "Spain", "MX": "Mexico",
             "BR": "Brazil", "KR": "South Korea", "TW": "Taiwan", "SE": "Sweden", "DK": "Denmark", "BE": "Belgium"}


def _place(text: str | None, country: str | None = None) -> str:
    """"San Francisco" with country "US" becomes "San Francisco, United States"."""
    text, country = (text or "").strip(), (country or "").strip()
    country = COUNTRIES.get(country.upper(), country)
    if not country or is_us(text) or country.lower() in text.lower():
        return text
    if len(country) == 2:  # "Baku, AZ" would read as Arizona
        return f"{text} (country {country.upper()})"
    return f"{text}, {country}" if text else country


def _ashby_place(at: dict) -> str:
    return _place(at.get("location"), ((at.get("address") or {}).get("postalAddress") or {}).get("addressCountry"))


def _read_greenhouse(j: dict, board: str) -> dict:
    eu = ".eu.greenhouse.io" in (j.get("absolute_url") or "")
    return dict(company=(j.get("company_name") or "").strip(), title=j["title"].strip(), type="",
                places=[_place((j.get("location") or {}).get("name"))],
                url=f"https://job-boards.{'eu.' if eu else ''}greenhouse.io/{board}/jobs/{int(j['id'])}",
                posted_at=when(j.get("first_published")))


def _read_ashby(j: dict, board: str) -> dict | None:
    if not j.get("isListed", True):
        return None
    return dict(company="", title=j["title"].strip(), type=j.get("employmentType") or "", url=j["jobUrl"],
                places=[_ashby_place(at) for at in (j, *(j.get("secondaryLocations") or []))],
                posted_at=when(j.get("publishedAt")))


def _read_lever(j: dict, board: str) -> dict:
    about = j.get("categories") or {}
    first = about.get("location")
    others = [p for p in about.get("allLocations") or [] if p != first]
    return dict(company="", title=j["text"].strip(), type=about.get("commitment") or "", url=j["hostedUrl"],
                places=[_place(first, j.get("country"))] + [_place(p) for p in others],
                posted_at=when(j.get("createdAt")))


READ = {"greenhouse": _read_greenhouse, "ashby": _read_ashby, "lever": _read_lever}


def _board_url(ats: str, board: str) -> str:
    if ats == "greenhouse":
        return f"https://boards-api.greenhouse.io/v1/boards/{quote(board, safe='')}/jobs"
    if ats == "ashby":
        return f"https://api.ashbyhq.com/posting-api/job-board/{quote(board, safe='')}"
    if ats == "lever":
        eu, name = (".eu", board[3:]) if board.startswith("eu/") else ("", board)
        return f"https://api{eu}.lever.co/v0/postings/{quote(name, safe='')}?mode=json"
    raise ValueError(f"{ats} is not a site with company boards")


PAUSE = 0.5           # seconds from one request to the next at the same site. Greenhouse refused at five a second.
_turn = {ats: threading.Lock() for ats in READ}
_free_at = dict.fromkeys(READ, 0.0)


def _take_turn(ats: str) -> None:
    """Every request to a site waits here first, so that together the threads never hurry it."""
    with _turn[ats]:
        time.sleep(max(0.0, _free_at[ats] - time.monotonic()))
        _free_at[ats] = time.monotonic() + PAUSE


def read_board(ats: str, board: str, etag: str | None = None) -> tuple[list[dict] | None, str | None, set[str]]:
    """Every job on a board, or None when nothing changed since `etag`. Last, the key of every job the site named at all,
    also those it does not list or that we could not read."""
    _take_turn(ats)
    data, etag = fetch(_board_url(ats, board), etag)
    if data is None:
        return None, etag, set()
    rows = data if ats == "lever" else data.get("jobs") if isinstance(data, dict) else None

    def make(j):
        item = READ[ats](j, board)
        return item and dict(item, board=board, source="watch", key=links.parse(item["url"]).key)
    return _each(rows, make), etag, {f"{ats}:{j.get('id')}".lower() for j in rows if isinstance(j, dict)}


def pick(items: list[dict], s: dict) -> list[dict]:
    """The jobs from a board that you are looking for."""
    return [i for i in items if is_internship(i, s["term"]) and right_field(i["title"], s["categories"])
            and right_time(i["title"], s) and wanted(i, s)]


def company_name(ats: str, board: str) -> str:
    """The title of a company's board, "" when it has none. Network trouble goes to the caller."""
    _take_turn(ats)
    if ats == "greenhouse":
        return fetch(_board_url(ats, board).removesuffix("/jobs"))[0]["name"].strip()
    # Ashby and Lever leave it out of their job lists, but title the board page with it.
    page = f"https://jobs.ashbyhq.com/{quote(board)}" if ats == "ashby" else \
        f"https://jobs{'.eu' if board.startswith('eu/') else ''}.lever.co/{quote(board.removeprefix('eu/'))}"
    status, headers, body = get(page, None, 5_000_000)
    if status != 200:
        raise urllib.error.HTTPError(page, status, "no board page", headers, None)
    title = re.search(r"<title>([^<]{1,120})</title>", body.decode("utf-8", "replace"))
    return html.unescape(title[1]).strip() if title else ""


def name_from_link(board: str) -> str:
    return re.sub(r"[-_]+", " ", board.removeprefix("eu/")).title()


def _name_without_feed(ats: str, board: str, own: str) -> str:
    try:
        own = own or company_name(ats, board)
    except (*TROUBLE, *BAD_ROW):
        pass
    return proper_name(own, "") or name_from_link(board)


def from_board(ats: str, board: str, s: dict) -> list[dict]:
    s, board = tidy(s), links.board_name(ats, board)
    items = pick(read_board(ats, board)[0] or [], s)
    if not items:
        return []
    name = _name_without_feed(ats, board, items[0]["company"])
    return [] if skipped([name], s) else [dict(i, company=name) for i in items]


def find_board(job_id: str, company: str) -> links.Link | None:
    """The board a Greenhouse job is on. Network trouble goes to the caller."""
    names = []
    # Greenhouse redirects a bare job number to its board.
    _take_turn("greenhouse")
    status, headers, _ = get(f"https://boards.greenhouse.io/embed/job_app?token={job_id}", None)
    if status == 429 or status >= 500:
        raise urllib.error.HTTPError("", status, "busy", headers, None)
    if m := re.search(r"[?&]for=([\w-]+)", headers.get("Location") or ""):
        names.append(m[1].lower())
    # A few companies turn that page off. Try the obvious names too. Every name is checked against the job.
    words = re.findall(r"[\w-]+", norm(company))
    names += [n for n in ("".join(words), "-".join(words), words[0] if words else "") if n]
    for name in dict.fromkeys(names):
        _take_turn("greenhouse")
        try:
            job, _ = fetch(f"{_board_url('greenhouse', name)}/{job_id}")
        except urllib.error.HTTPError as err:
            if err.code != 404:
                raise
            continue
        if isinstance(job, dict) and str(job.get("id")) == job_id:
            return links.greenhouse(name, job_id, ".eu.greenhouse.io" in (job.get("absolute_url") or ""))
    return None


def describe(link: links.Link) -> dict | None:
    """Company, title and location for a pasted link, where the platform publishes them."""
    if not link.board or link.ats not in READ:
        return None
    try:
        if link.ats == "greenhouse":
            _take_turn("greenhouse")
            data, _ = fetch(f"{_board_url('greenhouse', link.board)}/{link.job_id}")
            item = _read_greenhouse(data, link.board)
        else:
            items = read_board(link.ats, link.board)[0] or []
            item = next((i for i in items if links.parse(i["url"]).key == link.key), None)
        if item is None:
            return None
        return dict(company=_name_without_feed(link.ats, link.board, item["company"]), title=item["title"],
                    location="; ".join(p for p in item["places"] if p), posted_at=item["posted_at"])
    except (*TROUBLE, *BAD_ROW):
        return None



@contextmanager
def _writing(store):
    """One transaction, so that a thousand rows are one write and not a thousand."""
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        yield db


def _paused(store, ats: str) -> bool:
    return 0 < store.meta(f"pause_{ats}", 0) - time.time() <= 86400


def _pause_if_busy(store, ats: str, err: Exception) -> float | None:
    """Stay away as long as the site asks. Returns the seconds, or None when this was other trouble."""
    if getattr(err, "code", None) != 429:
        return None
    wait = _wait_asked(err)
    store.set_meta(f"pause_{ats}", time.time() + wait)
    return wait


# -- the queue -----------------------------------------------------------------
TAKEN_DOWN = "The employer took this posting down."
LATER = "Its form could not be looked up just now. Trying again by itself."


def resolve_board(store, link: links.Link, company: str) -> tuple[links.Link, bool]:
    """Company pages that wrap Greenhouse hide the board name. Without it the bot cannot open the form.
    Returns (the link, whether that is final). It is not final when Greenhouse could not be asked."""
    if link.ats != "greenhouse" or link.board:
        return link, True
    if _paused(store, "greenhouse"):
        return link, False
    try:
        return find_board(link.job_id, company) or link, True
    except TROUBLE as err:
        _pause_if_busy(store, "greenhouse", err)
        return link, False


def _look_again(store, job_id: int, link: links.Link, company: str) -> None:
    """Keep a job out of the worker's hands until its board is known. See _find_hidden."""
    with _writing(store) as db:
        db.execute("INSERT OR IGNORE INTO boards (ats, board, name, probe) VALUES ('greenhouse', ?, ?, ?)",
                   (f"#{link.job_id}", company, link.job_id))
    store.move(job_id, "yours", only_from=("new", "yours"), note=LATER)


def _hand_out(store, job_id: int, link: links.Link, final: bool, company: str) -> None:
    """Only a form that applybot can read goes to the worker. The others would wait there for a turn they don't need."""
    if not final:
        _look_again(store, job_id, link, company)
    elif not links.can_fill(link.ats, link.board):
        store.move(job_id, "yours", only_from=("new",), note=BY_HAND)


def _company(store, ats: str, board: str, own: str = "", otherwise: str = "") -> str:
    """The company behind a board. Asks the site for its title once, and remembers the answer."""
    with store.db() as db:
        row = db.execute("SELECT name, own_name FROM boards WHERE ats=? AND board=?", (ats, board)).fetchone()
    known = row["own_name"] if row else ""
    own = own or known
    if not own and not _paused(store, ats):
        try:
            own = company_name(ats, board)
        except (*TROUBLE, *BAD_ROW) as err:  # not remembered, so the next job asks again
            _pause_if_busy(store, ats, err)
    if own != known:
        with _writing(store) as db:
            db.execute("UPDATE boards SET own_name=? WHERE ats=? AND board=?", (own, ats, board))
    return proper_name(own, row["name"] if row else otherwise) or otherwise or name_from_link(board)


def queue(store, item: dict) -> int | None:
    link = links.parse(item["url"])
    if store.by_key(link.key):
        return None
    link, final = resolve_board(store, link, item["company"])
    job_id = store.add(link, company=item["company"], title=item["title"], url=item["url"], source=item["source"],
                       location="; ".join(p for p in item["places"] if p), posted_at=item["posted_at"])
    if job_id:
        _hand_out(store, job_id, link, final, item["company"])
    return job_id


def record_past(store, urls: list[str]) -> None:
    """Note jobs you applied to earlier, so nothing applies to them again."""
    for url in [urls] if isinstance(urls, str) else urls:
        try:
            link = links.parse(str(url))
        except ValueError as err:
            raise ValueError(f"`already_applied` in settings.yaml: {err}") from None
        if job_id := store.add(link, company=link.board or link.ats, title="Applied before", url=url, source="past"):
            store.move(job_id, "submitted")
        elif known := store.by_key(link.key):  # found by itself before you listed it
            store.move(known["id"], "submitted", note="You listed this as already applied.",
                       only_from=("new", "questions", "ready", "approved", "yours", "check", "failed", "skipped"))


def add_link(store, url: str) -> tuple[int | None, str]:
    """Queue a link you pasted. Returns (job id, message)."""
    link = links.parse(url)
    if known := store.by_key(link.key):
        if known["status"] == "new" and known["source"] != "you" and store.move(known["id"], "new", only_from=("new",), source="you"):
            return known["id"], "already in your list, and now read next"
        return known["id"], f"already in your list ({STATUS[known['status']].lower()})"
    host = re.sub(r"^(www|jobs|careers)\.", "", urlsplit(url.strip()).hostname)
    link, final = resolve_board(store, link, host.split(".")[0])
    info = describe(link) or {}
    job_id = store.add(link, company=info.get("company") or link.board or host, url=url.strip(), source="you",
                       title=info.get("title") or "Unknown role", location=info.get("location", ""),
                       posted_at=info.get("posted_at"))
    if job_id:
        _hand_out(store, job_id, link, final, host.split(".")[0])
    if job_id is None:  # the finder queued it while we looked it up
        known = store.by_key(link.key)
        return known["id"], f"already in your list ({STATUS[known['status']].lower()})"
    return job_id, "added"


# -- looking for jobs ----------------------------------------------------------
WAIT = 20             # seconds one sweep waits for slow sites. They carry on by themselves, and the others go on.
WEEK = 7 * 86400
RULES = 2             # raise this when filters.py changes, so that unchanged boards are read again
_running: dict[tuple, threading.Thread] = {}
_added: dict[object, list[int]] = {}  # jobs queued since the last sweep returned, per queue
_told: set[tuple] = set()


def _due(at: float, minutes: float) -> bool:
    return not 0 <= time.time() - at < minutes * 60  # a time in the future means the clock was changed


def _start_over_if_changed(store, s: dict) -> None:
    """Sites say "nothing new" to a repeated question. After you change a filter, ask from the beginning."""
    mark = hashlib.sha256(json.dumps([RULES, [s[f] for f in FILTERS]]).encode()).hexdigest()
    if store.meta("filters") == mark:
        return
    with _writing(store) as db:
        db.execute("UPDATE boards SET etag=NULL, next_at=0 WHERE fails=0")
        db.execute("DELETE FROM feed_refused")
        db.execute("DELETE FROM meta WHERE name IN ('feed_etag', 'feed_at')")
        db.execute("INSERT OR REPLACE INTO meta VALUES ('filters', ?)", (json.dumps(mark),))


def _queue_all(store, items: list[dict], log) -> bool:
    """Returns whether all went well."""
    fine = True
    for item in items:
        try:
            if job_id := queue(store, item):
                _added.setdefault(store.path, []).append(job_id)
        except Exception as err:
            fine = False
            log(f"{item['company']}, {item['title']}: {err}")
    return fine


def learn_from_feed(store, rows: list[dict], s: dict) -> None:
    """Remember every company board named in the feed's links, and the jobs its labels rule out."""
    names, probes, refused = {}, {}, set()
    for row in rows:
        try:
            link, name = links.parse(row["url"]), row["company_name"].strip()
            if link.ats not in READ:
                continue
            if link.board:
                names.setdefault((link.ats, link.board), set()).add(name)
            elif row["active"]:  # a closed job no longer tells its board
                probes[f"?{norm(name)}"] = (name, link.job_id)
            if not labels_fit(row, s):
                refused.add((link.key,))
        except BAD_ROW:
            continue
    found = [(ats, board, called.pop() if len(called) == 1 else "", None) for (ats, board), called in names.items()]
    found += [("greenhouse", board, *about) for board, about in probes.items()]
    with _writing(store) as db:
        db.executemany("INSERT INTO boards (ats, board, name, probe, fed) VALUES (?,?,?,?,1) ON CONFLICT (ats, board)"
                       " DO UPDATE SET name=excluded.name, probe=excluded.probe, fed=1", found)
        db.execute("DELETE FROM feed_refused")
        db.executemany("INSERT OR IGNORE INTO feed_refused VALUES (?)", refused)


def _name_feed_jobs(store, items: list[dict], s: dict):
    """The feed has the wrong company now and then. Check the name with the board before it gets into an answer."""
    for item in items:
        link = links.parse(item["url"])
        if link.board and link.ats in READ and not store.by_key(link.key):
            item = dict(item, company=_company(store, link.ats, link.board, otherwise=item["company"]))
            if skipped([item["company"], link.board], s):
                continue
        yield item


def _check_feed(store, s: dict, log) -> None:
    store.set_meta("feed_at", time.time())
    try:
        rows, etag = fetch(s["feed_url"], store.meta("feed_etag"))
        if rows is None:
            return
        # The worker reads while we queue, and only so many a day. The feed has its oldest jobs first.
        items = sorted(from_feed(rows, s), key=lambda i: -(i["posted_at"] or 0))
        learn_from_feed(store, rows, s)
        seen = {str(t).lower() for r in rows if isinstance(r, dict) for t in r.get("terms") or []}
        if s["term"] and not any(s["term"].lower() in t for t in seen):
            log(f"feed: no jobs at all for {s['term']!r}. Check `term` and `feed_url` in settings.yaml.")
        if _queue_all(store, _name_feed_jobs(store, items, s), log):
            store.set_meta("feed_etag", etag)
    except urllib.error.HTTPError as err:
        log("feed: the shared list has moved. Check `feed_url` in settings.yaml." if err.code in (404, 410)
            else f"feed: {err}. Trying again later.")
    except Exception as err:  # network or format trouble: say so, try again next time
        log(f"feed: {err}. Trying again later.")


def _wait_asked(err: urllib.error.HTTPError) -> float:
    """How long a busy site wants us to stay away."""
    asked = (err.headers.get("Retry-After") or "") if err.headers else ""
    try:
        seconds = float(asked) if asked.isdigit() else parsedate_to_datetime(asked).timestamp() - time.time()
    except (ValueError, TypeError):
        seconds = 300
    return min(max(seconds, 60), 86400)


def _next_due(store, ats: str, s: dict) -> dict | None:
    """The board to read now: first where a job of yours is waiting, then companies you watch, then the rest."""
    mine, now = {links.board_name(ats, b) for b in s["watch"].get(ats, [])}, time.time()
    with store.db() as db:
        rows = db.execute("SELECT * FROM boards WHERE ats=? AND (next_at<=? OR checked_at>?)", (ats, now, now)).fetchall()
    best = None
    for row in rows:
        waiting, watched = row["board"].startswith("#"), row["board"] in mine
        if waiting or watched or (row["fed"] and s["watch_feed_boards"]):
            rank = (not waiting, not watched, row["next_at"])
            if best is None or rank < best[0]:
                best = rank, dict(row, mine=watched, waiting=waiting)
    if best is None:
        return None
    row = best[1]
    # At least a minute, or one board would be read over and over.
    row["every"] = max(s["watch_minutes" if row["mine"] else "feed_boards_minutes"], 1) * 60
    return row


def _check_board(store, row: dict, s: dict, log) -> None:
    """Read one board and queue what fits. Network and format errors go to the caller."""
    ats, board = row["ats"], row["board"]
    if row["probe"]:
        return _find_hidden(store, row)
    items, etag, named = read_board(ats, board, row["etag"])
    _taken_down(store, ats, board, None if items is None else named)
    items = [i for i in pick(items or [], s) if not store.by_key(i["key"])]
    if items:
        with store.db() as db:
            items = [i for i in items if not db.execute("SELECT 1 FROM feed_refused WHERE key=?", (i["key"],)).fetchone()]
    if items:
        name = _company(store, ats, board, items[0]["company"])
        items = [] if skipped([name, row["name"]], s) else [dict(i, company=name) for i in items]
    fine = _queue_all(store, items, log)
    _save_board(store, row, etag if fine else None, row["every"])


def _taken_down(store, ats: str, board: str, named: set[str] | None) -> None:
    """Say which jobs that wait for you are gone from their board, so that you don't answer their questions for nothing.
    It takes two looks in a row, because a site may leave some out for a moment. None is the same list as last time."""
    name = f"missing_{ats}/{board}"
    before = store.meta(name, {})  # job: how many looks in a row it was missing
    if named is None:
        missing = set(before)
    else:
        with store.db() as db:  # never a link you pasted: an employer can leave a job off its list on purpose
            waiting = [r["key"] for r in db.execute(
                "SELECT key FROM jobs WHERE status IN ('questions', 'ready') AND ats=? AND board=? AND source!='you'", (ats, board))]
        missing = {*waiting, *before} - named
    now = {key: min(before.get(key, 0) + 1, 3) for key in missing}
    for key, looks in now.items():
        if looks != 2:  # said once is enough: you may have had its form read again, and found it open
            continue
        job = store.by_key(key)
        store.move(job["id"], "failed", only_from=("questions", "ready"), as_of=job["updated_at"], note=still(job, TAKEN_DOWN))
    if now != before:
        store.set_meta(name, now)


def _find_hidden(store, row: dict) -> None:
    """Look up the board behind a company page, for the feed's sake or for a job that waits for it."""
    link = find_board(row["probe"], row["name"])
    job = store.by_key(f"greenhouse:{row['probe']}")
    if job and not job["board"] and (link or job["note"] == LATER):
        if link:
            store.move(job["id"], "new", only_from=("new", "yours"), note="", board=link.board, apply_url=link.apply_url)
        else:
            store.move(job["id"], "yours", only_from=("new", "yours"), note=BY_HAND)
    if row["waiting"]:
        with _writing(store) as db:
            db.execute("DELETE FROM boards WHERE ats=? AND board=?", (row["ats"], row["board"]))
        return
    if link is None:
        raise urllib.error.HTTPError("", 404, "no such board", None, None)
    with _writing(store) as db:
        db.execute("INSERT INTO boards (ats, board, name, fed) VALUES (?,?,?,1) ON CONFLICT (ats, board) DO UPDATE SET fed=1",
                   (row["ats"], link.board, row["name"]))
    _save_board(store, row, None, WEEK)


def _save_board(store, row: dict, etag: str | None, wait: float, fails: int = 0) -> None:
    now = time.time()
    with _writing(store) as db:
        db.execute("UPDATE boards SET etag=?, checked_at=?, next_at=?, fails=? WHERE ats=? AND board=?",
                   (etag, now, now + wait, fails, row["ats"], row["board"]))


def _check_site(store, ats: str, s: dict, log) -> None:
    """One site's boards that are due, one request at a time. Stops early when the site or the network is struggling."""
    trouble = 0
    while not _paused(store, ats) and (row := _next_due(store, ats, s)):
        try:
            _check_board(store, row, s, log)
            trouble = max(trouble - 1, 0)
        except Exception as err:
            code = getattr(err, "code", None)
            if wait := _pause_if_busy(store, ats, err):
                log(f"{ats}: asked to slow down. Waiting {wait / 60:.0f} minutes.")
                return
            gone = code in (404, 410)
            # A missing board is asked for less and less often, down to once a week. So is one that keeps failing.
            wait = min(row["every"] * 4 ** min(row["fails"] + 1, 8), 3600 if row["mine"] or row["waiting"] else WEEK)
            if isinstance(err, TROUBLE) and not isinstance(err, (BadReply, urllib.error.HTTPError)):
                _save_board(store, row, row["etag"], row["every"], row["fails"])
            else:
                _save_board(store, row, None, wait, row["fails"] + 1)
            if not isinstance(err, TROUBLE):  # our own fault, not the site's
                log(f"{ats}/{row['board']}: {type(err).__name__}: {err}")
            elif row["mine"]:
                log(f"{ats}/{row['board']}: " + ("no such board. Check the name under `watch` in settings.yaml."
                                                 if gone else str(err)))
            # Three failures in a row, or about two in three over a longer time.
            trouble += 2 if isinstance(err, TROUBLE) and not gone else 0
            if trouble >= 6:
                log(f"{ats}: not reachable right now. Trying again later.")
                store.set_meta(f"pause_{ats}", time.time() + 600)


def _start(store, source: str, check, *args, log) -> threading.Thread | None:
    """Look at one source in its own thread, unless the last look is still going on."""
    key = (store.path, source)
    if (last := _running.get(key)) and last.is_alive():
        return None

    def run():
        try:
            check(store, *args, log)
        except Exception as err:
            log(f"looking for jobs at {source}: {type(err).__name__}: {err}")
    _running[key] = threading.Thread(target=run, daemon=True)  # not a pool, which would hold up Ctrl+C
    _running[key].start()
    return _running[key]


def sweep(store, s: dict, log=print) -> int:
    """Check whichever sources are due, each at its own pace. Call it every half minute or so.

    Returns how many jobs were queued since the last call. A source still busy after WAIT seconds is left running,
    so a slow or failing site never holds up the others."""
    try:
        s = tidy(s)
    except ValueError as err:
        if (store.path, str(err)) not in _told:  # once is enough: settings are only read at the start
            _told.add((store.path, str(err)))
            log(f"Not looking for jobs. {err}. Correct it and restart applybot.")
        return 0
    until = time.monotonic() + WAIT
    wait_for = lambda threads: [t.join(max(until - time.monotonic(), 0)) for t in threads if t]
    try:
        _start_over_if_changed(store, s)
        with _writing(store) as db:
            db.executemany("INSERT OR IGNORE INTO boards (ats, board) VALUES (?,?)",
                           [(ats, links.board_name(ats, b)) for ats, boards in s["watch"].items() for b in boards])
        if s["feed_url"] and _due(store.meta("feed_at", 0), max(s["feed_minutes"], 1)):
            wait_for([_start(store, "feed", _check_feed, s, log=log)])  # first, because it names new boards
        wait_for([_start(store, ats, _check_site, ats, s, log=log) for ats in READ])
    except Exception as err:
        log(f"looking for jobs: {type(err).__name__}: {err}")
    new = _added.setdefault(store.path, [])
    count = len(new)
    del new[:count]
    return count
