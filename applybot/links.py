"""Work out which application system a job link belongs to."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, unquote, urlsplit

UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

# Systems where the bot fills the form and, once approved, presses Submit itself.
AUTO = {"greenhouse", "ashby"}
# Systems where the bot fills what it can and leaves the window open for you to submit.
# Lever shows a CAPTCHA on submit, which the bot never tries to solve.
ASSISTED = {"lever"}


def can_fill(ats: str, board: str | None) -> bool:
    return bool(board) and ats in AUTO | ASSISTED


# Query parameters that say where a click came from, not which job it is.
TRACKING = re.compile(r"(utm_\w+|ref|src|source|gh_src|fbclid|gclid|lever-source.*|lever-origin)=", re.I)


@dataclass(frozen=True)
class Link:
    ats: str
    board: str | None  # the company's name in its board link. Lever's European boards start with "eu/".
    job_id: str | None
    apply_url: str
    key: str  # identity used for de-duplication


def board_name(ats: str, text: str) -> str:
    """The board name as the site spells it, from a name or a pasted link to the board."""
    text = str(text).strip().rstrip("/")
    if "://" in text:
        at = urlsplit(text)
        text = ("eu/" if at.hostname == "jobs.eu.lever.co" else "") + at.path.strip("/").split("/")[0]
    text = unquote(text)
    return text if ats == "lever" else text.lower()  # only Lever cares about capitals


def greenhouse(board: str, job_id: str, eu: bool = False) -> Link:
    url = f"https://job-boards.{'eu.' if eu else ''}greenhouse.io/embed/job_app?for={board}&token={job_id}"
    return Link("greenhouse", board, job_id, url, f"greenhouse:{job_id}")


def ashby(board: str, job_id: str) -> Link:
    # Ashby ignores case in board names.
    board, job_id = board.lower(), job_id.lower()
    url = f"https://jobs.ashbyhq.com/{quote(board)}/{job_id}/application"
    return Link("ashby", board, job_id, url, f"ashby:{job_id}")


def lever(board: str, job_id: str) -> Link:
    job_id = job_id.lower()
    host, name = ("jobs.eu.lever.co", board[3:]) if board.startswith("eu/") else ("jobs.lever.co", board)
    return Link("lever", board, job_id, f"https://{host}/{quote(name)}/{job_id}/apply", f"lever:{job_id}")


def parse(url: str) -> Link:
    url = url.strip()
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        host = ""
    if not host or parts.scheme.lower() not in ("http", "https"):
        raise ValueError(f"not a web link: {url!r}. Copy the whole link, starting with https://")
    query = parse_qs(parts.query)
    given = lambda name, form: next((v.strip() for v in query.get(name, []) if re.fullmatch(form, v.strip())), None)
    on = lambda site: host == site or host.endswith("." + site)  # "clever.co" is not "lever.co"

    if on("greenhouse.io"):
        eu, token = ".eu." in host, given("token", r"\d+") or given("gh_jid", r"\d+")
        if m := re.search(r"/([\w-]+)/jobs/(\d+)", parts.path):
            return greenhouse(m[1].lower(), m[2], eu)
        if token and (board := given("for", r"[\w-]+")):
            return greenhouse(board.lower(), token, eu)
        if token and (m := re.fullmatch(r"/([\w-]+)/?", parts.path)):
            return greenhouse(m[1].lower(), token, eu)
        if token:  # the board name is resolved later
            return Link("greenhouse", None, token, url, f"greenhouse:{token}")
    elif job_id := given("gh_jid", r"\d+"):
        # A company page wrapping a Greenhouse job. The board name is resolved later.
        return Link("greenhouse", None, job_id, url, f"greenhouse:{job_id}")
    if m := re.match(rf"/([^/]+)/({UUID})", parts.path, re.I):
        if host == "jobs.ashbyhq.com":
            return ashby(unquote(m[1]), m[2])
        if host in ("jobs.lever.co", "jobs.eu.lever.co"):
            return lever(("eu/" if ".eu." in host else "") + unquote(m[1]), m[2])

    if host in ("jobs.ashbyhq.com", "jobs.lever.co", "jobs.eu.lever.co") or on("greenhouse.io"):
        raise ValueError(f"{url} is a company's job list, not one job. Paste the job itself, "
                         "or add the company under `watch` in settings.yaml.")

    ats = next((name for site, name in (
        ("myworkdayjobs.com", "workday"), ("myworkdaysite.com", "workday"), ("icims.com", "icims"),
        ("smartrecruiters.com", "smartrecruiters"), ("oraclecloud.com", "oracle"), ("taleo.net", "taleo"),
        ("workable.com", "workable"),
    ) if on(site)), "other")
    # Drop what does not identify the job, so the same posting from two places is one job.
    kept = "&".join(p for p in parts.query.split("&") if p and not TRACKING.match(p))
    path = parts.path.rstrip("/")
    if ats == "workday":
        path = re.sub(r"^/[a-z]{2}-[A-Z]{2}(?=/)", "", path)  # the page's language
    # Some sites name the job after the "#", as in "/careers#/job/12".
    spot = f"#{parts.fragment}" if re.search(r"\d", parts.fragment) else ""
    where = re.sub(r"^www\.", "", host) + (f":{port}" if port else "")
    return Link(ats, None, None, url, f"https://{where}{path}" + (f"?{kept}" if kept else "") + spot)
