"""The same bytes are stored on one Teema once (owner 18.12.2026).

Every reply in a forwarded thread carries the earlier messages' attachments
again, and a sent opinion's signed container holds the `.docx` the opinion was
already filed with. Before this rule one Teema (2026_241) held the same opinion
twelve times, each its own «lisas dokumendi» row.
"""

from __future__ import annotations

import pytest

from app.documents.derivatives import EmailAttachmentLink
from app.documents.email_intake import register_email_attachments
from app.documents.extraction.base import ParsedAttachment
from app.documents.models import Document, DocumentVersion
from app.documents.services import remove_document
from tests import synthetic_corpus as corpus
from tests.factories import MatterFactory

PDF = "application/pdf"
EML = "message/rfc822"

pytestmark = pytest.mark.django_db


def _annex() -> ParsedAttachment:
    return ParsedAttachment(content=corpus.government_pdf(), filename="arvamus.pdf", mime_type=PDF)


def _message(capture_evidence, matter, name: str, **kwargs) -> DocumentVersion:
    return capture_evidence(matter, corpus.consultation_eml(), name, EML, **kwargs)


def _copies(matter) -> int:
    return DocumentVersion.objects.filter(
        document__matter=matter,
        document__removed_at__isnull=True,
        sha256=DocumentVersion.objects.filter(
            document__matter=matter, original_filename="arvamus.pdf"
        ).values("sha256")[:1],
    ).count()


def test_a_reply_carrying_an_attachment_the_teema_has_adds_no_second_copy(
    normal_matter, capture_evidence
) -> None:
    first = _message(capture_evidence, normal_matter, "kiri.eml")
    reply = _message(capture_evidence, normal_matter, "RE_kiri.eml")

    assert register_email_attachments(parent_version=first, attachments=(_annex(),)) == 1
    assert register_email_attachments(parent_version=reply, attachments=(_annex(),)) == 0

    assert _copies(normal_matter) == 1
    assert not EmailAttachmentLink.objects.filter(parent_version=reply).exists()


def test_two_identical_attachments_in_one_message_are_stored_once(
    normal_matter, capture_evidence
) -> None:
    message = _message(capture_evidence, normal_matter, "kiri.eml")

    created = register_email_attachments(parent_version=message, attachments=(_annex(), _annex()))

    assert created == 1
    assert _copies(normal_matter) == 1


def test_a_file_already_filed_by_another_route_is_not_stored_again(
    normal_matter, capture_evidence
) -> None:
    """The signed container's `.docx` that the opinion itself was filed with."""
    capture_evidence(normal_matter, corpus.government_pdf(), "arvamus.pdf", PDF)
    message = _message(capture_evidence, normal_matter, "kiri.eml")

    assert register_email_attachments(parent_version=message, attachments=(_annex(),)) == 0
    assert _copies(normal_matter) == 1


def test_another_teema_gets_its_own_copy(normal_matter, capture_evidence, specialist) -> None:
    other = MatterFactory(owner=specialist)
    register_email_attachments(
        parent_version=_message(capture_evidence, normal_matter, "kiri.eml"),
        attachments=(_annex(),),
    )

    created = register_email_attachments(
        parent_version=_message(capture_evidence, other, "kiri.eml"), attachments=(_annex(),)
    )

    assert created == 1


def test_a_removed_copy_does_not_count(normal_matter, capture_evidence, specialist) -> None:
    filed = capture_evidence(normal_matter, corpus.government_pdf(), "arvamus.pdf", PDF)
    remove_document(document=filed.document, actor=specialist)
    message = _message(capture_evidence, normal_matter, "kiri.eml")

    assert register_email_attachments(parent_version=message, attachments=(_annex(),)) == 1


def test_a_copy_kept_under_a_narrower_visibility_does_not_hide_the_attachment(
    normal_matter, capture_evidence
) -> None:
    capture_evidence(
        normal_matter,
        corpus.government_pdf(),
        "arvamus.pdf",
        PDF,
        visibility_override="RESTRICTED",
    )
    message = _message(capture_evidence, normal_matter, "kiri.eml")

    assert register_email_attachments(parent_version=message, attachments=(_annex(),)) == 1
    assert Document.objects.filter(matter=normal_matter, visibility_override="").count() == 2
