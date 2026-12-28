"""Decide the answer to each question on a form, or decide that only you can.

Rule of the module: when a question is not clearly one we know, return nothing.
A blank gets shown to you. A wrong guess goes out under your name.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

NON_US = re.compile(
    r"\b(uk|united kingdom|england|canad\w*|eu|europe\w*|european union|german\w*|france|french|ireland|irish|india\w*|"
    r"singapore\w*|austral\w*|japan\w*|china|chinese|hong kong|israel\w*|netherlands|dutch|switzerland|swiss|poland|"
    r"spain|mexic\w*|brazil\w*|korea\w*|taiwan\w*|sweden|denmark|norway|new zealand|philippines)\b", re.I)
# Only used on locations, after US states have been ruled out ("Dublin, OH" is in the US).
NON_US_CITY = re.compile(
    r"\b(london|toronto|vancouver|montreal|ottawa|waterloo|calgary|dublin|paris|berlin|munich|amsterdam|zurich|madrid|"
    r"barcelona|warsaw|krakow|stockholm|copenhagen|lisbon|milan|tokyo|seoul|beijing|shanghai|shenzhen|taipei|sydney|"
    r"melbourne|bangalore|bengaluru|hyderabad|mumbai|delhi|pune|chennai|gurgaon|tel aviv|dubai|sao paulo)\b", re.I)
US_STATES = ("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC "
             "ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY").split()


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


def is_us(location: str) -> bool | None:
    """True or False when the location says so, None when it does not."""
    if not location or not location.strip():
        return None
    if re.search(r"\b(united states|usa|u\.s\.a?\.?|us)\b", location, re.I):
        return True
    if re.search(rf",\s*({'|'.join(US_STATES)})\b", location):
        return True
    if NON_US.search(location) or NON_US_CITY.search(location):
        return False
    return None


def choose(options: list[str], value) -> str | None:
    """The one option that means `value`, or None when that is not certain."""
    wanted = value if isinstance(value, list) else [value]
    by_norm: dict[str, list[str]] = {}
    for option in options:
        by_norm.setdefault(norm(option), []).append(option)
    for want in wanted:
        if isinstance(want, bool):
            word = "yes" if want else "no"
            exact = by_norm.get(word)
            # "Yes, I am a citizen" and "Yes, on a visa" together are not a yes/no question.
            hits = exact or [o for o in options if re.match(rf"{word}\b", norm(o))]
        else:
            hits = by_norm.get(norm(str(want)), [])
        if len(hits) == 1:
            return hits[0]
    return None


class Resolver:
    def __init__(self, profile: dict, custom: list[dict], saved: dict[str, str | list[str]],
                 company: str, location: str = ""):
        self.p = {name: profile.get(name) or {} for name in
                  ("identity", "work", "education", "availability", "self_id")}
        self.past = profile.get("past_employers") or []
        self.how_heard = profile.get("how_heard") or []
        self.custom, self.saved, self.company, self.location = custom, saved, company, location

    # -- public ---------------------------------------------------------------
    def answer(self, f: Field) -> Answer:
        def made(value, source):
            return Answer(f.key, f.label, f.kind, f.required, f.options, value, source)

        if f.kind == "file":
            # Files are named here and attached only after you approve.
            is_resume = re.search(r"\b(resume|cv|curriculum vitae)\b", norm(f.label).replace("é", "e"))
            return made("résumé", "profile") if is_resume else made(None, "blank")

        # Your own words win over the built-in rules. Company-specific beats general.
        for scope in (f"{self.company.lower()}|{norm(f.label)}", f"*|{norm(f.label)}"):
            if scope in self.saved and (value := self._fit(f, self.saved[scope])) is not None:
                return made(value, "saved")
        for entry in self.custom:
            if entry.get("company") and entry["company"].lower() != self.company.lower():
                continue
            if re.search(entry["match"], f.label, re.I):
                raw = entry["answer"]
                raw = raw.replace("{company}", self.company) if isinstance(raw, str) else raw
                if (value := self._fit(f, raw)) is not None:
                    return made(value, "answers.yaml")
        # A lone tick box is a consent or a statement of fact. That is never ours to give.
        if f.kind != "checkbox" and (value := self._fit(f, self._known(norm(f.label), f))) is not None:
            return made(value, "profile")
        return made(None, "blank")

    # -- shaping --------------------------------------------------------------
    def _fit(self, f: Field, raw):
        """Turn a raw answer into something this control accepts, else None."""
        if raw is None or raw == "" or raw == []:
            return None
        if f.kind == "checkbox":
            return "yes" if raw is True or norm(str(raw)) in ("yes", "true") else None
        if f.kind == "checkboxes":
            hit = choose(f.options, raw)
            return [hit] if hit else None
        if f.kind in ("select", "radio", "buttons") or (f.kind == "combobox" and f.options):
            return choose(f.options, raw)
        first = raw[0] if isinstance(raw, list) else raw
        if isinstance(first, bool):
            return "Yes" if first else "No"
        return str(first)

    # -- built-in knowledge ---------------------------------------------------
    def _known(self, q: str, f: Field):
        ident, work, edu, avail, self_id = (self.p[k] for k in
                                            ("identity", "work", "education", "availability", "self_id"))
        has = lambda pattern: re.search(pattern, q) is not None
        short = len(q.split()) <= 6

        # Work eligibility. Checked first, and only ever about the United States.
        if has(r"sponsor|visa|authori[sz]|eligible to work|right to work|citizen|work permit|u\.?s\.? person"):
            return self._eligibility(q)

        if has(r"\b(18|eighteen)\b.*(year|age|older)|at least 18"):
            return None if has(r"\bunder\b|younger") else work.get("over_18")

        # Voluntary self-identification.
        if has(r"^(gender|gender identity|what is your gender|sex)$"):
            return self_id.get("gender")
        if has(r"hispanic|latino") and short:
            return self_id.get("hispanic")
        if has(r"^(race|ethnicity|race ethnicity|race/ethnicity|please identify your race)$"):
            return self_id.get("race")
        if has(r"veteran status|protected veteran") and len(q.split()) <= 10:
            return self_id.get("veteran")
        if has(r"disability status|have a disability") and len(q.split()) <= 10:
            return self_id.get("disability")

        # Anything asking about someone else is not about you.
        if has(r"relative|family|friend|referr|emergency|manager|supervisor|reference|spouse|parent"):
            return None

        # Identity. Short labels only, so "name a project you are proud of" never matches.
        if short:
            full = " ".join(x for x in (ident.get("first_name"), ident.get("last_name")) if x)
            for pattern, value in (
                (r"^(legal )?first name( legal)?$|^given name$", ident.get("first_name")),
                (r"^(legal )?last name( legal)?$|^(surname|family name)$", ident.get("last_name")),
                (r"^preferred (first )?name$", ident.get("preferred_name")),
                (r"^(your |legal )?(full )?name$|^full legal name$", full),
                (r"^(your )?e-?mail( address)?$", ident.get("email")),
                (r"^(your )?(phone|mobile|cell)( phone)?( number)?$", ident.get("phone")),
                (r"^(your )?linkedin( profile)?( url| link)?$", ident.get("linkedin")),
                (r"^(your )?github( profile)?( url| link)?$", ident.get("github")),
                (r"^(personal |your )?(website|portfolio)( url| link)?$", ident.get("website")),
                (r"^(street )?address( line 1)?$|^street$", ident.get("street")),
                (r"^(current )?city$", ident.get("city")),
                (r"^(current )?state$", [x for x in (ident.get("state"), ident.get("state_code")) if x]),
                (r"^(current )?(zip|postal)( ?code)?$|^zip/postal code$", ident.get("zip")),
                (r"^country( of residence)?$", [ident.get("country"), "United States", "United States of America",
                                                "USA", "US"] if ident.get("country") == "United States"
                                               else ident.get("country")),
                (r"^(current )?location( city)?$|^where are you (currently )?(located|based)$",
                 ", ".join(x for x in (ident.get("city"), ident.get("state")) if x)),
            ):
                if has(pattern):
                    return str(value) if isinstance(value, int) and not isinstance(value, bool) else value

        # Education.
        if short and has(r"^(school|university|college|school name|university name|current (school|university))$"
                         r"|^(which|what) (school|university|college)") \
                or has(r"^what is (the name of )?your (current )?(school|university|college)$"):
            return edu.get("school")
        if short and has(r"^(degree|degree type|current degree)$"):
            return edu.get("degree")
        if short and has(r"^(major|discipline|field of study|major s|area of study)$"):
            return edu.get("major")
        if has(r"\bgpa\b|grade point") and not has(r"high school|\bsat\b|major gpa|at least|above|minimum"):
            return edu.get("gpa")
        if has(r"graduat") and has(r"when|date|expected|anticipated|month|year"):
            if has(r"high school|\bare you\b|\bdo you\b|\bwill you\b|between"):
                return None
            if has(r"\bmonth\b") and not has(r"\byear\b"):
                return edu.get("graduation_month")
            if has(r"\byear\b") and not has(r"\bmonth\b"):
                return edu.get("graduation_year")
            return edu.get("graduation")
        for part, pattern in (("graduation", r"^end( date)? "), ("start", r"^start( date)? ")):
            if short and has(pattern + r"month$"):
                return edu.get(f"{part}_month")
            if short and has(pattern + r"year$"):
                return edu.get(f"{part}_year")

        # Logistics.
        if has(r"how did you (first )?(hear|find|learn)|where did you (first )?hear"):
            return self.how_heard
        if short and has(r"(earliest|available|preferred) start date|when can you start"):
            return avail.get("start_date")
        if has(r"willing to relocate|open to relocat|able to relocate") and not has(r"\bnot\b|\bunable\b| and "):
            return avail.get("relocate")
        if self.past and (m := re.search(r"^(?:have|were|did) you (?:(?:previously|ever|been) )*(?:employed|worked|work) "
                                         r"(?:(?:by|at|for|with|here) ?)+(.*)$", q)):
            return self._worked_here(m[1].strip())
        return None

    def _eligibility(self, q: str):
        work = self.p["work"]
        has = lambda pattern: re.search(pattern, q) is not None
        if NON_US.search(q):
            return None
        names_us = has(r"\bu\.?s\.?a?\b|united states|america")
        if not names_us and is_us(self.location) is False:
            return None
        # "the country where this job is located" is only safe when we know where that is.
        if not names_us and has(r"country|locat|region") and is_us(self.location) is not True:
            return None
        if has(r"\b(not|unable|cannot|can't|unauthori[sz]ed|lack)\b") and not has(r"without"):
            return None
        authorized, sponsor, citizen = (work.get(k) for k in ("us_authorized", "needs_sponsorship", "us_citizen"))
        if has(r"sponsor|\bvisa\b"):
            if has(r"without.*(sponsor|visa)"):
                return None if authorized is None or sponsor is None else authorized and not sponsor
            # "sponsorship for employment visa status" is a yes/no question; "your visa status" is not.
            if has(r"which|what|type of|if (yes|so)|\bhold\b") or (has(r"status") and not has(r"requir|need")):
                return None
            return sponsor if has(r"requir|need") else None
        if has(r"\bu\.?s\.? person|citizen"):
            if has(r"which|what|country of|list|dual"):
                return None
            # A citizen satisfies "citizen or permanent resident" and "U.S. person" too.
            return True if citizen else (False if citizen is False and has(r"^are you an? u\.?s\.? citizen$") else None)
        if has(r"which|what|describe|explain|status"):
            return None
        return authorized

    def _worked_here(self, place: str):
        """Only the plain question. "A competitor of", "or its affiliates" and the like are yours to judge."""
        company = norm(self.company)
        if not company or place not in ("", "us", "this company", "our company", company, f"{company} before"):
            return None
        # A partial overlap ("Initech" vs "Initech Capital") is a yes-or-no only you can settle.
        if any(company in name or name in company for name in map(norm, self.past)):
            return None
        return False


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
    return value
