"""Is koda an addressee, the author, or only named? (ADR 0225 §1)

Read from the document's **metadata**: its direction and its ``author`` field,
which for a letter the Riigikogu sends lists the addressees and for a letter it
receives names the sender. Searching the register for «Tööstuskoda» finds the
candidates; only this decides. A document that merely mentions koda in its title
or text is not an invitation to koda.

The names koda appears under in the Riigikogu's own data (checked 24.11.2026 on
every document since 2009 the search finds): «Eesti Kaubandus-Tööstuskoda»,
«Eesti Kaubandus- ja Tööstuskoda», «Eesti Kaubandus- Tööstuskoda» (a stray
space), the bare «Kaubandus-Tööstuskoda», and the genitive «…Tööstuskoja». The
Eesti Põllumajandus-Kaubanduskoda is a different organisation and never matches.
"""

from __future__ import annotations

import re

from app.riigikogu.enums import DocumentKind, KodaRole

#: «Kaubandus-Tööstuskoda», «Kaubandus- ja Tööstuskoda», «Kaubandus- Tööstuskoda»,
#: «Kaubandus–Tööstuskoda» (en dash), any case, nominative or genitive and its
#: other case forms («-kojale», «-kojaga»).
_KODA = re.compile(
    r"(?<![\w-])(?:eesti\s+)?kaubandus\s*[-‐‑–]\s*(?:ja\s+)?t[öo]{1,2}stusko(?:da|ja)\w*",
    re.IGNORECASE,
)
#: The organisation that is not koda, though its name shares a word.
_NOT_KODA = re.compile(r"p[õo]llumajandus\s*[-‐‑–]\s*kaubandusko", re.IGNORECASE)
#: An addressee list is a comma- or semicolon-separated list of organisations.
_SPLIT = re.compile(r"[;,\n]")


def names_koda(text: str) -> bool:
    """Whether ``text`` names koda itself (never the Põllumajandus-Kaubanduskoda)."""
    return bool(_KODA.search(text or ""))


# -- the strict reading: koda under its own name only (ADR 0264) -------------------------
#
# `names_koda` finds koda's full name wherever it stands. Where a document attributes a
# comment or an amendment to an organisation, that is not enough: «Ameerika Kaubanduskoda
# Eestis», «Soome-Eesti Kaubanduskoda», «Rahvusvaheline Kaubanduskoda» or «Ukraina
# Kaubandus-Tööstuskoda» are other organisations. `is_koda_label` is that strict reading.

#: Koda's names in a commenter cell or a proposer line: the full forms `_KODA` knows, the
#: bare «Kaubanduskoda» and the abbreviation «EKTK».
_KODA_LABEL = re.compile(
    r"(?<![\w-])(?:eesti\s+)?kaubandus\s*[-‐‑–]\s*(?:ja\s+)?t[öo]{1,2}stusko(?:da|ja)\w*"
    r"|(?<![\w-])(?:eesti\s+)?kaubandusko(?:da|ja)\w*"
    r"|(?<!\w)EKTK(?!\w)",
    re.IGNORECASE,
)
#: The Eesti Põllumajandus-Kaubanduskoda, whole, so its «Kaubanduskoda» is never read as koda.
_NOT_KODA_NAME = re.compile(r"p[õo]llumajandus\s*[-‐‑–]?\s*(?:ja\s+)?kaubandusko\w*", re.IGNORECASE)
#: Words that may stand right before koda's name without making it another organisation.
_NOT_A_QUALIFIER = {"ja", "ning", "ega", "ka", "ehk", "või", "mtü", "mittetulundusühing"}
#: Between the organisations of one proposer line: a comma, a semicolon, a line, or «ja» /
#: «ning» — never the «ja» of «Kaubandus- ja Tööstuskoda», which follows a hyphen.
_PROPOSER_SPLIT = re.compile(r"\s*[;,\n]\s*|(?<![-‐‑–\s])\s+(?:ja|ning)\s+", re.IGNORECASE)


def _own_name(text: str, match: re.Match[str]) -> bool:
    """Whether one match of a chamber's name is koda's own: not qualified by a word in front
    («Ameerika Kaubanduskoda», «Soome-Eesti Kaubanduskoda», «Ukraina Kaubandus-Tööstuskoda»;
    only «Eesti», which the match itself takes, may stand there) and not followed by
    «Eestis» («Rootsi Kaubanduskoda Eestis»)."""
    if match.group().upper() == "EKTK":
        return True
    before = text[: match.start()].split()
    word = before[-1] if before else ""
    if word and not (
        word[-1] in ",;/&(|.:!?"
        or word.casefold() in _NOT_A_QUALIFIER
        or (word[0].islower() and not word.endswith("-"))
        or not any(ch.isalpha() for ch in word)
    ):
        return False
    after = text[match.end() :].split()
    return not (after and after[0].strip(",.;:()").casefold() == "eestis")


def _own_matches(text: str) -> tuple[str, list[re.Match[str]]]:
    rest = _NOT_KODA_NAME.sub(lambda m: " " * len(m.group()), text or "")
    return rest, [m for m in _KODA_LABEL.finditer(rest) if _own_name(rest, m)]


def is_koda_label(label: str) -> bool:
    """Whether ``label`` (a commenter cell, a proposer, a line) names koda under its own name.

    Strict, unlike `names_koda`: never the Põllumajandus-Kaubanduskoda, nor a chamber of
    commerce of another country or a foreign-qualified one, whether it is called
    «Kaubanduskoda» or «Kaubandus-Tööstuskoda»."""
    return bool(_own_matches(label)[1])


def strip_koda(text: str) -> str:
    """``text`` with koda's own name taken out (each occurrence `is_koda_label` accepts);
    another chamber's name stays."""
    _, own = _own_matches(text)
    kept = text or ""
    for match in reversed(own):
        kept = kept[: match.start()] + " " + kept[match.end() :]
    return kept


def proposers(line: str) -> list[str]:
    """The organisations of one proposer line, split on commas, semicolons and «ja» /
    «ning» between names («Eesti Kaubandus- ja Tööstuskoda» stays one name)."""
    return [part.strip() for part in _PROPOSER_SPLIT.split(line or "") if part.strip()]


def koda_parties(parties: str) -> list[str]:
    """The entries of an author/addressee list that are koda."""
    found = []
    for part in _SPLIT.split(parties or ""):
        part = part.strip()
        if part and names_koda(part) and not _NOT_KODA.search(part.split(" - ")[0]):
            found.append(part)
    return found


def koda_role(*, direction: str, parties: str, title: str) -> str:
    """How koda appears in one document's metadata."""
    listed = bool(koda_parties(parties))
    if listed and direction == "VALJA":
        return KodaRole.ADDRESSEE
    if listed and direction == "SISSE":
        return KodaRole.AUTHOR
    if listed:
        # Named among the parties, but the direction is missing or unknown.
        return KodaRole.UNCERTAIN
    if names_koda(title):
        return KodaRole.MENTIONED
    return KodaRole.NONE


#: Words a committee's request for an opinion is titled with.
_INVITATION_TITLE = re.compile(
    r"^\s*(kaasamiskiri|kaasamine\b|ettepanekute\s+esitamine|seisukoha\s+küsimine)|"
    r"arvamuse\s+(küsimine|avaldamine|andmine)|^\s*kutse\b",
    re.IGNORECASE,
)
#: Sentences of the letter itself that ask for an opinion or for participation.
_INVITATION_TEXT = re.compile(
    r"(võimalus\s+avaldada|palume\s+(teie\s+)?(arvamus|seisukoh|ettepanek|osale)|"
    r"ootame\s+(teie\s+|neid\s+)?(arvamus|seisukoh|ettepanek|hiljemalt)|"
    r"palun\s+esitage|palume\s+(need\s+|neid\s+)?esitada|palume\s+esitada\s+need|"
    r"kui\s+teil\s+on\s+(soovi|ettepanekuid|arvamusi|täiendavaid|märkusi)|"
    r"soovi\s+esitada\s+eelnõu\s+kohta|võimalus\s+esitada|palume\s+teilt|"
    r"kutse\s+osaleda|soovite\s+arutelul\s+osaleda|"
    r"kutsume\s+(teid\s+)?(osalema|arutelule|istungile))",
    re.IGNORECASE,
)
#: A committee's notice that a bill is in proceedings, sent to the groups it informs.
_NOTIFICATION_TEXT = re.compile(
    r"teavitatud\s+huvirühmad|menetlemine\s+riigikogus|eelnõu\s+kaardilt", re.IGNORECASE
)


def classify(*, role: str, title: str, document_type: str, text: str = "") -> str:
    """The document's kind, from its metadata and, for a letter to koda, its own words."""
    kind = (document_type or "").casefold()
    if role == KodaRole.ADDRESSEE:
        if _INVITATION_TITLE.search(title or "") or _INVITATION_TEXT.search(text or ""):
            return DocumentKind.INVITATION
        if _NOTIFICATION_TEXT.search(title or "") or _NOTIFICATION_TEXT.search(text or ""):
            return DocumentKind.NOTIFICATION
        return DocumentKind.KODA_LETTER
    if role == KodaRole.AUTHOR:
        return DocumentKind.KODA_OPINION
    if role == KodaRole.UNCERTAIN:
        return DocumentKind.UNCERTAIN
    if "muudatusettepanek" in kind:
        return DocumentKind.AMENDMENT
    if "protokoll" in kind or (title or "").casefold().startswith("protokoll"):
        return DocumentKind.PROTOCOL
    if "arvamus" in (title or "").casefold():
        return DocumentKind.OTHER_OPINION
    return DocumentKind.OTHER
