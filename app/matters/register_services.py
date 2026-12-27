"""What the archive does to a Teema: marking a historical one inactive and taking it up
again, and promoting one to full work.

The rules for all services are at the top of `app/matters/service_support.py`.
"""

from __future__ import annotations

from typing import Any

from django.db import transaction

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
)
from app.matters.locks import (
    lock_matter_for_write,
)
from app.matters.models import (
    Matter,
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
