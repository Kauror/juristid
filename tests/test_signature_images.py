"""E-mail signature pictures (KO 9.12.2026): never Documents again, and the stored ones removed.

Held here: the rule (`is_signature_image`) — small, and drawn by the body or
Outlook-named; never a non-image, never a big image; the `.msg` parser marks such
a picture inline while a real annex with a Content-ID stays an attachment
(AUD-047); `remove_signature_image` removes on open and closed Teemad alike and
refuses any other file; the command lists, refuses a stale digest, and applies.
"""

from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from app.core.errors import DomainError
from app.documents.derivatives import EmailAttachmentLink
from app.documents.enums import DocumentRole
from app.documents.extraction import email_msg
from app.documents.services import add_evidence_version, create_document, remove_signature_image
from app.documents.signature_images import MAX_SIGNATURE_IMAGE_BYTES, is_signature_image
from tests import factories

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 200


@pytest.mark.parametrize(
    ("filename", "mime_type", "size", "content_id", "html", "expected"),
    [
        ("image001.png", "image/png", 2_000, "", "", True),
        ("~WRD0000.jpg", "image/jpeg", 823, "", "", True),
        ("logo.png", "image/png", 3_000, "logo@x", '<img src="cid:logo@x">', True),
        ("logo.png", "image/png", 3_000, "<logo@x>", '<IMG SRC="CID:LOGO@X">', True),
        ("logo.png", "image/png", 3_000, "logo@x", "<p>no picture</p>", False),
        ("foto.jpg", "image/jpeg", 40_000, "", "", False),
        ("image003.png", "image/png", MAX_SIGNATURE_IMAGE_BYTES + 1, "", "", False),
        ("ekraan.png", "image/png", 500_000, "s@x", '<img src="cid:s@x">', False),
        ("lisa.pdf", "application/pdf", 2_000, "l@x", '<img src="cid:l@x">', False),
        ("image001.pdf", "application/pdf", 2_000, "", "", False),
        ("image002.png", "application/octet-stream", 1_000, "", "", True),
    ],
)
def test_the_rule(filename, mime_type, size, content_id, html, expected) -> None:
    assert (
        is_signature_image(
            filename=filename, mime_type=mime_type, size=size, content_id=content_id, html=html
        )
        is expected
    )


def test_the_msg_parser_leaves_out_the_pictures_its_body_draws() -> None:
    """Audit A-07 narrowed this: only an Outlook-named picture the body draws, a hidden one,
    or Word's spacer is left out; a drawn picture with a name somebody gave it, or an
    Outlook name the body never draws, stays a Document (tests/test_email_resource_policy.py)."""
    message = SimpleNamespace(
        attachments=[
            SimpleNamespace(data=b"%PDF-1.4 lisa", longFilename="lisa-1.pdf", cid="lisa@x"),
            SimpleNamespace(data=PNG, longFilename="image001.png", cid="logo@x", hidden=False),
            SimpleNamespace(data=PNG, longFilename="logo.png", cid="nimi@x", hidden=False),
            SimpleNamespace(data=PNG, longFilename="image007.png", cid="", hidden=False),
            SimpleNamespace(data=PNG, longFilename="~WRD0000.jpg", cid="", hidden=False),
            SimpleNamespace(data=PNG, longFilename="kaart.png", cid="kaart@x", hidden=False),
        ]
    )

    found, _notes = email_msg._attachments(
        message, html='<p>Tere</p><img src="cid:logo@x"><img src="cid:nimi@x"><p>Lisa 1</p>'
    )

    assert [(part.filename, part.inline) for part in found] == [
        ("lisa-1.pdf", False),
        ("image001.png", True),
        ("logo.png", False),
        ("image007.png", False),
        ("~WRD0000.jpg", True),
        ("kaart.png", False),
    ]


def _email_image(matter, filename, *, content=PNG, mime_type="image/png"):
    message = create_document(
        matter=matter, title="kiri.msg", role=DocumentRole.OTHER, created_by=None
    )
    parent = add_evidence_version(
        document=message,
        content=b"not really an outlook message",
        original_filename="kiri.msg",
        mime_type="application/vnd.ms-outlook",
        uploaded_by=None,
        acquired_at=timezone.now(),
    )
    document = create_document(
        matter=matter, title=filename, role=DocumentRole.EMAIL_ATTACHMENT, created_by=None
    )
    version = add_evidence_version(
        document=document,
        content=content,
        original_filename=filename,
        mime_type=mime_type,
        uploaded_by=None,
        acquired_at=timezone.now(),
        source_identifier=str(parent.pk),
    )
    EmailAttachmentLink.objects.create(
        parent_version=parent, attachment_version=version, ordinal=1, declared_filename=filename
    )
    return document


@pytest.mark.django_db
def test_a_signature_picture_is_removed_on_an_open_and_a_closed_teema(
    evidence_root, specialist
) -> None:
    open_matter = factories.MatterFactory(owner=specialist)
    closed_matter = factories.MatterFactory(owner=specialist)
    on_open = _email_image(open_matter, "image001.png")
    on_closed = _email_image(closed_matter, "~WRD0000.jpg", mime_type="image/jpeg")
    type(closed_matter).objects.filter(pk=closed_matter.pk).update(
        is_open=False, record_mode="ARCHIVE"
    )

    for document in (on_open, on_closed):
        removed = remove_signature_image(document=document, actor=specialist)
        assert removed.is_removed and removed.removed_by == specialist
        assert removed.versions.count() == 1  # nothing destroyed

    again = remove_signature_image(document=on_open, actor=specialist)
    assert again.is_removed


@pytest.mark.django_db
def test_any_other_file_is_refused(evidence_root, specialist) -> None:
    matter = factories.MatterFactory(owner=specialist)
    photo = _email_image(matter, "foto-kohtumisest.jpg", mime_type="image/jpeg")
    annex = _email_image(matter, "image001.pdf", content=b"%PDF-1.4", mime_type="application/pdf")

    for document in (photo, annex):
        with pytest.raises(DomainError, match="ei ole e-kirja allkirjapilt"):
            remove_signature_image(document=document, actor=specialist)
        document.refresh_from_db()
        assert not document.is_removed


@pytest.mark.django_db
def test_the_command_lists_refuses_a_stale_digest_and_applies(evidence_root, specialist) -> None:
    matter = factories.MatterFactory(owner=specialist)
    logo = _email_image(matter, "image001.png")
    photo = _email_image(matter, "foto.jpg", mime_type="image/jpeg")

    out = io.StringIO()
    call_command("remove_signature_images", "--show-rows", stdout=out)
    text = out.getvalue()
    assert "allkirjapilte                1" in text and "PROOVIJOOKS" in text
    assert str(logo.pk) in text and str(photo.pk) not in text
    digest = next(line.split()[-1] for line in text.splitlines() if "sha256" in line)

    with pytest.raises(CommandError):
        call_command(
            "remove_signature_images",
            "--apply",
            "--actor",
            specialist.get_username(),
            "--expect-sha256",
            "0" * 64,
            stdout=io.StringIO(),
        )
    logo.refresh_from_db()
    assert not logo.is_removed

    call_command(
        "remove_signature_images",
        "--apply",
        "--actor",
        specialist.get_username(),
        "--expect-sha256",
        digest,
        stdout=io.StringIO(),
    )
    logo.refresh_from_db()
    photo.refresh_from_db()
    assert logo.is_removed and not photo.is_removed
