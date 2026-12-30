"""Email attachments become evidence, and never lose where they came from.

The question this file exists to keep answerable is one sentence long: *which
exact original email did this PDF arrive in?* Free text in a provenance note
answers it for about a year, until the parser that wrote it has been replaced
and nobody trusts the wording. A row answers it forever
(Stage-2B brief 25, 102).
"""

from __future__ import annotations

import pytest

from app.documents.derivatives import AttachmentDisposition, EmailAttachmentLink
from app.documents.email_intake import attachments_of, parent_email_of
from app.documents.enums import (
    DerivativeKind,
    DerivativeStatus,
    DocumentRole,
    ExtractionState,
)
from app.documents.models import DocumentDerivative, DocumentVersion
from tests import synthetic_corpus as corpus

pytestmark = pytest.mark.django_db

EML = "message/rfc822"
MSG = "application/vnd.ms-outlook"


@pytest.fixture
def email_version(normal_matter, capture_evidence, specialist):
    return capture_evidence(
        normal_matter,
        corpus.consultation_eml(),
        "kooskolastus.eml",
        EML,
        uploaded_by=specialist,
    )


def test_the_original_message_stays_exactly_as_it_arrived(email_version, extract) -> None:
    before = (email_version.sha256, email_version.size_bytes)
    extract(email_version)

    email_version.refresh_from_db()
    assert (email_version.sha256, email_version.size_bytes) == before
    assert email_version.mime_type == EML


def test_each_attachment_becomes_its_own_document(email_version, extract, normal_matter) -> None:
    extract(email_version)

    attachments = normal_matter.documents.filter(role=DocumentRole.EMAIL_ATTACHMENT)
    assert sorted(attachments.values_list("current_version__original_filename", flat=True)) == [
        "lisa-1.pdf",
        "markmed.txt",
    ]


def test_each_attachment_keeps_its_own_bytes_and_checksum(
    email_version, extract, normal_matter
) -> None:
    """Concatenating or zipping them would destroy exactly the per-file
    provenance that makes them evidence."""
    extract(email_version)

    versions = DocumentVersion.objects.filter(
        document__role=DocumentRole.EMAIL_ATTACHMENT, document__matter=normal_matter
    )
    checksums = {version.sha256 for version in versions}
    assert len(checksums) == versions.count() == 2
    assert email_version.sha256 not in checksums


def test_the_link_row_answers_which_message_an_attachment_came_from(
    email_version, extract, specialist
) -> None:
    extract(email_version)

    links = list(attachments_of(email_version, viewer=specialist))
    assert [link.declared_filename for link in links] == ["lisa-1.pdf", "markmed.txt"]
    assert all(link.parent_version_id == email_version.pk for link in links)
    assert all(link.disposition == AttachmentDisposition.ATTACHMENT for link in links)

    attachment = links[0].attachment_version
    assert parent_email_of(attachment, viewer=specialist).parent_version_id == email_version.pk


def test_an_attachment_ordinal_is_its_position_in_the_message(
    email_version, extract, specialist
) -> None:
    extract(email_version)
    assert [link.ordinal for link in attachments_of(email_version, viewer=specialist)] == [1, 2]


def test_an_inline_resource_does_not_become_a_document(
    email_version, extract, normal_matter
) -> None:
    """Nine signature logos per forwarded thread would bury the two annexes
    that matter."""
    extract(email_version)

    filenames = set(
        normal_matter.documents.values_list("current_version__original_filename", flat=True)
    )
    assert "allkiri-logo.png" not in filenames

    metadata = DocumentDerivative.objects.get(
        version=email_version, kind=DerivativeKind.EMAIL_METADATA, status=DerivativeStatus.ACTIVE
    ).metadata
    assert metadata["attachment_count"] == 2
    assert metadata["inline_resource_count"] == 1


def test_an_attachment_is_never_assumed_to_be_an_official_document(
    email_version, extract, normal_matter
) -> None:
    """Mail arrives from ministries, members and colleagues alike."""
    extract(email_version)

    roles = set(
        normal_matter.documents.exclude(pk=email_version.document_id).values_list("role", flat=True)
    )
    assert roles == {DocumentRole.EMAIL_ATTACHMENT}


def test_an_attachment_is_its_own_version_and_inherits_nothing_derived(
    normal_matter, capture_evidence, extract
) -> None:
    """An attachment is new evidence, not a property of the message.

    This asked whether a parent's `CLEAN` verdict leaked onto the files inside
    it. There are no verdicts any more — the scanner and the gate went with
    docs/adr/0072 and `malware_scan_state` is dead schema — so what is left of
    the question is the part that was always the real one: an attachment gets
    its own version row, its own checksum and its own unread extraction state,
    and takes nothing from the message except what `email_intake` copies on
    purpose.
    """
    version = capture_evidence(normal_matter, corpus.consultation_eml(), "kiri.eml", EML)
    extract(version)

    attachments = DocumentVersion.objects.filter(document__role=DocumentRole.EMAIL_ATTACHMENT)
    assert attachments.exists(), "the message produced no attachments to check"
    assert set(attachments.values_list("extraction_state", flat=True)) == {ExtractionState.PENDING}
    assert version.sha256 not in set(attachments.values_list("sha256", flat=True))
    assert set(attachments.values_list("version_number", flat=True)) == {1}


def test_an_attachment_inherits_the_parent_restriction(
    restricted_matter, capture_evidence, extract
) -> None:
    """Not a copied value — the Matter is restricted, so its children are too.

    Asserted here because the intake path creates documents directly and could
    have forgotten to pass the override along, which would make an attachment
    of a restricted email *less* restricted than the email.
    """
    version = capture_evidence(
        restricted_matter,
        corpus.consultation_eml(),
        "kiri.eml",
        EML,
        visibility_override="RESTRICTED",
    )
    extract(version)

    overrides = set(
        restricted_matter.documents.filter(role=DocumentRole.EMAIL_ATTACHMENT).values_list(
            "visibility_override", flat=True
        )
    )
    assert overrides == {"RESTRICTED"}


def test_reprocessing_a_message_does_not_duplicate_its_attachments(
    email_version, extract, normal_matter
) -> None:
    extract(email_version)
    first = normal_matter.documents.count()

    extract(email_version)

    assert normal_matter.documents.count() == first
    assert EmailAttachmentLink.objects.filter(parent_version=email_version).count() == 2


def test_an_attachment_in_a_format_the_store_refuses_is_skipped_not_fatal(
    normal_matter, capture_evidence, extract
) -> None:
    """One odd attachment must not cost the message its extraction."""
    from email.message import EmailMessage

    message = EmailMessage()
    message["Subject"] = "Katse"
    message["From"] = "keegi@naidis.invalid"
    message["To"] = "oigus@koda.invalid"
    message.set_content("Sisu")
    message.add_attachment(
        b"#!/bin/sh\necho tere\n",
        maintype="application",
        subtype="x-sh",
        filename="skript.sh",
    )
    version = capture_evidence(normal_matter, message.as_bytes(), "kiri.eml", EML)

    report = extract(version)

    assert report.state == "DONE"
    assert not normal_matter.documents.filter(role=DocumentRole.EMAIL_ATTACHMENT).exists()


def test_an_outlook_message_records_the_same_provenance(
    normal_matter, capture_evidence, extract, specialist
) -> None:
    version = capture_evidence(normal_matter, corpus.outlook_msg(), "kiri.msg", MSG)
    extract(version)

    links = list(attachments_of(version, viewer=specialist))
    assert [link.declared_filename for link in links] == ["lisa-1.pdf"]
    assert links[0].attachment_version.mime_type == "application/pdf"


def test_the_attachment_type_comes_from_the_extension_not_the_message(
    normal_matter, capture_evidence, extract
) -> None:
    """A message's claim about its attachment is attacker-controlled, exactly
    like a browser's Content-Type, and the upload path already refuses to
    believe that one."""
    from email.message import EmailMessage

    message = EmailMessage()
    message["Subject"] = "Katse"
    message["From"] = "keegi@naidis.invalid"
    message["To"] = "oigus@koda.invalid"
    message.set_content("Sisu")
    message.add_attachment(
        corpus.memo_txt(),
        maintype="application",
        subtype="pdf",  # a lie
        filename="markmed.txt",
    )
    version = capture_evidence(normal_matter, message.as_bytes(), "kiri.eml", EML)
    extract(version)

    stored = DocumentVersion.objects.get(document__role=DocumentRole.EMAIL_ATTACHMENT)
    assert stored.mime_type == "text/plain"


def test_a_nested_message_is_preserved_whole(normal_matter, capture_evidence, extract) -> None:
    """Stage 2B keeps an attached message as evidence and does not crawl it."""
    from email.message import EmailMessage

    inner = corpus.consultation_eml(attachments=False, inline_logo=False)
    message = EmailMessage()
    message["Subject"] = "Edastan"
    message["From"] = "keegi@naidis.invalid"
    message["To"] = "oigus@koda.invalid"
    message.set_content("Vaata lisatud kirja.")
    message.add_attachment(inner, maintype="message", subtype="rfc822", filename="edastatud.eml")
    version = capture_evidence(normal_matter, message.as_bytes(), "valine.eml", EML)

    extract(version)

    nested = DocumentVersion.objects.get(document__role=DocumentRole.EMAIL_ATTACHMENT)
    assert nested.mime_type == EML
    assert nested.original_filename == "edastatud.eml"
    # And it is itself a pending extraction, not something this parse expanded.
    assert nested.extraction_state == "PENDING"


def test_the_email_body_and_headers_are_both_searchable_text(email_version, extract) -> None:
    extract(email_version)

    fragments = {
        fragment.locator_label: fragment.text
        for fragment in DocumentDerivative.objects.get(
            version=email_version,
            kind=DerivativeKind.EXTRACTED_TEXT,
            status=DerivativeStatus.ACTIVE,
        ).fragments.all()
    }
    assert "kirja päis" in fragments
    assert "kirja sisu" in fragments
    assert "Kadri Näidis" in fragments["kirja päis"]
    assert corpus.ONLY_IN_EMAIL_BODY in fragments["kirja sisu"]


# -- the thumbnail route ---------------------------------------------------


def test_a_thumbnail_is_served_inline_and_the_original_never_is(
    normal_matter, capture_evidence, extract, client, specialist
) -> None:
    """The whole point of generating one: the safe copy may be displayed.

    The original keeps its attachment disposition, because it is somebody
    else's bytes and always will be.
    """
    from app.documents.enums import DerivativeKind, DerivativeStatus
    from app.documents.models import DocumentDerivative

    version = capture_evidence(
        normal_matter, corpus.government_pdf(), "kaaskiri.pdf", "application/pdf"
    )
    extract(version)
    client.force_login(specialist)

    thumbnail = DocumentDerivative.objects.get(
        version=version, kind=DerivativeKind.THUMBNAIL, status=DerivativeStatus.ACTIVE
    )
    response = client.get(f"/dokumendid/pisipilt/{thumbnail.pk}/")

    assert response.status_code == 200
    assert response["Content-Type"] == "image/png"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "attachment" not in response.get("Content-Disposition", "")

    original = client.get(f"/dokumendid/t%C3%B5end/{version.pk}/")
    assert "attachment" in original["Content-Disposition"]


def test_a_thumbnail_is_never_stored_by_the_browser(
    normal_matter, capture_evidence, extract, client, specialist
) -> None:
    """`no-store`, like every other response rendered for a signed-in reader.

    It was `private, max-age=300`, so a restricted document's preview could be
    redisplayed from the browser's cache for five minutes after sign-out
    without the server being asked (JSEC-003). A preview is cheap to fetch
    again; it is not worth being the one response that outlives the session.
    """
    from app.core.middleware import NO_STORE
    from app.documents.enums import DerivativeKind, DerivativeStatus
    from app.documents.models import DocumentDerivative

    version = capture_evidence(
        normal_matter, corpus.government_pdf(), "kaaskiri.pdf", "application/pdf"
    )
    extract(version)
    client.force_login(specialist)

    thumbnail = DocumentDerivative.objects.get(
        version=version, kind=DerivativeKind.THUMBNAIL, status=DerivativeStatus.ACTIVE
    )
    response = client.get(f"/dokumendid/pisipilt/{thumbnail.pk}/")

    assert response.status_code == 200
    assert response["Cache-Control"] == NO_STORE
    assert "max-age=300" not in response["Cache-Control"]
    assert response["Pragma"] == "no-cache"


def test_a_restricted_documents_thumbnail_is_served_to_a_reader_not_to_an_outsider(
    restricted_matter, capture_evidence, extract, client, reader, administrator
) -> None:
    """A preview that leaked where a download did not would be the more
    embarrassing of the two.

    Since docs/adr/0181 the READER reads restricted documents; the outsider who
    must get the 404 is an ADMINISTRATOR without a grant."""
    from app.documents.enums import DerivativeKind, DerivativeStatus
    from app.documents.models import DocumentDerivative

    version = capture_evidence(
        restricted_matter, corpus.government_pdf(), "salajane.pdf", "application/pdf"
    )
    extract(version)
    client.force_login(reader)

    thumbnail = DocumentDerivative.objects.get(
        version=version, kind=DerivativeKind.THUMBNAIL, status=DerivativeStatus.ACTIVE
    )

    assert client.get(f"/dokumendid/pisipilt/{thumbnail.pk}/").status_code == 200
    assert client.get(f"/dokumendid/{version.document_id}/paneel/").status_code == 200

    client.force_login(administrator)
    assert client.get(f"/dokumendid/pisipilt/{thumbnail.pk}/").status_code == 404
    assert client.get(f"/dokumendid/{version.document_id}/").status_code == 404
    assert client.get(f"/dokumendid/{version.document_id}/paneel/").status_code == 404


def test_provenance_names_every_file_to_a_reader_and_none_to_an_outsider(
    email_version, extract, client, reader, administrator
) -> None:
    """Both directions of the provenance block read through `visible_to`.

    Intake copies the message's restriction onto each attachment, so today the
    two agree. A stored copy is not the rule, though (`app.core.authorization`):
    once one file is stricter than the other, the page listing it must not print
    its name, which is what the list shows and what is most telling about it.

    Since docs/adr/0181 (csf_0e7751e7) a stricter file is still read by every
    internal user: the READER sees both names and both links whichever side is
    restricted, and an outsider (ADMINISTRATOR without a grant) none of them.
    """
    from app.core.enums import Visibility
    from app.documents.models import Document

    extract(email_version)
    hidden, shown = [
        link.attachment_version for link in attachments_of(email_version, viewer=reader)
    ]
    client.force_login(reader)

    Document.objects.filter(pk=hidden.document_id).update(visibility_override=Visibility.RESTRICTED)
    assert client.get(f"/dokumendid/{hidden.document_id}/paneel/").status_code == 200
    body = client.get(f"/dokumendid/{email_version.document_id}/paneel/").content.decode()
    assert hidden.original_filename in body
    assert shown.original_filename in body

    Document.objects.filter(pk=email_version.document_id).update(
        visibility_override=Visibility.RESTRICTED
    )
    body = client.get(f"/dokumendid/{shown.document_id}/paneel/").content.decode()
    # The attachment's own provenance note and the link to its message both stay.
    assert "See fail oli manus number" in body
    assert f'href="/dokumendid/{email_version.document_id}/?paneel=andmed"' in body

    client.force_login(administrator)
    for document_id in (hidden.document_id, shown.document_id, email_version.document_id):
        for address in (f"/dokumendid/{document_id}/", f"/dokumendid/{document_id}/paneel/"):
            response = client.get(address)
            assert response.status_code == 404
            assert hidden.original_filename not in response.content.decode()
