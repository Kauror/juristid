"""What the register and the archive do to a Teema: refreshing it from the register,
retiring it from the current one, marking a historical one inactive and taking it
up again, and promoting one to full work.

The rules for all services are at the top of `app/matters/service_support.py`.
"""

from __future__ import annotations

import datetime
from typing import Any

from django.db import transaction
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.services import record_change_event
from app.core.errors import DomainError
from app.matters.closure_services import (
    end_live_work_for_closure,
    reopen_matter,
)
from app.matters.enums import (
    DataQualityTier,
    MatterOrigin,
    RecordMode,
    StageEpisodeOrigin,
)
from app.matters.locks import (
    lock_matter_for_write,
)
from app.matters.models import (
    Matter,
)
from app.matters.service_support import (
    _UNSET,
    normalize_source_organisations,
)
from app.matters.stage_services import (
    _turn_stage_episode,
)


@transaction.atomic
def mark_historical_archive_inactive(
    *, matter: Matter, actor: Any = None, provenance: dict[str, Any] | None = None
) -> Matter:
    """Record that an imported archive row is no longer current work.

    Deliberately **not** :func:`close_matter`. That operation means a person is
    closing live work now, so it rightly demands a disposition and stamps the
    current time. Neither is available here: the register carried no closure
    concept before 2025, so for a 2014 row the date activity stopped and the
    reason it stopped are simply unknown (ADR 0020).

    So exactly one field moves — ``is_open`` — and the resulting shape

        record_mode=ARCHIVE, is_open=False, disposition="", closed_at=None

    is intentional and is what the closure constraint already allows: "an
    archive row is never forced to invent a closure reason it does not have".
    It reads as *historical at cutover, exact closure fact unknown*, which is
    the honest statement. It does **not** mean the Matter closed on the day
    this ran, and nothing downstream may present it that way.

    Refuses anything that is not an open ARCHIVE record. A FULL Matter is
    current work somebody activated, and the bulk historical default is not
    entitled to demote it.

    **Under the Matter's row lock, and it ends what the Matter owed.** The state
    is re-read here, locked, so the decision and the write see the same row
    whoever the caller is. Then `end_live_work_for_closure`, as every closure
    does (ENG-006): a step, a planned write-up or a feedback wait is live work,
    and none of it may stay owed on a Matter that is no longer current. Each is
    ended with its own ordinary event; the closure itself is still unrecorded.
    """
    matter = lock_matter_for_write(matter.pk)
    if matter.record_mode != RecordMode.ARCHIVE:
        raise DomainError("Ainult arhiivikirje saab muutuda ajalooliseks.")
    if not matter.is_open:
        raise DomainError("Teema on juba suletud.")

    matter.is_open = False
    matter.save(update_fields=["is_open", "updated_at"])
    end_live_work_for_closure(matter=matter, actor=actor)

    record_change_event(
        event_type=ChangeEventType.MATTER_HISTORICAL_CUTOVER_CLOSED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary="Ajalooline kirje: enam mitte jooksev töö.",
        payload={**(provenance or {}), "from_is_open": True, "to_is_open": False},
    )
    return matter


@transaction.atomic
def reactivate_historical_matter(*, matter: Matter, actor: Any = None, attestation: str) -> Matter:
    """One old Matter, attested by a person as still current, becomes current.

    The narrow exception the cutover leaves open. It is deliberately per-Matter
    and deliberately requires somebody to say why: the whole point of the
    historical default is that no rule can tell a live 2019 file from a
    finished one, so only a person can (ADR 0020).

    Two existing operations in the only order that works —
    :func:`reopen_matter` first, because :func:`promote_matter_to_full` refuses
    a closed Matter, then the promotion. `reporting_year` and the reference are
    untouched by both, so the Matter keeps reporting under the year it belongs
    to.

    Refuses a Matter carrying a **real** recorded closure. Somebody wrote a
    disposition there, and reversing a professional decision is that person's
    call through the ordinary reopen route, not a side effect of a carry-over
    convenience. This wrapper only reverses the *default* the cutover applied,
    which is recognisable precisely because it invented nothing.

    No `NextAction` is created. What happens next is a decision for whoever
    picks the file up.
    """
    if not attestation.strip():
        raise DomainError("Ajaloolise teema taasavamine vajab põhjendust.")
    if matter.is_open:
        raise DomainError("Teema on juba avatud.")
    if matter.disposition or matter.closed_at is not None:
        raise DomainError(
            "Sellel teemal on tegelik salvestatud sulgemine; kasuta tavalist taasavamist."
        )

    reopen_matter(matter=matter, actor=actor, reason=attestation)
    return promote_matter_to_full(
        matter=matter,
        actor=actor,
        reason=attestation,
        provenance={"operation": "reactivate_historical_matter"},
    )


#: Origins this operation may touch. A natively created Matter is somebody's own
#: work and the register has no authority over it, however confidently a
#: spreadsheet row appears to describe the same subject.
REGISTER_MANAGED_ORIGINS: frozenset[str] = frozenset(
    {MatterOrigin.LEGACY_IMPORT, MatterOrigin.PROMOTED_LEGACY}
)


@transaction.atomic
def retire_from_current_register(
    *, matter: Matter, actor: Any = None, provenance: dict[str, Any] | None = None
) -> Matter:
    """The final snapshot says this imported Matter is no longer current work.

    A third kind of "not current", narrower and better evidenced than the two
    that exist. :func:`close_matter` means a person is closing live work now and
    rightly demands a disposition and a timestamp. Stage 2I's
    :func:`mark_historical_archive_inactive` means a pre-cutover row the
    register said nothing about. This one means the final maintained snapshot
    carries a terminal ``HETKESEIS`` for *this* Matter, or says its work
    continues under a named other one.

    It still invents nothing. The register records no closure date, no reason
    and no closing person for any of these rows, so none is written — and that
    is why the Matter is moved to ARCHIVE rather than left FULL. The closure
    constraint permits ``is_open=False`` with an empty disposition only for an
    archive record, and it is right to: a closed FULL Matter is a professional
    decision and carries the evidence of one. The resulting shape

        record_mode=ARCHIVE, is_open=False, disposition="", closed_at=None

    reads as *the final register no longer lists this as current; the exact
    closure fact is unknown*, which is the honest statement and the same one
    Stage 2I settled on (ADR 0020, ADR 0021).

    Refuses a native Matter, and refuses one carrying a real recorded closure —
    reversing or restating a professional decision is that person's call. The
    caller classifies both as REVIEW_REQUIRED rather than catching an exception.

    **Under the Matter's row lock, and it ends what the Matter owed** — the rule
    `mark_historical_archive_inactive` states, for the same reason (ENG-006).
    The planner holds a Matter with live native work back for review; this is
    what guarantees that anything still owed when the retirement does happen is
    ended with its ordinary event rather than stranded on a closed file.
    """
    matter = lock_matter_for_write(matter.pk)
    if matter.origin not in REGISTER_MANAGED_ORIGINS:
        raise DomainError("Registri operatsioon ei muuda kohapeal loodud teemat.")
    if matter.disposition or matter.closed_at is not None:
        raise DomainError("Teemal on tegelik salvestatud sulgemine; seda ei kirjutata üle.")

    if matter.record_mode == RecordMode.ARCHIVE and not matter.is_open:
        # Already where this operation would put it. Returning unchanged is what
        # makes a second run a no-op rather than a second audit event.
        return matter

    previous_mode = matter.record_mode
    previous_open = matter.is_open

    matter.record_mode = RecordMode.ARCHIVE
    matter.is_open = False
    matter.save(update_fields=["record_mode", "is_open", "updated_at"])
    end_live_work_for_closure(matter=matter, actor=actor)

    record_change_event(
        event_type=ChangeEventType.MATTER_REGISTER_CUTOVER_RETIRED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary="Lõpliku registri järgi enam mitte jooksev töö.",
        payload={
            **(provenance or {}),
            "from_record_mode": previous_mode,
            "to_record_mode": matter.record_mode,
            "from_is_open": previous_open,
            "to_is_open": False,
        },
    )
    return matter


@transaction.atomic
def refresh_matter_from_register(
    *,
    matter: Matter,
    owner: Any = _UNSET,
    stage: Any = _UNSET,
    received_date: Any = _UNSET,
    response_deadline: Any = _UNSET,
    source_organisations: Any = _UNSET,
    addressee_organisation: Any = _UNSET,
    actor: Any = None,
    provenance: dict[str, Any] | None = None,
) -> tuple[Matter, dict[str, Any]]:
    """Bring one imported Matter's fields up to the approved snapshot.

    Every argument defaults to ``_UNSET``, which means *the source could not
    settle this* and is not the same as ``None``, which means *the source says
    empty*. The caller resolves each field before calling; nothing is guessed
    here.

    Only fields the register is authoritative for, and only on a
    register-managed Matter. Returns the Matter and a map of what actually
    moved, so a run that changes nothing records nothing — which is what makes
    the operation idempotent in the audit trail as well as in the data.

    Deliberately absent: ``title``. The register's wording and the department's
    may both be right, later native editing is real work, and overwriting a
    title people navigate by would be the change nobody asked for.

    ``source_organisations`` inherits the same three-way distinction now that
    the sender side is plural, and the middle case is the one worth naming:
    ``_UNSET`` means the source could not settle the sender and the canonical
    set is left alone, ``[]`` means the source says there is no sender, and a
    one-element list means it resolved exactly one. The resolved set *replaces*
    what is stored rather than being added to it — the register stayed
    authoritative for this field when it was singular, and accumulating a stale
    reading beside a fresh one would be a new behaviour nobody asked for
    (Agent-E brief 25, 27, 61).
    """
    if matter.origin not in REGISTER_MANAGED_ORIGINS:
        raise DomainError("Registri operatsioon ei muuda kohapeal loodud teemat.")

    proposed = {
        "owner": owner,
        "stage": stage,
        "received_date": received_date,
        "response_deadline": response_deadline,
        "addressee_organisation": addressee_organisation,
    }

    changed: dict[str, Any] = {}
    for field, value in proposed.items():
        if value is _UNSET:
            continue
        current = getattr(matter, field)
        current_id = getattr(current, "pk", current)
        new_id = getattr(value, "pk", value)
        if current_id == new_id:
            continue
        setattr(matter, field, value)
        changed[field] = {"from": str(current_id or ""), "to": str(new_id or "")}

    # The sender set, written through the same event rather than through
    # `set_organisations`. Calling that here would raise a second, competing
    # organisation-change event for one refresh, and this operation already has
    # an event that says what the register moved (brief 26).
    senders: list[Any] | None = None
    if source_organisations is not _UNSET:
        senders = normalize_source_organisations(source_organisations)
        current_ids = sorted(
            str(pk) for pk in matter.source_organisations.values_list("pk", flat=True)
        )
        new_ids = sorted(str(organisation.pk) for organisation in senders)
        if current_ids == new_ids:
            senders = None
        else:
            changed["source_organisations"] = {"from": current_ids, "to": new_ids}

    if not changed:
        return matter, {}

    scalar_extra: list[str] = []
    if "response_deadline" in changed and matter.response_requested_at is not None:
        # The register moved a deadline somebody had recorded as a request. The
        # recorded one ends as replaced — never silently overwritten — and the
        # register's date is read as the importer's: a legacy deadline
        # (docs/adr/0135 §3).
        from app.matters.enums import ResponseDeadlineOutcome
        from app.matters.models import MatterResponseDeadline

        previous = changed["response_deadline"]["from"]
        if previous:
            MatterResponseDeadline.objects.create(
                matter=matter,
                deadline=datetime.date.fromisoformat(previous),
                requested_at=matter.response_requested_at,
                outcome=ResponseDeadlineOutcome.SUPERSEDED,
                note="Registri värskendus asendas tähtaja.",
                next_deadline=matter.response_deadline,
                ended_at=timezone.now(),
                ended_by=actor if getattr(actor, "pk", None) else None,
            )
        matter.response_requested_at = None
        scalar_extra.append("response_requested_at")

    if senders is not None:
        matter.source_organisations.set(senders)

    if "stage" in changed:
        # The register moved `Hetkeseis`, so a period ends and one begins — as
        # an import: neither the end nor the start is a moment this system saw,
        # and neither is stored (docs/adr/0131 §3). Under the Matter's lock,
        # like every other period change; the refresh keeps its one event, and
        # an imported stage never closes a Matter here — retiring imported work
        # is the register cutover's decision, not a side effect of a refresh.
        locked = lock_matter_for_write(matter.pk)
        _turn_stage_episode(matter=locked, stage=matter.stage, origin=StageEpisodeOrigin.IMPORTED)

    scalar_fields = [field for field in changed if field != "source_organisations"]
    matter.save(update_fields=[*scalar_fields, *scalar_extra, "updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_SOURCE_FIELDS_REFRESHED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary="Väljad uuendatud lõpliku registri hetktõmmise põhjal.",
        payload={**(provenance or {}), "fields": changed},
    )
    return matter, changed


@transaction.atomic
def promote_matter_to_full(
    *, matter: Matter, actor: Any = None, reason: str = "", provenance: dict[str, Any] | None = None
) -> Matter:
    """Activate an imported archive record as current work.

    The reviewed "promote to full Matter" operation the specification describes:
    it *enriches and activates* an existing record and changes neither its
    identity nor its provenance (19.4). The reference stays, the source
    references stay, the title stays, and the imported owner, stage and dates
    stay exactly as the register left them.

    ``origin`` becomes ``PROMOTED_LEGACY``, which is what that value has always
    been for. It stays inside ``REGISTER_YEAR_ORIGINS``, so no year statistic
    moves; what it adds is the ability to ask which records the cutover
    activated rather than inferring it from a date.

    The data-quality tier moves no further than **Tier 2**. Tier 1 means
    "verified at cutover" and the specification is explicit that the active set
    is attested by people, one lawyer's slice at a time (19.5, 19.6). A bulk
    operator command has not done that, and claiming it had would put a
    verification badge on records nobody read.

    Nothing is fabricated. No next action, no submission, no sent date, no
    outcome and no closure timestamp: a promoted Matter with no ``Järgmiseks``
    correctly shows *Järgmiseks puudub*, which is useful current data quality
    rather than a hole to fill with a guess (Stage-2F brief 18, 19).
    """
    if matter.record_mode == RecordMode.FULL:
        raise DomainError("Teema on juba täielik kirje.")
    if not matter.is_open:
        # A FULL Matter that is closed must carry a closure timestamp, and the
        # register never recorded one. Promoting this would mean either
        # inventing a date or writing a row the database refuses
        # (``matters_closure_fields_consistent``).
        raise DomainError(
            "Suletud arhiivikirjet ei aktiveerita; sulgemise kuupäeva allikas ei ole."
        )

    previous_origin = matter.origin
    previous_tier = matter.data_quality_tier

    matter.record_mode = RecordMode.FULL
    matter.origin = MatterOrigin.PROMOTED_LEGACY
    if previous_tier == DataQualityTier.TIER_3_REGISTER_ARCHIVE or not previous_tier:
        matter.data_quality_tier = DataQualityTier.TIER_2_RICH_HISTORY
    matter.save(
        update_fields=["record_mode", "origin", "data_quality_tier", "updated_at"],
    )

    record_change_event(
        event_type=ChangeEventType.MATTER_PROMOTED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary=reason[:200],
        payload={
            "from_record_mode": RecordMode.ARCHIVE.value,
            "to_record_mode": RecordMode.FULL.value,
            "is_open": matter.is_open,
            "from_origin": previous_origin,
            "to_origin": matter.origin,
            "from_data_quality_tier": previous_tier,
            "to_data_quality_tier": matter.data_quality_tier,
            **(provenance or {}),
        },
    )
    return matter
