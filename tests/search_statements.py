"""The statements a search reads with, without `index_first`'s planner setting.

`app.search.services.index_first` turns sequential scans off for the search
statements (2026-12-09). A request runs that as one statement in its own
transaction; a test, already inside one, also puts the setting back. Neither
reads a row, so a query budget counts the statements around them.
"""

from __future__ import annotations

from typing import Any

PLANNER_SETTING = "set_config('enable_seqscan'"


def reads(captured: Any) -> list[dict[str, Any]]:
    return [q for q in captured.captured_queries if PLANNER_SETTING not in q["sql"]]
