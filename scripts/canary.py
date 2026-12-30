"""Does applybot still understand the forms of today? Practises on one open internship per site, with a made-up person.

Nothing is sent: every form goes through `applybot rehearse`, which blocks every write. Run it by hand with
    uv run python scripts/canary.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import yaml

from applybot import config, finder, links, rehearse

SITES = ("greenhouse", "ashby")
TRIES = 3  # postings per site. One can be closed or odd, but when three fail, the site has changed
PERSON = {
    "identity": dict(first_name="Sam", last_name="Lee", email="sam@example.com", phone="(415) 555-0134",
                     linkedin="https://www.linkedin.com/in/example", city="Berkeley", state="California", state_code="CA",
                     zip="94704", country="United States"),
    "work": dict(us_authorized=True, us_citizen=True, needs_sponsorship=False, over_18=True),
    "education": dict(school="University of California, Berkeley", degree=["Bachelor's Degree", "Bachelor's"],
                      major=["Computer Science"], gpa=3.8, graduation=["May 2028"], graduation_month="May", graduation_year=2028),
    "resumes": [{"path": "resume.pdf"}],
}


def made_up(home: Path) -> config.Config:
    os.environ["APPLYBOT_HOME"] = str(home)
    config.init()
    settings = {**finder.USUAL, "browser_channel": "", "browser_path": os.environ.get("APPLYBOT_TEST_BROWSER", "")}
    for name, data in (("profile", PERSON), ("settings", settings)):
        (home / f"{name}.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    (home / "resume.pdf").write_bytes(b"%PDF-1.4 made up")
    return config.load()


def postings(settings: dict):
    """Internships from the shared feed that are still open on the company's own board, one per company."""
    rows, _ = finder.fetch(settings["feed_url"])
    seen = set()
    for item in finder.from_feed(rows, {**settings, "term": "", "max_age_days": 60}):
        link = links.parse(item["url"])
        if link.ats not in SITES or not link.board or (link.ats, link.board) in seen:
            continue
        seen.add((link.ats, link.board))
        yield link


def is_open(link: links.Link) -> bool:
    return any(job["key"] == link.key for job in finder.read_board(link.ats, link.board)[0])


def problems(report: dict) -> list[str]:
    """What applybot did not understand. Never says what was answered."""
    answers, wrong = report["answers"], []
    if not answers:
        wrong.append("no questions found")
    if bare := sum("no label" in a["label"] for a in answers):
        wrong.append(f"{bare} without a label")
    if not any(a["kind"] == "file" and a["value"] for a in answers):
        wrong.append("nowhere to put the résumé")
    # Ashby's saved answers are caught too. Only the last request is the application.
    if not any("ApiSetFormValue" not in caught["url"] for caught in report["would_send"]):
        wrong.append(f"no application to catch (it ended as {report.get('result') or report['prepared']!r})")
    return wrong


def look(cfg: config.Config, site: str, found: list[links.Link]) -> bool:
    """Whether one of the first few open postings works from the first question to the caught application."""
    tried = 0
    for link in found[:20]:
        try:
            if not is_open(link):
                continue
            report = rehearse.run(cfg, link.apply_url)
            wrong = problems(report)
            said = ", ".join([f"{len(report['answers'])} questions", *(wrong or ["application caught, nothing sent"])])
        except Exception as err:
            wrong, said = True, f"{type(err).__name__}: {(str(err).splitlines() or [''])[0]}"
        tried += 1
        print(f"{'FAILED' if wrong else 'ok'}  {link.apply_url}  {said}", flush=True)
        if not wrong:
            return True
        if tried == TRIES:
            break
    print(f"FAILED  {site}: " + ("the forms may have changed. Look closer with `uv run applybot rehearse` and one of these links."
                                 if tried else "no open internship found to try."))
    return False


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        cfg = made_up(Path(folder))
        found = list(postings(cfg.settings))
        return 0 if all([look(cfg, site, [link for link in found if link.ats == site]) for site in SITES]) else 1


if __name__ == "__main__":
    sys.exit(main())
