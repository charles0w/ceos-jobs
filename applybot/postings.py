"""The text of a job posting, and the sentences in it about who can apply.

They are shown word for word. No job is hidden, skipped or judged by them: a rule that reads a sentence wrong would
do that where nobody sees it. Checked by hand on 110 real postings the rules had not been tuned on, almost every quote
was right and about one sentence in ten was missed."""
from __future__ import annotations

import re
from html import unescape
from html.parser import HTMLParser
from urllib.parse import quote

from . import finder
from .net import fetch

MOST = 100_000   # characters kept of a posting. The longest of 3,772 had 24,000
LONGEST = 1500   # characters in a sentence. More is not one
BLOCKS = set("address article aside blockquote br dd div dl dt figure footer h1 h2 h3 h4 h5 h6 header hr li main ol p pre "
             "section table td th tr ul".split())
# Zero-width characters, and half characters, which can't be saved: a site may cut a text off inside an emoji.
UNPRINTED = re.compile("[\u200b\u200c\u200d\u2060\ufeff\ud800-\udfff]")
UNSEEN = {"script", "style", "title", "template"}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.unseen = [], 0

    def handle_starttag(self, tag, attrs):
        self.unseen += tag in UNSEEN
        if tag in BLOCKS and self.out[-1:] != ["\n- "]:  # a paragraph inside a list item starts no new line
            self.out.append("\n- " if tag == "li" else "\n")

    def handle_endtag(self, tag):
        self.unseen -= tag in UNSEEN and self.unseen > 0
        if tag in BLOCKS:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.unseen:
            self.out.append(re.sub(r"\s+", " ", data))


def plain(html: str) -> str:
    """What a browser would show of `html`, one line for each paragraph and list item."""
    parser = _Text()
    parser.feed(html)
    parser.close()
    return tidy("".join(parser.out))


def tidy(text: str) -> str:
    lines = [re.sub(r"\s+", " ", UNPRINTED.sub("", line)).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line.strip("-•*· "))[:MOST]


def read(job: dict) -> str:
    """The posting's text from the site's public list of jobs, or "" when it is not on it. One request."""
    ats, board, job_id = job["ats"], job["board"], job["job_id"]
    finder._take_turn(ats)
    url = finder._board_url(ats, board)
    if ats == "greenhouse":
        found, _ = fetch(f"{url}/{quote(job_id, safe='')}")
        return plain(unescape(found.get("content") or ""))  # the HTML comes escaped once more
    if ats == "lever":
        found, _ = fetch(url.replace("?", f"/{quote(job_id, safe='')}?"))
        lists = "".join(f"<h3>{part.get('text')}</h3><ul>{part.get('content')}</ul>" for part in found.get("lists") or [])
        return plain(f"{found.get('description') or ''}{lists}{found.get('additional') or ''}")
    board, _ = fetch(url)  # Ashby has no address for one job
    return next((plain(j.get("descriptionHtml") or "") for j in board["jobs"] if j.get("id") == job_id), "")


# -- who can apply ---------------------------------------------------------------

US = r"(?:\bU\.? ?S\.?(?: ?A\.?)?(?!\w)|\bunited states|\bamerican\b|\bcanadian\b)"
MONTH = r"(?:jan|feb|mar|apr|may|june?|july?|aug|sept?|oct|nov|dec)[a-z]*\.?"
YEAR = r"20(?:2\d|3\d)"
DEGREE = (r"(?:\bbachelor'?s?\b|\bmaster'?s (?:degree|student|or|in|and)\b|\bmaster's\b|\bLLB\b|\bundergrad in\b"
          r"|\bph\.? ?d\b|\bdoctora\w+|\bdiploma\b|\bGED\b|\bMBA\b(?! intern)"
          r"|\b(?-i:B\.?S\.?c?|M\.?S\.?c?|B\.?A\.?|M\.?Eng|B\.?Eng)(?=[\s/,.]+(?:(?i:degree|or|and|in|student)\b|(?-i:MS|M\.S|BA|MA|PhD|Ph\.D)))"
          r"|\bdegrees?\b)")
LIMIT = r"\b(?:up to|no more than|not more than|maximum of|at most|limited to|only)(?: \w+){0,3}? (?:one|two|three|four|five|a single|\d+)"
DATE = rf"(?:{MONTH} \d{{1,2}}(?:st|nd|rd|th)?|\d{{1,2}}(?:st|nd|rd|th)? {MONTH}|(?:0?[1-9]|1[0-2])/\d{{1,2}}(?:/\d+)?)"
STUDENT = r"(?:freshm[ae]n|sophomores?|juniors?|seniors?)"

# Each topic: what a sentence about it says, and what makes it about something else after all.
TOPICS = (
    ("Using AI to apply", (
        r"^(?=.*\b(AI|artificial intelligence|chat ?gpt|LLMs?|large language models?|chatbots?)\b)"
        r"(?=.*\b(candidates?|applicants?|(?:your|job|the) applications?|application (?:process|materials)|interview\w*|(?:technical|completing) assessments?|"
        r"cover letters?|essays?|resumes?|submi(?:ssions?|tted)|written (?:by|with))\b)"
        r"(?=.*\b(not|never|prohibit\w*|forbid\w*|permitted|allowed|welcome to|encourage\w* to use|refrain|appropriate\w*|acceptable|"
        r"disclose|disqualif\w*|own (?:words|work)|without|policy|(?:may|can|plan to) use)\b)",),
     r"\bwe (may |might |also )?(use|rely|leverage)\b|\bopt(ing)? out\b|\b(talent|curious|ideal candidate)\b"),
    ("How many roles", (
        rf"^(?=.*\b(appl(?:y|ying|icants?|ications?)|candidates?|submit|considered)\b).*{LIMIT} (?:\w+ ){{0,2}}(applications?|roles?|positions?|jobs?|openings?|requisitions?)\b",
        r"\bapply(?: to \w+ \w+)? (?:only )?once\b(?! (?:the|you|we|it|your)\b)", r"\bonly apply once\b",
        r"\bwaiting period\b.{0,60}\b(candidate|appl)|\b(re-?apply|reconsider)\w*\b.{0,60}\b(days|months|year)\b"),
     r"\bper (day|week|month)\b"),
    ("Deadline", (
        rf"\b(applications?|apply|posting|position|role|window|deadline)\b.{{0,80}}\b(by|before|until|through|on|is|close[sd]?|closing|due|deadline|accepted)\b.{{0,40}}\b{DATE}\b",
        rf"\b(open|accept\w*|appl\w+)\b.{{0,30}}\b(until|through|by)\b.{{0,20}}\b{DATE}\b", rf"\bdeadline\b.{{0,60}}\b{DATE}\b",
        r"\bapplications?\b.{0,60}\b(rolling|ongoing)\b", r"\bapplications?\b.{0,60}\bopen until\b",
        r"\bapplication (window|deadline|period)\b.{0,60}\b(close|end|within|days)",
        r"\b(late applications|applications? .{0,40}deadline|close (?:our |the )?(?:applications?|posting))\b"), ""),
    ("Visa or work permit", (
        r"\b(visas?|immigration|employment|work authori[sz]ation)\b.{0,60}\bsponsor",
        r"\bsponsor\w*\b.{0,80}\b(visas?|immigration|work (?:authori[sz]ation|permit)|employment)\b",
        r"\bsponsorship\b.{0,40}\b(not|unable|unavailable|available|offered|provided|now or)\b",
        r"\b(does not|do not|don't|will not|won't|unable to|not able to|without|require|cannot|can't) (?:\w+ ){0,3}sponsor|\bnot sponsoring\b",
        r"\b(authori[sz]ed|eligible|eligibility|authori[sz]ation|right|permitted) (?:to|for) (?:legally )?(?:work|be employed|employment)\b",
        r"\bwork permit\b|\binternational students?\b|\b(?-i:H-?1-?B|J-1|F-1)\b",
        r"^(?=.*\b(?-i:OPT|CPT)\b)(?=.*\b(students?|visas?|transfers?|sponsor\w*|authori[sz]\w+|university)\b)",
        r"\b(support|provide|secure|consider|require|need)\w*\b.{0,40}\bvisas?\b"),
     r"\b(mastercard|scpi|pyvisa)\b|\bcompany[- ]sponsored\b"
     r"|\bI-9\b|\be-?verify\b|\bverif(?:y|ied|ication)\b|\bprior authori|\bevents?\b|\bget right to\b|\bveterans?\b"),
    ("Citizenship or clearance", (
        rf"{US} ?(?:citizens?(?:hip)?|persons?|nationals|national(?=[,.;)]| or| \())\b",
        rf"\bcitizens?(?:hip)?\b.{{0,40}}({US}|required|permanent residen)",
        r"\b(security|secret|TS|SCI|DoD|government|polygraph)\b\W{0,3}(?:\w+\W+)?clearance\b", r"\bclearance\b.{0,20}\beligib",
        r"\b(obtain|hold|active|eligib\w*)\b.{0,40}\bclearance\b",
        r"\bcitizenship\b.{0,40}\b(requirement|mandatory)",
        r"\bineligible\b.*\bcitizenship\b",
        r"\baccess to\b.*\b(ITAR|traffic in arms)\b",
        r"\b(foreign nationals?|lawful permanent residents?|permanent residency)\b",
        r"\bexport[- ](control|law|licen|regulation|administration)\w*\b.*\b(contingent|eligib\w*|must|require[sd]?|ability|able|person|only)\b",
        r"\b(contingent|eligib\w*|must|require[sd]?|able|ability)\b.*\bexport[- ](control|law|licen|regulation|administration)"),
     r"\bE-?Verify\b|\bfacility clearance\b"),
    ("Year of study or graduation", (
        rf"\bgraduat\w+\b.{{0,60}}\b({YEAR}|within (?:one|a|\d+)|dates?)\b", rf"\b{YEAR}\b.{{0,20}}\bgraduat(?:es?|ion|ing)\b", rf"\bclass of {YEAR}",
        rf"\b(rising|current|college) (?:\w+ )?{STUDENT}\b(?! \w+ (?:engineer|manager))",
        rf"\b(currently|are|be) (?:at least )?an? (?:\w+ )?{STUDENT}\b(?= (?:in|at|student|year|standing)\b)",
        rf"\b{STUDENT}[- ]level undergrad",
        rf"\b{STUDENT}\b(?:-level)?(?: or| and|,| level)+ ?(?:\w+[- ])?({STUDENT}|undergrad\w*|post-graduate)\b",
        rf"\b{STUDENT} (?:year|standing)\b",
        r"\b(penultimate|final|second|third|fourth|first|last)[- ]year\b.{0,40}\b(stud|degree|university|college|undergrad)",
        r"\b(return(?:ing)?|go(?:ing)? back) to (?:school|university|college|studies|your studies)\b|\b(semester|quarter)s?\b.{0,20}\b(remaining|left)\b",
        r"\brecent(?:ly)? grad(?:uate)?s?\b", r"\b(currently|actively|active|must be|you are|you're|proof of) (?:an? )?(?:\w+ )?enrol+(?:ed|ment)\b",
        r"^\W*(currently |must be |you must be )?enrol+(?:ed|ment) (?:in|at|full|part)\b",
        r"\b(an?|current|motivated|college|university) (?:\w+ )?(undergraduate|graduate|college|university|master'?s|phd|full-time) (?:student|intern)s?\b",
        r"\bstudents? (?:in|majoring)\b",
        r"\b(undergrad\w*|college|university|graduate|MS|PhD) students? (?:already|only|for)\b",
        r"\bpost-?graduate (?:student|intern)|\bgraduate-level\b",
        r"\b(current|seeking an?) (?:\w+ ){0,3}(?:under)?graduate student"),
     r"\bpast interns\b|\bupon graduation\b"),
    ("Degree", (DEGREE,),
     r"\b(high|some|great|certain|any|this|significant|strong|varying) degrees? of\b|\bdegrees? (?:celsius|fahrenheit|of (?:freedom|ownership|autonomy|independence))|\b360\b"
     r"|\b(tuition|founded|co-?founder|ceo|cto|our team (?:includes|is))\b|\brates?\b|\bcompensation\b|\bper hour\b"),
)
TOPICS = tuple((name, [re.compile(p, re.I) for p in yes], re.compile(no, re.I) if no else None) for name, yes, no in TOPICS)
# "We do not discriminate by citizenship" says nothing about who can apply.
FAIRNESS = re.compile(r"\b(regardless of|without regard|discriminat\w+|equal (employment )?opportunit\w+|on the basis of|arrest|accommodations?)\b", re.I)
WISH = re.compile(r"\b(preferred|preferably|preferable|a plus|plus|nice to have|bonus|advantage\w*|an asset|ideally|desired|desirable)\b", re.I)
# The heading of a list of wishes. What stands under it and does not say "must" keeps nobody out either.
WISHES = re.compile(r"^(preferred|nice|bonus|extra|even better|desired|desirable|good to have|pluses)\b|\b(preferred|desired) (qualifications|skills|experience)|stand out", re.I)
FACTS = ("Degree", "Citizenship or clearance", "Year of study or graduation")  # may be on a list of wishes
# After "U.S." or "e.g." a sentence usually goes on.
SHORT = re.compile(r"(?:\b(?:[A-Za-z]\.)+[A-Za-z]?|\b(?:Ph\.D|Inc|Corp|Ltd|Co|No|Dr|Mr|Ms|St|Sr|Jr|vs|etc|approx|dept|incl|jan|feb|mar|apr|aug|sept?|oct|nov|dec))\.$", re.I)
STARTS = re.compile(r"(We|You|This|These|The|If|Please|Applicants?|Candidates?|All|Must|Our|For|In|To|As|It|Due)\b")


def sentences(text: str) -> list[str]:
    """Whole sentences. A list item counts as one, and nothing is cut after "U.S."."""
    out = []
    for line in tidy(text).split("\n"):
        start = 0
        for m in re.finditer(r"(?<=[.!?])[\"')\]”]*\s+(?=[\"'(\[“A-Z0-9*•-])", line):
            if SHORT.search(line, max(start, m.start() - 12), m.start()) and not STARTS.match(line, m.end()):
                continue
            out.append(line[start:m.start()].strip())
            start = m.end()
        out.append(line[start:].strip())
    return [s for s in (re.sub(r"^[-•*·●▪\s]+", "", s) for s in out) if s]


def _heading(s: str) -> bool:
    """"ITAR Requirements" and "Visa Sponsorship:" announce something and say nothing."""
    words = re.findall(r"[^\W\d_][\w'.-]*", s)
    small = [w for w in words if w[0].islower() and len(w) > 3 or w in ("be", "are", "is", "not")]
    says = small or s.endswith((".", "!")) or re.search(r"\b(required|only|rolling)$|\bdegree in\b|^active\b|\d", s, re.I)
    return s.endswith(":") or len(words) < 3 or not says


def chosen(text: str, most: int = 6) -> list[tuple[str, str]]:
    """The quotes there is room for: the first of each topic, then the others, in the order of TOPICS."""
    found = quotes(text)
    nth = [sum(topic == found[i][0] for topic, _ in found[:i]) for i in range(len(found))]
    order = [name for name, *_ in TOPICS]
    best = sorted(range(len(found)), key=lambda i: (nth[i], order.index(found[i][0])))[:most]
    return [found[i] for i in sorted(best, key=lambda i: (order.index(found[i][0]), i))]


def quotes(text: str) -> list[tuple[str, str]]:
    """(topic, sentence) for every sentence about who can apply, in the order of the posting."""
    found, wish = [], False
    for whole in sentences(text):
        s = whole.replace("’", "'")
        if len(s.split()) <= 6 and WISHES.search(s) and not re.search(r"&|\band\b", s, re.I):
            wish = True
        elif _heading(s):
            wish = False
        if len(s) > LONGEST or _heading(s) or FAIRNESS.search(s):
            continue
        for name, yes, no in TOPICS:
            if wish and name in FACTS and not re.search(r"\b(must|required?|requires|applicants?|candidates?)\b", s, re.I):
                continue
            said = s
            if name == "Degree" and WISH.search(s) and not re.search(r"\b(pursuing|enrolled)\b", s, re.I):  # a wish keeps nobody out
                parts = re.sub(r"\([^()]*\)", lambda m: "" if WISH.search(m[0]) else m[0], s)
                parts = re.split(r";|(?<=\w\.) |, (?=[^,()]{0,40}\b(?:preferred|a plus)\b)", parts)
                said = " ".join(part for part in parts if not WISH.search(part) or "preferably" in part)
            if any(p.search(said) for p in yes) and not (no and no.search(said)):
                if (name, whole) not in found:
                    found.append((name, whole))
                break
    return found
