"""A Matter that carries `Koja seisukoht` from before the workspace was retired.

No page writes `Matter.position_summary` or `rationale_summary` any more
(docs/adr/0061), but stored text stays, is searched and keeps its line in the
history. This plants such a row the way the old save left it: the two columns
and their one audit event.
"""

from __future__ import annotations

from typing import Any

from app.audit.enums import ChangeEventType
from app.audit.services import record_change_event
from app.matters.models import Matter


def store_position(
    *, matter: Matter, position_summary: str = "", rationale_summary: str = "", actor: Any
) -> None:
    given = {"position_summary": position_summary, "rationale_summary": rationale_summary}
    fields = [name for name, value in given.items() if value]
    for name in fields:
        setattr(matter, name, given[name])
    matter.save(update_fields=[*fields, "updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_POSITION_UPDATED,
        matter=matter,
        actor=actor,
        obj=matter,
        payload={"fields": fields},
    )
