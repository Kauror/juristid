"""A long scan gives the night back to the other files, and is still read in the end."""

from __future__ import annotations

import datetime as dt
import time

import pytest
from django.conf import settings
from django.utils import timezone

from app.core import nightly_schedule
from app.documents.enums import ExtractionState
from app.documents.extraction import isolation, orchestrator
from app.documents.extraction.errors import ExtractionFailed
from app.documents.management.commands import nightly_read_documents as step
from app.documents.models import DocumentVersion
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


def test_the_short_try_is_not_repeated_on_a_busy_night(scans, monkeypatch) -> None:
    long, _, tries, _ = scans
    _night(monkeypatch, FULL - 60)
    tries.clear()

    counts = _night(monkeypatch, FULL - 60)

    assert tries == []
    assert counts["pending_left"] == 1 and counts["stopped"] == step.DEADLINE
    assert counts["status"] == step.OK
    long.refresh_from_db()
    assert long.extraction_state == ExtractionState.PENDING


def _put_back(version, days: int) -> None:
    note = orchestrator.put_back_note(timezone.now() - dt.timedelta(days=days))
    DocumentVersion.objects.filter(pk=version.pk).update(
        extraction_note=note, extraction_attempts=1
    )


def test_one_that_has_waited_a_week_goes_first_with_the_full_limit(
    scans, normal_matter, capture_evidence, monkeypatch
) -> None:
    long, _, tries, _ = scans
    # Two are overdue: the one that waited longest goes first, the other after the new file.
    other = capture_evidence(normal_matter, corpus.text_pdf(["Teine"]), "teine.pdf", PDF)
    _put_back(long, 9)
    _put_back(other, 8)
    counts = _night(monkeypatch, FULL + 60)
    assert tries == [("pikk.pdf", None), ("kiri.pdf", step.FIRST_SECONDS), ("teine.pdf", None)]
    assert counts["done"] == 3


def test_one_that_has_waited_less_than_a_week_goes_last(scans, monkeypatch) -> None:
    long, _, tries, _ = scans
    _put_back(long, 6)
    _night(monkeypatch, FULL + 60)
    assert tries == [("kiri.pdf", step.FIRST_SECONDS), ("pikk.pdf", None)]


def test_a_file_the_reader_was_away_for_gets_its_ordinary_first_try(scans, monkeypatch) -> None:
    long, _, tries, _ = scans
    with monkeypatch.context() as away:

        def unavailable(parser, source, *, budget="batch", wall_seconds=None):
            raise isolation.ParserUnavailable("away")

        away.setattr(orchestrator, "parse_isolated", unavailable)
        assert _night(monkeypatch, FULL + 60)["stopped"] == step.PARSER
    long.refresh_from_db()
    assert (long.extraction_attempts, long.extraction_note) == (1, "")

    _night(monkeypatch, FULL + 60)
    # In its own place, the smallest first, and with the short limit.
    assert tries[:2] == [("pikk.pdf", step.FIRST_SECONDS), ("kiri.pdf", step.FIRST_SECONDS)]


def test_a_put_back_file_stays_one_when_the_reader_is_away(scans, monkeypatch) -> None:
    long, _, tries, _ = scans
    _put_back(long, 9)
    long.refresh_from_db()
    note = long.extraction_note
    with monkeypatch.context() as away:

        def unavailable(parser, source, *, budget="batch", wall_seconds=None):
            raise isolation.ParserUnavailable("away")

        away.setattr(orchestrator, "parse_isolated", unavailable)
        _night(monkeypatch, FULL + 60)
    long.refresh_from_db()
    assert long.extraction_note == note
    _night(monkeypatch, FULL + 60)
    assert tries[0] == ("pikk.pdf", None)
    long.refresh_from_db()
    assert not orchestrator.was_put_back(long)  # read, and the mark is gone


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
