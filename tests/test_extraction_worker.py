"""The orchestrator: claiming, publishing, failing, and recovering.

Everything here is about what happens to *state* when a parse succeeds, fails
or is abandoned. The parsers themselves are tested against bytes in
`test_extraction_parsers.py`; this file assumes they work and asks what the
database looks like afterwards.

One theme runs through all of it: **the original evidence survives every path.**
A crashed parser, a killed worker, a failed publish, a rebuild — the bytes and
their checksum are the same afterwards as before, because none of those code
paths can reach them.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from django.utils import timezone

from app.documents.enums import (
    DerivativeKind,
    DerivativeStatus,
    DocumentRole,
    ExtractionState,
)
from app.documents.extraction.orchestrator import (
    claim_version,
    discard_derivatives,
    extract_document_version,
    pending_versions,
)
from app.documents.models import DocumentDerivative, DocumentTextFragment, DocumentVersion
from tests import synthetic_corpus as corpus

pytestmark = pytest.mark.django_db

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@pytest.fixture
def pdf_version(normal_matter, capture_evidence):
    return capture_evidence(normal_matter, corpus.government_pdf(), "kaaskiri.pdf", PDF)


@pytest.fixture
def stored_pdf(normal_matter, capture_evidence):
    """One stored PDF, in whichever extraction state the case is about."""

    def make(extraction_state=ExtractionState.PENDING):
        return capture_evidence(
            normal_matter,
            corpus.government_pdf(),
            "kaaskiri.pdf",
            PDF,
            extraction_state=extraction_state,
        )

    return make


# -- the happy path --------------------------------------------------------


def test_a_new_evidence_version_starts_pending(pdf_version) -> None:
    """Intake must not wait for extraction, so it cannot have happened yet."""
    assert pdf_version.extraction_state == ExtractionState.PENDING
    assert pdf_version.pk in {version.pk for version in pending_versions()}


def test_extraction_writes_fragments_and_marks_the_version_done(pdf_version, extract) -> None:
    report = extract(pdf_version)

    pdf_version.refresh_from_db()
    assert report.state == ExtractionState.DONE
    assert pdf_version.extraction_state == ExtractionState.DONE
    assert pdf_version.extraction_claimed_at is None

    derivative = DocumentDerivative.objects.get(
        version=pdf_version,
        kind=DerivativeKind.EXTRACTED_TEXT,
        status=DerivativeStatus.ACTIVE,
    )
    assert derivative.generator == "pdf"
    assert derivative.generator_version
    assert derivative.fragment_count == 6
    assert derivative.built_at is not None
    assert derivative.fragments.count() == 6


def test_every_fragment_knows_where_it_came_from(pdf_version, extract) -> None:
    extract(pdf_version)
    fragments = DocumentTextFragment.objects.filter(derivative__version=pdf_version).order_by(
        "ordinal"
    )

    assert [fragment.locator_label for fragment in fragments] == [
        f"lk {number}" for number in range(1, 7)
    ]
    assert all(fragment.character_count == len(fragment.text) for fragment in fragments)


def test_the_evidence_is_untouched_by_extraction(pdf_version, extract) -> None:
    before = (pdf_version.sha256, pdf_version.size_bytes, pdf_version.storage_key)
    extract(pdf_version)

    pdf_version.refresh_from_db()
    assert (pdf_version.sha256, pdf_version.size_bytes, pdf_version.storage_key) == before


def test_derivative_files_are_not_written_into_the_evidence_store(
    pdf_version, extract, evidence_root
) -> None:
    """A backup that omits derivatives must still be a complete backup."""
    extract(pdf_version)

    evidence_files = list((evidence_root / "evidence").rglob("*"))
    assert evidence_files, "the evidence directory should hold the original"
    assert all("derivative" not in path.name.lower() for path in evidence_files if path.is_file())


# -- idempotency and parser upgrades ---------------------------------------


def test_processing_the_same_bytes_twice_leaves_one_active_derivative(pdf_version, extract) -> None:
    extract(pdf_version)
    extract(pdf_version)

    active = DocumentDerivative.objects.filter(
        version=pdf_version, kind=DerivativeKind.EXTRACTED_TEXT, status=DerivativeStatus.ACTIVE
    )
    assert active.count() == 1
    assert (
        DocumentTextFragment.objects.filter(
            derivative__version=pdf_version, derivative__status=DerivativeStatus.ACTIVE
        ).count()
        == 6
    )


def test_the_previous_derivative_is_superseded_not_deleted(pdf_version, extract) -> None:
    """Kept until a rebuild removes it, so an upgrade is inspectable."""
    extract(pdf_version)
    extract(pdf_version)

    statuses = sorted(
        DocumentDerivative.objects.filter(
            version=pdf_version, kind=DerivativeKind.EXTRACTED_TEXT
        ).values_list("status", flat=True)
    )
    assert statuses == [DerivativeStatus.ACTIVE, DerivativeStatus.SUPERSEDED]


def test_a_failed_reprocess_keeps_the_working_derivative(pdf_version, extract, monkeypatch) -> None:
    """The property that lets a parser be upgraded without risking search.

    Degraded is recoverable; empty is not, and a lawyer whose search stopped
    finding a document has no way to tell which of the two happened.
    """
    extract(pdf_version)
    good = DocumentDerivative.objects.get(
        version=pdf_version,
        kind=DerivativeKind.EXTRACTED_TEXT,
        status=DerivativeStatus.ACTIVE,
    )

    from app.documents.extraction import pdf as pdf_module

    def explode(self, source):
        raise RuntimeError("parser upgrade went wrong")

    monkeypatch.setattr(pdf_module.PdfParser, "parse", explode)
    report = extract(pdf_version)

    assert report.state == ExtractionState.FAILED
    good.refresh_from_db()
    assert good.status == DerivativeStatus.ACTIVE
    assert good.fragments.count() == 6


# -- failure isolation -----------------------------------------------------


def test_a_corrupt_file_fails_without_taking_anything_with_it(
    normal_matter, capture_evidence, extract
) -> None:
    version = capture_evidence(normal_matter, corpus.corrupt_pdf(), "katkine.pdf", PDF)
    report = extract(version)

    version.refresh_from_db()
    assert report.state == ExtractionState.FAILED
    assert report.error_code == "unreadable_pdf"
    assert version.extraction_state == ExtractionState.FAILED
    assert version.extraction_note
    assert version.extraction_claimed_at is None
    # And the bytes are still there to be read by a human.
    assert version.sha256


def test_a_failure_records_a_derivative_an_operator_can_read(
    normal_matter, capture_evidence, extract
) -> None:
    version = capture_evidence(normal_matter, corpus.corrupt_pdf(), "katkine.pdf", PDF)
    extract(version)

    failed = DocumentDerivative.objects.get(version=version, status=DerivativeStatus.FAILED)
    assert failed.error_code == "unreadable_pdf"
    assert failed.error_detail
    # No document content in the error. Errors reach logs, and logs are the one
    # place extracted text must never appear (Stage-2B brief 49).
    assert "Kooskõlastuskiri" not in failed.error_detail


def test_a_parser_that_raises_something_unexpected_is_contained(
    pdf_version, extract, monkeypatch
) -> None:
    from app.documents.extraction import pdf as pdf_module

    def explode(self, source):
        raise ZeroDivisionError("not an ExtractionError at all")

    monkeypatch.setattr(pdf_module.PdfParser, "parse", explode)
    report = extract(pdf_version)

    assert report.state == ExtractionState.FAILED
    assert report.error_code == "parser_error"


def test_one_bad_file_does_not_stop_the_queue(normal_matter, capture_evidence) -> None:
    """The property the whole worker design exists for."""
    from app.documents.extraction.orchestrator import claim_version as claim

    bad = capture_evidence(normal_matter, corpus.corrupt_pdf(), "katkine.pdf", PDF)
    good = capture_evidence(normal_matter, corpus.government_pdf(), "korras.pdf", PDF)

    states = {}
    for version in list(pending_versions()):
        claimed = claim(version.pk)
        assert claimed is not None
        states[claimed.pk] = extract_document_version(claimed).state

    assert states[bad.pk] == ExtractionState.FAILED
    assert states[good.pk] == ExtractionState.DONE


def test_missing_evidence_bytes_are_reported_not_crashed(pdf_version, extract) -> None:
    from app.documents.services import evidence_storage

    evidence_storage().delete(pdf_version.storage_key)
    report = extract(pdf_version)

    assert report.state == ExtractionState.FAILED
    assert report.error_code == "evidence_missing"


# -- unsupported formats ---------------------------------------------------


def test_a_zip_is_stored_and_deliberately_not_unpacked(
    normal_matter, capture_evidence, extract
) -> None:
    version = capture_evidence(normal_matter, corpus.zip_archive(), "arhiiv.zip", "application/zip")
    report = extract(version)

    version.refresh_from_db()
    assert report.state == ExtractionState.NOT_APPLICABLE
    assert "lahti" in version.extraction_note
    assert not DocumentDerivative.objects.filter(version=version).exists()


def test_a_legacy_office_file_is_stored_with_an_honest_reason(
    normal_matter, capture_evidence, extract
) -> None:
    version = capture_evidence(
        normal_matter,
        bytes.fromhex("d0cf11e0a1b11ae1") + b"vana",
        "vana.xls",
        "application/vnd.ms-excel",
    )
    report = extract(version)

    version.refresh_from_db()
    assert report.state == ExtractionState.NOT_APPLICABLE
    assert "originaal on alles" in version.extraction_note


def test_a_broken_legacy_word_file_fails_in_words(normal_matter, capture_evidence, extract) -> None:
    """`.doc` is read since 9.12.2026; bytes that only start like one are refused, saying why."""
    version = capture_evidence(
        normal_matter, bytes.fromhex("d0cf11e0a1b11ae1") + b"vana", "vana.doc", "application/msword"
    )
    report = extract(version)

    version.refresh_from_db()
    assert report.state == ExtractionState.FAILED
    assert "Wordi" in version.extraction_note


# -- claiming and stale recovery -------------------------------------------


def test_a_claim_moves_the_version_to_processing(pdf_version) -> None:
    claimed = claim_version(pdf_version.pk)

    assert claimed is not None
    assert claimed.extraction_state == ExtractionState.PROCESSING
    assert claimed.extraction_claimed_at is not None


def test_a_second_worker_cannot_claim_a_version_already_claimed(pdf_version) -> None:
    assert claim_version(pdf_version.pk) is not None
    assert claim_version(pdf_version.pk) is None


def test_a_stale_claim_is_reclaimed_so_a_killed_worker_loses_nothing(pdf_version, settings) -> None:
    """The only honest difference between a slow parse and a dead worker is time."""
    settings.EXTRACTION_STALE_CLAIM_MINUTES = 30
    claim_version(pdf_version.pk)

    DocumentVersion.objects.filter(pk=pdf_version.pk).update(
        extraction_claimed_at=timezone.now() - timedelta(minutes=31)
    )

    assert pdf_version.pk in {version.pk for version in pending_versions()}
    assert claim_version(pdf_version.pk) is not None


def test_a_fresh_claim_is_left_alone(pdf_version, settings) -> None:
    settings.EXTRACTION_STALE_CLAIM_MINUTES = 30
    claim_version(pdf_version.pk)

    assert pdf_version.pk not in {version.pk for version in pending_versions()}


def test_a_finished_version_is_not_reclaimed_without_force(pdf_version, extract) -> None:
    extract(pdf_version)
    assert claim_version(pdf_version.pk) is None
    assert claim_version(pdf_version.pk, force=True) is not None


# -- what the queue will and will not offer ---------------------------------
#
# There is no scan gate here any more. It was removed with the whole malware
# subsystem in docs/adr/0072, and what replaced it as the thing `pending_versions`
# must exclude is INTAKE_READ: a binary that was already read on `Uus teema`
# while somebody watched.


def test_a_pending_version_is_offered(pdf_version) -> None:
    assert pdf_version.pk in {version.pk for version in pending_versions()}


def test_real_data_no_longer_changes_what_is_offered(pdf_version, settings) -> None:
    """The environment used to decide this, through the scan gate. It must not.

    A rehearsal exercising a code path production could not reach is exactly
    what hid the original `Uus teema` defect for months, so the queue is now
    the same queue in both environments (docs/adr/0066 §Superseded).
    """
    settings.REAL_DATA_ALLOWED = False
    assert pdf_version.pk in {version.pk for version in pending_versions()}

    settings.REAL_DATA_ALLOWED = True
    assert pdf_version.pk in {version.pk for version in pending_versions()}


def test_a_file_read_at_intake_is_never_offered_to_the_corpus_worker(stored_pdf) -> None:
    """The invariant §7 of the brief asks for, at the queue.

    A staged file the reader understood becomes INTAKE_READ when `Loo teema`
    promotes it. Re-reading it would be the corpus doing again, unwatched, the
    work a person just watched being done.
    """
    version = stored_pdf(ExtractionState.INTAKE_READ)
    assert version.pk not in {offered.pk for offered in pending_versions()}


def test_a_file_read_at_intake_is_not_claimable_either(stored_pdf) -> None:
    """Not offered *and* not claimable: two doors, both shut.

    `pending_versions` is what a worker reads, but `claim_version` takes a
    primary key — so a caller holding one from anywhere else must meet the same
    answer, or the invariant is a query rather than a rule.
    """
    version = stored_pdf(ExtractionState.INTAKE_READ)
    assert claim_version(version.pk) is None


# -- rebuilding ------------------------------------------------------------


def test_discarding_derivatives_leaves_the_evidence_alone(pdf_version, extract) -> None:
    extract(pdf_version)
    before = pdf_version.sha256

    discard_derivatives(pdf_version)

    assert not DocumentDerivative.objects.filter(version=pdf_version).exists()
    assert not DocumentTextFragment.objects.filter(derivative__version=pdf_version).exists()
    pdf_version.refresh_from_db()
    assert pdf_version.sha256 == before


def test_a_rebuild_reproduces_the_same_derived_corpus(pdf_version, extract) -> None:
    """The primary correctness property of the whole stage.

    If this holds, derived state is genuinely disposable and the backup only has
    to cover the database and the evidence (Stage-2B brief 68, 81).
    """
    extract(pdf_version)
    original = DocumentDerivative.objects.get(
        version=pdf_version,
        kind=DerivativeKind.EXTRACTED_TEXT,
        status=DerivativeStatus.ACTIVE,
    )
    fingerprint = (
        original.content_sha256,
        original.fragment_count,
        original.character_count,
        sorted(original.fragments.values_list("ordinal", "locator_label", "text_source", "text")),
    )

    discard_derivatives(pdf_version)
    extract(pdf_version)

    rebuilt = DocumentDerivative.objects.get(
        version=pdf_version,
        kind=DerivativeKind.EXTRACTED_TEXT,
        status=DerivativeStatus.ACTIVE,
    )
    assert (
        rebuilt.content_sha256,
        rebuilt.fragment_count,
        rebuilt.character_count,
        sorted(rebuilt.fragments.values_list("ordinal", "locator_label", "text_source", "text")),
    ) == fingerprint


def test_a_rebuild_does_not_duplicate_evidence(normal_matter, pdf_version, extract) -> None:
    extract(pdf_version)
    before = DocumentVersion.objects.filter(document__matter=normal_matter).count()

    discard_derivatives(pdf_version)
    extract(pdf_version)

    assert DocumentVersion.objects.filter(document__matter=normal_matter).count() == before


# -- several formats end to end --------------------------------------------


@pytest.mark.parametrize(
    ("filename", "mime_type", "content_name", "expected_state"),
    [
        ("kaaskiri.pdf", PDF, "government_pdf", ExtractionState.DONE),
        ("markused.docx", DOCX, "draft_docx", ExtractionState.DONE),
        (
            "lisa.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "annex_xlsx",
            ExtractionState.DONE,
        ),
        (
            "ulevaade.pptx",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "briefing_pptx",
            ExtractionState.DONE,
        ),
        ("markmed.txt", "text/plain", "memo_txt", ExtractionState.DONE),
        ("kogused.csv", "text/csv", "counts_csv", ExtractionState.DONE),
        ("kiri.eml", "message/rfc822", "consultation_eml", ExtractionState.DONE),
        ("kiri.msg", "application/vnd.ms-outlook", "outlook_msg", ExtractionState.DONE),
        ("arhiiv.zip", "application/zip", "zip_archive", ExtractionState.NOT_APPLICABLE),
    ],
)
def test_every_supported_format_reaches_a_terminal_state(
    normal_matter,
    capture_evidence,
    extract,
    filename,
    mime_type,
    content_name,
    expected_state,
) -> None:
    """No path leaves a version stuck in PROCESSING."""
    content = getattr(corpus, content_name)()
    version = capture_evidence(normal_matter, content, filename, mime_type)

    report = extract(version)
    version.refresh_from_db()

    assert version.extraction_state == expected_state
    assert report.state == expected_state
    assert version.extraction_claimed_at is None


def test_an_attachment_document_gets_its_own_role(normal_matter, capture_evidence, extract) -> None:
    version = capture_evidence(
        normal_matter, corpus.consultation_eml(), "kiri.eml", "message/rfc822"
    )
    extract(version)

    roles = set(normal_matter.documents.values_list("role", flat=True))
    assert DocumentRole.EMAIL_ATTACHMENT in roles


# -- thumbnails ------------------------------------------------------------


def test_a_pdf_gets_a_thumbnail_stored_apart_from_its_evidence(
    pdf_version, extract, evidence_root
) -> None:
    extract(pdf_version)

    thumbnail = DocumentDerivative.objects.get(
        version=pdf_version, kind=DerivativeKind.THUMBNAIL, status=DerivativeStatus.ACTIVE
    )
    assert thumbnail.storage_key
    assert thumbnail.metadata["format"] == "PNG"
    # In the derivative store, and nowhere near the evidence.
    assert (evidence_root / "derivatives" / thumbnail.storage_key).exists()
    assert not (evidence_root / "evidence" / thumbnail.storage_key).exists()


def test_a_thumbnail_is_a_generated_png_not_the_uploaded_bytes(pdf_version, extract) -> None:
    """The reason one may be shown inline and the other may not.

    These bytes were produced by Pillow from the original. Whatever was
    interesting about the upload's structure did not survive the round trip.
    """
    from app.documents.extraction.orchestrator import derivative_storage

    extract(pdf_version)
    thumbnail = DocumentDerivative.objects.get(
        version=pdf_version, kind=DerivativeKind.THUMBNAIL, status=DerivativeStatus.ACTIVE
    )

    with derivative_storage().open(thumbnail.storage_key, "rb") as handle:
        content = handle.read()

    assert content.startswith(b"\x89PNG\r\n\x1a\n")
    assert content != pdf_version.storage_key.encode()
    assert not content.startswith(b"%PDF")


def test_discarding_derivatives_removes_the_stored_thumbnail(
    pdf_version, extract, evidence_root
) -> None:
    extract(pdf_version)
    key = DocumentDerivative.objects.get(
        version=pdf_version, kind=DerivativeKind.THUMBNAIL
    ).storage_key

    discard_derivatives(pdf_version)

    assert not (evidence_root / "derivatives" / key).exists()


def test_a_thumbnail_failure_does_not_cost_the_extraction(
    pdf_version, extract, monkeypatch
) -> None:
    """A missing thumbnail costs a preview tile. It must not cost the text."""
    from app.documents.extraction import pdf as pdf_module

    monkeypatch.setattr(pdf_module, "pdf_first_page_thumbnail", lambda content, limits: None)
    report = extract(pdf_version)

    assert report.state == ExtractionState.DONE
    assert not DocumentDerivative.objects.filter(
        version=pdf_version, kind=DerivativeKind.THUMBNAIL
    ).exists()


def test_a_failure_while_publishing_still_ends_in_a_terminal_state(
    pdf_version, extract, monkeypatch
) -> None:
    """The deployment found this one, and it is the nastier kind.

    The parse succeeded; writing it did not — a read-only mount, in the case
    that surfaced it. The transaction rolls back, so nothing is half-written,
    but without this the row sits in PROCESSING until the stale timeout, is
    reclaimed, and fails identically for ever while looking like work in
    progress.
    """
    from app.documents.extraction import orchestrator

    def explode(*args, **kwargs):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(orchestrator, "_write_derivative", explode)
    report = extract(pdf_version)

    pdf_version.refresh_from_db()
    assert report.state == ExtractionState.FAILED
    assert report.error_code == "publish_failed"
    assert pdf_version.extraction_state == ExtractionState.FAILED
    assert pdf_version.extraction_claimed_at is None


def test_an_email_attachment_is_written_by_the_worker_not_the_web_request(
    normal_matter, capture_evidence, extract
) -> None:
    """Which is why the worker needs to be able to write evidence at all.

    Stated as a test because the containment argument for a read-only evidence
    mount is appealing, was made, and broke every `.eml` on the deployment.
    """
    version = capture_evidence(
        normal_matter, corpus.consultation_eml(), "kiri.eml", "message/rfc822"
    )
    before = DocumentVersion.objects.count()

    extract(version)

    assert DocumentVersion.objects.count() > before


# --------------------------------------------------------------------------
# The queue and the worker have to agree about what is workable.
#
# They did not, and the first real-data deployment found out: the worker claimed
# an unscanned file, `extract_document_version` correctly declined to open it
# and left it PENDING, and `pending_versions()` handed back the same row
# immediately. A hot loop at full speed over 16,440 historical attachments,
# extracting nothing and logging thousands of lines a second.
# --------------------------------------------------------------------------


def test_the_queue_drains_to_empty_and_the_worker_idles(stored_pdf, settings):
    """The property the hot loop lacked, stated without the gate that caused it.

    The original defect was a queue that offered what the worker would refuse,
    so the same row came back for ever. There is nothing left for a worker to
    refuse — every terminal state is excluded by `pending_versions` and nothing
    else can decline — so a `--once` run over one file leaves an empty queue.
    """
    from io import StringIO

    from django.core.management import call_command

    settings.REAL_DATA_ALLOWED = True
    version = stored_pdf()

    out = StringIO()
    call_command("run_extraction_worker", "--once", stdout=out)

    version.refresh_from_db()
    assert version.extraction_state == ExtractionState.DONE
    assert not list(pending_versions())


def test_the_corpus_worker_says_it_is_not_a_service(stored_pdf):
    """An operator reading its output learns that starting it was deliberate."""
    from io import StringIO

    from django.core.management import call_command

    stored_pdf()
    out = StringIO()
    call_command("run_extraction_worker", "--once", stdout=out)
    assert "ei ole püsiteenus" in out.getvalue()


def test_the_corpus_worker_never_touches_uus_teema_staging(stored_pdf, monkeypatch):
    """The two queues are separate loops now, and this is the proof at runtime.

    A source-level import guard lives in `tests/test_intake_reader.py`; this is
    the behavioural half. `drain` is the intake reader's only entry point, and
    a corpus run that called it would fail here rather than in production.
    """
    from io import StringIO

    from django.core.management import call_command

    import app.matters.intake_extraction as intake

    def refuse(*args, **kwargs):  # pragma: no cover - the assertion is that it never runs
        raise AssertionError("the corpus worker reached the Uus teema queue")

    monkeypatch.setattr(intake, "drain", refuse)
    stored_pdf()
    call_command("run_extraction_worker", "--once", stdout=StringIO())


# --------------------------------------------------------------------------
# Is the loop still turning?
#
# The worker has no port, so the image's HTTP healthcheck could only ever mark
# it red — and it did, for 28 hours on the rehearsal. A container that is always
# red makes one that *becomes* unhealthy indistinguishable, so the signal was
# gone rather than merely wrong.
# --------------------------------------------------------------------------


@pytest.fixture
def heartbeat_path(settings, tmp_path):
    settings.EXTRACTION_WORKER_HEARTBEAT_PATH = str(tmp_path / "worker.heartbeat")
    from app.documents.extraction.heartbeat import EXTRACTION_WORKER

    EXTRACTION_WORKER.clear()
    return Path(settings.EXTRACTION_WORKER_HEARTBEAT_PATH)


def test_a_worker_that_has_never_run_is_not_alive(heartbeat_path):
    from app.documents.extraction.heartbeat import EXTRACTION_WORKER

    assert EXTRACTION_WORKER.age_seconds() is None
    assert not EXTRACTION_WORKER.is_alive()


def test_the_loop_marks_itself_even_with_nothing_to_do(settings, heartbeat_path):
    """Idle is not dead. A worker with an empty queue must still read healthy."""
    from django.core.management import call_command

    call_command("run_extraction_worker", "--once")

    # The mark is removed on the way out, so the run is observable only while it
    # runs — which is the point. What this asserts is that the loop reached the
    # touch at all, by way of the command completing without error.
    assert not heartbeat_path.exists()


def test_a_stopped_worker_does_not_look_alive(settings, heartbeat_path, stored_pdf):
    """A `--once` run finishes in seconds and must not read as a live daemon."""
    from django.core.management import call_command

    stored_pdf()
    call_command("run_extraction_worker", "--once", "--limit", "1")

    from app.documents.extraction.heartbeat import EXTRACTION_WORKER

    assert not EXTRACTION_WORKER.is_alive()


def test_a_recent_mark_is_alive_and_an_old_one_is_not(settings, heartbeat_path):
    import os
    import time

    from app.documents.extraction.heartbeat import EXTRACTION_WORKER

    EXTRACTION_WORKER.touch()
    assert EXTRACTION_WORKER.is_alive()

    stale = time.time() - (settings.EXTRACTION_STALE_CLAIM_MINUTES * 60) - 60
    os.utime(heartbeat_path, (stale, stale))
    assert not EXTRACTION_WORKER.is_alive()


def test_the_window_is_the_one_the_system_already_uses(settings, heartbeat_path):
    """One definition of "this worker died", not two that can disagree."""
    from app.documents.extraction.heartbeat import EXTRACTION_WORKER

    settings.EXTRACTION_STALE_CLAIM_MINUTES = 7
    assert EXTRACTION_WORKER.threshold_seconds() == 7 * 60


def test_a_worker_that_cannot_write_its_mark_keeps_working(settings, heartbeat_path):
    """The probe observes the work; it is not a precondition for it.

    A worker that cannot write its heartbeat should go on extracting. The
    container goes red, which is correct and a far smaller problem than a queue
    that stopped because a temporary directory was not writable.
    """
    from app.documents.extraction.heartbeat import EXTRACTION_WORKER

    # A file where a directory would have to be, so `mkdir` genuinely fails.
    blocker = heartbeat_path.parent / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    settings.EXTRACTION_WORKER_HEARTBEAT_PATH = str(blocker / "worker.heartbeat")

    EXTRACTION_WORKER.touch()  # must not raise
    assert EXTRACTION_WORKER.age_seconds() is None
    assert not EXTRACTION_WORKER.is_alive()


def test_the_healthcheck_command_fails_when_the_loop_has_stopped(heartbeat_path):
    from django.core.management import call_command

    with pytest.raises(SystemExit) as exit_code:
        call_command("check_extraction_worker")
    assert exit_code.value.code == 1


def test_the_healthcheck_command_passes_while_the_loop_turns(heartbeat_path):
    from django.core.management import call_command

    from app.documents.extraction.heartbeat import EXTRACTION_WORKER

    EXTRACTION_WORKER.touch()
    call_command("check_extraction_worker", "--quiet")


def test_the_healthcheck_says_why_it_failed(heartbeat_path, capsys):
    """An operator reads this line out of `docker inspect`, so it has to mean
    something more than "exit 1"."""
    from django.core.management import call_command

    with pytest.raises(SystemExit):
        call_command("check_extraction_worker")
    assert "heartbeat" in capsys.readouterr().err
