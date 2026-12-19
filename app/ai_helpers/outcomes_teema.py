"""«Koja ettepanekute arvestamine» on the Teema's «AI» tab and on Haldus (docs/adr/0264 §6–§8).

The section shows this Teema's proposals in the ledger, grouped under the sent opinion
they came from (only opinions this reader may see), and what became of each at every
stage. An outcome waits for a person's «Kinnita» or «Jäta kõrvale»; a confirmed one
that found the proposal reflected, in part or reversed may be taken on as a
`Töövõidu kandidaat` through the existing service. A proposal itself may be set aside.
A simulated (``mocked``) row is never shown in production.

Registered here, in one module, so a single import loads all of it: the section, its
badge, the two deciders and the Haldus panel.
"""

from __future__ import annotations

import uuid
from typing import Any

from django.conf import settings
from django.db.models import QuerySet
from django.http import Http404

from app.ai_helpers import outcomes, proposal_listing, runner
from app.ai_helpers import teema as ai_teema
from app.ai_helpers.enums import (
    STAGE_ORDER,
    EvidenceLevel,
    Helper,
    ListingState,
    Outcome,
    ProposalStage,
    ProposalStatus,
)
from app.ai_helpers.models import KodaProposal, OpinionListing, ProposalOutcome
from app.core.errors import DomainError

NOT_HERE = "Seda leidu sellel teemal ei ole."
UNKNOWN = "Tundmatu otsus."
#: Owner-facing refusal of «Lisa töövõidu kandidaadiks» on an outcome not confirmed.
NOT_CONFIRMED = "Töövõidu kandidaadiks saab lisada ainult kinnitatud tulemuse."
#: The outcomes a person may take on as a `Töövõidu kandidaat`.
VICTORY_OUTCOMES = (Outcome.REFLECTED, Outcome.PARTIAL, Outcome.REVERSED)
#: The evidence line of `riigikogu/views.py::propose_victory`, word for word.
LEVEL: dict[str, str] = {
    EvidenceLevel.DIRECT: "otsene tõend (juhtivkomisjoni muudatusettepanekute loetelu)",
    EvidenceLevel.SHARED: "ühine panus",
    EvidenceLevel.ALIGNMENT: "sisuline kokkulangevus, põhjuslikkust ei näita",
}


def _production() -> bool:
    return getattr(settings, "APPLICATION_ENVIRONMENT", "") == "production"


def _proposals(user: Any, matter: Any) -> QuerySet[KodaProposal]:
    """This Teema's proposals in the ledger whose opinion this reader may see."""
    from app.submissions.models import Submission

    rows = KodaProposal.objects.filter(
        matter=matter,
        status=ProposalStatus.ACCEPTED,
        submission__in=Submission.objects.visible_to(user).filter(matter=matter),
    )
    if _production():
        rows = rows.filter(mocked=False)
    return rows


def _outcomes(proposals: QuerySet[KodaProposal]) -> QuerySet[ProposalOutcome]:
    rows = ProposalOutcome.objects.filter(proposal__in=proposals, current=True)
    if _production():
        rows = rows.filter(mocked=False)
    return rows


def _key(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise Http404(NOT_HERE) from None


@ai_teema.section(Helper.OUTCOMES)
def section(user: Any, matter: Any) -> dict[str, Any]:
    proposals = list(
        _proposals(user, matter)
        .select_related("submission")
        .order_by("-submission__sent_at", "submission_id", "position")
    )
    order = {str(stage): place for place, stage in enumerate(STAGE_ORDER)}
    by_proposal: dict[Any, list[ProposalOutcome]] = {}
    for row in _outcomes(_proposals(user, matter)).select_related("decided_by"):
        by_proposal.setdefault(row.proposal_id, []).append(row)
    waiting = set(
        outcomes.waiting(_outcomes(_proposals(user, matter))).values_list("pk", flat=True)
    )
    groups: list[dict[str, Any]] = []
    for proposal in proposals:
        if not groups or groups[-1]["opinion"].pk != proposal.submission_id:
            groups.append({"opinion": proposal.submission, "proposals": []})
        rows = sorted(
            by_proposal.get(proposal.pk, []),
            key=lambda r: (order.get(str(r.stage), len(order)), r.created_at),
        )
        groups[-1]["proposals"].append(
            {
                "proposal": proposal,
                "outcomes": [
                    {
                        "row": row,
                        "stage": row.stage_label or ProposalStage(row.stage).label,
                        "waiting": row.pk in waiting,
                        "victory": row.status == ProposalStatus.ACCEPTED
                        and row.outcome in VICTORY_OUTCOMES,
                    }
                    for row in rows
                ],
            }
        )
    return {"template": "matters/_ai_outcomes.html", "groups": groups}


@ai_teema.badge(Helper.OUTCOMES)
def badge(user: Any, matter: Any) -> tuple[int, bool]:
    proposals = _proposals(user, matter)
    return outcomes.waiting(_outcomes(proposals)).count(), proposals.exists()


@ai_teema.decider("arvestamine", Helper.OUTCOMES)
def decide_outcome(user: Any, matter: Any, key: str, decision: str, post: Any) -> str:
    row = (
        _outcomes(_proposals(user, matter)).select_related("proposal").filter(pk=_key(key)).first()
    )
    if row is None:
        raise Http404(NOT_HERE)
    if decision in ("kinnita", "jata"):
        outcomes.decide(row, actor=user, accept=decision == "kinnita")
        status = ProposalStatus.ACCEPTED if decision == "kinnita" else ProposalStatus.DISMISSED
        return f"{status.label}."
    if decision == "toovoit":
        return _victory(row, matter=matter, actor=user)
    raise DomainError(UNKNOWN)


def _victory(row: ProposalOutcome, *, matter: Any, actor: Any) -> str:
    """«Lisa töövõidu kandidaadiks», as `riigikogu.views.propose_victory` does it."""
    from app.intelligence.services import add_work_victory_candidate

    if (
        not row.current
        or row.status != ProposalStatus.ACCEPTED
        or row.outcome not in VICTORY_OUTCOMES
    ):
        raise DomainError(NOT_CONFIRMED)
    level = LEVEL.get(str(row.evidence_level), "tõendeid napib")
    if row.evidence_level == EvidenceLevel.DIRECT and row.stage != ProposalStage.READING:
        level = "otsene tõend"  # not the committee's list: the ministry's table or the act
    add_work_victory_candidate(
        matter=matter,
        title=(row.proposal.text or "Koja ettepanek")[:500],
        detail=f"{row.quote}\n\nTõendi tugevus: {level}."
        + (" See on mudeli simuleeritud näidis." if row.mocked else ""),
        source_url=row.source_url,
        actor=actor,
        source_text=row.quote[:2000],
    )
    return "Töövõidu kandidaat lisatud. Kinnitab inimene teema lehel."


@ai_teema.decider("ettepanek", Helper.OUTCOMES)
def decide_proposal(user: Any, matter: Any, key: str, decision: str, post: Any) -> str:
    proposal = _proposals(user, matter).filter(pk=_key(key)).first()
    if proposal is None:
        # A proposal of this Teema already set aside is a decided one, not a stranger.
        held = KodaProposal.objects.filter(pk=_key(key), matter=matter).first()
        if held is None or not _visible(user, held):
            raise Http404(NOT_HERE)
        raise DomainError(proposal_listing.ALREADY)
    if decision == "jata":
        proposal_listing.set_aside(proposal, actor=user)
        return "Ettepanek jäeti kõrvale."
    raise DomainError(UNKNOWN)


def _visible(user: Any, proposal: KodaProposal) -> bool:
    from app.submissions.models import Submission

    return Submission.objects.visible_to(user).filter(pk=proposal.submission_id).exists()


# -- Haldus → AI abilised -----------------------------------------------------------


@runner.panel(Helper.OUTCOMES)
def panel() -> dict[str, Any]:
    from django.db.models import Count

    listed = OpinionListing.objects.all()
    proposals = KodaProposal.objects.all()
    results = ProposalOutcome.objects.filter(proposal__status=ProposalStatus.ACCEPTED)
    if _production():
        listed = listed.filter(mocked=False)
        proposals = proposals.filter(mocked=False)
        results = results.filter(mocked=False, proposal__mocked=False)
    listings = list(listed.select_related("submission__matter").order_by("-updated_at")[:20])
    counted = dict(
        proposals.filter(
            submission_id__in=[row.submission_id for row in listings],
            status=ProposalStatus.ACCEPTED,
        )
        .values("submission_id")
        .annotate(n=Count("pk"))
        .values_list("submission_id", "n")
        .order_by()
    )
    states = dict(listed.values_list("state").annotate(n=Count("pk")).order_by())
    rejected = proposals.filter(status=ProposalStatus.REJECTED)
    return {
        "template": "haldus/_ai_helper_outcomes.html",
        "listings": [
            {"listing": row, "accepted": counted.get(row.submission_id, 0)} for row in listings
        ],
        "rejected": list(
            rejected.select_related("submission__matter").order_by("-created_at")[:50]
        ),
        "counts": {
            "done": states.get(ListingState.DONE, 0),
            "failed": states.get(ListingState.FAILED, 0),
            "rejected": rejected.count(),
            "waiting": outcomes.waiting(results).count(),
        },
    }
