"""A long scan gives the night back to the other files, and is still read in the end."""

from __future__ import annotations

import time

import pytest
from django.conf import settings

from app.core import nightly_schedule
from app.documents.enums import ExtractionState
from app.documents.extraction import isolation, orchestrator
from app.documents.extraction.errors import ExtractionFailed
from app.documents.management.commands import nightly_read_documents as step
from tests import synthetic_corpus as corpus

pytestmark = pytest.mark.django_db

PDF = "application/pdf"
FULL = float(settings.DOCUMENT_PARSER_BATCH_WALL_SECONDS)


@pytest.fixture
def scans(normal_matter, capture_evidence, monkeypatch):
    """A long scan, the smallest file of all, and an ordinary letter; and who was read when."""
    long = capture_evidence(normal_matter, corpus.text_pdf(["Skaneering"]), "pikk.pdf", PDF)
    letter = capture_evidence(normal_matter, corpus.text_pdf(["Kiri " * 300]), "kiri.pdf", PDF)
    assert long.size_bytes < letter.size_bytes
    tries: list[tuple[str, float | None]] = []
    needs = {"seconds": FULL - 60}

    def parse(parser, source, *, budget="batch", wall_seconds=None):
        tries.append((source.filename, wall_seconds))
        if source.filename == "pikk.pdf" and needs["seconds"] > (wall_seconds or FULL):
            raise ExtractionFailed(isolation.TIMEOUT, "aeg läbi")
        return parser.parse(source)

    monkeypatch.setattr(orchestrator, "parse_isolated", parse)
    return long, letter, tries, needs


def _night(monkeypatch, seconds: float | None) -> dict:
    if seconds is None:
        monkeypatch.delenv(step.STEP_DEADLINE_ENV, raising=False)
    else:
        monkeypatch.setenv(step.STEP_DEADLINE_ENV, f"{time.time() + seconds:.3f}")
    return step.run(limit=0)


def test_a_long_scan_waits_behind_the_others_and_is_read_when_time_is_left(
    scans, monkeypatch
) -> None:
    long, _, tries, _ = scans
    counts = _night(monkeypatch, FULL - 60)
    assert tries == [("pikk.pdf", step.FIRST_SECONDS), ("kiri.pdf", step.FIRST_SECONDS)]
    assert (counts["put_back"], counts["done"], counts["failed_files"]) == (1, 1, 0)
    assert counts["pending_left"] == 1
    long.refresh_from_db()
    assert long.extraction_state == ExtractionState.PENDING

    # The next night has time for it, and does not try the short limit again.
    tries.clear()
    counts = _night(monkeypatch, FULL + 60)
    assert tries == [("pikk.pdf", None)]
    assert counts["done"] == 1 and counts["pending_left"] == 0


def test_a_night_with_time_left_reads_it_the_same_night(scans, monkeypatch) -> None:
    _, _, tries, _ = scans
    counts = _night(monkeypatch, None)
    assert [name for name, _ in tries] == ["pikk.pdf", "kiri.pdf", "pikk.pdf"]
    assert counts["done"] == 2 and counts["pending_left"] == 0


def test_a_scan_longer_than_the_full_limit_is_failed_and_leaves_the_queue(
    scans, monkeypatch
) -> None:
    long, _, _, needs = scans
    needs["seconds"] = FULL + 1
    counts = _night(monkeypatch, None)
    assert counts["failed_files"] == 1 and counts["pending_left"] == 0
    long.refresh_from_db()
    assert long.extraction_state == ExtractionState.FAILED


def test_the_full_limit_fits_into_a_night() -> None:
    """Otherwise a scan that was put back would never be read."""
    grace = 300  # `app.core.nightly_bounded`'s default
    night = nightly_schedule.EXECUTION_BUDGET["documents"].total_seconds() - grace
    assert night - FULL >= 240
