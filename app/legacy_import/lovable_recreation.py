"""Whether a deleted Teema was only an automatic import copy of a Lovable topic
(docs/adr/0213 §17, point 4).

A topic noted on a tombstone is never created again (docs/adr/0191 §5). The one
exception is a person's ``RECREATE`` decision that names the deleted Teema, and
only when the record itself proves that nobody ever worked on it or deleted it:
an import made it, the register replacement (docs/adr/0203) retired it empty and
released its number, and no other deleted Teema ever held the topic or the number.

`recreation_problems` is that proof and the only one. The decision, the package
(`lovable_backfill.eligible`) and the importer's plan
(`lovable_backfill.decision_problems`, `recreated_references`) each ask it again.
It fails closed: whatever it does not recognise is a problem. Reads only.
"""

from __future__ import annotations

import uuid
from collections import Counter
from typing import Any

from django.db.models import Q
from django.db.models.fields.json import KT

from app.legacy_import.lovable_pilot import SOURCE_SYSTEM, parse_reference
from app.legacy_import.lovable_sync_models import (
    REPLACEMENT_SOURCE,
    LovableSyncMembership,
    LovableSyncRetirement,
    LovableSyncState,
)

#: What the deletion may have removed or kept (`payload.rows`): what an import
#: itself writes about its Teema, never something a person adds.
COPY_ROWS = frozenset(
    {
        "search.SearchDocument",
        "matters.Matter_legal_instruments",
        "legacy_import.LovableSyncState",
        "legacy_import.LovableSyncBaselineArchive",
        "legacy_import.EvidencePilotRecord",
        "legacy_import.MatterSourceReference",
    }
)
#: The import records the replacement left under the tombstone: exactly these.
COPY_RECORDS = ["MATTER", "REBASE"]


def _imported_as(source_id: str) -> set[Any]:
    """Every Teema an import record names as this Lovable topic."""
    from app.legacy_import.models import EvidencePilotRecord

    return set(
        EvidencePilotRecord._base_manager.annotate(lid=KT("evidence__lovable_id"))
        .filter(lid__iexact=source_id)
        .values_list("matter_id", flat=True)
    )


def _synchronised_as(source_id: str) -> set[Any]:
    """Every Teema that holds the topic's id some other way: a synchronisation
    state, a Lovable source reference, a cohort membership or a retirement."""
    from app.legacy_import.models import MatterSourceReference

    found = set(
        MatterSourceReference._base_manager.filter(source_system=SOURCE_SYSTEM)
        .annotate(lid=KT("source_row_raw__lovable__id"))
        .filter(lid__iexact=source_id)
        .values_list("matter_id", flat=True)
    )
    for model in (LovableSyncState, LovableSyncMembership, LovableSyncRetirement):
        found |= set(
            model._base_manager.filter(source_id=source_id).values_list("matter_id", flat=True)
        )
    return found


def _tombstones(source_id: str, reference: str) -> set[Any]:
    """Every deleted Teema that carried the topic's id or still holds its number."""
    from app.matters.models import Matter

    held = Q(pk__in=_imported_as(source_id) | _synchronised_as(source_id))
    parsed = parse_reference(reference)
    if parsed is not None:
        held |= Q(reference_year=parsed[0], reference_number=parsed[1])
    return set(
        Matter.all_objects.filter(held, deleted_at__isnull=False).values_list("pk", flat=True)
    )


def _number_events(reference: str) -> Any:
    """The security events that say a deleted Teema had this number."""
    from app.audit.enums import SecurityEventType
    from app.audit.models import SecurityAuditEvent

    return SecurityAuditEvent.objects.filter(
        event_type__in=[SecurityEventType.MATTER_DELETED, SecurityEventType.REFERENCE_RELEASED],
        detail__reference=reference,
    )


def on_a_tombstone(source_id: str, reference: str) -> bool:
    """Whether a deleted Teema ever held the topic's id or its number."""
    return bool(_tombstones(source_id, reference)) or _number_events(reference).exists()


def _by_a_person(event: Any) -> bool:
    return bool(event.actor_id or event.authenticated_principal_id or event.acting_persona_id)


def recreation_problems(*, source_id: str, reference: str, copy_id: Any) -> list[str]:
    """Why the deleted Teema ``copy_id`` is not proven to be only an automatic
    import copy of this topic, number ``reference``; empty when it is."""
    from app.audit.enums import ChangeEventType, SecurityEventType
    from app.audit.models import ChangeEvent, SecurityAuditEvent
    from app.legacy_import.models import EvidencePilotRecord
    from app.matters.enums import MatterOrigin
    from app.matters.models import Matter

    try:
        copy_pk, topic_id = uuid.UUID(str(copy_id)), str(uuid.UUID(str(source_id)))
    except ValueError:
        return ["the deleted copy or the topic is not named by its id."]
    copy = Matter.all_objects.filter(pk=copy_pk, deleted_at__isnull=False).first()
    if copy is None:
        return ["the named copy is not a deleted Teema."]

    out: list[str] = []
    # Whose copy it is, and that there is no other.
    records = list(
        EvidencePilotRecord._base_manager.filter(matter_id=copy_pk).values_list(
            "record_kind", "evidence"
        )
    )
    if sorted(kind for kind, _evidence in records) != COPY_RECORDS:
        out.append("the copy does not keep exactly its two import records.")
    if not records or any(
        not isinstance(evidence, dict) or str(evidence.get("lovable_id") or "").lower() != topic_id
        for _kind, evidence in records
    ):
        out.append("the copy's import records name another Lovable topic.")
    if _tombstones(topic_id, reference) - {copy_pk}:
        out.append("another deleted Teema held this topic or its number.")
    if copy_pk in _synchronised_as(topic_id):
        out.append("the copy still holds synchronisation records.")

    # An import made it, the replacement retired it, and nothing else happened.
    if copy.origin != MatterOrigin.LEGACY_IMPORT:
        out.append("the copy was not created by an import.")
    if copy.deleted_by_id is not None:
        out.append("a person deleted the copy.")
    if copy.reference_year is not None or copy.reference_number is not None:
        out.append("the copy still holds a number.")
    events = list(ChangeEvent._base_manager.filter(matter_id=copy_pk))
    if sorted(e.event_type for e in events) != sorted(
        [ChangeEventType.MATTER_CREATED, ChangeEventType.MATTER_DELETED]
    ):
        out.append("the copy's history is not exactly its creation and its deletion.")
    if any(_by_a_person(e) for e in events):
        out.append("a person is named in the copy's history.")
    for event in events:
        if event.event_type == ChangeEventType.MATTER_DELETED:
            out.extend(_deletion_problems(event.payload, reference))

    # The security audit says the same: deleted once, released once, by nobody.
    audit = list(
        SecurityAuditEvent.objects.filter(
            Q(subject_id=copy_pk) | Q(pk__in=_number_events(reference).values("pk"))
        )
    )
    kinds = Counter(e.event_type for e in audit)
    if kinds[SecurityEventType.MATTER_DELETED] != 1:
        out.append("the security audit does not hold exactly one deletion.")
    if kinds[SecurityEventType.REFERENCE_RELEASED] != 1:
        out.append("the security audit does not hold exactly one release of the number.")
    if set(kinds) - {SecurityEventType.MATTER_DELETED, SecurityEventType.REFERENCE_RELEASED}:
        out.append("the security audit holds something else about the copy.")
    if any(
        e.subject_id != copy_pk or not isinstance(e.detail, dict) or _reference(e) != reference
        for e in audit
    ):
        out.append("the security audit names another Teema or another number.")
    if any(_by_a_person(e) for e in audit):
        out.append("a person is named in the security audit of the copy.")
    return out


def _reference(event: Any) -> str:
    return str(event.detail.get("reference") or "")


def _deletion_problems(payload: Any, reference: str) -> list[str]:
    """The MATTER_DELETED payload: the replacement's own, and nothing of a person's."""
    payload = payload if isinstance(payload, dict) else {}
    provenance, counts, rows = (payload.get(key) for key in ("provenance", "counts", "rows"))
    out = []
    if not isinstance(provenance, dict) or provenance.get("source") != REPLACEMENT_SOURCE:
        out.append("the register replacement did not delete the copy.")
    if payload.get("reference") != reference:
        out.append("the deleted copy had another number.")
    if (
        not isinstance(counts, dict)
        or not counts
        or any(type(n) is not int or n != 0 for n in counts.values())
    ):
        out.append("the copy held documents, opinions, entries or other work.")
    if not isinstance(rows, dict) or not rows or set(rows) - COPY_ROWS:
        out.append("the copy held records an import does not write.")
    return out
