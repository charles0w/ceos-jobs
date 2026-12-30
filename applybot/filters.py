"""What a job's title and place say about it. Tuned on 52,000 real postings (December 2026).

Rule of the module: when the text does not say, keep the job. You see it before anything is sent.
"""
from __future__ import annotations

import functools
import itertools
import re

from .answers import is_us

INTERN = re.compile(
    r"\bintern(ship)?s?\b|\bco-?\s?ops?\b|\bsummer analyst\b|\bstudent (researcher|engineer|developer)\b", re.I)
NOT_A_ROLE = re.compile(r"recruiter|\bintern(ship)? program (manager|coordinator|lead|specialist)", re.I)
NEW_GRAD = re.compile(r"new.?grad|graduates?\b|entry.?level|full.?time", re.I)

# What each feed category looks like in a title, for company boards, which have no categories.
FIELDS = {
    "Software": (
        r"software|\bswe\b|developer|(web|app|applications?|game|mobile|platform|java|agent\w*) develop|"
        r"programm(er|ing)|full.?stack|front.?end|back.?end|\bios\b|android|\bweb\b|dev ?ops|\bsre\b|reliability|"
        r"infrastructure|cloud|cyber|security|computer science|computing|information technology|\bit\b|"
        r"member of technical staff|\bmts\b|compiler|firmware|embedded|middleware|distributed systems|robot|"
        r"automation|forward.deployed|(solutions?|platform|product|systems?|integration) engineer|systems? (admin|"
        r"develop)|linux|java\b|salesforce"),
    "AI/ML/Data": (
        r"\bai\b|\bml\b|\bnlp\b|\bllms?\b|machine learning|deep learning|reinforcement learning|natural language|"
        r"artificial intelligence|\bdata\b|analytics|business intelligence|statistic|computer vision|perception|"
        r"\bslam\b|foundation models?|inference|speech|decision scien|computational|bioinformatic|autonomy|"
        r"scientist|researcher|research (scien|engineer|intern)"),
    "Quant": (
        r"quant|\btrad(er|ing)\b|\bstrats?\b|algorithmic|systematic|arbitrage|risk model"),
    "Hardware": (
        r"hardware|electrical|electronic|mechanical|mechatronic|\bfpga\b|\basic\b|\brf\b|silicon|circuit|\bpcba?\b|"
        r"\bvlsi\b|analog|firmware|embedded|manufacturing|aerospace|avionic|robot|verification|physical design"),
    "Product": (
        r"product (manage|design|own|intern|analyst|operation|strateg)|\bapm\b|program manage|\bux\b|\bui\b"),
}
FIELD_NAMES = {"Software Engineering": "Software", "Data Science, AI & Machine Learning": "AI/ML/Data",
               "Quantitative Finance": "Quant", "Hardware Engineering": "Hardware", "Product Management": "Product"}
# "Engineering Intern" is kept unless the title names another kind of engineering.
BROAD = re.compile(r"engineer|\btechnolog|\btechnical\b|\br ?& ?d\b", re.I)
OTHER_FIELD = re.compile(
    r"mechanical|electrical|electronic|civil|structur|chemical|material|manufactur|industrial|environment|geotech|"
    r"aerospace|propulsion|avionic|biomedical|process|facilit|construction|transport|water|roadway|bridge|highway|"
    r"hvac|thermal|optic|power|nuclear|mining|petroleum|packag|quality|hardware|\brf\b|analog|silicon|circuit|"
    r"\basic\b|\bfpga\b|\bsales\b|marketing|supply|\bland\b|traffic|\bfield\b|\btest\b|acoust|laser|weld|\bplant\b|"
    r"production|utilit|product manage|program manage", re.I)

SEASONS = {"spring": "spring", "summer": "summer", "fall": "fall", "autumn": "fall", "winter": "winter"}
# The seasons an internship starting in each month could be called.
MONTHS = {"jan": "winter spring", "feb": "winter spring", "mar": "spring", "apr": "spring summer", "may": "summer",
          "jun": "summer", "jul": "summer", "aug": "fall", "sep": "fall", "oct": "fall", "nov": "fall winter",
          "dec": "winter"}
MONTH = (
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?)\b")
GRADUATION = re.compile(
    r"\([^)]*\bgrad[^)]*\)|class of 20\d\d|20\d\d (new )?grad\w*|graduating (in )?(\w+ )?20\d\d", re.I)

DEGREES = {
    "PhD": r"\bph\.?\s?d\b|doctora",
    "MBA": r"\bmba\b",
    # On their own MS and MA are also states, and BA a business analyst. Those need another degree beside them.
    "Master's": r"\bmaster'?s\b|\bmaster (degree|student|thesis)|\bmsc\b|\bm\.s\b|\(msc?\b|/\s?msc?\b|/\s?ma/|"
                r"\bmsc?(/|,? or ph)|\bma/ph",
    "Bachelor's": r"bachelor|undergrad|\bbsc?\b|\bb\.(s|a)\b|/\s?ba\b|\bba/",
}
DEGREE_NAMES = ("Associate's", *DEGREES)
ANY_DEGREE = re.compile(r"\b(all|any) (degree|level)", re.I)

US = re.compile(
    r"\b(alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|hawaii|idaho|illinois|"
    r"indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|"
    r"montana|nebraska|nevada|new hampshire|new jersey|new mexico|new york|north carolina|north dakota|ohio|"
    r"oklahoma|oregon|pennsylvania|rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|virginia|"
    r"washington|wisconsin|wyoming|nyc|san francisco|bay area|los angeles|chicago|boston|seattle|austin|palo alto|"
    r"mountain view|sunnyvale|san jose|san diego|santa clara|menlo park|redwood city|atlanta|denver|philadelphia|"
    r"pittsburgh|houston|dallas|miami|indianapolis)\b|\bu\.s\.", re.I)
ABROAD = re.compile(
    r"\b(belgium|brussels|ghent|antwerp|colombia|bogot[aá]|medell[ií]n|peru|lima|argentina|buenos aires|chile|"
    r"santiago|brasil|s[aã]o paulo|vietnam|ho chi minh|hanoi|thailand|bangkok|malaysia|kuala lumpur|indonesia|"
    r"jakarta|finland|helsinki|austria|vienna|hungary|budapest|romania|bucharest|bulgaria|sofia|serbia|belgrade|"
    r"ukraine|kyiv|greece|athens|portugal|italy|turkey|istanbul|egypt|cairo|nigeria|lagos|kenya|nairobi|"
    r"south africa|cape town|johannesburg|lebanon|jordan|saudi|riyadh|qatar|uae|united arab emirates|pakistan|"
    r"bangladesh|armenia|yerevan|tbilisi|estonia|tallinn|latvia|lithuania|vilnius|czech\w*|prague|slovakia|"
    r"slovenia|croatia|luxembourg|malta|cyprus|costa rica|uruguay|kazakhstan|scotland|wales|edinburgh|"
    r"country [a-z]{2}|emea|apac|latam|ontario|quebec|british columbia|alberta|manitoba|nova scotia|kitchener|"
    r"edmonton|zürich|wroc[lł]aw|stuttgart|hamburg|frankfurt|abu dhabi|baku|auckland|manila|jaipur|nepal|russia|"
    r"moscow|t[uü]rkiye|guatemala|jamaica|kuwait|panama|el salvador|latin america|albania|algeria|andorra|angola|"
    r"azerbaijan|bahrain|belarus|bolivia|bosnia\w*|botswana|cambodia|cameroon|cuba|dominican republic|ecuador|ethiopia|"
    r"faroe islands|fiji|ghana|gibraltar|greenland|guernsey|haiti|honduras|iceland|iran|iraq|isle of man|ivory coast|"
    r"kosovo|kyrgyzstan|laos|libya|liechtenstein|macau|macedonia|madagascar|mauritius|moldova|monaco|mongolia|"
    r"montenegro|morocco|mozambique|myanmar|namibia|nicaragua|oman|paraguay|rwanda|senegal|sri lanka|sudan|syria|"
    r"tajikistan|tanzania|trinidad|tunisia|turkmenistan|uganda|uzbekistan|venezuela|yemen|zambia|zimbabwe|reykjav[ií]k|"
    r"oslo|osaka|lyon|cologne|guadalajara)\b|,\s*(ON|BC|QC|AB|MB|NS|NB|SK|"
    r"NL|NZ)\b", re.I)
# In "Toronto, CA" and "Munich, BY, DE" the letters are countries, not California and Delaware.
COUNTRY_CODE = re.compile(
    r"\b(toronto|vancouver|montreal|ottawa|calgary|waterloo)(,[^,]+)?,\s*CA\b|"
    r"\b(berlin|munich|hamburg|frankfurt)(,[^,]+)?,\s*DE\b|"
    r"\b(bangalore|bengaluru|hyderabad|mumbai|pune|chennai|gurgaon|noida|new delhi)(,[^,]+)?,\s*IN\b|\btel aviv\b", re.I)


def in_us(place: str) -> bool | None:
    """True or False when the text says so, None when it does not. Any US choice in a list counts."""
    known = [_one_in_us(p) for p in re.split(r"[;|/]| or | and ", place) if p.strip()]
    return True if True in known else False if False in known else None


def _one_in_us(place: str) -> bool | None:
    if COUNTRY_CODE.search(place):
        return False
    if is_us(place):
        return True
    if re.search(r",\s*(canada|mexico|uk|united kingdom|ireland|germany|france|india|australia)\s*$", place, re.I):
        return False
    if US.search(place):  # before is_us says no: it takes "Indiana" for India and "New Mexico" for Mexico
        return True
    return False if ABROAD.search(place) else is_us(place)


def right_season(title: str, term: str) -> bool:
    """False when the title names a season or year, and `term` is not among them."""
    words = lambda text: re.findall(r"\b(20\d\d|spring|summer|fall|autumn|winter)\b", text.lower())
    want_season = next((SEASONS[w] for w in words(term) if w in SEASONS), None)
    want_year = next((w for w in words(term) if w.isdigit()), None)
    text = GRADUATION.sub(" ", title)
    text = re.sub(r"\b(20\d\d) ?[-/–] ?(\d\d)\b", r"\1 20\2", text)  # 2026-27
    text = re.sub(r"['’](\d\d)\b", r"20\1", text)                    # '27
    said = words(text)
    years = [w for w in said if w.isdigit()]
    if want_year and years and want_year not in years:
        return False
    seasons = False
    for i, word in enumerate(said):
        if word in SEASONS:
            seasons = True
            # Its years are the next ones named, or else the one before: "Fall 2027, Spring/Summer 2028".
            after = list(itertools.dropwhile(lambda w: w in SEASONS, said[i:]))
            its = list(itertools.takewhile(str.isdigit, after)) or [w for w in said[:i] if w.isdigit()][-1:]
            if want_season in (None, SEASONS[word]) and (not want_year or not its or want_year in its):
                return True
    if seasons:
        return False
    # "(May - December 2027)" starts in May.
    if want_season and (m := re.search(rf"{MONTH}[^,;)]{{0,25}}20\d\d|20\d\d {MONTH}", text, re.I)):
        return want_season in MONTHS[(m[1] or m[2])[:3].lower()].split()
    return True


def states_season(title: str) -> bool:
    """Whether the title says when. One that does not is right for any year."""
    return not (right_season(title, "Summer 1900") and right_season(title, "Winter 1900"))


def _spelled(text: str, names) -> str:
    """The feed's spelling: "bachelors" and "Bachelor" are both "Bachelor's"."""
    plain = lambda t: re.sub(r"[^a-z]|s$", "", t.lower())
    return next((name for name in names if plain(name) == plain(text)), text)


@functools.cache  # asked for every row of the feed
def degree_name(text: str) -> str:
    return _spelled(text, DEGREE_NAMES)


@functools.cache
def category_name(text: str) -> str:
    name = _spelled(text, (*FIELDS, *FIELD_NAMES))
    return FIELD_NAMES.get(name, name)


def right_degree(title: str, degree: str) -> bool:
    """False when the title asks for other degrees and not yours."""
    title = title.replace("’", "'")
    asked = {name for name, pattern in DEGREES.items() if re.search(pattern, title, re.I)}
    return not asked or bool(ANY_DEGREE.search(title)) or degree_name(degree) not in DEGREES or degree_name(degree) in asked


def right_field(title: str, categories: list[str]) -> bool:
    chosen = {category_name(c) for c in categories}
    if not chosen:
        return False
    if any(name in chosen and re.search(pattern, title, re.I) for name, pattern in FIELDS.items()):
        return True
    return bool(BROAD.search(title)) and not OTHER_FIELD.search(title)


def is_internship(item: dict, term: str) -> bool:
    title = GRADUATION.sub(" ", item["title"])
    if NOT_A_ROLE.search(title):
        return False
    if INTERN.search(title) or re.search(r"\bintern(ship)?\b|\bco-?op\b", item.get("type") or "", re.I):
        return True
    # "Flight Software Associate (Summer 2027)"
    named = term.strip() and re.search(r"\s+".join(map(re.escape, term.split())), title, re.I)
    return bool(named) and not NEW_GRAD.search(title)
