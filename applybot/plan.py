"""From the questions on a form to the answers you review: what the profile knows, what you typed, what is left to you.

No browser here. worker.py reads and fills the form, web.py shows and changes the answers."""
from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path

from .answers import Field, Resolver, accept, as_date, as_list, drop_job_dates, missing, norm
from .config import Config
from .store import Store, bytes_hash, still

FRESH = 2 * 86400  # how long a posting counts as new


def resolve(cfg: Config, store: Store, job: dict, fields) -> list[dict]:
    r = Resolver(cfg.profile, cfg.answers, store.saved(), job["company"], job["location"])
    answers = [r.answer(f) for f in fields]
    drop_job_dates(answers)
    # Reading a form again must not lose what you typed for this job. You still approve it again.
    typed = {k: a for k, a in same_question(job["answers"], [a.dump() for a in answers]).items()
             if a["source"] in ("you", "cleared")}
    for a in answers:
        if was := typed.get(a.key):
            a.value, a.source, a.also = was["value"], was["source"], []
            if not a.value:  # what the form would not take last time stays yours to answer, however often it is read
                a.tried, a.offers = was.get("tried", ""), was.get("offers", [])
            elif not _takes(a, was):  # yours to answer again. The profile never replaces your own words
                a.value, a.tried = None, ", ".join(as_list(was["value"]))
        if not _fits(a.kind, a.value):
            a.value, a.source = None, "blank"
    _whole_dates(answers)
    return [a.dump() for a in answers]


def same_question(old: list[dict], new: list[dict]) -> dict[str, dict]:
    """The old answers that still belong to the question with their key. When a form gains a second "If yes, please
    explain", nobody can tell which one yours was for. And one "I agree" never stands for another."""
    count = lambda answers: Counter(norm(a["label"]) for a in answers)
    before, now = count(old), count(new)
    return {a["key"]: a for a in old if before[norm(a["label"])] == now[norm(a["label"])]
            and (before[norm(a["label"])] == 1 or a["kind"] != "checkbox")}


def without_question(job: dict, answers: list[dict]) -> list[dict]:
    """What you typed for questions that `answers` no longer has: the form changed, or cannot tell two apart now."""
    said = lambda value: ", ".join(as_list(value))
    there = {said(a["value"]) for a in answers} | {a.get("tried") for a in answers}
    typed = [dict(label=a["label"], value=said(a["value"]) or a.get("tried")) for a in job["answers"]
             if a["source"] == "you" and a["kind"] != "checkbox"]  # a tick is no text to keep
    left = [a for a in [*job["unused"], *typed] if a["value"] and a["value"] not in there]
    return [a for n, a in enumerate(left) if a not in left[:n]]


def may_read(job: dict, read_today: int, limit: int) -> bool:
    """Whether this form still gets its turn today. Some turns are kept for new postings, which older ones would
    otherwise use up right after midnight."""
    if job["source"] == "you" or job["note"] or job["answers"]:  # you asked for it, or it was read before
        return True
    fresh = (job["posted_at"] or job["found_at"]) > time.time() - FRESH
    return read_today < (limit if fresh else limit - limit * 2 // 5)


def _takes(a, was: dict) -> bool:
    try:
        return a.kind == was["kind"] and accept(a.dump(), was["value"]) == was["value"]
    except ValueError:
        return False


def _whole_dates(answers) -> None:
    """A month without its year is worse than a blank: Ashby then fills in the current year by itself."""
    parts = {a.key: a for a in answers}
    for a in answers:
        other = parts.get(a.key.replace(" month#", " year#") if " month#" in a.key else a.key.replace(" year#", " month#"))
        if other and other is not a and a.source == "profile" and other.value is None:
            a.value, a.source = None, "blank"


def _fits(kind: str, value) -> bool:
    """A calendar box needs a day. "May 2028" does not name one, so that is for you to answer."""
    return kind != "date" or value is None or as_date(value) is not None


def refresh_waiting(cfg: Config, store: Store) -> None:
    """After you save an answer, fill it in on other applications waiting for the same question."""
    for job in store.list("questions"):
        fields = [Field(a["label"], a["kind"], a["required"], a["options"], int(a["key"].rsplit("#", 1)[1]),
                             help=a.get("help", ""))
                  for a in job["answers"]]
        # An answer you saved may stand in for one of yours that the form would not take.
        open_again = dict(job, answers=[a if a["value"] or a["source"] != "you" else dict(a, source="blank") for a in job["answers"]])
        # Only blanks are filled in. One the site did not recognize needs your words, not the profile's again.
        answers = [new if not old["value"] and (new["source"] == "saved" or not old.get("tried")) else old
                   for old, new in zip(job["answers"], resolve(cfg, store, open_again, fields), strict=True)]
        if answers != job["answers"]:
            store.move(job["id"], "questions" if missing(answers) else "ready",
                       only_from=("questions",), as_of=job["updated_at"], answers=answers)


def read_again_if_changed(cfg: Config, store: Store) -> int:
    """After you correct your profile, or update applybot, forms that were filled in before are read again.
    What you typed for a job stays, and an approval has to be given again."""
    here = Path(__file__).parent
    now = [bytes_hash(json.dumps([cfg.profile, cfg.answers], sort_keys=True, default=str).encode()),
           bytes_hash(b"".join((here / name).read_bytes() for name in ("answers.py", "plan.py", "form.py", "scan.js")))]
    before = store.meta("filled_with") or [store.meta("filled_from"), ""]  # the first version only kept the profile's
    if before == now:
        return 0
    if before[0] != now[0]:
        waiting, why = ("questions", "ready", "approved"), "you changed your profile or answers file"
    else:  # better rules should reach the forms that wait. What you approved, you have seen
        waiting, why = ("questions", "ready"), "applybot was updated"
    again = 0 if before[0] is None else sum(
        store.move(job["id"], "new", only_from=(job["status"],), as_of=job["updated_at"],
                   note=still(job, f"Filled in again, because {why}."))
        for job in store.list(*waiting))
    store.set_meta("filled_with", now)  # last, so that after a stop halfway the rest still gets its turn
    return again
