"""The instants a year-sensitive surface is run at (audit r99 CODE-12).

Time travel to the New Year found four tests that passed only because the suite
did not run in the first days of January, and one product defect: on 1 January
the Statistika rail linked an inverted «jõustunud» window. A rule that changes
at a boundary is tested by choosing the boundary (tests/conftest.py, `today`),
so these are the boundaries, each pinned through `timezone.now` — the clock
`timezone.localdate()` and every view read — the way the rest of the suite pins
it (`monkeypatch.setattr(timezone, "now", ...)`).

Each case is (UTC instant, the Tallinn day it is). The day is written out by
hand rather than computed, so a mistake in the zone arithmetic cannot agree with
itself.
"""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

TALLINN = ZoneInfo("Europe/Tallinn")

#: Winter time is UTC+2, so 22:00Z on 31 December is midnight in Tallinn.
YEAR_BOUNDARIES = [
    pytest.param(
        dt.datetime(2026, 12, 31, 21, 59, tzinfo=dt.UTC),
        dt.date(2026, 12, 31),
        id="31.12-23.59-tallinn",
    ),
    # The UTC/Tallinn date boundary: still 31 December in UTC, already the new
    # year in Tallinn — the day this application reports in.
    pytest.param(
        dt.datetime(2026, 12, 31, 22, 30, tzinfo=dt.UTC),
        dt.date(2027, 1, 1),
        id="1.1-00.30-tallinn-31.12-utc",
    ),
    pytest.param(
        dt.datetime(2027, 1, 1, 10, 0, tzinfo=dt.UTC),
        dt.date(2027, 1, 1),
        id="1.1",
    ),
    pytest.param(
        dt.datetime(2027, 1, 2, 10, 0, tzinfo=dt.UTC),
        dt.date(2027, 1, 2),
        id="2.1",
    ),
    pytest.param(
        dt.datetime(2028, 2, 29, 10, 0, tzinfo=dt.UTC),
        dt.date(2028, 2, 29),
        id="29.2.2028-leap",
    ),
    pytest.param(
        dt.datetime(2028, 3, 1, 10, 0, tzinfo=dt.UTC),
        dt.date(2028, 3, 1),
        id="1.3.2028-after-leap",
    ),
]


def pin_clock(monkeypatch: pytest.MonkeyPatch, instant: dt.datetime, day: dt.date) -> dt.date:
    """Stop `timezone.now` at ``instant`` and check it is the Tallinn ``day``."""
    monkeypatch.setattr(timezone, "now", lambda: instant)
    assert timezone.localdate() == day, "the case's hand-written day is not its Tallinn day"
    return day
