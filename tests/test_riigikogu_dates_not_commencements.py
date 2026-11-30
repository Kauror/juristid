"""A Riigikogu date on a Teema is informational, never a commencement (CODE-09).

ADR 0225 §3 puts the parliamentary kinds — RK_OPINION_REQUEST,
RK_AMENDMENTS_DEADLINE, RK_COMMITTEE_SITTING — in
`INFORMATIONAL_IMPORTANT_DATE_KINDS`, so they are never work. That set also fed
the three commencement presentations, so an opinion deadline taken onto a Teema
appeared under *Jõustumised* in the calendar, in the rail's «Muuda» list of
expected commencements, and in the MCP commencement reader's ``informational``
list as a «planned or estimated commencement». The commencement presentations
now read `COMMENCEMENT_ESTIMATE_KINDS`; the work model keeps reading the
informational set. Synthetic data only.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.http import QueryDict
from django.urls import reverse

from app.intelligence.enums import (
    COMMENCEMENT_ESTIMATE_KINDS,
    INFORMATIONAL_IMPORTANT_DATE_KINDS,
    PARLIAMENTARY_IMPORTANT_DATE_KINDS,
    ImportantDateKind,
    is_informational_milestone,
)
from app.intelligence.services import add_important_date
from app.matters import calendar as cal
from app.matters import work_items as wi
from app.mcp_server import readers
from tests import factories
from tests.test_rail_step_date import _file

pytestmark = pytest.mark.django_db

TODAY = date(2026, 10, 27)
DAY = date(2026, 11, 3)
RK_KINDS = sorted(PARLIAMENTARY_IMPORTANT_DATE_KINDS)
ESTIMATED = ImportantDateKind.ESTIMATED_COMMENCEMENT


def _add(matter, day, kind, title):
    return add_important_date(
        matter=matter, title=title, date_value=day, period_end=day, kind=kind, actor=matter.owner
    )


def _calendar(user):
    return cal.build_calendar(
        user,
        user,
        params=QueryDict(mutable=True),
        today=TODAY,
        query_for=lambda changes: "?" + "&".join(f"{k}={v}" for k, v in changes.items() if v),
    )


def test_the_commencement_kinds_are_the_planned_and_estimated_ones_only():
    assert COMMENCEMENT_ESTIMATE_KINDS == {
        ImportantDateKind.PLANNED_COMMENCEMENT.value,
        ImportantDateKind.ESTIMATED_COMMENCEMENT.value,
    }
    assert COMMENCEMENT_ESTIMATE_KINDS < INFORMATIONAL_IMPORTANT_DATE_KINDS
    assert not COMMENCEMENT_ESTIMATE_KINDS & PARLIAMENTARY_IMPORTANT_DATE_KINDS


@pytest.mark.parametrize("kind", RK_KINDS)
def test_a_riigikogu_date_is_no_estimate_in_the_calendar(specialist, kind):
    matter = factories.MatterFactory(owner=specialist)
    rk = _add(matter, DAY, kind, "Riigikogu arvamuse tähtaeg")
    estimate = _add(matter, DAY, ESTIMATED, "Eeldatav jõustumine")

    events = _calendar(specialist).events
    commencements = {e.key for e in events if e.category == cal.CATEGORY_COMMENCEMENT}

    assert f"{cal.ESTIMATE_KEY_PREFIX}{estimate.pk}" in commencements
    assert f"{cal.ESTIMATE_KEY_PREFIX}{rk.pk}" not in commencements
    assert not any(e.text == "Riigikogu arvamuse tähtaeg" for e in events)


@pytest.mark.parametrize("kind", RK_KINDS)
def test_a_riigikogu_date_stays_out_of_the_work_model(specialist, kind):
    matter = factories.MatterFactory(owner=specialist)
    rk = _add(matter, TODAY + timedelta(days=5), kind, "Komisjoni istung")

    assert is_informational_milestone(kind)
    assert rk not in set(wi.important_deadlines(specialist))
    assert rk in set(wi.active_milestones(specialist))


@pytest.mark.parametrize("kind", RK_KINDS)
def test_a_riigikogu_date_is_not_offered_as_an_expected_commencement_in_muuda(
    signed_in, specialist, kind
):
    matter = _file(specialist)
    rk = _add(matter, DAY, kind, "Muudatusettepanekute tähtaeg")
    estimate = _add(matter, DAY, ESTIMATED, "Eeldatav jõustumine")

    response = signed_in.get(reverse("matters:timeline_steps", kwargs={"pk": matter.pk}))

    assert response.status_code == 200
    html = response.content.decode()
    assert f'id="kulg-eemalda-{estimate.pk}"' in html
    assert f'id="kulg-eemalda-{rk.pk}"' not in html


def test_the_mcp_commencement_reader_lists_no_riigikogu_date(specialist, settings):
    """Shape unchanged (published connector); only the population narrows."""
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"
    today = readers._today()
    matter = factories.MatterFactory(owner=specialist)
    planned = factories.ImportantDateFactory(
        matter=matter,
        title="Eelnõus kavandatud jõustumine",
        kind=ImportantDateKind.PLANNED_COMMENCEMENT,
        date_value=today + timedelta(days=3),
    )
    for offset, kind in enumerate(RK_KINDS, start=4):
        factories.ImportantDateFactory(
            matter=matter,
            title=f"RK {kind}",
            kind=kind,
            date_value=today + timedelta(days=offset),
        )

    answer = readers.upcoming_commencements(specialist)

    assert [item["title"] for item in answer["informational"]] == [planned.title]
    assert answer["informational_total"] == 1
    assert answer["informational_has_more"] is False
    assert set(answer) >= {
        "commencements",
        "informational",
        "informational_note",
        "informational_total",
        "informational_has_more",
    }
