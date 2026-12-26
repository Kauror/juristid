"""Bringing a Teema into being: its reference number, `create_matter` and the
importer's `create_imported_matter`; and the two marks on the whole Teema, whether
it is a test record and who may see it.

The rules for all services are at the top of `app/matters/service_support.py`.
"""

from __future__ import annotations

import uuid
from typing import Any

from django.db import transaction
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.operations import FILES_OPERATION
from app.audit.services import record_change_event
from app.core.enums import Visibility, most_restrictive
from app.core.errors import DomainError
from app.matters.assignment_services import (
    _raise_assignment_notice,
)
from app.matters.enums import (
    MatterDataClass,
    MatterOrigin,
    RecordMode,
)
from app.matters.locks import (
    lock_matter_for_evidence_integrity,
)
from app.matters.models import (
    Matter,
    MatterReferenceSequence,
    NativeMatterReferenceSequence,
)
from app.matters.service_support import (
    normalize_source_organisations,
    refuse_several_legal_instruments,
)
from app.matters.stage_services import (
    _episode_origin_for_creation,
    _open_stage_episode,
)
from app.submissions.models import Submission
from app.workflow.enums import Track


@transaction.atomic
def allocate_matter_reference(year: int | None = None) -> tuple[int, int]:
    """Reserve the next ``YYYY_N`` reference for the given year.

    The row lock makes concurrent creation safe; the unique constraint on
    Matter is the backstop if anything ever bypasses this function.
    """
    reference_year = year or timezone.localdate().year
    MatterReferenceSequence.objects.get_or_create(year=reference_year)
    sequence = MatterReferenceSequence.objects.select_for_update().get(pk=reference_year)
    sequence.last_number += 1
    sequence.save(update_fields=["last_number", "updated_at"])
    return reference_year, sequence.last_number


@transaction.atomic
def allocate_native_reference(year: int | None = None) -> tuple[int, int]:
    """Reserve the next «J-YYYY-NNN» reference in Juristid's own namespace (docs/adr/0241).

    Its own counter (`NativeMatterReferenceSequence`), under the same kind of
    row lock as `allocate_matter_reference`, and never Lovable's: nothing here
    reads or writes `MatterReferenceSequence`. The partial unique constraint
    ``matters_unique_native_reference`` is the backstop.
    """
    reference_year = year or timezone.localdate().year
    NativeMatterReferenceSequence.objects.get_or_create(year=reference_year)
    sequence = NativeMatterReferenceSequence.objects.select_for_update().get(pk=reference_year)
    sequence.last_number += 1
    sequence.save(update_fields=["last_number", "updated_at"])
    return reference_year, sequence.last_number


@transaction.atomic
def reserve_matter_reference(year: int, number: int) -> int:
    """Make sure the sequence for ``year`` will never hand out ``number`` again.

    Called for every valid reference the register holds — including the ones it
    has merely *reserved*. The current year's sheet is pre-numbered ahead of
    use: the supplied snapshot runs to ``2026_300`` while only 192 rows carry a
    matter. Those unused numbers are still spoken for on paper, so a sequence
    that only knew about imported rows would hand ``2026_193`` to the next
    natively created Matter and collide with a file a lawyer already has open.

    Idempotent, and takes the same row lock as allocation, so an import running
    beside ordinary work cannot interleave badly.
    """
    MatterReferenceSequence.objects.get_or_create(year=year)
    sequence = MatterReferenceSequence.objects.select_for_update().get(pk=year)
    if number > sequence.last_number:
        sequence.last_number = number
        sequence.save(update_fields=["last_number", "updated_at"])
    return sequence.last_number


@transaction.atomic
def create_imported_matter(
    *,
    title: str,
    reference_year: int | None,
    reference_number: int | None,
    actor: Any = None,
    record_mode: str = RecordMode.ARCHIVE,
    source_organisations: Any = None,
    **extra: Any,
) -> Matter:
    """Create a Matter from a legacy register row, keeping its own reference.

    Distinct from :func:`create_matter` in exactly one respect that matters: it
    never allocates a new number. An imported row arrives with the reference the
    department has used for years, and issuing it a second, different one would
    break the only identifier anyone carries in their head.

    The sequence is still pushed forward, so native creation after an import
    cannot collide with it.
    """
    if not title.strip():
        raise DomainError("Teema vajab pealkirja.")

    matter = create_matter(
        title=title,
        actor=actor,
        assign_reference=False,
        record_mode=record_mode,
        origin=MatterOrigin.LEGACY_IMPORT,
        reporting_year=reference_year,
        # Named rather than left in `**extra` so the plural sender contract is
        # visible at the importer's entry point too. An era whose contract
        # resolves one sender passes a one-element list; an era whose
        # counterparty column meant the addressee passes nothing at all, and the
        # direction is still decided by the contract and never here
        # (Agent-E brief 19, 48).
        source_organisations=source_organisations,
        **extra,
    )

    if reference_year is not None and reference_number is not None:
        matter.reference_year = reference_year
        matter.reference_number = reference_number
        matter.save(update_fields=["reference_year", "reference_number", "updated_at"])
        reserve_matter_reference(reference_year, reference_number)

    return matter


@transaction.atomic
def create_matter(
    *,
    title: str,
    actor: Any = None,
    owner: Any = None,
    assign_reference: bool = True,
    reference_year: int | None = None,
    record_mode: str = RecordMode.FULL,
    origin: str = MatterOrigin.NATIVE,
    visibility: str = Visibility.NORMAL,
    data_class: str = MatterDataClass.REAL,
    source_organisations: Any = None,
    provenance: dict[str, Any] | None = None,
    files_operation_id: uuid.UUID | None = None,
    **extra: Any,
) -> Matter:
    """Create a Matter. Only the title is required (specification 3.8).

    ``data_class`` defaults to REAL, which is what makes every importer, every
    fixture and every existing caller keep producing business data without
    being changed (Agent-C brief 29).

    ``source_organisations`` is named rather than left to ``**extra`` because it
    is a relation and not a column: it cannot be passed to ``objects.create``
    and has to be written once the Matter has a primary key. Keeping it in the
    signature is what stops a caller handing a list to a keyword argument that
    used to take one organisation and getting a confusing ``ValueError`` from
    deep inside the ORM (Agent-E brief 18).

    ``provenance`` means the same thing here as it does in
    :func:`assign_matter`: this record, and the ownership on it, was
    materialised by an operation rather than chosen by a colleague. It is what a
    seeding command passes so that a synthetic world does not open with a queue
    of «Uus asi» rows nobody was told anything by. Creating a Matter *is* an
    assignment when it names an owner, and this is the second half of the same
    boundary — the owner column is written here, directly, and never reaches
    :func:`assign_matter` (docs/adr/0051).

    ``files_operation_id`` is the operation the same press is about to file its
    files in. «Teema loodud» names it and stands outside it, so `Teema käik`
    keeps two rows and the files are still known as the ones the Teema came with
    (`app.documents.services.remove_files_of_deleted_opinion`).
    """
    if not title.strip():
        raise DomainError("Teema vajab pealkirja.")
    if visibility not in Visibility.values:
        raise DomainError(f"Tundmatu nähtavus {visibility!r}.")
    validate_test_classification(data_class=data_class, origin=origin)
    track = extra.get("track", "")
    if track and track not in Track.values:
        raise DomainError(f"Tundmatu menetlusliik {track!r}.")
    # A Teema the Chamber starts itself has nothing that arrived (docs/adr/0151
    # §2). Its `Arvamuse tähtaeg` is the lawyer's own and optional since the
    # amendment of 2026-10-13, and is written like any other. An importer
    # records whatever the register says.
    if track == Track.KODA_INITIATIVE and origin == MatterOrigin.NATIVE:
        from app.matters.initiative import INITIATIVE_HAS_NO_RECEIVED_DATE

        if extra.get("received_date"):
            raise DomainError(INITIATIVE_HAS_NO_RECEIVED_DATE)

    year_number: tuple[int, int] | None = None
    native_number: tuple[int, int] | None = None
    if assign_reference:
        # **Whose namespace** (docs/adr/0241, owner 2026-11-30): while Lovable
        # numbers the register its next ``YYYY_N`` is not ours to take, so the
        # Teema is numbered «J-YYYY-NNN» from Juristid's own sequence, which
        # never touches Lovable's. Otherwise (no Lovable register, or after
        # final cutover) the familiar ``YYYY_N``. A creation bringing its
        # source's own number (`create_imported_matter`) never reaches this line.
        from app.matters.reference_namespace import lovable_numbers_the_register

        if lovable_numbers_the_register():
            native_number = allocate_native_reference(reference_year)
        else:
            year_number = allocate_matter_reference(reference_year)

    # Free text, not taxonomy. Trimmed and length-capped here so it cannot
    # arrive as whitespace or overflow the column, and deliberately *not*
    # turned into a PolicyArea or a Tag (Stage-2E.1 brief 20).
    other_area = str(extra.pop("policy_area_other", "") or "").strip()
    if other_area:
        extra["policy_area_other"] = other_area[:400]

    # Same treatment as `policy_area_other` directly above, and for the same
    # reason: one place normalises it, so two callers cannot store the same
    # answer two ways. It is cleared rather than kept when `Muu` is not among
    # the chosen instruments — that decision belongs to the form, which knows
    # what was ticked; what this guarantees is only the shape.
    other_instrument = str(extra.pop("legal_instrument_other", "") or "").strip()
    if other_instrument:
        extra["legal_instrument_other"] = other_instrument[:400]

    policy_areas = extra.pop("policy_areas", None)
    # A relation, not a column, so it cannot go to `objects.create` and is
    # written once the Matter has a primary key — exactly like `policy_areas`.
    # Named in `extra` rather than in the signature because every caller that
    # sets it is a form, and adding a keyword to a service twenty callers share
    # to serve one of them buys nothing (task §17).
    legal_instruments = extra.pop("legal_instruments", None)
    # Native creation is a person filing new work, and new work names one
    # instrument. An importer reads a register cell that may name two and
    # records what it says (`create_imported_matter`, origin LEGACY_IMPORT).
    if origin == MatterOrigin.NATIVE:
        refuse_several_legal_instruments(legal_instruments)
    # Validated before the Matter exists, so a bad sender fails the whole
    # creation rather than leaving a titled Matter behind with no senders.
    senders = normalize_source_organisations(source_organisations)

    matter = Matter.objects.create(
        title=title.strip(),
        owner=owner,
        record_mode=record_mode,
        origin=origin,
        visibility=visibility,
        data_class=data_class,
        reference_year=year_number[0] if year_number else None,
        reference_number=year_number[1] if year_number else None,
        native_reference_year=native_number[0] if native_number else None,
        native_reference_number=native_number[1] if native_number else None,
        reporting_year=extra.pop("reporting_year", (year_number or native_number or (None,))[0]),
        **extra,
    )
    if policy_areas:
        matter.policy_areas.set(policy_areas)
    if legal_instruments:
        # `.set()` and not `.add()`: a list that names the same type twice is
        # one relation, because that is what the relation means.
        matter.legal_instruments.set(legal_instruments)
    if senders:
        matter.source_organisations.set(senders)

    # **A Matter created holding a `Hetkeseis` begins its first period now**,
    # before `Teema loodud` is written, so the creation reads inside it. One
    # created with no stage begins none: `Määramata` is not a period, and the
    # first one starts when the first stage is chosen (docs/adr/0131 §2). An
    # imported Matter's stage was written by the register at some moment nobody
    # recorded, so its period has no start rather than the import's.
    if matter.stage_id is not None:
        _open_stage_episode(
            matter=matter,
            stage=matter.stage,
            origin=_episode_origin_for_creation(origin),
            at=matter.created_at,
        )

    record_change_event(
        event_type=ChangeEventType.MATTER_CREATED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary=matter.title[:200],
        payload={
            "reference": matter.display_reference,
            "record_mode": matter.record_mode,
            "origin": matter.origin,
            # Carried on the creation event rather than raising a second one.
            # MATTER_CREATED already says what kind of record this is; a
            # separate MATTER_DATA_CLASS_CHANGED beside it would describe a
            # change that never happened (Agent-C brief 17).
            "data_class": matter.data_class,
            **({FILES_OPERATION: str(files_operation_id)} if files_operation_id else {}),
            **(provenance or {}),
        },
    )

    # A native Matter somebody created with an owner on it is a hand-over like
    # any other, and it never passes through `assign_matter` — the column is
    # written above. An imported or OneNote-derived record with an owner is not:
    # nobody was told anything, the ownership is a fact reconstructed from a
    # spreadsheet cell, and the day of the import is not the day it landed on
    # that person's desk (docs/adr/0051, §26 no historical backfill).
    if provenance is None and origin == MatterOrigin.NATIVE:
        _raise_assignment_notice(matter=matter, owner=owner, actor=actor)
    return matter


def validate_test_classification(*, data_class: str, origin: str) -> None:
    """Refuse an unknown class, and refuse TEST on anything not created here.

    The second rule is the load-bearing one. TEST means "made while developing
    Juristid", so the only Matter that can honestly carry it is one this system
    created. An imported register row is somebody's real work from years ago,
    with provenance that cannot be reconstructed, and marking it disposable
    because a control sat next to the wrong row is the single most expensive
    mistake this feature could enable.

    Mirrored by the ``matters_test_data_is_native`` database constraint, because
    this function is not the only thing that can write the column
    (Agent-C brief 12, 17, 48).
    """
    if data_class not in MatterDataClass.values:
        raise DomainError(f"Tundmatu andmeklass {data_class!r}.")
    if data_class == MatterDataClass.TEST and origin != MatterOrigin.NATIVE:
        raise DomainError(
            "Testandmeteks saab märkida ainult süsteemis loodud teema. "
            "Ajalooline või imporditud kirje jääb alati pärisandmeteks."
        )


@transaction.atomic
def set_matter_data_class(*, matter: Matter, data_class: str, actor: Any = None) -> Matter:
    """Reclassify a Matter as real business data or as development data.

    Both directions are supported and both are ordinary. A development record
    created without ticking the box is the common case; the opposite —
    a real matter somebody opened while demonstrating the system — happens too.

    Child records are deliberately left alone. Their testness is derived from
    this Matter every time it is read, exactly as their visibility is, so
    nothing here can go stale and no combination of a REAL Matter with a TEST
    submission is representable (Agent-C brief 18, 20).
    """
    validate_test_classification(data_class=data_class, origin=matter.origin)

    previous = matter.data_class
    if previous == data_class:
        return matter

    matter.data_class = data_class
    matter.save(update_fields=["data_class", "updated_at"])

    record_change_event(
        event_type=ChangeEventType.MATTER_DATA_CLASS_CHANGED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary=f"{previous} → {data_class}",
        payload={"from": previous, "to": data_class},
    )
    return matter


def _submissions_left_above_their_evidence(*, matter: Matter, visibility: str) -> int:
    """How many submissions this Matter visibility would leave above their evidence.

    A Submission's final evidence may never be less restricted than the
    Submission itself, or the exact text of a restricted opinion is listed and
    downloadable by people who cannot see the opinion at all (docs/adr/0011).
    Both sides of that comparison are derived from the Matter's visibility, so
    the Matter is the third thing that can break the rule — and unlike the other
    two it does so without either record being written.

    It breaks in one direction only. Tightening the Matter raises both sides
    together; relaxing it drops the evidence to whatever its own override says
    while a Submission carrying its own RESTRICTED override stays where it is.
    The comparison is written out in full rather than reduced to that one case,
    so it stays correct if the vocabulary ever gains a third value.

    A Matter has a handful of submissions, and this reads two columns of them.
    """
    from app.submissions.models import SubmissionSentFile

    rows = list(
        Submission.objects.filter(matter=matter, final_version__isnull=False)
        .order_by()
        .values_list("visibility_override", "final_version__document__visibility_override")
    )
    # A send's further files stand under the same rule (docs/adr/0144 §5).
    rows += list(
        SubmissionSentFile.objects.filter(submission__matter=matter)
        .order_by()
        .values_list("submission__visibility_override", "version__document__visibility_override")
    )
    stranded = 0
    for submission_override, evidence_override in rows:
        submission_effective = most_restrictive(
            visibility, submission_override or Visibility.NORMAL
        )
        evidence_effective = most_restrictive(visibility, evidence_override or Visibility.NORMAL)
        if most_restrictive(evidence_effective, submission_effective) != evidence_effective:
            stranded += 1
    return stranded


@transaction.atomic
def set_matter_visibility(*, matter: Matter, visibility: str, actor: Any = None) -> Matter:
    """Change a Matter's visibility, audited.

    Child records need no update: their effective visibility is derived from
    this value every time it is read, so tightening the Matter tightens every
    child immediately and relaxing it leaves individually restricted children
    restricted. Nothing here can go stale, and a write that bypasses this
    function changes what children are visible just as correctly — it only
    misses the audit record (docs/adr/0005).

    The one derived relationship that does not survive the change on its own is
    a Submission's final evidence, which is refused here rather than left to
    become false. See `_submissions_left_above_their_evidence`.

    That refusal is only as good as the moment it is evaluated in. Binding final
    evidence writes the Submission, not the Matter, so before DATA-002 the two
    operations touched no row in common: each could read a database in which the
    other had not committed, each pass, and both commit. The count below is
    therefore taken under the Matter's own row lock, after which it sees every
    pointer committed up to that instant — and any binding transaction still in
    flight is queued behind this one rather than invisible to it
    (app/matters/locks.py, docs/adr/0040).
    """
    if visibility not in Visibility.values:
        raise DomainError(f"Tundmatu nähtavus {visibility!r}.")

    # A cheap read of the caller's instance, only to skip the lock for the
    # common no-op. Everything the decision rests on is re-read below.
    if matter.visibility == visibility:
        return matter

    locked = lock_matter_for_evidence_integrity(matter.pk)

    # Re-read, not remembered: this transaction may have waited here, and what
    # it knew before waiting is exactly what the wait invalidates.
    previous = locked.visibility
    if previous == visibility:
        return matter

    stranded = _submissions_left_above_their_evidence(matter=locked, visibility=visibility)
    if stranded:
        # Counted, never named: the submissions this refers to are the
        # restricted ones, and the person editing the Matter is not necessarily
        # someone who may read them.
        raise DomainError(
            f"Selle nähtavusega jääks {stranded} arvamuse lõplik tõend arvamusest endast "
            "vähem piiratuks. Piira enne nende arvamuste tõenddokumente või muuda "
            "arvamuste enda piirangut."
        )

    locked.visibility = visibility
    locked.save(update_fields=["visibility", "updated_at"])

    record_change_event(
        event_type=ChangeEventType.MATTER_VISIBILITY_CHANGED,
        matter=locked,
        actor=actor,
        obj=locked,
        payload={"from": previous, "to": visibility},
    )
    matter.visibility = visibility
    return matter
