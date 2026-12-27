"""File a `Märge` the way the retired `+ Märge · Tavaline` panel did.

No page writes one by itself since `Tavaline` left `+ Lisa` on 2026-10-07
(docs/adr/0143); its route went with INV-04 and its form after it. The rules of
a `Märge` are `workspace.add_procedural_development`'s — the use case «Lisa
teemale» and the seeds still call — and this helper hands it what a person would
have typed, so a test says `Tegevus`, `Kuupäev` and the boxes in one flat dict.

What it does not do is what only HTTP did: sign-in, visibility and the
writer check. Those are asserted on the real routes (`update_field`,
`add_engagement_compact`, …) in their own tests.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.dates import read_flexible_date
from app.core.errors import DomainError
from app.matters import workspace
from app.workflow.follow_ups import FollowUpClosureUnconfirmed
from app.workflow.models import StageVocabulary


@dataclass
class Filed:
    """What one save came to: stored, or refused with the use case's sentence."""

    result: Any = None
    error: str = ""
    closure_unconfirmed: bool = False

    @property
    def stored(self) -> bool:
        return self.result is not None


#: What the panel asked. Another name is a test's mistake, not an answer.
QUESTIONS = frozenset(
    {
        "title",
        "occurred_on",
        "stage",
        "as_next_step",
        "date_phase",
        "attachments",
        "confirm_follow_up_closure",
    }
)


def file_marge(*, matter: Any, author: Any, data: dict[str, Any] | None = None) -> Filed:
    """One save of what the panel's boxes held; a box left out is an empty one."""
    given = dict(data or {})
    assert set(given) <= QUESTIONS, sorted(set(given) - QUESTIONS)
    day = read_flexible_date(given.get("occurred_on") or "")
    assert not day.invalid, given["occurred_on"]
    # Read fresh, as a request does: a caller's instance may be older than what
    # an earlier save stored.
    matter = type(matter).objects.get(pk=matter.pk)
    stage = given.get("stage")
    uploads = given.get("attachments") or []
    try:
        result = workspace.add_procedural_development(
            matter=matter,
            author=author,
            title=(given.get("title") or "").strip(),
            occurred_on=day.value,
            stage=StageVocabulary.objects.get(pk=stage) if stage else None,
            as_next_step=bool(given.get("as_next_step")),
            date_phase=bool(given.get("date_phase")),
            uploads=uploads if isinstance(uploads, list | tuple) else [uploads],
            follow_ups_confirmed=given.get("confirm_follow_up_closure", False),
        )
    except FollowUpClosureUnconfirmed as refusal:
        return Filed(error=str(refusal), closure_unconfirmed=True)
    except DomainError as error:
        return Filed(error=str(error))
    return Filed(result=result)
