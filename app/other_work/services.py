"""Every write a «Muud tööd» page takes (docs/adr/0290).

The page's `Matter` row is locked first, as every Teema write locks it, and an ended page
takes nothing but «Ava uuesti» and its deletion. Files go through the document services a
Teema uses, so the evidence store, the text reading and the search rows are the same.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time
from typing import Any

from django.db import IntegrityError, transaction
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.operations import composer_operation
from app.audit.services import record_change_event
from app.core.errors import DomainError
from app.documents.derivatives import EmailAttachmentLink
from app.documents.enums import DocumentRole
from app.documents.models import Document
from app.documents.services import (
    add_evidence_version,
    create_document,
    read_uploads,
    remove_document,
)
from app.documents.uploads import document_title_for
from app.matters.locks import lock_matter_for_write
from app.matters.models import Matter, MatterSaveOnce
from app.matters.service_support import normalize_entry_url
from app.other_work.models import (
    ROW_TEXT_MAX_LENGTH,
    YEAR_LABEL_MAX_LENGTH,
    OtherWorkFile,
    OtherWorkRow,
    OtherWorkYear,
)
from app.related_materials.services import link_related_matters, unlink_related_matters
from app.workflow.enums import Disposition

ENDED_REFUSAL = "Töö on lõpetatud. Vajuta «Ava uuesti» ja salvesta siis."
ALREADY_SAVED = "See vorm on juba salvestatud."
EMPTY_ROW_REFUSAL = "Kirjuta, mida tehti, või lisa fail või link."
TITLE_REQUIRED = "Kirjuta pealkiri."
YEAR_REQUIRED = "Kirjuta aasta."
YEAR_TAKEN = "See aasta on juba olemas."
YEAR_NOT_EMPTY = "Aastal on ridu. Kustuta või tõsta need enne mujale."


class AlreadySaved(DomainError):
    """The drawn form's `salvestus` token was spent by an earlier save of it."""


def _locked(work: Matter, *, ended_too: bool = False) -> Matter:
    """The page under its lock. A Teema's id is as unknown here as a deleted page's."""
    locked = lock_matter_for_write(work.pk)
    if not locked.is_other_work:
        raise Matter.DoesNotExist
    if not locked.is_open and not ended_too:
        raise DomainError(ENDED_REFUSAL)
    return locked


def _spend(work: Matter, token: Any, purpose: str) -> None:
    """One save per drawn form (`MatterSaveOnce`). ``None`` is a save without a form."""
    if token is None:
        return
    try:
        with transaction.atomic():
            MatterSaveOnce.objects.create(token=token, matter=work, purpose=purpose)
    except IntegrityError as error:
        raise AlreadySaved(ALREADY_SAVED) from error


def _saved(work: Matter) -> None:
    """Move the page's change time. Saving it also refreshes its search row, which holds
    the text of its rows (`app.search.signals`), so this comes last."""
    work.save(update_fields=["updated_at"])


def _clean_title(title: str) -> str:
    cleaned = " ".join((title or "").split())
    if not cleaned:
        raise DomainError(TITLE_REQUIRED)
    return cleaned


def clean_label(label: str) -> str:
    cleaned = " ".join((label or "").split())
    if not cleaned:
        raise DomainError(YEAR_REQUIRED)
    if len(cleaned) > YEAR_LABEL_MAX_LENGTH:
        raise DomainError(f"Aasta võib olla kuni {YEAR_LABEL_MAX_LENGTH} tähemärki.")
    return cleaned


# -- the page -------------------------------------------------------------------------


@transaction.atomic
def create_work(
    *,
    title: str,
    owner: Any,
    actor: Any,
    year: str = "",
    related: Sequence[Matter] = (),
    once_token: Any = None,
    provenance: dict[str, Any] | None = None,
) -> Matter:
    """«+ Uus töö». No number, no stage, no deadline and no «Uus asi» notice for anyone."""
    if once_token is not None and MatterSaveOnce.objects.filter(token=once_token).exists():
        raise AlreadySaved(ALREADY_SAVED)
    with composer_operation():
        work = Matter.all_objects.create(
            title=_clean_title(title), owner=owner, is_other_work=True, is_open=True
        )
        _spend(work, once_token, "other-work-create")
        record_change_event(
            event_type=ChangeEventType.MATTER_CREATED,
            matter=work,
            actor=actor,
            obj=work,
            summary=work.title[:200],
            payload={"other_work": True, **(provenance or {})},
        )
        if (year or "").strip():
            _add_year(work, year, actor)
        for other in related:
            link_related_matters(matter=work, other=other, actor=actor)
        _saved(work)
    return work


@transaction.atomic
def update_work(*, work: Matter, title: str, owner: Any, actor: Any) -> Matter:
    """«Muuda»: the name and the Vastutaja."""
    locked = _locked(work)
    cleaned = _clean_title(title)
    with composer_operation():
        if cleaned != locked.title:
            before, locked.title = locked.title, cleaned
            record_change_event(
                event_type=ChangeEventType.MATTER_TITLE_CHANGED,
                matter=locked,
                actor=actor,
                obj=locked,
                summary=cleaned[:200],
                payload={"previous": before, "current": cleaned},
            )
        if getattr(owner, "pk", None) != locked.owner_id:
            previous, locked.owner = locked.owner, owner
            record_change_event(
                event_type=ChangeEventType.MATTER_ASSIGNED,
                matter=locked,
                actor=actor,
                obj=locked,
                summary=owner.display_name if owner else "",
                payload={
                    "from_name": previous.display_name if previous else None,
                    "to_name": owner.display_name if owner else None,
                    "previous_owner_id": str(previous.pk) if previous else None,
                    "new_owner_id": str(owner.pk) if owner else None,
                },
            )
        locked.save(update_fields=["title", "owner", "updated_at"])
        _saved(locked)
    return locked


@transaction.atomic
def relate(*, work: Matter, others: Sequence[Matter], actor: Any) -> None:
    """«Seotud teemad»: a Teema, never another page of this kind."""
    locked = _locked(work)
    for other in others:
        if other.is_other_work:
            raise Matter.DoesNotExist
        link_related_matters(matter=locked, other=other, actor=actor)


@transaction.atomic
def unrelate(*, work: Matter, other: Matter, actor: Any) -> None:
    unlink_related_matters(matter=_locked(work), other=other, actor=actor)


@transaction.atomic
def end_work(*, work: Matter, actor: Any) -> Matter:
    """«Lõpeta»: nothing more is added until «Ava uuesti»."""
    locked = _locked(work)
    locked.is_open = False
    locked.disposition = Disposition.COMPLETED
    locked.closed_at = timezone.now()
    locked.closed_by = actor
    locked.save(update_fields=["is_open", "disposition", "closed_at", "closed_by", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_CLOSED, matter=locked, actor=actor, obj=locked
    )
    return locked


@transaction.atomic
def reopen_work(*, work: Matter, actor: Any) -> Matter:
    locked = _locked(work, ended_too=True)
    if locked.is_open:
        return locked
    locked.is_open = True
    locked.disposition = ""
    locked.closed_at = None
    locked.closed_by = None
    locked.save(update_fields=["is_open", "disposition", "closed_at", "closed_by", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_REOPENED, matter=locked, actor=actor, obj=locked
    )
    return locked


# -- years ----------------------------------------------------------------------------


def _refuse_taken(work: Matter, label: str, *, but: Any = None) -> None:
    taken = OtherWorkYear.objects.filter(matter=work, label__iexact=label)
    if (taken.exclude(pk=but) if but else taken).exists():
        raise DomainError(YEAR_TAKEN)


def _add_year(
    work: Matter, label: str, actor: Any, provenance: dict[str, Any] | None = None
) -> OtherWorkYear:
    cleaned = clean_label(label)
    _refuse_taken(work, cleaned)
    year = OtherWorkYear.objects.create(matter=work, label=cleaned)
    record_change_event(
        event_type=ChangeEventType.OTHER_WORK_YEAR_ADDED,
        matter=work,
        actor=actor,
        obj=year,
        summary=cleaned,
        payload=provenance or {},
    )
    return year


@transaction.atomic
def add_year(
    *, work: Matter, label: str, actor: Any, provenance: dict[str, Any] | None = None
) -> OtherWorkYear:
    locked = _locked(work)
    year = _add_year(locked, label, actor, provenance)
    _saved(locked)
    return year


@transaction.atomic
def rename_year(*, year: OtherWorkYear, label: str, actor: Any) -> OtherWorkYear:
    locked = _locked(year.matter)
    year = OtherWorkYear.objects.select_for_update().get(pk=year.pk)
    cleaned = clean_label(label)
    if cleaned == year.label:
        return year
    _refuse_taken(locked, cleaned, but=year.pk)
    before, year.label = year.label, cleaned
    year.save(update_fields=["label", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.OTHER_WORK_YEAR_CHANGED,
        matter=locked,
        actor=actor,
        obj=year,
        summary=cleaned,
        payload={"before": before, "after": cleaned},
    )
    _saved(locked)
    return year


@transaction.atomic
def remove_year(*, year: OtherWorkYear, actor: Any) -> None:
    """An empty year only: its rows are never taken along by a click on the heading."""
    locked = _locked(year.matter)
    year = OtherWorkYear.objects.select_for_update().get(pk=year.pk)
    if year.rows.exists():
        raise DomainError(YEAR_NOT_EMPTY)
    record_change_event(
        event_type=ChangeEventType.OTHER_WORK_YEAR_REMOVED,
        matter=locked,
        actor=actor,
        obj=year,
        summary=year.label,
    )
    year.delete()
    _saved(locked)


# -- rows -----------------------------------------------------------------------------


def clean_row(text: str, url: str) -> tuple[str, str]:
    cleaned = (text or "").strip()
    if len(cleaned) > ROW_TEXT_MAX_LENGTH:
        raise DomainError(f"Tekst võib olla kuni {ROW_TEXT_MAX_LENGTH} tähemärki.")
    return cleaned, normalize_entry_url(url)


def _year_of(work: Matter, year: OtherWorkYear | None) -> OtherWorkYear | None:
    if year is not None and year.matter_id != work.pk:
        raise DomainError(YEAR_REQUIRED)
    return year


def _store_files(
    work: Matter, row: OtherWorkRow, accepted: Sequence[Any], actor: Any, **provenance: Any
) -> None:
    for file in accepted:
        document = create_document(
            matter=work, title=document_title_for(file), role=DocumentRole.OTHER, created_by=actor
        )
        add_evidence_version(
            document=document,
            content=file.body,
            original_filename=file.filename,
            mime_type=file.mime_type,
            uploaded_by=actor,
            **provenance,
        )
        OtherWorkFile.objects.create(row=row, document=document)


def _row_facts(row: OtherWorkRow) -> dict[str, Any]:
    """What an event says of a row. Its words stay on the row (`ChangeEvent.payload`)."""
    return {
        "year": row.year.label if row.year is not None else None,
        "date": row.happened_on.isoformat() if row.happened_on else None,
    }


@transaction.atomic
def add_row(
    *,
    work: Matter,
    year: OtherWorkYear | None,
    happened_on: date | None,
    text: str,
    url: str = "",
    uploads: Sequence[Any] = (),
    actor: Any,
    new_year: str = "",
    once_token: Any = None,
    provenance: dict[str, Any] | None = None,
    source_identifier: str = "",
) -> OtherWorkRow | None:
    """«+ Lisa», and «+ Uus aasta» when ``new_year`` is given.

    A new year may be saved with nothing under it yet, and then there is no row. Files
    are all read before the first is stored, so a refused one leaves nothing behind.
    """
    locked = _locked(work)
    _spend(locked, once_token, "other-work-row")
    cleaned, address = clean_row(text, url)
    accepted = read_uploads(uploads) if uploads else []
    with composer_operation():
        if new_year:
            year = _add_year(locked, new_year, actor, provenance)
        empty = not (cleaned or address or accepted)
        if empty and not new_year:
            raise DomainError(EMPTY_ROW_REFUSAL)
        row = None
        if not empty:
            row = OtherWorkRow.objects.create(
                matter=locked,
                year=_year_of(locked, year),
                happened_on=happened_on,
                text=cleaned,
                url=address,
            )
            record_change_event(
                event_type=ChangeEventType.OTHER_WORK_ROW_ADDED,
                matter=locked,
                actor=actor,
                obj=row,
                summary=cleaned[:200],
                payload={**_row_facts(row), **(provenance or {})},
            )
            extra: dict[str, Any] = {}
            if provenance and happened_on:
                # An imported file came on its row's day, not on the day of the import.
                extra["acquired_at"] = timezone.make_aware(datetime.combine(happened_on, time(12)))
            if source_identifier:
                extra["source_identifier"] = source_identifier
            _store_files(locked, row, accepted, actor, **extra)
        _saved(locked)
    return row


@transaction.atomic
def edit_row(
    *,
    row: OtherWorkRow,
    year: OtherWorkYear | None,
    happened_on: date | None,
    text: str,
    url: str,
    uploads: Sequence[Any] = (),
    remove: Sequence[Document] = (),
    actor: Any,
    once_token: Any = None,
) -> OtherWorkRow:
    locked = _locked(row.matter)
    _spend(locked, once_token, "other-work-row")
    row = OtherWorkRow.objects.select_for_update(of=("self",)).get(pk=row.pk)
    before = {**_row_facts(row), "text": row.text, "url": row.url}
    cleaned, address = clean_row(text, url)
    accepted = read_uploads(uploads) if uploads else []
    with composer_operation():
        for document in remove:
            _take_file(row, document, actor)
        row.year = _year_of(locked, year)
        row.happened_on = happened_on
        row.text, row.url = cleaned, address
        _store_files(locked, row, accepted, actor)
        if not (cleaned or address or live_files(row).exists()):
            raise DomainError(EMPTY_ROW_REFUSAL)
        after = {**_row_facts(row), "text": cleaned, "url": address}
        if after != before:
            row.save(update_fields=["year", "happened_on", "text", "url", "updated_at"])
        if after != before or accepted or remove:
            record_change_event(
                event_type=ChangeEventType.OTHER_WORK_ROW_CHANGED,
                matter=locked,
                actor=actor,
                obj=row,
                summary=cleaned[:200],
                payload={
                    **_row_facts(row),
                    "changed": [name for name in after if after[name] != before[name]],
                    "files_added": len(accepted),
                    "files_removed": len(remove),
                },
            )
            _saved(locked)
    return row


def live_files(row: OtherWorkRow) -> Any:
    return row.files.filter(document__removed_at__isnull=True)


def _take_file(row: OtherWorkRow, document: Document, actor: Any) -> None:
    """A file off its row: «Kustuta» on a document is the Teema's own removal."""
    if not row.files.filter(document=document).exists():
        raise Document.DoesNotExist
    _remove_with_contents(document, actor)


def _remove_with_contents(document: Document, actor: Any) -> None:
    """The file, and the files reading it put on the page: a mail's annexes, a container's.

    Those stand on no row, so nothing could ever take them off afterwards. One that
    another message of the page also carried stays with that message.
    """
    remove_document(document=document, actor=actor)
    carried = EmailAttachmentLink.objects.filter(
        parent_version__document=document,
        attachment_version__document__matter=document.matter_id,
        attachment_version__document__removed_at__isnull=True,
        attachment_version__document__other_work_file__isnull=True,
    ).values("attachment_version__document")
    still_carried = EmailAttachmentLink.objects.filter(
        parent_version__document__removed_at__isnull=True
    ).values("attachment_version__document")
    for inner in Document.objects.filter(pk__in=carried).exclude(pk__in=still_carried):
        _remove_with_contents(inner, actor)


@transaction.atomic
def remove_row(*, row: OtherWorkRow, actor: Any, provenance: dict[str, Any] | None = None) -> None:
    """«Kustuta» on a row: the row and its files."""
    locked = _locked(row.matter)
    row = OtherWorkRow.objects.select_for_update(of=("self",)).get(pk=row.pk)
    with composer_operation():
        for link in live_files(row).select_related("document"):
            _remove_with_contents(link.document, actor)
        record_change_event(
            event_type=ChangeEventType.OTHER_WORK_ROW_REMOVED,
            matter=locked,
            actor=actor,
            obj=row,
            summary=row.text[:200],
            payload={**_row_facts(row), **(provenance or {})},
        )
        row.delete()
        _saved(locked)
