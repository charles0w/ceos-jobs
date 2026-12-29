"""What to call a company, when the shared feed and its own board may disagree.

The feed sometimes has the wrong company, and boards are often titled "Internships" or "Campus Jobs".
The name goes into your answers, so take the board's own word for who it is, and the feed's for how to write it.
"""
from __future__ import annotations

import re
import unicodedata

# At the end of a board's title these say what the page is, not whose it is.
PAGE = set("career careers job jobs board page website site portal internship internships intern interns coop coops "
           "recruiting recruitment campus opportunities program programs programme programmes".split())
# These do too, but only next to one of the above: "Acme University Jobs", but "Rice University".
BESIDE = set("university student students early emerging talent graduate summer fall spring winter external internal private "
             "corporate only invite invitation not advertised at in of our the s and".split())
# A title made up of these and the above names nobody.
NOBODY = PAGE | BESIDE | set("join community team linkedin wrapping ads north america us usa uk global us".split())
# Too common in company names for two companies to be the same because they share one.
COMMON = NOBODY | set("inc llc llp ltd corp corporation co company group holding holdings technologies technology tech lab labs "
                      "partners capital systems solutions services research management investment investments software "
                      "securities trading international american institute studio studios financial health energy ai".split())


def _words(text: str) -> list[str]:
    text = unicodedata.normalize("NFKD", text.lower().replace("co-op", "coop").replace("co/op", "coop"))
    return re.findall(r"[a-z0-9]+", "".join(c for c in text if not unicodedata.combining(c)))


def _filler(word: str, kind: set) -> bool:
    return all(w in kind or re.fullmatch(r"20\d\d", w) for w in _words(word))


def without_page_words(title: str) -> str:
    """"MORSE Corp Co-op Opportunities" is "MORSE Corp". A title like "Internships" is nobody: ""."""
    if _filler(title, NOBODY):
        return ""
    title = re.sub(r"^(careers|jobs|internships?|co-?ops?) (at|with) ", "", title.strip(), flags=re.I)
    words, stripped = title.split(), False
    while len(words) > 1 and (_words(words[-1]) or stripped) and _filler(words[-1], PAGE | BESIDE if stripped else PAGE):
        words.pop()
        stripped = True
    return " ".join(words).rstrip(" -–|,:(")


def same_company(one: str, other: str) -> bool:
    a, b = _words(one), _words(other)
    if set(a) & set(b) - COMMON:
        return True
    short, long = sorted(("".join(a), "".join(b)), key=len)
    if short == long or len(short) > 4 and long.startswith(short):  # "Stack AV" and "StackAV"
        return True
    initials = lambda words: "".join(w[0] for w in words)
    return len(a) > 2 and initials(a) in b or len(b) > 2 and initials(b) in a  # "CTC Campus", Chicago Trading Company


def proper_name(own: str, feed: str) -> str:
    """`own` is the title of the company's board, `feed` what the shared feed calls it. Either may be blank."""
    own = without_page_words(own)
    return feed if feed and (not own or same_company(own, feed)) else own
