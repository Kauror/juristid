# ruff: noqa: F811 - the shared `world` fixture is imported to be used as an argument
"""Ülevaade's panels offer the same views as the other Statistika tabs (KO 18.12.2026).

Each panel keeps the drawing it had as the view it opens with, and its switch
adds the others — a table, bars, a ring, a line — drawn from the spec the page
and its downloads already share (`app.reporting.spec_views`). Nothing is
counted again, so every view holds the spec's own numbers.
"""

from __future__ import annotations

import re

import pytest
from django.urls import reverse

from app.reporting import charts, spec_views
from tests.test_statistika_chart_downloads import frozen_today, world  # noqa: F401

pytestmark = pytest.mark.django_db


def _page(client, query: str = "") -> tuple[str, dict]:
    response = client.get(reverse("reporting:dashboard") + query)
    assert response.status_code == 200
    return response.content.decode(), response.context["panel_views"]


def _panes(body: str, key: str) -> list[tuple[str, bool]]:
    """The panes of one panel, in page order, and whether each is hidden."""
    start = body.index(f'data-statview="{key}"')
    end = body.find("data-statview=", start + 1)
    block = body[start : end if end != -1 else len(body)]
    return [
        (pane, bool(hidden))
        for pane, hidden in re.findall(r'data-statview-pane="(\w+)"( hidden)?', block)
    ]


def test_every_panel_opens_on_its_own_drawing_and_offers_the_others(client, specialist, world):
    client.force_login(specialist)
    body, views = _page(client, "?periood=aasta&aasta=2026")

    expected = {
        "kuud": ("virnas", {"korvuti", "joon", "tabel"}),
        "voog": ("korvuti", {"joon", "tabel"}),
        "aeg": ("virnas", {"tulbad"}),
        "otsus": ("virnas", {"tulbad"}),
    }
    for key, (default, others) in expected.items():
        found = views[key]
        assert found.default == default, key
        offered = {view.key for view in found.views}
        assert others <= offered, (key, offered)
        panes = _panes(body, found.key)
        # The panel's own drawing shows; every other view is there, hidden.
        assert [pane for pane, hidden in panes if not hidden] == [default], (key, panes)
        assert {pane for pane, hidden in panes if hidden} == offered - {default}, (key, panes)
    assert body.count("data-statview-switch hidden") >= len(expected)


def test_valdkond_and_sender_get_no_ring(client, specialist, world):
    """A Teema may sit in two Valdkonnad: the slices would add up past the opinions."""
    client.force_login(specialist)
    _body, views = _page(client, "?periood=aasta&aasta=2026")
    for key in ("valdkonnad", "saatjad"):
        assert charts.SECTOR not in {view.key for view in views[key].views}


def test_one_lawyer_is_columns_and_a_line_of_the_month_totals(client, specialist, world):
    client.force_login(specialist)
    _body, views = _page(client, "?periood=aasta&aasta=2026&jurist=Mari")
    kuud = views["kuud"]
    assert kuud.default == charts.BARS
    assert charts.GROUPED not in {view.key for view in kuud.views}
    assert kuud.columns == ("Kokku",)


def test_the_table_holds_the_specs_own_texts(client, specialist, world):
    client.force_login(specialist)
    response = client.get(reverse("reporting:dashboard"), {"periood": "aasta", "aasta": "2026"})
    spec = response.context["charts"]["kuud"]
    kuud = response.context["panel_views"]["kuud"]
    for index, row in enumerate(kuud.rows):
        assert row.label == spec.titles[index]
        assert row.texts[: len(spec.series)] == tuple(s.texts[index] for s in spec.series)
        assert row.texts[-1] == str(spec.totals[index])


def test_an_unknown_year_is_a_gap_never_a_zero():
    spec = spec_views.chart_spec.ChartSpec(
        key="trend-days",
        title="Aega vastamiseks",
        kind=spec_views.chart_spec.YEARS,
        anchor="trend-days",
        period="2022–2026",
        categories=("2022", "2023", "2024", "2025", "2026"),
        series=(
            spec_views.chart_spec.Series(
                "Aega vastamiseks", (20, None, 18, 22, 25), texts=("20", "—", "18", "22", "25")
            ),
        ),
    )
    found = spec_views.years(spec)
    assert found.lines is not None
    (line,) = found.lines.lines
    # Four measured years; the line breaks at 2023 and 2022 stands alone as a point.
    assert len(line.points) == 4
    assert len(line.polylines) == 1
    assert [row.texts[0] for row in found.rows] == ["20", "—", "18", "22", "25"]
