"""A dated period is read by its last day, and an estimate is named as one."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from app.matters import calendar as cal
from app.matters import week_overview as wo
from app.matters import work_items as wi
from app.workflow.enums import DatePrecision
from tests import factories

FRIDAY = dt.date(2026, 11, 20)


@pytest.mark.django_db
def test_a_running_quarter_is_not_owed_this_week(specialist) -> None:
    def step(title: str, day: dt.date, precision: str) -> None:
        factories.NextActionFactory(
            matter=factories.MatterFactory(owner=specialist, title=title),
            responsible=specialist,
            target_date=day,
            date_precision=precision,
        )

    step("Kvartal", dt.date(2026, 10, 1), DatePrecision.QUARTER)
    step("Möödunud kuu", dt.date(2026, 10, 1), DatePrecision.MONTH)
    step("Reede", FRIDAY, DatePrecision.EXACT)
    ctx = wo.make_ctx(specialist, wo.SELF, specialist, FRIDAY)

    records = wo.outstanding_recs(ctx, wi.work_items(specialist, today=FRIDAY))

    assert {record.matter.title: record.day for record in records} == {
        "Möödunud kuu": dt.date(2026, 10, 31),
        "Reede": FRIDAY,
    }
    # The month is shown as the month, never as its last day.
    assert {record.matter.title: record.period for record in records} == {
        "Möödunud kuu": "oktoober 2026",
        "Reede": "",
    }
    page = render_to_string("matters/week_records.html", {"rows": records})
    assert "oktoober 2026" in page and "31.10.2026" not in page
    assert "20.11.2026" in page


@pytest.mark.parametrize(
    ("prefix", "estimate"),
    [
        (cal.ESTIMATE_KEY_PREFIX, True),
        (cal.ROADMAP_ESTIMATE_KEY_PREFIX, True),
        ("EFFECTIVE_DATE:", False),
    ],
)
def test_both_kinds_of_estimate_are_counted_as_estimates(prefix, estimate) -> None:
    event = SimpleNamespace(key=f"{prefix}1")
    assert cal.CalendarEvent.is_estimate.fget(event) is estimate
