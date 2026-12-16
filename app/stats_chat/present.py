"""How a card table reads on the page and in Excel (owner, 16.12.2026: «the text is illegible …
there's some technical information in there which the user does not need to see»).

The card keeps the tool's own cells (docs/adr/0260 §3); this module only decides how each is
*shown*. A column is read as a whole, so one stray value never changes how the others look:

* every value a year's first day (``2024-01-01``, a ``…:year`` grouping) → ``2024``;
* every value a month's first day → ``03.2024``; any other ISO date → ``5.3.2024``;
* true/false → «Jah» / «Ei»;
* numbers → at most one decimal, Estonian comma, a space between thousands;
* an empty category (no Valdkond, no sender) → «Määramata»; an empty number → «—».

The Excel export uses the same reading, with real numbers and years kept as numbers.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

YEAR = "year"
MONTH = "month"
DATE = "date"
BOOL = "bool"
NUMBER = "number"
TEXT = "text"

UNSET = "Määramata"
NO_NUMBER = "—"

_YEAR_RE = re.compile(r"^(\d{4})-01-01(?:T00:00(?::00)?(?:\.0+)?(?:Z|[+-]00:?00)?)?$")
_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})-01(?:T00:00(?::00)?(?:\.0+)?(?:Z|[+-]00:?00)?)?$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?$")

#: Bars wider than this many categories are too thin to read: the table is enough.
MAX_BARS = 40


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def column_kind(values: list[Any]) -> str:
    """One kind for a whole column, from its non-empty values."""
    present = [v for v in values if v is not None and v != ""]
    if not present:
        return TEXT
    if all(isinstance(v, bool) for v in present):
        return BOOL
    if all(_is_number(v) for v in present):
        return NUMBER
    if all(isinstance(v, str) for v in present):
        if all(_YEAR_RE.match(v) for v in present):
            return YEAR
        if all(_MONTH_RE.match(v) for v in present):
            return MONTH
        if all(_DATE_RE.match(v) for v in present):
            return DATE
    return TEXT


def kinds(table: dict[str, Any]) -> list[str]:
    rows = list(table.get("rows") or [])
    width = max([len(table.get("headers") or [])] + [len(r) for r in rows] or [0])
    return [column_kind([r[i] if i < len(r) else None for r in rows]) for i in range(width)]


def number_text(value: float | int) -> str:
    """``1234.5678`` → «1 234,6»; ``12.0`` → «12»."""
    rounded = round(float(value), 1)
    if rounded == int(rounded):
        text = f"{int(rounded):,}".replace(",", " ")
    else:
        whole, fraction = f"{rounded:,.1f}".split(".")
        text = whole.replace(",", " ") + "," + fraction
    return text.replace("-", "−") if text.startswith("-") else text


def cell_text(value: Any, kind: str) -> str:
    if value is None or value == "":
        return NO_NUMBER if kind == NUMBER else UNSET
    if kind == BOOL:
        return "Jah" if value else "Ei"
    if kind == NUMBER and _is_number(value):
        return number_text(value)
    if kind == YEAR and (m := _YEAR_RE.match(str(value))):
        return m.group(1)
    if kind == MONTH and (m := _MONTH_RE.match(str(value))):
        return f"{m.group(2)}.{m.group(1)}"
    if kind == DATE and (m := _DATE_RE.match(str(value))):
        return f"{int(m.group(3))}.{int(m.group(2))}.{m.group(1)}"
    if isinstance(value, bool):
        return "Jah" if value else "Ei"
    if _is_number(value):
        return number_text(value)
    return str(value)


def cell_value(value: Any, kind: str) -> Any:
    """The cell for Excel: numbers stay numbers (rounded to two decimals), years are years."""
    if value is None or value == "":
        return None if kind == NUMBER else UNSET
    if kind == BOOL or isinstance(value, bool):
        return "Jah" if value else "Ei"
    if _is_number(value):
        return value if isinstance(value, int) else round(float(value), 2)
    if kind == YEAR and (m := _YEAR_RE.match(str(value))):
        return int(m.group(1))
    if kind == MONTH and (m := _MONTH_RE.match(str(value))):
        return f"{m.group(2)}.{m.group(1)}"
    if kind == DATE and (m := _DATE_RE.match(str(value))):
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return str(value)


def bars(table: dict[str, Any], column_kinds: list[str]) -> dict[str, Any] | None:
    """The table's picture as bars the page draws with its own theme, or None.

    One numeric column per picture (the first ``chart_y`` key), over the ``chart_x``
    categories, as the card chose. A column with anything that is not a number gets no
    picture, never a guessed one. A time axis is drawn as columns, anything else as rows.
    """
    if table.get("chart") not in ("bar", "line"):
        return None
    keys = list(table.get("keys") or [])
    x_key, y_keys = table.get("chart_x"), list(table.get("chart_y") or [])
    if x_key not in keys or not y_keys or y_keys[0] not in keys:
        return None
    rows = list(table.get("rows") or [])
    if not rows or len(rows) > MAX_BARS:
        return None
    x_at, y_at = keys.index(x_key), keys.index(y_keys[0])
    values = [row[y_at] if y_at < len(row) else None for row in rows]
    if any(v is not None and not _is_number(v) for v in values):
        return None
    numbers = [float(v) for v in values if v is not None]
    if not numbers or min(numbers) < 0:
        return None
    top = max(numbers) or 1.0
    x_kind = column_kinds[x_at] if x_at < len(column_kinds) else TEXT
    headers = list(table.get("headers") or [])
    return {
        "time": x_kind in (YEAR, MONTH, DATE) or table.get("chart") == "line",
        "measure": headers[y_at] if y_at < len(headers) else "",
        "items": [
            {
                "label": cell_text(row[x_at] if x_at < len(row) else None, x_kind),
                "value": cell_text(value, NUMBER),
                "share_css": "0" if value is None else f"{100 * float(value) / top:.1f}",
                "unset": (row[x_at] if x_at < len(row) else None) in (None, ""),
            }
            for row, value in zip(rows, values, strict=True)
        ],
    }


def table_view(table: dict[str, Any], index: int) -> dict[str, Any]:
    """Everything the page needs for one card table."""
    column_kinds = kinds(table)
    headers = list(table.get("headers") or [])
    return {
        "index": index,
        "title": table.get("title") or "",
        "truncated": bool(table.get("truncated")),
        "headers": [
            {"text": h, "numeric": i < len(column_kinds) and column_kinds[i] == NUMBER}
            for i, h in enumerate(headers)
        ],
        "rows": [
            [
                {
                    "text": cell_text(cell, column_kinds[i] if i < len(column_kinds) else TEXT),
                    "numeric": i < len(column_kinds) and column_kinds[i] == NUMBER,
                }
                for i, cell in enumerate(row)
            ]
            for row in table.get("rows") or []
        ],
        "bars": bars(table, column_kinds),
    }
