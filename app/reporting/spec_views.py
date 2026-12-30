"""Ülevaade's panels, offered in the same views as the other Statistika tabs (KO 18.12.2026).

Seis, Teemad and Tegevus got a per-block switch on 17.12 (`app.reporting.charts`,
`static/js/stat-views.js`): the same rows as a table, bars, a ring or a line,
drawn on the server and toggled in the browser. Ülevaade's panels are built from
:class:`app.reporting.chart_spec.ChartSpec` rather than from a ``MetricResult``,
so this module reads a spec into the shapes `charts` already draws — a
:class:`~app.reporting.metric_types.Matrix` for a panel with several series, a
list of :class:`~app.reporting.metric_types.Segment` for one with a single
breakdown — and hands back what the alternative panes need.

Nothing is counted again. Every number here is one a spec already holds, and
every drawing is the same geometry the other tabs use, so a ring on Ülevaade and
a ring on Teemad cannot be drawn by two different rules.

Each panel keeps the drawing it had as the view it opens with; the switch adds
the others. A view is offered only where it can be read (`charts._views`): a
ring only for groups that do not overlap, side-by-side bars only where they fit,
a line only through two points or more.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

from app.reporting import chart_spec, charts
from app.reporting.metric_types import Matrix, MatrixCell, MatrixRow, Segment
from app.reporting.rounding import whole

#: The URL behind one cell: (category index, series index) → href, or "".
CellUrl = Callable[[int, int], str]


@dataclass(frozen=True)
class _Breakdown:
    """The three things `charts.bars` and `charts.donut` read from a result."""

    segments: tuple[Segment, ...]
    groups_overlap: bool = False

    @property
    def share_base(self) -> int:
        return sum(segment.value for segment in self.segments)


@dataclass(frozen=True)
class TableRow:
    label: str
    texts: tuple[str, ...]
    url: str = ""


@dataclass(frozen=True)
class PanelViews:
    """What one Ülevaade panel's switch offers, and the drawings behind it."""

    #: Remembered per panel in the browser (`stat-views.js`), apart from the other tabs.
    key: str
    #: The buttons, the panel's own drawing first; empty when there is nothing to switch.
    views: tuple[charts.View, ...] = ()
    #: The pane key of the drawing the panel already had.
    default: str = ""
    heading: str = ""
    columns: tuple[str, ...] = ()
    rows: tuple[TableRow, ...] = ()
    #: The table's last row, «Kokku»: one sum per column; empty where columns do not add up.
    sums: tuple[str, ...] = ()
    bars: tuple[charts.Bar, ...] = ()
    donut: charts.Donut | None = None
    grouped: charts.Grouped | None = None
    lines: charts.MatrixLines | None = None
    legend: tuple[charts.LegendEntry, ...] = field(default_factory=tuple)

    def offers(self, key: str) -> bool:
        return any(view.key == key for view in self.views) and key != self.default


def _no_url(_category: int, _series: int) -> str:
    return ""


def _whole(value: chart_spec.Value) -> int | None:
    if value is None:
        return None
    return whole(value)


def _matrix(
    spec: chart_spec.ChartSpec, series: Sequence[chart_spec.Series], url: CellUrl
) -> Matrix:
    """Categories as rows, the given series as columns — the shape `charts` draws lines from."""
    rows = []
    # The axis takes the short names («mai 26»); the table keeps the long ones.
    for index, title in enumerate(spec.categories):
        cells = tuple(
            MatrixCell(
                value=_whole(item.values[index]) or 0,
                url=url(index, column),
                missing=item.values[index] is None,
            )
            for column, item in enumerate(series)
        )
        rows.append(
            MatrixRow(
                label=title,
                cells=cells,
                total=sum(cell.value for cell in cells if not cell.missing),
            )
        )
    column_totals = tuple(
        sum(row.cells[column].value for row in rows if not row.cells[column].missing)
        for column in range(len(series))
    )
    return Matrix(
        row_header=spec.category_heading,
        columns=tuple(item.name for item in series),
        rows=tuple(rows),
        column_totals=column_totals,
        grand_total=sum(column_totals),
    )


def _legend(series: Sequence[chart_spec.Series]) -> tuple[charts.LegendEntry, ...]:
    return tuple(
        charts.LegendEntry(series=charts.series_class(index), label=item.name)
        for index, item in enumerate(series)
    )


def _table(
    spec: chart_spec.ChartSpec, series: Sequence[chart_spec.Series], url: CellUrl
) -> tuple[tuple[str, ...], tuple[TableRow, ...]]:
    columns = tuple(item.name for item in series)
    rows = tuple(
        TableRow(
            label=title,
            texts=tuple(
                (item.texts[index] if item.texts else str(item.values[index])) for item in series
            ),
            url=url(index, 0),
        )
        for index, title in enumerate(spec.titles)
    )
    return columns, rows


def _sums(series: Sequence[chart_spec.Series]) -> tuple[str, ...]:
    """Each column's sum, for a table of counts with more than one row."""
    if not series or len(series[0].values) < 2:
        return ()
    return tuple(str(sum(_whole(value) or 0 for value in item.values)) for item in series)


def _segments(
    spec: chart_spec.ChartSpec, series: chart_spec.Series, url: CellUrl
) -> tuple[Segment, ...]:
    return tuple(
        Segment(label=title, value=_whole(series.values[index]) or 0, url=url(index, 0))
        for index, title in enumerate(spec.titles)
    )


def _lines(matrix: Matrix) -> charts.MatrixLines | None:
    measured = sum(1 for row in matrix.rows if any(not cell.missing for cell in row.cells))
    return charts.matrix_lines(matrix) if measured >= 2 else None


def _in_slots(
    lines: charts.MatrixLines | None, series: Sequence[chart_spec.Series]
) -> charts.MatrixLines | None:
    """Draw each line in its series' own colour slot, as the panel's legend shows it."""
    if lines is None:
        return None
    return replace(
        lines,
        lines=tuple(
            replace(line, series=f"statview__s--{series[index].slot}")
            for index, line in enumerate(lines.lines)
        ),
    )


def _keys(*pairs: tuple[str, bool]) -> tuple[charts.View, ...]:
    return charts._views(*(key for key, offered in pairs if offered))


def monthly(spec: chart_spec.ChartSpec, url: CellUrl = _no_url) -> PanelViews:
    """«Kuude lõikes», stacked by lawyer: also side by side, as lines, and as a table.

    With one lawyer in the panel there is nothing to stack, so its own drawing
    is plain columns and the line is the month totals.
    """
    if spec.empty or not spec.categories:
        return PanelViews(key=f"ulevaade-{spec.key}")
    many = len(spec.series) >= 2
    default = charts.STACKED if many else charts.BARS
    sums = spec.totals or tuple(
        sum(item.values[index] or 0 for item in spec.series)
        for index in range(len(spec.categories))
    )
    totals = chart_spec.Series("Kokku", tuple(sums), texts=tuple(str(v) for v in sums))
    drawn = list(spec.series) if many else [totals]
    matrix = _matrix(spec, drawn, url)
    grouped = (
        charts.grouped(matrix)
        if many and len(matrix.rows) * len(matrix.columns) <= charts.GROUPED_MAX_BARS
        else None
    )
    lines = _in_slots(_lines(matrix), drawn) if many else _lines(matrix)
    tabled = [*spec.series, totals] if many else [totals]
    columns, rows = _table(spec, tabled, url)
    return PanelViews(
        key=f"ulevaade-{spec.key}",
        views=_keys(
            (default, True),
            (charts.GROUPED, grouped is not None),
            (charts.LINE, lines is not None),
            (charts.TABLE, True),
        ),
        default=default,
        heading=spec.category_heading,
        columns=columns,
        rows=rows,
        sums=_sums(tabled),
        grouped=grouped,
        lines=lines,
        # The panel's head already names each lawyer in their colour.
        legend=(),
    )


def paired(spec: chart_spec.ChartSpec) -> PanelViews:
    """«Sisse tulnud ja välja saadetud»: its two columns a month, also as two lines and a table."""
    if not spec.categories:
        return PanelViews(key=f"ulevaade-{spec.key}")
    matrix = _matrix(spec, spec.series, _no_url)
    lines = _in_slots(_lines(matrix), spec.series)
    columns, rows = _table(spec, spec.series, _no_url)
    return PanelViews(
        key=f"ulevaade-{spec.key}",
        views=_keys((charts.GROUPED, True), (charts.LINE, lines is not None), (charts.TABLE, True)),
        default=charts.GROUPED,
        heading=spec.category_heading,
        columns=columns,
        rows=rows,
        sums=_sums(spec.series),
        lines=lines,
        legend=(),
    )


def grouping(spec: chart_spec.ChartSpec, url: CellUrl = _no_url) -> PanelViews:
    """Act type, Valdkond or sender: the table, its sent opinions as bars, and — where
    a Teema sits in one group only — as a ring.

    Valdkond and sender may hold one Teema twice (`chart_spec.group`'s note), so
    their slices would add up past the opinions; those get no ring.
    """
    if spec.empty:
        return PanelViews(key=f"ulevaade-{spec.key}")
    breakdown = _Breakdown(
        segments=_segments(spec, spec.series[0], url), groups_overlap=spec.key != "liigid"
    )
    rows = charts.bars(breakdown)  # type: ignore[arg-type]
    ring = charts.donut(breakdown)  # type: ignore[arg-type]
    drawable = len(rows) >= 2 and any(bar.value for bar in rows)
    return PanelViews(
        key=f"ulevaade-{spec.key}",
        views=_keys(
            (charts.TABLE, True),
            (charts.BARS, drawable),
            (charts.SECTOR, drawable and ring is not None),
        ),
        default=charts.TABLE,
        bars=tuple(rows),
        donut=ring if drawable else None,
    )


def share(spec: chart_spec.ChartSpec) -> PanelViews:
    """A split of one whole («Aega vastamiseks», «Saadetud ja saatmata»):
    the split bar it had, also as bars and as a ring."""
    if spec.empty:
        return PanelViews(key=f"ulevaade-{spec.key}")
    breakdown = _Breakdown(segments=_segments(spec, spec.series[0], _no_url))
    rows = charts.bars(breakdown)  # type: ignore[arg-type]
    ring = charts.donut(breakdown)  # type: ignore[arg-type]
    return PanelViews(
        key=f"ulevaade-{spec.key}",
        views=_keys((charts.STACKED, True), (charts.BARS, True), (charts.SECTOR, ring is not None)),
        default=charts.STACKED,
        bars=tuple(rows),
        donut=ring,
    )


def years(spec: chart_spec.ChartSpec) -> PanelViews:
    """A long-term trend: its year columns, also as a line and as a table.

    A year with no measurement stays a gap in the line and «—» in the table,
    never a zero (`chart_spec.UNKNOWN`).
    """
    if spec.empty:
        return PanelViews(key=f"ulevaade-{spec.key}")
    matrix = _matrix(spec, spec.series[:1], _no_url)
    lines = _lines(matrix)
    columns, rows = _table(spec, spec.series[:1], _no_url)
    return PanelViews(
        key=f"ulevaade-{spec.key}",
        views=_keys((charts.BARS, True), (charts.LINE, lines is not None), (charts.TABLE, True)),
        default=charts.BARS,
        heading=spec.category_heading,
        columns=columns,
        rows=rows,
        lines=lines,
        legend=(),
    )
