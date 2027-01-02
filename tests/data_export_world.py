"""A small invented Juristid, with one of each thing an export could lose:
a removed file, two files of one name, a file on a shared OneNote page that is
nobody's document, a letter with no Teema.
"""

from __future__ import annotations

import datetime
import hashlib
from types import SimpleNamespace

from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.utils import timezone

from app.documents import loose_files
from app.documents.upload_body import BytesBody
from app.legacy_import.opinion_binary import OpinionArchiveBinary
from app.legacy_import.postipoiss_models import (
    PairingState,
    PairingTier,
    PostipoissLetter,
    PostipoissLetterFile,
    PostipoissPairing,
)
from app.legacy_import.source_pages import (
    LegacySourcePage,
    LegacySourceResource,
    MatterSourcePage,
    ResourceKind,
    SourceMatchMethod,
)
from app.matters.models import MatterPersonalNote
from app.submissions.models import SubmissionRecipient
from tests.factories import (
    AdministratorFactory,
    EntryFactory,
    MatterFactory,
    OrganisationFactory,
    SubmissionFactory,
)

NOW = timezone.make_aware(datetime.datetime(2026, 5, 4, 12, 30))
PASSWORD = "õige hobune aku klamber 2026"  # noqa: S105 - invented


def _archived(content: bytes) -> OpinionArchiveBinary:
    digest = hashlib.sha256(content).hexdigest()
    key = f"opinion-archive/{digest}"
    storages["evidence"].save(key, ContentFile(content))
    return OpinionArchiveBinary.objects.create(
        sha256=digest,
        size_bytes=len(content),
        mime_type="application/pdf",
        storage_key=key,
        source_archive_sha256="b" * 64,
        materialized_at=NOW,
    )


def _letter(kirja_id: str, title: str, binary: OpinionArchiveBinary, matter=None):
    letter = PostipoissLetter.objects.create(
        kirja_id=kirja_id,
        year=2021,
        register_row=1,
        letter_date=datetime.date(2021, 7, 30),
        title=title,
        recipient="Näidisministeerium",
        body=f"{title}: kirja tekst",
        package_sha256="0" * 64,
    )
    PostipoissLetterFile.objects.create(letter=letter, binary=binary, filename="kiri.html")
    PostipoissPairing.objects.create(
        letter=letter,
        tier=PairingTier.choices[0][0],
        matter=matter,
        state=PairingState.APPLIED if matter else PairingState.PENDING,
    )
    return letter


def _page(key: str, title: str, *matters) -> LegacySourcePage:
    storages["legacy_source"].save(f"lehed/{key}.xml", ContentFile(f"<leht>{key}</leht>".encode()))
    page = LegacySourcePage.objects.create(
        source_page_id=key,
        page_key=key,
        source_notebook="Märkmik",
        source_section="Maksud",
        title=title,
        capture_id="kogum",
        derived_text=f"{title}: lehe tekst",
        source_xml_storage_key=f"lehed/{key}.xml",
        source_xml_sha256=hashlib.sha256(f"<leht>{key}</leht>".encode()).hexdigest(),
        first_imported_at=NOW,
        latest_imported_at=NOW,
    )
    for matter in matters:
        MatterSourcePage.objects.create(
            matter=matter, source_page=page, match_method=SourceMatchMethod.MANUAL
        )
    return page


def _on_page(page: LegacySourcePage, name: str, content: bytes) -> LegacySourceResource:
    return LegacySourceResource.objects.create(
        source_page=page,
        resource_key=name,
        original_filename=name,
        resource_kind=ResourceKind.FILE_ATTACHMENT,
        sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        archive_relative_path=name,
    )


def make_world(capture_evidence, specialist) -> SimpleNamespace:
    administrator = AdministratorFactory(
        upn="haldur@example.invalid", capability_overrides={"accounts.manage": "allow"}
    )
    administrator.set_password(PASSWORD)
    administrator.save()
    first = MatterFactory(
        title='Käibemaks: "10%" <b>muudatus</b>/2026',
        brief_summary="Lühike kokkuvõte õäöü",
        owner=specialist,
    )
    second = MatterFactory(title="Teine teema")
    ministry = OrganisationFactory(name="Näidisministeerium")

    capture_evidence(first, b"esimene", "Seletuskiri #1.pdf", "application/pdf")
    capture_evidence(first, b"teine", "seletuskiri #1.PDF", "application/pdf")
    capture_evidence(second, b"jagatud leht", "jagatud.docx", "application/octet-stream")
    gone = capture_evidence(first, b"eemaldatud sisu", "ekslik.pdf", "application/pdf")
    copy = capture_evidence(first, b"esimene", "koopia.pdf", "application/pdf")
    for version in (gone, copy):
        type(version.document).objects.filter(pk=version.document_id).update(removed_at=NOW)

    EntryFactory(
        matter=first, body="<p>Kohtusime <strong>eile</strong></p><script>alert(1)</script>"
    )
    EntryFactory(matter=first, body="Valel teemal tehtud märge", removed_at=NOW)
    opinion = SubmissionFactory(matter=first, title="Koja arvamus käibemaksust")
    SubmissionRecipient.objects.create(submission=opinion, organisation=ministry)
    MatterPersonalNote.objects.create(matter=first, author=specialist, body="isiklik mõte")

    _letter("V-1", "Kiri teemale", _archived(b"arhiiv 1"), first)
    _letter("V-2", "Kiri teemata", _archived(b"arhiiv 2"))
    _archived(b"arhiiv 3")

    shared = _page("p1", "Jagatud leht", first, second)
    _on_page(shared, "jagatud.docx", b"jagatud leht")
    _on_page(shared, "kadunud.docx", b"pole kuskil")
    _page("p2", "Teemata leht")
    loose_files.store(
        body=BytesBody(b"teemata fail"),
        filename="vana memo.txt",
        mime_type="text/plain",
        folder="Muud teemad/Maksud",
        batch="proov",
    )
    return SimpleNamespace(administrator=administrator, first=first, second=second)
