"""Saving a Teema's earlier positions and deleting the Teema they quote take turns (ADR 0165 §5).

Two real sessions each time. Whichever comes first, the deleted Teema's passage is not in
the other Teema's answer afterwards, and neither session fails.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from app.ai_helpers import past_positions
from app.ai_helpers.enums import ListingState
from app.ai_helpers.models import PastPositions
from app.matters import deletion
from app.matters.models import Matter
from tests import factories
from tests.test_cross_matter_write_skew import _deletion_first, _writer_first
from tests.test_evidence_concurrency import Runner

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


def _finding(matter: Matter) -> dict[str, Any]:
    return {
        "submission": str(matter.pk),
        "matter": str(matter.pk),
        "why": "Sama seadus.",
        "quote": "Koda ei toeta uut tasu.",
        "fingerprint": str(matter.pk).replace("-", "").ljust(64, "0"),
    }


def _save(matter: Matter, *found: Matter) -> PastPositions:
    return past_positions._save(
        matter,
        "a" * 64,
        asked=True,
        status=ListingState.DONE,
        items=[_finding(earlier) for earlier in found],
    )


def _quoted(matter: Matter) -> list[str]:
    return [item["matter"] for item in PastPositions.objects.get(matter=matter).items]


def _teemad(count: int) -> list[Matter]:
    owner = factories.DepartmentHeadFactory()
    return [factories.MatterFactory(owner=owner) for _ in range(count)]


@pytest.mark.parametrize("doomed_is_newer", [True, False])
@pytest.mark.parametrize("order", [_deletion_first, _writer_first])
def test_an_answer_saved_during_the_deletion_keeps_nothing_of_it(
    monkeypatch, order, doomed_is_newer
):
    first, other, last = _teemad(3)
    doomed, current = (last, first) if doomed_is_newer else (first, last)

    def write() -> None:
        _save(current, doomed, other)

    if order is _deletion_first:
        errors = _deletion_first(monkeypatch, doomed, write)
    else:
        errors = _writer_first(doomed, write)

    assert errors == (None, None)
    assert Matter.all_objects.get(pk=doomed.pk).deleted_at is not None
    assert _quoted(current) == [str(other.pk)]


def test_two_teemad_that_quote_each_other_are_deleted_at_once(monkeypatch):
    one, two = _teemad(2)
    _save(one, two)
    _save(two, one)
    # Both deletions have removed their own rows before either goes on, if nothing makes
    # one of them wait earlier.
    together = threading.Barrier(2)
    real = deletion.forget_matter

    def forget(matter_id: Any) -> Any:
        try:
            together.wait(timeout=3)
        except threading.BrokenBarrierError:
            pass
        return real(matter_id)

    monkeypatch.setattr(deletion, "forget_matter", forget)

    runs = [
        Runner(
            lambda teema=teema: deletion.delete_matter(
                matter=Matter.objects.get(pk=teema.pk), actor=teema.owner
            )
        ).start()
        for teema in (one, two)
    ]

    assert [run.join() for run in runs] == [None, None]
    assert Matter.objects.filter(pk__in=[one.pk, two.pk]).count() == 0
    assert not PastPositions.objects.exists()
