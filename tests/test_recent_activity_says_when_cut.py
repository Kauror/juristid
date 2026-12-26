"""«Viimased tegevused» says it is cut whenever older acts were left out."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from app.matters import recent_activity
from app.matters.recent_activity import build_recent_activity
from tests import factories

pytestmark = pytest.mark.django_db


def _entries(matter, count: int) -> None:
    now = timezone.now() - timedelta(days=1)
    for number in range(count):
        factories.EntryFactory(
            matter=matter, author=matter.owner, occurred_at=now - timedelta(days=number)
        )


def test_a_source_read_to_its_limit_is_said_even_when_its_records_group(
    specialist, monkeypatch
) -> None:
    matter = factories.MatterFactory(owner=specialist)
    _entries(matter, 7)
    real = recent_activity._rows
    monkeypatch.setattr(
        recent_activity, "_rows", lambda facts, **options: real(facts, **options)[:3]
    )

    feed = build_recent_activity(specialist, specialist, limit=5)

    assert feed.at_cap
    assert feed.limit == len(feed.rows) == 3


def test_a_list_that_holds_everything_is_not_called_cut(specialist) -> None:
    matter = factories.MatterFactory(owner=specialist)
    _entries(matter, 4)

    whole = build_recent_activity(specialist, specialist)
    exact = build_recent_activity(specialist, specialist, limit=len(whole.rows))

    assert not whole.at_cap
    assert not exact.at_cap
    assert build_recent_activity(specialist, specialist, limit=3).at_cap
