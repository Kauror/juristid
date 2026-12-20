"""«Koja ettepanekute arvestamine» on the Teema's «AI» tab and on Haldus (docs/adr/0264 §6–§8).

The section shows this Teema's proposals in the ledger, grouped under the sent opinion they
came from (only opinions this reader may see). The model only points (owner, 20.12.2026):
under each proposal are the places it found at every stage, each with the source's passage,
its short reason and its guess («võib olla arvestatud», «ei paista arvestatud», «ei selgu»).
The lawyer decides: marks the proposal «Jah», «Osaliselt», «Ei» or «Ei tea» with a note in
their own words, chooses the place that shows it («Vali allikas»), rewords («Muuda»), merges
(«Ühenda»), removes («Eemalda») and restores («Taasta») proposals and adds one the model
missed («Lisa ettepanek»); `app.ai_helpers.ledger` does each and keeps its history. A chosen
place of a proposal marked «Jah» or «Osaliselt» may be taken on as a `Töövõidu kandidaat`.
A simulated (``mocked``) row is never shown in production.

Registered here, in one module, so a single import loads all of it: the section, its badge,
the three deciders and the Haldus panel.
"""

from __future__ import annotations

import uuid
from typing import Any

from django.conf import settings
from django.db.models import Q, QuerySet
from django.http import Http404

from app.ai_helpers import ledger, outcomes, runner
from app.ai_helpers import teema as ai_teema
from app.ai_helpers.enums import (
    STAGE_ORDER,
    VERDICT_ORDER,
    EvidenceLevel,
    Helper,
    ListingState,
    Outcome,
    ProposalStage,
    ProposalStatus,
    Verdict,
)
from app.ai_helpers.models import KodaProposal, OpinionListing, ProposalOutcome
from app.core.errors import DomainError

NOT_HERE = "Seda leidu sellel teemal ei ole."
UNKNOWN = "Tundmatu otsus."
#: Owner-facing refusal of «Lisa töövõidu kandidaadiks» on a place not chosen for a proposal
#: marked «Jah» or «Osaliselt».
NOT_CONFIRMED = "Töövõidu kandidaadiks saab lisada ainult kinnitatud tulemuse."
#: The marks a proposal may have for its chosen place to become a `Töövõidu kandidaat`.
VICTORY_VERDICTS = (Verdict.YES, Verdict.PARTLY)
#: The model's guess, in the words the owner approved (20.12.2026).
GUESS: dict[str, str] = {
    Outcome.REFLECTED: "võib olla arvestatud",
    Outcome.PARTIAL: "võib olla arvestatud",
    Outcome.NOT_REFLECTED: "ei paista arvestatud",
    Outcome.REVERSED: "ei paista arvestatud",
    Outcome.INSUFFICIENT: "ei selgu",
}
#: The evidence line of `riigikogu/views.py::propose_victory`, word for word.
LEVEL: dict[str, str] = {
    EvidenceLevel.DIRECT: "otsene tõend (juhtivkomisjoni muudatusettepanekute loetelu)",
    EvidenceLevel.SHARED: "ühine panus",
    EvidenceLevel.ALIGNMENT: "sisuline kokkulangevus, põhjuslikkust ei näita",
}


def _production() -> bool:
    return getattr(settings, "APPLICATION_ENVIRONMENT", "") == "production"


def _visible_opinions(user: Any, matter: Any) -> QuerySet[Any]:
    from app.submissions.models import Submission

    return Submission.objects.visible_to(user).filter(matter=matter)


def _all(user: Any, matter: Any) -> QuerySet[KodaProposal]:
    """Every proposal of this Teema whose opinion this reader may see, whatever its state."""
    rows = KodaProposal.objects.filter(
        matter=matter, submission__in=_visible_opinions(user, matter)
    )
    if _production():
        rows = rows.filter(mocked=False)
    return rows


def _proposals(user: Any, matter: Any) -> QuerySet[KodaProposal]:
    """This Teema's proposals in the ledger whose opinion this reader may see."""
    return _all(user, matter).filter(status=ProposalStatus.ACCEPTED)


def _owners(user: Any, matter: Any) -> QuerySet[KodaProposal]:
    """The proposals whose places are shown: those in the ledger and those merged into one."""
    return _all(user, matter).filter(
        Q(status=ProposalStatus.ACCEPTED)
        | Q(status=ProposalStatus.DISMISSED, merged_into__status=ProposalStatus.ACCEPTED)
    )


def _outcomes(proposals: QuerySet[KodaProposal]) -> QuerySet[ProposalOutcome]:
    """The current places of ``proposals``, never one a person set aside.

    A place a lawyer chose («Vali allikas») stays shown when a later reading of the same
    stage has replaced it as the current one: the lawyer's choice never disappears."""
    chosen = KodaProposal.objects.filter(pk__in=proposals.values("pk")).values("chosen_outcome")
    rows = (
        ProposalOutcome.objects.filter(proposal__in=proposals)
        .filter(Q(current=True) | Q(pk__in=chosen))
        .exclude(status=ProposalStatus.DISMISSED)
    )
    if _production():
        rows = rows.filter(mocked=False)
    return rows


def _key(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise Http404(NOT_HERE) from None


def _pointer(row: ProposalOutcome, chosen: Any) -> dict[str, Any]:
    return {
        "row": row,
        "stage": row.stage_label or ProposalStage(row.stage).label,
        "guess": GUESS.get(str(row.outcome), GUESS[Outcome.INSUFFICIENT]),
        "chosen": row.pk == chosen,
    }


@ai_teema.section(Helper.OUTCOMES)
def section(user: Any, matter: Any) -> dict[str, Any]:
    owners = list(
        _owners(user, matter)
        .select_related("submission", "marked_by", "repeats")
        .order_by("-submission__sent_at", "submission_id", "position")
    )
    order = {str(stage): place for place, stage in enumerate(STAGE_ORDER)}
    by_owner: dict[Any, list[ProposalOutcome]] = {}
    for row in _outcomes(_owners(user, matter)):
        by_owner.setdefault(row.proposal_id, []).append(row)
    merged: dict[Any, list[KodaProposal]] = {}
    for proposal in owners:
        if proposal.merged_into_id is not None:
            merged.setdefault(proposal.merged_into_id, []).append(proposal)
    # Opinions read with nothing listed still get a place to add a proposal by hand.
    listed = OpinionListing.objects.filter(
        submission__in=_visible_opinions(user, matter), state=ListingState.DONE
    ).select_related("submission")
    opinions: dict[Any, Any] = {}
    for proposal in owners:
        opinions.setdefault(proposal.submission_id, proposal.submission)
    for listing in listed:
        opinions.setdefault(listing.submission_id, listing.submission)
    groups: dict[Any, dict[str, Any]] = {
        pk: {"opinion": opinion, "proposals": []} for pk, opinion in opinions.items()
    }
    for proposal in owners:
        if proposal.status != ProposalStatus.ACCEPTED:
            continue
        family = [proposal, *merged.get(proposal.pk, [])]
        rows = sorted(
            (row for member in family for row in by_owner.get(member.pk, [])),
            key=lambda r: (order.get(str(r.stage), len(order)), r.created_at),
        )
        groups[proposal.submission_id]["proposals"].append(
            {
                "proposal": proposal,
                "passages": [m.quote for m in family if m.quote],
                "merged": merged.get(proposal.pk, []),
                # The listing's guess that this one repeats an earlier ask still in the ledger.
                "repeat": proposal.repeats
                if proposal.repeats is not None
                and proposal.repeats.status == ProposalStatus.ACCEPTED
                else None,
                "pointers": [_pointer(row, proposal.chosen_outcome_id) for row in rows],
                "victory": proposal.verdict in VICTORY_VERDICTS
                and proposal.chosen_outcome_id is not None
                and matter.is_open,
            }
        )
    ordered = sorted(
        groups.values(),
        key=lambda g: (
            g["opinion"].sent_at is None,
            -(g["opinion"].sent_at.timestamp() if g["opinion"].sent_at else 0),
            str(g["opinion"].pk),
        ),
    )
    removed = list(
        _all(user, matter)
        .filter(status=ProposalStatus.DISMISSED, decided_by__isnull=False)
        .select_related("merged_into")
        .order_by("-decided_at")
    )
    return {
        "template": "matters/_ai_outcomes.html",
        "groups": ordered,
        "removed": removed,
        "verdicts": [(str(v), str(v.label)) for v in VERDICT_ORDER],
    }


@ai_teema.badge(Helper.OUTCOMES)
def badge(user: Any, matter: Any) -> tuple[int, bool]:
    """Proposals not marked yet that have a place to look at; whether there are any at all."""
    proposals = _proposals(user, matter)
    pointed = _outcomes(_owners(user, matter)).exclude(outcome=Outcome.INSUFFICIENT)
    owners = set(pointed.values_list("proposal_id", flat=True))
    waiting = proposals.filter(verdict="").filter(Q(pk__in=owners) | Q(merged__pk__in=owners))
    return waiting.distinct().count(), proposals.exists()


@ai_teema.decider("arvestamine", Helper.OUTCOMES)
def decide_outcome(user: Any, matter: Any, key: str, decision: str, post: Any) -> str:
    """A place the model found: «Vali allikas», «Jäta kõrvale», «Lisa töövõidu kandidaadiks»."""
    row = (
        _outcomes(_owners(user, matter))
        .select_related("proposal__merged_into")
        .filter(pk=_key(key))
        .first()
    )
    if row is None:
        raise Http404(NOT_HERE)
    proposal = row.proposal.merged_into or row.proposal
    if decision == "vali":
        ledger.choose_source(row, actor=user, proposal=proposal)
        return "Allikas valitud."
    if decision == "jata":
        outcomes.decide(row, actor=user, accept=False)
        return f"{ProposalStatus.DISMISSED.label}."
    if decision == "toovoit":
        return _victory(row, proposal=proposal, matter=matter, actor=user)
    raise DomainError(UNKNOWN)


def _victory(row: ProposalOutcome, *, proposal: KodaProposal, matter: Any, actor: Any) -> str:
    """«Lisa töövõidu kandidaadiks», as `riigikogu.views.propose_victory` does it."""
    from app.intelligence.services import add_work_victory_candidate

    proposal.refresh_from_db()
    if (
        proposal.status != ProposalStatus.ACCEPTED
        or proposal.verdict not in VICTORY_VERDICTS
        or proposal.chosen_outcome_id != row.pk
    ):
        raise DomainError(NOT_CONFIRMED)
    level = LEVEL.get(str(row.evidence_level), "tõendeid napib")
    if row.evidence_level == EvidenceLevel.DIRECT and row.stage != ProposalStage.READING:
        level = "otsene tõend"  # not the committee's list: the ministry's table or the act
    detail = f"{row.quote}\n\nTõendi tugevus: {level}."
    if proposal.note:
        detail += f"\n\n{proposal.note}"
    add_work_victory_candidate(
        matter=matter,
        title=(proposal.text or "Koja ettepanek")[:500],
        detail=detail + (" See on mudeli simuleeritud näidis." if row.mocked else ""),
        source_url=row.source_url,
        actor=actor,
        source_text=row.quote[:2000],
    )
    return "Töövõidu kandidaat lisatud. Kinnitab inimene teema lehel."


@ai_teema.decider("ettepanek", Helper.OUTCOMES)
def decide_proposal(user: Any, matter: Any, key: str, decision: str, post: Any) -> str:
    """A proposal: mark it, reword, merge, remove or restore it."""
    if decision == "uhenda":
        chosen = [_key(value) for value in post.getlist("koos")]
        found = list(_proposals(user, matter).filter(pk__in=chosen).select_related("submission"))
        if len(found) != len(set(chosen)):
            raise Http404(NOT_HERE)
        ledger.merge(found, actor=user)
        return "Ettepanekud ühendati."
    if decision == "taasta":
        held = (
            _all(user, matter)
            .filter(pk=_key(key), status=ProposalStatus.DISMISSED, decided_by__isnull=False)
            .first()
        )
        if held is None:
            raise Http404(NOT_HERE)
        ledger.restore(held, actor=user)
        return "Ettepanek taastati."
    proposal = _proposals(user, matter).filter(pk=_key(key)).first()
    if proposal is None:
        if not _all(user, matter).filter(pk=_key(key)).exists():
            raise Http404(NOT_HERE)
        raise DomainError(ledger.NOT_IN_LEDGER)
    if decision == "margi":
        ledger.mark(
            proposal,
            actor=user,
            verdict=str(post.get("hinnang", "")),
            note=str(post.get("markus", "")),
        )
        return "Hinnang salvestatud."
    if decision == "muuda":
        ledger.edit(proposal, actor=user, text=str(post.get("tekst", "")))
        return "Ettepanek muudetud."
    if decision in ("eemalda", "jata"):
        ledger.remove(proposal, actor=user)
        return "Ettepanek eemaldati."
    raise DomainError(UNKNOWN)


@ai_teema.decider("arvamus", Helper.OUTCOMES)
def decide_opinion(user: Any, matter: Any, key: str, decision: str, post: Any) -> str:
    """«Lisa ettepanek» to one of this Teema's sent opinions in the helper's scope."""
    from app.submissions.enums import SubmissionStatus

    opinion = (
        _visible_opinions(user, matter).filter(pk=_key(key), status=SubmissionStatus.SENT).first()
    )
    if opinion is None:
        raise Http404(NOT_HERE)
    if decision != "lisa":
        raise DomainError(UNKNOWN)
    ledger.add(opinion, actor=user, text=str(post.get("tekst", "")))
    return "Ettepanek lisatud."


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
