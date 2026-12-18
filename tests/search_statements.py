"""The statements a search reads with, without its planner settings.

`app.search.services.index_first` turns sequential scans off for the search
statements (2026-12-09), and `bitmap_first` plain index scans too for the
facets and the grouped Teemad (QA w2-06, 2026-12-17). A request runs each as
one statement in its own transaction; a test, already inside one, also puts
the setting back. None reads a row, so a query budget counts the statements
around them.
"""

from __future__ import annotations

from typing import Any

PLANNER_SETTINGS = ("set_config('enable_seqscan'", "set_config('enable_indexscan'")


def reads(captured: Any) -> list[dict[str, Any]]:
    return [
        q
        for q in captured.captured_queries
        if not any(setting in q["sql"] for setting in PLANNER_SETTINGS)
    ]
