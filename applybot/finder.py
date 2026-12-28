"""Find new postings: the shared Simplify feed, plus company boards checked directly."""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime

from . import links
from .answers import is_us, norm

AGENT = {"User-Agent": "applybot/0.1 (personal job search)"}
INTERN = re.compile(r"\bintern(ship)?s?\b|\bco-?op\b", re.I)
FIELD = re.compile(r"software|engineer|develop|data|machine learning|\bml\b|\bai\b|quant|research|swe\b", re.I)


def fetch(url: str, etag: str | None = None) -> tuple[object | None, str | None]:
    """GET JSON. Returns (None, etag) when nothing changed since last time."""
    headers = dict(AGENT, **({"If-None-Match": etag} if etag else {}))
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=40) as res:
            return json.load(res), res.headers.get("ETag")
    except urllib.error.HTTPError as err:
        if err.code == 304:
            return None, etag
        raise


def when(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e11 else float(value)
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def wanted(item: dict, s: dict) -> bool:
    """The filters from settings.yaml. Links you paste skip all of these."""
    title, company = item["title"], item["company"].lower()
    if company in {c.lower() for c in s["skip_companies"]}:
        return False
    if s["title_include"] and not re.search(s["title_include"], title, re.I):
        return False
    if s["title_exclude"] and re.search(s["title_exclude"], title, re.I):
        return False
    if item["posted_at"] and time.time() - item["posted_at"] > s["max_age_days"] * 86400:
        return False
    # Unclear locations are kept. You see the location before approving.
    return not (s["us_only"] and item["places"] and all(is_us(p) is False for p in item["places"]))


def from_feed(rows: list[dict], s: dict) -> list[dict]:
    out = []
    for row in rows:
        if not (row.get("active") and row.get("is_visible", True)):
            continue
        if s["term"] not in (row.get("terms") or []) or row.get("category") not in s["categories"]:
            continue
        if row.get("degrees") and s["degree"] not in row["degrees"]:
            continue
        item = dict(company=row["company_name"], title=row["title"], url=row["url"], source="feed",
                    places=row.get("locations") or [], posted_at=when(row.get("date_posted")))
        if wanted(item, s):
            out.append(item)
    return out


def _board_items(ats: str, board: str) -> list[dict]:
    if ats == "greenhouse":
        data, _ = fetch(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs")
        return [dict(company=j.get("company_name") or board, title=j["title"], places=[j["location"]["name"] or ""],
                     url=f"https://job-boards.greenhouse.io/{board}/jobs/{j['id']}",
                     posted_at=when(j.get("first_published"))) for j in data["jobs"]]
    if ats == "ashby":
        data, _ = fetch(f"https://api.ashbyhq.com/posting-api/job-board/{board}")
        return [dict(company=board, title=j["title"], places=[j.get("location") or ""], url=j["jobUrl"],
                     posted_at=when(j.get("publishedAt"))) for j in data["jobs"] if j.get("isListed", True)]
    data, _ = fetch(f"https://api.lever.co/v0/postings/{board}?mode=json")
    return [dict(company=board, title=j["text"], places=[(j.get("categories") or {}).get("location") or ""],
                 url=j["hostedUrl"], posted_at=when(j.get("createdAt"))) for j in data]


def from_board(ats: str, board: str, s: dict) -> list[dict]:
    year = re.search(r"20\d\d", s["term"])
    out = []
    for item in _board_items(ats, board):
        years = re.findall(r"20\d\d", item["title"])
        if not INTERN.search(item["title"]) or not FIELD.search(item["title"]):
            continue
        if year and years and year[0] not in years:
            continue
        item["source"] = "watch"
        if wanted(item, s):
            out.append(item)
    return out


def resolve_board(link: links.Link, company: str) -> links.Link:
    """Company pages that wrap Greenhouse hide the board name. Try the obvious ones, and verify."""
    if link.ats != "greenhouse" or link.board:
        return link
    words = norm(company).split()
    for guess in dict.fromkeys(("".join(words), "-".join(words), words[0] if words else "")):
        guess = re.sub(r"[^\w-]", "", guess)
        if not guess:
            continue
        try:
            job, _ = fetch(f"https://boards-api.greenhouse.io/v1/boards/{guess}/jobs/{link.job_id}")
        except urllib.error.HTTPError:
            continue
        if job and str(job.get("id")) == link.job_id:
            return links._greenhouse(guess, link.job_id)
    return link


def describe(link: links.Link) -> dict | None:
    """Company, title and location for a pasted link, where the platform publishes them."""
    try:
        if link.ats == "greenhouse" and link.board:
            j, _ = fetch(f"https://boards-api.greenhouse.io/v1/boards/{link.board}/jobs/{link.job_id}")
            return dict(company=j.get("company_name") or link.board, title=j["title"],
                        location=j["location"]["name"] or "", posted_at=when(j.get("first_published")))
        if link.ats in ("ashby", "lever"):
            for item in _board_items(link.ats, link.board):
                if link.job_id in item["url"]:
                    return dict(company=item["company"], title=item["title"],
                                location="; ".join(item["places"]), posted_at=item["posted_at"])
    except (urllib.error.URLError, KeyError, TimeoutError):
        return None
    return None


def queue(store, item: dict) -> int | None:
    link = links.parse(item["url"])
    if store.by_key(link.key):
        return None
    return store.add(resolve_board(link, item["company"]), company=item["company"], title=item["title"],
                     location="; ".join(item["places"]), url=item["url"], source=item["source"],
                     posted_at=item["posted_at"])


def record_past(store, urls: list[str]) -> None:
    """Note jobs you applied to earlier, so nothing applies to them again."""
    for url in urls:
        link = links.parse(url)
        if job_id := store.add(link, company=link.board or link.ats, title="Applied before", url=url, source="past"):
            store.move(job_id, "submitted")


def add_link(store, url: str) -> tuple[int | None, str]:
    """Queue a link you pasted. Returns (job id, message)."""
    link = links.parse(url)
    if known := store.by_key(link.key):
        return known["id"], f"already in your list ({known['status']})"
    host = re.sub(r"^(www|jobs|careers)\.", "", url.split("/")[2])
    link = resolve_board(link, host.split(".")[0])
    info = describe(link) or {}
    job_id = store.add(link, company=info.get("company") or link.board or host, title=info.get("title") or "Unknown role",
                       location=info.get("location", ""), url=url, source="you", posted_at=info.get("posted_at"))
    return job_id, "added"


def sweep(store, s: dict, log=print) -> int:
    """Check whichever sources are due. One failing source never stops the others."""
    now, added = time.time(), 0
    if now - store.meta("feed_at", 0) >= s["feed_minutes"] * 60:
        store.set_meta("feed_at", now)
        try:
            rows, etag = fetch(s["feed_url"], store.meta("feed_etag"))
            if rows is not None:
                added += sum(queue(store, i) is not None for i in from_feed(rows, s))
                store.set_meta("feed_etag", etag)
        except Exception as err:  # network or format trouble: say so, try again next time
            log(f"feed: {err}")
    if now - store.meta("watch_at", 0) >= s["watch_minutes"] * 60:
        store.set_meta("watch_at", now)
        for ats, boards in (s.get("watch") or {}).items():
            for board in boards or []:
                try:
                    added += sum(queue(store, i) is not None for i in from_board(ats, board, s))
                except Exception as err:
                    log(f"{ats}/{board}: {err}")
                time.sleep(0.3)
    return added
