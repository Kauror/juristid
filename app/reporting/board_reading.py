"""One tile of «Minu statistika töölaud», read now, as the person who opens it (docs/adr/0281).

A tile keeps the question. Here it is asked again: by `opinion_views.figures_for` for a panel
of Ülevaade and by `services.compute` for a block or card of Teemad and Tegevus — the functions
those pages call — under the tile's filters and the board's period. Nothing is counted here and
no AI is asked, so a tile shows the number its page shows for the same filters.

What must not be shown is refused here again, whatever the row says: a tile outlives the
moment it was added in. The archive's figures are withheld from who may not read the archive
(docs/adr/0175); «Koja arvamuste arvestamine» and «Koja ettepanekute arvestamine» are the
department's and never one lawyer's (ADR 0264); and a filter that names nobody any more shows
that it cannot be answered, never the whole department's figure under one person's name.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from functools import cached_property
from typing import Any
from urllib.parse import urlencode

from django.urls import reverse

from app.core.dates import format_estonian_date, format_estonian_day
from app.matters import my_statistics, stat_periods
from app.reporting import board_blocks as blocks
from app.reporting import context as ctx
from app.reporting import (
    filters,
    opinion_views,
    proposal_outcomes,
    saved_query,
    services,
    table_present,
    tile_period,
    views,
)
from app.reporting.board_blocks import Block
from app.reporting.charts import BARS, TABLE, VIEW_LABELS, View
from app.reporting.context import ReportingContext
from app.reporting.metric_types import TimeBasis
from app.reporting.models import BoardTile, BoardTileKind
from app.reporting.selectors.sent_opinions import period_params

GONE = "Seda arvu ei saa enam arvutada."
WITHHELD = "Sul ei ole selle ploki andmetele ligipääsu."
TIMED_OUT = "Arvutamine võttis liiga kaua."
EMPTY = "Andmed puuduvad."
POINT_IN_TIME = "Hetkeseis"
ASKED = "Küsi"

#: Each tile's reads are cut off after this long (plan of 25.12.2026).
STATEMENT_TIMEOUT_MS = 10_000


@dataclass(frozen=True)
class Reading:
    """What a tile draws. ``template`` is "" when there is a ``note`` instead of figures."""

    template: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    note: str = ""
    #: The span the figures are for, in the page's words; "" where the drawing says it.
    period: str = ""
    #: The same, on a single number that has a period of its own: said beside the number.
    own_period: str = ""
    #: The filters, as names: «Vastutaja: Mari».
    filters: tuple[str, ...] = ()
    #: The block on its own page, under the same filters and period, and that page's name.
    source_url: str = ""
    source: str = "Statistika"
    #: The switch's buttons, and the view the block opens with when none was chosen.
    views: tuple[Any, ...] = ()
    default_view: str = ""
    legend: tuple[Any, ...] = ()
    #: A catalogued metric's result, for the ⓘ definition.
    result: Any = None


class OwnFigures:
    """The person's own figures for one answer, of whatever periods its tiles have.

    What the figures are counted from is read once, over the days of all the periods together,
    so a period more costs no read more. Each figure is the one its own page shows.
    """

    def __init__(self, person: Any, today: date, periods: list[Any]) -> None:
        self._person, self._today = person, today
        self._first = min((min(p.start, p.comparison.start) for p in periods), default=today)
        self._path = reverse("matters:my_statistics")

    @cached_property
    def _data(self) -> my_statistics.SeriesData:
        return my_statistics.load_series(
            self._person, self._today, self._first, self._today, incoming=False
        )

    @cached_property
    def _present(self) -> my_statistics.PresentState:
        return my_statistics.present_state(self._person, self._today)

    def card(self, key: str, period: Any) -> my_statistics.Card:
        """The card of the block ``key`` for a period this was made with."""
        figure = _own_figure(key)
        if figure.mode == my_statistics.PRESENT:
            return my_statistics.present_card(figure, self._present, period, self._path)
        return my_statistics.counted_card(figure, self._person, self._data, period, self._path)


def own_figures(tiles: list[BoardTile], person: Any, period_key: str, today: date) -> OwnFigures:
    """One read for those of ``tiles`` that are the person's own figures."""
    periods = [
        _own_span(tile.key, person, _tiles_period(tile, person, period_key), today)[0]
        for tile in tiles
        if tile.key.removeprefix(blocks.OWN_PREFIX) in my_statistics.OWN_KEYS
    ]
    return OwnFigures(person, today, periods)


def _tiles_period(tile: BoardTile, person: Any, period_key: str) -> str:
    """The tile's own period where it has one, else the board's."""
    has_own = tile.period and tile_period.of(tile, person) is not None
    return tile.period if has_own else period_key


def read(
    tile: BoardTile, person: Any, period_key: str, today: date, own: OwnFigures | None = None
) -> Reading:
    if tile.kind == BoardTileKind.QUERY:
        return _query(tile, person, period_key, today)
    block = blocks.BLOCKS.get(tile.key)
    if block is None:
        return Reading(note=GONE)
    chosen = _tiles_period(tile, person, period_key)
    if block.is_own:
        own = own or own_figures([tile], person, period_key, today)
        found = _own(block, person, chosen, today, own)
    else:
        found = _block(block, tile, person, chosen, today)
    if tile.period and tile.period == chosen and block.is_number:
        found = replace(found, own_period=_with_days(found.period, chosen, today))
    return found


def _with_days(label: str, key: str, today: date) -> str:
    """«Eelmine nädal 21.12–27.12»: the week moves, so its days are named, over a new year
    with their years."""
    if not label or key != ctx.PERIOD_LAST_WEEK:
        return label
    week = ctx.last_week(today)
    days = [day for day in (week.first_day, week.last_day) if day]
    named = format_estonian_day if days[0].year == days[-1].year else format_estonian_date
    return f"{label} {'–'.join(map(named, days))}"


def _block(block: Block, tile: BoardTile, person: Any, period_key: str, today: date) -> Reading:
    recipe = {str(key): str(value) for key, value in dict(tile.recipe or {}).items()}
    if block.is_opinion:
        return _opinion(block, recipe, person, period_key, today)
    return _metric(block, recipe, person, period_key, today)


# ---------------------------------------------------------------------------
# «Küsi»
# ---------------------------------------------------------------------------


def _query(tile: BoardTile, person: Any, period_key: str, today: date) -> Reading:
    """A saved answer's read, made again as ``person`` (`app.reporting.saved_query`)."""
    try:
        found = saved_query.opened(tile.recipe).read(person, tile.period, period_key, today)
    except saved_query.Withheld:
        return Reading(note=WITHHELD, source=ASKED)
    except saved_query.Stale:
        return Reading(note=GONE, source=ASKED)
    shared: dict[str, Any] = {
        "source": ASKED,
        "period": found.period,
    }
    if not found.table["rows"]:
        return Reading(note=EMPTY, **shared)
    table = table_present.table_view(found.table, 1)
    return Reading(
        template="reporting/_read_table.html",
        data={"table": table},
        views=(
            tuple(View(key=key, label=VIEW_LABELS[key]) for key in (BARS, TABLE))
            if table["bars"]
            else ()
        ),
        **shared,
    )


# ---------------------------------------------------------------------------
# Ülevaade
# ---------------------------------------------------------------------------

#: A panel's body and the group its table reads (`opinion_views.panel_data`).
_GROUP_TABLES = {"liigid": "instruments", "valdkonnad": "areas", "saatjad": "senders"}


def _opinion(
    block: Block, recipe: dict[str, str], person: Any, period_key: str, today: date
) -> Reading:
    if block.department_only and recipe:
        # Never one lawyer's figures (ADR 0264). The page leaves the block out; so does a tile.
        return Reading(note=GONE)
    context = ctx.from_params(person, {ctx.PARAM_PERIOD: period_key}, today=today)
    params = period_params(context)
    if params is None:
        return Reading(note=GONE)
    jurist = recipe.get(blocks.PARAM_JURIST, "")
    found = opinion_views.figures_for(person, {**params, **recipe})
    if found.jurist != jurist:
        # The page would say so and show everybody's figures; a tile that keeps one
        # person's name must not.
        return Reading(note=GONE)
    query = urlencode({**params, **recipe})
    page = f"{reverse('reporting:dashboard')}?{query}"
    names = (f"Vastutaja: {found.jurist_label}",) if jurist else ()

    if block.kind == blocks.SUCCESS:
        return _department(
            opinion_views.success_block(person, found),
            "reporting/_opinion_success_body.html",
            context,
            f"{page}#stat-arvestamine",
        )
    if block.kind == blocks.PROPOSALS:
        return _department(
            opinion_views.proposal_block(person, found),
            "reporting/_proposal_outcomes_body.html",
            context,
            f"{page}#stat-ettepanekud",
        )

    key = block.key.removeprefix(blocks.ULEVAADE_PREFIX)
    specs = opinion_views.panels(found)
    spec = specs[key]
    panel = opinion_views.panel_views(found, specs)[key]
    data: dict[str, Any] = {**opinion_views.panel_data(found), "pv": panel}
    period = context.period.label
    if block.kind == blocks.TREND_PANEL:
        template = "reporting/_panel_trend.html"
        data["trend"] = next(t for t in found.trends if f"trend-{t.key}" == key)
        period = found.trend_span
    elif key in _GROUP_TABLES:
        template = "reporting/_panel_group.html"
        data |= {"items": data[_GROUP_TABLES[key]], "first": spec.category_heading}
    else:
        template = f"reporting/_panel_{key}.html"
    return Reading(
        template=template,
        data=data,
        period=period,
        filters=names,
        source_url=f"{page}#{spec.anchor}",
        views=panel.views,
        default_view=panel.default,
        legend=spec.series if key in ("kuud", "voog") else (),
    )


def _department(found: Any, template: str, context: ReportingContext, url: str) -> Reading:
    if found is None:
        switched_off = not proposal_outcomes.department_wide()
        return Reading(note=GONE if switched_off else EMPTY, period=context.period.label)
    return Reading(
        template=template, data={"block": found}, period=context.period.label, source_url=url
    )


# ---------------------------------------------------------------------------
# «Minu statistika»
# ---------------------------------------------------------------------------


def own_period(context: ReportingContext, today: date) -> Any:
    """The board's period as «Minu statistika» writes one (docs/adr/0223 §11).

    A calendar year stays one, so it is compared with the year before to the same day; so does
    a week from Monday to Sunday, compared with the week before.
    """
    start = context.period.start_date or stat_periods.FIRST_DAY
    end = min(context.period.end_date or today, today)
    whole = start == date(start.year, 1, 1) and end in (today, date(start.year, 12, 31))
    if whole and start.year == end.year:
        return stat_periods.parse({"periood": stat_periods.YEAR, "algus": str(start)}, today)
    if start.weekday() == 0 and (end - start).days == 6:
        return stat_periods.parse({"periood": stat_periods.WEEK, "algus": str(start)}, today)
    asked = {"periood": stat_periods.CUSTOM, "algus": str(start), "kuni": str(end)}
    return stat_periods.parse(asked, today)


def _own_figure(key: str) -> my_statistics.FigureDef:
    return my_statistics.FIGURES[key.removeprefix(blocks.OWN_PREFIX)]


def _own_span(key: str, person: Any, period_key: str, today: date) -> tuple[Any, str]:
    """The period an own figure is counted for, and its name."""
    context = ctx.from_params(person, {ctx.PARAM_PERIOD: period_key}, today=today)
    period = own_period(context, today)
    if _own_figure(key).mode == my_statistics.PRESENT:
        # Known for today only, whatever the board's period: one that reaches today has it.
        return (period if period.is_current else stat_periods.current(today)), POINT_IN_TIME
    return period, context.period.label


def _own(block: Block, person: Any, period_key: str, today: date, own: OwnFigures) -> Reading:
    period, label = _own_span(block.key, person, period_key, today)
    return Reading(
        template="reporting/_own_value.html",
        data={"card": own.card(block.key, period), "period": period},
        period=label,
    )


def suggested_figures(
    person: Any, keys: list[str], period_key: str, today: date
) -> dict[str, list[tuple[str, str]]]:
    """What each suggestion would show: a number, or a few of its rows by name.

    One read of each source for the whole row. A suggestion with nothing to show is left
    out, and the row draws no figure for it.
    """
    context = ctx.from_params(person, {ctx.PARAM_PERIOD: period_key}, today=today)
    found: dict[str, list[tuple[str, str]]] = {}
    spans = {
        key: _own_span(key, person, period_key, today)[0]
        for key in keys
        if blocks.BLOCKS[key].is_own
    }
    own = OwnFigures(person, today, list(spans.values()))
    found |= {key: [("", own.card(key, period).cell.text)] for key, period in spans.items()}
    params = period_params(context)
    if params is not None and any(blocks.BLOCKS[key].is_opinion for key in keys):
        figures = opinion_views.figures_for(person, params)
        found["ulevaade-kuud"] = [(bar.label, str(bar.total)) for bar in figures.bars[-3:]]
        found["ulevaade-saatjad"] = [(row.label, str(row.sent)) for row in figures.senders[:3]]
        success = opinion_views.success_block(person, figures)
        if success is not None:
            found[blocks.SUCCESS_KEY] = [
                (part.label, str(part.count)) for part in success.opinions.parts[:2]
            ]
    return {key: rows for key, rows in found.items() if key in keys and rows}


# ---------------------------------------------------------------------------
# Teemad and Tegevus
# ---------------------------------------------------------------------------


def _metric(
    block: Block, recipe: dict[str, str], person: Any, period_key: str, today: date
) -> Reading:
    context = ctx.from_params(person, {**recipe, ctx.PARAM_PERIOD: period_key}, today=today)
    if services.withheld(block.key, context):
        return Reading(note=WITHHELD)
    if not filters.all_known(context):
        return Reading(note=GONE)
    result = services.compute(block.key, context)
    page = reverse(views.TAB_ROUTES[block.tab])
    url = f"{page}?{urlencode(context.query_params())}"
    shared: dict[str, Any] = {
        "period": _metric_period(result, context),
        "filters": _filter_names(context),
        "result": result,
    }
    if block.kind == blocks.CARD:
        return Reading(
            template="reporting/_metric_value.html",
            data={"result": result},
            source_url=url,
            **shared,
        )
    if block.kind == blocks.COMPARISON:
        return Reading(
            template="reporting/_comparison_value.html",
            data={"result": result},
            source_url=url,
            **shared,
        )
    prepare, template, anchor = _DRAWINGS[block.kind]
    items = prepare([result])
    if not items:
        # The page leaves such a block out (KO 17.12.2026); a tile somebody put there says why.
        return Reading(note=EMPTY, source_url=url, **shared)
    item = items[0]
    offered = item["charts"].views if block.kind == blocks.MATRIX else item["views"]
    return Reading(
        template=template,
        data={"item": item, "wrap_labels": True},
        source_url=f"{url}#{anchor}-{block.key}-heading",
        views=tuple(offered or ()),
        **shared,
    )


_DRAWINGS: dict[str, tuple[Callable[[list[Any]], list[dict[str, Any]]], str, str]] = {
    blocks.TREND: (views._trends, "reporting/_trend_body.html", "trend"),
    blocks.COMPOSITION: (views._bars, "reporting/_composition_body.html", "chart"),
    blocks.MATRIX: (views._matrices, "reporting/_matrix_body.html", "matrix"),
}


def _metric_period(result: Any, context: ReportingContext) -> str:
    """The same words the block's page prints beside its title; «Hetkeseis» for a count of now.

    "" for a figure over a span of its own (this year against last): its drawing names it.
    """
    definition = result.definition
    if definition.respects_period:
        if definition.time_basis == TimeBasis.REPORTING_YEAR:
            return context.period.register_label
        return context.period.label
    return POINT_IN_TIME if definition.time_basis == TimeBasis.POINT_IN_TIME else ""


def _filter_names(context: ReportingContext) -> tuple[str, ...]:
    names = [f"{chip.label}: {chip.value}" for chip in filters.chips(context)]
    owner = filters.owner_name(context)
    return (*((f"Vastutaja: {owner}",) if owner else ()), *names)
