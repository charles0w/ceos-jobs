"""Private settings. Everything personal lives in ~/.ceos-jobs, outside this public repo."""
from __future__ import annotations

import difflib
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import links

TEMPLATES = Path(__file__).parent / "templates"
FILES = ("profile.yaml", "answers.yaml", "settings.yaml")
BOARDS = {"greenhouse": ".greenhouse.io/", "ashby": ".ashbyhq.com/", "lever": ".lever.co/"}
YES_NO = {"work": ("us_authorized", "us_citizen", "permanent_resident", "us_person", "needs_sponsorship",
                   "needs_sponsorship_now", "over_18"),
          "education": ("enrolled",), "availability": ("relocate", "in_person")}
RESUME_TYPES = (".pdf", ".doc", ".docx", ".txt", ".rtf")
# Codes a terminal adds for keys like the arrows, and half characters. You can't see them, but a form would get them.
STRAY = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]")
# What the shared feed uses. Anything else would silently find nothing.
FEED = {"categories": ("Software", "AI/ML/Data", "Quant", "Hardware", "Product"),
        "degree": ("Associate's", "Bachelor's", "Master's", "PhD", "MBA")}
TERM = re.compile(r"(spring|summer|fall|autumn|winter)\s+(20\d\d)", re.I)
# How the person started us, so the commands we suggest work when pasted.
COMMAND = "uv run applybot" if os.environ.get("UV_RUN_RECURSION_DEPTH") else "applybot"


def wants_headless() -> bool:
    return os.environ.get("APPLYBOT_HEADLESS", "").strip().lower() not in ("", "0", "false", "no")


def browser_options(settings: dict) -> dict:
    """How the browser is started, by `check` and by the worker alike."""
    if path := settings.get("browser_path"):
        return {"executable_path": path}
    # Playwright switches off Chrome's sandbox, which keeps a web page away from your files, unless it is asked not to.
    # Its own Chromium goes without, because some Linux systems do not allow it one.
    channel = settings.get("browser_channel")
    return {"channel": channel, "chromium_sandbox": True} if channel else {}


def home() -> Path:
    return Path(os.environ.get("APPLYBOT_HOME") or "~/.ceos-jobs").expanduser()


@dataclass
class Config:
    home: Path
    profile: dict
    answers: list[dict]
    settings: dict

    def resume_path(self, entry: dict) -> Path:
        return self.home / os.path.expanduser(entry["path"])  # an absolute path replaces the folder

    def resume_for(self, title: str) -> Path:
        """First résumé whose `match` fits the title; one without `match` is the default."""
        for entry in self.profile.get("resumes") or []:
            if not entry.get("match") or re.search(entry["match"], title, re.I):
                return self.resume_path(entry)
        raise ConfigError("no résumé in profile.yaml fits this job (add one without `match` as the default)")


class ConfigError(Exception):
    pass


def listed(items: list[str]) -> str:
    return "Fix these first:\n" + "\n".join(f"  - {i}" for i in items)


def init(source: Path | None = None, profile: str | None = None) -> list[str]:
    """Create the private folder. Never overwrites a file that is already there."""
    if source:
        source = source.expanduser()
        if not any((source / name).is_file() for name in FILES):
            raise ConfigError(f"{source} has no {', '.join(FILES[:2])} or {FILES[2]}. Nothing was created.")
    root = home()
    if root.exists() and not root.is_dir():
        raise ConfigError(f"{root} is a file, not a folder. Move it away, or set APPLYBOT_HOME to another folder.")
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    made = []
    for name in FILES:
        target = root / name
        if target.exists():
            continue
        # Written under another name first, so a full disk can't leave half a file that looks finished.
        part = root / f"{name}.part"
        try:
            if name == "profile.yaml" and profile is not None:
                part.write_text(profile, encoding="utf-8")
            else:
                given = source / name if source else None
                shutil.copyfile(given if given and given.exists() else TEMPLATES / name, part)
            part.chmod(0o600)
            part.replace(target)
        finally:
            part.unlink(missing_ok=True)
        made.append(name)
    return made


# -- reading --------------------------------------------------------------------
class _AsTyped(yaml.SafeLoader):
    """Keeps every value the way you typed it. Ordinary YAML reads the ZIP code 02134 as the number
    1116, and drops the + from a phone number."""


_AsTyped.yaml_implicit_resolvers = {}
_AsTyped.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(yes|no|true|false)$", re.I), list("yYnNtTfF"))
_AsTyped.add_implicit_resolver("tag:yaml.org,2002:null", re.compile(r"^(~|null|)$"), ["~", "n", ""])


def _read(path: Path):
    if not path.exists():
        raise ConfigError(f"{path} is missing. Run `{COMMAND} init` first.")
    raw = path.read_bytes()
    try:
        return yaml.load(raw, _AsTyped)
    except yaml.MarkedYAMLError as err:
        lines = raw.decode("utf-8", "replace").splitlines()
        mark = err.problem_mark or err.context_mark
        number = min(mark.line, len(lines) - 1) if mark else 0
        text = lines[number] if lines else ""
        if "\t" in text[:len(text) - len(text.lstrip())]:
            why = "the line starts with a tab. Use spaces instead."
        elif "escape" in (err.problem or ""):
            why = r"a \ inside double quotes means something special. Use single quotes, or write the path with /."
        else:
            why = ("I can't make sense of it. Check this line and the one above: is there a space after each colon, "
                   "do the lines start in the same column, and is a value with : or # in it inside quotes?")
        raise ConfigError(f"{path}, line {number + 1}: {why}\n    {text.strip()[:100]}") from err
    except (yaml.YAMLError, UnicodeError) as err:
        raise ConfigError(f"{path} is not plain UTF-8 text. Open it in a text editor and save it as UTF-8.") from err


def load() -> Config:
    root = home()
    profile, answers, settings = (_read(root / name) for name in FILES)
    defaults = yaml.safe_load((TEMPLATES / "settings.yaml").read_text(encoding="utf-8"))
    wrong: list[str] = []
    for name, data in zip(FILES, (profile, answers, settings), strict=True):
        _typing(name, data, wrong)
    cfg = Config(root, _profile(profile, wrong), _answers(answers, wrong), _settings(settings, defaults, wrong))
    if wrong:
        raise ConfigError(listed(wrong))
    return cfg


def _typing(where: str, data, wrong: list[str]) -> None:
    """Characters that would end up in an answer by accident, anywhere in the file."""
    if isinstance(data, dict):
        for key, value in data.items():
            _typing(f"{where}: {key}", value, wrong)
    elif isinstance(data, list):
        for value in data:
            _typing(where, value, wrong)
    elif isinstance(data, str) and STRAY.search(data):
        wrong.append(f"{where} has a character you can't see, perhaps from an arrow key. Type it again: {data!r}")
    # Word processors turn "quotes" into curly ones, which YAML would keep as part of the answer.
    elif isinstance(data, str) and len(data) > 1 and data[0] in "“”‘’" and data[-1] in "“”‘’":
        wrong.append(f"{where} uses curly quotes: {data}. Replace them with straight ones.")


def _yes_no(value):
    """True, False, None when blank, or the value itself when it is none of these."""
    if isinstance(value, str):
        return {"yes": True, "true": True, "no": False, "false": False, "": None}.get(value.strip().lower(), value)
    return value


def _list(value) -> list:
    """Always a list, without the blanks that a lone `-` leaves."""
    return [v for v in (value if isinstance(value, list) else [value]) if v not in (None, "")]


def _nested(where: str, values: list, wrong: list[str]) -> bool:
    """`- Other: a friend` looks like text, but YAML reads an entry named "Other"."""
    if any(isinstance(v, dict) for v in values):
        wrong.append(f"{where} has a colon in it. Put the whole line after the dash in quotes.")
    elif any(isinstance(v, list) for v in values):
        wrong.append(f"{where} has a list inside a list. Use one `- ` or one pair of [ ].")
    else:
        return False
    return True


def _bad_pattern(pattern) -> str | None:
    if not isinstance(pattern, str):
        return "is not text. Put it in quotes."
    try:
        re.compile(pattern)
    except re.error as err:
        return f"is not a valid search pattern ({err}): {pattern}"
    return None


def _profile(data, wrong: list[str]) -> dict:
    if data is not None and not isinstance(data, dict):
        wrong.append("profile.yaml: expected lines like `first_name: Sam` under `identity:`")
        return {}
    data = data or {}
    for name in ("identity", "work", "education", "availability", "self_id"):
        section = data.get(name) or {}
        if not isinstance(section, dict):
            wrong.append(f"profile.yaml: `{name}:` must be on its own line, with its entries indented below it")
            section = {}
        data[name] = section
        for key, value in section.items():
            if key in YES_NO.get(name, ()):
                section[key] = value = _yes_no(value)
                if value not in (True, False, None):
                    wrong.append(f"profile.yaml: {name}.{key} must be true or false, not {value!r}")
            elif isinstance(value, dict):
                wrong.append(f"profile.yaml: {name}.{key} has entries under it that don't belong there. Check the spaces "
                             "at the start of the lines.")
            elif name == "identity" and isinstance(value, bool):
                wrong.append(f"profile.yaml: identity.{key} was read as yes or no. Put it in quotes.")
            elif name == "identity" and isinstance(value, list):
                wrong.append(f"profile.yaml: identity.{key} must be a single value, not a list")
            elif isinstance(value, list):
                section[key] = _list(value)
                _nested(f"profile.yaml: {name}.{key}", section[key], wrong)
    for name in ("past_employers", "how_heard"):
        data[name] = _list(data.get(name))
        if not _nested(f"profile.yaml: {name}", data[name], wrong) and any(isinstance(v, bool) for v in data[name]):
            wrong.append(f"profile.yaml: an entry under {name} was read as yes or no. Put it in quotes.")
    resumes = []
    for entry in _list(data.get("resumes")):
        entry = {"path": entry} if isinstance(entry, str) else entry
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            wrong.append("profile.yaml: every entry under `resumes` needs a line like `- path: resume.pdf`")
        elif entry.get("match") is not None and (bad := _bad_pattern(entry["match"])):
            wrong.append(f"profile.yaml: the `match` for {entry['path']} {bad}")
        else:
            resumes.append(entry)
    data["resumes"] = resumes
    return data


def _answers(data, wrong: list[str]) -> list[dict]:
    out = []
    for number, entry in enumerate(_list(data), 1):
        where = f"answers.yaml, entry {number}:"
        if isinstance(entry, dict) and isinstance(entry.get("answer"), list):
            entry["answer"] = _list(entry["answer"])
        if not isinstance(entry, dict) or not entry.get("match") or entry.get("answer") in (None, "", []):
            wrong.append(f"{where} needs both `match:` and `answer:`")
        elif bad := _bad_pattern(entry["match"]):
            wrong.append(f"{where} `match` {bad}")
        elif isinstance(entry["answer"], dict):
            wrong.append(f"{where} `answer` has a colon in it. Put the whole answer in quotes.")
        elif _nested(f"{where} `answer`", _list(entry["answer"]), wrong):
            pass
        elif not isinstance(entry.get("company") or "", str):
            wrong.append(f"{where} `company` must be one name")
        else:
            out.append(entry)
    return out


def _settings(data, defaults: dict, wrong: list[str]) -> dict:
    """Check each setting against the kind of value the template has for it."""
    if data is not None and not isinstance(data, dict):
        wrong.append("settings.yaml: expected lines like `term: Summer 2027`")
        data = {}
    out = {**defaults, **(data or {})}
    for key, usual in defaults.items():
        value = out[key]
        if key == "watch":
            out[key] = _watch(value, wrong)
        elif isinstance(usual, bool):
            out[key] = value = usual if value is None else _yes_no(value)
            if not isinstance(value, bool):
                wrong.append(f"settings.yaml: {key} must be true or false, not {value!r}")
        elif isinstance(usual, (int, float)):
            out[key] = _number(key, usual if value is None else value, wrong)
        elif isinstance(usual, list):
            out[key] = _list(value)
            if any(not isinstance(v, str) for v in out[key]):
                wrong.append(f"settings.yaml: {key} must be a plain list, one `- name` per line")
        elif not isinstance(value or "", str):
            wrong.append(f"settings.yaml: {key} must be text. Put it in quotes.")
        else:
            out[key] = value or ""
            if key.startswith("title_") and (bad := _bad_pattern(out[key])):
                wrong.append(f"settings.yaml: {key} {bad}")
            if not value and key in ("term", "degree", "feed_url"):
                wrong.append(f"settings.yaml: {key} is empty")
    for url in out["already_applied"]:
        try:
            links.parse(str(url))
        except ValueError as err:
            wrong.append(f"settings.yaml, already_applied: {err}")
    out["browser_path"] = os.path.expanduser(str(out["browser_path"]))
    out["browser_channel"] = str(out["browser_channel"]).strip().lower()
    out["categories"] = [_feed_word("categories", c) for c in out["categories"]]
    out["degree"] = _feed_word("degree", out["degree"])
    if m := TERM.fullmatch(str(out["term"]).strip()):  # "autumn 2027" is "Fall 2027" in the feed
        out["term"] = f"{m[1].title().replace('Autumn', 'Fall')} {m[2]}"
    return out


def _feed_word(key: str, typed) -> str:
    """The feed's spelling of what you typed: "bachelors" is "Bachelor's"."""
    plain = lambda text: re.sub(r"[^a-z]|s$", "", str(text).lower())
    return next((usual for usual in FEED[key] if plain(usual) == plain(typed)), typed)


def _number(key: str, value, wrong: list[str]):
    try:
        number = float(value)
        number = int(number) if number.is_integer() else number
    except (TypeError, ValueError, OverflowError):
        number = None
    if number is None or isinstance(value, bool) or not 0 <= number < 1e6:
        wrong.append(f"settings.yaml: {key} must be a number, not {value!r}")
    elif key == "port" and not (isinstance(number, int) and 1024 <= number <= 65535):
        wrong.append("settings.yaml: port must be a whole number from 1024 to 65535")
    elif key in ("feed_minutes", "watch_minutes", "feed_boards_minutes") and number < 5:
        wrong.append(f"settings.yaml: {key} must be 5 or more, so we don't overload the sites")
    return number


def _watch(value, wrong: list[str]) -> dict:
    if not isinstance(value or {}, dict):
        wrong.append("settings.yaml: `watch:` needs company names under greenhouse, ashby or lever")
        return {}
    out = {}
    for ats, boards in (value or {}).items():
        out[ats] = [str(b) for b in _list(boards)]
        if ats not in BOARDS:
            wrong.append(f"settings.yaml: watch can only check {', '.join(BOARDS)}, not {ats}")
        for board in out[ats]:
            elsewhere = "://" in board and BOARDS.get(ats, "") not in board.lower()
            if elsewhere or not re.fullmatch(r"(eu/)?[\w. %-]+", links.board_name(ats, board)):
                wrong.append(f"settings.yaml: watch, {ats}: use the company's name from its link, or the link, not {board!r}")
    return out


# -- what is missing ------------------------------------------------------------
def problems(cfg: Config) -> list[str]:
    """What would stop applications from going out, in plain words."""
    out = []
    identity, work = cfg.profile.get("identity") or {}, cfg.profile.get("work") or {}
    for key in ("first_name", "last_name", "email", "phone"):
        if not identity.get(key):
            out.append(f"profile.yaml: identity.{key} is empty")
    if (email := identity.get("email")) and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        out.append(f"profile.yaml: identity.email does not look like an email address: {email}")
    if (phone := identity.get("phone")) and len(re.sub(r"\D", "", phone)) < 7:
        out.append(f"profile.yaml: identity.phone does not look like a phone number: {phone}")
    if work.get("us_citizen") and (work.get("needs_sponsorship") or work.get("us_authorized") is False):
        out.append("profile.yaml: `work` says you are a U.S. citizen who can't work in the U.S. without help. "
                   "One of those answers is wrong.")
    resumes = cfg.profile.get("resumes") or []
    if not resumes:
        out.append("profile.yaml: no résumé listed under `resumes`")
    elif all(r.get("match") for r in resumes):
        out.append("profile.yaml: add a résumé without `match` as the default")
    for path in map(cfg.resume_path, resumes):
        if not path.is_file():
            near = sorted(p.name for p in path.parent.glob("*") if p.suffix.lower() in RESUME_TYPES and p.is_file())
            out.append(f"résumé not found: {path}" + (f" (that folder has {', '.join(near[:3])})" if near else ""))
        elif path.suffix.lower() not in RESUME_TYPES:
            out.append(f"application sites don't take {path.suffix or 'this kind of'} files: {path}. Save it as a PDF.")
        elif not path.stat().st_size:
            out.append(f"résumé is an empty file: {path}")
    if (browser := cfg.settings["browser_path"]) and not Path(browser).is_file():
        out.append(f"settings.yaml: browser_path not found: {browser}")
    return out


def notes(cfg: Config) -> list[str]:
    """Things that work but may surprise you."""
    template = yaml.safe_load((TEMPLATES / "profile.yaml").read_text(encoding="utf-8"))
    known = yaml.safe_load((TEMPLATES / "settings.yaml").read_text(encoding="utf-8"))
    out = [*_unknown("profile.yaml: ", cfg.profile, template), *_unknown("settings.yaml: ", cfg.settings, known)]
    for name, section in template.items():
        if isinstance(section, dict):
            out += _unknown(f"profile.yaml: {name}.", cfg.profile.get(name) or {}, section)
    for key, usual in FEED.items():
        for value in _list(cfg.settings[key]):
            if value not in usual:
                out.append(f"settings.yaml: the job feed has no {key} {value!r}. It uses {', '.join(usual)}")
    if not cfg.settings["categories"]:
        out.append(f"settings.yaml: categories is empty, so no job in the feed fits. It uses {', '.join(FEED['categories'])}")
    if not TERM.fullmatch(cfg.settings["term"]):
        out.append(f"settings.yaml: the job feed has no term {cfg.settings['term']!r}. Write it like Summer 2027")
    out += _slips(cfg)
    work, follows = cfg.profile.get("work") or {}, ()
    if work.get("us_citizen") or work.get("permanent_resident"):
        follows = YES_NO["work"][:-1]  # all but your age
    elif work.get("needs_sponsorship") is False:
        follows = ("needs_sponsorship_now",)
    blank = [f"{name}.{key}" for name in ("work", "education") for key in template[name]
             if (cfg.profile.get(name) or {}).get(key) in (None, "", []) and key not in follows]
    if blank:
        out.append(f"You left these blank, so you will be asked each time: {', '.join(blank)}")
    return out


def _slips(cfg: Config) -> list[str]:
    """Values that were probably typed wrong. Only a hint, because schools and countries differ."""
    out = []
    here = {name: cfg.profile.get(name) or {} for name in ("identity", "education", "availability")}
    in_us = str(here["identity"].get("country") or "").lower() in ("united states", "usa", "us", "united states of america")
    for name, key, right, what in (
        ("identity", "state_code", r"[A-Za-z]{2}" if in_us else ".*", "two letters, like CA"),
        ("identity", "state", r".{3,}" if in_us else ".*", "the full name, like California"),
        ("identity", "zip", r"\d{5}(-\d{4})?" if in_us else ".*", "five digits, like 94704"),
        ("education", "gpa", r"\d{1,2}(\.\d+)?", "a number, like 3.7"),
        ("education", "gpa_scale", r"\d{1,3}(\.\d+)?", "a number, like 4.0"),
        ("education", "graduation_year", r"20\d\d", "four digits, like 2028"),
        ("availability", "start_date", r"20\d\d-\d\d-\d\d", "a date like 2027-05-24"),
        ("availability", "end_date", r"20\d\d-\d\d-\d\d", "a date like 2027-08-20"),
    ):
        value = here[name].get(key)
        if value not in (None, "", []) and not re.fullmatch(right, str(value).strip()):
            out.append(f"profile.yaml: {name}.{key} is {str(value)!r}. It should be {what}")
    graduation = _list(here["education"].get("graduation"))
    if graduation and not any(re.search(r"[A-Za-z]{3}.*20\d\d|\d.*/.*20\d\d", str(g)) for g in graduation):
        out.append(f"profile.yaml: education.graduation is {str(graduation[0])!r}. It should have a month and a year, like May 2028")
    try:
        lines = (cfg.home / "profile.yaml").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        lines = []
    for line in lines:
        if m := re.match(r"\s+(\w+):\s*([^\s\"'\[{#][^\"#]*?) #\w", line):
            out.append(f"profile.yaml: {m[1]} was read as {m[2]!r}, because # starts a comment. Put the whole value in quotes")
    return out


def _unknown(where: str, given: dict, known: dict) -> list[str]:
    out = []
    for key in given:
        if key not in known:
            close = difflib.get_close_matches(str(key), known, 1)
            out.append(f"{where}{key} is not something I know, so it is ignored."
                       + (f" Did you mean {close[0]}?" if close else ""))
    return out
