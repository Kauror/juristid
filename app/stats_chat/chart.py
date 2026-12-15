"""A card table's picture, drawn by Statistika's own SVG renderer (docs/adr/0260 §3).

The values are the table's cells, which are the tool's own; only the geometry is worked
out (`app.reporting.chart_svg`). One numeric column per picture: the first ``chart_y``
key. A column with any value that is not a number gets no picture, never a guessed one.
"""

from __future__ import annotations

from typing import Any

#: More categories than this and the columns are too thin to read: the table is enough.
MAX_CATEGORIES = 40


def svg(table: dict[str, Any]) -> str:
    """The inline SVG for a card table, or "" when it has no picture to draw."""
    from app.reporting import chart_spec as cs
    from app.reporting import chart_svg

    if table.get("chart") not in ("bar", "line"):
        return ""
    keys = list(table.get("keys") or [])
    x_key, y_keys = table.get("chart_x"), list(table.get("chart_y") or [])
    if x_key not in keys or not y_keys or y_keys[0] not in keys:
        return ""
    rows = list(table.get("rows") or [])
    if not rows or len(rows) > MAX_CATEGORIES:
        return ""
    x_at, y_at = keys.index(x_key), keys.index(y_keys[0])
    values: list[float | None] = []
    for row in rows:
        value = row[y_at]
        if value is None:
            values.append(None)
        elif isinstance(value, bool) or not isinstance(value, int | float):
            return ""
        else:
            values.append(value)
    headers = list(table.get("headers") or [])
    spec = cs.ChartSpec(
        key="kusi",
        title=str(table.get("title") or (headers[y_at] if y_at < len(headers) else "")),
        kind=cs.YEARS,
        anchor="kusi",
        period="",
        categories=tuple("—" if row[x_at] is None else str(row[x_at]) for row in rows),
        series=(
            cs.Series(name=headers[y_at] if y_at < len(headers) else "", values=tuple(values)),
        ),
        category_heading=headers[x_at] if x_at < len(headers) else "",
    )
    drawn = chart_svg.render(spec, transparent=True)
    # Inline in the page: no XML declaration, and as wide as the card rather than 1200 px.
    drawn = drawn.split("?>", 1)[-1].strip()
    return drawn.replace(f'width="{chart_svg.WIDTH}"', 'width="100%"', 1)
