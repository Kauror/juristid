"""The authorized populations every other selector starts from.

**Authorization precedes aggregation, everywhere, without exception.** Every
function in this package begins at ``Matter.objects.visible_to(viewer)`` — or at
a child queryset scoped through its Matter — and only then filters, groups,
counts, ranks, slices or exports. A restricted Matter therefore contributes
nothing to a total, a year bar, an owner tally, a coverage denominator, an
"other" bucket, a CSV row or a byte count.

The failure mode this rules out is specific and easy to miss: counting
everything and hiding rows at render time leaves the hidden rows *inside* the
numbers. Nothing on the screen looks wrong. The count is the disclosure
(master specification 5.2, 18.5, docs/adr/0005).

Two mechanical points that keep it true.

``Matter.objects.visible_to`` collapses a many-to-many join with ``distinct()``,
and the narrowing here can add more joins — a tag, a policy area, a source page.
So every count in this package is either ``distinct().count()`` or
``Count("id", distinct=True)``. A plain ``Count`` over a fanned-out join is not
a smaller mistake for being an arithmetic one.

An unreadable filter empties the population rather than being ignored. A URL
naming an owner id that is not a UUID must not produce a department-wide total
underneath a chip that says one person's name.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
from typing import Any
from urllib.parse import urlencode

from django.core.exceptions import EmptyResultSet
from django.db.models import Count, Max, Min, Q, QuerySet
from django.urls import reverse

from app.core.authorization import scoped_count
from app.core.dates import format_estonian_date
from app.matters.enums import REGISTER_YEAR_ORIGINS, RecordMode
from app.matters.models import Matter
from app.matters.selectors import DATA_CLASS_REAL, UNKNOWN_YEAR, register_year_q
from app.reporting.context import ReportingContext
from app.reporting.metric_types import (
    Comparison,
    Distribution,
    Matrix,
    MetricDefinition,
    MetricResult,
    MetricStatus,
    Segment,
    TimeBasis,
    grade,
)

#: How many bars a composition chart shows before the tail is grouped. The
#: grouped remainder is a real, clickable bucket rather than a silent truncation
#: — a chart that quietly drops its tail reads as complete when it is not
#: (Stage-2E brief, "no silent caps").
TOP_N = 12


#: The context whose metric is being computed, so `count` can reuse its memo.
#: Set only for the duration of one `compute` call (`answering`), never across
#: requests: the memo belongs to the per-request `ReportingContext`.
_ANSWERING: ContextVar[ReportingContext | None] = ContextVar("reporting_answering", default=None)


@contextmanager
def answering(context: ReportingContext) -> Iterator[None]:
    """Let `count` remember answers on this context while one metric is computed."""
    token = _ANSWERING.set(context)
    try:
        yield
    finally:
        _ANSWERING.reset(token)


def count(queryset: QuerySet[Any]) -> int:
    """A count that a join cannot inflate — of distinct keys, asked once per page.

    **Distinct primary keys, not distinct rows (ENG-078).** A join can repeat a
    row, and `DISTINCT` is what stops it inflating a count. Spelled as
    ``queryset.distinct().count()`` it made PostgreSQL de-duplicate every column
    of every row — ``COUNT(*) FROM (SELECT DISTINCT <every matters_matter
    column> …)`` — to answer a question the primary key answers alone. Ordering
    is cleared for the same reason: an ``ORDER BY`` column would join the
    ``DISTINCT``.

    **Asked once per page.** A page's metrics rebuild the same populations —
    one identical statement ran eleven times on `Teemad`. While a metric is
    computed (`answering`), the count is remembered on the request's
    `ReportingContext`, keyed by its exact SQL and parameters: the same
    statement is the same population, and a different filter state is a
    different context that cannot see the memo. Nothing outlives the request.
    """
    keys = queryset.order_by().values("pk").distinct()
    context = _ANSWERING.get()
    if context is None:
        return keys.count()
    try:
        sql, params = keys.query.sql_with_params()
    except EmptyResultSet:
        return 0
    return context.shared(f"count:{sql}:{params!r}", keys.count)


def grouped_count() -> Count:
    """``Count("id", distinct=True)`` — the only counter used for grouping.

    Re-exported from ``app.core.authorization`` rather than spelled out again.
    The rule belongs beside ``apply``, which is what creates the fan-out this
    guards against; this package was the first to learn it and was for a while
    the only one that had.
    """
    return scoped_count()


def grouped_count_over(path: str) -> Count:
    """The same, over a related path, for per-row counts a join could inflate."""
    return Count(path, distinct=True)


# ---------------------------------------------------------------------------
# Matter populations
# ---------------------------------------------------------------------------


def reporting_population(context: ReportingContext) -> QuerySet[Matter]:
    """Everything published statistics may be built from, before any filter.

    The authorization boundary, the real-data boundary and the OneNote archive
    Teemad no figure counts (docs/adr/0285), and nothing else —
    `visible_matters` narrows this by whatever the URL asks for. Split out
    because one caller needs the population *before* its own dimension is
    applied: the `Vastutaja` picker asks which owners are represented here, and
    asking the already-owner-filtered queryset would answer "the one you already
    chose" and leave no way back (app/accounts/selectors.py
    `owner_filter_choices`).
    """
    return Matter.objects.visible_to(context.viewer).real_data().without_onenote_archive()


#: The register's `?andmed=` value that selects what `reporting_population`
#: selects. Every drill-through link carries it (`register_url`): a statistic
#: counts real data only, and a link that opened the register's default —
#: real and TEST together — would list rows the number never counted.
REGISTER_DATA_SCOPE = DATA_CLASS_REAL


def visible_matters(context: ReportingContext) -> QuerySet[Matter]:
    """Every Matter this viewer may read, narrowed by the active filters.

    The period is deliberately *not* applied here. Which field a period means
    depends on the metric's time basis, so applying it at this level would force
    every metric onto the Matter's reporting year — including the ones measured
    on a submission's send date (brief 14).

    **Published statistics are real data only, and that is decided here.**
    Development and testing happen against the same database as real work, and
    a Matter carries `data_class` saying which it is. A figure that counts
    development records is wrong in the way that is hardest to notice: nothing
    on the screen looks broken and the number is simply too big.

    So `real_data()` is applied once, to the population every other selector in
    this package starts from, rather than metric by metric — the same reason
    authorization is applied here and not at render time. A metric added
    tomorrow inherits it without its author having to know the rule exists.

    **The data class is not authorization and the two are not merged.** They
    narrow the same queryset here because a *published statistic* wants both,
    but they answer different questions, and `Matter.objects.visible_to` still
    means exactly what it meant before. The operational surfaces — Teemad, Minu
    töö, Saabunud — deliberately keep showing TEST records, defaulting to
    *Kõik* with an explicit *Andmed* filter, because a developer has to be able
    to see the record they just made (docs/adr/0024, Agent-C brief 28, 63).
    """
    queryset = reporting_population(context)

    if context.owner_unreadable:
        return queryset.none()

    if context.record_mode:
        queryset = queryset.filter(record_mode=context.record_mode)
    if context.origin:
        queryset = queryset.filter(origin=context.origin)
    if context.owner_id is not None:
        queryset = queryset.filter(owner_id=context.owner_id)
    if context.policy_area_key:
        queryset = queryset.filter(policy_areas__key=context.policy_area_key)
    if context.stage_key:
        queryset = queryset.filter(stage__key=context.stage_key)
    if context.track:
        queryset = queryset.filter(track=context.track)
    if context.tag_key:
        queryset = queryset.filter(tags__key=context.tag_key)

    return queryset


def eligible_matters(context: ReportingContext, definition: MetricDefinition) -> QuerySet[Matter]:
    """The visible population, narrowed by the definition's own eligibility.

    The definition's ``eligible_record_modes`` and ``eligible_origins`` are read
    here rather than restated in each metric, which is what makes the catalogue
    load-bearing instead of documentary.
    """
    queryset = visible_matters(context)
    if definition.eligible_record_modes:
        queryset = queryset.filter(record_mode__in=definition.eligible_record_modes)
    if definition.eligible_origins:
        queryset = queryset.filter(origin__in=definition.eligible_origins)
    return queryset


def known_year_q() -> Q:
    """What counts as a *register* reporting year, in one predicate.

    A OneNote-only Matter carries a ``reporting_year`` taken from a page
    timestamp. It is the only date that page has and it is not a reporting
    year, so every year-shaped statistic asks this rather than restating the
    origin list — three metrics restating it is three places for one of them to
    drift (``app.matters.enums.REGISTER_YEAR_ORIGINS``).
    """
    return Q(reporting_year__isnull=False, origin__in=REGISTER_YEAR_ORIGINS)


def in_reporting_year(queryset: QuerySet[Matter], context: ReportingContext) -> QuerySet[Matter]:
    """Narrow to the period, on the Matter's *register* reporting year.

    Matters whose year is not a register year — the OneNote-only ones — fall out
    of every year-bounded population. That is correct rather than convenient:
    their ``reporting_year`` is a page timestamp, and letting it stand in for a
    reporting year is the conflation the brief forbids. The count that fell out
    is reported as a note beside the metric rather than disappearing.
    """
    if context.period.is_day_range:
        # A register year cannot be cut at a day: within a chosen span of days a
        # Teema counts by the day it arrived (KO 18.12.2026, ADR 0261).
        return in_received_date(queryset, context)
    start, end = context.period.start_year, context.period.end_year
    if start is None or end is None:
        return queryset
    return queryset.filter(register_year_q(start=start, end=end))


def in_received_date(queryset: QuerySet[Matter], context: ReportingContext) -> QuerySet[Matter]:
    """Narrow to the period on the day the material actually arrived."""
    if context.period.is_all:
        return queryset
    return queryset.filter(
        received_date__gte=context.period.start_date,
        received_date__lte=context.period.end_date,
    )


#: Which narrowing each Matter time basis implies. A metric whose basis is not
#: listed is not narrowed by the period at all, which is why POINT_IN_TIME and
#: WHOLE_CORPUS metrics need no special case anywhere else.
_MATTER_PERIOD_FILTERS = {
    TimeBasis.REPORTING_YEAR.value: in_reporting_year,
    TimeBasis.RECEIVED_DATE.value: in_received_date,
}


def population_for(context: ReportingContext, definition: MetricDefinition) -> QuerySet[Matter]:
    """The eligible Matter population with the definition's period applied.

    Reading the period rule off the definition, rather than restating it per
    metric, is what stops two metrics on the same page silently measuring
    different clocks.
    """
    queryset = eligible_matters(context, definition)
    if not definition.respects_period:
        return queryset
    narrow = _MATTER_PERIOD_FILTERS.get(definition.time_basis)
    return queryset if narrow is None else narrow(queryset, context)


def active_full(context: ReportingContext) -> QuerySet[Matter]:
    """Open FULL Matters: the operational population, never the archive.

    Counting a decade of imported register rows as "active" would make every
    operational number meaningless, which is why this is one named function that
    the dashboard, the snapshots and the statistics all call.
    """
    return visible_matters(context).filter(is_open=True, record_mode=RecordMode.FULL)


# ---------------------------------------------------------------------------
# Drill-through links
# ---------------------------------------------------------------------------


def register_url(context: ReportingContext, **overrides: str) -> str:
    """A link into the Teemad register carrying the same filters.

    Reusing the register rather than building a second table is what keeps the
    promise behind every number: the count and the list come from one set of
    filters instead of two similar definitions that drift (brief 39).

    ``olek=koik`` is passed explicitly on every link. The register defaults to
    open records only, so a statistic over all Matters that linked without it
    would open a shorter list than the number it came from — the exact
    inconsistency the drill-through exists to rule out.

    ``andmed=paris`` is passed on every link for the same reason, from the
    other side. The register shows TEST Matters by default, so a developer
    finds the record they just made, while every population in this package
    is real data only (`reporting_population`). A link without it opened a
    *longer* list than the number it came from whenever a TEST Matter matched.
    The value is `REGISTER_DATA_SCOPE`, kept beside `reporting_population` so
    the two cannot be changed apart, and a caller that already names it — as
    the management metrics do — overrides it with the same value rather than
    adding a second ``andmed``.
    """
    if context.owner_unreadable:
        # The population is empty (`visible_matters`) and the register has no
        # parameter that says so; any link would open more than the 0 it sits on.
        return ""

    params: dict[str, str] = {"olek": "koik", "andmed": REGISTER_DATA_SCOPE}
    params.update(chip_params(context))

    if overrides.get("aasta") == "":
        # A figure the period does not narrow — «avatud praegu», the whole
        # corpus — or one that names its own days: no part of the period goes
        # with it. Dropping the year alone left «Vali periood» and «Viimased 12
        # kuud» on the link as arrival days, and «281 avatud teemat» opened a
        # list of 218 (UI test 22.12.2026).
        pass
    elif context.period.is_day_range:
        # The same population `in_reporting_year` counts over a span of days.
        params["saabus_alates"] = format_estonian_date(context.period.start_date)
        params["saabus_kuni"] = format_estonian_date(context.period.end_date)
    elif not context.period.is_all:
        start, end = context.period.start_year, context.period.end_year
        params["aasta"] = str(start) if start == end else f"{start}-{end}"

    merged = merge_chip_params(params, overrides)
    if merged is None:
        return ""
    return f"{reverse('matters:matter_list')}?{urlencode(merged)}"


def chip_params(context: ReportingContext) -> dict[str, str]:
    """The filter-bar chips that narrow the Matter population, in register words.

    Exactly the dimensions `visible_matters` applies — and nothing of the
    period, whose meaning depends on the metric (brief 14). A surface that
    counts a register population of its own (the Ülevaade strip and rail)
    starts from this so the chips narrow its figures as they narrow every
    catalogued one (QA-STATS-02, owner decision D2).
    """
    params: dict[str, str] = {}
    if context.record_mode:
        params["liik"] = context.record_mode
    if context.origin:
        params["paritolu"] = context.origin
    if context.owner_id is not None:
        params["vastutaja"] = str(context.owner_id)
    if context.policy_area_key:
        params["valdkond"] = context.policy_area_key
    if context.stage_key:
        params["hetkeseis"] = context.stage_key
    if context.track:
        params["menetlusliik"] = context.track
    if context.tag_key:
        params["silt"] = context.tag_key
    return params


#: The register parameters a chip can set. A link may *narrow* one of these to
#: a value the chip allows; it may never *replace* the chip's value, because
#: the number beside the link was counted under the chip (QA-STATS-08).
CHIP_KEYS = frozenset(
    {"liik", "paritolu", "vastutaja", "valdkond", "hetkeseis", "menetlusliik", "silt"}
)


def merge_chip_params(params: dict[str, str], overrides: dict[str, str]) -> dict[str, str] | None:
    """Apply a metric's own narrowing on top of the chips, or ``None``.

    For a non-chip key (``olek``, ``aasta``, ``tegevus`` …) the override wins
    or, when empty, removes the key, as it always has. For a chip key the
    result is the *intersection*: a chip ``liik=ARCHIVE`` under a metric that
    counts FULL Matters only is an empty population, and the honest link for an
    empty intersection is none at all. Replacing the chip with the metric's
    value — the old behaviour — opened a list of six beside a 0 (QA-STATS-08).
    ``paritolu`` may name several origins comma-separated; the chip's single
    origin survives if it is one of them.
    """
    merged = dict(params)
    for key, value in overrides.items():
        chip = params.get(key, "") if key in CHIP_KEYS else ""
        if not chip:
            if value:
                merged[key] = value
            else:
                merged.pop(key, None)
            continue
        if not value:
            # Dropping a chip from a link would widen the list past the count.
            continue
        if chip not in value.split(","):
            return None
        merged[key] = chip
    return merged


def received_url(
    context: ReportingContext, definition: MetricDefinition, start: date, end: date
) -> str:
    """A register link for an intake figure measured on ``received_date`` (E-06).

    `?saabus_alates=` / `?saabus_kuni=` select on the same column the figure was
    counted on, both ends included, and a date range admits only rows that have
    a date — which is what «saabumise kuupäev on teada» asked. `aasta` is
    dropped: the register's year is the reporting year, another column. The
    record mode and origin are the definition's own eligibility, so the list
    and the figure are one population.
    """
    overrides = {
        "aasta": "",
        "saabus_alates": format_estonian_date(start),
        "saabus_kuni": format_estonian_date(end),
    }
    if definition.eligible_record_modes:
        overrides["liik"] = ",".join(definition.eligible_record_modes)
    if definition.eligible_origins:
        overrides["paritolu"] = ",".join(definition.eligible_origins)
    return register_url(context, **overrides)


def received_span_url(
    context: ReportingContext, definition: MetricDefinition, counted: QuerySet[Matter]
) -> str:
    """`received_url` over the period ``counted`` was narrowed to.

    A bounded period is its own range, with no query: every row counted lies
    inside it and no row outside the count can (the Statistika page's query
    budget, tests/test_work_pages_at_scale.py). «Kogu aeg» has no bounds, so
    there the range is the first and last measured arrival day, one aggregate;
    empty when nothing was counted.
    """
    start, end = context.period.start_date, context.period.end_date
    if not context.period.is_all and start is not None and end is not None:
        return received_url(context, definition, start, end)
    span = counted.order_by().aggregate(first=Min("received_date"), last=Max("received_date"))
    if span["first"] is None or span["last"] is None:
        return ""
    return received_url(context, definition, span["first"], span["last"])


def unknown_year_url(context: ReportingContext) -> str:
    return register_url(context, aasta=UNKNOWN_YEAR)


def corpus_url(context: ReportingContext, **overrides: str) -> str:
    """A register link for a metric the period does not narrow.

    Drops `aasta` explicitly. A card labelled *kogu korpus* whose link carried
    this year's filter would open a shorter list than the number it came from,
    and that inconsistency is the one thing a drill-through must never do.
    """
    return register_url(context, aasta="", **overrides)


# ---------------------------------------------------------------------------
# Assembling a result
# ---------------------------------------------------------------------------


def simple_result(
    definition: MetricDefinition,
    *,
    context: ReportingContext,
    value: int,
    population_count: int | None = None,
    eligible_count: int | None = None,
    coverage_count: int | None = None,
    coverage_denominator: int | None = None,
    url: str = "",
    segments: tuple[Segment, ...] = (),
    distribution: Distribution | None = None,
    matrix: Matrix | None = None,
    comparison: Comparison | None = None,
    notes: tuple[str, ...] = (),
    status: MetricStatus | None = None,
) -> MetricResult:
    """Wrap a computed number in its definition, period and grade.

    One constructor so that no metric can accidentally publish itself without a
    status: ``grade`` applies the definition's own thresholds unless a caller
    has already decided the answer is ``NOT_APPLICABLE``.
    """
    population = population_count if population_count is not None else value
    eligible = eligible_count if eligible_count is not None else value

    resolved = status or grade(
        definition,
        population_count=population,
        coverage_count=coverage_count,
        coverage_denominator=coverage_denominator,
    )

    return MetricResult(
        definition=definition,
        value=value,
        population_count=population,
        eligible_count=eligible,
        coverage_count=coverage_count,
        coverage_denominator=coverage_denominator,
        status=resolved,
        period_start=context.period.start_date if definition.respects_period else None,
        period_end=context.period.end_date if definition.respects_period else None,
        as_of=context.now,
        drillthrough_url=url,
        segments=segments,
        distribution=distribution,
        matrix=matrix,
        comparison=comparison,
        notes=notes,
    )


def top_segments(
    rows: list[Segment],
    *,
    limit: int = TOP_N,
    remainder_label: str = "Muud",
) -> tuple[Segment, ...]:
    """Keep the largest ``limit`` segments and make the tail an explicit row.

    The remainder is labelled and counted, and carries **no link**. There is no
    single filter that opens "the other twenty-eight groups", and a link that
    opened something else would be worse than none — the promise behind every
    other segment is that clicking it shows exactly what it counted.

    A chart that shows twelve bars out of forty without saying so reads as the
    whole picture, and the reader has no way to tell.
    """
    if len(rows) <= limit:
        return tuple(rows)

    head = rows[:limit]
    tail = rows[limit:]
    remainder = sum(segment.value for segment in tail)
    note = f"{len(tail)} muud rühma"
    return (*head, Segment(label=remainder_label, value=remainder, note=note))
