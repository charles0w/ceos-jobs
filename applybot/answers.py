"""Decide the answer to each question on a form, or decide that only you can.

Rule of the module: when a question is not clearly one we know, return nothing.
A blank gets shown to you. A wrong guess goes out under your name.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime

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
    r"nyc|chicago|austin|dallas|houston|san diego|palo alto|mountain view|sunnyvale|cupertino|pittsburgh|nashville|"
    r"minneapolis|las vegas|new orleans|salt lake city|brooklyn|manhattan|raleigh|boston|seattle|los angeles|san francisco|san jose, ca|atlanta|denver|philadelphia)\b", re.I)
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
LONGEST = 2000  # characters in a question or a choice that the rules look at. Longer ones can take them minutes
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

# A question is answered only when we know every word in it. A list of words to look out for is never complete:
# the next form asks about night shifts, a driver's license or government contracts.
JOB = set("""a an the of or to in for at by from with within is are be do does will would can you your yourself i this
    that these which where on as if our we company position job role posting posted post vacancy internship
    opportunity description listed above below specified indicated associated country countries location locations
    city region geographic area based located applying applied apply application us usa america united states state
    today todays date time now currently current presently present begin start hire hired offered offer selected
    following under s jobs roles companys""".split())
MAY_WORK = JOB | set("""authorized authorised authorization authorisation eligible eligibility entitled permitted
    permission right rights authority legal legally lawful lawfully law laws work works working employment employed
    employ employee have hold ability able and provide submit show proof verification verify documentation evidence
    identity both immigration status live reside upon youre""".split())
# Fine for a citizen. For a visa holder these ask for more than "may work today".
WITH_LIMITS = MAY_WORK | set("""any all every employer employers full time basis long term ongoing going forward
    permanent permanently indefinite indefinitely unrestricted restriction restrictions limit limits limitation
    limitations without future independently immediately duration""".split())
VISAS = set("cpt opt stem h h1 h1b 1b b h4 e e3 o o1 tn tn1 l l1 f f1 m m1 j j1 1 2 3 4".split())
SPONSOR = MAY_WORK | VISAS | set("""any no sponsor sponsors sponsored sponsoring sponsorship sponsorships visa visas
    require requires requiring required need needs needing seek seeking future point ever eventually anytime sometime
    either continue continued continuing ongoing later after graduation use employer employers firm organization type
    kind form transfer transfers extension extensions extend renew renewal renewals change changes obtain maintain
    retain attain remain keep gain commence case cases petition support assistance assist help related benefit such
    example eg ie etc like including include includes existing other another permit green card tier curricular
    practical optional training plan student in order ensure join joining onboard anticipate may might immediate
    immediately independent within next year years month months written submission government agency additional summer
    via otherwise academic arrangement arrangements similar""".split())
ON_VISA = JOB | VISAS | set("""authorization work working employment require need have hold using use visa visas
    status student trainee temporary curricular practical optional training extension similar such other eg etc any
    and school university program intern""".split())
STATUS = set("""a an the of or with to in for at by from under is are be do you your this that these as our we company
    position job role us usa america united states today now currently current presently present above following
    either any considered classified one individual individuals person persons citizen citizens national nationals
    american lawful lawfully legal legally permanent resident residents green card cards greencard holder holders
    refugee refugees asylee asylees asylum protected status such eg ie admitted granted per defined definition meaning
    set forth itar ear international traffic arms regulation regulations export administration control controls laws
    law act immigration naturalization nationality federal requirements stated section part usc cfr who purposes 8 u s
    c 22 a 3 b 1157 1158 1324b""".split())
CLAIMS = SPONSOR | WITH_LIMITS | STATUS | set("""not never dont im am neither nor yes none so but only additional
    already hereby residence born naturalized another different access time my due valid""".split())
AGE = JOB | set("""18 18+ eighteen age aged years year old older over least turned birthday first day minimum""".split()) \
    | {m.lower() for m in MONTH_NAMES}
VETERAN = set("""a an the of or are you do i am is my your what with as in us united states armed forces military
    service member active reservist guard protected veteran status identify consider yourself have served one more
    classifications voluntary self identification please select option that best describes indicate if based answer
    following which""".split())
DISABLED = set("""a an the of or are you do i is my your what with as in have having had been would say describe
    person living live disability disabilities disabled status identify consider yourself physical mental non long
    term health condition impairment any diagnosed voluntary self identification please select option best describes
    indicate one all that apply answer following which that to""".split())
HISPANIC = set("""a an the of or are you do i is my your what as hispanic latino latina latinx latine latin spanish
    origin descent ethnicity ethnic race identify consider yourself voluntary self identification please select option
    best describes indicate one if""".split())
OFFICE = JOB | set("""able willing willingness comfortable open available ok okay work working being onsite site
    person office offices headquarters headquarter headquartered hq hub showroom facility setting environment fully
    physical physically 100 100% 1 2 3 4 5 one two three four five six day days per each every week weekly times
    several least minimum regular more hybrid schedule model centric required requires require requirement
    requirements designated meet expectation attendance either metro metropolitan greater downtown capacity number
    there commute commuting distance daily basis monday tuesday wednesday thursday friday part""".split())
MOVE = JOB | set("""able willing willingness open relocate relocating relocation local live living reside residing
    commute commuting commutable driving distance near within outside not dont youre no already same needed necessary
    required applicable office site onsite headquarters corporate hq hub facility facilities metro metropolitan
    greater one cities duration length summer yes please confirm there so when have am work""".split())
GPA = JOB | set("""gpa cgpa grade grades point points average overall cumulative what whats list provide enter share
    select please undergraduate graduate bachelors masters doctorate phd degree school college university most recent
    up date out scale maintain have least minimum above higher greater better or equivalent 4 5 5.0 4.0 not major
    specific to nearest tenth decimal places academic score highest study indicate not range my its it place hold
    specify""".split())

# (surely, surely, perhaps, perhaps): May is certainly spring, but may be listed under summer too.
SEASONS = {"spring": (3, 5, 1, 6), "summer": (6, 8, 5, 9), "fall": (9, 12, 8, 12), "autumn": (9, 12, 8, 12),
           "winter": (99, 0, 1, 15)}
FAR = 10 ** 6


@dataclass
class Field:
    """One question as it appears on the page."""
    label: str
    kind: str                      # text textarea number date select combobox radio checkboxes checkbox buttons file
    required: bool = False
    options: list[str] = field(default_factory=list)
    n: int = 0                     # which occurrence, when a label repeats
    selector: str = ""             # only valid while the page is open
    help: str = ""                 # what the site prints under the question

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
    source: str                    # profile | answers.yaml | saved | you (with no value: see tried) | cleared (by you) | blank
    also: list[str] = field(default_factory=list)    # other spellings, for a search box that may not know the first
    tried: str = ""                                  # an answer of yours that the form would not take
    offers: list[str] = field(default_factory=list)  # what its search box offered instead
    help: str = ""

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


def understood(text: str, known: set[str]) -> bool:
    return all(w.strip(".") in known for w in re.split(r"[\s/]+", plain(text)) if w.strip("."))


def names_in(label: str) -> set[str]:
    """Words that can only be the name of an employer: "sponsorship from Gelber Group", "require C3 AI to sponsor"."""
    first = [w[0] for w in re.findall(r"[^\W\d_][\w'’-]*", label)]
    if sum(c.isupper() for c in first) * 2 > len(first):  # Every Word Is Capitalized, So That Says Nothing
        return set()
    found = re.findall(r"\b(?:for|at|by|from|require|need) ((?:[A-Z][\w&.'’-]*,? ?|\d+ )+)", label)
    return set(plain(" ".join(found)).split())


# -- places -------------------------------------------------------------------
def _is_us_place(place: str) -> bool | None:
    place = "".join(c for c in unicodedata.normalize("NFKD", place) if not unicodedata.combining(c)).replace("ł", "l")
    codes = [c for c in re.findall(rf",\s*({'|'.join(US_STATES)})\b", place)]
    # In "Dublin, OH" the state settles it. In "New York, NY, London" it does not.
    elsewhere = re.sub(rf"[^,]*,\s*({'|'.join(US_STATES)})\b", " ", place)
    if codes and (NON_US.search(elsewhere) or NON_US_CITY.search(elsewhere)):
        return None
    if re.search(r"\b(united states|usa|u\.s\.a?\.?|us)\b", place, re.I) or re.search(r"\b(SF|LA)\b", place):
        return True
    foreign = NON_US.search(place) or NON_US_CITY.search(place)
    if codes:
        # "Bengaluru, IN", "Tel Aviv, IL" and "Toronto, CA" use country codes that are also states.
        return None if foreign and codes[0] in ("CA", "CO", "DE", "IL", "IN") else True
    if US_PLACE.search(place):
        return None if foreign else True  # "China Lake, California", "Vancouver, Washington"
    return False if foreign else None


def _pieces(location: str) -> list[str]:
    return [p for p in re.split(r"[;|/\n]|\bor\b|\band\b", location or "") if p.strip()]


def is_us(location: str) -> bool | None:
    """True or False when the location says so, None when it does not, or when it says both."""
    found = {_is_us_place(p) for p in _pieces(location)}
    return None if {True, False} <= found else True if True in found else False if False in found else None


def surely_us(location: str) -> bool:
    """Stricter than is_us: every place named is one we know. "New York, NY; Edinburgh" is not."""
    places = [p for p in _pieces(location) if not re.fullmatch(r"\W*(remote|hybrid|on-?site|in office)\W*", p, re.I)]
    return bool(places) and all(_is_us_place(p) is True for p in places)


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
            return Answer(f.key, f.label, f.kind, f.required, f.options, value, source if value is not None else "blank",
                          help=f.help)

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
        # "Reference", and below it "Were you referred by someone?". The label alone does not say what is asked.
        elsewhere = "?" in f.help and "?" not in f.label
        for scope in (f"{self.company.lower()}|{name}", f"*|{name}"):
            if scope in self.saved and not ((consent or elsewhere) and scope.startswith("*")):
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
        raw = self._known(f)
        # "Full Name", and below it "What is your full name?". Fine when both lead to the same answer.
        if elsewhere and self._known(replace(f, label=f.help)) != raw:
            return made(None, "blank")
        a = made(self._fit(f, raw), "profile")
        if f.kind == "combobox" and not f.options and isinstance(raw, list) and a.value is not None:
            a.also = [str(other) for other in raw if str(other) != a.value]
        return a

    # -- shaping --------------------------------------------------------------
    def _reuse(self, f: Field, saved):
        """Something you saved earlier. "Do you need sponsorship?" saved for a London job is not true in New York."""
        if self._is_eligibility(norm(f.label)) and not NAMES_US.search(f.label) and not NON_US.search(f.label):
            if not surely_us(self.location):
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
        if f.kind == "number" and not is_number(first):
            return None
        if f.kind == "date" and not re.fullmatch(r"\d{4}-\d\d-\d\d", str(first)):
            return None
        return str(first)

    # -- built-in knowledge ---------------------------------------------------
    def _known(self, f: Field):
        if max(map(len, [f.label, *f.options])) > LONGEST:
            return None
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
                or re.search(r"experience|month|hours|work permit", q):
            return False, None
        over = yes_no(self.p["work"].get("over_18"))
        ask = main_question(f.label) or ""
        if re.search(r"\b(if|under)\b", q) or not re.search(r"\b(are|will) you\b", ask) \
                or not understood(re.sub(rf"\b((?:{'|'.join(MONTHS)})\w*) \d{{1,2}}(st|nd|rd|th)?\b|\b20\d\d\b", r"\1", ask), AGE):
            return True, None
        # Someone who is 17 today may be 18 by the start date.
        if over is False and re.search(r"\bwill\b|\bby\b|start|20\d\d|18 .*\bor (?!older|over|above)", ask):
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
            return True, mine.get("hispanic") if understood(q, HISPANIC) else None
        if re.search(r"\brace\b|\bracial\b|\bethnic(ity)?\b", q):
            return True, None if YES_NO.search(q) and not re.search(r"\b(what|which|how|describe\w*)\b", q) else mine.get("race")
        # "Have you worked with veterans?" is about your work, not about you.
        if re.search(r"veteran", q):
            value = mine.get("veteran") if understood(re.sub(r"veteranstatus", "veteran status", q), VETERAN) else None
            if yes_no(value) is not None and f.options:
                value = self._status(f, r"\b(am|im|have) not\b.*veteran|^no\b", yes_no(value))
            return True, value
        if re.search(r"disability|disabled", q):
            value = mine.get("disability") if understood(re.sub(r"disabilitystatus", "disability status", q), DISABLED) \
                and not re.search(r"\blive with (a |any )?person", q) else None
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
        what = r"^(please (provide|enter|list|confirm|select) |what is )?(your )?"

        if named := re.search(what + r"(full |complete )?legal name(?P<on_id> (as|on|with|including) .*)?$", q):
            return who.get("legal_name") or (None if named["on_id"] else full)
        lives = r"(currently |presently )?(reside|live|located|based|living|residing)"
        if len(q.split()) <= 16 and not has(r"permanent|citizen|nationality|authori|college|university|school|company|\bwill\b|"
                                            r"during|includ(?!e your)|\b(any|work|job|role)\b|following"):
            if has(rf"^(please )?(select|provide|confirm|which|what|in (which|what)|where)\b.*\bcountry\b.*{lives}") \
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
            (r"^(what is )?(your )?(legal )?last name( legal)?$|^(legal )?(surname|family name)$", last),
            # Leaving preferred_name empty means you go by your first name.
            (what + r"preferred (first )?name$", who.get("preferred_name") or (first if f.required else None)),
            (r"^(your )?(full )?name$|^what is your (full )?name$|^full name first( name)?( and)? last( name)?$", full),
            (r"^(what is )?(your )?e-?mail( address)?$", who.get("email")),
            (r"^(what is )?(your )?(phone|mobile|cell)( phone)?( number)?$", who.get("phone")),
            (r"^(please provide )?(an? |the )?(link to )?(your )?linked ?in( profile| account)?( url| link| page)?$", who.get("linkedin")),
            (r"^(your )?git ?hub( profile| account)?( url| link| page)?$", who.get("github")),
            (r"^(personal |your )?(website|portfolio|website/portfolio|portfolio/website)( url| link)?$", who.get("website")),
            (r"^street( address)?$|^address (line )?1$|^street address line 1$", who.get("street")),
            (what + r"((current |full |physical |mailing |current full |current mailing )?address)$", address),
            (r"^(your )?(git ?hub (or|and/or) (portfolio|website)|(portfolio|website) (or|and/or) git ?hub)( url| link| profile)?$",
             who.get("github") or who.get("website")),
            (what + r"(current )?city(/town)?$", city),
            (what + r"(current )?city (and|/|&) state$", location if city and state and not f.options else None),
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
                return None if named - {mine} else self._gpa_above(ask)
            return self._enrolled(ask, named, mine)

        degree_words = r"\bdegree\b|level of (education|study|schooling)|education level|academic level"
        if has(degree_words) and has(r"pursu|toward|in progress|\bcurrent|enrolled|^degree( type| level)?$") \
                and not has(r"\bdate|\byear|\bwhen\b|\bgpa\b|field|major|discipline|graduat|completion|school|required|"
                            r"\b(hold|held|will|plan|plans|intend|hope|next|after|before)\b"):
            # "Current level of education" may mean what you have finished. Then only a choice that says "pursuing" will do.
            studying = has(r"pursu|toward|in progress|enrolled|level of study|^degree")
            if not f.options:
                return edu.get("degree") if studying and (short or has(r"^what (degree|level)")) else None
            if not mine:
                return edu.get("degree") if studying else None
            hits = [o for o in f.options if levels(o) == {mine}
                    and not re.search(r"received|completed|obtained|earned|conferred|graduated", plain(o))]
            # "Bachelor's degree" beside "Pursuing a bachelor's degree" means a finished one.
            marked = [o for o in hits if re.search(r"pursuing|in progress|current|candidate|enrolled|undergraduate(?! degree)", plain(o))]
            hits = marked or (hits if studying else [])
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
        # Any number in the question is a scale, and it has to be yours.
        asked = re.sub(r"\b(up )?to \d (decimal|digit)s?|if youre on a .*", " ", plain(f.label))
        if "%" in asked or any(scale is None or float(n) != scale for n in re.findall(r"\d+(?:\.\d+)?", asked)):
            return None
        if not f.options and not understood(asked if len(asked.split()) <= 20 else "?", GPA):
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
                or not understood(re.sub(r"\d\.\d+\+?", " ", ask), GPA) \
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
        # "School and graduation date" asks for two things.
        other = r"(name|school|university|college|city|address|degree|program)"
        if has(rf"^{other}\b|\b{other} (and|/)|(date|year|month|graduation) (and |/ ?)?{other}$"):
            return None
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
                r"earliest (available |possible |internship )?start|available start date|^start date availability|when can you start( work\w*| (the |this |your )?internship)?$|"
                r"^please provide your date of availability$|"
                r"^when is the earliest (date )?(that )?you (can|could|would want to|would be able to) start( work\w*| with us)*$|"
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

    def _place_words(self) -> set[str]:
        """Names of places that belong to this job or are certainly in the US."""
        return set(plain(f"{self.location} {self.company} {US_PLACE.pattern}".replace("|", " ").replace(",", " ")).split()) \
            | {code.lower() for code in US_STATES} | set("sf la nyc bay".split())

    def _relocate(self, ask: str, f: Field):
        """Moving within the US, asked plainly. "Without assistance", "abroad" or an unknown city are other questions."""
        go = yes_no(self.p["availability"].get("relocate"))
        asked = re.sub(r"\bif (you are |youre |you're )?not\b[^,)]*", "", ask)
        if not re.search(r"\b(willing|open|able|willingness)\b", ask) or OPEN_QUESTION.search(ask) or not surely_us(self.location) \
                or NON_US.search(ask) or NON_US_CITY.search(ask) or re.search(r"\b(not|when|now|today|start|begin)\b(?! of)|outside (?!a )|relocat\w+ (our|the|your)\b", asked) \
                or not understood(re.sub(r"\b(willing and able|able and willing|and/or)\b|\bfull[- ]time\b(?! position)", " ", ask),
                                  MOVE | self._place_words()):
            return None
        # Is the job in another state for certain? If not, you may live near enough already.
        states = re.findall(rf",\s*({'|'.join(US_STATES)})\b", self.location)
        far = bool(states) and self.p["identity"].get("state_code") not in (None, "", *states)
        if go:  # "I already live there" may be the better choice
            return True if far or not any(re.search(r"not applicable|^n/?a$|already|\blive\b|reside|local", norm(o))
                                          for o in f.options) else None
        return False if go is False and far and not re.search(r"\b(or|if|local|commut\w*)\b", ask) else None

    def _on_site(self, ask: str, q: str):
        """Up to five plain days a week in an office of this job. Shifts, dates, hazards and other offices are yours to judge."""
        work = self.p["availability"]
        # Being there every day needs both: fine with an office, and free to move to it.
        ready = yes_no(work.get("in_person")) and yes_no(work.get("relocate")) and surely_us(self.location)
        plainly = re.search(r"\b(willing|able|comfortable|open|available|ok|okay|can|requirement)\b", ask) and not OPEN_QUESTION.search(ask)
        # "Can you meet this requirement?" is about everything said before it.
        text = q if re.search(r"requirement|with this|with that", ask) else ask
        if not ready or not plainly or NON_US.search(text) or NON_US_CITY.search(text) \
                or re.search(r"\b(not|commut\w*|now|today)\b|\b(start|begin)\b(?! of)|\b(six|6|7) ?-?(days|times)|at least (5|five)|(every|each) day|\bor (are|do|would|will|can) you\b|\bor no\b", text):
            return None
        text = re.sub(r"\b(willing and able|able and willing|and requires)\b|\bfull[- ]time (?=on)", " ", text)
        return True if understood(text, OFFICE | self._place_words()) else None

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
                         r"u\.?s\.? persons?\b|immigration|export|green ?card|permanent resident|work status|"
                         r"protected individual|refugee|asylee", q) is not None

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
        if not named and not surely_us(self.location):
            return None
        ask = main_question(f.label) or ""
        if "clearance" in ask or re.search(r"\blost\b|relinquish|renounce|previous(ly)?\b|spouse|parent|denied|revoked|convict|\bdual\b|"
                     r"prohibited|license|non-us|foreign national", f.label, re.I):
            return None
        if re.fullmatch(r"u\.?s\.? work authorization", norm(f.label)):
            ask = "do you have u.s. work authorization"
        known = names_in(f.label) | set(plain(self.company).split())
        base = self._eligible(ask, known) if PRESENT.search(ask) and not OPEN_QUESTION.search(ask) else None
        if not f.options:
            if base and re.search(r"if (yes|so)|please (explain|specify|describe)", f.label, re.I):
                return None
            return base
        return self._by_claims(f, base, known)

    def _eligible(self, ask: str, known: set[str]) -> bool | None:
        """The true answer to a yes-or-no question about status, or None."""
        authorized, citizen, green, person, sponsor, now = self._facts()
        ask = re.sub(r",? to the extent required by law", "", ask)
        has = lambda pattern: re.search(pattern, ask) is not None
        # "Authorized to work and able to be in Houston?" asks two things.
        if has(r"^if (?!hired|offered|selected)|^(have|has|had|did|were|was|is|does (?!your work authori[sz]ation require))\b") or re.search(
                r"\band\b(?! ?/ ?or)", re.sub(r"(now|live|identity|commence|obtain|begin|onboard|legally|legal|1|e-?2) and\b", "", ask)):
            return None
        later = has(r"future|any ?(point|time)|sometime|\bever\b|eventually|continue (?!sponsor)|after|later")
        helped = r"sponsor|\bvisa\b|immigration(?! law)|\b(cpt|opt|assistance|support|help|petition|h-?1-?b)\b"
        if (found := re.search(r"\b(?:without|outside(?: of)?)\b", ask)) and re.search(helped, ask[found.end():]):
            if not self._may_work(ask[:found.start()], known) or not understood(ask[found.end():], SPONSOR | known):
                return False if authorized is False and self._may_work(ask[:found.start()], known) is False else None
            if sponsor is False:  # a citizen needs no CPT, but someone here on another permit might
                return authorized if citizen or green or not has(r"\b(cpt|opt)\b") else None
            return False if sponsor and later and has(r"sponsor|\bvisa\b|immigration(?! law)") else None
        if has(r"sponsor|immigration(?! law)") or (has(r"\bvisa\b") and not has(r"\bcpt\b|\bopt\b")):
            need = re.search(r"requir|\bneed|seek", ask)
            timeless = re.sub(r"\b\d+([- ]+\d+)? (?=year|month)", " ", ask)
            if not need or not understood(timeless, SPONSOR | known) or has(r"\bproof|\bno\b"):
                return None
            # "Are you authorized to work, or do you need sponsorship?" has no yes or no.
            before = re.sub(r"does your work authori[sz]ation|(maintain|abilit)\w* .*?work", "", ask[:need.start()])
            if re.search(r"\bhave\b|\bhold\b|\bable\b|authori[sz]|eligib|right|permit", before) \
                    or re.search(r"\bor (are|have|hold|can|do|does|will|would|is) (?!.*(requir|need|sponsor))", ask):
                return None
            # Support with a visa, not support of any kind.
            if has(r"\b(support|assist\w*|help|benefit|other)\b") and not has(r"immigration|visa|authori[sz]|eligib"):
                return None
            if has(r"\bother (support|assistance|help)\b(?! (to|for|in order)\b)"):
                return None
            if not sponsor:
                return sponsor
            if not has(r"sponsor|immigration") and has(r"student|transfer|renew|chang|exten"):
                return None  # you may need a visa, but this kind of paperwork?
            if has(r"continue sponsor(?!.*future)|green ?card sponsor|sponsor\w* (for|of) (a |your )?(green|permanent)"):
                return None
            # needs_sponsorship means now or later. A question about only one of them needs more.
            if has(r"\b(years?|months?)\b"):
                return now or None
            if later:
                return True
            if has(r"\bnow\b|current(ly)?\b|immediate|to begin|to start|at this time|present(ly)?\b|this (summer|internship)"):
                return None if now is False and has(r"\bopt\b|\bcpt\b|\bf-?1\b") else now
            return now or None
        if has(r"\bcpt\b|\bopt\b"):
            uses = has(r"\byou (currently |presently |now )?(require|need|on|in|hold|have|using|use|under|working under)\b")
            just_any = has(r"authori[sz]ation") and not has(r"temporary|\bunder\b|require|need")
            return False if (citizen or green) and uses and not just_any and understood(ask, ON_VISA | known) else None
        if has(r"citizen|permanent resident|green ?card|refugee|asylee|\bu\.?s\.? persons?\b|protected individual"):
            if has(r"\bproof|verif"):
                if not understood(ask, STATUS | MAY_WORK | {"citizenship"} | known):
                    return None
                return (True if authorized and has(r"right|authori[sz]|eligib") else None) if has(r"\bor\b") else citizen
            return self._status_listed(ask)
        return self._may_work(ask, known)

    def _status_listed(self, ask: str) -> bool | None:
        """"Are you a U.S. citizen, green card holder or refugee?" is true when any one of them is."""
        _, citizen, green, person, *_ = self._facts()
        start = [m.end() for m in re.finditer(r"\bare you\b", ask)]
        if not start or re.search(r"\b(if|unless|not|non|except)\b", ask[:start[-1]]):
            return None
        text = plain(ask[start[-1]:])
        # A last choice such as "or able to obtain an export license" can only make a yes out of a no.
        text, *open_end = re.split(r"\bor (?=(?:otherwise |can you |could you |are you )?(?:eligible(?! for)|able|obtain|qualified)\b)", text)
        if any(re.search(r"\band\b|\?", tail) for tail in open_end) or not re.search(r"\bus\b|\bunited states\b", text) \
                or not understood(re.sub(r"\b120\.\d+", " ", text), STATUS):
            return None
        listed = [fact for pattern, fact in (
            (r"\b(citizens?|nationals?)\b", citizen), (r"\bpermanent residents?|green ?card", green),
            (r"refugee|asylee|asylum|protected", False if citizen or green or person is False else None),
        ) if re.search(pattern, text)]
        # Together they are what the law calls a U.S. person. 8 U.S.C. 1324b uses "protected individual" for the same list.
        if len(listed) == 3 or re.search(r"\bus persons?\b|protected individuals?.*1324b", text):
            listed = [person]
        elif "protected individual" in text:  # by some laws that includes citizens
            listed[-1] = None
        yes = True if True in listed else None if None in listed or not listed else False
        return yes if yes or not open_end else None

    def _may_work(self, ask: str, known: set[str]) -> bool | None:
        """"Are you authorized to work in the US?", with nothing added that we do not understand."""
        authorized, *_, sponsor, _ = self._facts()
        has = lambda pattern: re.search(pattern, ask) is not None
        if not understood(ask, WITH_LIMITS | known) or not has(
                r"(authori[sz]ed|eligible|permitted|entitled|right|authori[sz]ation|eligibility|authority|ability)\b.* (work|employment)\b|"
                r"\bwork authori[sz]ation|work authori[sz]ed") or has(r"(current|present|this|one) employer") \
                or (has(r"restrict|limit") and not has(r"without|unrestricted")) \
                or has(r"without (?!(any |time )?(restrict|limit))"):
            return None
        if authorized is False:
            return None if has(r"\b(or|proof|provide|submit|verif\w+|will|would)\b") else False
        # A student or visa holder may work here today, but not for anyone, forever, or full time without limits.
        plainly = understood(ask, MAY_WORK | known) and not has(r"\bwill you\b|\bwould you\b")
        return authorized if plainly or sponsor is False else None

    def _by_claims(self, f: Field, base: bool | None, known: set[str]):
        """Pick the choice whose every claim is true, and only when no other choice could be."""
        marks = {o: self._claim(o, base, known | names_in(o)) for o in f.options}
        possible = [o for o, true in marks.items() if true is not False]
        if len(possible) == 1 and marks[possible[0]]:
            return possible[0]
        none = [o for o in f.options if re.fullmatch(r"none of the above", norm(o))]
        status = [o for o in f.options if re.search(r"refugee|asylee|asylum", o, re.I)]
        return none[0] if none and status and not possible and self._facts()[3] is False else None

    def _claim(self, option: str, base: bool | None, names: set[str]) -> bool | None:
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
        later = has(r"future|at any point|\bnever\b|will require|will need")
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
            elif has(r"any employer|long[- ]term|permanent(?! resid)|indefinite|full[- ]time|\byears?\b|\bmonths?\b"):
                facts.append(authorized if sponsor is False or authorized is False else None)
            else:
                facts.append(authorized)
        if t and (len(facts) == known or not understood(t, CLAIMS | names)):  # it says something we did not understand
            facts.append(None)
        return False if False in facts else None if None in facts or not facts else True


def drop_job_dates(answers: list[Answer]) -> None:
    """Work-history sections reuse "Start date year" and friends. Do not put school dates there."""
    if any(re.search(r"^(company|employer)( name)?$|^(job )?title$", norm(a.label)) for a in answers):
        for a in answers:
            if a.source == "profile" and re.search(r"^(start|end)( date)? (month|year)$", norm(a.label)):
                a.value, a.source = None, "blank"


def as_date(text: str) -> date | None:
    """A full calendar date, or None. "May 2028" is not one, and we never make up the day."""
    for style in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(str(text).strip(), style).date()
        except ValueError:
            pass
    return None


def is_number(value) -> bool:
    return re.fullmatch(r"-?\d+(\.\d+)?", str(value).strip()) is not None


def missing(answers: list[dict]) -> list[dict]:
    """The questions you must answer before you can approve."""
    return [a for a in answers if a["required"] and a["kind"] != "file" and a["value"] in (None, "", [])]


def files_to_add(answers: list[dict]) -> str:
    """Files the form insists on, other than the résumé. You add them yourself, in the browser window."""
    return ", ".join(a["label"] for a in answers if a["required"] and a["kind"] == "file" and not a["value"])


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
    if answer["kind"] == "number" and not is_number(value):
        raise ValueError(f"{answer['label']!r} takes only a number, like 3.7")
    if answer["kind"] == "date":
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValueError(f"{answer['label']!r} needs a date like 2027-05-24") from None
    return value
