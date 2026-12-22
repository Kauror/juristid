"""The lines of `Kõik muudatused` that are worded for the reader.

Most rows print what the write recorded. Three do not (owner, 22.12.2026):

* `Seotud teema lisatud` / `eemaldatud` — the recorded summary names the other
  Teema, which this reader may not be allowed to open. It is named only through
  `visible_to`; otherwise the row says that a link changed and not to what;
* `Menetluse kulgu muudetud` — the summary holds phase keys, and the page
  speaks in the phases' own labels;
* a moved `Arvamuse tähtaeg` — one request whose day changed. It has ended
  nowhere, so the row reads «muudetud» and both days.

In memory only: no `ChangeEvent` is written here.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.core.dates import format_estonian_date
from app.matters.enums import ResponseDeadlineOutcome
from app.matters.models import Matter
from app.matters.process_phases import phase_label

RELATION_EVENT_TYPES = frozenset(
    {ChangeEventType.MATTER_RELATION_ADDED, ChangeEventType.MATTER_RELATION_REMOVED}
)
#: What a moved deadline is called; the stored type is still
#: `RESPONSE_DEADLINE_ENDED`, whose label is true of every other outcome.
DEADLINE_MOVED = "Arvamuse tähtaeg muudetud"


def _day(raw: Any) -> str:
    try:
        return format_estonian_date(date.fromisoformat(str(raw)))
    except ValueError:
        return ""


def _timeline_line(payload: dict[str, Any]) -> str:
    parts = [phase_label(str(key)) for key in payload.get("phases") or ()]
    parts += [
        f"{step.get('title', '')} ({step.get('change', '')})"
        for step in payload.get("steps") or ()
        if isinstance(step, dict)
    ]
    return ", ".join(part for part in parts if part)


def word_for_reader(rows: Iterable[ChangeEvent], user: Any) -> None:
    """Set each row's summary and `label` as this reader may be shown them."""
    rows = list(rows)
    wanted = {
        str((row.payload or {}).get("related_matter_id"))
        for row in rows
        if row.event_type in RELATION_EVENT_TYPES and (row.payload or {}).get("related_matter_id")
    }
    readable = (
        {str(found.pk): found for found in Matter.objects.visible_to(user).filter(pk__in=wanted)}
        if wanted
        else {}
    )
    for row in rows:
        payload = row.payload or {}
        label = row.get_event_type_display()
        if row.event_type in RELATION_EVENT_TYPES:
            other = readable.get(str(payload.get("related_matter_id")))
            row.summary = (
                f"{other.display_reference} {other.title}".strip() if other is not None else ""
            )
        elif row.event_type == ChangeEventType.TIMELINE_STEPS_CHANGED:
            row.summary = _timeline_line(payload)
        elif (
            row.event_type == ChangeEventType.RESPONSE_DEADLINE_ENDED
            and payload.get("outcome") == ResponseDeadlineOutcome.MOVED
        ):
            label = DEADLINE_MOVED
            days = [_day(payload.get("deadline")), _day(payload.get("next_deadline"))]
            row.summary = " → ".join(day for day in days if day)
        row.label = label  # type: ignore[attr-defined]
