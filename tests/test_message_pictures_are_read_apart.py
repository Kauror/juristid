"""Which pictures a stored message draws is asked of the file reader, not worked out here."""

from __future__ import annotations

import io
from email.message import EmailMessage

import pytest
from django.core.management import call_command

from app.documents.derivatives import EmailAttachmentLink
from app.documents.enums import ExtractionState
from app.documents.extraction import isolation
from app.documents.extraction.base import DerivativePayload, Fragment, ParseResult, SourceFile
from app.documents.extraction.email_pictures import BODY_PICTURES_MIME_TYPE, BodyPicturesParser
from app.documents.extraction.orchestrator import (
    PARSER_UNAVAILABLE,
    claim_version,
    extract_document_version,
)
from app.documents.models import Document
from app.documents.services import remove_signature_image
from app.documents.signature_scan import parent_html
from tests.test_left_out_attachments import EML, stored
from tests.test_signature_images import _email_image

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 200


def message(*, drawn: bool = True) -> bytes:
    """A message with a small picture attached, which its body draws or does not."""
    mail = EmailMessage()
    mail["Subject"] = "Eelnõu"
    mail["From"] = "ministeerium@example.ee"
    mail.set_content("Tere!")
    mail.add_alternative(f"<p>Tere!</p>{'<img src="CID:Logo@x">' if drawn else ''}", subtype="html")
    mail.add_attachment(PNG, maintype="image", subtype="png", filename="logo.png", cid="<logo@x>")
    return mail.as_bytes()


def test_the_reader_names_what_the_body_draws() -> None:
    result = BodyPicturesParser().parse(
        SourceFile(content=message(), filename="", mime_type=BODY_PICTURES_MIME_TYPE)
    )

    assert [f.text for payload in result.derivatives for f in payload.fragments] == ["CID:Logo@x"]


@pytest.mark.django_db
@pytest.mark.parametrize(("drawn", "kept"), [(True, []), (False, ["logo.png"])])
def test_a_drawn_picture_is_still_left_out(drawn, kept, normal_matter, capture_evidence) -> None:
    version = capture_evidence(normal_matter, message(drawn=drawn), "kiri.eml", EML)

    assert extract_document_version(version).state == ExtractionState.DONE

    assert list(stored(version)) == kept


@pytest.mark.django_db
def test_the_answer_comes_from_the_reader(normal_matter, capture_evidence, monkeypatch) -> None:
    version = capture_evidence(normal_matter, message(), "kiri.eml", EML)
    asked = []

    def reader(parser, source, **kwargs):
        asked.append(source.mime_type)
        return ParseResult(derivatives=(DerivativePayload(fragments=(Fragment(text="cid:a"),)),))

    monkeypatch.setattr(isolation, "parse_isolated", reader)

    assert parent_html(version) == "cid:a"
    assert asked == [BODY_PICTURES_MIME_TYPE]


@pytest.mark.django_db
def test_no_answer_puts_the_message_back_in_the_queue(
    normal_matter, capture_evidence, monkeypatch
) -> None:
    version = capture_evidence(normal_matter, message(), "kiri.eml", EML)

    def reader(parser, source, **kwargs):
        raise isolation.ParserUnavailable("no reader")

    monkeypatch.setattr(isolation, "parse_isolated", reader)

    report = extract_document_version(claim_version(version.pk))

    assert report.state == PARSER_UNAVAILABLE
    version.refresh_from_db()
    assert version.extraction_state == ExtractionState.PENDING
    assert Document.objects.filter(matter=normal_matter).count() == 1


@pytest.mark.django_db
def test_removing_stored_pictures_changes_nothing_without_an_answer(
    normal_matter, specialist, monkeypatch
) -> None:
    """The list is made again before a removal, and both need the reader's answer."""
    logo = _email_image(normal_matter, "logo.png")
    EmailAttachmentLink.objects.update(content_id="logo@x")

    def reader(parser, source, **kwargs):
        raise isolation.ParserUnavailable("no reader")

    monkeypatch.setattr(isolation, "parse_isolated", reader)

    with pytest.raises(isolation.ParserUnavailable):
        call_command("remove_signature_images", stdout=io.StringIO())
    with pytest.raises(isolation.ParserUnavailable):
        remove_signature_image(document=logo, actor=specialist)
    logo.refresh_from_db()
    assert not logo.is_removed
