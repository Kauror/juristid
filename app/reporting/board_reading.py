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
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from urllib.parse import urlencode

from django.urls import reverse

from app.reporting import board_blocks as blocks
from app.reporting import context as ctx
from app.reporting import filters, opinion_views, proposal_outcomes, services, views
from app.reporting.board_blocks import Block
from app.reporting.context import ReportingContext
from app.reporting.metric_types import TimeBasis
from app.reporting.models import BoardTile
from app.reporting.selectors.sent_opinions import period_params

GONE = "Seda arvu ei saa enam arvutada."
WITHHELD = "Sul ei ole selle ploki andmetele ligipääsu."
TIMED_OUT = "Arvutamine võttis liiga kaua."
EMPTY = "Andmed puuduvad."
POINT_IN_TIME = "Hetkeseis"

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
    #: The filters, as names: «Vastutaja: Mari».
    filters: tuple[str, ...] = ()
    #: The block on its own page, under the same filters and period.
    source_url: str = ""
    #: The switch's buttons, and the view the block opens with when none was chosen.
    views: tuple[Any, ...] = ()
    default_view: str = ""
    legend: tuple[Any, ...] = ()
    #: A catalogued metric's result, for the ⓘ definition.
    result: Any = None


def read(tile: BoardTile, person: Any, period_key: str, today: date) -> Reading:
    block = blocks.BLOCKS.get(tile.key)
    if block is None:
        return Reading(note=GONE)
    recipe = {str(key): str(value) for key, value in dict(tile.recipe or {}).items()}
    if block.is_opinion:
        return _opinion(block, recipe, person, period_key, today)
    return _metric(block, recipe, person, period_key, today)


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
            opinion_views.success_block(found),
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
