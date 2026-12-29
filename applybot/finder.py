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
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote, unquote, urlsplit

from . import links
from .answers import is_us, norm
from .filters import category_name, degree_name, in_us, is_internship, right_degree, right_field, right_season
from .net import TROUBLE, BadReply, fetch, get

BAD_ROW = (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError)


def when(value) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e11 else float(value)
    made = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (made if made.tzinfo else made.replace(tzinfo=timezone.utc)).timestamp()


def wanted(item: dict, s: dict) -> bool:
    """The filters from settings.yaml. Links you paste skip all of these."""
    title = item["title"]
    if {norm(item["company"]), norm(item.get("board") or "")} & {norm(str(c)) for c in s["skip_companies"] or []}:
        return False
    if s["title_include"] and not re.search(s["title_include"], title, re.I):
        return False
    if s["title_exclude"] and re.search(s["title_exclude"], title, re.I):
        return False
    if not right_degree(title, s["degree"]):
        return False
    if item["posted_at"] and time.time() - item["posted_at"] > s["max_age_days"] * 86400:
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


def from_feed(rows: list[dict], s: dict) -> list[dict]:
    term, degree = (s["term"] or "").lower(), degree_name(s["degree"])
    categories = {category_name(c) for c in s["categories"]}

    def make(row):
        if not row["active"] or not row.get("is_visible", True):
            return None
        if category_name(row["category"]) not in categories:
            return None
        terms = [t.lower() for t in row.get("terms") or []]
        # A third of the feed has no season. Those are kept unless the title names another one.
        unknown = not [t for t in terms if t != "n/a"]
        if term and term not in terms and not (unknown and s["unknown_season"] and right_season(row["title"], term)):
            return None
        if row.get("degrees") and degree not in row["degrees"]:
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
    raise ValueError(f"`watch` in settings.yaml has {ats!r}. Use greenhouse, ashby or lever.")


def read_board(ats: str, board: str, etag: str | None = None) -> tuple[list[dict] | None, str | None]:
    """Every job on a board, or None when nothing changed since `etag`."""
    data, etag = fetch(_board_url(ats, board), etag)
    if data is None:
        return None, etag
    rows = data if ats == "lever" else data.get("jobs") if isinstance(data, dict) else None
    items = _each(rows, lambda j: READ[ats](j, board))
    return [dict(i, board=board, source="watch") for i in items], etag


def pick(items: list[dict], s: dict) -> list[dict]:
    """The jobs from a board that you are looking for."""
    term = s["term"] or ""
    return [i for i in items if is_internship(i, term) and right_field(i["title"], s["categories"])
            and right_season(i["title"], term) and wanted(i, s)]


def board_name(ats: str, text: str) -> str:
    """The board name as the site spells it, from a name or a pasted link to the board."""
    text = str(text).strip().rstrip("/")
    if "://" in text:
        at = urlsplit(text)
        text = ("eu/" if at.hostname == "jobs.eu.lever.co" else "") + at.path.strip("/").split("/")[0]
    text = unquote(text)
    return text if ats == "lever" else text.lower()  # only Lever cares about capitals


def company_name(ats: str, board: str) -> str:
    """The company's proper name. Ashby and Lever leave it out of their job lists, but title the board page with it."""
    try:
        if ats == "greenhouse":
            return fetch(_board_url(ats, board).removesuffix("/jobs"))[0]["name"].strip()
        page = f"https://jobs.ashbyhq.com/{quote(board)}" if ats == "ashby" else \
            f"https://jobs{'.eu' if board.startswith('eu/') else ''}.lever.co/{quote(board.removeprefix('eu/'))}"
        status, _, body = get(page, None, 5_000_000)
        title = re.search(r"<title>([^<]{1,120})</title>", body.decode("utf-8", "replace"))
        name = re.sub(r"(^|\s+)jobs$", "", html.unescape(title[1]).strip(), flags=re.I) if title else ""
        if status == 200 and name:
            return name
    except (*TROUBLE, *BAD_ROW):
        pass
    return re.sub(r"[-_]+", " ", board.removeprefix("eu/")).title()


def _pick_named(ats: str, board: str, items: list[dict], name: str, s: dict) -> list[dict]:
    """The jobs you want, with the company's name on them. `name` is what the feed calls it, if it does."""
    items = pick([dict(i, company=name or i["company"]) for i in items], s)
    if items and not items[0]["company"]:
        name = company_name(ats, board)
        items = pick([dict(i, company=name) for i in items], s)  # again, because you may be skipping it
    return items


def from_board(ats: str, board: str, s: dict) -> list[dict]:
    board = board_name(ats, board)
    return _pick_named(ats, board, read_board(ats, board)[0] or [], "", s)


def find_board(job_id: str, company: str) -> links.Link | None:
    """The board a Greenhouse job is on. Network trouble goes to the caller."""
    names = []
    # Greenhouse redirects a bare job number to its board.
    status, headers, _ = get(f"https://boards.greenhouse.io/embed/job_app?token={job_id}", None)
    if status == 429 or status >= 500:
        raise urllib.error.HTTPError("", status, "busy", headers, None)
    if m := re.search(r"[?&]for=([\w-]+)", headers.get("Location") or ""):
        names.append(m[1].lower())
    # A few companies turn that page off. Try the obvious names too. Every name is checked against the job.
    words = re.findall(r"[\w-]+", norm(company))
    names += [n for n in ("".join(words), "-".join(words), words[0] if words else "") if n]
    for name in dict.fromkeys(names):
        try:
            job, _ = fetch(f"{_board_url('greenhouse', name)}/{job_id}")
        except urllib.error.HTTPError as err:
            if err.code != 404:
                raise
            continue
        if isinstance(job, dict) and str(job.get("id")) == job_id:
            return links.greenhouse(name, job_id, ".eu.greenhouse.io" in (job.get("absolute_url") or ""))
    return None


def resolve_board(link: links.Link, company: str) -> links.Link:
    """Company pages that wrap Greenhouse hide the board name. Without it the bot cannot open the form."""
    if link.ats != "greenhouse" or link.board:
        return link
    try:
        return find_board(link.job_id, company) or link
    except TROUBLE:
        return link


def describe(link: links.Link) -> dict | None:
    """Company, title and location for a pasted link, where the platform publishes them."""
    if not link.board or link.ats not in READ:
        return None
    try:
        if link.ats == "greenhouse":
            data, _ = fetch(f"{_board_url('greenhouse', link.board)}/{link.job_id}")
            item = _read_greenhouse(data, link.board)
        else:
            items = read_board(link.ats, link.board)[0] or []
            item = next((i for i in items if links.parse(i["url"]).key == link.key), None)
        if item is None:
            return None
        return dict(company=item["company"] or company_name(link.ats, link.board), title=item["title"],
                    location="; ".join(p for p in item["places"] if p), posted_at=item["posted_at"])
    except (*TROUBLE, *BAD_ROW):
        return None


# -- the queue -----------------------------------------------------------------
def queue(store, item: dict) -> int | None:
    link = links.parse(item["url"])
    if store.by_key(link.key):
        return None
    return store.add(resolve_board(link, item["company"]), company=item["company"], title=item["title"],
                     location="; ".join(p for p in item["places"] if p), url=item["url"], source=item["source"],
                     posted_at=item["posted_at"])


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
            store.move(known["id"], "submitted", approved_hash=None, note="You listed this as already applied.",
                       only_from=("new", "questions", "ready", "approved", "yours", "check", "failed", "skipped"))


def add_link(store, url: str) -> tuple[int | None, str]:
    """Queue a link you pasted. Returns (job id, message)."""
    link = links.parse(url)
    if known := store.by_key(link.key):
        return known["id"], f"already in your list ({known['status']})"
    host = re.sub(r"^(www|jobs|careers)\.", "", urlsplit(url.strip()).hostname)
    link = resolve_board(link, host.split(".")[0])
    info = describe(link) or {}
    job_id = store.add(link, company=info.get("company") or link.board or host, url=url.strip(), source="you",
                       title=info.get("title") or "Unknown role", location=info.get("location", ""),
                       posted_at=info.get("posted_at"))
    if job_id is None:  # the finder queued it while we looked it up
        known = store.by_key(link.key)
        return known["id"], f"already in your list ({known['status']})"
    return job_id, "added"


# -- looking for jobs ----------------------------------------------------------
# `probe` is a job number: a board we know only by a company page, whose name is looked up from that job.
BOARDS = """CREATE TABLE IF NOT EXISTS boards (
  ats TEXT NOT NULL, board TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', probe TEXT, etag TEXT,
  checked_at REAL NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0, fails INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (ats, board))"""
PAUSE = 0.5           # seconds between two requests to the same site. Greenhouse refused at five a second.
WEEK = 7 * 86400
RULES = 1             # raise this when the filters above change, so that unchanged boards are read again
FILTERS = ("term", "unknown_season", "categories", "degree", "us_only", "max_age_days", "title_include",
           "title_exclude", "skip_companies", "feed_url")


def _due(at: float, minutes: float) -> bool:
    return not 0 <= time.time() - at < minutes * 60  # a time in the future means the clock was changed


def _start_over_if_changed(store, s: dict) -> None:
    """Sites say "nothing new" to a repeated question. After you change a filter, ask from the beginning."""
    with store.db() as db:
        db.execute(BOARDS)
        mark = hashlib.sha256(json.dumps([RULES, [s[f] for f in FILTERS]], default=str).encode()).hexdigest()
        row = db.execute("SELECT value FROM meta WHERE name='filters'").fetchone()
        if row and json.loads(row["value"]) == mark:
            return
        db.execute("UPDATE boards SET etag=NULL, next_at=0 WHERE fails=0")
        db.execute("DELETE FROM meta WHERE name IN ('feed_etag', 'feed_at')")
        db.execute("INSERT OR REPLACE INTO meta VALUES ('filters', ?)", (json.dumps(mark),))


def _queue_all(store, items: list[dict], log) -> tuple[int, bool]:
    """Returns (how many were new, whether all went well)."""
    added, fine = 0, True
    for item in items:
        try:
            added += queue(store, item) is not None
        except Exception as err:
            fine = False
            log(f"{item['company']}, {item['title']}: {err}")
    return added, fine


def learn_boards(store, rows: list[dict]) -> None:
    """Remember every company board named in the feed's links, with the company's proper name."""
    found = {}
    for row in rows:
        try:
            link, name = links.parse(row["url"]), row["company_name"].strip()
            if link.board and link.ats in READ:
                found[link.ats, link.board] = (name, None)
            elif link.ats == "greenhouse" and row["active"]:  # a closed job no longer tells its board
                found["greenhouse", f"?{norm(name)}"] = (name, link.job_id)
        except BAD_ROW:
            continue
    with store.db() as db:
        db.execute(BOARDS)
        db.executemany("INSERT INTO boards (ats, board, name, probe) VALUES (?,?,?,?) ON CONFLICT (ats, board)"
                       " DO UPDATE SET name=excluded.name, probe=excluded.probe",
                       [(*key, *value) for key, value in found.items()])


def _check_feed(store, s: dict, log) -> int:
    store.set_meta("feed_at", time.time())
    try:
        rows, etag = fetch(s["feed_url"], store.meta("feed_etag"))
        if rows is None:
            return 0
        items = from_feed(rows, s)
        learn_boards(store, rows)
        seen = {str(t).lower() for r in rows if isinstance(r, dict) for t in r.get("terms") or []}
        if s["term"] and s["term"].lower() not in seen:
            log(f"feed: no jobs at all for {s['term']!r}. Check `term` and `feed_url` in settings.yaml.")
        added, fine = _queue_all(store, items, log)
        if fine:
            store.set_meta("feed_etag", etag)
        return added
    except urllib.error.HTTPError as err:
        log("feed: the shared list has moved. Check `feed_url` in settings.yaml." if err.code in (404, 410)
            else f"feed: {err}. Trying again later.")
    except Exception as err:  # network or format trouble: say so, try again next time
        log(f"feed: {err}. Trying again later.")
    return 0


def _wait_asked(err: urllib.error.HTTPError) -> float:
    """How long a busy site wants us to stay away."""
    asked = (err.headers.get("Retry-After") or "") if err.headers else ""
    try:
        seconds = float(asked) if asked.isdigit() else parsedate_to_datetime(asked).timestamp() - time.time()
    except (ValueError, TypeError):
        seconds = 300
    return min(max(seconds, 60), 86400)


def _check_board(store, row: dict, s: dict, log) -> int:
    """Read one board and queue what fits. Network and format errors go to the caller."""
    ats, board = row["ats"], row["board"]
    if row["probe"]:
        link = find_board(row["probe"], row["name"])
        if link is None:
            raise urllib.error.HTTPError("", 404, "no such board", None, None)
        with store.db() as db:
            db.execute("INSERT OR IGNORE INTO boards (ats, board, name) VALUES (?,?,?)", (ats, link.board, row["name"]))
        _save_board(store, row, None, WEEK)
        return 0
    items, etag = read_board(ats, board, row["etag"])
    items = _pick_named(ats, board, items or [], row["name"], s)
    added, fine = _queue_all(store, items, log)
    if items:
        row = dict(row, name=items[0]["company"])
    _save_board(store, row, etag if fine else None, row["every"])
    return added


def _save_board(store, row: dict, etag: str | None, wait: float, fails: int = 0) -> None:
    now = time.time()
    with store.db() as db:
        db.execute("UPDATE boards SET name=?, etag=?, checked_at=?, next_at=?, fails=? WHERE ats=? AND board=?",
                   (row["name"], etag, now, now + wait, fails, row["ats"], row["board"]))


def _check_site(store, ats: str, rows: list[dict], s: dict, log) -> int:
    """One site's boards, one request at a time. Stops early when the site or the network is struggling."""
    added = in_a_row = 0
    for row in rows:
        try:
            added += _check_board(store, row, s, log)
            in_a_row = 0
        except Exception as err:
            code = getattr(err, "code", None)
            if code == 429:
                wait = _wait_asked(err)
                store.set_meta(f"pause_{ats}", time.time() + wait)
                log(f"{ats}: asked to slow down. Waiting {wait / 60:.0f} minutes.")
                break
            gone = code in (404, 410)
            # A missing board is asked for less and less often, down to once a week. So is one that keeps failing.
            wait = min(row["every"] * 4 ** min(row["fails"] + 1, 8), 3600 if row["mine"] else WEEK)
            if isinstance(err, (BadReply, urllib.error.HTTPError)):
                _save_board(store, row, None, wait, row["fails"] + 1)
            else:
                _save_board(store, row, row["etag"], row["every"], row["fails"])
            if row["mine"]:
                log(f"{ats}/{row['board']}: " + ("no such board. Check the name under `watch` in settings.yaml."
                                                 if gone else str(err)))
            in_a_row = 0 if gone else in_a_row + 1
            if in_a_row == 3:
                log(f"{ats}: not reachable right now. Trying again later.")
                store.set_meta(f"pause_{ats}", time.time() + 600)
                break
        time.sleep(PAUSE)
    return added


def _check_boards(store, s: dict, log) -> int:
    now = time.time()
    mine = {(ats, board_name(ats, b)) for ats, boards in (s["watch"] or {}).items()
            for b in ([boards] if isinstance(boards, str) else boards or []) if b}
    with store.db() as db:
        db.executemany("INSERT OR IGNORE INTO boards (ats, board) VALUES (?,?)", list(mine))
        rows = [dict(r) for r in db.execute("SELECT * FROM boards WHERE next_at<=? OR checked_at>? ORDER BY next_at",
                                            (now, now))]
    due: dict[str, list] = {}
    for row in rows:
        row["mine"] = (row["ats"], row["board"]) in mine
        row["every"] = s["watch_minutes" if row["mine"] else "feed_boards_minutes"] * 60
        if row["mine"] or s["watch_feed_boards"]:
            due.setdefault(row["ats"], []).append(row)
    due = {ats: sorted(boards, key=lambda r: not r["mine"]) for ats, boards in due.items()
           if not 0 < store.meta(f"pause_{ats}", 0) - now <= 86400}
    added = []
    threads = [threading.Thread(target=lambda a=ats: added.append(_check_site(store, a, due[a], s, log)), daemon=True)
               for ats in due]  # not a ThreadPoolExecutor, which would hold up Ctrl+C
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return sum(added)


def sweep(store, s: dict, log=print) -> int:
    """Check whichever sources are due. One failing source never stops the others."""
    added = 0
    try:
        _start_over_if_changed(store, s)
        if s["feed_url"] and _due(store.meta("feed_at", 0), s["feed_minutes"]):
            added += _check_feed(store, s, log)
        added += _check_boards(store, s, log)
    except Exception as err:
        log(f"looking for jobs: {type(err).__name__}: {err}")
    return added
