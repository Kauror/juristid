"""Statistika blocks: the view switch, its drawings and each block's CSV.

KO 17.12.2026 approved the mockup: every block opens as its table, a switch in
its corner shows the same rows as bars, a ring, a line, stacked or grouped
bars — each only where it can be read — and every block downloads its own
table as a CSV Estonian Excel opens directly.

What is asserted here:

* the geometry in `app.reporting.charts` (pure functions, no database);
* which views a block offers, and that it offers none rather than one;
* the CSV: byte-order mark, `;`, the header, decimal commas, formula cells
  made inert, the page's filters honoured;
* the CSV's permission: signed in, a metric some tab draws as a block, and
  not an archive metric for a viewer the archive refuses;
* the pages render the switch hidden, the table visible and the other views
  `hidden`, and add no query for drawing them.
"""

from __future__ import annotations

import math
import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from app.reporting import charts, exports, services
from app.reporting import metric_catalogue as keys
from app.reporting.metric_catalogue import definition
from app.reporting.metric_types import Matrix, MatrixCell, MatrixRow, MetricResult, Segment

# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------


def _result(*pairs: tuple[str, int], unknown: str = "") -> MetricResult:
    return MetricResult(
        definition=definition(keys.MATTERS_BY_STAGE),
        value=sum(value for _, value in pairs),
        segments=tuple(
            Segment(label=label, value=value, url=f"/x/{index}", is_unknown=label == unknown)
            for index, (label, value) in enumerate(pairs)
        ),
    )


def _matrix(rows: list[tuple[str, list[int | None]]], columns: list[str]) -> Matrix:
    built = tuple(
        MatrixRow(
            label=label,
            cells=tuple(
                MatrixCell(value=value or 0, missing=value is None, url=f"/c/{label}/{index}")
                for index, value in enumerate(values)
            ),
            total=sum(value or 0 for value in values),
        )
        for label, values in rows
    )
    column_totals = tuple(
        sum(row.cells[index].value for row in built) for index in range(len(columns))
    )
    return Matrix(
        row_header="Aasta",
        columns=tuple(columns),
        rows=built,
        column_totals=column_totals,
        grand_total=sum(column_totals),
    )


def test_the_ring_draws_every_non_empty_group_and_sums_to_the_total():
    donut = charts.donut(
        _result(("A", 3), ("B", 1), ("C", 0), ("Määramata", 4), unknown="Määramata")
    )
    assert donut is not None
    assert donut.total == 8
    assert [part.label for part in donut.slices] == ["A", "B", "Määramata"]
    # 3, 1 and 4 of 8: 37.5 and 12.5 round up (A-03), never to the even neighbour.
    assert [part.share_text for part in donut.slices] == ["38%", "13%", "50%"]
    # The unknown bucket is neutral; the others take the palette in order.
    assert [part.series for part in donut.slices] == [
        "statview__s--0",
        "statview__s--1",
        "statview__s--unknown",
    ]
    # SVG wants a decimal point whatever the locale.
    assert all(re.fullmatch(r"(?:[MALZ01 ]|-?\d+\.\d|,)+", part.path) for part in donut.slices)


def test_a_ring_with_one_group_takes_the_whole_circle_in_two_halves():
    donut = charts.donut(_result(("A", 5), ("B", 0), ("C", 2)))
    assert donut is not None
    whole = charts._ring_path(-math.pi / 2, 3 * math.pi / 2, 100.0)
    assert whole.count("M") == 2


def test_no_ring_for_one_group_or_too_many():
    assert charts.donut(_result(("A", 5), ("B", 0))) is None
    many = [(f"R{index}", 1) for index in range(charts.SECTOR_MAX_SLICES + 1)]
    assert charts.donut(_result(*many)) is None


def test_composition_views_offer_the_ring_only_where_it_can_be_read():
    two = _result(("A", 2), ("B", 1))
    assert [view.label for view in charts.composition_views(two, charts.bars(two))] == [
        "Tabel",
        "Tulbad",
        "Sektor",
    ]
    many = _result(*[(f"R{index}", 1) for index in range(20)])
    assert [view.key for view in charts.composition_views(many, charts.bars(many))] == [
        "tabel",
        "tulbad",
    ]
    one = _result(("A", 2))
    assert charts.composition_views(one, charts.bars(one)) == ()
    zeros = _result(("A", 0), ("B", 0))
    assert charts.composition_views(zeros, charts.bars(zeros)) == ()


def test_columns_start_at_zero_and_the_largest_fills_the_plot():
    drawn = charts.columns(_result(("2024", 2), ("2025", 4)))
    first, second = drawn.columns
    baseline = float(drawn.baseline_css)
    assert float(second.y) + float(second.height) == pytest.approx(baseline)
    assert float(first.height) == pytest.approx(float(second.height) / 2)
    assert drawn.maximum == 4
    assert drawn.show_values
    assert all(column.show_label for column in drawn.columns)


def test_trend_views_need_two_measurements():
    assert [
        view.label for view in charts.trend_views(charts.trend(_result(("2024", 1), ("2025", 2))))
    ] == [
        "Tabel",
        "Joon",
        "Tulbad",
    ]
    assert charts.trend_views(charts.trend(_result(("2025", 2)))) == ()


def test_stacked_rows_add_up_and_the_longest_fills_the_track():
    matrix = _matrix([("2025", [2, 2]), ("2026", [1, None])], ["Ireen", "Marko"])
    drawn = charts.stacked(matrix)
    track = charts.TREND_WIDTH - charts.STACKED_LABEL_WIDTH - charts.STACKED_TOTAL_WIDTH
    widths = [sum(float(part.width) for part in row.parts) for row in drawn.rows]
    assert widths[0] == pytest.approx(track, abs=0.2)
    assert widths[1] == pytest.approx(track / 4, abs=0.2)
    assert [row.total for row in drawn.rows] == [4, 1]
    # A cell that was not measured draws no segment.
    assert [part.column for part in drawn.rows[1].parts] == ["Ireen"]


def test_matrix_lines_break_where_a_cell_was_not_measured():
    matrix = _matrix([("2024", [1, 1]), ("2025", [None, 2]), ("2026", [3, 3])], ["Ireen", "Marko"])
    drawn = charts.matrix_lines(matrix)
    ireen, marko = drawn.lines
    assert ireen.polylines == ()  # 2024 and 2026 are not joined across the gap
    assert len(ireen.points) == 2
    assert len(marko.polylines) == 1
    assert [point.label for point in drawn.axis_labels] == ["2024", "2025", "2026"]


def test_matrix_views_by_shape():
    wide = _matrix([("2026", [1, 2, 3])], ["A", "B", "C"])
    assert [view.label for view in charts.matrix_charts(wide).views] == [
        "Tabel",
        "Virnas",
        "Kõrvuti",
    ]
    tall = _matrix([("2025", [1, 2]), ("2026", [2, 1])], ["A", "B"])
    charts_ = charts.matrix_charts(tall)
    assert [view.label for view in charts_.views] == ["Tabel", "Virnas", "Kõrvuti", "Joon"]
    assert [entry.label for entry in charts_.legend] == ["A", "B"]
    crowded = _matrix(
        [(str(year), [1] * 10) for year in range(2011, 2027)], [str(i) for i in range(10)]
    )
    assert [view.key for view in charts.matrix_charts(crowded).views] == ["tabel", "virnas", "joon"]
    single = _matrix([("2026", [4])], ["A"])
    assert charts.matrix_charts(single).views == ()
    assert charts.matrix_charts(None).views == ()


def test_the_palette_wraps_after_sixteen():
    assert charts.series_class(0) == "statview__s--0"
    assert charts.series_class(15) == "statview__s--15"
    assert charts.series_class(16) == "statview__s--0"


# ---------------------------------------------------------------------------
# The CSV itself
# ---------------------------------------------------------------------------


def _body(response) -> bytes:
    return b"".join(response.streaming_content)


def test_a_block_csv_opens_in_estonian_excel():
    result = _result(
        ('=HYPERLINK("http://x")', 1), ("Kohtus", 2), ("Määramata", 5), unknown="Määramata"
    )
    response = exports.block_csv(result, trend=False)
    raw = _body(response)
    assert raw.startswith(b"\xef\xbb\xbf")
    lines = raw.decode("utf-8-sig").splitlines()
    assert lines[0] == "Rühm;Arv;Osakaal (%)"
    # Formula injection neutralised by the shared writer.
    assert lines[1].startswith("'=HYPERLINK") or lines[1].startswith("\"'=HYPERLINK")
    assert lines[2] == "Kohtus;2;25,0"
    assert lines[3] == "Määramata (määramata);5;62,5"
    assert response.row_count == 3


def test_a_trend_block_csv_is_periods_and_counts():
    lines = (
        _body(exports.block_csv(_result(("2025", 3), ("2026", 4)), trend=True))
        .decode("utf-8-sig")
        .splitlines()
    )
    assert lines == ["Periood;Arv", "2025;3", "2026;4"]


def test_a_matrix_block_csv_carries_its_totals_and_leaves_unmeasured_cells_empty():
    matrix = _matrix([("2025", [2, None]), ("2026", [1, 3])], ["Ireen", "Marko"])
    result = MetricResult(
        definition=definition(keys.MATTERS_BY_YEAR_AND_RESPONSIBILITY), matrix=matrix
    )
    lines = _body(exports.block_csv(result, trend=False)).decode("utf-8-sig").splitlines()
    assert lines == [
        "Aasta;Ireen;Marko;Kokku",
        "2025;2;;2",
        "2026;1;3;4",
        "Kokku;3;3;6",
    ]


def test_the_filename_is_the_block_title_slugified():
    response = exports.block_csv(_result(("A", 1), ("B", 1)), trend=False)
    title = definition(keys.MATTERS_BY_STAGE).label_et
    from django.utils.text import slugify

    assert f"{slugify(title)}.csv" in response["Content-Disposition"]


# ---------------------------------------------------------------------------
# The route
# ---------------------------------------------------------------------------


def _url(key: str) -> str:
    return f"/statistika/plokk/{key}.csv"


@pytest.mark.django_db
def test_every_block_metric_downloads(client, world):
    client.force_login(world.martin)
    for key in sorted(services.BLOCK_METRICS - services.ARCHIVE_METRICS):
        response = client.get(_url(key), {"periood": "koik"})
        assert response.status_code == 200, key
        raw = _body(response)
        assert raw.startswith(b"\xef\xbb\xbf"), key
        header = raw.decode("utf-8-sig").splitlines()[0]
        assert ";" in header, key


@pytest.mark.django_db
def test_the_block_csv_is_the_page_table_under_the_page_filters(client, world, reporting_context):
    client.force_login(world.martin)
    text = _body(client.get(_url(keys.MATTERS_BY_REPORTING_YEAR), {"periood": "koik"})).decode(
        "utf-8-sig"
    )
    result = services.compute(keys.MATTERS_BY_REPORTING_YEAR, reporting_context(world.martin))
    expected = ["Periood;Arv", *[f"{segment.label};{segment.value}" for segment in result.segments]]
    assert text.splitlines() == expected


@pytest.mark.django_db
def test_a_signed_out_reader_gets_no_block(client, world):
    response = client.get(_url(keys.MATTERS_BY_STAGE))
    assert response.status_code == 302


@pytest.mark.django_db
def test_a_metric_no_tab_draws_as_a_block_is_a_404(client, world):
    client.force_login(world.martin)
    assert client.get(_url(keys.MATTERS_TOTAL)).status_code == 404  # a card
    assert client.get(_url("NO_SUCH_METRIC")).status_code == 404


@pytest.mark.django_db
def test_an_archive_block_is_a_404_for_a_viewer_the_archive_refuses(client, world, archive_world):
    client.force_login(world.admin)
    assert client.get(_url(keys.OPINION_ARCHIVE_BY_YEAR), {"periood": "koik"}).status_code == 404
    client.force_login(world.martin)
    assert client.get(_url(keys.OPINION_ARCHIVE_BY_YEAR), {"periood": "koik"}).status_code == 200


@pytest.mark.django_db
def test_each_download_is_on_the_audit_trail(client, world):
    from app.audit.models import SecurityAuditEvent

    client.force_login(world.martin)
    before = SecurityAuditEvent.objects.count()
    _body(client.get(_url(keys.MATTERS_BY_STAGE), {"periood": "koik"}))
    assert SecurityAuditEvent.objects.count() == before + 1


# ---------------------------------------------------------------------------
# The pages
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_teemad_page_opens_every_block_as_its_table(client, world):
    client.force_login(world.martin)
    body = client.get("/statistika/teemad/", {"periood": "koik"}).content.decode()
    blocks = re.findall(r'data-statview="([A-Z_]+)"', body)
    assert blocks, "no block on Teemad"
    for key in blocks:
        assert f'href="/statistika/plokk/{key}.csv?' in body, key
    # The switch is hidden until script shows it; the table pane is not.
    assert "data-statview-switch hidden" in body
    for pane in re.findall(
        r'<div class="statview__pane" data-statview-pane="(\w+)"( hidden)?>', body
    ):
        assert (pane[0] == "tabel") == (pane[1] == ""), pane
    assert 'aria-label="Laadi alla (CSV)"' in body
    for label in ("Tabel", "Tulbad"):
        assert f">{label}</button>" in body


@pytest.mark.django_db
@pytest.mark.parametrize(
    "path",
    [
        "/statistika/teemad/",
        "/statistika/tegevus/",
        "/statistika/ajalooline/",
        "/statistika/andmekvaliteet/",
    ],
)
def test_drawing_the_views_adds_no_query(path, client, world, monkeypatch):
    """The views are drawn from results the page already holds."""
    client.force_login(world.martin)
    client.get(path, {"periood": "koik"})  # warm caches
    with CaptureQueriesContext(connection) as with_views:
        client.get(path, {"periood": "koik"})
    empty = charts.MatrixCharts(views=(), legend=(), stacked=None, grouped=None, lines=None)
    monkeypatch.setattr(charts, "matrix_charts", lambda *a, **k: empty)
    monkeypatch.setattr(charts, "composition_views", lambda *a, **k: ())
    monkeypatch.setattr(charts, "trend_views", lambda *a, **k: ())
    monkeypatch.setattr(charts, "donut", lambda *a, **k: None)
    with CaptureQueriesContext(connection) as without_views:
        client.get(path, {"periood": "koik"})
    assert len(with_views) == len(without_views), path


def test_overlapping_groups_get_no_sector():
    """A Teema in two valdkonnad: the slices outnumber the Teemad, so no ring."""
    from app.reporting import charts
    from app.reporting import metric_catalogue as keys
    from app.reporting.metric_types import MetricResult, Segment

    definition = keys.CATALOGUE[keys.MATTERS_BY_POLICY_AREA]
    segments = (Segment(label="Keskkond", value=3), Segment(label="Maksud", value=2))
    assert (
        charts.donut(MetricResult(definition=definition, population_count=4, segments=segments))
        is None
    )
    assert (
        charts.donut(MetricResult(definition=definition, population_count=5, segments=segments))
        is not None
    )
