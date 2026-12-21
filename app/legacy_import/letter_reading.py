"""Reading the text of Postipoiss letters whose files nobody has read yet.

A letter's page shows its text in paragraphs when the same bytes were read as a
Teema document (`letter_paragraphs`). For about a fifth of the letters they never
were, and the page falls back to Postipoiss's own copy of the text, which lost
every line break when the package was built: one block of words.

This reads those files once, with the same parser stack and the same isolated
parser (`orchestrator.parse_source`, docs/adr/0230) that reads every Teema
document, and keeps the result as the archive text of the bytes
(`OpinionArchiveText`, paragraphs separated by a blank line). Local parsing only:
nothing leaves the host and no AI is involved. The owner decided it for the
Chamber's own outgoing letters on 20.12.2026 (docs/adr/0014, amendment).

Only Postipoiss letters' files, only those with no reading of the same bytes and
no archive text yet. Throttled: one file at a time with a pause between, so a
run never competes with the site for the disk. Every file is its own
transaction; a run stopped halfway keeps what it read and goes on from there.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from django.db.models import Exists, OuterRef, QuerySet

from app.legacy_import.letter_paragraphs import fragments_as_paragraphs
from app.legacy_import.opinion_binary import OpinionArchiveBinary, OpinionArchiveText
from app.legacy_import.opinion_enums import ArchiveTextState
from app.legacy_import.opinion_text import LETTER_READER_NAME, _record

READER_VERSION = "1"

#: Postipoiss stored a few signed containers without a type; the bytes say
#: what they are (`starts_like_signed_container`).
_UNTYPED = "application/octet-stream"
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


@dataclass
class ReadingReport:
    """Aggregates. Never a filename, never a line of a letter."""

    waiting: int = 0
    considered: int = 0
    read: int = 0
    no_text: int = 0
    not_applicable: int = 0
    failed: int = 0
    findings: list[str] = field(default_factory=list)

    def as_text(self) -> str:
        rows = [
            ("lugemata faile", self.waiting),
            ("vaadatud", self.considered),
            ("tekst loetud", self.read),
            ("teksti ei ole", self.no_text),
            ("vorming ei ole loetav", self.not_applicable),
            ("ebaõnnestus", self.failed),
        ]
        lines = [f"  {label:<32} {value:>12}" for label, value in rows]
        lines.extend(f"  leid: {finding}" for finding in self.findings)
        return "\n".join(lines)


def letters_to_read() -> QuerySet[OpinionArchiveBinary]:
    """Postipoiss letter files with neither a document reading nor archive text."""
    from app.documents.derivatives import DocumentDerivative
    from app.documents.enums import DerivativeKind, DerivativeStatus
    from app.legacy_import.postipoiss_models import PostipoissLetterFile

    read_as_document = DocumentDerivative.objects.filter(
        version__sha256=OuterRef("sha256"),
        status=DerivativeStatus.ACTIVE,
        kind__in=[DerivativeKind.EXTRACTED_TEXT, DerivativeKind.OCR_TEXT],
    )
    return (
        OpinionArchiveBinary.objects.filter(
            Exists(PostipoissLetterFile.objects.filter(binary=OuterRef("pk")))
        )
        .exclude(Exists(read_as_document))
        .exclude(Exists(OpinionArchiveText.objects.filter(binary=OuterRef("pk"))))
        .order_by("pk")
    )


def read_letters(
    *,
    write: bool,
    limit: int | None = None,
    pause_seconds: float = 1.0,
    pause: Callable[[float], None] = time.sleep,
) -> ReadingReport:
    """Read up to ``limit`` waiting files; with ``write`` False, only count them.

    `ParserUnavailable` is not caught: a parser that cannot be reached is not a
    verdict on any file, and the run stops with everything before it kept.
    """
    from app.documents.services import evidence_storage

    report = ReadingReport()
    waiting = letters_to_read()
    report.waiting = waiting.count()
    if not write:
        return report
    storage = evidence_storage()
    for index, binary in enumerate(waiting[:limit] if limit else waiting):
        if index:
            pause(pause_seconds)
        report.considered += 1
        _read_one(binary, storage, report)
    return report


def _read_one(binary: OpinionArchiveBinary, storage: Any, report: ReadingReport) -> None:
    from app.documents.enums import ExtractionState
    from app.documents.extraction.isolation import BATCH
    from app.documents.extraction.orchestrator import parse_source
    from app.documents.uploads import SIGNED_CONTAINER_MIME_TYPE, starts_like_signed_container

    try:
        with storage.open(binary.storage_key, "rb") as handle:
            content = handle.read()
    except FileNotFoundError:
        report.failed += 1
        report.findings.append(f"fail puudub hoidlast: {binary.pk}")
        _record(
            binary,
            state=ArchiveTextState.FAILED,
            note="Faili ei ole hoidlas.",
            parser=LETTER_READER_NAME,
            parser_version=READER_VERSION,
        )
        return
    mime_type = binary.mime_type
    if mime_type == _UNTYPED:
        if starts_like_signed_container(content):
            mime_type = SIGNED_CONTAINER_MIME_TYPE
        else:
            mime_type = _sniffed_type(content) or mime_type
    outcome = parse_source(
        filename=_filename(binary),
        mime_type=mime_type,
        load=lambda: content,
        reference=f"archive-binary:{binary.pk}",
        budget=BATCH,
    )
    if outcome.state == ExtractionState.NOT_APPLICABLE:
        # Nothing written: no parser claims the format, which is not a fact
        # about this file worth a row.
        report.not_applicable += 1
        return
    if outcome.failed or outcome.result is None:
        report.failed += 1
        _record(
            binary,
            state=ArchiveTextState.FAILED,
            note=f"Lugemine ebaõnnestus ({outcome.error_code or 'tundmatu'}).",
            parser=LETTER_READER_NAME,
            parser_version=READER_VERSION,
        )
        return
    paragraphs, pages = _paragraphs(outcome.result)
    if not paragraphs:
        paragraphs, pages = _attachment_paragraphs(outcome.result, parse_source)
    if not paragraphs:
        report.no_text += 1
        _record(
            binary,
            state=ArchiveTextState.NO_TEXT_LAYER,
            parser=LETTER_READER_NAME,
            parser_version=READER_VERSION,
        )
        return
    report.read += 1
    _record(
        binary,
        state=ArchiveTextState.DONE,
        body="\n\n".join(paragraphs),
        page_count=pages,
        parser=LETTER_READER_NAME,
        parser_version=READER_VERSION,
    )


def _sniffed_type(content: bytes) -> str | None:
    """What an untyped file is, told by its bytes; ``None`` when they don't say.

    Postipoiss also saved ordinary PDFs and Word files with no extension
    (owner, 21.12.2026: «If they're real opinions, we have to fix that»). Only
    formats the leading bytes settle: a PDF, an OOXML Word file (a ZIP whose
    entries include ``word/document.xml``) and a legacy OLE Word file.
    """
    import io
    import zipfile

    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                if "word/document.xml" in archive.namelist():
                    return _DOCX
        except zipfile.BadZipFile:
            return None
        return None
    if content.startswith(_OLE):
        return "application/msword"
    return None


def _paragraphs(result: Any) -> tuple[list[str], int | None]:
    """The first text derivative's paragraphs, extracted text before OCR."""
    from app.documents.enums import DerivativeKind, LocatorKind

    for kind in (DerivativeKind.EXTRACTED_TEXT, DerivativeKind.OCR_TEXT):
        for derivative in result.derivatives:
            if derivative.kind != kind:
                continue
            fragments = [(f.text, f.locator_kind) for f in derivative.fragments]
            paragraphs = fragments_as_paragraphs(fragments)
            if paragraphs:
                pages = sum(1 for _, locator in fragments if locator == LocatorKind.PAGE)
                return paragraphs, pages or None
    return [], None


def _attachment_paragraphs(result: Any, parse_source: Any) -> tuple[list[str], int | None]:
    """A signed container's letter: the first attached file that has text.

    One level only; an attachment's own attachments are not opened.
    """
    from app.documents.extraction.isolation import BATCH

    for attachment in result.attachments:
        if attachment.inline:
            continue
        outcome = parse_source(
            filename=attachment.filename,
            mime_type=attachment.mime_type,
            load=lambda attachment=attachment: attachment.content,
            reference="archive-attachment",
            budget=BATCH,
        )
        if outcome.result is not None and not outcome.failed:
            paragraphs, pages = _paragraphs(outcome.result)
            if paragraphs:
                return paragraphs, pages
    return [], None


def _filename(binary: OpinionArchiveBinary) -> str:
    from app.legacy_import.postipoiss_models import PostipoissLetterFile

    name = (
        PostipoissLetterFile.objects.filter(binary=binary)
        .order_by("pk")
        .values_list("filename", flat=True)
        .first()
    )
    return name or "letter"
