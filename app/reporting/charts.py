"""Chart geometry, computed on the server.

No charting library, no client-side rendering, and no JavaScript beyond what the
rest of the product already loads. A composition chart here is a list of rows
with a width percentage, drawn with CSS; a trend is an inline SVG polyline whose
coordinates were worked out in Python.

That is not asceticism. Three things follow from it that a chart library would
have made harder:

* the numbers on screen are the numbers the selectors computed, with no second
  aggregation step in the browser to disagree with them;
* every segment is a real ``<a>``, so drill-through works with a keyboard and
  with a screen reader, and a middle click opens it in a tab;
* the page is legible with JavaScript disabled, which is what the accessibility
  target actually requires (master specification 17.8, 18.10).

Both shapes carry a text alternative and a data table. Nothing on these pages is
readable *only* by measuring a bar (brief 46, 60).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from app.reporting.metric_types import Matrix, MetricResult, Segment
from app.reporting.rounding import one_decimal_percent, percent

#: Trend viewBox. Fixed units, scaled by CSS: the SVG is drawn once in abstract
#: coordinates and stretches to whatever column it lands in.
TREND_WIDTH = 720
TREND_HEIGHT = 200
TREND_PAD_LEFT = 44
TREND_PAD_RIGHT = 12
TREND_PAD_TOP = 12
TREND_PAD_BOTTOM = 28


@dataclass(frozen=True)
class Bar:
    """One row of a composition chart."""

    label: str
    value: int
    #: Width as a percentage of the largest bar, so the longest row fills the
    #: track. Share of the total is a different number and is shown separately.
    width: float
    share: float
    url: str
    note: str
    is_unknown: bool
    #: What ``share`` is a share of, so the label is worked out exactly (A-03).
    base: int = 0

    @property
    def share_number(self) -> str:
        """The share to one decimal, a half rounded up, with a decimal comma."""
        if not self.base:
            return "0,0"
        return one_decimal_percent(self.value, self.base).replace(".", ",")

    @property
    def share_text(self) -> str:
        """For a reader: Estonian uses a decimal comma."""
        return f"{self.share_number}%"

    @property
    def width_css(self) -> str:
        """For CSS: a decimal *point*, whatever the reader's language.

        Django localizes every number a template renders, and Estonian uses a
        comma — so `width:25,0%` reaches the browser, which is not a CSS length,
        so the fill loses its width and fills its track. Every bar on every
        chart then renders full length.

        A screenshot from the first green CI round is what caught it: four bars
        reading 1, 0, 0 and 0, all exactly the same size. No test asserting
        counts could have — the numbers beside the bars were right all along
        (docs/adr/0010: some defects only a browser shows).
        """
        return f"{self.width:.1f}"


@dataclass(frozen=True)
class Point:
    x: float
    y: float
    label: str
    value: int
    url: str

    #: SVG coordinates, formatted here for the same reason as ``Bar.width_css``:
    #: `cx="123,4"` is not a coordinate, and the browser drops the attribute.
    @property
    def cx(self) -> str:
        return f"{self.x:.1f}"

    @property
    def cy(self) -> str:
        return f"{self.y:.1f}"


@dataclass(frozen=True)
class Trend:
    """An inline SVG line chart, fully described by these fields."""

    points: tuple[Point, ...]
    polyline: str
    maximum: int
    width: int = TREND_WIDTH
    height: int = TREND_HEIGHT

    @property
    def is_drawable(self) -> bool:
        """Two points make a line. One is a single value and is shown as text.

        A "trend" through one observation is a chart that invents a direction.
        """
        return len(self.points) >= 2

    @property
    def baseline_y(self) -> float:
        return TREND_HEIGHT - TREND_PAD_BOTTOM

    @property
    def baseline_css(self) -> str:
        return f"{self.baseline_y:.1f}"

    @property
    def axis_labels(self) -> tuple[Point, ...]:
        """Every point, or a thinned selection when the axis would collide.

        Sixteen years of register history at 720 units wide is roughly 42 units
        per label; four-digit years need about 30. Thinning starts above that.
        """
        if len(self.points) <= 16:
            return self.points
        step = (len(self.points) // 12) + 1
        return tuple(self.points[::step])


def bars(result: MetricResult, *, limit: int | None = None) -> list[Bar]:
    """Composition rows for one metric's segments, largest bar full width."""
    segments: tuple[Segment, ...] = result.segments
    if limit is not None:
        segments = segments[:limit]

    largest = max((segment.value for segment in segments), default=0)
    total = sum(segment.value for segment in segments)

    return [
        Bar(
            label=segment.label,
            value=segment.value,
            width=(100.0 * segment.value / largest) if largest else 0.0,
            share=(segment.value / total) if total else 0.0,
            base=total,
            url=segment.url,
            note=segment.note,
            is_unknown=segment.is_unknown,
        )
        for segment in segments
    ]


def trend(result: MetricResult) -> Trend:
    """A line through one metric's ordered segments.

    The vertical scale always starts at zero. A trend drawn from its own minimum
    turns a 3 % change into a cliff, and this product's charts are read by people
    deciding where to put a lawyer's week.
    """
    segments = result.segments
    if not segments:
        return Trend(points=(), polyline="", maximum=0)

    maximum = max(segment.value for segment in segments) or 1
    span = TREND_WIDTH - TREND_PAD_LEFT - TREND_PAD_RIGHT
    plot_height = TREND_HEIGHT - TREND_PAD_TOP - TREND_PAD_BOTTOM
    divisor = max(len(segments) - 1, 1)

    points = tuple(
        Point(
            x=TREND_PAD_LEFT + (span * index / divisor),
            y=TREND_PAD_TOP + plot_height * (1 - segment.value / maximum),
            label=segment.label,
            value=segment.value,
            url=segment.url,
        )
        for index, segment in enumerate(segments)
    )
    polyline = " ".join(f"{point.x:.1f},{point.y:.1f}" for point in points)
    return Trend(points=points, polyline=polyline, maximum=maximum)


def summarise(result: MetricResult, *, top: int = 3) -> str:
    """The text alternative a chart's ``<desc>`` and caption both use.

    Written from the same data the chart draws, so it cannot describe a
    different picture. A reader who cannot see the bars gets the shape of the
    answer in one sentence and the exact figures in the table below it.
    """
    if not result.segments:
        return "Andmeid ei ole."

    total = result.segment_total
    ordered = sorted(result.segments, key=lambda segment: segment.value, reverse=True)
    leading = ordered[:top]
    parts = [
        f"{segment.label} {segment.value}"
        + (f" ({percent(segment.value, total)}%)" if total else "")
        for segment in leading
    ]
    tail = len(ordered) - len(leading)
    sentence = f"{len(result.segments)} rühma, kokku {total}. Suurimad: " + "; ".join(parts)
    if tail > 0:
        sentence += f"; ja veel {tail} rühma"
    return sentence + "."


def describe_matrix(result: MetricResult) -> str:
    """The text alternative for a two-dimensional table.

    Written from the matrix's own totals, so it cannot describe a shape the
    table does not have. A reader using a screen reader gets the size of the
    grid and the total before being asked to navigate a hundred cells, which is
    the difference between a table they can orient themselves in and one they
    have to walk (master specification 17.8; brief 50, 81).
    """
    matrix = result.matrix
    if matrix is None or matrix.is_empty:
        return "Andmeid ei ole."

    return (
        f"{len(matrix.rows)} rida ({matrix.row_header.lower()}) × "
        f"{matrix.column_count} {matrix.column_noun}, kokku {matrix.grand_total}. "
        "Täpsed arvud on tabelis; ükski väärtus ei ole edastatud ainult värviga."
    )


# ---------------------------------------------------------------------------
# Switchable views (KO 17.12.2026: «Tabel», «Tulbad», «Sektor», «Joon»,
# «Virnas», «Kõrvuti»)
#
# Every block on the Statistika tabs opens as its table; the buttons in its
# corner only show one of the other drawings, which are all rendered here on
# the server from the result the page already holds. No view runs a query of
# its own, and every view is offered only when it would draw something that
# means something: no line through one year, no pie with one slice, no grouped
# bars too thin to see.
# ---------------------------------------------------------------------------

#: Categorical colours: `--chart-series-0..7`, then the same eight lighter
#: (static/css/app.css, `.statview__s--N`). A ninth series reuses no colour
#: until the sixteenth.
PALETTE_SIZE = 16

#: More slices than this is a pie nobody can read; the table and the bars stay.
SECTOR_MAX_SLICES = 12

#: Grouped bars: more than this many bars in 720 units are slivers.
GROUPED_MAX_BARS = 96

#: Matrix rows drawn as stacked bars. The table is always there for more.
STACKED_ROW_HEIGHT = 28
STACKED_BAR_HEIGHT = 18
STACKED_LABEL_WIDTH = 150
STACKED_TOTAL_WIDTH = 48

#: SVG labels cannot be measured on the server, so a long one is shortened
#: and the whole label kept in its `<title>`.
SVG_LABEL_CHARS = 22

DONUT_SIZE = 200
DONUT_OUTER = 92.0
DONUT_INNER = 56.0

TABLE = "tabel"
BARS = "tulbad"
SECTOR = "sektor"
LINE = "joon"
STACKED = "virnas"
GROUPED = "korvuti"

VIEW_LABELS: dict[str, str] = {
    TABLE: "Tabel",
    BARS: "Tulbad",
    SECTOR: "Sektor",
    LINE: "Joon",
    STACKED: "Virnas",
    GROUPED: "Kõrvuti",
}


def _n(value: float) -> str:
    """An SVG number with a decimal point, whatever the reader's locale.

    Same trap as ``Bar.width_css``: Django would print `12,5`, which no SVG
    attribute accepts.
    """
    return f"{value:.1f}"


def _short(label: str) -> str:
    if len(label) <= SVG_LABEL_CHARS:
        return label
    return label[: SVG_LABEL_CHARS - 1].rstrip() + "…"


def series_class(index: int) -> str:
    return f"statview__s--{index % PALETTE_SIZE}"


@dataclass(frozen=True)
class View:
    """One button of a block's switch."""

    key: str
    label: str


def _views(*keys: str) -> tuple[View, ...]:
    """The views on offer, or none at all when the table is the only one.

    A switch with one button is a control that does nothing.
    """
    if len(keys) < 2:
        return ()
    return tuple(View(key=key, label=VIEW_LABELS[key]) for key in keys)


@dataclass(frozen=True)
class LegendEntry:
    series: str
    label: str


@dataclass(frozen=True)
class Slice:
    path: str
    series: str
    label: str
    value: int
    share_text: str
    url: str


@dataclass(frozen=True)
class Donut:
    """A ring of one breakdown's shares, its total in the middle."""

    slices: tuple[Slice, ...]
    total: int
    size: int = DONUT_SIZE

    @property
    def centre(self) -> str:
        return _n(self.size / 2)


def _arc_point(angle: float, radius: float, centre: float) -> tuple[float, float]:
    return centre + radius * math.cos(angle), centre + radius * math.sin(angle)


def _ring_path(start: float, end: float, centre: float) -> str:
    """One ring segment from ``start`` to ``end`` radians, clockwise.

    A whole ring is two halves: an arc that starts and ends at the same point
    draws nothing at all.
    """

    if end - start >= 2 * math.pi - 1e-9:
        middle = start + math.pi
        return _ring_path(start, middle, centre) + " " + _ring_path(middle, end, centre)
    large = 1 if end - start > math.pi else 0
    x1, y1 = _arc_point(start, DONUT_OUTER, centre)
    x2, y2 = _arc_point(end, DONUT_OUTER, centre)
    x3, y3 = _arc_point(end, DONUT_INNER, centre)
    x4, y4 = _arc_point(start, DONUT_INNER, centre)
    return (
        f"M{_n(x1)},{_n(y1)} A{_n(DONUT_OUTER)},{_n(DONUT_OUTER)} 0 {large} 1 {_n(x2)},{_n(y2)} "
        f"L{_n(x3)},{_n(y3)} A{_n(DONUT_INNER)},{_n(DONUT_INNER)} 0 {large} 0 {_n(x4)},{_n(y4)} Z"
    )


def donut(result: MetricResult) -> Donut | None:
    """The breakdown as a ring, or ``None`` when a ring would mislead.

    Only the groups with something in them are drawn, the unknown bucket in
    its own neutral colour; between two and ``SECTOR_MAX_SLICES`` of them, and
    only when the groups do not overlap, or there is no «Sektor» button at all.
    """

    segments = [segment for segment in result.segments if segment.value > 0]
    if not 2 <= len(segments) <= SECTOR_MAX_SLICES:
        return None
    total = sum(segment.value for segment in segments)
    if result.population_count and total > result.population_count:
        # Overlapping groups (a Teema in two valdkonnad): the slices add up to
        # more than the records, so a ring and its «kokku» would contradict
        # the card. No «Sektor» for such a breakdown.
        return None
    centre = DONUT_SIZE / 2
    angle = -math.pi / 2
    slices = []
    colour = 0
    for segment in segments:
        end = angle + 2 * math.pi * segment.value / total
        if segment.is_unknown:
            series = "statview__s--unknown"
        else:
            series = series_class(colour)
            colour += 1
        slices.append(
            Slice(
                path=_ring_path(angle, end, centre),
                series=series,
                label=segment.label,
                value=segment.value,
                share_text=f"{percent(segment.value, total)}%",
                url=segment.url,
            )
        )
        angle = end
    return Donut(slices=tuple(slices), total=total)


@dataclass(frozen=True)
class Column:
    """One vertical bar, its label under the axis."""

    x: str
    y: str
    width: str
    height: str
    centre: str
    value_y: str
    label: str
    value: int
    url: str
    show_label: bool
    series: str = "statview__s--0"


@dataclass(frozen=True)
class Columns:
    """Vertical bars over the same frame as ``Trend``."""

    columns: tuple[Column, ...]
    maximum: int
    show_values: bool
    width: int = TREND_WIDTH
    height: int = TREND_HEIGHT

    @property
    def baseline_css(self) -> str:
        return _n(TREND_HEIGHT - TREND_PAD_BOTTOM)


def _label_step(count: int) -> int:
    """Every label, or every n-th when they would collide (as ``Trend.axis_labels``)."""
    return 1 if count <= 16 else (count // 12) + 1


def columns(result: MetricResult) -> Columns:
    """A period breakdown as vertical bars, zero at the baseline."""
    segments = result.segments
    if not segments:
        return Columns(columns=(), maximum=0, show_values=False)
    maximum = max(segment.value for segment in segments) or 1
    span = TREND_WIDTH - TREND_PAD_LEFT - TREND_PAD_RIGHT
    plot_height = TREND_HEIGHT - TREND_PAD_TOP - TREND_PAD_BOTTOM - 14
    baseline = TREND_HEIGHT - TREND_PAD_BOTTOM
    slot = span / len(segments)
    step = _label_step(len(segments))
    items = []
    for index, segment in enumerate(segments):
        height = plot_height * segment.value / maximum
        x = TREND_PAD_LEFT + slot * index + slot * 0.2
        items.append(
            Column(
                x=_n(x),
                y=_n(baseline - height),
                width=_n(slot * 0.6),
                height=_n(height),
                centre=_n(x + slot * 0.3),
                value_y=_n(baseline - height - 4),
                label=segment.label,
                value=segment.value,
                url=segment.url,
                show_label=index % step == 0,
            )
        )
    return Columns(columns=tuple(items), maximum=maximum, show_values=len(segments) <= 16)


def composition_views(result: MetricResult, bar_rows: list[Bar]) -> tuple[View, ...]:
    """Tabel, Tulbad and, for a breakdown a ring can show, Sektor."""
    if len(bar_rows) < 2 or not any(bar.value for bar in bar_rows):
        return ()
    keys = [TABLE, BARS]
    if donut(result) is not None:
        keys.append(SECTOR)
    return _views(*keys)


def trend_views(drawn: Trend) -> tuple[View, ...]:
    """Tabel, Joon and Tulbad — for a trend with two measurements or more."""
    if not drawn.is_drawable:
        return ()
    return _views(TABLE, LINE, BARS)


# -- the two-way matrix ------------------------------------------------------


@dataclass(frozen=True)
class StackPart:
    x: str
    width: str
    series: str
    column: str
    value: int
    url: str


@dataclass(frozen=True)
class StackRow:
    label: str
    short_label: str
    y: str
    text_y: str
    parts: tuple[StackPart, ...]
    total: int
    total_x: str


@dataclass(frozen=True)
class Stacked:
    """One horizontal bar per matrix row, a segment per column, its total after it."""

    rows: tuple[StackRow, ...]
    height: int
    bar_height: int = STACKED_BAR_HEIGHT
    width: int = TREND_WIDTH


@dataclass(frozen=True)
class GroupBar:
    x: str
    y: str
    width: str
    height: str
    series: str
    column: str
    value: int
    url: str


@dataclass(frozen=True)
class BarGroup:
    label: str
    short_label: str
    centre: str
    bars: tuple[GroupBar, ...]
    show_label: bool


@dataclass(frozen=True)
class Grouped:
    """Each matrix row as a group of vertical bars, one per column."""

    groups: tuple[BarGroup, ...]
    maximum: int
    width: int = TREND_WIDTH
    height: int = TREND_HEIGHT

    @property
    def baseline_css(self) -> str:
        return _n(TREND_HEIGHT - TREND_PAD_BOTTOM)


@dataclass(frozen=True)
class SeriesLine:
    """One matrix column across the rows. A gap where a cell was not measured."""

    series: str
    column: str
    polylines: tuple[str, ...]
    points: tuple[Point, ...]


@dataclass(frozen=True)
class MatrixLines:
    lines: tuple[SeriesLine, ...]
    axis_labels: tuple[Point, ...]
    maximum: int
    width: int = TREND_WIDTH
    height: int = TREND_HEIGHT

    @property
    def baseline_css(self) -> str:
        return _n(TREND_HEIGHT - TREND_PAD_BOTTOM)


@dataclass(frozen=True)
class MatrixCharts:
    """Everything a matrix block can show besides its table."""

    views: tuple[View, ...]
    legend: tuple[LegendEntry, ...]
    stacked: Stacked | None
    grouped: Grouped | None
    lines: MatrixLines | None


def _cell_values(matrix: Matrix) -> list[list[int | None]]:
    return [[None if cell.missing else cell.value for cell in row.cells] for row in matrix.rows]


def stacked(matrix: Matrix) -> Stacked:
    values = _cell_values(matrix)
    largest = max((row.total for row in matrix.rows), default=0) or 1
    track = TREND_WIDTH - STACKED_LABEL_WIDTH - STACKED_TOTAL_WIDTH
    rows = []
    for index, row in enumerate(matrix.rows):
        top = index * STACKED_ROW_HEIGHT + (STACKED_ROW_HEIGHT - STACKED_BAR_HEIGHT) / 2
        x = float(STACKED_LABEL_WIDTH)
        parts = []
        for column_index, value in enumerate(values[index]):
            if not value:
                continue
            width = track * value / largest
            parts.append(
                StackPart(
                    x=_n(x),
                    width=_n(width),
                    series=series_class(column_index),
                    column=matrix.columns[column_index],
                    value=value,
                    url=row.cells[column_index].url,
                )
            )
            x += width
        rows.append(
            StackRow(
                label=row.label,
                short_label=_short(row.label),
                y=_n(top),
                text_y=_n(top + STACKED_BAR_HEIGHT - 5),
                parts=tuple(parts),
                total=row.total,
                total_x=_n(x + 6),
            )
        )
    return Stacked(rows=tuple(rows), height=max(len(rows), 1) * STACKED_ROW_HEIGHT)


def grouped(matrix: Matrix) -> Grouped:
    values = _cell_values(matrix)
    maximum = max((value or 0 for row in values for value in row), default=0) or 1
    span = TREND_WIDTH - TREND_PAD_LEFT - TREND_PAD_RIGHT
    plot_height = TREND_HEIGHT - TREND_PAD_TOP - TREND_PAD_BOTTOM
    baseline = TREND_HEIGHT - TREND_PAD_BOTTOM
    slot = span / max(len(matrix.rows), 1)
    bar_width = slot * 0.8 / max(len(matrix.columns), 1)
    step = _label_step(len(matrix.rows))
    groups = []
    for index, row in enumerate(matrix.rows):
        left = TREND_PAD_LEFT + slot * index + slot * 0.1
        bars_ = []
        for column_index, value in enumerate(values[index]):
            height = plot_height * (value or 0) / maximum
            bars_.append(
                GroupBar(
                    x=_n(left + column_index * bar_width),
                    y=_n(baseline - height),
                    width=_n(max(bar_width - 1, 1)),
                    height=_n(height),
                    series=series_class(column_index),
                    column=matrix.columns[column_index],
                    value=value or 0,
                    url=row.cells[column_index].url,
                )
            )
        groups.append(
            BarGroup(
                label=row.label,
                short_label=_short(row.label),
                centre=_n(TREND_PAD_LEFT + slot * index + slot / 2),
                bars=tuple(bars_),
                show_label=index % step == 0,
            )
        )
    return Grouped(groups=tuple(groups), maximum=maximum)


def matrix_lines(matrix: Matrix) -> MatrixLines:
    values = _cell_values(matrix)
    maximum = max((value or 0 for row in values for value in row), default=0) or 1
    span = TREND_WIDTH - TREND_PAD_LEFT - TREND_PAD_RIGHT
    plot_height = TREND_HEIGHT - TREND_PAD_TOP - TREND_PAD_BOTTOM
    divisor = max(len(matrix.rows) - 1, 1)

    def x_of(index: int) -> float:
        return TREND_PAD_LEFT + span * index / divisor

    lines = []
    for column_index, column in enumerate(matrix.columns):
        runs: list[list[Point]] = [[]]
        points = []
        for index, row in enumerate(matrix.rows):
            value = values[index][column_index]
            if value is None:
                runs.append([])
                continue
            point = Point(
                x=x_of(index),
                y=TREND_PAD_TOP + plot_height * (1 - value / maximum),
                label=f"{row.label} · {column}",
                value=value,
                url=row.cells[column_index].url,
            )
            runs[-1].append(point)
            points.append(point)
        polylines = tuple(
            " ".join(f"{p.x:.1f},{p.y:.1f}" for p in run) for run in runs if len(run) >= 2
        )
        lines.append(
            SeriesLine(
                series=series_class(column_index),
                column=column,
                polylines=polylines,
                points=tuple(points),
            )
        )
    step = _label_step(len(matrix.rows))
    axis = tuple(
        Point(x=x_of(index), y=0.0, label=row.label, value=0, url="")
        for index, row in enumerate(matrix.rows)
        if index % step == 0
    )
    return MatrixLines(lines=tuple(lines), axis_labels=axis, maximum=maximum)


def matrix_charts(matrix: Matrix) -> MatrixCharts:
    """Virnas, Kõrvuti and Joon for a matrix, each only where it can be read.

    Two columns at least, or there is nothing to stack or set side by side;
    two rows at least for a line; and no more grouped bars than fit.
    """
    empty = MatrixCharts(views=(), legend=(), stacked=None, grouped=None, lines=None)
    if matrix is None or matrix.is_empty or len(matrix.columns) < 2 or not matrix.grand_total:
        return empty
    keys = [TABLE, STACKED]
    bars_needed = len(matrix.rows) * len(matrix.columns)
    offer_grouped = bars_needed <= GROUPED_MAX_BARS
    offer_lines = len(matrix.rows) >= 2
    if offer_grouped:
        keys.append(GROUPED)
    if offer_lines:
        keys.append(LINE)
    return MatrixCharts(
        views=_views(*keys),
        legend=tuple(
            LegendEntry(series=series_class(index), label=column)
            for index, column in enumerate(matrix.columns)
        ),
        stacked=stacked(matrix),
        grouped=grouped(matrix) if offer_grouped else None,
        lines=matrix_lines(matrix) if offer_lines else None,
    )
