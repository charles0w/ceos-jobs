"""The questions `applybot init` asks. Turns your answers into the text of a profile.yaml."""
from __future__ import annotations

import json
import os
import re
import shlex

from .config import STRAY, TEMPLATES

# section, key, question, kind. Enter skips one, and applybot then asks you when a form needs it.
QUESTIONS = (
    ("identity", "first_name", "First name", "text"),
    ("identity", "last_name", "Last name", "text"),
    ("identity", "email", "Email", "text"),
    ("identity", "phone", "Phone", "text"),
    ("identity", "linkedin", "LinkedIn link", "text"),
    ("identity", "github", "GitHub link", "text"),
    ("identity", "city", "City you live in", "text"),
    ("identity", "state", "State, full name (California)", "text"),
    ("identity", "state_code", "State, two letters (CA)", "text"),
    ("identity", "zip", "ZIP code", "text"),
    ("identity", "country", "Country (Enter means United States)", "text"),
    ("work", "us_authorized", "Are you allowed to work in the U.S.?", "yes/no"),
    ("work", "us_citizen", "Are you a U.S. citizen?", "yes/no"),
    ("work", "needs_sponsorship", "Do you need visa sponsorship, now or in the future?", "yes/no"),
    ("work", "over_18", "Are you 18 or older?", "yes/no"),
    ("education", "school", "School", "text"),
    ("education", "degree", "Degree. Separate other ways to write it with ; (Bachelor's Degree; Bachelor's)", "list"),
    ("education", "major", "Major. Separate more than one with ;", "list"),
    ("education", "gpa", "GPA", "text"),
    ("education", "graduation", "When you graduate (May 2028)", "list"),
)

MONTHS = "January February March April May June July August September October November December".split()


def clean_path(typed: str) -> str:
    """Dragging a file into a terminal adds quotes, or a \\ before each space."""
    typed = typed.strip()
    if typed[:1] in ("'", '"') and typed[-1:] == typed[:1]:
        return typed[1:-1]
    if os.name != "nt" and "\\" in typed:
        try:
            return " ".join(shlex.split(typed))
        except ValueError:
            pass
    return typed


def interview(ask, say) -> str:
    """Ask everything and return the finished profile. Nothing is written until the end."""
    def asked(prompt: str) -> str:
        while STRAY.search(typed := ask(prompt)):
            say("  That came with characters I can't read. Please type it again.")
        return typed.strip()

    say("Press Enter to skip any question. You can change every answer later.\n")
    facts: dict[tuple[str, str], object] = {}
    for section, key, question, kind in QUESTIONS:
        typed = asked(f"{question}{' [yes/no]' if kind == 'yes/no' else ''}: ")
        while kind == "yes/no" and typed and typed.lower() not in ("y", "yes", "n", "no"):
            typed = asked("  Please type yes or no, or press Enter to skip: ")
        if key == "country":
            typed = typed or "United States"
        if typed:
            facts[section, key] = (typed.lower() in ("y", "yes") if kind == "yes/no" else typed if kind == "text"
                                   else [part.strip() for part in typed.split(";") if part.strip()])
    if m := re.fullmatch(r"([A-Za-z]{3,})\.? (20\d\d)", " ".join(facts.get(("education", "graduation"), []))):
        # "Spring 2028" names no month. That question is left for you.
        if month := next((name for name in MONTHS if name.lower().startswith(m[1].lower())), None):
            facts["education", "graduation_month"], facts["education", "graduation_year"] = month, m[2]
    resume = clean_path(asked("Where is your résumé? Drag the PDF here, or press Enter to add it later: "))
    if resume:
        # A relative path means "from here" to you, but "from the private folder" to the settings file.
        resume = os.path.abspath(os.path.expanduser(resume))
        if not os.path.isfile(resume):
            say(f"  There is no file at {resume}. Check it in profile.yaml.")
    return fill(facts, resume)


def fill(facts: dict[tuple[str, str], object], resume: str = "") -> str:
    """Put the facts into the template, keeping its comments. A JSON value is also a valid YAML value."""
    lines, section = [], ""
    for line in (TEMPLATES / "profile.yaml").read_text(encoding="utf-8").splitlines():
        if m := re.match(r"(\w+):", line):
            section = m[1]
        if (m := re.match(r"  (\w+):", line)) and (section, m[1]) in facts:
            line = f"  {m[1]}: {json.dumps(facts[section, m[1]], ensure_ascii=False)}"
        elif resume and section == "resumes" and re.match(r"  - path:", line):
            line = f"  - path: {json.dumps(resume, ensure_ascii=False)}"
        lines.append(line)
    return "\n".join(lines) + "\n"
