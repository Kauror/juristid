"""A clean answer is asked for again at night, once the virus signatures have moved on."""

from __future__ import annotations

import datetime as dt

import pytest
from django.utils import timezone

from app.documents import file_scan
from app.documents.models import FileScan
from app.documents.scan_models import FileScanDecision, FileScanState
from tests.test_file_scan import BAD, _scan, add, clamd, switched_on  # noqa: F401 (fixtures)

pytestmark = pytest.mark.django_db

NEWER = "ClamAV 1.5.5/28260/Mon Feb 01 06:28:08 2027"


@pytest.fixture
def night(monkeypatch):
    """The hours for it are now."""
    hour = timezone.localtime().hour
    monkeypatch.setattr(file_scan, "RECHECK_HOURS", range(hour, 24))


@pytest.fixture
def old_answer(switched_on, add):  # noqa: F811
    """A file called clean ``days`` ago, by the signatures of that day."""

    def make(content: bytes, days: int = 31):
        version = add(content, f"{content.decode()}.pdf")
        file_scan.run_turn()
        then = timezone.now() - dt.timedelta(days=days)
        FileScan.objects.filter(sha256=version.sha256).update(
            state=FileScanState.CLEAN, scanned_at=then, created_at=then, updated_at=then
        )
        return version

    return make


def test_a_file_the_old_signatures_did_not_know_is_found_and_locked(
    switched_on,  # noqa: F811
    old_answer,
    night,
) -> None:
    version = old_answer(BAD)
    assert not file_scan.is_locked(version)
    switched_on.version = NEWER

    turn = file_scan.run_turn(limit=1)

    assert (turn.examined, turn.found) == (1, 1)
    assert file_scan.is_locked(version)
    scan = _scan(version)
    assert scan.engine.endswith("/28260") and scan.decision == FileScanDecision.NONE
    # Locked, it is not asked about again.
    assert file_scan.run_turn(limit=1).examined == 0
    assert file_scan.is_locked(version)


def test_a_clean_file_gets_a_new_date_and_is_left_alone_until_the_next_month(
    switched_on,  # noqa: F811
    old_answer,
    night,
) -> None:
    version = old_answer(b"puhas")
    switched_on.version = NEWER
    assert file_scan.run_turn(limit=1).examined == 1
    assert timezone.now() - _scan(version).scanned_at < dt.timedelta(minutes=5)
    assert file_scan.run_turn(limit=1).examined == 0


def test_a_new_file_goes_first(switched_on, old_answer, add, night) -> None:  # noqa: F811
    old_answer(b"vana")
    add(b"uus", "uus.pdf")
    switched_on.version = NEWER
    switched_on.received.clear()
    file_scan.run_turn(limit=1)
    assert switched_on.received == [b"uus"]
    file_scan.run_turn(limit=1)
    assert switched_on.received == [b"uus", b"vana"]


def test_not_by_day_not_by_the_same_signatures_and_not_too_many(
    switched_on,  # noqa: F811
    old_answer,
    night,
    monkeypatch,
) -> None:
    for content in (b"esimene", b"teine", b"kolmas"):
        old_answer(content)
    old_answer(b"hiljutine", days=5)
    assert file_scan.run_turn(limit=1).examined == 0  # the same signatures
    switched_on.version = NEWER
    with monkeypatch.context() as day:
        day.setattr(file_scan, "RECHECK_HOURS", range(0))
        assert file_scan.run_turn(limit=1).examined == 0
    monkeypatch.setattr(file_scan, "RECHECK_FILES", 2)
    assert [file_scan.run_turn(limit=1).examined for _ in range(4)] == [1, 1, 0, 0]


@pytest.mark.parametrize("reply", ["", "stream: Heuristics.Limits.Exceeded.MaxScanTime FOUND"])
def test_a_try_without_an_answer_keeps_the_old_one_and_lets_the_others_by(
    switched_on,  # noqa: F811
    old_answer,
    night,
    reply,
) -> None:
    bad, good = old_answer(b"tujukas", days=40), old_answer(b"puhas")
    switched_on.version = NEWER
    switched_on.answer = lambda body: reply if body == b"tujukas" else "stream: OK"
    before = _scan(bad).scanned_at

    assert [file_scan.run_turn(limit=1).examined for _ in range(3)] == [1, 1, 0]

    assert (_scan(bad).state, _scan(bad).scanned_at) == (FileScanState.CLEAN, before)
    assert _scan(good).scanned_at > before
