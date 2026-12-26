"""A finished period is compared with the whole one before it, a running one to the same point."""

from __future__ import annotations

from datetime import date

import pytest

from app.matters import stat_periods as sp


@pytest.mark.parametrize(
    ("kind", "day", "before"),
    [
        (sp.MONTH, date(2026, 2, 10), sp.Span(date(2026, 1, 1), date(2026, 1, 31))),
        (sp.MONTH, date(2026, 6, 10), sp.Span(date(2026, 5, 1), date(2026, 5, 31))),
        (sp.QUARTER, date(2026, 2, 10), sp.Span(date(2025, 10, 1), date(2025, 12, 31))),
        (sp.YEAR, date(2025, 5, 1), sp.Span(date(2024, 1, 1), date(2024, 12, 31))),
        (sp.WEEK, date(2026, 11, 4), sp.Span(date(2026, 10, 26), date(2026, 11, 1))),
    ],
)
def test_a_finished_period_meets_the_whole_previous_one(kind, day, before) -> None:
    period = sp.parse({"periood": kind, "algus": day.isoformat()}, date(2026, 12, 26))
    assert period.comparison == before


def test_a_running_month_still_stops_at_the_same_day() -> None:
    period = sp.parse({"periood": sp.MONTH}, date(2026, 6, 10))
    assert period.comparison == sp.Span(date(2026, 5, 1), date(2026, 5, 10))
