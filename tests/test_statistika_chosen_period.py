# ruff: noqa: F811 - the shared `pinned_today` fixture is imported to be used as an argument
"""«Vali periood» on every Statistika tab, and one period set (KO 18.12.2026, ADR 0261).

A span of days travels as one ``periood`` value; inside it a figure counted by
a Teema's register year counts it by the day it arrived, and the register link
behind the figure opens exactly those Teemad.
"""

from __future__ import annotations

from datetime import date
from urllib.parse import parse_qs, urlparse

import pytest
from django.test import RequestFactory
from django.urls import reverse

from app.matters.models import Matter
from app.reporting import context as ctx
from app.reporting import opinion_stats
from app.reporting.opinion_views import reporting_period
from app.reporting.selectors.base import in_reporting_year, register_url, visible_matters
from tests.test_statistika_filter_scope import _register_ids, pinned_today  # noqa: F401

TODAY = date(2026, 12, 18)


def test_the_quick_set_is_the_same_on_every_tab():
    keys = [period.key for period in ctx.period_options(TODAY)]
    assert keys == [
        ctx.PERIOD_CURRENT,
        ctx.PERIOD_TWELVE_MONTHS,
        ctx.PERIOD_LAST_FIVE,
        ctx.PERIOD_ALL,
    ]


def test_twelve_months_end_today():
    period = ctx.parse_period(ctx.PERIOD_TWELVE_MONTHS, TODAY)
    assert (period.start_date, period.end_date) == (date(2025, 12, 19), TODAY)
    # 29 February has no equal a year earlier.
    leap = ctx.parse_period(ctx.PERIOD_TWELVE_MONTHS, date(2028, 2, 29))
    assert leap.start_date == date(2027, 3, 1)


def test_an_older_link_to_last_year_still_reads():
    period = ctx.parse_period(ctx.PERIOD_PREVIOUS, TODAY)
    assert (period.start_year, period.end_year) == (2025, 2025)


@pytest.mark.parametrize(
    ("raw", "first", "last"),
    [
        ("2026-01-01..2026-03-31", date(2026, 1, 1), date(2026, 3, 31)),
        ("1.1.2026..31.3.2026", date(2026, 1, 1), date(2026, 3, 31)),
        ("2026-02-03..2026-02-03", date(2026, 2, 3), date(2026, 2, 3)),
        # The wrong way round reads the right way round.
        ("2026-03-31..2026-01-01", date(2026, 1, 1), date(2026, 3, 31)),
    ],
)
def test_a_span_of_days_reads(raw, first, last):
    period = ctx.parse_period(raw, TODAY)
    assert period.is_day_range
    assert (period.start_date, period.end_date) == (first, last)
    assert period.key == f"{first.isoformat()}..{last.isoformat()}"
    assert period.contains_day(last) and not period.contains_day(date(2026, 4, 1))


@pytest.mark.parametrize(
    "raw",
    ["2026-02-30..2026-03-01", "0001-01-01..2026-01-01", "..", "a..b"],
)
def test_an_unreadable_span_is_the_default(raw):
    assert ctx.parse_period(raw, TODAY).key == ctx.DEFAULT_PERIOD


def test_the_form_submits_two_days_that_become_one_value():
    request = RequestFactory().get(
        "/statistika/teemad/", {"periood": "vali", "alates": "2026-01-01", "kuni": "2026-03-31"}
    )
    request.user = None
    period = ctx._requested_period(request.GET, TODAY)
    assert period.key == "2026-01-01..2026-03-31"


@pytest.mark.parametrize(
    ("period", "carried"),
    [
        (opinion_stats.rolling_period("12", TODAY), ctx.PERIOD_TWELVE_MONTHS),
        (
            opinion_stats.custom_period(date(2026, 1, 1), date(2026, 3, 31)),
            "2026-01-01..2026-03-31",
        ),
        (opinion_stats.custom_period(date(2025, 1, 1), date(2025, 12, 31)), "2025"),
        (opinion_stats.rolling_period("3", TODAY), ""),
    ],
)
def test_ulevaade_hands_its_span_to_the_other_tabs(period, carried):
    assert reporting_period(period, TODAY) == carried


@pytest.mark.django_db
def test_a_span_of_days_counts_teemad_by_arrival_and_the_link_opens_them(
    client, world, pinned_today, reporting_context
):
    viewer = world.head
    first, last = date(world.today.year, 1, 1), date(world.today.year, 3, 31)
    context = reporting_context(viewer, period=f"{first.isoformat()}..{last.isoformat()}")

    counted = set(in_reporting_year(visible_matters(context), context).values_list("pk", flat=True))
    arrived = set(
        visible_matters(context)
        .filter(received_date__gte=first, received_date__lte=last)
        .values_list("pk", flat=True)
    )
    assert counted, "the world has no Teema arriving in the first quarter"
    assert counted == arrived

    url = register_url(context)
    query = parse_qs(urlparse(url).query)
    assert "aasta" not in query
    assert query["saabus_alates"] == [f"1.1.{first.year}"]
    assert query["saabus_kuni"] == [f"31.3.{last.year}"]
    client.force_login(viewer)
    assert _register_ids(client, url) == counted


@pytest.mark.django_db
def test_whole_years_still_count_by_register_year(world, reporting_context):
    context = reporting_context(world.head, period=str(world.today.year))
    counted = set(in_reporting_year(visible_matters(context), context).values_list("pk", flat=True))
    by_year = set(
        Matter.objects.filter(pk__in=visible_matters(context))
        .filter(reporting_year=world.today.year)
        .values_list("pk", flat=True)
    )
    assert counted <= by_year


@pytest.mark.django_db
@pytest.mark.parametrize("tab", ["overview", "matters", "activity"])
def test_every_tab_offers_vali_periood_and_keeps_the_span(client, world, pinned_today, tab):
    client.force_login(world.head)
    response = client.get(
        reverse(f"reporting:{tab}"),
        {
            "periood": "vali",
            "alates": "2026-01-01",
            "kuni": "2026-03-31",
            "vastutaja": world.sandra.pk,
        },
    )
    assert response.status_code == 200
    body = response.content.decode()
    assert response.context["reporting"].period.key == "2026-01-01..2026-03-31"
    assert 'name="alates"' in body and 'value="2026-01-01"' in body
    bar = response.context["period_bar"]
    # The form carries the other filters; the period it replaces is not carried twice.
    assert ("vastutaja", str(world.sandra.pk)) in bar.carried
    assert all(name != "periood" for name, _ in bar.carried)
    # The chosen span is said once, on «Vali periood», and no quick choice is marked.
    assert bar.chosen_active and bar.chosen_label == "1.1.2026–31.3.2026"
    # The date fields offer the register's years up to today, as on Ülevaade.
    assert bar.max_day == world.today and bar.min_day is not None and bar.min_day.month == 1
    assert not any(choice.active for choice in bar.quick)
    # The tab strip carries the span to the other tabs and to Ülevaade.
    links = {tab["key"]: tab["url"] for tab in response.context["tab_links"]}
    assert "periood=2026-01-01..2026-03-31" in links["teemad"]
    assert "alates=2026-01-01" in links["arvamused"] and "kuni=2026-03-31" in links["arvamused"]
