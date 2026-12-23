"""A file an e-mail or container carried and the Teema did not take is named (docs/adr/0269)."""

from __future__ import annotations

import re
from email.message import EmailMessage
from pathlib import Path

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from app.documents import email_intake
from app.documents.derivatives import EmailAttachmentLink
from app.documents.enums import ExtractionState
from app.documents.extraction.orchestrator import extract_document_version
from app.documents.management.commands import nightly_read_documents
from app.documents.models import DocumentVersion
from app.matters.models import Matter, MatterEngagement
from tests import synthetic_corpus as corpus
from tests.test_file_door import PROGRAM, package, word

EML = "message/rfc822"
ASICE = "application/vnd.etsi.asic-e+zip"

pytestmark = pytest.mark.django_db


def message(files: dict[str, bytes]) -> bytes:
    mail = EmailMessage()
    mail["Subject"] = "Eelnõu arvamuse avaldamiseks"
    mail["From"] = "ministeerium@example.ee"
    mail.set_content("Tere! Saadame eelnõu.")
    for name, content in files.items():
        mail.add_attachment(content, maintype="application", subtype="octet-stream", filename=name)
    return mail.as_bytes()


def stored(version: DocumentVersion) -> dict[str, str]:
    return {
        link.declared_filename: link.attachment_version.mime_type
        for link in EmailAttachmentLink.objects.filter(parent_version=version).select_related(
            "attachment_version"
        )
    }


def left_out(version: DocumentVersion) -> dict[str, str]:
    return {part.filename: part.reason for part in email_intake.left_out_parts(version)}


def test_the_good_files_are_kept_and_the_others_named(
    client, normal_matter, capture_evidence, specialist
) -> None:
    version = capture_evidence(
        normal_matter,
        message(
            {
                "eelnõu.pdf": corpus.government_pdf(),
                "arve.pdf": PROGRAM,
                "vorm.docx": word(macros=True),
                "pakk.zip": package({"setup.exe": PROGRAM}),
                "arhiiv.rar": b"Rar!\x1a\x07\x01\x00",
                "seletuskiri.doc": word(),
            }
        ),
        "kiri.eml",
        EML,
    )

    report = extract_document_version(version)

    assert report.state == ExtractionState.DONE
    assert stored(version) == {
        "eelnõu.pdf": "application/pdf",
        # A `.docx` somebody renamed: kept, and recorded as what it is.
        "seletuskiri.doc": (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ),
    }
    assert left_out(version) == {
        "arve.pdf": "sisu ei vasta faililaiendile",
        "vorm.docx": "makrodega fail",
        "pakk.zip": "ZIP-failis on lubamatu fail",
        "arhiiv.rar": "failitüüp ei ole lubatud",
    }

    client.force_login(specialist)
    page = client.get(
        reverse("documents:document_detail", kwargs={"pk": version.document_id})
    ).content.decode()
    assert "Kirjast lisamata jäänud failid" in page
    assert "arhiiv.rar" in page
    assert "failitüüp ei ole lubatud" in page


def test_a_message_with_nothing_left_out_says_nothing(
    client, normal_matter, capture_evidence, specialist
) -> None:
    version = capture_evidence(
        normal_matter, message({"eelnõu.pdf": corpus.government_pdf()}), "kiri.eml", EML
    )
    extract_document_version(version)

    assert left_out(version) == {}
    client.force_login(specialist)
    page = client.get(reverse("documents:document_detail", kwargs={"pk": version.document_id}))
    assert "lisamata jäänud" not in page.content.decode()


def test_a_signed_container_names_what_it_left_out(
    client, normal_matter, capture_evidence, specialist
) -> None:
    import zipfile

    content = package(
        {"mimetype": ASICE.encode(), "kiri.pdf": corpus.government_pdf(), "tööriist.exe": PROGRAM},
        method=zipfile.ZIP_STORED,
    )
    version = capture_evidence(normal_matter, content, "kiri.asice", ASICE)

    assert extract_document_version(version).state == ExtractionState.DONE

    assert set(stored(version)) == {"kiri.pdf"}
    assert left_out(version) == {"tööriist.exe": "failitüüp ei ole lubatud"}
    client.force_login(specialist)
    page = client.get(reverse("documents:document_detail", kwargs={"pk": version.document_id}))
    assert "Ümbrikust lisamata jäänud failid" in page.content.decode()


def test_a_check_that_breaks_leaves_one_file_out_and_keeps_the_message(
    normal_matter, capture_evidence, monkeypatch
) -> None:
    real = email_intake.look_inside

    def broken(mime_type, body):
        if mime_type == "text/plain":
            raise MemoryError
        return real(mime_type, body)

    monkeypatch.setattr(email_intake, "look_inside", broken)
    version = capture_evidence(
        normal_matter,
        message({"a.txt": b"tekst", "eelnõu.pdf": corpus.government_pdf()}),
        "kiri.eml",
        EML,
    )

    assert extract_document_version(version).state == ExtractionState.DONE
    assert set(stored(version)) == {"eelnõu.pdf"}
    assert set(left_out(version)) == {"a.txt"}


def test_a_file_an_earlier_reading_added_is_not_called_left_out(
    normal_matter, capture_evidence, extract, monkeypatch
) -> None:
    version = capture_evidence(
        normal_matter,
        message({"vorm.docx": word(macros=True), "arhiiv.rar": b"Rar!\x1a\x07\x01\x00"}),
        "kiri.eml",
        EML,
    )
    # Read before these rules: the file with macros was added then.
    with monkeypatch.context() as before:
        before.setattr(email_intake, "look_inside", lambda mime_type, body: None)
        extract(version)
    assert set(stored(version)) == {"vorm.docx"}

    assert extract(version).state == ExtractionState.DONE

    assert set(stored(version)) == {"vorm.docx"}
    assert left_out(version) == {"arhiiv.rar": "failitüüp ei ole lubatud"}


def test_a_night_reads_on_past_a_message_with_a_refused_file(
    normal_matter, capture_evidence
) -> None:
    first = capture_evidence(
        normal_matter,
        message({"setup.exe": PROGRAM, "eelnõu.pdf": corpus.government_pdf()}),
        "esimene.eml",
        EML,
    )
    second = capture_evidence(
        normal_matter, corpus.government_pdf(), "teine.pdf", "application/pdf"
    )

    counts = nightly_read_documents.run(limit=10)

    assert counts["status"] == nightly_read_documents.OK
    assert counts["failed_files"] == 0 and counts["pending_left"] == 0
    second.refresh_from_db()
    assert second.extraction_state == ExtractionState.DONE
    assert set(stored(first)) == {"eelnõu.pdf"}
    assert left_out(first) == {"setup.exe": "failitüüp ei ole lubatud"}


def test_the_lovable_sync_and_the_mcp_writer_take_no_files() -> None:
    """Neither has a file to be refused; one that starts to must say what refusing does."""
    door = re.compile(r"read_uploads?\b|add_evidence_version|capture_\w*evidence|create_document\b")
    app = Path(settings.BASE_DIR) / "app"
    sources = [
        *(app / "legacy_import").glob("lovable_sync*.py"),
        *(app / "mcp_writes").rglob("*.py"),
    ]
    assert len(sources) > 10
    assert [p.name for p in sources if door.search(p.read_text(encoding="utf-8"))] == []


def _file(name: str, content: bytes) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, content)


def test_uus_teema_keeps_what_was_typed_and_the_good_file(client, specialist) -> None:
    client.force_login(specialist)
    page = client.post(
        reverse("matters:matter_create"),
        {
            "title": "Pakendiseaduse muutmine",
            "owner": str(specialist.pk),
            "files": [
                _file("hea.pdf", corpus.government_pdf()),
                _file("vorm.docx", word(macros=True)),
            ],
        },
    )

    body = page.content.decode()
    assert page.status_code == 400
    assert "vorm.docx — Failis on makrod." in body
    assert "Pakendiseaduse muutmine" in body
    assert [held.filename for held in page.context["held_files"]] == ["hea.pdf"]
    assert not Matter.objects.filter(title="Pakendiseaduse muutmine").exists()


def test_a_panel_keeps_what_was_typed(client, specialist, normal_matter) -> None:
    client.force_login(specialist)
    page = client.post(
        reverse("matters:add_engagement_compact", kwargs={"pk": normal_matter.pk}),
        {
            "audience": "Pakendiettevõtjad",
            "attachments": [
                _file("hea.pdf", corpus.government_pdf()),
                _file("pakk.zip", package({"setup.exe": PROGRAM})),
            ],
        },
    )

    body = page.content.decode()
    assert page.status_code == 400
    assert "pakk.zip — ZIP-failis on fail, mida ei saa lisada: setup.exe." in body
    assert "Pakendiettevõtjad" in body
    assert not MatterEngagement.objects.filter(matter=normal_matter).exists()
