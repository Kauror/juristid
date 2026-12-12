"""A-03: Statistika rounds a figure one way everywhere it shows it.

The audit found a median of 18.5 days as «19 p» in the tile (Django's
``floatformat``, half up) and «18 p» in the tables below it (Python's
``round``, half to even) for the same Teemad, and 12.5 % / 62.5 % shown as
12 % / 62 %. One rule now: a half rounds up, in the label only. The exact
value stays where it is kept (the summary's median, a trend's bar value).

No database: the same hand-built lists as `test_opinion_stats`.
"""

from __future__ import annotations

from datetime import date

import pytest

from app.reporting import opinion_stats as stats
from app.reporting.rounding import one_decimal, percent, whole
from tests.test_opinion_stats import TODAY, sent, topic

# -- the rule ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "shown"),
    [(18.5, 19), (19.5, 20), (12.5, 13), (62.5, 63), (0, 0), (0.0, 0), (18.4, 18), (20, 20)],
)
def test_a_half_rounds_up_not_to_the_even_neighbour(value, shown):
    assert whole(value) == shown


@pytest.mark.parametrize(
    ("part", "total", "shown"),
    [(1, 8, 13), (5, 8, 63), (0, 5, 0), (5, 5, 100), (1, 3, 33), (2, 3, 67)],
)
def test_a_share_is_worked_out_exactly_and_a_half_rounds_up(part, total, shown):
    assert percent(part, total) == shown


def test_a_share_of_nothing_is_the_callers_to_name():
    with pytest.raises(ValueError, match="positive total"):
        percent(0, 0)


def test_one_decimal_rounds_a_half_up_too():
    assert one_decimal(62.25) == "62.3"
    assert one_decimal(12.5) == "12.5"
    assert one_decimal(0) == "0.0"


# -- the same population, read by the tile and by a table ----------------------------

PERIOD = stats.rolling_period("12", TODAY)


def _eighteen_and_a_half():
    """Two Teemad of one act type, given 18 and 19 days: the median is 18.5."""
    matters = [topic(1, received=date(2026, 3, 1)), topic(2, received=date(2026, 4, 1))]
    deadlines = {1: date(2026, 3, 19), 2: date(2026, 4, 20)}
    return matters, deadlines


def test_the_tile_keeps_the_exact_median_and_the_table_shows_it_rounded_up():
    matters, deadlines = _eighteen_and_a_half()

    tile = stats.summary([], matters, deadlines, PERIOD)
    (row,) = stats.by_instrument([], matters, deadlines, PERIOD)

    # The exact figure stays exact; the template's floatformat:0 shows it as 19.
    assert tile.days_given == 18.5
    # The table's label is the same 19, not Python's half-to-even 18.
    assert row.days_given == 19


def test_one_on_time_opinion_of_eight_reads_13_percent_on_the_tile_and_in_the_table():
    matters = [topic(n, received=date(2026, 3, 1)) for n in range(1, 9)]
    facts = [
        sent(matter, date(2026, 5, 1), deadline=date(2026, 6, 1) if n == 0 else date(2026, 4, 1))
        for n, matter in enumerate(matters)
    ]

    tile = stats.summary(facts, matters, {}, PERIOD)
    (row,) = stats.by_instrument(facts, matters, {}, PERIOD)

    assert (tile.on_time, tile.with_deadline) == (1, 8)
    assert tile.on_time_share == 13
    assert row.on_time_share == 13


def test_five_sent_of_eight_reads_63_percent():
    decided = stats.Decisions(sent=5, declined=3)

    assert decided.sent_share == 63


def test_nothing_to_measure_stays_empty_rather_than_zero():
    matters = [topic(1, received=date(2026, 3, 1))]

    tile = stats.summary([], matters, {}, PERIOD)
    (row,) = stats.by_instrument([], matters, {}, PERIOD)

    assert tile.days_given is None
    assert tile.on_time_share is None
    assert row.days_given is None
    assert row.on_time_share is None
    assert stats.Decisions(sent=0, declined=0).sent_share is None


def test_a_trend_keeps_the_exact_median_and_labels_it_rounded_up():
    matters, deadlines = _eighteen_and_a_half()

    found = stats.trends([], matters, deadlines, first=2026, last=2026, today=TODAY)
    (bar,) = {trend.key: trend for trend in found}["days"].bars

    assert bar.value == 18.5
    assert bar.text == "19"
    assert bar.title.startswith("2026: mediaan 19 päeva, keskmine 19 päeva")
