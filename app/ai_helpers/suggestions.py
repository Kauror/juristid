"""What every kind of prepared suggestion shares: its history and «Pole kindel» (ADR 0283).

Each kind keeps its own service for the decision itself (`valdkond`, `survey_match`,
`app.reporting.classification`, the ledger); those services write here, so a decision made on
the Teema and one made on Haldus → «Ootab otsust» leave the same trace.
"""

from __future__ import annotations

from typing import Any

from app.ai_helpers.enums import SuggestionAction
from app.ai_helpers.models import SuggestionChange, UnsureMark

#: «Võta tagasi» on an acceptance whose field somebody has changed since.
CHANGED_SINCE = "Teemat on vahepeal muudetud, seega ei saa otsust tagasi võtta."
NOT_DECIDED = "See ettepanek ootab juba otsust."


def log(
    kind: str,
    item: Any,
    matter_id: Any,
    action: str,
    actor: Any,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    SuggestionChange.objects.create(
        kind=kind,
        item=item,
        matter_id=matter_id,
        action=action,
        actor=actor,
        before=before or {},
        after=after or {},
    )
    if action in (SuggestionAction.ACCEPT, SuggestionAction.DISMISS):
        clear_unsure(kind, item)  # answered, here or on the Teema: nobody is unsure any more


def last_acceptance(kind: str, item: Any) -> SuggestionChange | None:
    """What the latest acceptance wrote; None for one made before this history was kept."""
    return (
        SuggestionChange.objects.filter(kind=kind, item=item, action=SuggestionAction.ACCEPT)
        .order_by("-created_at")
        .first()
    )


def mark_unsure(kind: str, item: Any, matter_id: Any, *, actor: Any) -> UnsureMark:
    """The first person who could not say keeps the mark."""
    mark, created = UnsureMark.objects.get_or_create(
        kind=kind, item=item, defaults={"matter_id": matter_id, "marked_by": actor}
    )
    if created:
        log(kind, item, matter_id, SuggestionAction.UNSURE, actor)
    return mark


def clear_unsure(kind: str, item: Any, *, actor: Any = None) -> bool:
    """Take the mark away: by an answer, or, with ``actor``, by «Võta tagasi»."""
    mark = UnsureMark.objects.filter(kind=kind, item=item).first()
    if mark is None:
        return False
    mark.delete()
    if actor is not None:
        log(
            kind,
            item,
            mark.matter_id,
            SuggestionAction.UNDO,
            actor,
            before={"unsure": str(mark.marked_by_id)},
        )
    return True
