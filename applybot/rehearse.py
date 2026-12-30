"""Practice run on a real form. Presses the real Submit button, but guard.py catches what would be sent."""
from __future__ import annotations

import re
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from . import finder
from .answers import missing
from .config import Config
from .guard import Guard
from .store import Store, file_hash


def sample(answer: dict):
    """A stand-in for a question you have not answered. Only ever used in a rehearsal."""
    label = answer["label"]
    if answer["kind"] == "checkbox":
        return "yes"
    if answer["kind"] == "checkboxes":
        return answer["options"][:1]
    if answer["options"] or answer.get("offers"):
        return (answer["options"] or answer["offers"])[0]
    if answer["kind"] == "number":
        return "2025" if re.search(r"\byear\b(?!s)", label, re.I) else "3"
    if answer["kind"] == "date":
        return "2027-06-01"
    if answer["kind"] == "combobox":  # a search box, for schools or places
        if re.search(r"school|universit|college", label, re.I):
            return "Stanford University"
        return "California" if re.search(r"\bstate\b", label, re.I) else "San Francisco, California"
    if re.search(r"\byear$|how many|number of", label, re.I):
        return "2025"
    return "https://example.com" if re.search(r"url|link|website|github|portfolio", label, re.I) else "Sample answer"


def run(cfg: Config, url: str) -> dict:
    """Read, fill and submit one job inside the guard. Uses a throwaway queue, never your real one."""
    from .worker import Worker

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        private = Config(Path(folder), cfg.profile, cfg.answers, cfg.settings)
        for entry in cfg.profile.get("resumes") or []:  # keep relative résumé paths working
            entry_path = Path(entry["path"]).expanduser()
            entry["path"] = str(entry_path if entry_path.is_absolute() else cfg.home / entry_path)
        store, guard = Store(Path(folder) / "rehearsal.db"), Guard()
        job_id, note = finder.add_link(store, url)
        with Worker(private, store, headless=True, guard=guard) as worker:
            status = worker.prepare(store.get(job_id))
            job = store.get(job_id)
            report = dict(company=job["company"], title=job["title"], url=url, prepared=status, note=job["note"],
                          asked=[a["label"] for a in missing(job["answers"])])
            if status in ("ready", "questions"):
                for _ in range(3):  # a sample answer can reveal a follow-up question
                    answers = job["answers"]
                    for a in missing(answers):
                        if a["kind"] != "file":
                            a["value"], a["source"] = sample(a), "sample"
                    store.approve(job, answers, file_hash(job["resume"]))
                    guard.caught.clear()  # reading the form also tries to save answers
                    report["result"] = worker.submit(store.get(job_id))
                    job = store.get(job_id)
                    if report["result"] == "new":
                        worker.prepare(job)
                        job = store.get(job_id)
                    elif report["result"] not in ("questions", "ready"):
                        break
                report["note"] = job["note"]
            report["answers"] = [{k: a[k] for k in ("label", "kind", "required", "value", "source")} for a in job["answers"]]
            report["would_send"] = guard.application()
            report["other_blocked"] = sorted({f"{c['method']} {urlparse(c['url']).hostname}" for c in guard.caught
                                              if c not in report["would_send"]})
        return report
