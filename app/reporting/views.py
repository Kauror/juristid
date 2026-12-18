"""The Statistika workspace: five tabs, two drill-through lists, four exports.

Every view here is ``@login_required`` and authorizes as
``viewer_for(request)``. Until docs/adr/0181 they were ``@gate_required`` and
rendered for a shared-gate session that had chosen no persona, as a department
scope of NORMAL records. Under one internal read policy the statistics are
business content like any other: a session that has not said who is reading
is sent to the persona chooser, and every authorized internal user then sees
the same figures (Stage-2E brief 11).

Views do no arithmetic. They parse the URL into a ``ReportingContext``, ask
``services.compute`` for results, and render. Everything a number means is
decided in the catalogue and the selectors, which is what makes the tests able
to assert it without a browser.
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import date
from typing import Any
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse, StreamingHttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_safe

from app.audit.access import record_export
from app.core.decorators import viewer_for
from app.core.request_params import digits_or_none
from app.reporting import charts, exports, filters, overview_strip, services
from app.reporting import context as reporting_context
from app.reporting import metric_catalogue as metric_keys
from app.reporting.context import ReportingContext
from app.reporting.metric_catalogue import CATALOGUE, deferred_metrics, definition
from app.reporting.metric_types import MetricResult
from app.reporting.selectors import (
    archive,
    documents,
    historical,
    management,
    quality,
    sent_opinions,
)
from app.reporting.selectors import submissions as submission_selectors
from app.workflow.dates import year_from

PAGE_SIZE = 50

#: The metrics the overview strip and rail read. Existing catalogued
#: definitions, read for their value and their own drill-through — not a second
#: arithmetic taken beside them (app/reporting/overview_strip.py).
OVERVIEW_STRIP_METRICS = [
    metric_keys.ACTIVE_FULL_MATTERS,
    metric_keys.NEW_NATIVE_FULL_MATTERS,
    metric_keys.SUBMISSIONS_SENT,
]


def compute_many_by_key(keys: list[str], context: ReportingContext) -> dict[str, MetricResult]:
    """The same results ``compute_many`` returns, addressable by key.

    The strip names the figures it wants rather than depending on list order,
    which is what stops a metric added to the group above silently shifting
    every caption down one.
    """
    return {key: services.compute(key, context) for key in keys}


#: The tab strip, in reading order: what happened, about what, by whom, out of
#: what material, and where the data falls short.
#: Renamed by the v2 design, which names five tabs — Ülevaade, Teemad, Tegevus,
#: Ajalugu, Definitsioonid (02-EKRAANID §E). Andmekvaliteet is not in that list
#: and is kept: it is a working page, and a tab strip that dropped it would hide
#: it rather than retire it (docs/design-v2-compatibility.md, DS-07).
#:
#: Definitsioonid moved from a quiet button in the head onto the strip, because
#: the design names it as one of the five and because it is a destination like
#: the others rather than an action.
TABS: tuple[tuple[str, str, str], ...] = (
    ("arvamused", "Ülevaade", "reporting:dashboard"),
    ("ulevaade", "Seis", "reporting:overview"),
    ("teemad", "Teemad", "reporting:matters"),
    ("tegevus", "Tegevus", "reporting:activity"),
)

#: The three pages that describe the data rather than Koda's work (owner,
#: 2026-11-17): reached from Haldus → Rakendus, and showing only each other.
ADMIN_TABS: tuple[tuple[str, str, str], ...] = (
    ("ajalooline", "Ajalugu", "reporting:historical"),
    ("andmekvaliteet", "Andmekvaliteet", "reporting:quality"),
    ("definitsioonid", "Definitsioonid", "reporting:definitions"),
)
ADMIN_TAB_KEYS = frozenset(key for key, _, _ in ADMIN_TABS)


def tab_links(
    tabs: tuple[tuple[str, str, str], ...], active: str, context: ReportingContext
) -> list[dict[str, Any]]:
    """The tab strip, each tab carrying the page's period (UX-15).

    The year-based tabs share one filter state and get all of it. Ülevaade reads
    its period in its own words (`opinion_stats.parse_period`), so it is handed
    the same span in those — a year, or the days from 1 January to the end —
    and nothing when the span is not one it can show. It never receives this
    page's «periood=kaesolev», which it would silently read as the last 12 months.
    """
    filter_query = urlencode(context.query_params())
    links = []
    for key, label, route in tabs:
        if route == "reporting:dashboard":
            query = urlencode(sent_opinions.period_params(context) or {})
        else:
            query = filter_query
        links.append(
            {
                "key": key,
                "label": label,
                "url": reverse(route) + (f"?{query}" if query else ""),
                "active": key == active,
            }
        )
    return links


def _shell(request: HttpRequest, context: ReportingContext, tab: str) -> dict[str, Any]:
    """Everything every Statistika page needs around its own content."""
    # Derived once and handed to both controls, so the year list and the quick
    # strip cannot disagree about which periods are on offer.
    years = filters.available_years(context)
    return {
        "reporting": context,
        "tabs": ADMIN_TABS if tab in ADMIN_TAB_KEYS else TABS,
        "tab_links": tab_links(ADMIN_TABS if tab in ADMIN_TAB_KEYS else TABS, tab, context),
        # Ajalugu, Andmekvaliteet and Definitsioonid are Haldus destinations
        # (docs/adr/0221): their pages keep the Haldus sidebar.
        "in_haldus": tab in ADMIN_TAB_KEYS,
        "active_tab": tab,
        "period_options": filters.period_options(
            context,
            also_offered=[
                *(year.key for year in years),
                # «Vali periood» names a chosen span itself (KO 18.12.2026).
                *([context.period.key] if filters.is_chosen_span(context) else []),
            ],
        ),
        "chosen_span": filters.is_chosen_span(context),
        # What «Vali periood» must carry so choosing days keeps every other filter.
        "period_carried": filters.hidden_inputs(context, exclude=(reporting_context.PARAM_PERIOD,)),
        "available_years": years,
        "chips": filters.chips(context),
        "hidden_inputs": filters.hidden_inputs(context),
        # The whole filter state, for links that change one thing and must keep
        # everything else: the tab strip, the export button, the definitions.
        "filter_query": urlencode(context.query_params()),
        "query_string": request.GET.urlencode(),
        "nav_active": "haldus" if tab in ADMIN_TAB_KEYS else "statistika",
        **filters.options(context, tab),
    }


def _bars(results: list[MetricResult]) -> list[dict[str, Any]]:
    """Pair each composition result with its geometry and its text alternative.

    Done here rather than in the template because a template that computes a
    bar width is a template that can compute it differently from the one next
    to it.
    """
    items = []
    for result in results:
        rows = charts.bars(result)
        views = charts.composition_views(result, rows)
        items.append(
            {
                "result": result,
                "bars": rows,
                "summary": charts.summarise(result),
                "has_notes": any(bar.note for bar in rows),
                # The block's other views, drawn from the same rows (KO 17.12.2026).
                "views": views,
                "donut": charts.donut(result)
                if any(view.key == charts.SECTOR for view in views)
                else None,
            }
        )
    # Only what the period can show (KO 17.12.2026): a chart with nothing to
    # draw is left out rather than shown as an empty card.
    return [item for item in items if item["bars"]]


def _tables(results: list[MetricResult]) -> list[dict[str, Any]]:
    """Each Ülevaade table with the «kokku» its rows are read against.

    A table whose rows include the unknown bucket — «Menetlusliik määramata»,
    «Klassifitseerimata» — covers its whole population, so «kokku» is the
    population and not the metric's value, which counts the classified rows
    only. Printing the value made «kokku 4» sit above rows adding up to 12
    (QA-STATS-07). Nothing is recomputed: both numbers are the selector's.

    ``overlapping`` says when a Matter can sit in more than one row (a Matter
    in two policy areas is in both), so rows adding up to more than «kokku»
    is stated rather than left to look like an error.
    """
    tables = []
    for result in results:
        if not result.segments:
            continue  # nothing for this period (KO 17.12.2026)
        covers_population = any(segment.is_unknown for segment in result.segments)
        total = result.population_count if covers_population else result.value
        tables.append(
            {
                "result": result,
                "total": total,
                "overlapping": sum(segment.value for segment in result.segments) > total,
            }
        )
    return tables


def _trends(results: list[MetricResult]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for result in results:
        drawn = charts.trend(result)
        if not drawn.is_drawable:
            # A trend needs two measurements (KO 17.12.2026): one year, or
            # none, is not shown at all rather than as «Ühest mõõtmisest trendi
            # ei joonistata».
            continue
        items.append(
            {
                "result": result,
                "trend": drawn,
                "bars": charts.bars(result),
                "columns": charts.columns(result),
                "summary": charts.summarise(result),
                "views": charts.trend_views(drawn),
            }
        )
    return items


def _matrices(results: list[MetricResult]) -> list[dict[str, Any]]:
    """Pair each two-dimensional result with the sentence that describes it.

    The matrix itself was assembled in the selector, totals and all. Nothing is
    computed here — a view that added up a column would be a second arithmetic
    for a number the selector already produced (brief 54).

    A result with no matrix, or an empty one, is left out (KO 17.12.2026:
    show only what the period can show); the page hides a section left with
    nothing in it.
    """
    return [
        {
            "result": result,
            "matrix": result.matrix,
            "summary": charts.describe_matrix(result),
            "charts": charts.matrix_charts(result.matrix),
        }
        for result in results
        if result.matrix is not None and not result.matrix.is_empty
    ]


# ---------------------------------------------------------------------------
# Tabs
# ---------------------------------------------------------------------------


@require_safe
@login_required
def overview(request: HttpRequest) -> HttpResponse:
    """Ülevaade — counts and tables, and nothing that has to be interpreted.

    The v2 design took the charts off this page. What replaced them is the same
    catalogued metrics read as tables: `Uued teemad kuude lõikes`, `Teemad
    valdkonniti` and `Menetlusliigid` are three existing metric results whose
    segments each carry the list they counted, printed as rows instead of bars
    (02-EKRAANID §E).

    Beside them, two columns of plain counts and a foldout that says what the
    words mean. No chart, no target, no comparison with a colleague.
    """
    context = reporting_context.from_request(request)
    viewer = viewer_for(request)
    today = timezone.localdate()

    cards = compute_many_by_key(OVERVIEW_STRIP_METRICS, context)
    tables = [
        services.compute(metric_keys.NEW_NATIVE_FULL_MATTERS_BY_MONTH, context),
        services.compute(metric_keys.MATTERS_BY_POLICY_AREA, context),
        services.compute(metric_keys.MATTERS_BY_TRACK, context),
    ]
    period_label = "kõik aastad" if context.period.is_all else context.period.label
    # «Aruandlus <this year>» counts this year whatever the page period is
    # (owner decision D2, QA-STATS-01): the same catalogued metric, read over
    # the heading's year with every other filter kept. On the default period
    # that is the strip's own result, so nothing is computed twice.
    this_year = reporting_context.Period(str(today.year), str(today.year), today.year, today.year)
    if (context.period.start_year, context.period.end_year) == (today.year, today.year):
        reporting_year = cards
    else:
        reporting_year = compute_many_by_key(
            [metric_keys.SUBMISSIONS_SENT], context.with_period(this_year)
        )

    # The strip and the rail both print «teemat töövõiduga» this year: one
    # count for both (2026-10-28 audit, D-02).
    victory = overview_strip.victory_figure(viewer, today, context=context)

    return render(
        request,
        "reporting/overview.html",
        {
            **_shell(request, context, "ulevaade"),
            "seis": overview_strip.strip(
                cards, viewer, today, period_label, context=context, victory=victory
            ),
            "tables": _tables(tables),
            "rail": overview_strip.rail(
                viewer, today, reporting_year, context=context, victory=victory
            ),
            "people": services.compute(metric_keys.MATTERS_BY_OWNER, context),
            "people_period": period_label,
            "export_url": exports.export_url(context, "teemad"),
        },
    )


@require_safe
@login_required
def matters(request: HttpRequest) -> HttpResponse:
    context = reporting_context.from_request(request)
    page = services.matters_page(context)

    return render(
        request,
        "reporting/matters.html",
        {
            **_shell(request, context, "teemad"),
            "cards": page.cards,
            "trends": _trends(page.trends),
            "matrices": _matrices(page.matrices),
            "compositions": _bars(page.charts),
            "organisation_tables": _bars(page.tables),
            "composition_matrices": _matrices(page.groups.get("composition_matrices", [])),
            "export_url": exports.export_url(context, "teemad"),
        },
    )


@require_safe
@login_required
def activity(request: HttpRequest) -> HttpResponse:
    """Koja tegevus — canonical Submissions, then the archive, kept apart.

    The archive block has its own heading, its own date basis and its own
    wording. An archived letter is evidence Koda holds; a Submission is Koda
    asserting it sent something. Rendering them in one section would invite
    exactly the addition the data model refuses (brief 24, 39).
    """
    context = reporting_context.from_request(request)
    page = services.activity_page(context)

    return render(
        request,
        "reporting/activity.html",
        {
            **_shell(request, context, "tegevus"),
            "cards": page.cards,
            "trends": _trends(page.trends),
            "compositions": _bars(page.charts),
            "archive_trends": _trends(page.groups.get("archive_trends", [])),
            "archive_compositions": _bars(page.groups.get("archive_charts", [])),
            "archive_matrices": _matrices(page.groups.get("archive_matrices", [])),
            "recipient_tables": _bars(page.tables),
            "deadline_compositions": _bars(page.groups.get("deadline_charts", [])),
            "comparisons": page.comparisons,
            "volume_matrices": _matrices(page.groups.get("volume_matrices", [])),
            # The opinions «Saadetud arvamusi» counts, one row each (r101,
            # DATA-05); the registered documents' CSV is on «Arvamuste loend».
            "export_url": exports.export_url(context, SENT_OPINIONS_EXPORT),
        },
    )


@require_safe
@login_required
def historical_materials(request: HttpRequest) -> HttpResponse:
    context = reporting_context.from_request(request)
    page = services.historical_page(context)
    trend_keys = {metric_keys.LEGACY_SOURCE_PAGES_BY_YEAR}

    return render(
        request,
        "reporting/historical.html",
        {
            **_shell(request, context, "ajalooline"),
            "cards": page.cards,
            "trends": _trends([r for r in page.charts if r.key in trend_keys]),
            "compositions": _bars([r for r in page.charts if r.key not in trend_keys]),
            "distributions": page.tables,
            "export_url": exports.export_url(context, "materjalid"),
        },
    )


#: Card notes Andmekvaliteet does not print (UX-002, 2026-11-26; the two
#: «teadlik valik» sentences 2026-11-28). The metrics still carry them — on the
#: other tabs and in the CSV — so this is the page leaving sentences out, not the
#: measurement changing. A note is left out when it contains one of these.
QUALITY_PAGE_OMITTED_NOTES = frozenset(
    {
        archive.NOT_A_SUBMISSION_NOTE,
        archive.EMPTY_NOTE,
        documents.INTAKE_READ_NOTE,
        documents.INTAKE_DELIBERATE_NOTE,
    }
)


def _without_notes(results: list[MetricResult], omitted: frozenset[str]) -> list[MetricResult]:
    return [
        dataclasses.replace(
            result,
            notes=tuple(n for n in result.notes if not any(o in n for o in omitted)),
        )
        for result in results
    ]


@require_safe
@login_required
def data_quality(request: HttpRequest) -> HttpResponse:
    context = reporting_context.from_request(request)
    page = services.quality_page(context)

    return render(
        request,
        "reporting/quality.html",
        {
            **_shell(request, context, "andmekvaliteet"),
            "cards": _without_notes(page.cards, QUALITY_PAGE_OMITTED_NOTES),
            "compositions": _bars(page.charts),
            "extraction": _without_notes(page.tables, QUALITY_PAGE_OMITTED_NOTES),
            "extraction_states": charts.bars(
                _extraction_chart(context),
            ),
            "queues": context.shared("quality.queues", lambda: quality.queues(context)),
            "deferred": deferred_metrics(),
            "export_url": exports.export_url(context, "andmekvaliteet"),
        },
    )


def _extraction_chart(context: ReportingContext) -> MetricResult:
    """The five extraction states as one composition, adding up to the total.

    Assembled here rather than as a catalogue metric because it is a *view* of
    five metrics that each have their own definition, not a sixth measurement.
    Giving it a definition of its own would put a number in the catalogue whose
    meaning is "the other five, side by side".
    """
    total = context.shared(
        "documents.visible_versions", lambda: documents.visible_versions(context).count()
    )
    return MetricResult(
        definition=definition(metric_keys.EXTRACTION_ELIGIBLE),
        value=total,
        population_count=total,
        segments=documents.extraction_states(context),
        as_of=context.now,
    )


# ---------------------------------------------------------------------------
# Drill-through lists
# ---------------------------------------------------------------------------


def _uuid_param(request: HttpRequest, name: str) -> uuid.UUID | None:
    raw = request.GET.get(name, "").strip()
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise Http404("Tundmatu viide.") from None


def _year_param(request: HttpRequest) -> int | None:
    """``?aasta=`` as a supported year, or nothing.

    This surface refuses rather than dropping the filter, because it is a
    drill-through: arriving here from a chart with a year that cannot be read
    means the link was edited, and showing every year instead would answer a
    question nobody asked. A year outside the supported range is the same kind
    of unreadable as a word — it used to pass through and raise inside the ORM
    instead (CORR-02).
    """
    raw = request.GET.get("aasta", "").strip()
    if not raw:
        return None
    year = year_from(raw)
    if year is None:
        raise Http404("Tundmatu aasta.")
    return year


@require_safe
@login_required
def submissions_list(request: HttpRequest) -> HttpResponse:
    """Sent Submissions, as this statistic counted them.

    This was once the product's only list of them, and is no longer: Arvamused
    is a workspace of its own (app/submissions/workspace_views.py). It stays,
    because a drill-through has to be *the statistic's own* population — same
    reporting context, same filters, same period — and the workspace answers a
    different question with a different default. Sending a reader from a chart
    to a list built by other rules is how a number and the rows behind it start
    disagreeing (brief 39).
    """
    context = reporting_context.from_request(request)
    selection = _submission_selection(request)
    rows = submission_selectors.list_rows(context, **selection)
    paginator = Paginator(rows, PAGE_SIZE)
    page = paginator.get_page(_page_number(request.GET.get("leht")))

    query = request.GET.copy()
    query.pop("leht", None)

    return render(
        request,
        "reporting/submission_list.html",
        {
            **_shell(request, context, "tegevus"),
            "page": page,
            "paginator": paginator,
            "total": paginator.count,
            "query_string": query.urlencode(),
            "export_url": exports.export_url(
                context,
                "arvamused",
                aasta=request.GET.get("aasta", ""),
                saaja=request.GET.get("saaja", ""),
                arvamus=request.GET.get("arvamus", ""),
                kuu=request.GET.get("kuu", ""),
                kuni=request.GET.get("kuni", ""),
            ),
        },
    )


def _submission_selection(request: HttpRequest) -> dict[str, Any]:
    """The submission list's own narrowing, shared by the list and its CSV.

    ``kuu`` (1–12) and ``kuni`` (``MM-DD``, inclusive) only make sense inside a
    year — they are the month × year table's cells and the same-period
    comparison's two sides (docs/adr/0160) — so either one without ``aasta``,
    or one that names no real day of that year, is a link nobody drew and is
    refused rather than widened.
    """
    year = _year_param(request)
    month: int | None = None
    through: date | None = None
    raw_month = request.GET.get("kuu", "").strip()
    raw_through = request.GET.get("kuni", "").strip()
    if (raw_month or raw_through) and year is None:
        raise Http404("Kuu või lõppkuupäev vajab aastat.")
    if raw_month:
        # ASCII digits only: `²` passed `isdigit()` and raised in `int()`
        # (QA-SUBDOCS-01).
        month = digits_or_none(raw_month, minimum=1, maximum=12)
        if month is None:
            raise Http404("Tundmatu kuu.")
    if raw_through:
        parts = raw_through.split("-")
        if year is None or len(parts) != 2:
            raise Http404("Tundmatu lõppkuupäev.")
        try:
            through = date(year, int(parts[0]), int(parts[1]))
        except ValueError:
            raise Http404("Tundmatu lõppkuupäev.") from None
    return {
        "year": year,
        "recipient_id": _uuid_param(request, "saaja"),
        "kind": request.GET.get("arvamus", "").strip(),
        "month": month,
        "through": through,
    }


@require_safe
@login_required
def metric_rows(request: HttpRequest) -> HttpResponse:
    """The rows one group of a management metric counted (docs/adr/0160).

    For the groups no existing list can express — a day bucket, an answer that
    cannot be verified, a year's European Matters. The rows are the observation
    list the number was taken from, under the same reporting context, so the
    total here is the number on the card.
    """
    context = reporting_context.from_request(request)
    key = request.GET.get(management.PARAM_METRIC, "").strip()
    group = request.GET.get(management.PARAM_GROUP, "").strip()
    year = request.GET.get(management.PARAM_YEAR, "").strip()
    listing = management.metric_rows(context, key, group, year)
    paginator = Paginator(listing.rows, PAGE_SIZE)
    page = paginator.get_page(_page_number(request.GET.get("leht")))

    query = request.GET.copy()
    query.pop("leht", None)
    tab = "teemad" if key in services.MATTERS_COMPOSITION_MATRICES else "tegevus"

    return render(
        request,
        "reporting/metric_rows.html",
        {
            **_shell(request, context, tab),
            "listing": listing,
            "metric": definition(key),
            "page": page,
            "paginator": paginator,
            "total": paginator.count,
            "query_string": query.urlencode(),
            "export_url": exports.export_url(
                context,
                "loend",
                **{
                    management.PARAM_METRIC: key,
                    management.PARAM_GROUP: group,
                    management.PARAM_YEAR: year,
                },
            ),
        },
    )


def _materials_selection(request: HttpRequest) -> dict[str, str]:
    """`failityyp` and `seisund`, each one this report knows, or a 404.

    One reader for the list and its CSV. The list refused an unknown state and
    the export did not, and neither refused an unknown file type: both reached
    a lookup table with the typed value and were a 500 (ENG-046).
    """
    selection = {
        "file_type": request.GET.get("failityyp", "").strip().upper(),
        "state": request.GET.get("seisund", "").strip(),
    }
    if selection["state"] and selection["state"] not in historical.MATERIALISATION_LABELS:
        raise Http404("Tundmatu seisund.")
    if selection["file_type"] and selection["file_type"] not in historical.FILE_TYPE_KEYS:
        raise Http404("Tundmatu failitüüp.")
    return selection


@require_safe
@login_required
def materials_list(request: HttpRequest) -> HttpResponse:
    """Historical resource occurrences, filtered exactly as the chart was."""
    context = reporting_context.from_request(request)
    # `sektsioon` is deliberately absent: it is a context dimension and reaches
    # the population through `visible_pages`, so the list and the tab's numbers
    # cannot be narrowed differently.
    selection = _materials_selection(request)

    rows = historical.list_rows(context, **selection)
    paginator = Paginator(rows, PAGE_SIZE)
    page = paginator.get_page(_page_number(request.GET.get("leht")))

    query = request.GET.copy()
    query.pop("leht", None)

    return render(
        request,
        "reporting/material_list.html",
        {
            **_shell(request, context, "ajalooline"),
            "page": page,
            "paginator": paginator,
            "total": paginator.count,
            "selection": selection,
            "state_label": historical.MATERIALISATION_LABELS.get(selection["state"], ""),
            "query_string": query.urlencode(),
            "export_url": exports.export_url(
                context,
                "materjalid",
                failityyp=selection["file_type"],
                seisund=selection["state"],
            ),
        },
    )


# ---------------------------------------------------------------------------
# Definitions and exports
# ---------------------------------------------------------------------------


@require_safe
@login_required
def definitions(request: HttpRequest) -> HttpResponse:
    """The whole catalogue, as the product's own reference page.

    "Kuidas arvutatakse?" on a card opens the entry inline; this is the same
    content as a page, so a definition can be linked to in a message without
    asking somebody to hunt for the card it belongs to.
    """
    context = reporting_context.from_request(request)
    return render(
        request,
        "reporting/definitions.html",
        {
            **_shell(request, context, "definitsioonid"),
            "definitions": sorted(CATALOGUE.values(), key=lambda item: item.label_et),
            "deferred": deferred_metrics(),
        },
    )


#: The reporting context every Statistika CSV is built under
#: (`reporting_context.from_request`, the only reader of those parameters).
#: Tegevus's CSV: every sent opinion its «Saadetud arvamusi» card counts.
SENT_OPINIONS_EXPORT = "saadetud-arvamused"

_CONTEXT_FILTERS = frozenset(
    {
        reporting_context.PARAM_PERIOD,
        reporting_context.PARAM_RECORD_MODE,
        reporting_context.PARAM_ORIGIN,
        reporting_context.PARAM_OWNER,
        reporting_context.PARAM_POLICY_AREA,
        reporting_context.PARAM_STAGE,
        reporting_context.PARAM_TRACK,
        reporting_context.PARAM_TAG,
        reporting_context.PARAM_SECTION,
        reporting_context.PARAM_FILE_TYPE,
    }
)

#: The parameter names each CSV honours, for its audit row: the context, plus
#: what `_export_csv` reads for that slug (`_submission_selection`,
#: `_materials_selection`, the metric list's three). Anything else on the
#: address is counted on the row, never named (`app.audit.access`, B-01).
EXPORT_FILTERS: dict[str, frozenset[str]] = {
    "teemad": _CONTEXT_FILTERS,
    "arvamused": _CONTEXT_FILTERS | {"aasta", "kuu", "kuni", "saaja", "arvamus"},
    SENT_OPINIONS_EXPORT: _CONTEXT_FILTERS,
    "loend": _CONTEXT_FILTERS
    | {management.PARAM_METRIC, management.PARAM_GROUP, management.PARAM_YEAR},
    "materjalid": _CONTEXT_FILTERS | {"failityyp", "seisund"},
    "andmekvaliteet": _CONTEXT_FILTERS,
}


@require_safe
@login_required
def export(request: HttpRequest, slug: str) -> StreamingHttpResponse:
    """One CSV, from the same selectors and the same filters as the page.

    Each file served writes one ``EXPORT_GENERATED`` row: the slug, the row
    count and the filter names, never a cell (`app.audit.access`, B-01). An
    unknown slug is a 404 and writes nothing; a HEAD writes nothing.
    """
    response = _export_csv(request, slug)
    record_export(
        request,
        export=f"reporting.{slug}",
        file_format="csv",
        rows=response.row_count,
        params=request.GET,
        honoured=EXPORT_FILTERS.get(slug, _CONTEXT_FILTERS),
    )
    return response


def _export_csv(request: HttpRequest, slug: str) -> exports.CsvExport:
    context = reporting_context.from_request(request)

    if slug == "teemad":
        return exports.matters_csv(context)
    if slug == "arvamused":
        return exports.submissions_csv(context, **_submission_selection(request))
    if slug == SENT_OPINIONS_EXPORT:
        return exports.sent_opinions_csv(context)
    if slug == "loend":
        key = request.GET.get(management.PARAM_METRIC, "").strip()
        listing = management.metric_rows(
            context,
            key,
            request.GET.get(management.PARAM_GROUP, "").strip(),
            request.GET.get(management.PARAM_YEAR, "").strip(),
        )
        return exports.metric_rows_csv(listing, key)
    if slug == "materjalid":
        return exports.materials_csv(context, **_materials_selection(request))
    if slug == "andmekvaliteet":
        return exports.quality_csv(context)
    raise Http404("Tundmatu eksport.")


@require_safe
@login_required
def block_csv(request: HttpRequest, key: str) -> StreamingHttpResponse:
    """One block's table as a CSV (KO 17.12.2026), under the page's filters.

    The same read as the tab that shows the block: signed in, the metric is one
    a tab draws as a block, and it is not withheld from this viewer — an
    archive metric for somebody `may_read_archive` refuses is a 404 here as it
    is absent there (docs/adr/0175). One ``EXPORT_GENERATED`` row per file.
    """
    context = reporting_context.from_request(request)
    if key not in services.BLOCK_METRICS or services.withheld(key, context):
        raise Http404("Tundmatu plokk.")
    response = exports.block_csv(
        services.compute(key, context), trend=key in services.TREND_BLOCK_METRICS
    )
    record_export(
        request,
        export=f"reporting.plokk.{key}",
        file_format="csv",
        rows=response.row_count,
        params=request.GET,
        honoured=_CONTEXT_FILTERS,
    )
    return response


def _page_number(raw: Any) -> Any:
    """A page below 1 is the first page, not the last (live user test L-177)."""
    try:
        return max(int(str(raw)), 1)
    except (TypeError, ValueError):
        return raw
