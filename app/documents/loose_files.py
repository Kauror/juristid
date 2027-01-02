"""Files that belong to no Teema: kept, found, and tied to one later (docs/adr/0289).

Every act on a `LooseFile` is here: an import stores one (`store`), a search
finds it (`search`), the nightly reader reads it (`read_waiting`), a person ties
it to a Teema or takes that back (`tie_files`, `untie_file`), and an import is
undone (`forget`).

Tying makes an ordinary `Document` through the services every other file goes
through, so from then on the Teema's page, search, the virus check and the
export treat it as any other file. Its bytes are copied rather than shared: two
rows never address one stored object, and deleting a Teema for good must not
take the original with it.
"""

from __future__ import annotations

import datetime as dt
import logging
import posixpath
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from django.contrib.postgres.search import SearchQuery
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from app.core.errors import DomainError
from app.core.ids import uuid7
from app.documents.enums import DocumentRole, ExtractionState
from app.documents.loose_models import LooseFile
from app.documents.upload_body import StoredBody, UploadBody, store_body

logger = logging.getLogger(__name__)

#: A namespace of its own in the evidence store, beside `opinion-archive`.
PREFIX = "failid-teemata"

#: How much of one file is kept and searched. A `tsvector` holds 1 MB, and a
#: table of numbers, where every word is new, comes near it at twice this.
MAX_TEXT = 250_000

_EMAIL_TYPES = frozenset({"application/vnd.ms-outlook", "message/rfc822"})
_BETWEEN_WORDS = re.compile(r"[\W_]+")


def search_words(filename: str, folder: str) -> str:
    """«KMS_eelnõu-2019.docx» as the words a person sees in it, and as it is written."""
    stem = posixpath.splitext(filename)[0]
    return " ".join([filename, *_BETWEEN_WORDS.sub(" ", f"{stem} {folder}").split()])


# ---------------------------------------------------------------------------
# Storing and forgetting
# ---------------------------------------------------------------------------


@transaction.atomic
def store(
    *,
    body: UploadBody,
    filename: str,
    mime_type: str,
    folder: str,
    batch: str,
    document_date: dt.date | None = None,
) -> LooseFile:
    """Keep one file with no Teema. The caller has decided it may come in."""
    from app.documents.services import evidence_storage

    pk = uuid7()
    storage = evidence_storage()
    key, sha256 = store_body(storage, posixpath.join(PREFIX, pk.hex[-2:], str(pk)), body)
    try:
        return LooseFile.objects.create(
            id=pk,
            sha256=sha256,
            size_bytes=body.size,
            mime_type=mime_type,
            storage_key=key,
            original_filename=filename,
            document_date=document_date,
            source_folder=folder,
            batch=batch,
            search_words=search_words(filename, folder),
        )
    except BaseException:
        storage.delete(key)
        raise


@transaction.atomic
def forget(files: Iterable[LooseFile]) -> int:
    """Take files out for good, bytes too: an import undone. Never one on a Teema."""
    from app.documents.services import evidence_storage

    wanted = [file.pk for file in files]
    locked = list(LooseFile.objects.without_teema().filter(pk__in=wanted))
    # A row tied between the look and now is not in `locked`, and stays.
    keys = [file.storage_key for file in locked]
    LooseFile.objects.filter(pk__in=[file.pk for file in locked]).delete()
    storage = evidence_storage()
    for key in keys:
        transaction.on_commit(partial(storage.delete, key))
    return len(keys)


# ---------------------------------------------------------------------------
# Finding
# ---------------------------------------------------------------------------


def search(rows: QuerySet[LooseFile], term: str) -> QuerySet[LooseFile]:
    """The files whose name, folder or text holds the words; part of a name is enough."""
    from app.search.services import clean_query, straight_quotes

    term = clean_query(term)
    if not term:
        return rows.none()
    words = straight_quotes(term)
    return rows.filter(
        Q(search_estonian=SearchQuery(words, config="estonian", search_type="websearch"))
        | Q(search_simple=SearchQuery(words, config="simple", search_type="websearch"))
        | Q(original_filename__icontains=term)
        | Q(source_folder__icontains=term)
    )


# ---------------------------------------------------------------------------
# Tying to a Teema, and back
# ---------------------------------------------------------------------------


@dataclass
class Tied:
    """What one «Seo teemaga» did."""

    added: int = 0
    #: The Teema already had the same file: the row points at that one.
    already_there: int = 0
    #: Somebody else tied it meanwhile.
    taken: int = 0
    documents: list[Any] = field(default_factory=list)

    @property
    def done(self) -> int:
        return self.added + self.already_there


@transaction.atomic
def tie_files(*, files: Sequence[LooseFile], matter: Any, actor: Any) -> Tied:
    """Make each file a document of ``matter``, open or closed.

    Closed too, and on purpose: these are old papers and most of their Teemad
    are finished. It is the archive letter's case (`opinion_links.link_matter`),
    not a new upload, so it takes the integrity lock and not the open-Teema one.
    """
    from app.matters.locks import lock_matter_for_evidence_integrity

    locked_matter = lock_matter_for_evidence_integrity(matter.pk)
    result = Tied()
    # `of=self`: the join to `document` is an outer one, which cannot be locked.
    rows = (
        LooseFile.objects.select_for_update(of=("self",), no_key=True)
        .select_related("document")
        .filter(pk__in=[file.pk for file in files])
        .order_by("pk")
    )
    for file in rows:
        if file.is_on_a_teema:
            result.taken += 1
            continue
        document = _same_file_on(locked_matter, file)
        if document is None:
            document = _as_document(file, locked_matter, actor)
            result.added += 1
        else:
            result.already_there += 1
        file.document = document
        file.tied_by = actor
        file.tied_at = timezone.now()
        file.save(update_fields=["document", "tied_by", "tied_at", "updated_at"])
        result.documents.append(document)
    return result


def _same_file_on(matter: Any, file: LooseFile) -> Any:
    from app.documents.models import Document

    return (
        Document.objects.live()
        .filter(matter=matter, current_version__sha256=file.sha256)
        .order_by("created_at")
        .first()
    )


def _as_document(file: LooseFile, matter: Any, actor: Any) -> Any:
    from app.documents.services import add_evidence_version, create_document, evidence_storage

    document = create_document(
        matter=matter,
        title=file.original_filename,
        role=(
            DocumentRole.ORIGINAL_EMAIL
            if file.mime_type in _EMAIL_TYPES
            else DocumentRole.LEGACY_MATERIAL
        ),
        created_by=actor,
        provenance_note=file.source_folder,
    )
    add_evidence_version(
        document=document,
        content=StoredBody(
            evidence_storage(), file.storage_key, file.size_bytes, label=file.original_filename
        ),
        original_filename=file.original_filename,
        mime_type=file.mime_type,
        uploaded_by=actor,
        expected_sha256=file.sha256,
        acquired_at=_acquired_at(file),
        source_path=file.source_folder,
        source_identifier=f"{PREFIX}:{file.pk}",
    )
    return document


def _acquired_at(file: LooseFile) -> dt.datetime:
    """The file's own day where it is known, else the day it came into Juristid."""
    if file.document_date is None:
        return file.created_at
    return timezone.make_aware(dt.datetime.combine(file.document_date, dt.time()))


NOT_ON_A_TEEMA = "Fail ei ole ühegi teemaga seotud."
NOT_PUT_THERE_FROM_HERE = (
    "See fail oli teemal juba enne. Kui see on vale, kustuta see teema dokumentide alt."
)


@transaction.atomic
def untie_file(*, file: LooseFile, actor: Any) -> None:
    """Take a wrongly tied file off its Teema and back to the list.

    The one way a person takes a file off a closed Teema (docs/adr/0076 has none
    otherwise), and only for the document this list itself made there. The
    refusals are the ordinary ones: an opinion stands on it, or a legal hold.
    """
    from app.documents.services import remove_misfiled_document

    current = LooseFile.objects.select_related("document").get(pk=file.pk)
    document = current.document
    if document is None or not current.is_on_a_teema:
        raise DomainError(NOT_ON_A_TEEMA)
    made_here = document.versions.filter(source_identifier=f"{PREFIX}:{file.pk}").exists()
    if not made_here:
        raise DomainError(NOT_PUT_THERE_FROM_HERE)
    remove_misfiled_document(
        document=document, reason="Seos eemaldatud: failid teemata", actor=actor
    )


# ---------------------------------------------------------------------------
# Reading the text
# ---------------------------------------------------------------------------


def waiting_to_be_read() -> QuerySet[LooseFile]:
    """Files nobody has read, the smallest first. One on a Teema is read as its document."""
    return (
        LooseFile.objects.without_teema()
        .filter(extraction_state=ExtractionState.PENDING)
        .order_by("size_bytes", "pk")
    )


class StoreUnavailable(RuntimeError):
    """The evidence store answers for no file at all, which says nothing about this one."""


def read_file(file: LooseFile, *, wall_seconds: float | None = None) -> str:
    """Read one file's text with the documents' own parsers; returns its new state.

    The file never keeps waiting after this, whatever went wrong with it: both
    reading loops take the first waiting file, and one that failed every night
    would hold back all behind it. Two failures are the caller's, because they
    say nothing about the file: `ParserUnavailable` and `StoreUnavailable`.
    """
    from app.documents.extraction.isolation import ParserUnavailable
    from app.documents.extraction.orchestrator import store_is_down

    try:
        return _read(file, wall_seconds)
    except (ParserUnavailable, StoreUnavailable):
        raise
    except Exception as error:
        if isinstance(error, OSError) and store_is_down(file.pk):
            raise StoreUnavailable from error
        # By type only: a message may quote the file.
        logger.error("loose file %s could not be read (%s)", file.pk, type(error).__name__)
        return _read_as(file, ExtractionState.FAILED, "Faili ei õnnestunud lugeda.")


def _read(file: LooseFile, wall_seconds: float | None) -> str:
    from app.documents.extraction.base import storable_text
    from app.documents.extraction.orchestrator import (
        EVIDENCE_MISSING,
        parse_source,
        store_is_down,
    )
    from app.documents.services import evidence_storage

    def load() -> bytes:
        with evidence_storage().open(file.storage_key, "rb") as handle:
            return bytes(handle.read())

    outcome = parse_source(
        filename=file.original_filename,
        mime_type=file.mime_type,
        load=load,
        reference=f"loose-file:{file.pk}",
        wall_seconds=wall_seconds,
    )
    if outcome.error_code == EVIDENCE_MISSING and store_is_down(file.pk):
        raise StoreUnavailable
    body = ""
    if outcome.result is not None and not outcome.failed:
        parts = [_text_of(outcome.result), *_inside(outcome.result)]
        body = storable_text("\n\n".join(part for part in parts if part))[:MAX_TEXT]
    return _read_as(file, outcome.state, outcome.note, body)


@transaction.atomic
def _read_as(file: LooseFile, state: str, note: str, body: str = "") -> str:
    LooseFile.objects.filter(pk=file.pk).update(
        extraction_state=state,
        extraction_note=note[:300],
        body=body,
        updated_at=timezone.now(),
    )
    return str(state)


def _text_of(result: Any) -> str:
    """One parse's words as paragraphs, the document's own text before OCR's."""
    from app.documents.enums import DerivativeKind
    from app.legacy_import.letter_paragraphs import fragments_as_paragraphs

    for kind in (DerivativeKind.EXTRACTED_TEXT, DerivativeKind.OCR_TEXT):
        for derivative in result.derivatives:
            if derivative.kind == kind:
                paragraphs = fragments_as_paragraphs(
                    [(fragment.text, fragment.locator_kind) for fragment in derivative.fragments]
                )
                if paragraphs:
                    return "\n\n".join(paragraphs)
    return ""


def _content(attached: Any) -> bytes:
    return bytes(attached.content)


def _inside(result: Any) -> list[str]:
    """The files an e-mail or a signed container holds, each under its name. One level."""
    from app.documents.extraction.orchestrator import parse_source
    from app.documents.file_door import type_from_bytes
    from app.documents.upload_body import BytesBody
    from app.documents.uploads import EXTENSION_MIME_TYPES

    texts = []
    for attached in result.attachments:
        if attached.inline:
            continue
        suffix = posixpath.splitext(attached.filename.lower())[1]
        mime_type = EXTENSION_MIME_TYPES.get(suffix) or type_from_bytes(BytesBody(attached.content))
        outcome = parse_source(
            filename=attached.filename,
            mime_type=mime_type or attached.mime_type,
            load=partial(_content, attached),
            reference="loose-file-attachment",
        )
        text = _text_of(outcome.result) if outcome.result and not outcome.failed else ""
        texts.append(f"{attached.filename}\n\n{text}" if text else attached.filename)
    return texts
