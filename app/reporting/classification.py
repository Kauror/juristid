"""Proposed senders and Valdkonnad, and the person who confirms them (ADR 0215).

Statistika's «Saatja järgi» and «Valdkonna järgi» read a Teema's own fields.
Those were empty on every Teema in November 2026, so the titles were reviewed
once and each Teema got a proposal (`ClassificationSuggestion`). Nothing here
writes a Teema field on its own: a lawyer confirms, and the confirmation goes
through the same audited setters as the Teema page (`set_policy_areas`,
`set_organisations`), adding to whatever the Teema already holds.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.db.models import Exists, OuterRef, QuerySet
from django.utils import timezone

from app.ai_helpers import suggestions
from app.ai_helpers.enums import SuggestionAction, SuggestionKind
from app.core.errors import DomainError
from app.matters.locks import lock_matter_for_write
from app.matters.matter_edit_services import set_organisations, set_policy_areas
from app.matters.models import Matter
from app.organisations.models import Organisation
from app.reporting.models import ClassificationSuggestion, SuggestionStatus
from app.taxonomy.models import PolicyArea
from app.taxonomy.vocabulary import selectable_policy_areas

CONFIDENCE_LABELS = {"h": "kindel", "m": "tõenäoline", "l": "oletus"}


@dataclass(frozen=True)
class LoadReport:
    created: int
    already: int
    missing_matter: int
    unknown_sender: tuple[str, ...]
    unknown_area: tuple[str, ...]
    #: Areas that exist but are no longer offered for filing (`selectable_policy_areas`):
    #: left out of the proposal and reported, never stored to be dropped later (QA26-DATA-02).
    retired_area: tuple[str, ...] = ()


def load(data: dict[str, Any], *, dry_run: bool = False) -> LoadReport:
    """Store one proposal per Teema from a reviewed file. Idempotent.

    A Teema that already has a proposal keeps it, whatever its state: a second
    load never reopens a decision somebody made. A sender or area the file names
    that this database does not have is reported, and that part is left out.
    """
    source = str(data.get("source") or "")[:64]
    if not source:
        raise DomainError("Failil puudub allikas.")
    rows = list(data.get("suggestions") or [])
    organisations = {org.name: org for org in Organisation.objects.all()}
    areas = set(PolicyArea.objects.values_list("key", flat=True))
    selectable = {area.key for area in selectable_policy_areas()}
    known = {
        str(pk)
        for pk in Matter.objects.without_onenote_archive()
        .filter(pk__in=[row["matter"] for row in rows])
        .values_list("pk", flat=True)
    }
    taken = {
        str(pk)
        for pk in ClassificationSuggestion.objects.filter(matter_id__in=known).values_list(
            "matter_id", flat=True
        )
    }
    unknown_sender: set[str] = set()
    unknown_area: set[str] = set()
    retired_area: set[str] = set()
    created: list[ClassificationSuggestion] = []
    missing = already = 0
    for row in rows:
        matter_id = str(row["matter"])
        if matter_id not in known:
            missing += 1
            continue
        if matter_id in taken:
            already += 1
            continue
        keys = [key for key in row.get("areas") or [] if key]
        unknown_area.update(key for key in keys if key not in areas)
        retired_area.update(key for key in keys if key in areas and key not in selectable)
        name = row.get("sender")
        sender = organisations.get(name) if name else None
        if name and sender is None:
            unknown_sender.add(name)
        confidence = row.get("confidence")
        if confidence not in CONFIDENCE_LABELS:
            raise DomainError(f"Tundmatu kindlus: {confidence!r}.")
        created.append(
            ClassificationSuggestion(
                matter_id=matter_id,
                policy_area_keys=[key for key in keys if key in selectable],
                sender=sender,
                confidence=confidence,
                source=source,
            )
        )
        taken.add(matter_id)
    if not dry_run:
        ClassificationSuggestion.objects.bulk_create(created, batch_size=500)
    return LoadReport(
        created=len(created),
        already=already,
        missing_matter=missing,
        unknown_sender=tuple(sorted(unknown_sender)),
        unknown_area=tuple(sorted(unknown_area)),
        retired_area=tuple(sorted(retired_area)),
    )


def waiting(rows: QuerySet[ClassificationSuggestion]) -> QuerySet[ClassificationSuggestion]:
    """The proposals a person has yet to decide: undecided, on a Teema with no Valdkond.

    Read from the Teema each time and never stored (owner, 29.12.2026: the Valdkond is what
    matters): a Valdkond filled in anywhere ends the question, the sender's part with it,
    and one emptied later asks it again."""
    areas = Matter.policy_areas.through.objects.filter(matter_id=OuterRef("matter_id"))
    return rows.filter(~Exists(areas), status=SuggestionStatus.PENDING)


#: Where a question that came from the AI helper alone says it is from.
AI_SOURCE = "ai-abiline"


@transaction.atomic
def propose(matter: Matter, *, keys: list[str], reason: str, confidence: str) -> None:
    """Ask the AI helper's areas in this list, each Teema once (docs/adr/0283 §14).

    Beside a waiting proposal they are its second choice. A Teema whose proposal somebody
    decided, and which still has no Valdkond, is asked again only about other areas than the
    decided ones; the history keeps the earlier answer whole."""
    if not keys or matter.policy_areas.exists():
        return
    row = ClassificationSuggestion.objects.select_for_update().filter(matter=matter).first()
    if row is None:
        ClassificationSuggestion.objects.create(
            matter=matter,
            policy_area_keys=keys,
            ai_reason=reason,
            confidence=confidence,
            source=AI_SOURCE,
        )
        return
    same = set(row.policy_area_keys) == set(keys)
    if row.status == SuggestionStatus.PENDING:
        if not row.policy_area_keys:
            row.policy_area_keys = keys
        else:
            row.other_area_keys = [] if same else keys
        row.ai_reason = reason
        row.save(update_fields=["policy_area_keys", "other_area_keys", "ai_reason", "updated_at"])
        return
    if same or row.decided_by is None:
        return
    suggestions.log(
        SuggestionKind.SENDER,
        row.pk,
        matter.pk,
        SuggestionAction.UNDO,
        row.decided_by,
        before={
            "status": row.status,
            "areas": row.policy_area_keys,
            "sender": str(row.sender_id or ""),
            "decided_at": row.decided_at.isoformat() if row.decided_at else "",
        },
        after={"areas": keys, "by": AI_SOURCE},
    )
    row.policy_area_keys = keys
    row.other_area_keys = []
    row.ai_reason = reason
    row.confidence = confidence
    row.status = SuggestionStatus.PENDING
    row.decided_by = None
    row.decided_at = None
    row.save()


def answered(matter_id: Any) -> QuerySet[ClassificationSuggestion]:
    """The Teema's question once a person has answered it."""
    return ClassificationSuggestion.objects.filter(matter_id=matter_id).exclude(
        status=SuggestionStatus.PENDING
    )


def sender_of(matter: Matter) -> Organisation | None:
    """The sender the title review names, while its proposal is undecided."""
    row = (
        ClassificationSuggestion.objects.filter(matter=matter, status=SuggestionStatus.PENDING)
        .select_related("sender")
        .first()
    )
    return row.sender if row else None


@transaction.atomic
def refuse(matter_id: Any, keys: list[str], *, actor: Any) -> None:
    """The AI helper's areas were refused on the Teema itself: not asked here once more."""
    row = (
        ClassificationSuggestion.objects.select_for_update()
        .filter(matter_id=matter_id, status=SuggestionStatus.PENDING)
        .first()
    )
    if row is None or not keys:
        return
    if set(row.other_area_keys) == set(keys):
        row.other_area_keys = []
        row.ai_reason = ""
        row.save(update_fields=["other_area_keys", "ai_reason", "updated_at"])
    elif set(row.policy_area_keys) == set(keys) and not row.other_area_keys:
        dismiss(row, actor=actor)


def pending_for(user: Any) -> QuerySet[ClassificationSuggestion]:
    """Open proposals on Teemad the reader may see, newest Teema year first."""
    return (
        waiting(
            ClassificationSuggestion.objects.filter(
                matter__in=Matter.objects.visible_to(user).without_onenote_archive()
            )
        )
        .select_related("matter", "sender")
        .order_by("-matter__reporting_year", "matter__title", "pk")
    )


def own_pending(user: Any, pk: Any) -> ClassificationSuggestion | None:
    return pending_for(user).filter(pk=pk).first()


def offered_areas() -> list[PolicyArea]:
    return list(selectable_policy_areas())


#: Confirming a proposal that would write nothing is refused, not recorded as done
#: (QA26-DATA-02): its area is no longer offered and it names no sender.
NOTHING_TO_CONFIRM = (
    "Ettepanekus pole midagi kinnitada: vali valdkond või saatja, või lükka ettepanek tagasi."
)


def retired_area_names(suggestion: ClassificationSuggestion) -> list[str]:
    """The proposal's areas that exist but are no longer offered, by name."""
    offered = {area.key for area in selectable_policy_areas()}
    keys = [key for key in suggestion.policy_area_keys if key not in offered]
    if not keys:
        return []
    return list(
        PolicyArea.objects.filter(key__in=keys)
        .order_by("name_et")
        .values_list("name_et", flat=True)
    )


def offered_senders() -> list[Organisation]:
    """The bodies a proposal may name: ministries, Riigikogu, the Government, EU institutions."""
    return list(
        Organisation.objects.filter(
            organisation_type__in=["MINISTRY", "PARLIAMENT", "GOVERNMENT", "EU_INSTITUTION"],
        ).order_by("organisation_type", "name")
    )


@transaction.atomic
def accept(
    suggestion: ClassificationSuggestion,
    *,
    actor: Any,
    areas: Sequence[PolicyArea] | None = None,
    sender: Organisation | str | None = "proposed",
) -> ClassificationSuggestion:
    """Confirm a proposal, as proposed or as the person corrected it.

    ``areas=None`` takes the proposal's areas; ``sender="proposed"`` takes the
    proposal's sender, and ``None`` means "no sender". Both are *added* to what
    the Teema already holds: a value somebody set by hand is never removed here.
    """
    # The Teema first (`app/matters/locks.py`): its Valdkonnad and senders are read
    # below and written back whole, so nobody else may change them in between.
    try:
        matter = lock_matter_for_write(suggestion.matter_id)
    except Matter.DoesNotExist as gone:
        # Deleted since the page was drawn: nothing is left to decide.
        raise DomainError("See ettepanek on juba otsustatud.") from gone
    locked = ClassificationSuggestion.objects.select_for_update().get(pk=suggestion.pk)
    if locked.status != SuggestionStatus.PENDING:
        raise DomainError("See ettepanek on juba otsustatud.")
    if areas is None:
        by_key = {area.key: area for area in selectable_policy_areas()}
        areas = [by_key[key] for key in locked.policy_area_keys if key in by_key]
    if sender == "proposed":
        sender = locked.sender
    chosen_areas = list(areas)
    before = _filed(matter)
    if not chosen_areas and not isinstance(sender, Organisation):
        # Nothing would reach the Teema: ACCEPTED here would hide a proposal
        # whose only area was retired, and «Kinnita kõik» would count it.
        raise DomainError(NOTHING_TO_CONFIRM)
    if chosen_areas:
        current = list(matter.policy_areas.all())
        held = {area.pk for area in current}
        set_policy_areas(
            matter=matter,
            policy_areas=[*current, *(area for area in chosen_areas if area.pk not in held)],
            actor=actor,
        )
    if isinstance(sender, Organisation):
        current_senders = list(matter.source_organisations.all())
        if sender.pk not in {org.pk for org in current_senders}:
            set_organisations(
                matter=matter, source_organisations=[*current_senders, sender], actor=actor
            )
    locked.status = SuggestionStatus.ACCEPTED
    locked.decided_by = actor
    locked.decided_at = timezone.now()
    locked.save(update_fields=["status", "decided_by", "decided_at", "updated_at"])
    suggestions.log(
        SuggestionKind.SENDER,
        locked.pk,
        matter.pk,
        SuggestionAction.ACCEPT,
        actor,
        before,
        _filed(matter),
    )
    return locked


def _filed(matter: Matter) -> dict[str, list[str]]:
    """The Teema's Valdkonnad and senders now, as «Võta tagasi» compares them."""
    return {
        "areas": sorted(str(pk) for pk in matter.policy_areas.values_list("pk", flat=True)),
        "senders": sorted(
            str(pk) for pk in matter.source_organisations.values_list("pk", flat=True)
        ),
    }


@transaction.atomic
def edit(
    suggestion: ClassificationSuggestion,
    *,
    actor: Any,
    areas: Sequence[PolicyArea],
    sender: Organisation | None,
) -> ClassificationSuggestion:
    """«Muuda»: other values in the proposal, which keeps waiting (docs/adr/0283 §3)."""
    locked = ClassificationSuggestion.objects.select_for_update().get(pk=suggestion.pk)
    if locked.status != SuggestionStatus.PENDING:
        raise DomainError("See ettepanek on juba otsustatud.")
    if not areas and sender is None:
        raise DomainError(NOTHING_TO_CONFIRM)
    before: dict[str, Any] = {
        "areas": list(locked.policy_area_keys),
        "sender": str(locked.sender_id or ""),
    }
    after: dict[str, Any] = {
        "areas": [area.key for area in areas],
        "sender": str(sender.pk) if sender else "",
    }
    if locked.other_area_keys:
        # The person's own choice settles the two that were offered.
        before["other"], after["other"] = list(locked.other_area_keys), []
    if before == after:
        return locked
    locked.policy_area_keys = after["areas"]
    locked.other_area_keys = []
    locked.sender = sender
    locked.save(update_fields=["policy_area_keys", "other_area_keys", "sender", "updated_at"])
    suggestions.log(
        SuggestionKind.SENDER,
        locked.pk,
        locked.matter_id,
        SuggestionAction.EDIT,
        actor,
        before,
        after,
    )
    return locked


@transaction.atomic
def take_back(suggestion: ClassificationSuggestion, *, actor: Any) -> ClassificationSuggestion:
    """«Võta tagasi»: the proposal waits again, and what its confirmation added leaves the
    Teema while the Teema still holds exactly what it held after the confirmation."""
    try:
        matter = lock_matter_for_write(suggestion.matter_id)
    except Matter.DoesNotExist as gone:
        raise DomainError(suggestions.CHANGED_SINCE) from gone
    locked = ClassificationSuggestion.objects.select_for_update().get(pk=suggestion.pk)
    if locked.status not in (SuggestionStatus.ACCEPTED, SuggestionStatus.DISMISSED):
        raise DomainError(suggestions.NOT_DECIDED)
    if locked.status == SuggestionStatus.ACCEPTED:
        wrote = suggestions.last_acceptance(SuggestionKind.SENDER, locked.pk)
        if wrote is None:
            raise DomainError(suggestions.CHANGED_SINCE)
        held = _filed(matter)
        moved = [key for key in held if wrote.before[key] != wrote.after[key]]
        if any(held[key] != wrote.after[key] for key in moved):
            raise DomainError(suggestions.CHANGED_SINCE)
        if "areas" in moved:
            earlier = list(PolicyArea.objects.filter(pk__in=wrote.before["areas"]))
            set_policy_areas(matter=matter, policy_areas=earlier, actor=actor)
        if "senders" in moved:
            senders = list(Organisation.objects.filter(pk__in=wrote.before["senders"]))
            set_organisations(matter=matter, source_organisations=senders, actor=actor)
    was = locked.status
    locked.status = SuggestionStatus.PENDING
    locked.decided_by = None
    locked.decided_at = None
    locked.save(update_fields=["status", "decided_by", "decided_at", "updated_at"])
    suggestions.log(
        SuggestionKind.SENDER,
        locked.pk,
        locked.matter_id,
        SuggestionAction.UNDO,
        actor,
        before={"status": was},
    )
    return locked


@transaction.atomic
def dismiss(suggestion: ClassificationSuggestion, *, actor: Any) -> ClassificationSuggestion:
    locked = ClassificationSuggestion.objects.select_for_update().get(pk=suggestion.pk)
    if locked.status != SuggestionStatus.PENDING:
        raise DomainError("See ettepanek on juba otsustatud.")
    locked.status = SuggestionStatus.DISMISSED
    locked.decided_by = actor
    locked.decided_at = timezone.now()
    locked.save(update_fields=["status", "decided_by", "decided_at", "updated_at"])
    suggestions.log(
        SuggestionKind.SENDER, locked.pk, locked.matter_id, SuggestionAction.DISMISS, actor
    )
    return locked


def accept_many(suggestions: Iterable[ClassificationSuggestion], *, actor: Any) -> int:
    """Confirm each proposal as proposed; one already decided is skipped."""
    done = 0
    for suggestion in suggestions:
        try:
            accept(suggestion, actor=actor)
        except DomainError:
            continue
        done += 1
    return done
