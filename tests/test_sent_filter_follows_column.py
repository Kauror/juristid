"""«Arvamus saadetud»: the ``saadetud_*`` window finds the days the column prints (ADR 0200 §3)."""

from __future__ import annotations

import datetime as dt

import pytest
from django.http import QueryDict
from django.utils import timezone

from app.legacy_import.current_state import (
    CurrentRegisterState,
    OpinionSentState,
    RegisterCurrency,
)
from app.matters.enums import ResponseAnswerKind, ResponseDeadlineOutcome
from app.matters.models import Matter, MatterResponseDeadline
from app.matters.register_columns import _later_sends
from app.matters.register_filters import apply_child_windows
from tests import factories

pytestmark = pytest.mark.django_db

DAY = dt.date(2026, 11, 20)


def _register_row(matter, **values):
    reference = factories.MatterSourceReferenceFactory(matter=matter)
    return CurrentRegisterState.objects.create(
        matter=matter,
        source_reference=reference,
        source_snapshot_sha256="1" * 64,
        source_sheet="2026",
        source_row_number=reference.source_row_number,
        opinion_sent_recorded=True,
        observed_at=timezone.now(),
        **{
            "currency": RegisterCurrency.CURRENT,
            "opinion_sent_state": OpinionSentState.DATE,
            "opinion_sent_date": DAY,
            **values,
        },
    )


def _answered_in_writing(matter, **values):
    return MatterResponseDeadline.objects.create(
        matter=matter,
        deadline=DAY,
        ended_at=timezone.now(),
        **{
            "outcome": ResponseDeadlineOutcome.ANSWERED,
            "answer_kind": ResponseAnswerKind.WRITTEN,
            "answered_on": DAY,
            **values,
        },
    )


def _found(user, start: str, end: str) -> set:
    params = QueryDict(f"saadetud_alates={start}&saadetud_kuni={end}")
    return set(apply_child_windows(Matter.objects.all(), user, params)[0])


@pytest.mark.parametrize("record", [_register_row, _answered_in_writing])
def test_a_day_the_column_prints_is_in_the_window(specialist, record):
    matter = factories.MatterFactory(owner=specialist)
    factories.MatterFactory(owner=specialist)
    record(matter)
    printed: dict = {}
    _later_sends(printed, [matter.pk])

    assert printed == {matter.pk: DAY}
    assert _found(specialist, "20.11.2026", "20.11.2026") == {matter}
    assert _found(specialist, "21.11.2026", "30.11.2026") == set()
    assert _found(specialist, "1.11.2026", "19.11.2026") == set()


def test_a_mark_without_a_day_is_in_no_window(specialist):
    matter = factories.MatterFactory(owner=specialist)
    _register_row(
        matter, opinion_sent_state=OpinionSentState.RECORDED_OTHER, opinion_sent_date=None
    )

    assert _found(specialist, "1.1.2000", "31.12.2030") == set()


def test_a_request_answered_otherwise_is_in_no_window(specialist):
    matter = factories.MatterFactory(owner=specialist)
    _answered_in_writing(
        matter, outcome=ResponseDeadlineOutcome.NOT_ANSWERING, answer_kind="", answered_on=None
    )

    assert _found(specialist, "1.1.2000", "31.12.2030") == set()
