"""A signed container's files are read, searchable and shown under it (KO 9.12.2026).

«signed packages should be emptied, meaning the files from them should be
searchable and attached to the package, so you as an user can see the container
and its contents in the app». The container stays the evidence it was — same
bytes, same Document — and each file inside it becomes a Document linked to the
container's exact version, read like any upload. Who signed is shown by name
only, never by personal identification code, and is never claimed verified.

Every container and certificate here is built at test time; none is a real
signature.
"""

from __future__ import annotations

import base64
import datetime as dt
import io
import time
import zipfile

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from django.urls import reverse

from app.documents.containers import is_signed_container_version, parsing_mime_type
from app.documents.derivatives import EmailAttachmentLink
from app.documents.enums import DocumentRole, ExtractionState
from app.documents.extraction.asic import AsicParser
from app.documents.extraction.base import SourceFile
from app.documents.extraction.errors import ExtractionFailed
from app.documents.models import Document, DocumentVersion
from app.legacy_import.historical_materials import is_extractable
from app.search.models import SearchDocument

ASIC = "application/vnd.etsi.asic-e+zip"
ID_CODE = "PNOEE-38001010000"


def certificate(given: str = "MARI", surname: str = "MAASIKAS") -> bytes:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "EE"),
            x509.NameAttribute(NameOID.COMMON_NAME, f"{surname},{given},{ID_CODE[6:]}"),
            x509.NameAttribute(NameOID.SURNAME, surname),
            x509.NameAttribute(NameOID.GIVEN_NAME, given),
            x509.NameAttribute(NameOID.SERIAL_NUMBER, ID_CODE),
        ]
    )
    now = dt.datetime(2026, 10, 1, tzinfo=dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + dt.timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.DER)


def signature_xml(cert: bytes) -> bytes:
    encoded = base64.b64encode(cert).decode()
    return (
        '<asic:XAdESSignatures xmlns:asic="http://uri.etsi.org/02918/v1.2.1#" '
        'xmlns:ds="http://www.w3.org/2000/09/xmldsig#" '
        'xmlns:xades="http://uri.etsi.org/01903/v1.3.2#"><ds:Signature>'
        f"<ds:KeyInfo><ds:X509Data><ds:X509Certificate>{encoded}</ds:X509Certificate>"
        "</ds:X509Data></ds:KeyInfo>"
        "<xades:SigningTime>2026-10-02T08:15:00Z</xades:SigningTime>"
        "</ds:Signature></asic:XAdESSignatures>"
    ).encode()


def container(files: dict[str, bytes], *, signed: bool = True, declared: bytes = ASIC.encode()):
    sink = io.BytesIO()
    with zipfile.ZipFile(sink, "w") as archive:
        archive.writestr(zipfile.ZipInfo("mimetype"), declared)
        for name, content in files.items():
            archive.writestr(name, content, compress_type=zipfile.ZIP_DEFLATED)
        archive.writestr("META-INF/manifest.xml", b"<manifest/>")
        if signed:
            archive.writestr("META-INF/signatures0.xml", signature_xml(certificate()))
    return sink.getvalue()


LETTER = "Kiri ministeeriumile ümbriku sisuga: rohepöörde arvamus 2026."


def parse(content: bytes):
    return AsicParser().parse(SourceFile(content=content, filename="kiri.asice", mime_type=ASIC))


def test_the_parser_hands_back_every_data_file_and_names_the_signer():
    result = parse(container({"kiri.txt": LETTER.encode(), "lisa/Lisa 1.txt": b"Lisa"}))

    assert [part.filename for part in result.attachments] == ["kiri.txt", "Lisa 1.txt"]
    assert not any(part.inline for part in result.attachments)
    (derivative,) = result.derivatives
    text = derivative.fragments[0].text
    assert "kiri.txt" in text
    assert "Lisa 1.txt" in text
    assert "Mari Maasikas" in text
    assert "2026-10-02" in text
    assert "ei kontrollita" in text
    assert derivative.metadata["verified"] is False
    # The personal identification code never becomes text.
    assert "38001010000" not in text
    assert "38001010000" not in str(derivative.metadata)


def test_an_unsigned_container_still_lists_its_files():
    result = parse(container({"kiri.txt": b"x"}, signed=False))

    assert len(result.attachments) == 1
    assert "Allkiri" not in result.derivatives[0].fragments[0].text


def test_a_zip_that_declares_another_type_is_refused():
    with pytest.raises(ExtractionFailed):
        parse(container({"kiri.txt": b"x"}, declared=b"application/zip"))


def test_a_broken_container_is_refused():
    with pytest.raises(ExtractionFailed):
        parse(b"PK\x03\x04 not really a zip")


def test_an_unclosed_certificate_does_not_stall_the_parser():
    """W4-01: the old certificate pattern took ~5 s on this 1.5 KB run (87 s at 4 KB)."""
    xml = b"<ds:X509Certificate>" + b" " * 1500 + b"AAAA"
    sink = io.BytesIO()
    with zipfile.ZipFile(sink, "w") as archive:
        archive.writestr(zipfile.ZipInfo("mimetype"), ASIC.encode())
        archive.writestr("kiri.txt", b"tekst")
        archive.writestr("META-INF/signatures0.xml", xml * 3)
    started = time.perf_counter()
    result = parse(sink.getvalue())

    assert time.perf_counter() - started < 1.0
    assert [part.filename for part in result.attachments] == ["kiri.txt"]


def test_a_certificate_with_line_breaks_still_names_the_signer():
    encoded = base64.encodebytes(certificate()).decode()  # 76-column lines, as XAdES writers do
    xml = signature_xml(b"").replace(
        b"<ds:X509Certificate></ds:X509Certificate>",
        f"<ds:X509Certificate>\n  {encoded}  \n</ds:X509Certificate>".encode(),
    )
    sink = io.BytesIO()
    with zipfile.ZipFile(sink, "w") as archive:
        archive.writestr(zipfile.ZipInfo("mimetype"), ASIC.encode())
        archive.writestr("kiri.txt", b"tekst")
        archive.writestr("META-INF/signatures0.xml", xml)

    text = parse(sink.getvalue()).derivatives[0].fragments[0].text

    assert "Allkiri: Mari Maasikas, 2026-10-02." in text


@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_two_members_of_one_name_keep_their_own_contents():
    """W4-05: reading by name returned the last member twice."""
    sink = io.BytesIO()
    with zipfile.ZipFile(sink, "w") as archive:
        archive.writestr(zipfile.ZipInfo("mimetype"), ASIC.encode())
        archive.writestr(zipfile.ZipInfo("kiri.txt"), b"esimene")
        archive.writestr(zipfile.ZipInfo("kiri.txt"), b"teine fail")

    result = parse(sink.getvalue())

    assert [part.content for part in result.attachments] == [b"esimene", b"teine fail"]


@pytest.mark.django_db
def test_extracting_a_container_files_its_contents_under_it(
    normal_matter, specialist, capture_evidence, extract
):
    content = container({"kiri.txt": LETTER.encode(), "Lisa.txt": b"Lisa tekst"})
    version = capture_evidence(
        normal_matter, content, "kiri.asice", ASIC, uploaded_by=specialist, created_by=specialist
    )

    report = extract(version)

    assert report.state == ExtractionState.DONE
    assert report.attachments == 2
    links = list(EmailAttachmentLink.objects.filter(parent_version=version).order_by("ordinal"))
    assert [link.declared_filename for link in links] == ["kiri.txt", "Lisa.txt"]
    inner = links[0].attachment_version
    assert inner.document.role == DocumentRole.OTHER
    assert inner.document.matter == normal_matter
    assert "ümbrikust kiri.asice" in inner.document.provenance_note
    # The container is untouched evidence.
    version.refresh_from_db()
    assert version.size_bytes == len(content)
    # Its own row is searchable by the file names and the signer.
    assert SearchDocument.objects.filter(
        document_version=version, body_text__contains="Mari Maasikas"
    ).exists()

    # The inner file is read like any upload, and its words are searchable.
    assert inner.extraction_state == ExtractionState.PENDING
    assert extract(inner).state == ExtractionState.DONE
    assert SearchDocument.objects.filter(
        document=inner.document, body_text__contains="rohepöörde"
    ).exists()

    # Reading it again adds nothing twice.
    extract(version)
    assert EmailAttachmentLink.objects.filter(parent_version=version).count() == 2
    assert Document.objects.filter(matter=normal_matter).count() == 3


@pytest.mark.django_db
def test_an_untyped_sent_container_is_read_as_one(
    normal_matter, specialist, capture_evidence, extract
):
    """Eight sent opinions were stored as octet-stream before docs/adr/0125."""
    version = capture_evidence(
        normal_matter,
        container({"arvamus.txt": b"Koja arvamus"}),
        "arvamus.asice",
        "application/octet-stream",
        uploaded_by=specialist,
        created_by=specialist,
        role=DocumentRole.KODA_SUBMISSION_FINAL,
    )
    assert is_signed_container_version(version)
    assert parsing_mime_type(version) == ASIC

    assert extract(version).attachments == 1


@pytest.mark.django_db
def test_an_ordinary_untyped_file_is_not_a_container(normal_matter, capture_evidence):
    version = capture_evidence(normal_matter, b"x", "andmed.bin", "application/octet-stream")
    assert not is_signed_container_version(version)
    assert parsing_mime_type(version) == "application/octet-stream"


@pytest.mark.django_db
def test_the_pages_show_the_container_and_its_contents(
    signed_in, normal_matter, specialist, capture_evidence, extract
):
    version = capture_evidence(
        normal_matter,
        container({"kiri.txt": LETTER.encode()}),
        "kiri.asice",
        ASIC,
        uploaded_by=specialist,
        created_by=specialist,
    )
    extract(version)
    inner = DocumentVersion.objects.get(email_origin__parent_version=version)

    page = signed_in.get(reverse("documents:document_detail", kwargs={"pk": version.document_id}))
    html = page.content.decode()
    assert "Ümbriku sisu" in html
    assert "Selle kirja manused" not in html
    assert "kiri.txt" in html

    page = signed_in.get(reverse("documents:document_detail", kwargs={"pk": inner.document_id}))
    html = page.content.decode()
    assert "Digiallkirjastatud ümbrikus" in html
    assert "Saabus e-kirjaga" not in html
    assert "kiri.asice" in html


def test_imports_queue_containers_for_reading_but_not_ddoc():
    assert is_extractable(".asice")
    assert is_extractable(".bdoc")
    assert not is_extractable(".ddoc")


@pytest.mark.django_db
def test_the_backfill_queues_exactly_the_stored_containers(
    normal_matter, specialist, capture_evidence, extract
):
    from django.core.management import CommandError, call_command

    def settled(content, name, mime):
        version = capture_evidence(normal_matter, content, name, mime, uploaded_by=specialist)
        DocumentVersion.objects.filter(pk=version.pk).update(
            extraction_state=ExtractionState.NOT_APPLICABLE, extraction_note="vana märkus"
        )
        return version

    typed = settled(container({"a.txt": b"a"}), "a.asice", ASIC)
    untyped = settled(container({"b.txt": b"b"}), "b.bdoc", "application/octet-stream")
    word = settled(b"not really ole", "d.doc", "application/msword")
    other = settled(b"x", "c.bin", "application/octet-stream")

    out = io.StringIO()
    call_command("queue_newly_readable_files", stdout=out)
    assert "faile                        3" in out.getvalue()
    assert "Wordi 97-2003 (.doc)         1" in out.getvalue()
    digest = out.getvalue().split("nimekirja sha256")[1].split()[0]

    with pytest.raises(CommandError):
        call_command("queue_newly_readable_files", "--apply", "--expect-sha256", "0" * 64)
    typed.refresh_from_db()
    assert typed.extraction_state == ExtractionState.NOT_APPLICABLE

    call_command("queue_newly_readable_files", "--apply", "--expect-sha256", digest, stdout=out)
    for version, state in (
        (typed, ExtractionState.PENDING),
        (untyped, ExtractionState.PENDING),
        (word, ExtractionState.PENDING),
        (other, ExtractionState.NOT_APPLICABLE),
    ):
        version.refresh_from_db()
        assert version.extraction_state == state
    assert typed.extraction_note == ""

    assert extract(untyped, force=False).attachments == 1
    assert extract(word, force=False).state == ExtractionState.FAILED
    out = io.StringIO()
    call_command("queue_newly_readable_files", stdout=out)
    assert "faile                        0" in out.getvalue()
