"""Half percentages and medians round up in the outcome block and the panels' other views."""

from __future__ import annotations

from datetime import date

import pytest
from django.urls import reverse

from app.reporting import opinion_stats, proposal_outcomes, spec_views


@pytest.mark.parametrize(("part", "whole", "shown"), [(1, 8, 13), (1, 40, 3), (5, 8, 63)])
def test_an_outcome_share_rounds_a_half_up(part, whole, shown):
    assert proposal_outcomes._share(part, whole) == shown
    assert proposal_outcomes._share(part, 0) is None


def test_a_median_of_a_half_day_rounds_up_in_the_other_views():
    assert spec_views._whole(18.5) == 19
    assert spec_views._whole(None) is None


def test_a_year_in_other_digits_is_not_a_period():
    today = date(2026, 6, 15)
    assert opinion_stats.parse_period({"periood": "²²²²"}, today).key == "12"
    assert opinion_stats.period_refusal({"periood": "²²²²"}, today)
    assert opinion_stats.parse_period({"periood": "2025"}, today).year == 2025


@pytest.mark.django_db
def test_the_classification_year_filter_reads_ascii_digits_only(client, specialist):
    client.force_login(specialist)
    page = client.get(reverse("reporting:classification"), {"aasta": "²"})
    assert page.status_code == 200
    assert page.context["filters"]["aasta"] == ""
    page = client.get(reverse("reporting:classification"), {"aasta": "2025"})
    assert page.context["filters"]["aasta"] == "2025"
