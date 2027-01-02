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

import re
import uuid
from collections.abc import Iterable
from typing import Any, NamedTuple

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
_ID = re.compile(r"[0-9a-fA-F]{8}(?:-?[0-9a-fA-F]{4}){3}-?[0-9a-fA-F]{12}")


def in_production() -> bool:
    return getattr(settings, "APPLICATION_ENVIRONMENT", "") == "production"


def ledger(user: Any) -> QuerySet[KodaProposal]:
    """The accepted proposals of the opinions and Teemad this reader may see, real data only."""
    from app.matters.models import Matter
    from app.submissions.models import Submission

    rows = KodaProposal.objects.filter(
        status=ProposalStatus.ACCEPTED,
        matter__in=Matter.objects.visible_to(user)
        .real_data()
        .without_onenote_archive()
        .values("pk"),
        submission__in=Submission.objects.visible_to(user).not_deleted().values("pk"),
    )
    return rows.filter(mocked=False) if in_production() else rows


class Place(NamedTuple):
    """What a count needs of a `ProposalOutcome` that points one way: plain values, because
    Statistika reads thousands of them for one page."""

    pk: Any
    stage: str
    outcome: str

    @property
    def order(self) -> int:
        return _STAGE_PLACE.get(self.stage, 99)


class Answer(NamedTuple):
    """One proposal's result: the lawyer's answer, else the place the model's guess rests on."""

    pk: Any
    verdict: str
    place: Place | None

    @property
    def guess(self) -> str:
        return GUESS[self.place.outcome] if self.place is not None else ""

    @property
    def said(self) -> str:
        return self.verdict or self.guess

    @property
    def basis(self) -> str:
        """Which of the three groups the proposal is in."""
        if self.verdict:
            return CONFIRMED
        return BY_AI if self.place is not None else UNKNOWN


def _named(*texts: Any) -> set[str]:
    """The ids a place's source names: its document's own, and any in its address."""
    return {
        found.replace("-", "").lower() for text in texts for found in _ID.findall(str(text or ""))
    }


def _hidden(user: Any, named: set[str]) -> set[str]:
    """Those of ``named`` that are documents of the register this reader may not open.

    A Riigikogu file's id is not a register document's, so it is never hidden."""
    from app.documents.models import Document

    if not named:
        return set()
    held = set(
        Document.objects.filter(pk__in=[uuid.UUID(text) for text in named]).values_list(
            "pk", flat=True
        )
    )
    if not held:
        return set()
    seen = Document.objects.visible_to(user).filter(pk__in=held).values_list("pk", flat=True)
    return {pk.hex for pk in held - set(seen)}


def readable(user: Any, rows: list[ProposalOutcome]) -> list[ProposalOutcome]:
    """``rows`` without those whose source is a register document this reader may not open."""
    named = {row.pk: _named(row.source_document, row.source_url) for row in rows}
    hidden = _hidden(user, set().union(*named.values()))
    return [row for row in rows if not named[row.pk] & hidden]


class Readings:
    """The model's reading of proposals for one reader, each read once however many figures ask."""

    def __init__(self, user: Any) -> None:
        self.user = user
        self._places: dict[Any, Place | None] = {}

    def answers(self, proposals: Iterable[tuple[Any, str]]) -> list[Answer]:
        """The result of each (id, lawyer's answer), in the order given."""
        asked = list(proposals)
        self._read({pk for pk, verdict in asked if not verdict} - self._places.keys())
        return [
            Answer(pk, str(verdict or ""), None if verdict else self._places[pk])
            for pk, verdict in asked
        ]

    def _read(self, keys: set[Any]) -> None:
        """Keep the place each proposal's guess rests on: the latest stage that points one way.

        The places of a proposal merged into another are that one's, where this reader may see
        the opinion they came from. Never one a person set aside.
        """
        from app.submissions.models import Submission

        if not keys:
            return
        # Two short questions: the outcomes' rows need no join then, and few proposals are merged.
        merged = KodaProposal.objects.filter(
            merged_into__in=keys,
            status=ProposalStatus.DISMISSED,
            submission__in=Submission.objects.visible_to(self.user).not_deleted().values("pk"),
        )
        if in_production():
            merged = merged.filter(mocked=False)
        into = dict(merged.values_list("pk", "merged_into_id"))
        chosen = KodaProposal.objects.filter(chosen_outcome__isnull=False)
        rows = (
            ProposalOutcome.objects.filter(proposal__in=[*keys, *into], outcome__in=list(GUESS))
            .filter(Q(current=True) | Q(pk__in=chosen.values("chosen_outcome")))
            .exclude(status=ProposalStatus.DISMISSED)
        )
        if in_production():
            rows = rows.filter(mocked=False)
        found = [
            (into.get(proposal, proposal), _named(document, url), Place(pk, stage, outcome))
            for proposal, document, url, pk, stage, outcome in rows.order_by(
                "created_at", "pk"
            ).values_list("proposal_id", "source_document", "source_url", "pk", "stage", "outcome")
        ]
        hidden = _hidden(self.user, set().union(*(named for _, named, _ in found)))
        latest: dict[Any, Place | None] = dict.fromkeys(keys)
        for key, named, place in found:
            held = latest[key]
            # Of two readings of one stage the newer: the rows come oldest first.
            if not named & hidden and (held is None or place.order >= held.order):
                latest[key] = place
        self._places.update(latest)
