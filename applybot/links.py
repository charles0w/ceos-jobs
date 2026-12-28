"""Work out which application system a job link belongs to."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

# Systems where the bot fills the form and, once approved, presses Submit itself.
AUTO = {"greenhouse", "ashby"}
# Systems where the bot fills what it can and leaves the window open for you to submit.
# Lever shows a CAPTCHA on submit, which the bot never tries to solve.
ASSISTED = {"lever"}


@dataclass(frozen=True)
class Link:
    ats: str
    board: str | None
    job_id: str | None
    apply_url: str
    key: str  # identity used for de-duplication


def _greenhouse(board: str, job_id: str, eu: bool = False) -> Link:
    url = f"https://job-boards.{'eu.' if eu else ''}greenhouse.io/embed/job_app?for={board}&token={job_id}"
    return Link("greenhouse", board, job_id, url, f"greenhouse:{job_id}")


def parse(url: str) -> Link:
    url = url.strip()
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"not a web link: {url!r}")
    host = parts.netloc.lower()
    query = parse_qs(parts.query)

    if host.endswith("greenhouse.io"):
        if m := re.search(r"/([\w-]+)/jobs/(\d+)", parts.path):
            return _greenhouse(m[1].lower(), m[2], ".eu." in host)
        if "for" in query and "token" in query:
            return _greenhouse(query["for"][0].lower(), query["token"][0], ".eu." in host)
    if "gh_jid" in query and query["gh_jid"][0].isdigit():
        # A company page wrapping a Greenhouse job. The board name is resolved later.
        job_id = query["gh_jid"][0]
        return Link("greenhouse", None, job_id, url, f"greenhouse:{job_id}")
    if host == "jobs.ashbyhq.com" and (m := re.search(rf"^/([^/]+)/({UUID})", parts.path)):
        return Link("ashby", m[1], m[2], f"https://{host}/{m[1]}/{m[2]}/application", f"ashby:{m[2]}")
    if host.endswith("lever.co") and (m := re.search(rf"^/([^/]+)/({UUID})", parts.path)):
        return Link("lever", m[1], m[2], f"https://{host}/{m[1]}/{m[2]}/apply", f"lever:{m[2]}")

    if host in ("jobs.ashbyhq.com", "jobs.lever.co", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io",
                "boards.greenhouse.io"):
        raise ValueError(f"{url} is a company's job list, not one job. Paste the job itself, "
                         "or add the company under `watch` in settings.yaml.")

    ats = next((name for needle, name in (
        ("myworkday", "workday"), ("icims", "icims"), ("smartrecruiters", "smartrecruiters"),
        ("oraclecloud", "oracle"), ("taleo", "taleo"), ("workable", "workable"),
    ) if needle in host), "other")
    # Drop tracking parameters so the same posting from two places is one job.
    kept = "&".join(p for p in parts.query.split("&") if p and not re.match(r"(utm_|ref=|src=|source=)", p))
    clean = f"{parts.scheme}://{host}{parts.path.rstrip('/')}" + (f"?{kept}" if kept else "")
    return Link(ats, None, None, url, clean)
