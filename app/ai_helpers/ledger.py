"""A lawyer's work on the ledger of koda's proposals (owner, 20.12.2026; docs/adr/0264).

The model lists koda's proposals and points to where each may have been taken into
account (`ProposalOutcome`, «pointers»); it decides nothing. A lawyer marks each proposal
«Jah», «Osaliselt» or «Ei» with a note in their own words, chooses the pointer
that shows it, rewords a proposal, merges two that are one ask, removes one that is no
ask of koda's, adds one the model missed, and restores what was removed or merged. Only a
marked proposal counts in Statistika (`app/reporting/proposal_outcomes.py`).

Every change writes a `ProposalChange` with what was there before. A proposal a person
has touched is never listed again by the model: the listing reads again only an opinion
that has nothing in the ledger (`proposal_listing.changed`), and a re-listing over 2026
leaves every opinion with a `ProposalChange` alone (`touched`).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from app.ai_helpers.enums import ProposalAction, ProposalStatus, Verdict
from app.ai_helpers.models import KodaProposal, ProposalChange, ProposalOutcome
from app.core.errors import DomainError

#: The longest wording and note a person may give.
LINE_MAX = 300
NOTE_MAX = 4000
EMPTY = "Ettepanek ei saa olla tühi."
TOO_LONG = f"Ettepanek võib olla kuni {LINE_MAX} märki."
NOTE_TOO_LONG = f"Märkus võib olla kuni {NOTE_MAX} märki."
NOT_IN_LEDGER = "See ettepanek ei ole enam loetelus."
NOT_REMOVED = "See ettepanek ei ole eemaldatud."
UNKNOWN_VERDICT = "Tundmatu hinnang."
TWO_NEEDED = "Ühendamiseks vali vähemalt kaks ettepanekut."
EXPLANATION_MAX = 1000
EXPLANATION_TOO_LONG = f"Selgitus võib olla kuni {EXPLANATION_MAX} märki."
NOT_MARKED = "Sellel ettepanekul ei ole hinnangut."
HAS_VICTORY = "Ettepanekust on tehtud töövõidu kandidaat, seega ei saa otsust tagasi võtta."
NOT_THIS_PROPOSAL = "See allikas ei ole selle ettepaneku oma."


def _line(text: Any) -> str:
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        raise DomainError(EMPTY)
    if len(cleaned) > LINE_MAX:
        raise DomainError(TOO_LONG)
    return cleaned


def _log(proposal: KodaProposal, action: str, actor: Any, before: dict, after: dict) -> None:
    ProposalChange.objects.create(
        proposal=proposal, action=action, actor=actor, before=before, after=after
    )


def _held(proposal: KodaProposal) -> KodaProposal:
    """The proposal, locked, while it is in the ledger."""
    held = KodaProposal.objects.select_for_update().get(pk=proposal.pk)
    if held.status != ProposalStatus.ACCEPTED:
        raise DomainError(NOT_IN_LEDGER)
    return held


def _own_pointer(row: ProposalOutcome, held: KodaProposal) -> ProposalOutcome:
    """A place of ``held`` or of a proposal merged into it, locked."""
    owners = {held.pk, *held.merged.values_list("pk", flat=True)}
    pointer = ProposalOutcome.objects.select_for_update().get(pk=row.pk)
    if pointer.proposal_id not in owners or not (
        pointer.current or pointer.pk == held.chosen_outcome_id
    ):
        raise DomainError(NOT_THIS_PROPOSAL)
    return pointer


def touched() -> set[Any]:
    """Ids of the opinions a person has touched in any way: a change of this ledger, a
    proposal they set aside, marked or chose a source for, or a place they decided on."""
    from django.db.models import Q

    found = set(ProposalChange.objects.values_list("proposal__submission_id", flat=True))
    found |= set(
        KodaProposal.objects.filter(
            Q(decided_by__isnull=False)
            | ~Q(verdict="")
            | Q(chosen_outcome__isnull=False)
            | Q(merged_into__isnull=False)
            | Q(by_hand=True)
        ).values_list("submission_id", flat=True)
    )
    found |= set(
        ProposalOutcome.objects.filter(decided_by__isnull=False).values_list(
            "proposal__submission_id", flat=True
        )
    )
    return found


@transaction.atomic
def mark(proposal: KodaProposal, *, actor: Any, verdict: str, note: str) -> KodaProposal:
    """«Jah», «Osaliselt» or «Ei» («Kas arvestati?»), with the lawyer's own note."""
    if verdict not in Verdict.values:
        raise DomainError(UNKNOWN_VERDICT)
    cleaned = str(note or "").strip()
    if len(cleaned) > NOTE_MAX:
        raise DomainError(NOTE_TOO_LONG)
    held = _held(proposal)
    before = {"verdict": held.verdict, "note": held.note}
    held.verdict = verdict
    held.note = cleaned
    held.marked_by = actor
    held.marked_at = timezone.now()
    held.save(update_fields=["verdict", "note", "marked_by", "marked_at", "updated_at"])
    _log(held, ProposalAction.MARK, actor, before, {"verdict": verdict, "note": cleaned})
    return held


@transaction.atomic
def edit(proposal: KodaProposal, *, actor: Any, text: str) -> KodaProposal:
    """«Muuda»: the lawyer's wording; the model's stays in ``proposed_text``."""
    cleaned = _line(text)
    held = _held(proposal)
    if cleaned == held.text:
        return held
    before = {"text": held.text}
    if not held.proposed_text and not held.by_hand:
        held.proposed_text = held.text
    held.text = cleaned
    held.save(update_fields=["text", "proposed_text", "updated_at"])
    _log(held, ProposalAction.EDIT, actor, before, {"text": cleaned})
    return held


@transaction.atomic
def edit_note(proposal: KodaProposal, *, actor: Any, note: str) -> KodaProposal:
    """The lawyer's note alone, with no answer given (Haldus → «Ootab otsust», ADR 0283)."""
    cleaned = str(note or "").strip()
    if len(cleaned) > NOTE_MAX:
        raise DomainError(NOTE_TOO_LONG)
    held = _held(proposal)
    if cleaned == held.note:
        return held
    before = {"note": held.note}
    held.note = cleaned
    held.save(update_fields=["note", "updated_at"])
    _log(held, ProposalAction.EDIT, actor, before, {"note": cleaned})
    return held


@transaction.atomic
def edit_explanation(
    row: ProposalOutcome, *, actor: Any, proposal: KodaProposal, text: str
) -> ProposalOutcome:
    """The explanation at a place, in the lawyer's words; the model's stays in
    ``proposed_explanation`` and every wording in the history (ADR 0283 §3)."""
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) > EXPLANATION_MAX:
        raise DomainError(EXPLANATION_TOO_LONG)
    held = _held(proposal)
    pointer = _own_pointer(row, held)
    if cleaned == pointer.explanation:
        return pointer
    before = {"explanation": pointer.explanation, "outcome": str(pointer.pk)}
    if not pointer.explanation_edited:
        pointer.proposed_explanation = pointer.explanation
        pointer.explanation_edited = True
    pointer.explanation = cleaned
    pointer.save(
        update_fields=["explanation", "proposed_explanation", "explanation_edited", "updated_at"]
    )
    _log(
        held,
        ProposalAction.EDIT,
        actor,
        before,
        {"explanation": cleaned, "outcome": str(pointer.pk)},
    )
    return pointer


@transaction.atomic
def unmark(proposal: KodaProposal, *, actor: Any) -> KodaProposal:
    """«Võta tagasi»: the proposal waits for an answer again, as before it was marked.

    The source chosen with the mark goes too, and the place that choice confirmed waits
    again. The note stays: it is somebody's own writing, not part of the answer. Refused while
    a `Töövõidu kandidaat` made from the answer stands: it would rest on nothing."""
    held = _held(proposal)
    if not held.verdict:
        raise DomainError(NOT_MARKED)
    if with_victory([held]):
        raise DomainError(HAS_VICTORY)
    before = {"verdict": held.verdict, "chosen_outcome": str(held.chosen_outcome_id or "")}
    first = _first_mark(held)
    if first is not None:
        since = held.changes.filter(
            action=ProposalAction.SOURCE, created_at__gte=first.created_at
        ).order_by("created_at", "pk")
        chosen = [change.after.get("chosen_outcome") for change in since]
        if chosen:
            earlier = str(since[0].before.get("chosen_outcome") or "")
            held.chosen_outcome = (
                ProposalOutcome.objects.filter(pk=earlier).first() if earlier else None
            )
            ProposalOutcome.objects.filter(
                pk__in=[pk for pk in chosen if pk and pk != earlier],
                status=ProposalStatus.ACCEPTED,
                decided_at__gte=first.created_at,
            ).update(
                status=ProposalStatus.PENDING,
                decided_by=None,
                decided_at=None,
                updated_at=timezone.now(),
            )
    held.verdict = ""
    held.marked_by = None
    held.marked_at = None
    held.save(update_fields=["verdict", "marked_by", "marked_at", "chosen_outcome", "updated_at"])
    _log(
        held,
        ProposalAction.UNMARK,
        actor,
        before,
        {"verdict": "", "chosen_outcome": str(held.chosen_outcome_id or "")},
    )
    return held


def note_victory(proposal: KodaProposal, *, actor: Any, victory: Any) -> None:
    """Remember that ``victory`` was made from this proposal's answer."""
    _log(proposal, ProposalAction.VICTORY, actor, {}, {"victory": str(victory.pk)})


def with_victory(proposals: Iterable[KodaProposal]) -> set[Any]:
    """Those of ``proposals`` whose `Töövõidu kandidaat` stands: neither removed nor turned down."""
    from app.intelligence.enums import WorkVictoryStatus
    from app.intelligence.models import MatterWorkVictory

    made = {
        change.after.get("victory"): change.proposal_id
        for change in ProposalChange.objects.filter(
            proposal__in=[proposal.pk for proposal in proposals], action=ProposalAction.VICTORY
        )
    }
    if not made:
        return set()
    standing = (
        MatterWorkVictory.objects.filter(pk__in=list(made), removed_at__isnull=True)
        .exclude(status=WorkVictoryStatus.NOT_REALIZED)
        .values_list("pk", flat=True)
    )
    return {made[str(pk)] for pk in standing}


def _first_mark(proposal: KodaProposal) -> ProposalChange | None:
    """The mark that ended the waiting: the earliest since the proposal last had none."""
    marks = proposal.changes.filter(action=ProposalAction.MARK)
    for change in marks.order_by("-created_at", "-pk"):
        if not change.before.get("verdict"):
            return change
    return None


def flag(second: dict[str, str]) -> int:
    """Proposals a person must answer one by one: ``{proposal id: second reading's verdict}``
    ("" when it could not tell). One already marked is left alone. Returns how many."""
    done = 0
    for key, verdict in second.items():
        if verdict and verdict not in Verdict.values:
            raise DomainError(UNKNOWN_VERDICT)
        done += (
            KodaProposal.objects.filter(pk=key, status=ProposalStatus.ACCEPTED, verdict="")
            .exclude(look_again=True, second_reading=verdict)
            .update(look_again=True, second_reading=verdict, updated_at=timezone.now())
        )
    return done


@transaction.atomic
def remove(proposal: KodaProposal, *, actor: Any) -> KodaProposal:
    """«Eemalda»: the proposal leaves the ledger (ACCEPTED → DISMISSED); «Taasta» brings it back."""
    held = _held(proposal)
    held.status = ProposalStatus.DISMISSED
    held.decided_by = actor
    held.decided_at = timezone.now()
    held.save(update_fields=["status", "decided_by", "decided_at", "updated_at"])
    _log(held, ProposalAction.REMOVE, actor, {"status": ProposalStatus.ACCEPTED}, {})
    return held


@transaction.atomic
def restore(proposal: KodaProposal, *, actor: Any) -> KodaProposal:
    """«Taasta»: a proposal a person removed or merged comes back into the ledger as it was.

    A merged one takes back the proposals that had been merged into it before (`merge`
    moved them to the one kept), when they are still merged there."""
    held = KodaProposal.objects.select_for_update().get(pk=proposal.pk)
    if held.status != ProposalStatus.DISMISSED or held.decided_by_id is None:
        raise DomainError(NOT_REMOVED)
    before = {"merged_into": str(held.merged_into_id or "")}
    if held.merged_into_id is not None:
        merged = held.changes.filter(action=ProposalAction.MERGE).order_by("-created_at").first()
        moved = [str(pk) for pk in (merged.after.get("moved", []) if merged else [])]
        KodaProposal.objects.filter(pk__in=moved, merged_into_id=held.merged_into_id).update(
            merged_into=held
        )
    held.status = ProposalStatus.ACCEPTED
    held.merged_into = None
    held.save(update_fields=["status", "merged_into", "updated_at"])
    _log(held, ProposalAction.RESTORE, actor, before, {"status": ProposalStatus.ACCEPTED})
    _take_back(held, actor=actor)
    return held


def _take_back(restored: KodaProposal, *, actor: Any) -> None:
    """What the proposals ``restored`` was merged into took from it (`merge`) leaves them.

    Its mark is known by who gave it and when, its source by the row chosen. One that loses
    the mark takes the first of those still merged into it, as it would have at the merge."""
    others = (
        KodaProposal.objects.select_for_update(of=("self",))
        .filter(matter_id=restored.matter_id)
        .exclude(pk=restored.pk)
        .exclude(merged_into=restored)
        .order_by("pk")
    )
    if restored.verdict and restored.marked_at is not None:
        for one in others.filter(
            verdict=restored.verdict,
            marked_by_id=restored.marked_by_id,
            marked_at=restored.marked_at,
        ):
            before = {"verdict": one.verdict, "note": one.note}
            left = KodaProposal.objects.filter(merged_into=one).exclude(verdict="")
            still = min(left.select_related("submission"), key=_order, default=None)
            one.verdict = still.verdict if still else ""
            one.marked_by_id = still.marked_by_id if still else None
            one.marked_at = still.marked_at if still else None
            if one.note == restored.note:
                one.note = still.note if still else ""
            one.save(update_fields=["verdict", "marked_by", "marked_at", "note", "updated_at"])
            after = {"verdict": one.verdict, "note": one.note}
            _log(one, ProposalAction.RESTORE, actor, before, after)
    if restored.chosen_outcome_id is not None:
        others.filter(chosen_outcome_id=restored.chosen_outcome_id).update(chosen_outcome=None)


def _order(proposal: KodaProposal) -> tuple[Any, ...]:
    sent = proposal.submission.sent_at
    return (sent is None, sent, proposal.submission.created_at, proposal.position)


@transaction.atomic
def merge(proposals: list[KodaProposal], *, actor: Any) -> KodaProposal:
    """«Ühenda»: two or more proposals of one Teema are one ask.

    The one koda made first (the earliest opinion, then its place in it) stays in the ledger;
    the others are merged into it and leave the ledger, their passages and pointers shown with
    it. A proposal that was itself a target keeps its merged ones under the new one
    (`restore` gives them back). The kept one keeps its own mark; when it has none, it takes
    the first mark of the others (who marked it, and when), and its source likewise; the
    others' notes are added to its note. So a mark never leaves Statistika by a merge.
    """
    ids = list(dict.fromkeys(p.pk for p in proposals))
    if len(ids) < 2:
        raise DomainError(TWO_NEEDED)
    held = list(
        KodaProposal.objects.select_for_update()
        .filter(pk__in=ids)
        .select_related("submission")
        .order_by("pk")
    )
    if len(held) != len(ids) or any(p.status != ProposalStatus.ACCEPTED for p in held):
        raise DomainError(NOT_IN_LEDGER)
    if len({p.matter_id for p in held}) != 1:
        raise DomainError(NOT_IN_LEDGER)
    held.sort(key=_order)
    kept, others = held[0], held[1:]
    now = timezone.now()
    before = {"verdict": kept.verdict, "note": kept.note}
    for other in others:
        if not kept.verdict and other.verdict:
            kept.verdict, kept.marked_by_id, kept.marked_at = (
                other.verdict,
                other.marked_by_id,
                other.marked_at,
            )
        if kept.chosen_outcome_id is None and other.chosen_outcome_id is not None:
            kept.chosen_outcome_id = other.chosen_outcome_id
        if other.note and other.note not in kept.note:
            kept.note = f"{kept.note}\n\n{other.note}".strip()[:NOTE_MAX]
    kept.save(
        update_fields=["verdict", "marked_by", "marked_at", "chosen_outcome", "note", "updated_at"]
    )
    for other in others:
        moved = list(KodaProposal.objects.filter(merged_into=other).values_list("pk", flat=True))
        KodaProposal.objects.filter(pk__in=moved).update(merged_into=kept)
        other.status = ProposalStatus.DISMISSED
        other.merged_into = kept
        other.decided_by = actor
        other.decided_at = now
        other.save(
            update_fields=["status", "merged_into", "decided_by", "decided_at", "updated_at"]
        )
        _log(
            other,
            ProposalAction.MERGE,
            actor,
            {},
            {"merged_into": str(kept.pk), "moved": [str(pk) for pk in moved]},
        )
    _log(
        kept,
        ProposalAction.MERGE,
        actor,
        before,
        {
            "merged": [str(o.pk) for o in others],
            "verdict": kept.verdict,
            "note": kept.note,
        },
    )
    return kept


@transaction.atomic
def add(submission: Any, *, actor: Any, text: str) -> KodaProposal:
    """«Lisa ettepanek»: a proposal of this opinion the model did not list."""
    cleaned = _line(text)
    last = KodaProposal.objects.filter(submission=submission).aggregate(n=Max("position"))["n"]
    proposal = KodaProposal.objects.create(
        submission=submission,
        matter_id=submission.matter_id,
        position=(last or 0) + 1,
        text=cleaned,
        status=ProposalStatus.ACCEPTED,
        by_hand=True,
        decided_by=actor,
        decided_at=timezone.now(),
    )
    _log(proposal, ProposalAction.ADD, actor, {}, {"text": cleaned})
    return proposal


@transaction.atomic
def choose_source(row: ProposalOutcome, *, actor: Any, proposal: KodaProposal) -> KodaProposal:
    """``row`` is the place that shows what became of ``proposal``, kept with the answer.

    ``row`` is the proposal's own pointer or that of one merged into it. The pointer is
    confirmed (ACCEPTED) as well, so a «Töövõidu kandidaat» may be made from it.
    """
    held = _held(proposal)
    pointer = _own_pointer(row, held)
    before = {"chosen_outcome": str(held.chosen_outcome_id or "")}
    held.chosen_outcome = pointer
    held.save(update_fields=["chosen_outcome", "updated_at"])
    if pointer.status != ProposalStatus.ACCEPTED:
        pointer.status = ProposalStatus.ACCEPTED
        pointer.decided_by = actor
        pointer.decided_at = timezone.now()
        pointer.save(update_fields=["status", "decided_by", "decided_at", "updated_at"])
    _log(held, ProposalAction.SOURCE, actor, before, {"chosen_outcome": str(pointer.pk)})
    return held


@transaction.atomic
def clear_source(proposal: KodaProposal, *, actor: Any) -> KodaProposal:
    """The place kept with an earlier answer says the opposite of the new one, and no other
    place agrees: the answer stands without one, and that place is unconfirmed again."""
    held = _held(proposal)
    place = held.chosen_outcome
    if place is None:
        return held
    held.chosen_outcome = None
    held.save(update_fields=["chosen_outcome", "updated_at"])
    place.status = ProposalStatus.PENDING
    place.decided_by = None
    place.decided_at = None
    place.save(update_fields=["status", "decided_by", "decided_at", "updated_at"])
    _log(
        held,
        ProposalAction.SOURCE,
        actor,
        {"chosen_outcome": str(place.pk)},
        {"chosen_outcome": ""},
    )
    return held
