"""What became of each of koda's proposals, and who says so (docs/adr/0264, amendment 27.12.2026).

A proposal of the ledger is in exactly one of three groups:

* **confirmed**: a lawyer answered «Kas arvestati?». Only their answer counts then, whatever the
  model found;
* **AI**: nobody has answered, and the model found a place that points one way: the guess of the
  latest stage, the one the Teema's «AI» tab offers as the dashed answer (`outcomes_teema`);
* **unknown**: neither.

Statistika, «Küsi andmetelt» and ChatGPT's tool all read the groups here, so a guess is never
added to a lawyer's answer anywhere. «Pole kindel» and a reworded text are no answer: the
proposal stays unconfirmed.

A place read from a document the reader may not open is no place for them: neither its passage
nor its guess reaches them, and in a read that leaves «Piiratud» out (docs/adr/0282) not its
count either.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from django.conf import settings
from django.db.models import Q, QuerySet

from app.ai_helpers.enums import (
    STAGE_ORDER,
    Outcome,
    ProposalStatus,
    Verdict,
)
from app.ai_helpers.models import KodaProposal, ProposalOutcome

CONFIRMED, BY_AI, UNKNOWN = "confirmed", "ai", "unknown"

#: The answer a reading points to; «ei selgu» points nowhere. `outcomes_teema.SUGGEST` is the
#: same for the Teema's tab, and a test holds the two together.
GUESS: dict[str, str] = {
    Outcome.REFLECTED: Verdict.YES,
    Outcome.PARTIAL: Verdict.PARTLY,
    Outcome.NOT_REFLECTED: Verdict.NO,
    Outcome.REVERSED: Verdict.NO,
}

_STAGE_PLACE = {str(stage): place for place, stage in enumerate(STAGE_ORDER)}


def in_production() -> bool:
    return getattr(settings, "APPLICATION_ENVIRONMENT", "") == "production"


def ledger(user: Any) -> QuerySet[KodaProposal]:
    """The accepted proposals of the opinions and Teemad this reader may see, real data only."""
    from app.matters.models import Matter
    from app.submissions.models import Submission

    rows = KodaProposal.objects.filter(
        status=ProposalStatus.ACCEPTED,
        matter__in=Matter.objects.visible_to(user).real_data().values("pk"),
        submission__in=Submission.objects.visible_to(user).not_deleted().values("pk"),
    )
    return rows.filter(mocked=False) if in_production() else rows


def basis_of(verdict: str, guess: str) -> str:
    """Which of the three groups a proposal is in."""
    if verdict:
        return CONFIRMED
    return BY_AI if guess else UNKNOWN


def _document_ids(row: ProposalOutcome) -> set[uuid.UUID]:
    """The ids a place's source names: its document's own, and any in its address."""
    found: set[uuid.UUID] = set()
    for text in (row.source_document, *str(row.source_url or "").split("/")):
        try:
            found.add(uuid.UUID(str(text)))
        except ValueError:
            continue
    return found


def readable(user: Any, rows: list[ProposalOutcome]) -> list[ProposalOutcome]:
    """``rows`` without those whose source is a document of the register this reader may not open.

    A Riigikogu file's id is not a register document's, so those always stay."""
    from app.documents.models import Document

    named = {row.pk: _document_ids(row) for row in rows}
    every = set().union(*named.values())
    if not every:
        return rows
    hidden = set(
        Document.objects.filter(pk__in=every)
        .exclude(pk__in=Document.objects.visible_to(user).filter(pk__in=every).values("pk"))
        .values_list("pk", flat=True)
    )
    return [row for row in rows if not named[row.pk] & hidden] if hidden else rows


def places(user: Any, proposals: Iterable[Any]) -> dict[Any, list[ProposalOutcome]]:
    """The places of each proposal (ids) that point one way, the earliest stage first.

    The places of a proposal merged into another are that one's, where this reader may see the
    opinion they came from. Never one a person set aside.
    """
    from app.submissions.models import Submission

    keys = list(proposals)
    if not keys:
        return {}
    rows = (
        ProposalOutcome.objects.filter(
            Q(proposal__in=keys)
            | Q(
                proposal__merged_into__in=keys,
                proposal__status=ProposalStatus.DISMISSED,
                proposal__submission__in=Submission.objects.visible_to(user)
                .not_deleted()
                .values("pk"),
            )
        )
        .filter(
            Q(current=True)
            | Q(
                pk__in=KodaProposal.objects.filter(chosen_outcome__isnull=False).values(
                    "chosen_outcome"
                )
            )
        )
        .filter(outcome__in=list(GUESS))
        .exclude(status=ProposalStatus.DISMISSED)
        .select_related("proposal")
        .only(
            "proposal__merged_into",
            "stage",
            "stage_label",
            "outcome",
            "evidence_level",
            "created_at",
            "source_document",
            "source_url",
        )
    )
    if in_production():
        rows = rows.filter(mocked=False, proposal__mocked=False)
    wanted = set(keys)
    found: dict[Any, list[ProposalOutcome]] = {}
    for row in readable(user, list(rows)):
        own = row.proposal_id in wanted
        found.setdefault(row.proposal_id if own else row.proposal.merged_into_id, []).append(row)
    for own_places in found.values():
        own_places.sort(key=lambda r: (_STAGE_PLACE.get(str(r.stage), 99), r.created_at))
    return found


def guessed(own_places: list[ProposalOutcome] | None) -> tuple[str, ProposalOutcome | None]:
    """The model's guess and the place it rests on: the latest stage's; "" and None without one."""
    if not own_places:
        return "", None
    place = own_places[-1]
    return str(GUESS[str(place.outcome)]), place
