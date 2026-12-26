"""A mistyped year is an unreadable date everywhere, never an error page."""

from __future__ import annotations

from datetime import date

import pytest
from django import forms
from django.urls import reverse

from app.core.dates import impossible_date_message, parse_flexible_date, read_flexible_date
from app.core.widgets import EstonianDateField
from app.workflow.dates import DAY_OUT_OF_RANGE


@pytest.mark.parametrize(
    "typed", ["31.12.9999", "1.1.0001", "9999-12-31", "0001-01-01", "31.12.1989", "1.1.2101"]
)
def test_a_day_outside_the_years_is_not_usable_and_says_the_range(typed) -> None:
    assert read_flexible_date(typed).invalid
    assert parse_flexible_date(typed) is None
    assert impossible_date_message(typed) == DAY_OUT_OF_RANGE


@pytest.mark.parametrize("typed", ["1.1.1990", "31.12.2100"])
def test_the_first_and_last_supported_day_are_read(typed) -> None:
    assert not read_flexible_date(typed).invalid
    assert impossible_date_message(typed) is None


def test_a_date_box_says_the_range_once_and_takes_a_lone_space_as_empty() -> None:
    field = EstonianDateField(required=False)
    with pytest.raises(forms.ValidationError) as refused:
        field.clean("31.12.9999")
    assert refused.value.messages == [DAY_OUT_OF_RANGE]
    assert field.clean(" ") is None
    assert field.clean("7.9.2026") == date(2026, 9, 7)
    with pytest.raises(forms.ValidationError):
        EstonianDateField(required=True).clean(" ")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("route", "params"),
    [
        ("matters:matter_list", {"joustumine": "on", "vaade": "joustumised"}),
        ("matters:matter_list", {"joustumine": "on", "vaade": "kalender"}),
        ("matters:department", {"periood": "vahemik"}),
        ("matters:department_changes", {"periood": "vahemik"}),
    ],
)
@pytest.mark.parametrize("day", ["31.12.9999", "1.1.0001"])
def test_the_pages_answer(client, department_head, route, params, day) -> None:
    client.force_login(department_head)
    address = {
        **params,
        "joustub_alates": "1.1.2026" if day.endswith("9999") else day,
        "joustub_kuni": day,
        "alates": "1.1.2026" if day.endswith("9999") else day,
        "kuni": day,
    }
    assert client.get(reverse(route), address).status_code == 200
