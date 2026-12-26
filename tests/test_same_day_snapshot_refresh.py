"""A second picture of one day replaces that day's first, and leaves every other day alone."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from app.matters.models import Matter
from app.reporting.models import OperationalMatterSnapshot
from app.reporting.selectors import snapshots
from app.reporting.selectors.snapshots import capture
from app.workflow.enums import Disposition

pytestmark = pytest.mark.django_db


def _rows() -> dict:
    """Every column of every row, per day."""
    days: dict = {}
    for row in OperationalMatterSnapshot.objects.order_by("pk").values():
        days.setdefault(row["snapshot_date"], {})[row["matter_id"]] = row
    return days


def _close(matter: Matter) -> None:
    Matter.objects.filter(pk=matter.pk).update(
        is_open=False, closed_at=timezone.now(), disposition=Disposition.COMPLETED
    )


@pytest.fixture
def three_days(world):
    today = timezone.localdate()
    days = [today - timedelta(days=1), today, today + timedelta(days=1)]
    for day in days:
        capture(on=day)
    return days


def test_a_teema_closed_or_deleted_since_leaves_only_todays_picture(world, three_days):
    yesterday, today, tomorrow = three_days
    before = _rows()
    assert {len(rows) for rows in before.values()} == {6}
    _close(world.native_future)
    Matter.objects.filter(pk=world.native_quiet.pk).update(deleted_at=timezone.now())

    assert capture() == (0, 4)

    after = _rows()
    gone = {world.native_future.pk, world.native_quiet.pk}
    assert before[today].keys() - after[today].keys() == gone
    assert after[yesterday] == before[yesterday]
    assert after[tomorrow] == before[tomorrow]


def test_a_day_named_by_hand_loses_no_row(world, three_days):
    yesterday, today, tomorrow = three_days
    before = _rows()
    _close(world.native_future)

    for day in (yesterday, tomorrow):
        capture(on=day)

    after = _rows()
    assert {day: rows.keys() for day, rows in after.items()} == {
        day: rows.keys() for day, rows in before.items()
    }
    assert after[today] == before[today]


def test_an_empty_portfolio_empties_only_today(world, three_days):
    yesterday, today, tomorrow = three_days
    before = _rows()
    for matter in snapshots.snapshot_population():
        _close(matter)

    assert capture() == (0, 0)

    after = _rows()
    assert today not in after
    assert after == {day: before[day] for day in (yesterday, tomorrow)}


def test_a_picture_that_fails_changes_nothing(world, three_days, monkeypatch):
    before = _rows()
    _close(world.native_future)

    write = OperationalMatterSnapshot.objects.update_or_create
    calls = []

    def fails_late(**kwargs):
        calls.append(kwargs)
        if len(calls) == 3:
            raise RuntimeError("stopped")
        return write(**kwargs)

    monkeypatch.setattr(OperationalMatterSnapshot.objects, "update_or_create", fails_late)
    with pytest.raises(RuntimeError, match="stopped"):
        capture()
    assert _rows() == before
