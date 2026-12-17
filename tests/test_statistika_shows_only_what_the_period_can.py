"""Statistika leaves out blocks the period cannot show (KO 17.12.2026), and
keeps every block that can: a trend with two or more years stays."""

from __future__ import annotations

from app.reporting import metric_catalogue as keys
from app.reporting import views
from app.reporting.metric_types import MetricResult, Segment


def _result(*values: int) -> MetricResult:
    return MetricResult(
        definition=keys.CATALOGUE[keys.MATTERS_BY_REPORTING_YEAR],
        segments=tuple(Segment(label=str(2020 + i), value=v) for i, v in enumerate(values)),
    )


def test_a_multi_year_trend_is_kept_and_drawn():
    (item,) = views._trends([_result(178, 205, 291)])
    assert item["trend"].is_drawable
    assert len(item["trend"].points) == 3


def test_a_one_year_or_empty_trend_is_left_out():
    assert views._trends([_result(291), _result()]) == []


def test_bars_without_rows_are_left_out_and_bars_with_rows_kept():
    kept = views._bars([_result(), _result(4, 5)])
    assert [len(item["bars"]) for item in kept] == [2]
