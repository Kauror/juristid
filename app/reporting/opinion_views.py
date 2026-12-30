"""Statistika's first page: Koda's opinions, from Juristid's own records (owner, 2026-11-16).

`/statistika/` — the period's four figures beside the comparison period's,
what went out month by month, the long-term trends from 2011 and the records;
`/statistika/arvamused-valja/` — the opinions any of those figures counted.

Both read `app.reporting.opinions` (the one reader of sent opinions) and
`app.reporting.opinion_stats` (the arithmetic), for the Teemad the signed-in
reader may see and nobody else's. Every control is a link or a GET form: the
period, the lawyer and the trend range live in the URL.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from app.ai_helpers import results
from app.audit.access import record_export
from app.core.decorators import viewer_for
from app.core.http import content_disposition
from app.core.xlsx_safety import workbook_response
from app.reporting import (
    chart_spec,
    chart_svg,
    chart_workbook,
    classification,
    opinions,
    period_bar,
    proposal_outcomes,
    spec_views,
)
from app.reporting import opinion_stats as stats

TREND_SPANS = {"5": "Viimased 5 aastat", "10": "Viimased 10 aastat", "koik": "Alates 2011"}
DEFAULT_TREND = "koik"


def _period_query(period: stats.Period) -> dict[str, str]:
    if period.key == "aasta":
        return {"periood": "aasta", "aasta": str(period.year)}
    if period.key == "vali":
        return {
            "periood": "vali",
            "alates": period.start.isoformat(),
            "kuni": period.end.isoformat(),
        }
    return {} if period.key == stats.DEFAULT_PERIOD else {"periood": period.key}


def reporting_period(period: stats.Period, today: date) -> str:
    """The same span as the other Statistika tabs name it, or "" (UX-15).

    A calendar year, or days from 1 January to 31 December or to today, carry
    over as ``YYYY`` or ``YYYY-YYYY``; the last twelve months as the tabs' own
    «Viimased 12 kuud»; any other span of days as those days (KO 18.12.2026:
    every tab reads a chosen period). The last 3 and 6 months have no equal
    there, so the tab opens on its own default.
    """
    from app.reporting.context import DAY_SEPARATOR, PERIOD_TWELVE_MONTHS

    if period.key == "aasta" and period.year is not None:
        return str(period.year)
    if period.key == "12":
        return PERIOD_TWELVE_MONTHS
    if period.key in stats.QUICK_LABELS:
        return period.key
    if period.key == "vali":
        if (period.start.month, period.start.day) == (1, 1) and period.end in (
            date(period.end.year, 12, 31),
            today,
        ):
            first, last = period.start.year, period.end.year
            return str(first) if first == last else f"{first}-{last}"
        return f"{period.start.isoformat()}{DAY_SEPARATOR}{period.end.isoformat()}"
    return ""


def tab_links(period: stats.Period, jurist: str, today: date) -> list[dict[str, Any]]:
    """The Statistika tabs from this page, each carrying the period it can read (UX-15)."""
    from app.reporting.context import PARAM_PERIOD
    from app.reporting.views import TABS

    carried = reporting_period(period, today)
    links = []
    for key, label, route in TABS:
        if route == "reporting:dashboard":
            url = _url(route, **_period_query(period), jurist=jurist)
        else:
            url = _url(route, **{PARAM_PERIOD: carried})
        links.append({"key": key, "label": label, "url": url, "active": key == "arvamused"})
    return links


def _url(name: str, **params: str) -> str:
    query = urlencode({key: value for key, value in params.items() if value})
    return reverse(name) + (f"?{query}" if query else "")


def _jurist_choices(found: Any) -> list[tuple[str, str, bool, bool]]:
    """The picker's rows as ``(key, label, former, starts_former)``.

    Everybody first, then the people who still work here, then — set off by a
    rule on the first of them — those who no longer do (`opinions.owner_choices`
    already orders them that way).
    """
    rows: list[tuple[str, str, bool, bool]] = [("", "Kõik juristid", False, False)]
    seen_former = False
    for key, label in found.owners:
        former = key in found.former_owners
        rows.append((key, label, former, former and not seen_former))
        seen_former = seen_former or former
    return rows


@dataclass(frozen=True)
class Loaded:
    """The reader's facts, narrowed to one person when the URL names exactly one."""

    facts: list[Any]
    known: dict[Any, Any]
    deadlines: dict[Any, date]
    #: Every person the figures can count for, as ``(owner key, label)``.
    owners: list[tuple[str, str]]
    #: The owner keys among ``owners`` who no longer work here.
    former_owners: frozenset[str]
    #: The owner key the URL resolved to, "" for everybody (QA01-N1).
    jurist: str
    jurist_label: str
    #: Why a name in the URL was not followed ("" when it was, or none was given).
    jurist_notice: str


def _load(request: HttpRequest) -> Loaded:
    return _load_for(request.user, request.GET)


def _load_for(user: Any, params: Any, valdkond: str = "") -> Loaded:
    """The reader's facts, narrowed to one person — by owner key, never by first name —
    and, for the MCP tool only, to the Teemad of one Valdkond (its key)."""
    known = opinions.matter_facts(user)
    facts = opinions.opinion_facts(user, known)
    # Somebody an opinion is credited to may own no Teema (docs/adr/0259): the
    # figures count for them, so the picker and the links know them too.
    people = [*known.values(), *(fact.matter for fact in facts if fact.credited_to)]
    owners = opinions.owner_choices(people)
    former_owners = opinions.former_owner_keys(people)
    jurist, label, notice = opinions.resolve_jurist(str(params.get("jurist", "") or ""), people)
    if valdkond:
        known = {
            key: matter
            for key, matter in known.items()
            if any(area_key == valdkond for area_key, _ in matter.areas)
        }
        facts = [fact for fact in facts if fact.matter.matter_id in known]
    if jurist:
        # An opinion is the person's it is counted for, whoever owns the Teema
        # today; the Teemad themselves are their owner's.
        facts = [fact for fact in facts if fact.matter.owner_key == jurist]
        known = {key: matter for key, matter in known.items() if matter.owner_key == jurist}
    return Loaded(
        facts=facts,
        known=known,
        deadlines=opinions.matter_deadlines(user, known),
        owners=owners,
        former_owners=former_owners,
        jurist=jurist,
        jurist_label=label,
        jurist_notice=notice,
    )


@dataclass(frozen=True)
class Figures:
    """Everything the page draws, worked out once for one request's URL state.

    The page and every download of one of its panels start here, so they read
    the same results for the same URL (UX-005/UX-008, docs/adr/0214 §7).
    """

    today: date
    period: stats.Period
    #: The owner key the URL names ("" for everybody) and its label (QA01-N1).
    jurist: str
    jurist_label: str
    jurist_notice: str
    owners: list[tuple[str, str]]
    former_owners: frozenset[str]
    trend_key: str
    first_year: int
    last_year: int
    summary: stats.Summary
    bars: list[stats.MonthBar]
    bar_owners: list[str]
    flow: list[stats.FlowBar]
    instruments: list[stats.InstrumentRow]
    areas: list[stats.InstrumentRow]
    senders: list[stats.InstrumentRow]
    pressure: stats.Pressure
    decisions: stats.Decisions
    trends: list[stats.Trend]
    records: list[stats.Record]
    #: Every opinion the figures were counted from, whatever the period (the MCP tool lists them).
    facts: list[Any] = field(default_factory=list)

    @property
    def trend_span(self) -> str:
        return f"{self.first_year}–{self.last_year}"

    @property
    def carried(self) -> dict[str, str]:
        """The period and the lawyer, as the URL names them."""
        return {**_period_query(self.period), "jurist": self.jurist}

    @property
    def trend_carried(self) -> dict[str, str]:
        return {"trend": "" if self.trend_key == DEFAULT_TREND else self.trend_key}


def figures(request: HttpRequest) -> Figures:
    """The page's results for this request: the reader's Teemad, the URL's period and lawyer."""
    return figures_for(request.user, request.GET)


def figures_for(user: Any, params: Any, valdkond: str = "") -> Figures:
    """The same results for a reader and the page's own URL parameters (the MCP tool, ADR 0243 §6).

    Nothing here counts anything the page does not: the page and the tool read one function.
    """
    today = timezone.localdate()
    period = stats.parse_period(params, today)
    loaded = _load_for(user, params, valdkond)
    facts, known, deadlines = loaded.facts, loaded.known, loaded.deadlines
    matters = list(known.values())
    trend_key = str(params.get("trend", "") or "")
    trend_key = trend_key if trend_key in TREND_SPANS else DEFAULT_TREND
    last_year = today.year
    first_year = {
        "5": max(stats.FIRST_YEAR, last_year - 4),
        "10": max(stats.FIRST_YEAR, last_year - 9),
        "koik": stats.FIRST_YEAR,
    }[trend_key]
    bars, bar_owners = stats.monthly(facts, period)
    found = stats.trends(facts, matters, deadlines, first=first_year, last=last_year, today=today)
    declined = opinions.declined_facts(user, known)
    return Figures(
        today=today,
        period=period,
        jurist=loaded.jurist,
        jurist_label=loaded.jurist_label,
        jurist_notice=loaded.jurist_notice,
        owners=loaded.owners,
        former_owners=loaded.former_owners,
        trend_key=trend_key,
        first_year=first_year,
        last_year=last_year,
        summary=stats.summary(facts, matters, deadlines, period),
        bars=bars,
        bar_owners=bar_owners,
        flow=stats.flow(facts, matters, period),
        instruments=stats.by_instrument(facts, matters, deadlines, period),
        areas=stats.by_area(facts, matters, deadlines, period),
        senders=stats.by_sender(facts, matters, deadlines, period),
        pressure=stats.pressure(matters, deadlines, period),
        decisions=stats.decisions(facts, declined, period),
        trends=found,
        records=stats.records(facts, found, today),
        facts=facts,
    )


def panels(found: Figures) -> dict[str, chart_spec.ChartSpec]:
    """Every panel's chart spec, by key, in the page's order (docs/adr/0214 §7)."""
    # The charts name the person; the URL carries the key.
    period, jurist = found.period, found.jurist_label
    specs = [
        chart_spec.monthly(found.bars, found.bar_owners, period, jurist, sent=found.summary.sent),
        chart_spec.flow(found.flow, period, jurist),
        chart_spec.group("liigid", found.instruments, period, jurist),
        chart_spec.group("valdkonnad", found.areas, period, jurist),
        chart_spec.group("saatjad", found.senders, period, jurist),
        chart_spec.pressure(found.pressure, period, jurist),
        chart_spec.decisions(found.decisions, period, jurist),
        *(chart_spec.trend(trend, found.trend_span, jurist) for trend in found.trends),
    ]
    return {spec.key: spec for spec in specs}


def panel_views(found: Figures, specs: dict[str, chart_spec.ChartSpec]) -> dict[str, Any]:
    """Each panel's other views, as the other Statistika tabs offer them (KO 18.12.2026).

    The links are the ones the panel's own drawing already carries: a month opens
    its opinions (and one lawyer's segment that lawyer's), a group its opinions.
    """
    carried = found.carried
    owner_keys = {label: key for key, label in found.owners}

    def month_url(index: int, column: int) -> str:
        bar = found.bars[index]
        owners = found.bar_owners
        jurist = found.jurist
        if len(owners) >= 2 and column < len(owners):
            jurist = owner_keys.get(owners[column], jurist)
        return _url(
            "reporting:opinion_rows",
            periood="vali",
            alates=bar.start.isoformat(),
            kuni=bar.end.isoformat(),
            jurist=jurist,
        )

    def group_url(rows: list[Any], param: str) -> spec_views.CellUrl:
        def url(index: int, _column: int) -> str:
            row = rows[index]
            if not (row.key and row.sent):
                return ""
            return _url("reporting:opinion_rows", **{**carried, param: row.key})

        return url

    views: dict[str, Any] = {
        "kuud": spec_views.monthly(specs["kuud"], month_url),
        "voog": spec_views.paired(specs["voog"]),
        "liigid": spec_views.grouping(specs["liigid"], group_url(found.instruments, "liik")),
        "valdkonnad": spec_views.grouping(specs["valdkonnad"], group_url(found.areas, "valdkond")),
        "saatjad": spec_views.grouping(specs["saatjad"], group_url(found.senders, "saatja")),
        "aeg": spec_views.share(specs["aeg"]),
        "otsus": spec_views.share(specs["otsus"]),
    }
    for trend in found.trends:
        key = f"trend-{trend.key}"
        views[key] = spec_views.years(specs[key])
    return views


def panel_data(found: Figures) -> dict[str, Any]:
    """What the panels' own drawings read, each row beside the opinions it counted.

    One reader for the page and for a tile on «Minu statistika töölaud» (docs/adr/0281).
    """

    def grouped(rows: list[Any], param: str) -> list[dict[str, Any]]:
        return [
            {
                "row": row,
                "url": _url("reporting:opinion_rows", **{**found.carried, param: row.key})
                if row.key and row.sent
                else "",
            }
            for row in rows
        ]

    return {
        "summary": found.summary,
        "bars": [
            {
                "bar": bar,
                "url": _url(
                    "reporting:opinion_rows",
                    periood="vali",
                    alates=bar.start.isoformat(),
                    kuni=bar.end.isoformat(),
                    jurist=found.jurist,
                ),
            }
            for bar in found.bars
        ],
        # A closer look at the period (phase 2).
        "flow": found.flow,
        "instruments": grouped(found.instruments, "liik"),
        # Who sends, and about what (phase 3, ADR 0215): confirmed fields only.
        "areas": grouped(found.areas, "valdkond"),
        "senders": grouped(found.senders, "saatja"),
        "pressure": found.pressure,
        "decisions": found.decisions,
    }


def success_block(user: Any, found: Figures, readings: Any = None) -> Any:
    """«Koja arvamuste arvestamine» (ADR 0264): the department's, never one lawyer's."""
    if found.jurist:
        return None
    return proposal_outcomes.success(user, found.facts, found.period, readings)


def proposal_block(user: Any, found: Figures, readings: Any = None) -> Any:
    """«Koja ettepanekute arvestamine» (ADR 0264): the department's, never one lawyer's."""
    if found.jurist:
        return None
    return proposal_outcomes.block(
        user,
        found.period,
        lambda **params: _url("reporting:proposal_rows", **_period_query(found.period), **params),
        readings,
    )


#: Ülevaade's own keys for the periods the other tabs name differently.
_SIDE_PERIODS = {"3": "3kuud", "6": "6kuud"}


def side_column(viewer: Any, found: Figures) -> dict[str, Any] | None:
    """The column beside the first figures: «Praegu», «Aruandlus», «Inimesed» and the CSV.

    It stood on «Seis» until 29.12.2026 and reads the same catalogued metrics and register
    populations, for this page's period and person. None for a name that is no person of
    the register (somebody who left before Juristid): those lists cannot be asked for them.
    """
    from app.reporting import context as reporting_context
    from app.reporting import exports, overview_strip, services
    from app.reporting import metric_catalogue as metric_keys

    if found.jurist and not found.jurist.startswith("u:"):
        return None
    period = _SIDE_PERIODS.get(found.period.key) or reporting_period(found.period, found.today)
    context = reporting_context.from_params(
        viewer,
        {
            reporting_context.PARAM_PERIOD: period,
            reporting_context.PARAM_OWNER: found.jurist.removeprefix("u:"),
        },
        today=found.today,
    )
    year = str(found.today.year)
    # «Aruandlus <this year>» counts this year whatever the page's period is (QA-STATS-01).
    this_year = context.with_period(
        reporting_context.Period(year, year, found.today.year, found.today.year)
    )
    # The page has already read this person's opinions: the count is taken from those.
    this_year.shared("sent_opinions.facts", lambda: found.facts)
    sent = services.compute(metric_keys.SUBMISSIONS_SENT, this_year)
    return {
        "blocks": overview_strip.rail(
            viewer, found.today, {metric_keys.SUBMISSIONS_SENT: sent}, context=context
        ),
        "people": services.compute(metric_keys.MATTERS_BY_OWNER, context),
        "people_period": "kõik aastad" if context.period.is_all else context.period.label,
        "export_url": exports.export_url(context, "teemad"),
    }


def record_links(found: Figures) -> list[dict[str, Any]]:
    """Each record with a link to every period that holds it (UX-008).

    The record year of sent opinions opens that calendar year on this page (its
    months, and the same count in the tile); the record month opens the
    opinions it counted, as that month's column does; a record read from a
    trend opens the trend with that year's column marked. The lawyer and the
    trend range travel with every link. A tie links each of its periods: none
    is chosen for the reader.
    """
    out = []
    for record in found.records:
        links = []
        for held in record.periods:
            if record.source == "month" and held.month:
                last = calendar.monthrange(held.year, held.month)[1]
                url = _url(
                    "reporting:opinion_rows",
                    periood="vali",
                    alates=date(held.year, held.month, 1).isoformat(),
                    kuni=date(held.year, held.month, last).isoformat(),
                    jurist=found.jurist,
                )
            elif record.source == "sent":
                url = (
                    _url(
                        "reporting:dashboard",
                        periood="aasta",
                        aasta=str(held.year),
                        jurist=found.jurist,
                        **found.trend_carried,
                    )
                    + "#stat-kuud"
                )
            else:
                url = (
                    _url("reporting:dashboard", **found.carried, **found.trend_carried)
                    + f"#trend-{record.source}-{held.year}"
                )
            links.append({"label": held.label, "url": url})
        out.append({"record": record, "links": links, "shown": links[:3], "rest": links[3:]})
    return out


@login_required
@require_GET
def dashboard(request: HttpRequest) -> HttpResponse:
    readings = results.Readings(request.user)
    from app.reporting.views import TABS

    found = figures(request)
    period, jurist, today = found.period, found.jurist, found.today
    carried, trend_carried = found.carried, found.trend_carried
    summary = found.summary
    specs = panels(found)
    views = panel_views(found, specs)

    def rows_url(**extra: str) -> str:
        return _url("reporting:opinion_rows", **{**carried, **extra})

    return render(
        request,
        "reporting/dashboard.html",
        {
            "tabs": TABS,
            "tab_links": tab_links(period, jurist, today),
            "active_tab": "arvamused",
            "nav_active": "statistika",
            "period": period,
            "period_refusal": stats.period_refusal(request.GET, today),
            # Each panel's title, legend and notes, shared with its downloads.
            "charts": specs,
            # The same views as the other tabs' blocks (KO 18.12.2026).
            "panel_views": views,
            # Every download link carries the page's own state (UX-005).
            "chart_query": chart_query(found),
            "chart_stems": {key: _file_name(spec, found, "")[:-1] for key, spec in specs.items()},
            "rows_url": rows_url(),
            "owner_rows": [{"row": row, "url": rows_url(jurist=row.key)} for row in summary.owners],
            **panel_data(found),
            "side": side_column(viewer_for(request), found),
            "pending_classification": classification.pending_for(request.user).count(),
            "trends": found.trends,
            "trend_items": [
                {
                    "trend": trend,
                    "chart": specs[f"trend-{trend.key}"],
                    "views": views[f"trend-{trend.key}"],
                    "stem": _file_name(specs[f"trend-{trend.key}"], found, "")[:-1],
                }
                for trend in found.trends
            ],
            "records": found.records,
            "record_items": record_links(found),
            # «Koja ettepanekute arvestamine» (ADR 0264): the department's only, never
            # one lawyer's, and only while its helper is on for the whole department.
            "success_block": success_block(request.user, found, readings),
            "proposal_block": proposal_block(request.user, found, readings),
            # The bar every Statistika tab shares (KO 18.12.2026).
            "period_bar": period_bar.for_opinions(
                found,
                lambda **params: _url("reporting:dashboard", **params, **trend_carried),
                quick_labels=stats.QUICK_LABELS,
                period_query=_period_query(period),
                jurist_rows=_jurist_choices(found),
                carried=[(k, v) for k, v in (("jurist", jurist), *trend_carried.items()) if v],
                first_year=stats.FIRST_YEAR,
                form_action=reverse("reporting:dashboard"),
            ),
            "jurist": jurist,
            "jurist_label": found.jurist_label,
            # What «Lisa enda statistika lauale» keeps with a block (docs/adr/0281).
            "board_params": {"jurist": jurist, **trend_carried},
            "jurist_notice": found.jurist_notice,
            "trend_links": [
                {
                    "label": label,
                    "active": found.trend_key == key,
                    "url": _url(
                        "reporting:dashboard",
                        **carried,
                        trend="" if key == DEFAULT_TREND else key,
                    )
                    + "#trendid",
                }
                for key, label in TREND_SPANS.items()
            ],
            "trend": found.trend_key if found.trend_key != DEFAULT_TREND else "",
            "trend_span": found.trend_span,
            "today": today,
            "first_day": date(stats.FIRST_YEAR, 1, 1),
        },
    )


#: The URL parameters a panel download reads: the page's own state, the
#: background of the image and whether the browser is turning it into a PNG.
CHART_PARAMS = ("periood", "aasta", "alates", "kuni", "jurist", "trend", "taust", "kuju")


def chart_query(found: Figures) -> str:
    """The page's URL state, as every download link of its panels carries it."""
    return urlencode(
        {key: value for key, value in {**found.carried, **found.trend_carried}.items() if value}
    )


def _file_name(spec: chart_spec.ChartSpec, found: Figures, extension: str) -> str:
    period = found.period
    if spec.kind == chart_spec.YEARS:
        span = found.trend_span.replace("–", "-")
    elif period.key == "aasta":
        span = str(period.year)
    else:
        span = f"{period.start:%Y%m%d}-{period.end:%Y%m%d}"
    return f"statistika-{spec.key}-{span}.{extension}"


@login_required
@require_GET
def chart_download(request: HttpRequest, key: str, fmt: str) -> HttpResponse:
    """One panel of the page as SVG (PNG is drawn from it in the browser) or Excel (UX-005).

    The same results as the page for the same URL — `figures` over the reader's
    own Teemad — so a file never holds more than the page shows. Every file
    handed over is on the export trail (`record_export`); a table panel has no
    picture and its SVG is a 404.
    """
    found = figures(request)
    spec = panels(found).get(key)
    if spec is None or (fmt == "svg" and spec.is_table):
        raise Http404
    now = timezone.localtime()
    if fmt == "xlsx":
        response = workbook_response(
            chart_workbook.workbook(spec, now), _file_name(spec, found, "xlsx")
        )
        file_format = "xlsx"
    else:
        png = request.GET.get("kuju") == "png"
        svg = chart_svg.render(
            spec, transparent=request.GET.get("taust") == "puudub", generated=now.date()
        )
        response = HttpResponse(svg, content_type="image/svg+xml; charset=utf-8")
        response["Content-Disposition"] = content_disposition(
            "attachment", _file_name(spec, found, "svg")
        )
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        # Opened on its own, the file runs nothing and loads nothing.
        response["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'"
        file_format = "png" if png else "svg"
    record_export(
        request,
        export=f"reporting.chart.{spec.key}",
        file_format=file_format,
        rows=len(spec.categories),
        params=request.GET,
        honoured=CHART_PARAMS,
    )
    return response


#: The opinions list's columns, in order, and how each one sorts.
SORT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("saadetud", "Saadetud"),
    ("teema", "Teema"),
    ("liik", "Liik"),
    ("tahtaeg", "Tähtaeg"),
    ("jurist", "Jurist"),
)
SORT_KEYS: dict[str, Any] = {
    "saadetud": lambda fact: (fact.sent_on, fact.matter.reference),
    "teema": lambda fact: fact.matter.title.casefold(),
    "liik": lambda fact: (fact.matter.instrument.casefold(), fact.sent_on),
    # A row with no deadline sorts before every dated one, either way round.
    "tahtaeg": lambda fact: (fact.deadline is not None, fact.deadline or date.min),
    "jurist": lambda fact: (fact.matter.owner.casefold(), fact.sent_on),
}


@login_required
@require_GET
def opinion_rows(request: HttpRequest) -> HttpResponse:
    """The opinions a figure counted: sent in the period, by the lawyer the URL names."""
    from app.reporting.views import TABS

    today = timezone.localdate()
    period = stats.parse_period(request.GET, today)
    loaded = _load(request)
    facts, jurist = loaded.facts, loaded.jurist
    # The Teemad of the opinions too: one credited to this person may stand on
    # a Teema somebody else owns.
    matters = [*loaded.known.values(), *(fact.matter for fact in facts)]
    kinds = {m.instrument_key: m.instrument for m in matters if m.instrument_key}
    liik = str(request.GET.get("liik", "") or "")
    liik = liik if liik in kinds else ""
    areas = {key: name for m in matters for key, name in m.areas}
    valdkond = str(request.GET.get("valdkond", "") or "")
    valdkond = valdkond if valdkond in areas else ""
    senders = {key: name for m in matters for key, name in m.senders}
    saatja = str(request.GET.get("saatja", "") or "")
    saatja = saatja if saatja in senders else ""
    # The Teema's current owner by id (Seis's owner chip, docs/adr/0214 §6):
    # exact where «jurist» is a name label.
    vastutaja = str(request.GET.get("vastutaja", "") or "")
    owner_names = {str(m.owner_id): m.owner for m in matters if m.owner_id is not None}
    vastutaja = vastutaja if vastutaja in owner_names else ""
    rows = sorted(
        (
            fact
            for fact in facts
            if period.holds(fact.sent_on)
            and (not liik or fact.matter.instrument_key == liik)
            and (not valdkond or valdkond in {key for key, _ in fact.matter.areas})
            and (not saatja or saatja in {key for key, _ in fact.matter.senders})
            and (not vastutaja or str(fact.matter.owner_id) == vastutaja)
        ),
        key=lambda fact: (fact.sent_on, fact.matter.reference),
        reverse=True,
    )
    # Sortable by any column (owner, 2026-11-17): «jarjesta=<column>», a leading
    # «-» for descending. Newest sent first is the default and the tie-break.
    order = str(request.GET.get("jarjesta", "") or "")
    column = order.lstrip("-")
    if column in SORT_KEYS:
        rows = sorted(rows, key=SORT_KEYS[column], reverse=order.startswith("-"))
    else:
        order = ""
    here = {
        **_period_query(period),
        "jurist": jurist,
        "liik": liik,
        "valdkond": valdkond,
        "saatja": saatja,
        "vastutaja": vastutaja,
    }
    headers = []
    for key, label in SORT_COLUMNS:
        current = order.lstrip("-") == key
        descending = order.startswith("-") if current else False
        # A first click sorts dates newest first and text A–Z; a second reverses.
        first = f"-{key}" if key in ("saadetud", "tahtaeg") else key
        target = (key if descending else f"-{key}") if current else first
        headers.append(
            {
                "label": label,
                "url": _url("reporting:opinion_rows", **here, jarjesta=target),
                "sort": ("descending" if descending else "ascending") if current else "",
            }
        )
    return render(
        request,
        "reporting/opinion_rows.html",
        {
            "tabs": TABS,
            "active_tab": "arvamused",
            "nav_active": "statistika",
            "period": period,
            "period_refusal": stats.period_refusal(request.GET, today),
            "jurist": jurist,
            "jurist_label": loaded.jurist_label,
            "jurist_notice": loaded.jurist_notice,
            # Every filter that narrowed the list, by name.
            "liik": " · ".join(
                name
                for name in (
                    kinds.get(liik, ""),
                    areas.get(valdkond, ""),
                    senders.get(saatja, ""),
                    owner_names.get(vastutaja, ""),
                )
                if name
            ),
            "rows": rows,
            # How many the list holds: what every count that links here counted.
            "total": len(rows),
            "headers": headers,
            # An owner from Seis's filter goes back as the page's own «jurist».
            "back_url": _url(
                "reporting:dashboard",
                **_period_query(period),
                jurist=jurist or (f"u:{vastutaja}" if vastutaja else ""),
            ),
        },
    )
