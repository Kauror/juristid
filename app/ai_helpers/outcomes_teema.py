"""«Koja ettepanekute arvestamine» on the Teema's «AI» tab and on Haldus (docs/adr/0264 §6–§8).

The section shows this Teema's proposals in the ledger, grouped under the sent opinion they
came from (only opinions this reader may see). The model only points (owner, 20.12.2026):
under each proposal are the places it found at every stage, each with the source's passage,
its short reason and its guess, drawn as ✓ or ✕ on the proposal's line of stages (owner,
20.12.2026, mockup 3). The lawyer answers «Kas arvestati?» «Jah», «Osaliselt» or «Ei» with a
note in their own words; the model's guess is the dashed answer. «Kinnita» on a place gives the
answer that place points to, «Jäta kõrvale» hides it (owner, 28.12.2026). Either way the place
that shows the answer is kept with it, and nobody is asked for it. The lawyer rewords
(«Muuda»), merges
(«Ühenda»), removes («Eemalda») and restores («Taasta») proposals and adds one the model
missed («Lisa ettepanek»); `app.ai_helpers.ledger` does each and keeps its history. A chosen
place of a proposal marked «Jah» or «Osaliselt» may be taken on as a `Töövõidu kandidaat`.
A simulated (``mocked``) row is never shown in production.

Registered here, in one module, so a single import loads all of it: the section, its badge,
the three deciders and the Haldus panel.
"""

from __future__ import annotations

import difflib
import uuid
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import BooleanField, ExpressionWrapper, Q, QuerySet
from django.db.models.functions import Coalesce
from django.http import Http404

from app.ai_helpers import ledger, outcomes, runner, suggestions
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
    SuggestionKind,
    Verdict,
)
from app.ai_helpers.models import KodaProposal, OpinionListing, ProposalOutcome
from app.core.errors import DomainError

NOT_HERE = "Seda leidu sellel teemal ei ole."
UNKNOWN = "Tundmatu otsus."
#: Owner-facing refusal of «Lisa töövõidu kandidaadiks» on a place not chosen for a proposal
#: marked «Jah» or «Osaliselt».
VICTORY_ADDED = "Töövõidu kandidaat lisatud. Kinnitab inimene lehel Haldus → Osakonna töökorraldus."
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
#: The answer to «Kas arvestati?» the model's guess suggests (the dashed button).
SUGGEST: dict[str, str] = {
    Outcome.REFLECTED: Verdict.YES,
    Outcome.PARTIAL: Verdict.PARTLY,
    Outcome.NOT_REFLECTED: Verdict.NO,
    Outcome.REVERSED: Verdict.NO,
}
#: The mark on a stage of the proposal's line: ✓, ✕ or – when the model could not tell.
STEP: dict[str, str] = {
    Outcome.REFLECTED: "yes",
    Outcome.PARTIAL: "yes",
    Outcome.NOT_REFLECTED: "no",
    Outcome.REVERSED: "no",
}
#: Words in a row shared by koda's passage and the law's text before they are marked.
SHARED_RUN = 3
#: The evidence line of `riigikogu/views.py::propose_victory`, word for word.
LEVEL: dict[str, str] = {
    EvidenceLevel.DIRECT: "otsene tõend (juhtivkomisjoni muudatusettepanekute loetelu)",
    EvidenceLevel.SHARED: "ühine panus",
    EvidenceLevel.ALIGNMENT: "sisuline kokkulangevus, põhjuslikkust ei näita",
}


def _production() -> bool:
    return getattr(settings, "APPLICATION_ENVIRONMENT", "") == "production"


def _visible_opinions(user: Any, matter: Any) -> QuerySet[Any]:
    """The opinions this reader may see: this Teema's, or with None every Teema's they may
    open (Haldus → «Ootab otsust», docs/adr/0283)."""
    from app.matters.models import Matter
    from app.submissions.models import Submission

    rows = Submission.objects.visible_to(user).not_deleted()
    if matter is None:
        return rows.filter(matter__in=Matter.objects.visible_to(user).without_onenote_archive())
    return rows.filter(matter=matter)


def _all(user: Any, matter: Any) -> QuerySet[KodaProposal]:
    """Every proposal of this Teema whose opinion this reader may see, whatever its state."""
    rows = KodaProposal.objects.filter(submission__in=_visible_opinions(user, matter))
    if matter is not None:
        rows = rows.filter(matter=matter)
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

    A place kept with a lawyer's answer stays shown when a later reading of the same stage
    has replaced it as the current one: what the answer rests on never disappears."""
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
        "step": STEP.get(str(row.outcome), "unclear"),
        # What «Kinnita» on it answers; "" when the model could not tell.
        "answer": str(SUGGEST.get(str(row.outcome), "")),
        "chosen": row.pk == chosen,
    }


def _plain(text: str) -> str:
    return " ".join(str(text or "").split()).casefold()


def _token(word: str) -> str:
    return word.casefold().strip(".,;:!?()[]«»\"'„“”…–-")


def shared(text: str, other: str) -> list[tuple[str, bool]]:
    """``text`` in runs of words, each marked when it is a run of at least `SHARED_RUN`
    words that ``other`` has too: what koda asked and what the law says, side by side."""
    words = str(text or "").split()
    if not words:
        return []
    matcher = difflib.SequenceMatcher(
        None,
        [_token(w) for w in words],
        [_token(w) for w in str(other or "").split()],
        autojunk=False,
    )
    hit = [False] * len(words)
    for block in matcher.get_matching_blocks():
        if block.size >= SHARED_RUN:
            hit[block.a : block.a + block.size] = [True] * block.size
    runs: list[tuple[str, bool]] = []
    for word, marked in zip(words, hit, strict=True):
        if runs and runs[-1][1] == marked:
            runs[-1] = (f"{runs[-1][0]} {word}", marked)
        else:
            runs.append((word, marked))
    return runs


def _places(rows: list[ProposalOutcome]) -> list[ProposalOutcome]:
    """The places a lawyer's answer may rest on: every one but «ei selgu», earliest first."""
    return [row for row in rows if row.outcome != Outcome.INSUFFICIENT]


def _suggest(rows: list[ProposalOutcome]) -> str:
    """The answer the model's latest guess suggests, or "" when it could not tell."""
    for row in reversed(rows):
        if str(row.outcome) in SUGGEST:
            return str(SUGGEST[str(row.outcome)])
    return ""


def _item(
    proposal: KodaProposal,
    family: list[KodaProposal],
    rows: list[ProposalOutcome],
    *,
    merged: list[KodaProposal],
    matter: Any,
    has_victory: bool,
) -> dict[str, Any]:
    passages = [m.quote for m in family if m.quote]
    pointers = [_pointer(row, proposal.chosen_outcome_id) for row in rows]
    seen: list[tuple[str, str]] = []
    for pointer in pointers:
        quote = _plain(pointer["row"].quote)
        read = (quote, pointer["answer"])
        # A later stage quoting the same passage is one line, unless it is the chosen place or
        # is read differently: then it has its own «Kinnita».
        pointer["same"] = bool(quote) and read in seen and not pointer["chosen"]
        if quote:
            seen.append(read)
        lead = passages[0] if passages else ""
        pointer["law"] = (
            shared(pointer["row"].quote, lead)
            if pointer["step"] == "yes"
            else [(pointer["row"].quote, False)]
        )
    first = next((p for p in pointers if p["step"] == "yes"), None)
    return {
        "proposal": proposal,
        "passages": passages,
        # koda's words, the ones the first ✓ place shares marked.
        "asked": [
            shared(passage, first["row"].quote) if first else [(passage, False)]
            for passage in passages
        ],
        "merged": merged,
        # The listing's guess that this one repeats an earlier ask still in the ledger.
        "repeat": proposal.repeats
        if proposal.repeats is not None and proposal.repeats.status == ProposalStatus.ACCEPTED
        else None,
        "pointers": pointers,
        "suggest": _suggest(rows),
        # What the section's dot and the tab's number count (`_awaiting`).
        "waits": not proposal.verdict and bool(_places(rows)),
        "victory": proposal.verdict in VICTORY_VERDICTS
        and proposal.chosen_outcome_id is not None
        and matter.is_open
        and not has_victory,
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
    taken = ledger.with_victory(owners)
    for proposal in owners:
        if proposal.status != ProposalStatus.ACCEPTED:
            continue
        family = [proposal, *merged.get(proposal.pk, [])]
        rows = sorted(
            (row for member in family for row in by_owner.get(member.pk, [])),
            key=lambda r: (order.get(str(r.stage), len(order)), r.created_at),
        )
        groups[proposal.submission_id]["proposals"].append(
            _item(
                proposal,
                family,
                rows,
                merged=merged.get(proposal.pk, []),
                matter=matter,
                has_victory=proposal.pk in taken,
            )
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
    items = [item for group in ordered for item in group["proposals"]]
    return {
        "template": "matters/_ai_outcomes.html",
        "tally": {
            "total": len(items),
            "yes": sum(1 for i in items if i["suggest"] in VICTORY_VERDICTS),
            "no": sum(1 for i in items if i["suggest"] == Verdict.NO),
            "reviewed": sum(1 for i in items if i["proposal"].verdict),
        },
        "waiting": sum(1 for i in items if i["waits"]),
        "groups": ordered,
        "removed": removed,
        "verdicts": [(str(v), str(v.label)) for v in VERDICT_ORDER],
    }


def _whose(rows: QuerySet[ProposalOutcome]) -> QuerySet[Any]:
    """The proposals ``rows`` are places of; a merged proposal's place is the other one's. One
    list for the whole query: asked again for every proposal it took seconds (ADR 0283)."""
    return (
        rows.order_by()
        .annotate(whose=Coalesce("proposal__merged_into_id", "proposal_id"))
        .values("whose")
    )


def _awaiting(user: Any, matter: Any) -> QuerySet[KodaProposal]:
    """Proposals nobody has marked that have a place to look at, their own or one of a
    proposal merged into them."""
    pointed = _outcomes(_owners(user, matter)).exclude(outcome=Outcome.INSUFFICIENT)
    return _proposals(user, matter).filter(pk__in=_whose(pointed), verdict="")


@ai_teema.badge(Helper.OUTCOMES)
def badge(user: Any, matter: Any) -> tuple[int, bool]:
    """Proposals not marked yet that have a place to look at; whether there are any at all."""
    return _awaiting(user, matter).count(), _proposals(user, matter).exists()


# -- every Teema at once: Haldus → «Ootab otsust» (docs/adr/0283) -----------------------


def _pointing(user: Any, readings: tuple[str, ...]) -> ExpressionWrapper:
    """Whether one of the places `places_of` finds says so: the same rows, so that a filter
    and the row it lists never disagree."""
    said = _outcomes(_owners(user, None)).filter(outcome__in=readings)
    return ExpressionWrapper(Q(pk__in=_whose(said)), output_field=BooleanField())


def waiting_everywhere(user: Any) -> QuerySet[KodaProposal]:
    """Every waiting proposal this reader may see. Each row carries what its places say:
    ``says_yes``, ``says_partly``, ``says_no``; more than one means the places disagree."""
    return _awaiting(user, None).annotate(
        says_yes=_pointing(user, (Outcome.REFLECTED,)),
        says_partly=_pointing(user, (Outcome.PARTIAL,)),
        says_no=_pointing(user, (Outcome.NOT_REFLECTED, Outcome.REVERSED)),
    )


def proposals_everywhere(user: Any) -> QuerySet[KodaProposal]:
    """Every proposal in the ledger this reader may see."""
    return _proposals(user, None)


def places_of(user: Any, proposals: list[KodaProposal]) -> dict[Any, list[ProposalOutcome]]:
    """The places a lawyer's answer to each of ``proposals`` may rest on, earliest first; the
    places of a proposal merged into one are that one's."""
    keys = [proposal.pk for proposal in proposals]
    family = _owners(user, None).filter(Q(pk__in=keys) | Q(merged_into__in=keys))
    order = {str(stage): place for place, stage in enumerate(STAGE_ORDER)}
    found: dict[Any, list[ProposalOutcome]] = {key: [] for key in keys}
    for row in _places(list(_outcomes(family).select_related("proposal"))):
        owner = row.proposal_id if row.proposal_id in found else row.proposal.merged_into_id
        found[owner].append(row)
    for rows in found.values():
        rows.sort(key=lambda r: (order.get(str(r.stage), len(order)), r.created_at))
    return found


def offered(rows: list[ProposalOutcome]) -> str:
    """The answer every place of ``rows`` points to, or "" when they disagree."""
    said = {SUGGEST[str(row.outcome)] for row in rows if str(row.outcome) in SUGGEST}
    return str(said.pop()) if len(said) == 1 else ""


def passages(rows: list[ProposalOutcome]) -> list[ProposalOutcome]:
    """One place for each different passage and reading of it: the earliest. The same passage
    read as «Jah» at one stage and «Ei» at another is two, so the disagreement shows."""
    seen: dict[tuple[str, str], ProposalOutcome] = {}
    for row in rows:
        said = str(SUGGEST.get(str(row.outcome), row.outcome))
        seen.setdefault((_plain(row.quote) or str(row.pk), said), row)
    return list(seen.values())


def runs_of(row: ProposalOutcome, asked: str) -> list[tuple[str, bool]]:
    """The place's passage, koda's own words marked where the place says yes."""
    if STEP.get(str(row.outcome)) == "yes":
        return shared(row.quote, asked)
    return [(row.quote, False)]


@ai_teema.decider("arvestamine", Helper.OUTCOMES)
def decide_outcome(user: Any, matter: Any, key: str, decision: str, post: Any) -> str:
    """A place the model found: «Kinnita», «Jäta kõrvale», «Lisa töövõidu kandidaadiks»."""
    row = (
        _outcomes(_owners(user, matter))
        .select_related("proposal__merged_into")
        .filter(pk=_key(key))
        .first()
    )
    if row is None:
        raise Http404(NOT_HERE)
    proposal = row.proposal.merged_into or row.proposal
    if decision == "kinnita":
        verdict = SUGGEST.get(str(row.outcome))
        if verdict is None:
            raise DomainError(UNKNOWN)
        answer(user, matter, proposal, verdict=str(verdict), note=proposal.note, source=row)
        return f"{ProposalStatus.ACCEPTED.label}."
    if decision == "jata":
        outcomes.decide(row, actor=user, accept=False)
        return f"{ProposalStatus.DISMISSED.label}."
    if decision == "toovoit":
        return _victory(row, proposal=proposal, matter=matter, actor=user)
    raise DomainError(UNKNOWN)


def _agrees(row: ProposalOutcome, verdict: str) -> bool:
    """Whether the model's guess at ``row`` points the way the lawyer answered: a ✓ place for
    «Jah» and «Osaliselt», a ✕ place for «Ei»."""
    step = STEP.get(str(row.outcome), "unclear")
    return step == ("no" if verdict == Verdict.NO else "yes")


def _proof(user: Any, matter: Any, proposal: KodaProposal) -> ProposalOutcome | None:
    """The place an answer keeps as its proof: of the places whose guess points the way the
    lawyer answered, the one of the latest stage, or the earliest that quotes the same passage
    (the one the tab shows in full). None when no place agrees with the answer: «Jah» never
    rests on a ✕ place."""
    family = _owners(user, matter).filter(Q(pk=proposal.pk) | Q(merged_into=proposal))
    order = {str(stage): place for place, stage in enumerate(STAGE_ORDER)}
    rows = sorted(
        (r for r in _places(list(_outcomes(family))) if _agrees(r, str(proposal.verdict))),
        key=lambda r: (order.get(str(r.stage), len(order)), r.created_at),
    )
    if not rows:
        return None
    last = _plain(rows[-1].quote)
    return next(row for row in rows if _plain(row.quote) == last)


@transaction.atomic
def answer(
    user: Any,
    matter: Any,
    proposal: KodaProposal,
    *,
    verdict: str,
    note: str,
    source: ProposalOutcome | None = None,
) -> KodaProposal:
    """«Kas arvestati?» answered, on the Teema or in Haldus: the mark, and with it the place
    that shows it: ``source`` when the person pointed at one, else the one kept already when it
    agrees with the answer, else `_proof`'s. One that says the opposite is not kept."""
    marked = ledger.mark(proposal, actor=user, verdict=verdict, note=note)
    kept = marked.chosen_outcome
    if source is not None or kept is None or not _agrees(kept, str(marked.verdict)):
        place = source or _proof(user, matter, marked)
        if place is not None:
            ledger.choose_source(place, actor=user, proposal=marked)
        elif kept is not None:
            ledger.clear_source(marked, actor=user)
    suggestions.clear_unsure(SuggestionKind.OUTCOME, marked.pk)
    return marked


@transaction.atomic
def _victory(row: ProposalOutcome, *, proposal: KodaProposal, matter: Any, actor: Any) -> str:
    """«Lisa töövõidu kandidaadiks», as `riigikogu.views.propose_victory` does it."""
    from app.intelligence.services import add_work_victory_candidate

    proposal = KodaProposal.objects.select_for_update().get(pk=proposal.pk)
    if (
        proposal.status != ProposalStatus.ACCEPTED
        or proposal.verdict not in VICTORY_VERDICTS
        or proposal.chosen_outcome_id != row.pk
    ):
        raise DomainError(NOT_CONFIRMED)
    if ledger.with_victory([proposal]):
        return VICTORY_ADDED  # pressed twice: the first press made it
    level = LEVEL.get(str(row.evidence_level), "tõendeid napib")
    if row.evidence_level == EvidenceLevel.DIRECT and row.stage != ProposalStage.READING:
        level = "otsene tõend"  # not the committee's list: the ministry's table or the act
    detail = f"{row.quote}\n\nTõendi tugevus: {level}."
    if proposal.note:
        detail += f"\n\n{proposal.note}"
    made = add_work_victory_candidate(
        matter=matter,
        title=(proposal.text or "Koja ettepanek")[:500],
        detail=detail + (" See on mudeli simuleeritud näidis." if row.mocked else ""),
        source_url=row.source_url,
        actor=actor,
        source_text=row.quote[:2000],
    )
    ledger.note_victory(proposal, actor=actor, victory=made)
    return VICTORY_ADDED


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
        answer(
            user,
            matter,
            proposal,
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
