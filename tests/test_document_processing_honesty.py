"""What a stored file's processing state says is what is true (audit r99 FUNB-05/06/09/10).

* FUNB-05 — corpus extraction is not a deployed service (docs/adr/0072 §3), so a
  file uploaded since then is never read. It used to read «Teksti töötlemine
  ootel» for ever and Haldus counted it as «Ootab töötlemist». Now, while no
  worker's mark is fresh, the document says «Sisu ei loeta automaatselt», that
  its words are not in the search, and Haldus says the processing is paused.
  With a worker running, the waiting wording is still the honest one.
* FUNB-06 — a file that held no text, or an image whose text needs a recognition
  engine that is not installed, is not a reader failure (docs/adr/0239 §1): it is
  shown as what it is and kept out of Haldus's failure count.
* FUNB-09 — the same bytes uploaded again on one Teema are kept, and announced.
* FUNB-10 — a form that arrived without its file says the upload may have broken
  off, not «Vali fail ja roll.».

Nothing here starts a worker or reads a backlog: the heartbeat is set by hand.
"""

from __future__ import annotations

import uuid

import pytest
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from app.documents import preview, processing_health
from app.documents.enums import DerivativeKind, DerivativeStatus, ExtractionState
from app.documents.extraction import heartbeat
from app.documents.models import Document, DocumentDerivative
from app.documents.views import NO_FILE_ARRIVED
from app.haldus import overview
from tests import factories
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified

pytestmark = pytest.mark.django_db

PDF = "application/pdf"


@pytest.fixture
def worker_mark(settings, tmp_path):
    """The corpus worker's heartbeat in this test's directory; not touched = not running."""
    settings.EXTRACTION_WORKER_HEARTBEAT_PATH = str(tmp_path / "extraction-worker.alive")
    return heartbeat.EXTRACTION_WORKER


def _failed(version, code: str) -> None:
    version.extraction_state = ExtractionState.FAILED
    version.extraction_note = f"märkus {code}"
    version.save(update_fields=["extraction_state", "extraction_note"])
    DocumentDerivative.objects.create(
        version=version,
        kind=DerivativeKind.EXTRACTED_TEXT,
        generator="test",
        status=DerivativeStatus.FAILED,
        error_code=code,
        error_detail=f"märkus {code}",
        built_at=timezone.now(),
    )


def _detail(client, version) -> str:
    response = client.get(reverse("documents:document_detail", kwargs={"pk": version.document_id}))
    assert response.status_code == 200
    return response.content.decode()


# -- FUNB-05: waiting while nothing will read it -------------------------------------------


def test_a_pending_file_with_no_worker_is_not_called_waiting(
    signed_in, specialist, capture_evidence, worker_mark
):
    matter = factories.MatterFactory(owner=specialist)
    version = capture_evidence(matter, b"%PDF-1.4 sisu", "kiri.pdf", PDF)
    assert version.extraction_state == ExtractionState.PENDING
    body = _detail(signed_in, version)
    assert preview.NOT_READ_AUTOMATICALLY in body
    assert preview.NOT_IN_SEARCH in body
    assert "Teksti töötlemine ootel" not in body


def test_a_pending_file_while_a_worker_runs_is_still_waiting(
    signed_in, specialist, capture_evidence, worker_mark
):
    worker_mark.touch()
    matter = factories.MatterFactory(owner=specialist)
    version = capture_evidence(matter, b"%PDF-1.4 sisu", "kiri.pdf", PDF)
    body = _detail(signed_in, version)
    assert "Teksti töötlemine ootel" in body
    assert preview.NOT_READ_AUTOMATICALLY not in body
    assert preview.NOT_IN_SEARCH in body  # not read yet: its words are not searchable yet


def test_haldus_says_processing_is_paused_and_counts_what_is_not_searchable(
    client, specialist, capture_evidence, worker_mark, settings
):
    apply_admin_gate(settings)
    matter = factories.MatterFactory(owner=specialist)
    capture_evidence(matter, b"%PDF-1.4 sisu", "kiri.pdf", PDF)
    health = processing_health.collect()
    assert health.worker_running is False and health.not_in_search == 1
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    body = client.get(reverse("haldus:processing")).content.decode()
    assert "Töötlemata (automaatne töötlus on peatatud)" in body
    assert "Töötlejat ei käitata</span> (ADR 0072)" in body
    assert "Ootab töötlemist" not in body
    assert "Sisu pole otsingus" in body


# -- FUNB-06: no text is not a failure ------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "label"),
    [
        ("no_text", preview.NO_TEXT_LABEL),
        ("no_text_layer", preview.NO_TEXT_LABEL),
        ("no_recognisable_text", preview.NO_TEXT_LABEL),
        ("ocr_unavailable", preview.OCR_UNAVAILABLE_LABEL),
    ],
)
def test_a_file_without_readable_text_is_not_shown_as_a_failure(
    signed_in, specialist, capture_evidence, worker_mark, code, label
):
    matter = factories.MatterFactory(owner=specialist)
    version = capture_evidence(matter, b"%PDF-1.4 sisu", "skann.pdf", PDF)
    _failed(version, code)
    body = _detail(signed_in, version)
    assert label in body
    assert "Teksti ei õnnestunud eraldada" not in body


def test_a_real_failure_is_still_a_failure(signed_in, specialist, capture_evidence, worker_mark):
    matter = factories.MatterFactory(owner=specialist)
    version = capture_evidence(matter, b"%PDF-1.4 sisu", "katki.pdf", PDF)
    _failed(version, "encrypted_pdf")
    assert "Teksti ei õnnestunud eraldada" in _detail(signed_in, version)


def test_haldus_counts_only_real_failures(specialist, capture_evidence, worker_mark, rf):
    matter = factories.MatterFactory(owner=specialist)
    for code in ("no_text", "no_text_layer", "ocr_unavailable", "parser_timeout"):
        version = capture_evidence(matter, uuid.uuid4().bytes, f"{code}.pdf", PDF)
        _failed(version, code)
    health = processing_health.collect()
    assert health.counts["FAILED"] == 4
    assert (health.no_text, health.ocr_unavailable, health.real_failures) == (2, 1, 1)
    assert sum(health.failures.values()) == 1
    signal = overview._processing(rf.get("/"))
    assert signal.text == "1 ebaõnnestunud."


def test_haldus_signal_is_quiet_when_files_only_lack_text(
    specialist, capture_evidence, worker_mark, rf
):
    matter = factories.MatterFactory(owner=specialist)
    _failed(capture_evidence(matter, b"%PDF-1.4 x", "tühi.pdf", PDF), "no_text")
    assert overview._processing(rf.get("/")).text == "Korras"


def test_an_image_without_words_is_not_counted_as_an_error_on_either_row(
    specialist, capture_evidence, worker_mark, rf
):
    """14.12.2026 (owner): «Dokumentide töötlus» and «Süsteemi seis» named the same
    86 files, 39 of them photos in which recognition found no words."""
    from app.haldus.views import _processing_errors

    matter = factories.MatterFactory(owner=specialist)
    for code in ("no_recognisable_text", "no_recognisable_text", "parser_crashed"):
        _failed(capture_evidence(matter, uuid.uuid4().bytes, f"{uuid.uuid4()}.pdf", PDF), code)
    assert processing_health.collect().real_failures == 1
    assert overview._processing(rf.get("/")).text == "1 ebaõnnestunud."
    assert _processing_errors()["extraction_failed"] == 1


# -- FUNB-09: the same bytes twice -----------------------------------------------------------


def _upload(client, matter, name: str, content: bytes, role: str = "INCOMING_AUTHORITY"):
    response = client.post(
        reverse("documents:upload_evidence", kwargs={"matter_id": matter.pk}),
        {"title": "", "role": role, "upload": SimpleUploadedFile(name, content)},
    )
    return [str(m) for m in get_messages(response.wsgi_request)]


def test_the_same_file_twice_is_kept_and_announced(signed_in, specialist, evidence_root):
    matter = factories.MatterFactory(owner=specialist)
    assert _upload(signed_in, matter, "esimene.pdf", b"%PDF-1.4 samad baidid") == [
        "Dokument on salvestatud."
    ]
    said = _upload(signed_in, matter, "teine.pdf", b"%PDF-1.4 samad baidid")
    # The first upload's message is still in the store (no page read it yet).
    assert said[-2:] == [
        "Dokument on salvestatud.",
        "Sama fail on sellel teemal juba olemas: «esimene.pdf». "
        "Salvestati teine koopia; vajadusel eemalda üks neist.",
    ]
    assert Document.objects.filter(matter=matter).count() == 2


def test_different_bytes_are_not_announced(signed_in, specialist, evidence_root):
    matter = factories.MatterFactory(owner=specialist)
    _upload(signed_in, matter, "esimene.pdf", b"%PDF-1.4 esimene")
    said = _upload(signed_in, matter, "teine.pdf", b"%PDF-1.4 teine")
    assert said[-1] == "Dokument on salvestatud."
    assert not any(line.startswith("Sama fail") for line in said)


def test_the_same_bytes_on_another_teema_are_not_announced(signed_in, specialist, evidence_root):
    first = factories.MatterFactory(owner=specialist)
    second = factories.MatterFactory(owner=specialist)
    _upload(signed_in, first, "kiri.pdf", b"%PDF-1.4 samad")
    said = _upload(signed_in, second, "kiri.pdf", b"%PDF-1.4 samad")
    assert said[-1] == "Dokument on salvestatud."
    assert not any(line.startswith("Sama fail") for line in said)


# -- FUNB-10: the file never arrived ----------------------------------------------------------


def test_a_broken_off_upload_names_the_interruption(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    boundary = "----katkes"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="role"\r\n\r\nINCOMING_AUTHORITY\r\n'
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="upload"; filename="pool.pdf"\r\n'
        "Content-Type: application/pdf\r\n\r\n"
        "%PDF-1.4 only half of the fi"
    ).encode()
    response = signed_in.generic(
        "POST",
        reverse("documents:upload_evidence", kwargs={"matter_id": matter.pk}),
        body,
        content_type=f"multipart/form-data; boundary={boundary}",
    )
    said = [str(m) for m in get_messages(response.wsgi_request)]
    assert said == [NO_FILE_ARRIVED]
    assert not Document.objects.filter(matter=matter).exists()


def test_a_missing_role_asks_for_the_role_only(signed_in, specialist, evidence_root):
    matter = factories.MatterFactory(owner=specialist)
    assert _upload(signed_in, matter, "kiri.pdf", b"%PDF-1.4 x", role="") == ["Vali roll."]


def test_the_same_name_with_other_bytes_is_announced(signed_in, specialist, evidence_root):
    """L-271 (live user test 10.12): a second file of the same name gets a hint."""
    matter = factories.MatterFactory(owner=specialist)
    _upload(signed_in, matter, "kiri.pdf", b"%PDF-1.4 esimene")
    said = _upload(signed_in, matter, "kiri.pdf", b"%PDF-1.4 teine")
    assert said[-1].startswith("Sellel teemal on juba sama nimega dokument: «kiri.pdf»")


def test_the_one_statement_count_matches_the_full_reading(
    specialist, capture_evidence, worker_mark
):
    matter = factories.MatterFactory(owner=specialist)
    for code in (
        "no_recognisable_text",
        "no_text",
        "ocr_unavailable",
        "parser_crashed",
        "publish_failed",
    ):
        _failed(capture_evidence(matter, uuid.uuid4().bytes, f"{uuid.uuid4()}.pdf", PDF), code)
    # A FAILED version with no failed derivative row at all still counts (coordinator review).
    bare = capture_evidence(matter, uuid.uuid4().bytes, f"{uuid.uuid4()}.pdf", PDF)
    bare.extraction_state = ExtractionState.FAILED
    bare.save(update_fields=["extraction_state"])
    assert processing_health.real_failure_count() == processing_health.collect().real_failures == 3
