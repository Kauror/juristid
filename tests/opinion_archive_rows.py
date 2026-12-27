"""Rows of the opinion archive, made directly in tests.

The load that made them is gone (docs/adr/0019, amendment 2026-12-27). The letters it
stored, the proposals and the opinions it filed are still read by the archive's pages, the
search, the export and the integrity checks. Every byte and name is invented.
"""

from __future__ import annotations

import datetime

from django.core.files.base import ContentFile
from django.utils import timezone

from app.documents.services import add_evidence_version, create_document, evidence_storage
from app.legacy_import.opinion_archive import (
    OpinionArchiveBatch,
    OpinionArchiveItem,
    OpinionMatchCandidate,
    OpinionSubmissionImport,
)
from app.legacy_import.opinion_binary import OpinionArchiveBinary, storage_key_for
from app.legacy_import.opinion_enums import (
    OpinionCandidateState,
    OpinionMatchClass,
    RecipientBasis,
    SentDateBasis,
)
from app.submissions.enums import SentAtPrecision, SubmissionStatus
from app.submissions.models import Submission
from tests.synthetic_opinions import SyntheticOpinion

ARCHIVE_SHA = "a" * 64


def archive_batch() -> OpinionArchiveBatch:
    return OpinionArchiveBatch.objects.create(
        archive_sha256=ARCHIVE_SHA, importer_version="test/0", started_at=timezone.now()
    )


def held_letter(letter: SyntheticOpinion, *, batch: OpinionArchiveBatch) -> OpinionArchiveItem:
    """One occurrence in the archive, with its bytes in the evidence store."""
    binary = OpinionArchiveBinary.objects.filter(sha256=letter.sha256).first()
    if binary is None:
        key = storage_key_for(letter.sha256)
        evidence_storage().save(key, ContentFile(letter.data))
        binary = OpinionArchiveBinary.objects.create(
            sha256=letter.sha256,
            size_bytes=len(letter.data),
            mime_type="application/pdf",
            storage_key=key,
            source_archive_sha256=ARCHIVE_SHA,
            materialized_at=timezone.now(),
        )
    filename = letter.name.rsplit("/", 1)[-1]
    date, recipient, title = filename.removesuffix(".pdf").split(" - ", 2)
    return OpinionArchiveItem.objects.create(
        batch=batch,
        archive_sha256=ARCHIVE_SHA,
        archive_relative_path=letter.name,
        original_filename=filename,
        sha256=letter.sha256,
        size_bytes=len(letter.data),
        detected_type="application/pdf",
        filename_date=datetime.date.fromisoformat(date),
        filename_recipient=recipient,
        filename_title=title,
        binary=binary,
    )


def filed_letter(
    letter: SyntheticOpinion, *, matter, recipient_raw: str, addressees=()
) -> OpinionSubmissionImport:
    """A letter the load filed: an applied proposal, the sent opinion and its provenance."""
    from app.submissions.services import set_recipients

    batch = archive_batch()
    item = held_letter(letter, batch=batch)
    candidate = OpinionMatchCandidate.objects.create(
        item=item,
        matter=matter,
        batch=batch,
        match_class=OpinionMatchClass.STRICT_MULTI_SIGNAL,
        state=OpinionCandidateState.APPLIED,
    )
    version = add_evidence_version(
        document=create_document(matter=matter, title=item.filename_title),
        content=letter.data,
        original_filename=item.original_filename,
        mime_type="application/pdf",
    )
    submission = Submission.objects.create(
        matter=matter,
        title=item.filename_title,
        status=SubmissionStatus.SENT,
        sent_at=timezone.make_aware(
            datetime.datetime.combine(item.filename_date, datetime.time(12))
        ),
        sent_at_precision=SentAtPrecision.DATE,
        final_version=version,
        notes=f"Taastatud arvamuste arhiivist. Saaja: „{recipient_raw}“.",
    )
    if addressees:
        set_recipients(submission=submission, addressees=list(addressees), audit=False)
    return OpinionSubmissionImport.objects.create(
        item=item,
        submission=submission,
        batch=batch,
        candidate=candidate,
        created_submission=True,
        match_class=candidate.match_class,
        sent_date_basis=SentDateBasis.EXCEL_OUT_DATE,
        recipient_basis=RecipientBasis.EXCEL_ADDRESSEE,
        recipient_raw=recipient_raw,
        document_version=version,
    )
