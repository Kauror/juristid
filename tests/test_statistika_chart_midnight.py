"""A-35: a chart downloaded just after Tallinn's midnight carries Tallinn's date.

The container runs on UTC, so between 00:00 and 02:00 (winter) or 03:00
(summer) Tallinn time the UTC day is still yesterday. The download route has
always handed the renderer `timezone.localtime().date()`; this pins that down
through the route in both seasons, and pins the renderer's own fallback (no
date handed in) to Tallinn's day as well.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from app.reporting import chart_svg
from app.reporting.opinion_views import figures, panels

pytestmark = pytest.mark.django_db

UTC = dt.UTC

#: 00:30 in Tallinn, still the previous day in UTC.
WINTER = dt.datetime(2026, 1, 15, 22, 30, tzinfo=UTC)  # EET, UTC+2 → 16.01 00:30
SUMMER = dt.datetime(2026, 7, 15, 21, 30, tzinfo=UTC)  # EEST, UTC+3 → 16.07 00:30


def _stamp(text: str) -> str:
    _, _, after = text.partition("koostatud ")
    return after[:10]


@pytest.fixture
def at(monkeypatch):
    def freeze(moment: dt.datetime) -> None:
        monkeypatch.setattr("django.utils.timezone.now", lambda: moment)

    return freeze


@pytest.mark.parametrize(
    ("moment", "tallinn_day"),
    [(WINTER, "16.01.2026"), (SUMMER, "16.07.2026")],
    ids=["winter", "summer"],
)
def test_the_download_route_dates_the_chart_by_tallinns_day(
    client, specialist, at, moment, tallinn_day
):
    at(moment)
    assert timezone.localdate() != moment.date()  # the case this test is about
    client.force_login(specialist)

    response = client.get(reverse("reporting:chart_svg", args=["kuud"]))

    assert response.status_code == 200
    assert _stamp(response.content.decode()) == tallinn_day


@pytest.mark.parametrize(
    ("moment", "tallinn_day"),
    [(WINTER, "16.01.2026"), (SUMMER, "16.07.2026")],
    ids=["winter", "summer"],
)
def test_the_renderers_own_fallback_is_tallinns_day_too(
    client, specialist, at, moment, tallinn_day
):
    at(moment)
    client.force_login(specialist)
    request = client.get(reverse("reporting:dashboard")).wsgi_request

    svg = chart_svg.render(panels(figures(request))["kuud"])

    assert _stamp(svg) == tallinn_day
