"""«Kuupäev» on a Teema whose next step is planned: that step's date, shown and sorted."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from app.matters import register_dates
from app.matters.selectors import matter_list_queryset
from app.workflow.enums import ActionStatus
from tests import factories

pytestmark = pytest.mark.django_db


def _in(days: int):
    return timezone.localdate() + timedelta(days=days)


def _planned(matter, days: int):
    return factories.NextActionFactory(
        matter=matter,
        status=ActionStatus.PLANNED,
        target_date=_in(days),
    )


def test_the_planned_step_dates_the_row_and_its_place(client, specialist) -> None:
    early = factories.MatterFactory(title="Esimene", response_deadline=_in(3))
    planned = factories.MatterFactory(title="Teine", response_deadline=_in(40))
    _planned(planned, 9)
    _planned(planned, 5)
    with_milestone = factories.MatterFactory(title="Kolmas")
    _planned(with_milestone, 7)
    factories.ImportantDateFactory(
        matter=with_milestone, date_value=_in(1), period_end=_in(1), title="Lugemine"
    )
    undated_open = factories.MatterFactory(title="Neljas", response_deadline=_in(20))
    factories.NextActionFactory(matter=undated_open, target_date=None)
    _planned(undated_open, 2)
    nothing = factories.MatterFactory(title="Viies")
    client.force_login(specialist)

    page = client.get(reverse("matters:matter_list"), {"jarjestus": "kuupaev_asc"}).context["page"]

    assert [
        (matter.title, reading.value if (reading := register_dates.register_date(matter)) else None)
        for matter in page.object_list
    ] == [
        (early.title, _in(3)),
        (planned.title, _in(5)),
        (with_milestone.title, _in(7)),
        (undated_open.title, _in(20)),
        (nothing.title, None),
    ]
    rows = register_dates.annotate_display_date(matter_list_queryset(specialist), specialist)
    for row in rows:
        read = register_dates.register_date(row)
        assert (read.value if read else None) == getattr(row, register_dates.DISPLAY_DATE), (
            row.title
        )
