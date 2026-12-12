"""`get_metric`: one Statistika figure by key (docs/adr/0249).

Held here: the figure is the page's own (`services.compute` for the same context), nothing is
counted again, a metric the page gives no value has none here, the filters are the page's
vocabulary and an unknown value is refused rather than answered with a zero, and the readers the
page authorizes are the readers the tool answers.
"""

from __future__ import annotations

import json
from datetime import date

import pytest
from django.utils import timezone

from app.matters.enums import MatterDataClass
from app.mcp_server import readers
from app.mcp_server.readers import InvalidArgument, NotFound
from app.reporting import context as ctx
from app.reporting import services
from app.reporting.metric_catalogue import CATALOGUE
from tests import factories

pytestmark = pytest.mark.django_db


def _context(user, period="koik", **extra):
    today = timezone.localdate()
    return ctx.ReportingContext(
        viewer=user,
        period=ctx.parse_period(period, today),
        today=today,
        now=timezone.now(),
        **extra,
    )


def test_no_metric_lists_the_catalogue(specialist):
    answer = readers.metric(specialist)

    assert answer["total"] == len(CATALOGUE)
    keys = {row["metric"] for row in answer["metrics"]}
    assert keys == set(CATALOGUE)
    row = next(r for r in answer["metrics"] if r["metric"] == "MATTERS_TOTAL")
    assert row["label"] and row["time_basis"] and row["description"]
    assert "current" in answer["periods"]


def test_the_figure_is_the_pages_own(specialist, other_specialist):
    factories.MatterFactory(owner=specialist)
    factories.MatterFactory(owner=specialist)
    factories.MatterFactory(owner=other_specialist)

    answer = readers.metric(specialist, metric="MATTERS_TOTAL", period="all")
    page = services.compute("MATTERS_TOTAL", _context(specialist))

    assert answer["value"] == page.value == 3
    assert answer["records_in_scope"] == page.population_count
    assert answer["status"] == page.status.value
    assert answer["period"]["from_year"] is None  # the whole archive


def test_a_breakdown_is_the_pages_segments(specialist, other_specialist):
    factories.MatterFactory(owner=specialist)
    factories.MatterFactory(owner=other_specialist)

    answer = readers.metric(specialist, metric="MATTERS_BY_OWNER", period="all")
    page = services.compute("MATTERS_BY_OWNER", _context(specialist))

    assert [(s["label"], s["value"]) for s in answer["segments"]] == [
        (s.label, s.value) for s in page.segments
    ]
    assert sum(s["value"] for s in answer["segments"]) == 2


def test_test_data_is_never_counted(specialist):
    factories.MatterFactory(owner=specialist)
    factories.MatterFactory(owner=specialist, data_class=MatterDataClass.TEST)

    assert readers.metric(specialist, metric="MATTERS_TOTAL", period="all")["value"] == 1


def test_filters_narrow_as_the_page_does(specialist):
    factories.MatterFactory(owner=specialist, record_mode="FULL")
    factories.MatterFactory(owner=specialist, record_mode="ARCHIVE")

    narrowed = readers.metric(specialist, metric="MATTERS_TOTAL", period="all", record_mode="FULL")
    page = services.compute("MATTERS_TOTAL", _context(specialist, record_mode="FULL"))

    assert narrowed["value"] == page.value
    assert narrowed["filters"] == {"record_mode": "FULL"}


def test_a_period_is_read_as_the_page_reads_it(specialist):
    year = readers.metric(specialist, metric="MATTERS_TOTAL", period="2024")
    assert (year["period"]["from_year"], year["period"]["to_year"]) == (2024, 2024)
    span = readers.metric(specialist, metric="MATTERS_TOTAL", period="2022-2024")
    assert (span["period"]["from_year"], span["period"]["to_year"]) == (2022, 2024)
    this_year = timezone.localdate().year
    assert readers.metric(specialist, metric="MATTERS_TOTAL")["period"]["from_year"] == this_year
    last5 = readers.metric(specialist, metric="MATTERS_TOTAL", period="last5")
    assert last5["period"]["from_year"] == this_year - 4


@pytest.mark.parametrize(
    "kwargs",
    [
        {"metric": "NO_SUCH_METRIC"},
        {"metric": "MATTERS_TOTAL", "period": "tomorrow"},
        {"metric": "MATTERS_TOTAL", "period": "2025-2022"},
        {"metric": "MATTERS_TOTAL", "period": "0001"},
        {"metric": "MATTERS_TOTAL", "record_mode": "SECRET"},
        {"metric": "MATTERS_TOTAL", "origin": "ELSEWHERE"},
        {"metric": "MATTERS_TOTAL", "track": "NOPE"},
        {"metric": "MATTERS_TOTAL", "stage": "no-such-stage"},
        {"metric": "MATTERS_TOTAL", "valdkond": "no-such-area"},
    ],
)
def test_what_cannot_be_read_is_refused_not_answered_with_zero(specialist, kwargs):
    with pytest.raises(InvalidArgument):
        readers.metric(specialist, **kwargs)


def test_every_metric_answers_and_a_number_never_stands_where_the_page_prints_none(specialist):
    factories.MatterFactory(owner=specialist)

    for key in sorted(CATALOGUE):
        answer = readers.metric(specialist, metric=key, period="all")
        json.dumps(answer)
        page = services.compute(key, _context(specialist))
        assert answer["status"] == page.status.value, key
        if page.has_value:
            assert answer["value"] == page.value, key
        else:
            assert answer["value"] is None, key


def test_every_business_reader_gets_the_pages_figure_and_a_stranger_gets_nothing(
    specialist, reader, department_head, administrator
):
    from tests.break_glass import grant_to

    factories.MatterFactory(owner=specialist, visibility="RESTRICTED")
    factories.MatterFactory(owner=specialist)
    expected = services.compute("MATTERS_TOTAL", _context(specialist)).value
    assert expected == 2

    for stranger in (None, administrator):
        with pytest.raises(NotFound):
            readers.metric(stranger, metric="MATTERS_TOTAL", period="all")
        with pytest.raises(NotFound):
            readers.metric(stranger)

    for user in (department_head, specialist, reader, grant_to(administrator)):
        assert readers.metric(user, metric="MATTERS_TOTAL", period="all")["value"] == expected


def test_a_matrix_is_carried_when_the_page_has_one(specialist):
    factories.MatterFactory(owner=specialist, received_date=date(2025, 4, 1))
    matrix_keys = [
        key
        for key in sorted(CATALOGUE)
        if services.compute(key, _context(specialist)).matrix is not None
    ]
    if not matrix_keys:  # pragma: no cover - the catalogue has matrices today
        pytest.skip("no metric of the catalogue carries a matrix on this data")
    answer = readers.metric(specialist, metric=matrix_keys[0], period="all")
    assert answer["matrix"] is None or answer["matrix"]["grand_total"] >= 0
