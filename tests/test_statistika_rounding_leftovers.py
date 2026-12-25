"""A-03 follow-up (QA w2-03): the half-up rule reaches every figure Statistika prints.

A-03 (`app.reporting.rounding`) made a half round up in the opinion figures,
but six places still formatted with Python (`:.0f`, `:.1f`), which rounds a
half to the even neighbour: the «Aeg arvamuse koostamiseks» note (a median of
10.5 read «Mediaan 10 päeva» while the tile read 11), the ring slices and the
chart text (1 of 8 read «12%»), the table and block CSV «Osakaal» (1 of 16
read «6,2»), the «sh … %» shares of the management cards and a comparison's
percentage change.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest

from app.accounts.enums import UserRole
from app.reporting import charts, exports
from app.reporting import metric_catalogue as keys
from app.reporting.metric_catalogue import definition
from app.reporting.metric_types import Comparison, MetricResult, Segment
from app.reporting.rounding import one_decimal_percent
from app.reporting.selectors.management import _share_text
from app.reporting.services import compute
from tests.synthetic_statistics import _user
from tests.test_reporting_management import _matter, ctx


def _result(*pairs: tuple[str, int]) -> MetricResult:
    return MetricResult(
        definition=definition(keys.MATTERS_BY_STAGE),
        value=sum(value for _, value in pairs),
        segments=tuple(Segment(label=label, value=value) for label, value in pairs),
    )


def _body(response) -> bytes:
    return b"".join(response.streaming_content)


@pytest.mark.parametrize(
    ("part", "total", "shown"),
    [(1, 16, "6.3"), (23, 80, "28.8"), (1, 8, "12.5"), (0, 3, "0.0"), (3, 3, "100.0")],
)
def test_a_one_decimal_share_is_worked_out_exactly(part, total, shown):
    assert one_decimal_percent(part, total) == shown


def test_the_table_and_csv_share_of_one_in_sixteen_rounds_up():
    result = _result(("A", 1), ("B", 15))
    assert charts.bars(result)[0].share_text == "6,3%"
    body = _body(exports.block_csv(result, trend=False))
    assert body.decode("utf-8-sig").splitlines()[1] == "A;1;6,3"


def test_a_ring_slice_and_the_chart_text_of_one_in_eight_round_up():
    result = _result(("A", 1), ("B", 7))
    donut = charts.donut(result)
    assert donut is not None
    assert [part.share_text for part in donut.slices] == ["13%", "88%"]
    assert "A 1 (13%)" in charts.summarise(result)


def test_a_management_share_rounds_up():
    assert _share_text(1, 16) == "6,3%"
    assert _share_text(0, 0) == "—"


def test_a_comparison_percentage_rounds_up():
    comparison = Comparison(
        current_value=17, previous_value=16, current_period_label="", previous_period_label=""
    )
    assert comparison.percent_text == "+6,3%"
    comparison = Comparison(
        current_value=15, previous_value=16, current_period_label="", previous_period_label=""
    )
    assert comparison.percent_text == "−6,3%"


@pytest.mark.django_db
def test_the_preparation_time_note_rounds_the_median_up():
    # Two incoming Teemad given 10 and 11 days: the median is exactly 10.5.
    for name, deadline in (("kümme", date(2026, 3, 11)), ("üksteist", date(2026, 3, 12))):
        _matter(name, received_date=date(2026, 3, 1), response_deadline=deadline)
    head = _user("ymardus-juht@example.invalid", "Testjuht", UserRole.DEPARTMENT_HEAD)
    result = compute(keys.RESPONSE_PREPARATION_TIME, ctx(head))
    assert result.distribution is not None
    assert result.distribution.median == 10.5
    note = next(n for n in result.notes if n.startswith("Mediaan"))
    assert note.startswith("Mediaan 11 päeva"), note


#: Fixed-point formats under app/reporting that are geometry, CSS or SVG
#: coordinates, not a figure a person reads. Anything else goes through
#: `app.reporting.rounding`.
GEOMETRY = {
    "charts.py": {
        'return f"{self.width:.1f}"',
        'return f"{self.x:.1f}"',
        'return f"{self.y:.1f}"',
        'return f"{self.baseline_y:.1f}"',
        'return f"{value:.1f}"',
        'polyline = " ".join(f"{point.x:.1f},{point.y:.1f}" for point in points)',
        '" ".join(f"{p.x:.1f},{p.y:.1f}" for p in run) for run in runs if len(run) >= 2',
    },
    "metric_types.py": {'return "0.0" if percentage is None else f"{percentage:.1f}"'},
    "chart_svg.py": {"*"},
    # The width of a bar beside a row.
    "table_present.py": {
        '"share_css": "0" if value is None else f"{100 * float(value) / top:.1f}",',
    },
}


def test_no_reader_facing_figure_is_formatted_half_to_even():
    root = Path(__file__).resolve().parent.parent / "app" / "reporting"
    found = []
    for path in sorted(root.rglob("*.py")):
        allowed = GEOMETRY.get(path.name, set())
        if "*" in allowed:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r":\.[01]f\}", line) and line.strip() not in allowed:
                found.append(f"{path.relative_to(root)}:{number}: {line.strip()}")
    assert not found, "\n".join(found)
