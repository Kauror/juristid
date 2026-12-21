"""DigiDoc (`.ddoc`) containers are opened like ASiC-E ones (data audit 21.12.2026).

KO 21.12.2026, about 162 old sent opinions stored as `.ddoc`: «Open and read
these». The container stays the evidence; each `<DataFile>` becomes a Document
under it and is read like any upload. Signers are named, never by ID code, and
never claimed verified. Every container and certificate here is built at test
time; none is a real signature.
"""

from __future__ import annotations

import base64
import io

import pytest

from app.documents.containers import is_signed_container_version, parsing_mime_type
from app.documents.derivatives import EmailAttachmentLink
from app.documents.enums import DocumentRole, ExtractionState
from app.documents.extraction.base import SourceFile
from app.documents.extraction.ddoc import DDOC_MIME_TYPE, DdocParser
from app.documents.extraction.errors import ExtractionFailed
from app.documents.models import DocumentVersion
from app.search.models import SearchDocument
from tests.test_signed_container_contents import ID_CODE, certificate

LETTER = "Majandus- ja Kommunikatsiooniministeerium. Arvamus digiallkirja vana vormingu kohta."


def ddoc(files: dict[str, bytes], *, signed: bool = True, root: str = "SignedDoc") -> bytes:
    parts = [
        f'<?xml version="1.0" encoding="UTF-8"?><{root} format="DIGIDOC-XML" version="1.3" xmlns="http://www.sk.ee/DigiDoc/v1.3.0#">'
    ]
    for number, (name, content) in enumerate(files.items()):
        encoded = base64.b64encode(content).decode()
        parts.append(
            f'<DataFile ContentType="EMBEDDED_BASE64" Filename="{name}" Id="D{number}" '
            f'MimeType="application/octet-stream" Size="{len(content)}">{encoded}</DataFile>'
        )
    if signed:
        encoded = base64.b64encode(certificate()).decode()
        parts.append(
            '<Signature Id="S0" xmlns="http://www.w3.org/2000/09/xmldsig#"><KeyInfo><X509Data>'
            f"<X509Certificate>{encoded}</X509Certificate></X509Data></KeyInfo>"
            "<Object><QualifyingProperties><SignedProperties><SignedSignatureProperties>"
            "<SigningTime>2013-05-02T08:15:00Z</SigningTime>"
            "</SignedSignatureProperties></SignedProperties></QualifyingProperties></Object>"
            "</Signature>"
        )
    parts.append(f"</{root}>")
    return "".join(parts).encode()


def parse(content: bytes):
    return DdocParser().parse(
        SourceFile(content=content, filename="arvamus.ddoc", mime_type=DDOC_MIME_TYPE)
    )


def test_the_parser_hands_back_every_data_file_and_names_the_signer():
    result = parse(ddoc({"arvamus.txt": LETTER.encode(), "Lisa 1.txt": b"Lisa"}))

    assert [a.filename for a in result.attachments] == ["arvamus.txt", "Lisa 1.txt"]
    assert result.attachments[0].content == LETTER.encode()
    text = result.derivatives[0].fragments[0].text
    assert "allkirju ei kontrollita" in text
    assert "Mari Maasikas, 2013-05-02" in text
    assert ID_CODE[6:] not in text
    assert result.derivatives[0].metadata["verified"] is False


def test_an_unsigned_container_still_lists_its_files():
    result = parse(ddoc({"a.txt": b"a"}, signed=False))
    assert len(result.attachments) == 1
    assert "Allkiri" not in result.derivatives[0].fragments[0].text


def test_a_detached_data_file_is_not_invented():
    content = (
        b'<SignedDoc xmlns="http://www.sk.ee/DigiDoc/v1.3.0#">'
        b'<DataFile ContentType="DETATCHED" Filename="kiri.pdf" Id="D0"/></SignedDoc>'
    )
    assert parse(content).attachments == ()


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (
            b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><SignedDoc>&a;</SignedDoc>',
            "declaration",
        ),
        (b"<SignedDoc><DataFile", "invalid_container"),
        (b"<Other/>", "not_ddoc"),
        (
            b'<SignedDoc><DataFile ContentType="EMBEDDED_BASE64" Filename="a">@@not base64@@'
            b"</DataFile></SignedDoc>",
            "unreadable_member",
        ),
    ],
)
def test_a_bad_container_is_refused_with_its_reason(content, code):
    with pytest.raises(ExtractionFailed) as raised:
        parse(content)
    assert raised.value.code == code


@pytest.mark.django_db
def test_extracting_a_ddoc_files_its_contents_under_it(
    normal_matter, specialist, capture_evidence, extract
):
    content = ddoc({"arvamus.txt": LETTER.encode()})
    version = capture_evidence(
        normal_matter,
        content,
        "arvamus.ddoc",
        DDOC_MIME_TYPE,
        uploaded_by=specialist,
        created_by=specialist,
        role=DocumentRole.KODA_SUBMISSION_FINAL,
    )
    assert is_signed_container_version(version)
    assert parsing_mime_type(version) == DDOC_MIME_TYPE

    report = extract(version)

    assert report.state == ExtractionState.DONE
    assert report.attachments == 1
    link = EmailAttachmentLink.objects.get(parent_version=version)
    inner = link.attachment_version
    assert inner.document.role == DocumentRole.OTHER
    assert "ümbrikust arvamus.ddoc" in inner.document.provenance_note
    version.refresh_from_db()
    assert version.size_bytes == len(content)
    assert extract(inner).state == ExtractionState.DONE
    assert SearchDocument.objects.filter(
        document=inner.document, body_text__contains="vana vormingu"
    ).exists()
    extract(version)
    assert EmailAttachmentLink.objects.filter(parent_version=version).count() == 1


@pytest.mark.django_db
def test_the_backfill_queues_stored_ddoc_files(normal_matter, specialist, capture_evidence):
    from django.core.management import call_command

    version = capture_evidence(
        normal_matter, ddoc({"a.txt": b"a"}), "a.ddoc", DDOC_MIME_TYPE, uploaded_by=specialist
    )
    DocumentVersion.objects.filter(pk=version.pk).update(
        extraction_state=ExtractionState.NOT_APPLICABLE
    )
    out = io.StringIO()
    call_command("queue_newly_readable_files", stdout=out)
    assert "DigiDoc-ümbrikke (.ddoc)     1" in out.getvalue()
    digest = out.getvalue().split("nimekirja sha256")[1].split()[0]
    call_command("queue_newly_readable_files", "--apply", "--expect-sha256", digest, stdout=out)
    version.refresh_from_db()
    assert version.extraction_state == ExtractionState.PENDING
