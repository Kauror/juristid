"""A table copied out of a read's result: where the rows are and which of their keys to show.

A pointer (the read's number, a dotted path, the columns, a chart) is followed into the
stored result and the rows are copied from there, so a figure in a table or chart is always
the read's own. A path or a column that is not in the result drops the table and says why; it
is never filled in (docs/adr/0260 §3).

How the cells are then shown is `app.reporting.table_present`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MAX_COLUMNS = 8
MAX_ROWS = 200
CELL_MAX = 300
CHART_TYPES = ("none", "bar", "line")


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


MISSING = object()


def _step(node: Any, part: str) -> Any:
    if isinstance(node, dict):
        return node.get(part, MISSING)
    if isinstance(node, list) and part.isdigit() and int(part) < len(node):
        return node[int(part)]
    return MISSING


def resolve(result: Any, path: str) -> Any:
    """``result`` at a dotted path («rows», «breakdown.by_owner», «items.0»); «» is the whole."""
    node = result
    for part in (p for p in (path or "").split(".") if p):
        node = _step(node, part)
        if node is MISSING:
            return MISSING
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
    if found is MISSING:
        return None, "tabeli asukohta tulemuses ei ole"
    if isinstance(found, dict):
        found = [found]
    if not isinstance(found, list) or not all(isinstance(row, dict) for row in found):
        return None, "tabeli asukohas ei ole ridu"
    columns = [c for c in (spec.get("columns") or []) if isinstance(c, dict)][:MAX_COLUMNS]
    if not columns:
        return None, "tabelil pole veerge"
    keys = [str(c.get("key") or "") for c in columns]
    if found and any(all(resolve(row, key) is MISSING for row in found) for key in keys):
        return None, "mõnda veergu tulemuses ei ole"
    rows = [
        [_cell(None if (v := resolve(row, key)) is MISSING else v) for key in keys]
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
