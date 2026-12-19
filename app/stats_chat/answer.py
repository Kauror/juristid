"""The answer card: what the model may say, and how its table is taken from the tools (ADR 0260 §3).

The model writes the sentence, a definition and, per table, *where* in a tool result the
rows are and which of their keys to show. The rows themselves are copied here from the
stored tool result, so a figure in a table or chart is always the tool's own. A path or a
column that is not in the result drops that table and says why; it is never filled in.

The sentence is the one place the model writes numbers. `unverified_numbers` lists those
that appear in no tool result, no question and not today's date; the card shows them as
«kontrolli tabelist» instead of letting them pass as checked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

MAX_TABLES = 3
MAX_COLUMNS = 8
MAX_ROWS = 200
CELL_MAX = 300
CHART_TYPES = ("none", "bar", "line")

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["answered", "cannot"]},
        "answer": {"type": "string"},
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
    "required": ["status", "answer", "definition", "suggestion", "tables"],
    "additionalProperties": False,
}


@dataclass
class Table:
    title: str
    call: int
    tool: str
    path: str
    headers: list[str]
    keys: list[str]
    rows: list[list[Any]]
    chart: str = "none"
    chart_x: str = ""
    chart_y: list[str] = field(default_factory=list)
    truncated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "call": self.call,
            "tool": self.tool,
            "path": self.path,
            "headers": self.headers,
            "keys": self.keys,
            "rows": self.rows,
            "chart": self.chart,
            "chart_x": self.chart_x,
            "chart_y": self.chart_y,
            "truncated": self.truncated,
        }


_MISSING = object()


def _step(node: Any, part: str) -> Any:
    if isinstance(node, dict):
        return node.get(part, _MISSING)
    if isinstance(node, list) and part.isdigit() and int(part) < len(node):
        return node[int(part)]
    return _MISSING


def resolve(result: Any, path: str) -> Any:
    """``result`` at a dotted path («rows», «breakdown.by_owner», «items.0»); «» is the whole."""
    node = result
    for part in (p for p in (path or "").split(".") if p):
        node = _step(node, part)
        if node is _MISSING:
            return _MISSING
    return node


def _cell(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return value[:CELL_MAX]
    text = str(value)
    return text[:CELL_MAX]


def build_table(spec: dict[str, Any], steps: list[dict[str, Any]]) -> tuple[Table | None, str]:
    """One table from the model's pointer into ``steps``; None and why when it does not resolve."""
    call = spec.get("call")
    if not isinstance(call, int) or not 1 <= call <= len(steps):
        return None, "viidatud tööriistakutset ei ole"
    step = steps[call - 1]
    if step.get("outcome") != "ok" or step.get("result") is None:
        return None, "viidatud tööriistakutse ei andnud tulemust"
    found = resolve(step["result"], str(spec.get("path") or ""))
    if found is _MISSING:
        return None, "tabeli asukohta tulemuses ei ole"
    if isinstance(found, dict):
        found = [found]
    if not isinstance(found, list) or not all(isinstance(row, dict) for row in found):
        return None, "tabeli asukohas ei ole ridu"
    columns = [c for c in (spec.get("columns") or []) if isinstance(c, dict)][:MAX_COLUMNS]
    if not columns:
        return None, "tabelil pole veerge"
    keys = [str(c.get("key") or "") for c in columns]
    if found and any(all(resolve(row, key) is _MISSING for row in found) for key in keys):
        return None, "mõnda veergu tulemuses ei ole"
    rows = [
        [_cell(None if (v := resolve(row, key)) is _MISSING else v) for key in keys]
        for row in found[:MAX_ROWS]
    ]
    chart = spec.get("chart") if spec.get("chart") in CHART_TYPES else "none"
    chart_x = str(spec.get("chart_x") or "")
    chart_y = [str(y) for y in (spec.get("chart_y") or []) if str(y) in keys][:4]
    if chart != "none" and (chart_x not in keys or not chart_y):
        chart, chart_x, chart_y = "none", "", []
    return (
        Table(
            title=str(spec.get("title") or "")[:200],
            call=call,
            tool=str(step.get("tool") or ""),
            path=str(spec.get("path") or ""),
            headers=[str(c.get("label") or c.get("key") or "")[:80] for c in columns],
            keys=keys,
            rows=rows,
            chart=str(chart),
            chart_x=chart_x,
            chart_y=chart_y,
            truncated=len(found) > MAX_ROWS,
        ),
        "",
    )


# -- the sentence's numbers ------------------------------------------------------------

#: A number as people write it in Estonian or English: 1 234, 1234, 12,5, 12.5, 81%.
_NUMBER = re.compile(r"(?<![\w.,])\d{1,3}(?:[  ]\d{3})+(?:[.,]\d+)?|(?<![\w])\d+(?:[.,]\d+)?")
_DIGITS = re.compile(r"\d+(?:[.,]\d+)?")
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


def _collect(node: Any, out: set[Decimal]) -> None:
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
        for match in _DIGITS.findall(node):
            found = _decimal(match)
            if found is not None:
                out.add(found)
        return
    if isinstance(node, dict):
        for value in node.values():
            _collect(value, out)
        return
    if isinstance(node, list):
        for value in node:
            _collect(value, out)


def known_numbers(*sources: Any) -> set[Decimal]:
    out: set[Decimal] = set()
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


def unverified_numbers(
    sentence: str, known: set[Decimal], years: set[Decimal] | None = None
) -> list[str]:
    """The numbers in ``sentence`` that no source holds, as written; none repeated.

    A number in ``years`` (`year_span`) passes only where the sentence writes it as a year,
    so «2021 arvamust» stays flagged while «2020–2022» and «2022. aastal» do not.
    """
    missing: list[str] = []
    text = sentence or ""
    for found in _NUMBER.finditer(text):
        match = found.group(0)
        value = _decimal(match)
        if value is None:
            continue
        candidates = {value, value.quantize(Decimal("0.1")), value.quantize(Decimal("1"))}
        if candidates & known:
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


def _row_labels(node: Any, out: dict[str, set[Decimal]]) -> None:
    """Every row's text labels, each with the numbers of the rows that carry it."""
    if isinstance(node, list):
        for value in node:
            _row_labels(value, out)
        return
    if not isinstance(node, dict):
        return
    numbers = known_numbers({k: v for k, v in node.items() if not isinstance(v, dict | list)})
    for value in node.values():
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
    flagged: list[str] = []
    for found in _NUMBER.finditer(text):
        if _written_as_year(text, found.start(), found.end()):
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
