"""The answer card: what the model may say, and how its table is taken from the tools (ADR 0260 §3).

The model writes the sentence, a definition and, per table, *where* in a tool result the
rows are and which of their keys to show. The rows themselves are copied from the stored
tool result (`app.reporting.read_table`), so a figure in a table or chart is always the
tool's own. A path or a column that is not in the result drops that table and says why; it
is never filled in.

The sentence is the one place the model writes numbers. `unverified_numbers` lists those
that appear in no tool result, no question and not today's date; the card shows them as
«kontrolli tabelist» instead of letting them pass as checked.

What an answer says about content is in `points`, each with its source (`sources`).
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from app.reporting.read_table import CHART_TYPES
from app.stats_chat import sources

MAX_TABLES = 3

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["answered", "cannot"]},
        "answer": {"type": "string"},
        "points": sources.SCHEMA,
        "definition": {"type": "string"},
        "suggestion": {"type": "string"},
        "tables": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "call": {"type": "integer"},
                    "path": {"type": "string"},
                    "title": {"type": "string"},
                    "columns": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "key": {"type": "string"},
                                "label": {"type": "string"},
                            },
                            "required": ["key", "label"],
                            "additionalProperties": False,
                        },
                    },
                    "chart": {"type": "string", "enum": list(CHART_TYPES)},
                    "chart_x": {"type": "string"},
                    "chart_y": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["call", "path", "title", "columns", "chart", "chart_x", "chart_y"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["status", "answer", "points", "definition", "suggestion", "tables"],
    "additionalProperties": False,
}


# -- the sentence's numbers ------------------------------------------------------------

#: A number as people write it in Estonian or English: 1 234, 1234, 12,5, 12.5, 81%.
_NUMBER = re.compile(r"(?<![\w.,])\d{1,3}(?:[  ]\d{3})+(?:[.,]\d+)?|(?<![\w])\d+(?:[.,]\d+)?")
_DIGITS = re.compile(r"\d+(?:[.,]\d+)?")
#: A number standing on its own in a text: not a piece of an id, an address or a reference.
_OWN_NUMBER = re.compile(r"(?<![\w./-])\d+(?:[.,]\d+)?(?![\w/]|[-.,]\d)")
#: A sum as a letter writes it: «75 000», also after a dash («200–75 000 eurot»).
_GROUPED = re.compile(r"(?<![\w.,/])\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?![\w/])")
_ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)(?:[T ]\d{2}:\d{2}\S*)?")
#: A whole day as an Estonian letter writes it: 04.11.2026.
_FULL_DATE = re.compile(r"(?<![\w.,])(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})(?!\d)")
_MONTH_NAME = (
    r"(?:jaan|veebr|märts|apr|mai|juuni|juuli|aug|sept|okt|nov|dets"
    r"|jan|feb|mar|may|june?|july?|oct|dec)"
)
#: A day or a month as people write it: 8.10.2026, 8.10., 03.2026, 8. oktoober, October 8.
_WRITTEN_DATE = re.compile(
    r"(?<![\w.,])(?:\d{1,2}\.\s?\d{1,2}\.\s?\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{4}"
    r"|\d{1,2}\.\d{1,2}\.(?!\d)|\d{1,2}\.\d{1,2}(?=\s?[–-]\s?\d{1,2}\.\d{1,2}\.)"
    rf"|\d{{1,2}}\.?(?=\s?(?:[–-]|kuni|ja|to|and)\s?\d{{1,2}}\.?\s?(?:\d{{1,2}}\.|{_MONTH_NAME}))"
    rf"|\d{{1,2}}\.?(?=\s{_MONTH_NAME}))"
    rf"|(?<=\w\s)(?<!\d\s)\d{{1,2}}(?=,\s\d{{4}})(?!\w)",
    re.IGNORECASE,
)
#: A count written so that no tool result can vouch for it: hedged («umbes 30») or in
#: words («kolmekümnel»). The data's counts are exact, so these are flagged like an
#: unknown number (owner, 16.12.2026).
_APPROXIMATE = re.compile(
    r"(?<!\w)(?:umbes|ligikaudu|ligi|enam-vähem|paarkümmend|kümmekond|approximately|roughly"
    r"|(?:kahe|kaks|kolme|kolm|nelja|neli|viie|viis|kuue|kuus|seitsme|seitse|kaheksa|üheksa)"
    r"küm(?:mend|ne)\w*)(?!\w)",
    re.IGNORECASE,
)


def _decimal(text: str) -> Decimal | None:
    cleaned = text.replace(" ", "").replace(" ", "").replace(",", ".")
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


class Known(set[Decimal]):
    """The numbers a source holds, and apart from them what only its dates and marks hold.

    A list of forty opinions holds every number from 1 to 31 in its dates and most digits
    in its ids, so those say nothing for a count: they stand only for a date or the same
    mark («2026_12», «123 SE») written in the sentence.
    """

    def __init__(self) -> None:
        super().__init__()
        self.date_parts: set[Decimal] = {Decimal(1)}
        self.marks: set[str] = set()


def _collect_text(text: str, out: Known) -> None:
    for year, month, day in _ISO_DATE.findall(text):
        out.add(Decimal(year))
        out.date_parts.update((Decimal(year), Decimal(month), Decimal(day)))
    for written in _FULL_DATE.findall(text):
        out.date_parts.update(Decimal(part) for part in written)
    for chunk in text.split():
        if any(c.isdigit() for c in chunk):
            out.marks.add(chunk.strip(_MARK_EDGES))
    for match in _GROUPED.findall(text):
        out.add(Decimal(re.sub(r"\D", "", match)))
    for match in _OWN_NUMBER.findall(_ISO_DATE.sub(" ", text)):
        found = _decimal(match)
        if found is not None:
            out.add(found)


#: What may stand around a mark without being part of it.
_MARK_EDGES = ".,;:!?()[]«»\"'"


def _collect(node: Any, out: Known) -> None:
    if isinstance(node, bool) or node is None:
        return
    if isinstance(node, int | float):
        value = Decimal(str(node))
        out.add(value)
        if isinstance(node, float) or abs(value) <= 1:
            # a share as the sentence writes it: 0.812 is «81%» or «81,2%»
            out.add((value * 100).quantize(Decimal("0.1")))
            out.add((value * 100).quantize(Decimal("1")))
        out.add(value.quantize(Decimal("0.1")))
        out.add(value.quantize(Decimal("1")))
        return
    if isinstance(node, str):
        _collect_text(node, out)
        return
    if isinstance(node, dict):
        for value in node.values():
            _collect(value, out)
            if isinstance(value, list) and not node.get("has_more"):
                # The rows a whole list holds may be counted.
                out.add(Decimal(len(value)))
        return
    if isinstance(node, list):
        for value in node:
            _collect(value, out)


def known_numbers(*sources: Any) -> Known:
    out = Known()
    for source in sources:
        _collect(source, out)
    return out


def year_span(question: str, today_year: int) -> set[Decimal]:
    """Every calendar year from the earliest one the question names to today's.

    «Alates 2020. aastast» makes 2022 a year of the asked span (r134 eval, 15.12.2026). Only
    the question's own years open a span, so a count in a tool result never does, and
    `unverified_numbers` lets such a year pass only where the sentence writes it as a year.
    """
    years = [
        int(found)
        for found in (_decimal(m) for m in _DIGITS.findall(question or ""))
        if found is not None and found == found.to_integral_value() and 1990 <= found <= today_year
    ]
    if not years:
        return set()
    return {Decimal(year) for year in range(min(years), today_year + 1)}


#: Around a number, what makes it a year: «2022. aastal», «2020–2022», «alates 2021», «a 2022».
_YEAR_AFTER = re.compile(r"^(?:\.)?\s*(?:a\.|aasta|[–-]\s*\d)", re.IGNORECASE)
_YEAR_BEFORE = re.compile(r"(?:\d\s*[–-]|aasta\w*|alates|kuni|enne|pärast)\s*$", re.IGNORECASE)


def _written_as_year(sentence: str, start: int, end: int) -> bool:
    return bool(_YEAR_AFTER.match(sentence[end:]) or _YEAR_BEFORE.search(sentence[:start]))


def _within(spans: list[tuple[int, int]], start: int, end: int) -> bool:
    return any(a <= start and end <= b for a, b in spans)


def _known_dates(text: str, known: set[Decimal]) -> list[tuple[int, int]]:
    """Where ``text`` writes a day or a month whose every part a source's dates hold."""
    parts = known | getattr(known, "date_parts", set())
    return [
        found.span()
        for found in _WRITTEN_DATE.finditer(text)
        if all(Decimal(part) in parts for part in re.findall(r"\d+", found.group(0)))
    ]


def _is_mark(text: str, start: int, end: int, known: set[Decimal]) -> bool:
    """Whether the number is a piece of a reference or an address a source holds as such."""
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    while end < len(text) and not text[end].isspace():
        end += 1
    chunk = text[start:end].strip(_MARK_EDGES)
    return not chunk.isdigit() and chunk in getattr(known, "marks", set())


def unverified_numbers(
    sentence: str, known: set[Decimal], years: set[Decimal] | None = None
) -> list[str]:
    """The numbers in ``sentence`` that no source holds, as written; none repeated.

    A number in ``years`` (`year_span`) passes only where the sentence writes it as a year,
    so «2021 arvamust» stays flagged while «2020–2022» and «2022. aastal» do not.
    """
    missing: list[str] = []
    text = sentence or ""
    dates = _known_dates(text, known)
    for found in _NUMBER.finditer(text):
        match = found.group(0)
        value = _decimal(match)
        if value is None or _within(dates, *found.span()):
            continue
        candidates = {value, value.quantize(Decimal("0.1")), value.quantize(Decimal("1"))}
        if candidates & known or _is_mark(text, *found.span(), known):
            continue
        if years and value in years and _written_as_year(text, found.start(), found.end()):
            continue
        written = match.strip()
        if written not in missing:
            missing.append(written)
    for found in _APPROXIMATE.finditer(text):
        if found.group(0) not in missing:
            missing.append(found.group(0))
    return missing


#: How far after a row's label the sentence's number may stand to be read as that row's.
_LABEL_REACH = 30
#: Holds a code of the reader's own and no row's name: the trend «koda» is not the koda that
#: «saatis koda 251 arvamust» speaks of (trial, 27.12.2026).
_CODE_KEYS = frozenset({"trend"})


def _row_labels(node: Any, out: dict[str, set[Decimal]]) -> None:
    """Every row's text labels, each with the numbers of the rows that carry it."""
    if isinstance(node, list):
        for value in node:
            _row_labels(value, out)
        return
    if not isinstance(node, dict):
        return
    numbers = known_numbers({k: v for k, v in node.items() if not isinstance(v, dict | list)})
    for key, value in node.items():
        if key in _CODE_KEYS:
            continue
        if isinstance(value, str) and len(value) >= 4 and not any(c.isdigit() for c in value):
            out.setdefault(value, set()).update(numbers)
        elif isinstance(value, dict | list):
            _row_labels(value, out)


def mislabelled_numbers(sentence: str, results: Any) -> list[str]:
    """Numbers the sentence gives a row's label that are not that row's (audit A-3, 19.12.2026).

    «Kliimaministeerium 18-ga» passed `unverified_numbers` because 18 was another
    ministry's count in the same table; the Kliimaministeerium row said 21. A number is
    read as a label's when it follows the label within `_LABEL_REACH` characters, with no
    other number between; a year written as a year is not a count and is passed over.
    Flagged as «18 (Kliimaministeerium)».
    """
    labels: dict[str, set[Decimal]] = {}
    _row_labels(results, labels)
    text = sentence or ""
    places = sorted(
        (match.end(), label)
        for label in labels
        if label in text
        for match in re.finditer(re.escape(label), text)
    )
    written = [found.span() for found in _WRITTEN_DATE.finditer(text)]
    flagged: list[str] = []
    for found in _NUMBER.finditer(text):
        if _within(written, *found.span()) or _written_as_year(text, *found.span()):
            continue
        value = _decimal(found.group(0))
        if value is None:
            continue
        before = [
            (end, label)
            for end, label in places
            if end <= found.start()
            and found.start() - end <= _LABEL_REACH
            and not _NUMBER.search(text[end : found.start()])
        ]
        if not before:
            continue
        label = max(before)[1]
        candidates = {value, value.quantize(Decimal("0.1")), value.quantize(Decimal("1"))}
        if not candidates & labels[label]:
            mark = f"{found.group(0).strip()} ({label})"
            if mark not in flagged:
                flagged.append(mark)
    return flagged
