"""An overdue step is «Vajab sekkumist» whatever planned step is dated before it."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from app.matters.my_work import VIEW_ATTENTION, build_portfolio
from app.workflow.enums import ActionStatus
from tests import factories

pytestmark = pytest.mark.django_db


def _step(matter, days: int, status: str, text: str) -> None:
    factories.NextActionFactory(
        matter=matter,
        responsible=matter.owner,
        status=status,
        text=text,
        target_date=timezone.localdate() + timedelta(days=days),
    )


def test_an_earlier_planned_step_does_not_hide_the_overdue_one(specialist) -> None:
    late = factories.MatterFactory(owner=specialist, title="Hiline")
    _step(late, -9, ActionStatus.PLANNED, "Plaanitud")
    _step(late, -4, ActionStatus.OPEN, "Praegune")
    calm = factories.MatterFactory(owner=specialist, title="Rahulik")
    _step(calm, 3, ActionStatus.PLANNED, "Varasem")
    _step(calm, 6, ActionStatus.OPEN, "Hilisem")

    portfolio = build_portfolio(
        specialist, specialist, today=timezone.localdate(), items=[], view=VIEW_ATTENTION
    )

    assert [(row.matter.title, row.action.text) for row in portfolio.rows if row.action] == [
        ("Hiline", "Praegune")
    ]
    others = {row.matter.title: row.action for row in portfolio.all_rows}
    assert others["Rahulik"].text == "Varasem"
