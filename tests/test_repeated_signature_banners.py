"""A 100–300 KB signature banner is not stored again (owner 18.12.2026).

On production every e-mail picture between 100 and 300 KB that the body draws
but two was the same banner arriving again — 117,946 bytes on five Teemad. Such
a picture is skipped when its exact bytes are already stored from another
message; one seen for the first time stays a Document, because a pasted
screenshot is drawn the same way.
"""

from __future__ import annotations

import pytest

from app.documents.derivatives import EmailAttachmentLink
from app.documents.email_intake import register_email_attachments
from app.documents.extraction.base import ParsedAttachment
from app.documents.signature_images import (
    MAX_REPEATED_SIGNATURE_IMAGE_BYTES,
    is_repeated_signature_image,
)
from app.documents.signature_scan import signature_images
from tests import synthetic_corpus as corpus
from tests.factories import MatterFactory

EML = "message/rfc822"

pytestmark = pytest.mark.django_db


def _banner(
    size: int = 150_000, name: str = "image001.jpg", fill: bytes = b"b"
) -> ParsedAttachment:
    return ParsedAttachment(
        content=b"\xff\xd8\xff" + fill * (size - 3), filename=name, mime_type="image/jpeg"
    )


def _receive(capture_evidence, matter, *parts: ParsedAttachment):
    message = capture_evidence(matter, corpus.consultation_eml(), "kiri.eml", EML)
    created = register_email_attachments(parent_version=message, attachments=parts)
    return message, created


def _stored(message) -> list[str]:
    return sorted(
        EmailAttachmentLink.objects.filter(parent_version=message).values_list(
            "declared_filename", flat=True
        )
    )


def test_a_banner_seen_before_on_another_teema_is_not_stored_again(normal_matter, capture_evidence):
    first, created_first = _receive(capture_evidence, normal_matter, _banner())
    other = MatterFactory(owner=normal_matter.owner)

    second, created_second = _receive(capture_evidence, other, _banner())

    assert (created_first, _stored(first)) == (1, ["image001.jpg"])
    assert (created_second, _stored(second)) == (0, [])


def test_a_picture_seen_for_the_first_time_is_kept(normal_matter, capture_evidence):
    message, created = _receive(capture_evidence, normal_matter, _banner(fill=b"s"))

    assert (created, _stored(message)) == (1, ["image001.jpg"])


def test_a_named_picture_or_a_bigger_one_is_kept_even_when_repeated(
    normal_matter, capture_evidence
):
    big = MAX_REPEATED_SIGNATURE_IMAGE_BYTES + 1
    _receive(capture_evidence, normal_matter, _banner(name="kaart.jpg"), _banner(big, fill=b"x"))
    other = MatterFactory(owner=normal_matter.owner)

    message, created = _receive(
        capture_evidence, other, _banner(name="kaart.jpg"), _banner(big, fill=b"x")
    )

    assert created == 2
    assert _stored(message) == ["image001.jpg", "kaart.jpg"]


def test_the_rule_reads_size_name_and_repetition():
    def rule(size: int, seen: bool, name: str = "image002.jpg") -> bool:
        return is_repeated_signature_image(
            filename=name, mime_type="image/jpeg", size=size, seen_before=seen
        )

    assert rule(117_946, True)
    assert not rule(117_946, False)
    assert not rule(50_000, True)  # `is_signature_image`'s, not this rule's
    assert not rule(MAX_REPEATED_SIGNATURE_IMAGE_BYTES + 1, True)
    assert not rule(117_946, True, name="foto.jpg")


def test_the_dry_run_lists_the_repeat_and_never_the_first_copy(normal_matter, capture_evidence):
    """`remove_signature_images` finds what came in before this rule — the later copy only."""
    from app.documents.enums import DocumentRole

    _receive(capture_evidence, normal_matter, _banner(fill=b"r"))
    other = MatterFactory(owner=normal_matter.owner)
    # Stored as before this rule: straight in, as an e-mail attachment.
    capture_evidence(
        other,
        _banner(fill=b"r").content,
        "image001.jpg",
        "image/jpeg",
        role=DocumentRole.EMAIL_ATTACHMENT,
    )

    found = [item.document.matter_id for item in signature_images()]

    assert found == [other.pk]


def test_a_hand_upload_or_a_removed_copy_is_not_a_banner_seen_before(
    normal_matter, specialist, capture_evidence
):
    """A forwarded screenshot stays on another Teema: a manual or removed copy is no repeat."""
    from app.documents.services import remove_document

    capture_evidence(normal_matter, _banner(fill=b"u").content, "image001.jpg", "image/jpeg")
    first, _ = _receive(capture_evidence, normal_matter, _banner(fill=b"d"))
    (link,) = EmailAttachmentLink.objects.filter(parent_version=first)
    remove_document(document=link.attachment_version.document, actor=specialist)
    other = MatterFactory(owner=normal_matter.owner)

    message, created = _receive(capture_evidence, other, _banner(fill=b"u"), _banner(fill=b"d"))

    assert created == 2
    assert len(_stored(message)) == 2


def test_intake_reads_the_body_like_the_scan_does(normal_matter, capture_evidence):
    """A picture under a name of its own counts only when the body draws it by `cid:`."""
    from email.message import EmailMessage

    from app.documents.email_intake import register_email_attachments as register

    def message_drawing(cid: str):
        mail = EmailMessage()
        mail["Subject"] = "Kiri"
        mail["From"] = "a@example.ee"
        mail["To"] = "b@example.ee"
        mail.set_content("tekst")
        mail.add_alternative(f'<p>tekst</p><img src="cid:{cid}">', subtype="html")
        return capture_evidence(normal_matter, bytes(mail), "kiri.eml", EML)

    picture = ParsedAttachment(
        content=b"\xff\xd8\xff" + b"c" * 150_000,
        filename="ettevotte-banner.jpg",
        mime_type="image/jpeg",
        content_id="<banner@koda>",
    )
    first = message_drawing("other@koda")
    assert register(parent_version=first, attachments=(picture,)) == 1
    second = message_drawing("banner@koda")

    assert register(parent_version=second, attachments=(picture,)) == 0


def test_the_removal_takes_exactly_what_the_scan_lists(normal_matter, specialist, capture_evidence):
    """`--apply` removes the repeat the dry run listed, never the first copy."""
    from app.core.errors import DomainError
    from app.documents.enums import DocumentRole
    from app.documents.services import remove_signature_image

    first_message, _ = _receive(capture_evidence, normal_matter, _banner(fill=b"z"))
    (first_link,) = EmailAttachmentLink.objects.filter(parent_version=first_message)
    other = MatterFactory(owner=normal_matter.owner)
    repeat = capture_evidence(
        other,
        _banner(fill=b"z").content,
        "image001.jpg",
        "image/jpeg",
        role=DocumentRole.EMAIL_ATTACHMENT,
    )

    (listed,) = list(signature_images())
    assert listed.document.pk == repeat.document.pk

    removed = remove_signature_image(document=repeat.document, actor=specialist)
    assert removed.is_removed
    with pytest.raises(DomainError, match="ei ole e-kirja allkirjapilt"):
        remove_signature_image(document=first_link.attachment_version.document, actor=specialist)
    assert list(signature_images()) == []
