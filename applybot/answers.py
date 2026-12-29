"""Decide the answer to each question on a form, or decide that only you can.

Rule of the module: when a question is not clearly one we know, return nothing.
A blank gets shown to you. A wrong guess goes out under your name.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date

NON_US = re.compile(
    r"\b(uk|united kingdom|(?<!new )england|scotland|wales|britain|british|canad\w*|eu|europe\w*|emea|apac|latam|asia\w*|africa\w*|"
    r"(south|latin|central) america\w*|german\w*|france|french|ireland|irish|india|indian|singapore\w*|austral\w*|"
    r"japan\w*|china|chinese|hong kong|israel\w*|netherlands|dutch|belgi\w+|switzerland|swiss|austria\w*|poland|polish|"
    r"spain|spanish|portug\w+|italy|italian|greece|greek|(?<!new )mexic\w*|brazil\w*|argentin\w+|chile\w*|colombia\w*|"
    r"peru\w*|costa rica\w*|korea\w*|taiwan\w*|vietnam\w*|thailand|malaysia\w*|indonesia\w*|philippin\w+|pakistan\w*|"
    r"bangladesh\w*|sri lanka\w*|sweden|swedish|denmark|danish|norway|norwegian|finland|finnish|iceland|estonia\w*|"
    r"latvia\w*|lithuania\w*|luxembourg|czech\w*|slovakia\w*|hungar\w+|romania\w*|bulgaria\w*|serbia\w*|croatia\w*|"
    r"ukrain\w+|russia\w*|turkey|turkish|egypt\w*|nigeria\w*|kenya\w*|saudi arabia|uae|emirates|qatar|new zealand|"
    r"cuban?|iran\w*|iraq\w*|syria\w*|sudan\w*|belarus\w*|venezuela\w*|crimea|lebanon|lebanese|jordanian?|"
    r"nepal\w*|ghana\w*)\b", re.I)
# Only used on locations, after US states have been ruled out ("Dublin, OH" is in the US).
NON_US_CITY = re.compile(
    r"\b(london|toronto|vancouver|montreal|ottawa|waterloo|calgary|dublin|paris|berlin|munich|amsterdam|zurich|zug|geneva|"
    r"madrid|barcelona|warsaw|krakow|stockholm|copenhagen|lisbon|milan|prague|budapest|bucharest|tokyo|seoul|beijing|"
    r"shanghai|shenzhen|taipei|sydney|melbourne|bangalore|bengaluru|hyderabad|mumbai|delhi|pune|chennai|gurgaon|gurugram|"
    r"noida|tel aviv|haifa|dubai|sao paulo|bogota)\b", re.I)
US_STATES = ("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC "
             "ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY").split()
# No "Georgia": it is also a country.
US_PLACE = re.compile(
    r"\b(alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|hawaii|idaho|illinois|indiana|"
    r"iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|"
    r"nevada|new hampshire|new jersey|new mexico|new york|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|"
    r"rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|virginia|washington|wisconsin|wyoming|"
    r"nyc|chicago|boston|seattle|los angeles|san francisco|san jose, ca|atlanta|denver|philadelphia)\b", re.I)
US_NAMES = ["United States", "United States of America", "United States (USA)", "USA", "US", "United States of America (USA)"]
NAMES_US = re.compile(r"(?<!with )(?<!for )(?<!join )(?<!about )(?<!contact )\bU\.? ?S\.?(A\.?)?(?!\w)|(?i:united states|\b(in|the) u\.?s\b)")

# Agreeing, certifying and signing are never ours to do, however the box is drawn.
STATEMENT = re.compile(
    r"\b(i|you|(?<!select )and|to)( also| hereby| further| must)* (certify|attest|acknowledge|agree|consent|confirm|authorize|"
    r"understand|declare|affirm|accept|have read|am aware)\b|\b(by|before) (typing|signing|submitting|checking|clicking|selecting)\b|"
    r"\bsignature\b|\backnowledge?ment\b|\bplease acknowledge\b|\bgranted solely\b", re.I)
# "If yes, ..." and "Other: ..." depend on an answer elsewhere on the form.
FOLLOW_UP = re.compile(
    r"^(if (yes|no|not|so|other|applicable|selected|under|the answer|your answer|[\"“']|you (are under|selected|select|answered|"
    r"chose|checked|said|responded|marked|indicated))\b|if [\"“]|other\b(?! than)|.*\bin more detail|"
    r".*\bif (you |the |an )?[\"“']?(different|other[\"”']? (is|was) selected))", re.I)
DECLINE = re.compile(r"^(i )?(decline|prefer not|choose not|do not (wish|want|care)|don'?t (wish|want|care)|would rather not)"
                     r"( to)?( (answer|say|disclose|state|specify|respond|provide|share|self identify|identify))?\b")
SKIP = re.compile(r"^(n/?a|not applicable|none|other|unknown|unsure|not sure|i('m| am) not sure|maybe.*|i don'?t know|"
                  r"other please (explain|specify)|my status .* is unknown)$")
YES_NO = re.compile(r"\b(are|is|do|does|did|will|would|have|has|can|could|were) (you|your|there)\b")
PRESENT = re.compile(r"\b(are|do|will|would|can) (you|there)\b|\bdoes your work authori[sz]ation require")  # "have you ever" and "did you" ask about the past
OPEN_QUESTION = re.compile(r"^(please )?(which|what|when|where|why|how|describe|explain|list|specify|select|provide|is there)\b")

LEVELS = {
    "mba": r"\bmba\b|master of business",
    "phd": r"\bphd\b|doctor of philosophy|\bdoctora\w+",
    "bachelor": r"bachelor|undergrad|\b(ba|bs|bsc|beng|bse)\b",
    "master": r"\bmaster|\b(ms|ma|msc|meng|mse)\b",
    "associate": r"\bassociate",
    "high school": r"high school|\bged\b|secondary",
    "professional": r"\b(jd|md)\b|juris|professional degree",
}
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
MONTH_NAMES = ("January February March April May June July August September October November December").split()
# (surely, surely, perhaps, perhaps): May is certainly spring, but may be listed under summer too.
SEASONS = {"spring": (3, 5, 1, 6), "summer": (6, 8, 5, 9), "fall": (9, 12, 8, 12), "autumn": (9, 12, 8, 12),
           "winter": (99, 0, 1, 15)}
FAR = 10 ** 6


@dataclass
class Field:
    """One question as it appears on the page."""
    label: str
    kind: str                      # text textarea date select combobox radio checkboxes checkbox buttons file
    required: bool = False
    options: list[str] = field(default_factory=list)
    n: int = 0                     # which occurrence, when a label repeats
    selector: str = ""             # only valid while the page is open

    @property
    def key(self) -> str:
        return f"{norm(self.label)}#{self.n}"


@dataclass
class Answer:
    key: str
    label: str
    kind: str
    required: bool
    options: list[str]
    value: str | list[str] | None  # None means nobody has answered it
    source: str                    # profile | answers.yaml | saved | you | blank

    def dump(self) -> dict:
        return asdict(self)


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s+#./'-]", " ", text.lower().replace("’", "'"))).strip(" .-'")


def plain(text: str) -> str:
    """Like norm, but also blind to spelling marks: "Ph.D." is "PhD", "Bachelor’s" is "Bachelors".
    Signs that change the meaning of a number stay: "< 3.0" is not "3.0"."""
    text = re.sub(r"[’']", "", text.lower()).replace("&", " and ")
    text = re.sub(r"(?<=[a-z])\.|\.(?=[a-z])", "", text)
    text = re.sub(r"[^\w\s+#./<>≤≥%]", " ", text)
    return re.sub(r"\s+", " ", text).strip(" .")


# -- places -------------------------------------------------------------------
def _is_us_place(place: str) -> bool | None:
    if re.search(r"\b(united states|usa|u\.s\.a?\.?|us)\b", place, re.I) or re.search(r"\b(SF|LA)\b", place):
        return True
    foreign = NON_US.search(place) or NON_US_CITY.search(place)
    if code := re.search(rf",\s*({'|'.join(US_STATES)})\b", place):
        # "Bengaluru, IN", "Tel Aviv, IL" and "Toronto, CA" use country codes that are also states.
        return None if foreign and code[1] in ("CA", "CO", "DE", "IL", "IN") else True
    if US_PLACE.search(place):
        return None if foreign else True  # "China Lake, California", "Vancouver, Washington"
    return False if foreign else None


def is_us(location: str) -> bool | None:
    """True or False when the location says so, None when it does not, or when it says both."""
    found = {_is_us_place(p) for p in re.split(r"[;|/\n]|\bor\b|\band\b", location or "") if p.strip()}
    return None if {True, False} <= found else True if True in found else False if False in found else None


# -- choices ------------------------------------------------------------------
def choose(options: list[str], value, question: str = "") -> str | None:
    """The one option that means `value`, or None when that is not certain."""
    wanted = value if isinstance(value, list) else [value]
    for want in wanted:
        if isinstance(want, bool):
            word = "yes" if want else "no"
            # "Yes" beside "Yes, with sponsorship" is no longer a plain yes, so any second one means ask.
            hits = [o for o in options if re.match(rf"{word}\b", plain(o))]
            if len(hits) == 1 and not _only_repeats(hits[0], question):
                return None
        else:
            hits = [o for o in options if plain(o) == plain(str(want))]
        if len(hits) == 1:
            return hits[0]
    if any(isinstance(w, str) and DECLINE.search(plain(w)) for w in wanted):
        hits = [o for o in options if DECLINE.search(plain(o))]
        return hits[0] if len(hits) == 1 else None
    return None


def _only_repeats(option: str, question: str) -> bool:
    """True when the words after "Yes" or "No" only repeat the question, so they claim nothing new."""
    stem = lambda text: {w[:5] for w in re.findall(r"[a-z]{4,}", plain(text))}
    extra = stem(re.sub(r"^\W*(yes|no)\b", "", option, flags=re.I))
    return extra <= stem(question) | {"have", "will", "that", "this", "never", "been", "previ", "curre"} \
        and not re.search(r"\b(but|however|only|except|if|unless)\b", option, re.I)


def levels(text: str) -> set[str]:
    """Which degree levels a text mentions."""
    text = plain(text)
    found = {name for name, pattern in LEVELS.items() if re.search(pattern, text)}
    return found - {"master"} if "mba" in found else found


def _month(text: str) -> int | None:
    found = re.match(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*$|(\d{1,2})$", str(text or "").strip().lower())
    if not found:
        return None
    number = MONTHS.index(found[1]) + 1 if found[1] else int(found[2])
    return number if 1 <= number <= 12 else None


def span(text: str) -> tuple[int, int, int, int] | None:
    """Read "May/June 2028", "Aug 2027 - Dec 2027", "2031 or later" as months counted from year 0.
    Returns the months it surely covers and the months it perhaps covers. None when any word is left over."""
    t = " " + re.sub(r"\b(0?[1-9]|1[0-2])/(20\d\d)\b", lambda m: f"{MONTHS[int(m[1]) - 1]} {m[2]}", text.lower()) + " "
    ends = None
    for name, pattern in (("until", r"\b(or|and) (before|earlier)\b|& (before|earlier)"),
                          ("from", r"\b(or|and) (later|after|beyond)\b|& (later|beyond)|\bonwards?\b|\+"),
                          ("before", r"\b(anything |any time )?(before|prior to|earlier than)\b"),
                          ("after", r"\b(after|later than)\b")):
        if re.search(pattern, t):
            if ends:
                return None
            ends, t = name, re.sub(pattern, " ", t)
    parts = [p for p in re.split(r"[-–—]|\bto\b|\bthrough\b|\bbetween\b|\band\b", t) if p.strip(" ,()")]
    if not 1 <= len(parts) <= 2:
        return None
    read, year = [], None
    for part in reversed(parts):  # in "Sept - Dec 2027" the year comes last
        found = re.findall(r"\b20\d\d\b", part)
        if len(found) > 1 or not (found or year):
            return None
        year = int(found[0]) if found else year
        pieces, rest = [], re.sub(r"\b20\d\d\b", " ", part)
        for word in re.findall(r"[a-z]+|\d+", rest):
            if word in SEASONS:
                pieces.append(SEASONS[word])
            elif not word.isdigit() and re.fullmatch("|".join(MONTHS + [m.lower() for m in MONTH_NAMES] + ["sept"]), word):
                pieces.append((_month(word),) * 4)
            else:
                return None
        pieces = pieces or [(1, 12, 1, 12)]
        read.insert(0, [year * 12 + pick(p[i] for p in pieces) for i, pick in enumerate((min, max, min, max))])
    a, b = read[0], read[-1]
    lo, hi, maybe_lo, maybe_hi = a[0], b[1], a[2], b[3]
    return {None: (lo, hi, maybe_lo, maybe_hi), "until": (-FAR, hi, -FAR, maybe_hi), "from": (lo, FAR, maybe_lo, FAR),
            "before": (-FAR, maybe_lo - 1, -FAR, lo - 1), "after": (maybe_hi + 1, FAR, hi + 1, FAR)}[ends]


def in_span(options: list[str], when: int | None) -> str | None:
    """The one option that surely contains the month, when no other option might."""
    if when is None:
        return None
    if not re.search(r"20\d\d", " ".join(options)):  # months without years
        options, when = {o: f"{o} 2000" for o in options}, 2000 * 12 + (when - 1) % 12 + 1
    else:
        options = {o: o for o in options}
    spans = {o: s for o, text in options.items() if (s := span(text))}
    perhaps = [o for o, s in spans.items() if s[2] <= when <= s[3]]
    return perhaps[0] if len(perhaps) == 1 and spans[perhaps[0]][0] <= when <= spans[perhaps[0]][1] else None


def grade_range(text: str, scale: float) -> tuple[float, float] | None:
    """Read "3.5 - 3.9", "Below 3.2", "3.0 or higher". None when it is anything else."""
    t = re.sub(rf"\s*(/|out of)\s*{scale:g}(\.0+)?\b", "", text.lower())
    numbers = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", t)]
    words = " ".join(re.findall(r"[a-z]+|[<>≤≥+=]", t))
    tiny = 1e-6
    if len(numbers) == 2 and words in ("", "to", "between and"):
        return min(numbers), max(numbers)
    if len(numbers) != 1:
        return None
    n = numbers[0]
    return {"": (n, n), "<": (-1, n - tiny), "below": (-1, n - tiny), "under": (-1, n - tiny), "less than": (-1, n - tiny),
            "≤": (-1, n), "or below": (-1, n), "or under": (-1, n), "or lower": (-1, n), "or less": (-1, n), "and below": (-1, n),
            ">": (n + tiny, FAR), "above": (n + tiny, FAR), "over": (n + tiny, FAR), "greater than": (n + tiny, FAR),
            "≥": (n, FAR), "+": (n, FAR), "or above": (n, FAR), "or higher": (n, FAR), "or greater": (n, FAR),
            "and above": (n, FAR), "at least": (n, FAR)}.get(words)


def main_question(label: str) -> str | None:
    """The one question inside a label that may also explain things. None when it asks two."""
    text = re.sub(r"\b([Uu])\. ?([Ss])\.?([Aa]\.)?(?=\W|$)", r"\1\2", label)
    text = re.sub(r"\b(e\.g|i\.e|etc|Inc|vs|No)\.", lambda m: m[1].replace(".", ""), text)
    text = re.sub(r"[\"“”]|\?(?=[^\s?)]*[\"”])", "", text)
    sentences = [s for s in re.split(r"(?<=[.:!?])\)?\s+(?=[A-Z(])", text.strip()) if s.strip()]
    asked = [s for s in sentences if "?" in s]
    if len(asked) > 1 or (asked and asked[0].count("?") > 1):
        return None
    if asked:
        return norm(asked[0])
    return norm(text) if len(sentences) == 1 else None


def yes_no(value) -> bool | None:
    """Accept true/false, and "yes"/"no" typed in quotes. Anything else is not an answer."""
    if isinstance(value, bool):
        return value
    return {"yes": True, "true": True, "no": False, "false": False}.get(str(value).strip().lower())


def as_list(value) -> list:
    return value if isinstance(value, list) else [value] if value not in (None, "") else []


class Resolver:
    def __init__(self, profile: dict, custom: list[dict], saved: dict[str, str | list[str]],
                 company: str, location: str = ""):
        self.p = {name: profile.get(name) or {} for name in
                  ("identity", "work", "education", "availability", "self_id")}
        self.past = as_list(profile.get("past_employers"))
        self.how_heard = as_list(profile.get("how_heard"))
        self.custom, self.saved, self.company, self.location = custom, saved, company, location

    # -- public ---------------------------------------------------------------
    def answer(self, f: Field) -> Answer:
        def made(value, source):
            return Answer(f.key, f.label, f.kind, f.required, f.options, value, source if value is not None else "blank")

        if f.kind == "file":
            # Files are named here and attached only after you approve.
            name = norm(f.label).replace("é", "e")
            is_resume = re.search(r"\b(resume|cv|curriculum vitae)\b", name) \
                and not re.search(r"cover letter|transcript|portfolio|sample", name)
            return made("résumé" if is_resume else None, "profile")

        # Your own words win over the built-in rules. Company-specific beats general.
        # When they do not fit what is offered, you are asked. The rules never overrule you.
        name = norm(f.label) + (f"#{f.n}" if f.n else "")  # a second "Please explain" is another question
        # A lone tick box, or a list with one choice, is a consent or a statement. That is never ours to give,
        # and agreeing with one company is not agreeing with the next.
        consent = f.kind == "checkbox" or len(f.options) == 1 or STATEMENT.search(f.label) is not None
        for scope in (f"{self.company.lower()}|{name}", f"*|{name}"):
            if scope in self.saved and not (consent and scope.startswith("*")):
                return made(self._reuse(f, self.saved[scope]), "saved")
        for entry in self.custom:
            if entry.get("company") and entry["company"].lower() != self.company.lower():
                continue
            if re.search(entry["match"], f.label, re.I):
                raw = entry["answer"]
                raw = raw.replace("{company}", self.company) if isinstance(raw, str) else raw
                return made(self._fit(f, raw, every=True), "answers.yaml")
        if consent or FOLLOW_UP.search(f.label.strip()):
            return made(None, "blank")
        return made(self._fit(f, self._known(f)), "profile")

    # -- shaping --------------------------------------------------------------
    def _reuse(self, f: Field, saved):
        """Something you saved earlier. "Do you need sponsorship?" saved for a London job is not true in New York."""
        if self._is_eligibility(norm(f.label)) and not NAMES_US.search(f.label) and not NON_US.search(f.label):
            if is_us(self.location) is not True:
                return None
            ours = self._fit(f, self._eligibility(f))
            if ours is not None and ours != self._fit(f, saved, every=True):
                return None
        return self._fit(f, saved, every=True)

    def _fit(self, f: Field, raw, every: bool = False):
        """Turn a raw answer into something this control accepts, else None.
        A list is several spellings of one answer, or with `every`, several boxes to tick."""
        if raw is None or raw == "" or raw == []:
            return None
        if f.kind == "checkbox":
            return "yes" if raw is True or norm(str(raw)) in ("yes", "true") else None
        if f.kind == "checkboxes":
            hits = [choose(f.options, one, f.label) for one in raw] if every and isinstance(raw, list) \
                else [choose(f.options, raw, f.label)]
            return hits if all(hits) else None
        if f.kind in ("select", "radio", "buttons") or (f.kind == "combobox" and f.options):
            return choose(f.options, raw, f.label)
        first = raw[0] if isinstance(raw, list) else raw
        if isinstance(first, bool):
            return "Yes" if first else "No"
        if f.kind == "date" and not re.fullmatch(r"\d{4}-\d\d-\d\d", str(first)):
            return None
        return str(first)

    # -- built-in knowledge ---------------------------------------------------
    def _known(self, f: Field):
        q = norm(f.label)
        if self._is_eligibility(q):
            return self._eligibility(f)
        for rule in (self._age, self._self_id):
            matched, value = rule(q, f)
            if matched:
                return value
        # Anything asking about someone else is not about you.
        if re.search(r"relative|family(?! name)|friend|\breferr|emergency|manager|supervisor|\breferences?\b|spouse|parent|recruiter", q) \
                and not re.search(r"^how did you|^where did you", q):
            return None
        # The second "School" or "Email" on a form belongs to another entry or another person.
        rules = [self._education, self._logistics] if f.n else [self._identity, self._education, self._logistics]
        if f.n and re.search(r"^(school|degree|major|discipline|gpa|(start|end) date)\b", q):
            return None
        for rule in rules:
            if (value := rule(q, f)) is not None:
                return value
        return None

    def _age(self, q: str, f: Field):
        if not re.search(r"\b(18|eighteen)\+? (years|or (older|over|above))|(at least|age of|over|turned) (18|eighteen)\b|\b18\+", q) \
                or re.search(r"experience|month|hours", q):
            return False, None
        over = yes_no(self.p["work"].get("over_18"))
        if re.search(r"\b(under|younger|if|not|between|when|only)\b", q) or not (ask := main_question(f.label)) \
                or not re.search(r"\b(are|will) you\b", ask):
            return True, None
        # Someone who is 17 today may be 18 by the start date, or may have a work permit.
        if over is False and re.search(r"\bwill\b|\bby\b|start|20\d\d|permit|18 .*\bor (?!older|over|above)", ask):
            return True, None
        return True, over

    def _self_id(self, q: str, f: Field):
        mine, short = self.p["self_id"], len(q.split()) <= 16
        if not f.options:  # an open box needs a plain label: "Race", not "Race you have run"
            short = len(q.split()) <= (6 if "pronoun" in q else 3)
        if not short or re.search(r"\bnot\b|\btrans\w*|orientation|lgbt|assigned at birth|high school", q):
            return False, None
        if re.search(r"pronouns?\b", q):
            return True, mine.get("pronouns")
        if re.search(r"\bgender( identity)?\b", q):
            return True, None if re.search(r"\b(is|same|differ\w*|expression)\b.*\b(as|from|than)\b", q) else mine.get("gender")
        if re.search(r"hispanic|latin[oax]\b", q):
            return True, mine.get("hispanic")
        if re.search(r"\brace\b|\bracial\b|\bethnic(ity)?\b", q):
            return True, None if YES_NO.search(q) and not re.search(r"\b(what|which|how|describe\w*)\b", q) else mine.get("race")
        if re.search(r"veteran", q) and not re.search(r"spouse|family", q):
            value = mine.get("veteran")
            if yes_no(value) is not None and f.options:
                value = self._status(f, r"\b(am|im|have) not\b.*veteran|^no\b", yes_no(value))
            return True, value
        if re.search(r"disability", q):
            value = mine.get("disability")
            if yes_no(value) is not None and f.options:
                value = self._status(f, r"\b(do not|dont) have\b.*disability|^no\b", yes_no(value))
            return True, value
        return False, None

    @staticmethod
    def _status(f: Field, says_no: str, value: bool):
        """`veteran: false` and `disability: false` in the profile mean the one choice that says no."""
        hits = [o for o in f.options if re.search(says_no, plain(o)) and not re.search(r"\bbut\b", plain(o))]
        return None if value or len(hits) != 1 else hits[0]

    # -- who and where you are ------------------------------------------------
    def _countries(self) -> list[str]:
        country = str(self.p["identity"].get("country") or "")
        if plain(country) in map(plain, US_NAMES):
            return US_NAMES
        same = (["United Kingdom", "UK", "Great Britain"],)
        return next((names for names in same if country in names), as_list(country))

    def _identity(self, q: str, f: Field):
        who = {k: v for k, v in self.p["identity"].items() if v not in (None, "")}
        has = lambda pattern: re.search(pattern, q) is not None
        first, last, city = who.get("first_name"), who.get("last_name"), who.get("city")
        state = [x for x in (who.get("state"), who.get("state_code")) if x]
        full = " ".join(str(x) for x in (first, last) if x)
        in_us = self._countries() == US_NAMES
        what = r"^(please (provide|enter|list|confirm) |what is )?(your )?"

        if named := re.search(what + r"(full |complete )?legal name(?P<on_id> (as|on|with|including) .*)?$", q):
            return who.get("legal_name") or (None if named["on_id"] else full)
        lives = r"(currently |presently )?(reside|live|located|based|living|residing)"
        if len(q.split()) <= 16 and not has(r"permanent|citizen|nationality|authori|college|university|school|company|\bwill\b|"
                                            r"during|includ(?!e your)|\b(any|work|job|role)\b|following"):
            if has(rf"^(please )?(select|provide|which|what|in (which|what)|where)\b.*\bcountry\b.*{lives}") \
                    and not has(r"\bstate|city") or has(r"^(current )?country( of residence)?$"):
                return self._country(who)
            if has(rf"\b(state|state or province|state/province|state/region)\b.*{lives}") \
                    and not has(r"city|country|^where|\bstate of (?!residenc[ey])"):
                return state + [f"US {s}" for s in state] if in_us else None
            if has(rf"\bcity\b.*\bstate\b.*{lives}|{lives}.*\bcity\b.*\bstate\b") and not has(r"zip|country"):
                return f"{city}, {state[0]}" if city and state and (in_us or not has(r"\bin the u\.?s\b")) else None
        if has(r"^are you (currently )?(located|based|residing|living) in the (united states|u\.?s\.?a?)( of america)?$"):
            return in_us if self._countries() else None
        if len(q.split()) > 8:
            return None

        address = None
        if who.get("street") and city and state and who.get("zip"):
            address = f"{who['street']}, {city}, {state[-1]} {who['zip']}"
        location = ", ".join(str(x) for x in (city, state[0] if state else None) if x)
        for pattern, value in (
            (r"^(what is )?(your )?(legal )?first name( legal)?$|^given name$", first),
            (r"^(what is )?(your )?(legal )?last name( legal)?$|^(surname|family name)$", last),
            # Leaving preferred_name empty means you go by your first name.
            (what + r"preferred (first )?name$", who.get("preferred_name") or (first if f.required else None)),
            (r"^(your )?(full )?name$|^what is your (full )?name$", full),
            (r"^(your )?e-?mail( address)?$", who.get("email")),
            (r"^(your )?(phone|mobile|cell)( phone)?( number)?$", who.get("phone")),
            (r"^(please provide )?(an? |the )?(link to )?(your )?linked ?in( profile| account)?( url| link| page)?$", who.get("linkedin")),
            (r"^(your )?git ?hub( profile| account)?( url| link| page)?$", who.get("github")),
            (r"^(personal |your )?(website|portfolio|website/portfolio|portfolio/website)( url| link)?$", who.get("website")),
            (r"^street( address)?$|^address (line )?1$|^street address line 1$", who.get("street")),
            (what + r"((current |full |physical |mailing |current full )?address)$", address),
            (what + r"(current )?city(/town)?$", city),
            (what + r"(current )?(u\.s\. )?state(/province|/region|/province/region)?$", state),
            (what + r"(current )?(zip|postal|zip ?/ ?postal|postal ?/ ?zip)( ?code)?$", who.get("zip")),
            (what + r"(current )?location( city)?$|^where are you (currently )?(located|based|living)$|"
                    r"^where do you (currently )?(live|reside)( city state)?$",
             [location, f"{location}, United States", *self._countries()] if f.options else location),
        ):
            if has(pattern):
                return str(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else value or None
        return None

    def _country(self, who: dict):
        """Greenhouse's "Country" box is also the phone's dial code, so the two must agree."""
        names, phone = self._countries(), str(who.get("phone") or "").strip()
        if phone.startswith("+") and (names == US_NAMES) != phone.startswith("+1") and names != ["Canada"]:
            return None
        return names or None

    # -- studies --------------------------------------------------------------
    def _level(self) -> str | None:
        found = set().union(*(levels(str(d)) for d in as_list(self.p["education"].get("degree"))), set())
        return found.pop() if len(found) == 1 else None

    def _graduates(self) -> int | None:
        edu = self.p["education"]
        month, year = _month(edu.get("graduation_month")), str(edu.get("graduation_year") or "")
        if month and year.isdigit():
            return int(year) * 12 + month
        exact = {s[0] for text in as_list(edu.get("graduation")) if (s := span(str(text))) and s[0] == s[1]}
        return exact.pop() if len(exact) == 1 else None

    def _education(self, q: str, f: Field):
        edu, mine = self.p["education"], self._level()
        has = lambda pattern: re.search(pattern, q) is not None
        ask, short = main_question(f.label), len(q.split()) <= 6
        if has(r"high school|\bsat\b|\bact\b|transcript"):
            return None
        # "Undergraduate GPA" is not the GPA of a PhD student. "Postgraduate" is too vague to match.
        named = levels(re.sub(r"\bpost-?grad\w*", " ", q))
        if re.search(r"\b(?<!under)graduate (gpa|school|degree|program|student|studies)|gpa graduate", q):
            named |= {"master", "phd", "mba"}
        if ask and YES_NO.search(ask) and not OPEN_QUESTION.search(ask) and not re.search(r"\b(what|when|which)\b", ask):
            if "gpa" in ask or "grade point" in ask:
                return self._gpa_above(ask)
            return self._enrolled(ask, named, mine)

        degree_words = r"\bdegree\b|level of (education|study|schooling)|education level|academic level"
        if has(degree_words) and has(r"pursu|toward|in progress|\bcurrent|enrolled|^degree( type| level)?$") \
                and not has(r"\bdate|\byear|\bwhen\b|\bgpa\b|field|major|discipline|graduat|completion|school|required"):
            if not f.options:
                return edu.get("degree") if short or has(r"^what (degree|level)") else None
            if not mine:
                return edu.get("degree")
            hits = [o for o in f.options if levels(o) == {mine}
                    and not re.search(r"received|completed|obtained|earned|conferred|graduated", plain(o))]
            # "Bachelor's degree" beside "Pursuing a bachelor's degree" means a finished one.
            hits = [o for o in hits if re.search(r"pursuing|in progress|current|candidate|enrolled", plain(o))] or hits
            return hits[0] if len(hits) == 1 else choose(hits, edu.get("degree"))
        if named - {mine} and named:
            return None

        school = r"(school|university|college|college/university|university/college|university or college|college or university)"
        if (short and has(rf"^(current )?{school}( name)?$|^(which|what) {school}$")) \
                or has(rf"^what is (the name of )?your (current )?{school}$") \
                or has(rf"^(which|what) {school} (are|do|did) you (currently |presently )?(attend|attending|studying at|enrolled (in|at))$") \
                or has(rf"\bselect the {school} you (are )?currently attend(ing)?\b"):
            return edu.get("school")
        if has(r"^(what is )?(your )?(current )?(major s|major|discipline|field of study|field of study/major|area of study|"
               r"major/field of study)$"):
            return edu.get("major")
        if has(r"\bc?gpa\b|grade point|grading scale"):
            return self._gpa(q, f)
        return self._graduation(q, f)

    def _gpa(self, q: str, f: Field):
        edu = self.p["education"]
        gpa, scale = edu.get("gpa"), edu.get("gpa_scale")
        has = lambda pattern: re.search(pattern, q) is not None
        try:
            number, scale = float(gpa), float(scale) if scale else None
        except (TypeError, ValueError):
            number = scale = None
        if has(r"(gpa|grading|grade) scale"):
            return [f"{scale:.1f}", f"{scale:.1f} scale", f"{scale:g}"] if scale and f.options else None
        if has(r"course|expect|goal|target|highest|lowest|predict|weighted|\blast\b|\bfirst\b"):
            return None
        if has(r"(?<!not )\b(major|technical|semester|term|minimum|at least|above|explain|why|rank)\b|gpa and|and gpa|gpa scale") \
                and not has(r"not major"):
            return None
        out_of = re.search(r"\b(\d+)(?:\.0)?[ -]+(?:point|scale)|out of (\d+)|/ ?(\d+)\.0", q)
        if out_of and (scale is None or float(next(filter(None, out_of.groups()))) != scale):
            return None
        if not f.options:
            return gpa
        if number is None or scale is None or number > scale:
            return None
        ranges = {o: r for o in f.options if (r := grade_range(o, scale))}
        # A list may also cover 5-point schools, but "80 - 89" is another scale altogether.
        top = max((end for r in ranges.values() for end in r if end < FAR), default=0)
        if top > 5 if scale == 4 else top != scale:
            return None
        hits = [o for o, (low, high) in ranges.items() if low <= number <= high]
        return hits[0] if len(hits) == 1 else None

    def _gpa_above(self, ask: str):
        edu = self.p["education"]
        more = "(?:above|higher|greater|better)"
        floor = re.search(r"(?:at least|minimum(?: gpa)?(?: of)?|of) (?:an? )?(\d\.\d+)\b"
                          rf"|(\d\.\d+) (?:or|and) {more}|(\d\.\d+)\+", ask)
        if not floor or edu.get("gpa_scale") not in (4, "4", "4.0") \
                or re.search(rf"\b(?:major|not|below|less|(?:and|or) (?!{more}))\b", ask) \
                or set(re.findall(r"\d\.\d+", ask)) - {"4.0", *floor.groups()}:
            return None
        try:
            return float(edu.get("gpa")) >= float(next(filter(None, floor.groups())))
        except (TypeError, ValueError):
            return None

    def _enrolled(self, ask: str, named: set[str], mine: str | None):
        """"Are you a student (at this level) (graduating in this window)". Any further condition is yours to judge."""
        window = re.search(r"\b(?:with (?:an? )?(?:anticipated|expected) graduation(?: date)?|graduating|graduation date)\b "
                           r"(?:of |in |is )*(.*)", ask)
        in_time = None
        if window:
            when, months = self._graduates(), span(window[1])
            if not when or not months:
                return None
            in_time = True if months[0] <= when <= months[1] else False if not months[2] <= when <= months[3] else None
            ask = ask[:window.start()].strip()
            if in_time is None or re.fullmatch(r"(are|will) you( be)?|is your( expected| anticipated)?", ask):
                return in_time
        start = re.match(r"(?:are|do) you (?:currently |presently |actively |still )*(?=(?:\w+ ){0,3}"
                         r"(?:enrolled|student|pursuing|studying|attending)\b)", ask)
        enrolled = yes_no(self.p["education"].get("enrolled"))
        if not start or enrolled is None:
            return None
        rest = plain(re.sub(r"\bgraduate (?=school|degree|program|student|studies)", " ", ask[start.end():]))
        for pattern in LEVELS.values():
            rest = re.sub(rf"(?:{pattern})\w*", " ", rest)
        if set(rest.split()) - set("a an the in at as of or and/or your current currently enrolled student students pursuing studying "
                                   "attending candidate college university school program programme degree institution higher "
                                   "education educational".split()):
            return None
        if named and enrolled and not mine:
            return None
        return enrolled and (not named or mine in named) and in_time is not False

    def _graduation(self, q: str, f: Field):
        edu = self.p["education"]
        has = lambda pattern: re.search(pattern, q) is not None
        for part, pattern in (("graduation", r"^end( date)? "), ("start", r"^start( date)? ")):
            for piece in ("month", "year"):
                if has(pattern + piece + "$"):
                    value = edu.get(f"{part}_{piece}")
                    return MONTH_NAMES[_month(value) - 1] if piece == "month" and _month(value) else value
        if not has(r"^(expected|anticipated) graduation$|\bgraduation (date|month|year|term|timeline|semester|season)\b|"
                   r"\b(when|date|month|year|term)\b.*\b(graduate|graduating|graduation)\b") \
                or has(r"\b(after|before|prior|since|upon|until|following|post|start|starting|begin|available|relocate|plans?|full-time|how|"
                       r"why|ceremony|requirements?|change|honors|gpa|degree and|major)\b") or main_question(f.label) is None:
            return None
        when = self._graduates()
        if f.options:
            exact = as_list(edu.get("graduation")) + [edu.get("graduation_month"), edu.get("graduation_year")]
            return choose(f.options, [x for x in exact if x]) or in_span(f.options, when)
        if has(r"mm ?/ ?dd|dd ?/ ?mm|\bday\b|\band\b(?! (year|month)\b)"):
            return None
        if has(r"mm ?/ ?yy"):
            return f"{(when - 1) % 12 + 1:02d}/{(when - 1) // 12}" if when else None
        wants_month, wants_year = has(r"\bmonth\b"), has(r"\byear\b")
        if wants_month != wants_year and not has(r"\bdate\b"):
            return edu.get("graduation_month" if wants_month else "graduation_year")
        return edu.get("graduation") or (f"{MONTH_NAMES[(when - 1) % 12]} {(when - 1) // 12}" if when else None)

    # -- everything else ------------------------------------------------------
    def _logistics(self, q: str, f: Field):
        has = lambda pattern: re.search(pattern, q) is not None
        about = r"(us|(this|the|our)( [\w/-]+)? (role|job|position|opportunity|internship|opening|program|posting|company))"
        if has(r"^(how|where) did you (first |initially |originally )?hear (about|of)\b") \
                or has(rf"^how did you (first )?(find|learn|discover)( out)?( about| of)? ({about}|{re.escape(norm(self.company))})\b"):
            return self._heard(f)
        ask = main_question(f.label)
        if not ask:
            return None
        if re.search(r"relocat", ask):
            return self._relocate(ask, f)
        office = r"\b(on-?site|in[- ]person|in[- ]office|(in|from|at) (the|our|an|one of our)( [\w.]+){0,3} offices?)\b"
        if re.search(office, ask) or (re.search(office, q) and re.search(
                r"^(is (this|that) a requirement you can meet|(can|are) you (able to )?meet (this|that) requirement|"
                r"are you (comfortable|ok|okay) with this( requirement| expectation)?)$", ask)):
            return self._on_site(ask, q)
        if not re.search(r"\bend\b|latest", q) and re.search(
                r"earliest (available |possible )?start|available start date|^start date availability|when can you start( work\w*)?$|"
                r"(when|what date).*\byou (be )?(available|able) to (start|begin)( work(ing)?)?$", ask):
            return self._start(q, f)
        if self.past and (m := re.search(r"^(?:have|were|did|are) you (?:(?:previously|currently|ever|been) )*(?:employed|worked|work) "
                                         r"(?:(?:by|at|for|with|here) ?)+(.*)$", ask)):
            return self._worked_here(m[1].strip(), f)
        return None

    def _heard(self, f: Field):
        if not f.options:
            return self.how_heard
        other = [h for h in self.how_heard if re.match(r"other\b", str(h), re.I)]
        named = [h for h in self.how_heard if h not in other]
        if hit := choose(f.options, named):
            return hit
        # "Company website" is "Acme Careers Page" on Acme's own form.
        if any(re.search(r"\b(company|career\w*) (web)?(site|page)", str(h), re.I) for h in named):
            brand = "|".join([re.escape(norm(self.company).split(" ")[0]) or "company", "company", "our"])
            own = [o for o in f.options if re.fullmatch(rf"(the )?({brand})\b[\w .'-]*\b(website|careers?|(career\w*|web) ?(site|page))"
                                                        r"( / career\w* page)?", norm(o))]
            if len(own) == 1:
                return own[0]
        return choose(f.options, other)

    def _maybe_abroad(self) -> bool:
        return is_us(self.location) is not True and (NON_US.search(self.location or "") is not None
                                                     or is_us(self.location) is False)

    def _relocate(self, ask: str, f: Field):
        go = yes_no(self.p["availability"].get("relocate"))
        asked = re.sub(r"\bif (you are |youre |you're )?not\b[^,)]*", "", ask)
        if not re.search(r"\b(willing|open|able|willingness)\b", ask) or OPEN_QUESTION.search(ask) or self._maybe_abroad() \
                or NON_US.search(ask) or NON_US_CITY.search(ask) or re.search(
                    r"\b(not|unable|without|assist\w*|expenses?|stipend|cost|immediately|abroad|international\w*|"
                    r"full-time position|after|on your own|self|hours|travel)\b", asked) \
                or re.search(r"\band\b(?! able)", re.sub(r"and/or", "or", ask)):
            return None
        # Is the job in another state for certain? If not, you may live near enough already.
        states = re.findall(rf",\s*({'|'.join(US_STATES)})\b", self.location)
        far = bool(states) and self.p["identity"].get("state_code") not in (None, "", *states)
        if go:  # "I already live there" may be the better choice
            return True if far or not any(re.search(r"not applicable|^n/?a$|already|\blive\b|reside|local", norm(o))
                                          for o in f.options) else None
        return False if go is False and far and not re.search(r"\b(or|if|local|commut\w*)\b", ask) else None

    def _on_site(self, ask: str, q: str):
        work = self.p["availability"]
        # Being there every day needs both: fine with an office, and free to move to it.
        ready = yes_no(work.get("in_person")) and yes_no(work.get("relocate")) and not self._maybe_abroad()
        plainly = re.search(r"\b(willing|able|comfortable|open|available|requirement)\b", ask) and not OPEN_QUESTION.search(ask)
        text = re.sub(r"willing and able", "willing", ask) if "requirement" not in ask and " with this" not in ask \
            else re.sub(r"\band\b|full-time|\bnot\b", "", q)
        extra = re.search(r"\b(not|unable|if|commut\w*|weeks?(?<!per week)(?<!a week)(?<!each week)|weekend\w*|travel\w*|"
                          r"client|notice|months?|dates?|duration|summer|fall|winter|spring|20\d\d|"
                          r"full-time|hours?|commit|stipend|assistance|and)\b", text)
        return True if ready and plainly and not extra else None

    def _start(self, q: str, f: Field):
        raw = self.p["availability"].get("start_date")
        try:
            day = raw if isinstance(raw, date) else date.fromisoformat(str(raw))
        except ValueError:
            return raw if not f.options else None
        if f.options:
            return in_span(f.options, day.year * 12 + day.month)
        if re.search(r"dd ?/ ?mm", q):
            return day.strftime("%d/%m/%Y")
        if re.search(r"mm ?/ ?dd", q):
            return day.strftime("%m/%d/%Y")
        return day.strftime("%m/%Y") if re.search(r"mm ?/ ?yy", q) else day.isoformat()

    def _worked_here(self, place: str, f: Field):
        """Only the plain question. "A competitor of", "or its affiliates" and the like are yours to judge."""
        bare = lambda name: re.sub(r"[ ,.]+(inc|llc|ltd|corp|corporation|co|lp|llp|plc|gmbh)$", "", norm(name))
        company = bare(self.company)
        place = bare(re.sub(r"( before| in the past| previously)$", "", place))
        if not company or place not in ("", "us", "this company", "our company", company):
            return None
        # A partial overlap ("Initech" vs "Initech Capital") is a yes-or-no only you can settle.
        if any(company in name or name in company for name in map(bare, map(str, self.past))):
            return None
        if f.options and not any(re.match(r"no\b", plain(o)) for o in f.options):
            never = [o for o in f.options if re.match(r"(i )?(have )?(never|not)\b", plain(o))]
            return never[0] if len(never) == 1 else None
        return False

    # -- work eligibility, only ever about the United States ------------------
    @staticmethod
    def _is_eligibility(q: str) -> bool:
        return re.search(r"sponsor|\bvisa\b|authori[sz]|eligib\w+ to work|legally (eligible|permitted)|right to work|citizen|work permit|"
                         r"u\.?s\.? persons?\b|immigration|export|green ?card|permanent resident|work status", q) is not None

    def _facts(self):
        """What you told us, plus what follows from it. All unknown when it contradicts itself."""
        work = self.p["work"]
        authorized, citizen, green, person, sponsor, now = (yes_no(work.get(k)) for k in (
            "us_authorized", "us_citizen", "permanent_resident", "us_person", "needs_sponsorship", "needs_sponsorship_now"))
        settled = citizen or green
        if settled and (authorized is False or sponsor or now or person is False) or (now and sponsor is False):
            return (None,) * 6
        if settled:
            authorized, sponsor, person, green = True, False, True, not citizen
        if sponsor is False:
            now = False
        elif now or (sponsor and authorized is False):
            sponsor = now = True
        return authorized, citizen, green, person, sponsor, now

    def _eligibility(self, f: Field):
        text = " ".join([f.label, *f.options])
        lives_in_us = self._countries() == US_NAMES
        if NON_US.search(text) or (re.search(r"\b(you|currently) (live|reside)\b", f.label, re.I) and not lives_in_us):
            return None
        # "Authorized to work in Elbonia?" names a place we do not know.
        if place := re.search(r"\b(?:work|working|employment|employed)(?: \w+)? in (?!the U|U\.?S|America)(?:the )?([A-Z]\w+)", f.label):
            if place[1] not in ("United", "US", "USA", "America"):
                return None
        # "TN in the US" may only be an example. "The country you are applying to" is the real question.
        named = NAMES_US.search(text) and not re.search(r"\b(the|this|that) ([\w ]+/ ?)?(country|location)\b", f.label, re.I)
        if not named and is_us(self.location) is not True:
            return None
        ask = main_question(f.label) or ""
        if "clearance" in ask or re.search(r"\blost\b|relinquish|renounce|previous(ly)?\b|spouse|parent|denied|revoked|convict|\bdual\b|"
                     r"prohibited|license|non-us|foreign national", f.label, re.I):
            return None
        if re.fullmatch(r"u\.?s\.? work authorization", norm(f.label)):
            ask = "do you have u.s. work authorization"
        base = self._eligible(ask) if PRESENT.search(ask) and not OPEN_QUESTION.search(ask) else None
        if not f.options:
            if base and re.search(r"if (yes|so)|please (explain|specify|describe)", f.label, re.I):
                return None
            return base
        return self._by_claims(f, base)

    def _eligible(self, ask: str) -> bool | None:
        """The true answer to a yes-or-no question about status, or None."""
        authorized, citizen, green, person, sponsor, now = self._facts()
        has = lambda pattern: re.search(pattern, ask) is not None
        ask = re.sub(r",? to the extent required by law", "", ask)
        bare = re.sub(r"without", "", ask)
        if has(r"\b(not|unable|cannot|can't|unauthori[sz]ed|lack|under 18|minor|unless)\b") and bare == ask:
            return None
        # "Authorized to work and able to be in Houston?" asks two things.
        if has(r"^if (?!hired|offered|selected)|^(have|has|had|did|were|was|is|does (?!your work authori[sz]ation require))\b|\bever (been|had|needed|worked)\b|"
               r"conference|(last|previous|prior|former|current) (job|employer|role)") or re.search(
                r"\band\b(?! ?/ ?or)", re.sub(r"(now|live|identity|commence|obtain|begin|onboard|legally|legal|1|e-?2) and\b", "", ask)):
            return None
        if has(r"\bcpt\b|\bopt\b") and not has(r"sponsor|immigration"):
            return False if citizen or green else None
        if has(r"sponsor|\bvisa\b|immigration(?! law)"):
            later = has(r"future|any ?(point|time)|\bever\b|eventually|continue|after|later|within the next")
            today = has(r"\bnow\b|current(ly)?\b|immediate|to begin|to start|at this time|present(ly)?\b|this (summer|internship)")
            if has(r"without.*(sponsor|visa|immigration)"):
                if sponsor is False:
                    return authorized
                return False if sponsor and authorized is not None and (later or now) else None
            if not has(r"requir|\bneed|seek") or has(r"proof|documentary|\bnever\b|new h-?1b|authori[sz]ed to work .*\bor (would|will|do)\b"):
                return None
            if sponsor is False:
                return False
            if sponsor is None:
                return None
            # needs_sponsorship means now or later. A question about only one of them needs more.
            if later:
                return True
            if today:
                return None if now is False and has(r"\bopt\b|\bcpt\b|\bf-?1\b") else now
            return True if now else None
        if has(r"\bu\.?s\.? persons?\b|protected individual") or has(r"citizen.*(refugee|asylee)"):
            return person
        if has(r"refugee|asylee"):
            return False if citizen or green else None
        if has(r"citizen|permanent resident|green ?card"):
            if has(r"\bproof|verif"):
                return (True if authorized else None) if has(r"\bor\b") else citizen
            # Only the plain question. "A natural born citizen" or "a citizen living in the US" is another one.
            asked = re.search(r"\bare you (.*)", ask)
            rest = re.sub(r"\b[iea]\.?[eg]\b|\bu\.?s\b|\bunited states( of america)?\b", "US", asked[1]) if asked else ""
            if "US" not in rest or set(rest.split()) - set(
                    "US a an the of or and/or either currently current citizen citizens american national nationals lawful "
                    "lawfully legal permanent resident residents green card greencard holder holders".split()):
                return None
            if has(r"permanent resident|green ?card"):
                either = has(r"citizen")
                if green or (either and citizen):
                    return True
                return False if green is False and (citizen is False or not either) else None
            return citizen
        # "Do you require work authorization?" could mean two opposite things.
        if has(r"requir|\bneed\b|extension|based on"):
            return None
        if not has(r"(authori[sz]ed|eligible|permitted|entitled|right|authori[sz]ation|eligibility|authority)\b.* (work|employment)\b|"
                   r"\bwork authori[sz]ation|work authori[sz]ed") \
                or has(r"overtime|children|weekend|night|shift|restrictions? on|temporary|expire|only|through|\bafter\b|\bwhen\b|remote"):
            return None
        if authorized is False:
            return None if has(r"\bor\b|proof|provide") else False
        # A student or visa holder may work here, but not for anyone, forever, or full time without limits.
        if sponsor is not False and has(r"\b(any|all)\b.*employer|any (us|company)|restrict|limit|permanent|indefinite|"
                                        r"full[- ]time|(long|on)[- ](term|going)|immediately|future"):
            return None
        return None if has(r"current employer|present employer|citizenship") else authorized

    def _by_claims(self, f: Field, base: bool | None):
        """Pick the choice whose every claim is true, and only when no other choice could be."""
        marks = {o: self._claim(o, base) for o in f.options}
        possible = [o for o, true in marks.items() if true is not False]
        if len(possible) == 1 and marks[possible[0]]:
            return possible[0]
        none = [o for o in f.options if re.fullmatch(r"none of the above", norm(o))]
        status = [o for o in f.options if re.search(r"refugee|asylee|asylum", o, re.I)]
        return none[0] if none and status and not possible and self._facts()[3] is False else None

    def _claim(self, option: str, base: bool | None) -> bool | None:
        """Is this choice true of you? None when we cannot tell."""
        authorized, citizen, green, person, sponsor, now = self._facts()
        t = norm(re.sub(r"\((e\.?g|i\.?e|for example|if you|not hispanic)[^)]*\)", " ", option, flags=re.I))
        t = re.sub(r"^([a-f]|\d) (?=\w)|for example.*", "", t)  # "(a) U.S. citizen", "1) U.S. citizen"
        has = lambda pattern: re.search(pattern, t) is not None
        if SKIP.search(t) or DECLINE.search(plain(t)) or t == "none of the above":
            return False
        facts: list[bool | None] = []
        word = re.match(r"(yes|no)\b", t)
        if word:
            t = t[word.end():].strip(" -.")
            if base is not None:
                facts.append(base == (word[1] == "yes"))
        known = len(facts)

        status = []
        if has(r"citizen|nationality"):
            status.append(citizen)
        elif has(r"\bnational\b"):  # a national who is not a citizen
            status.append(False if citizen or green else None)
        if has(r"permanent resident|permanent residence|green ?card"):
            status.append(green)
        if has(r"refugee|asylee|asylum|protected (person|individual)|daca|deferred action|amnesty"):
            status.append(False if citizen or green or person is False else None)
        if has(r"work permit"):
            status.append(False if citizen else None)
        if has(r"\bh-?1b|\bh-?4\b|\bf-?1\b|\bopt\b|\bcpt\b|\btn\b|\bj-?1\b|student visa|alien authori|temporary visa"):
            status.append(False if citizen or green else None)
        if status:
            one = True if True in status else None if None in status else False
            if has(r"\b(not|non)\b[^.,;]*(citizen|resident|national)"):
                one = None if one is None else not one
            elif has(r"\b(other|another|foreign|dual)\b"):  # "citizen of another country"
                one = None
            facts.append(one)

        if has(r"not located in the u"):
            facts.append(self._countries() != US_NAMES if self._countries() else None)
        later, today = has(r"future|at any point|\bnever\b|will require|will need"), has(r"\bnow\b|current|at this time")
        no_need = r"(\b(not|never|no|without)\b|n't)[^.,;]*\b(requir\w*|need\w*|sponsor\w*)"
        if has(no_need + r"[^.;]*\bbut\b.*\b(will|would|may|might|future)\b"):  # "not now, but later"
            facts.append(False if sponsor is False else None if now is None else not now)
        elif has(no_need):
            facts.append(None if sponsor is None else True if sponsor is False else False if later or now else None)
        elif has(r"requir|\bneed|sponsor") and has(r"sponsor|support|visa|assist"):
            if sponsor is None or sponsor is False:
                facts.append(sponsor)
            else:
                facts.append(True if later else now)
        if has(r"\b(not|n't)\b[^.,;]*(authori[sz]|eligible)"):
            facts.append(None if authorized is None else not authorized)
        elif has(r"authori[sz]ed|eligible|work authori[sz]ation|no restriction|unrestricted|visa status that provides"):
            if has(r"(present|current) employer|visa status that"):
                facts.append(False if sponsor is False else None)
            elif has(r"unrestricted|no restriction"):
                facts.append(authorized if sponsor is False else False if sponsor else None)
            elif has(r"any employer"):
                facts.append(authorized if sponsor is False or authorized is False else None)
            else:
                facts.append(authorized)
        if t and len(facts) == known:  # it says something we did not understand
            facts.append(None)
        return False if False in facts else None if None in facts or not facts else True


def drop_job_dates(answers: list[Answer]) -> None:
    """Work-history sections reuse "Start date year" and friends. Do not put school dates there."""
    if any(re.search(r"^(company|employer)( name)?$|^(job )?title$", norm(a.label)) for a in answers):
        for a in answers:
            if a.source == "profile" and re.search(r"^(start|end)( date)? (month|year)$", norm(a.label)):
                a.value, a.source = None, "blank"


def missing(answers: list[dict]) -> list[dict]:
    return [a for a in answers if a["required"] and a["value"] in (None, "", [])]


def accept(answer: dict, value) -> str | list[str] | None:
    """Check something you typed on the review page against what the control allows."""
    if answer["kind"] == "file":
        return answer["value"]
    if answer["kind"] == "checkboxes":
        values = value if isinstance(value, list) else [value]
        return [v for v in values if v in answer["options"]] or None
    value = (value or "").strip()
    if not value:
        return None
    if answer["options"] and value not in answer["options"]:
        raise ValueError(f"{value!r} is not one of the choices for {answer['label']!r}")
    if answer["kind"] == "date":
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValueError(f"{answer['label']!r} needs a date like 2027-05-24") from None
    return value
