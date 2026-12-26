"""Submission metrics, and the one definition they all rest on.

**A Submission is a Submission.** It is never inferred from a Matter, a PDF, a
DOCX, an ASiC-E, a OneNote page, a filename containing *arvamus*, or the
register's `VÄLJA` column. Stage 2D deliberately did not fabricate historical
submissions out of an outbound date with no evidence behind it, and this module
preserves that decision rather than quietly reversing it in a chart
(master specification 18.2, Stage-2E brief 23, 25).

The consequence is a reporting rule that has to be stated on the page rather
than hidden: **structured submission data begins with this system.** A year
before that has no measurement, and a year with no measurement is not a zero. So
the trend never draws a bar for a year outside the measured window, and the
whole metric declines with ``INSUFFICIENT_DATA`` when no submission record
exists at all — which is what stops "0" from being read as "Koda sent nothing"
(brief 24).

Every population here comes from one function, ``sent_submissions``. The trend
bar, the recipient bar, the drill-through list and the CSV export all call it
with the same arguments, which is why the count above a list can be asserted to
equal the list (brief 66).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from typing import Any
from urllib.parse import urlencode

from django.db.models import Count, IntegerField, OuterRef, QuerySet, Subquery, Value
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone

from app.matters.enums import RecordMode
from app.reporting import metric_catalogue as keys
from app.reporting.context import ReportingContext
from app.reporting.metric_catalogue import definition
from app.reporting.metric_types import MetricResult, Segment
from app.reporting.selectors import sent_opinions
from app.reporting.selectors.base import (
    count,
    grouped_count,
    population_for,
    register_url,
    simple_result,
    top_segments,
    visible_matters,
)
from app.submissions.enums import (
    NOT_AN_OPINION_KINDS,
    RecipientRole,
    SubmissionKind,
    SubmissionStatus,
)
from app.submissions.models import Submission, addressed_to, addressee_prefetch

#: Under every figure that still counts `Submission`s — recipients, kind, files
#: per Teema: what only a document registered in Juristid has (docs/adr/0214 §6).
_ERA_NOTE = (
    "Ainult eelnõude töölaual failiga registreeritud arvamused: saaja, liik ja fail on "
    "olemas ainult neil. Kõigi saadetud arvamuste arv on «Saadetud arvamusi»."
)


def local_day_start(day: date) -> datetime:
    """Midnight at the start of ``day`` in the business time zone, as an aware time."""
    return timezone.make_aware(datetime.combine(day, time.min))


def all_sent(context: ReportingContext) -> QuerySet[Submission]:
    """Every sent Submission this viewer may read, before any period narrowing.

    Scoped twice on purpose: ``visible_to`` derives the submission's own
    effective visibility from its Matter, and ``matter__in`` applies the page's
    active Matter filters. Neither is redundant — the first is authorization,
    the second is the filter bar.
    """
    return Submission.objects.visible_to(context.viewer).filter(
        status=SubmissionStatus.SENT,
        matter__in=visible_matters(context),
    )


def sent_submissions(
    context: ReportingContext,
    *,
    year: int | None = None,
    recipient_id: uuid.UUID | None = None,
    kind: str = "",
    month: int | None = None,
    through: date | None = None,
) -> QuerySet[Submission]:
    """The one population behind every submission number on the site.

    ``month`` narrows a ``year`` to one calendar month and ``through`` ends it
    on a day, inclusive — the two windows the month × year table and the
    same-period comparison count (docs/adr/0160). Both are read in
    Europe/Tallinn, as ``sent_at__year`` already is, so a letter sent at 00:30
    on 1 January belongs to the year and month a lawyer would name.
    """
    queryset = all_sent(context)

    if year is not None:
        queryset = queryset.filter(sent_at__year=year)
        if month is not None:
            queryset = queryset.filter(sent_at__month=month)
        if through is not None:
            queryset = queryset.filter(sent_at__lt=local_day_start(through + timedelta(days=1)))
    elif not context.period.is_all:
        start, end = context.period.start_datetime(), context.period.end_datetime()
        queryset = queryset.filter(sent_at__gte=start, sent_at__lt=end)

    if recipient_id is not None:
        # The one addressee definition the `/arvamused/` register filters by as
        # well, so `?saaja=` counts the same letters on both (ENG-061).
        queryset = queryset.filter(addressed_to(recipient_id))
    if kind:
        queryset = queryset.filter(kind=kind)
    else:
        # «Arvamusi välja» counts opinions. An official «no comments» answer is
        # a send and is listed, but it is counted on its own (docs/adr/0174);
        # asking for its kind by name still finds it.
        queryset = queryset.exclude(kind__in=NOT_AN_OPINION_KINDS)

    return queryset


def measured_window(context: ReportingContext) -> tuple[int, int] | None:
    """The years structured submission data can actually speak for.

    ``None`` when nothing has ever been recorded. Derived from the data rather
    than from a configured cutover date, because a configured date that drifts
    from reality would produce exactly the false zeros this guards against.

    The opening year is read through ``timezone.localdate``, not off the aware
    timestamp. `sent_at` comes back from PostgreSQL in UTC, and ``first.year``
    is therefore the UTC calendar year — which is a different year from the
    business one across New Year. An opinion sent at 00:30 on 1 January in
    Tallinn is 22:30 on 31 December in UTC, and reading it directly opened the
    window a year early: a year with no measurement in it, drawn as a bar
    meaning "measured, and none". This is the seam #202 named and left for its
    own round; `timezone.localdate` is the idiom that round established, and it
    reads ``Europe/Tallinn`` from settings rather than an offset written here.
    """
    first = all_sent(context).order_by("sent_at").values_list("sent_at", flat=True).first()
    if first is None:
        return None
    return timezone.localdate(first).year, context.today.year


def _submission_url(context: ReportingContext, **extra: str) -> str:
    """The submission list, carrying every filter that is currently active."""
    params = {**context.query_params(), **{k: v for k, v in extra.items() if v}}
    return f"{reverse('reporting:submissions')}?{urlencode(params)}"


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


#: What «arvamusi välja» counts, said under every count that reads the one reader.
SENT_NOTE = (
    "Loeb kõik saadetud arvamused: eelnõude töölaual registreeritud «Koja arvamus», "
    "vastatud tähtaeg ilma dokumendita ja registri ajaloo «välja saadetud» "
    "(üks arvamus loetakse üks kord)."
)


def submissions_sent(context: ReportingContext) -> MetricResult:
    """How many opinions Koda sent in the period — the one reader (docs/adr/0214 §6)."""
    spec = definition(keys.SUBMISSIONS_SENT)
    ever = len(sent_opinions.facts(context))
    value = len(sent_opinions.in_period(context))
    return simple_result(
        spec,
        context=context,
        value=value,
        population_count=ever,
        eligible_count=value,
        url=sent_opinions.rows_url(context),
        notes=(SENT_NOTE,),
    )


def _year_rows_url(context: ReportingContext, year: int) -> str:
    """The opinions one year's bar counted: the year, or the period's days in it."""
    start, end = context.period.start_date, context.period.end_date
    first, last = date(year, 1, 1), date(year, 12, 31)
    if (start is None or start <= first) and (end is None or end >= last):
        return sent_opinions.rows_url(context, year=year)
    since = first if start is None else max(first, start)
    until = last if end is None else min(last, end)
    return sent_opinions.rows_url(context, since=since, until=until)


def submissions_sent_by_period(context: ReportingContext) -> MetricResult:
    """A bar per year from the first sent opinion on record to this year.

    The one reader holds the register's history from 2011 (docs/adr/0214), so
    every year from the first opinion on is measured and a zero there is real.
    """
    spec = definition(keys.SUBMISSIONS_SENT_BY_PERIOD)
    rows = sent_opinions.facts(context)
    first = sent_opinions.first_day(context)
    if first is None:
        return simple_result(
            spec,
            context=context,
            value=0,
            population_count=0,
            url=sent_opinions.rows_url(context),
            notes=(SENT_NOTE, "Ühtki saadetud arvamust ei ole veel salvestatud."),
        )

    first_year, last_year = first.year, context.today.year
    if context.period.is_all:
        years = list(range(first_year, last_year + 1))
    else:
        years = [year for year in context.period.years if first_year <= year <= last_year]
    counted: dict[int, int] = {}
    # A span of days may hold only part of its first and last year.
    for fact in sent_opinions.in_period(context):
        counted[fact.sent_on.year] = counted.get(fact.sent_on.year, 0) + 1
    segments = tuple(
        Segment(
            label=str(year),
            value=counted.get(year, 0),
            url=_year_rows_url(context, year),
        )
        for year in years
    )
    notes = [SENT_NOTE, f"Aastad: {first_year}–{last_year}."]
    if not context.period.is_all and not years:
        notes.append("Valitud periood jääb tervikuna enne esimest saadetud arvamust.")
    return simple_result(
        spec,
        context=context,
        value=sum(segment.value for segment in segments),
        population_count=len(rows),
        segments=segments,
        url=sent_opinions.rows_url(context),
        notes=tuple(notes),
    )


def submissions_by_recipient(context: ReportingContext) -> MetricResult:
    """Who Koda formally wrote to. Addressees only.

    "Teadmiseks" recipients are excluded because they answer a different
    question. Flattening the two would make "who did Koda actually write to"
    unanswerable, which is why the roles were separated in the first place.
    """
    spec = definition(keys.SUBMISSIONS_BY_RECIPIENT)
    population = sent_submissions(context)
    ever = count(all_sent(context).exclude(kind__in=NOT_AN_OPINION_KINDS))

    rows = (
        population.filter(recipient_rows__role=RecipientRole.ADDRESSEE)
        .values("recipient_rows__organisation_id", "recipient_rows__organisation__name")
        .annotate(total=grouped_count())
        .order_by("-total", "recipient_rows__organisation__name")
    )
    segments = top_segments(
        [
            Segment(
                label=row["recipient_rows__organisation__name"],
                value=row["total"],
                url=_submission_url(context, saaja=str(row["recipient_rows__organisation_id"])),
            )
            for row in rows
        ],
    )

    addressed = count(population.filter(recipient_rows__role=RecipientRole.ADDRESSEE))
    in_period = count(population)

    return simple_result(
        spec,
        context=context,
        value=addressed,
        population_count=ever,
        eligible_count=addressed,
        coverage_count=addressed,
        coverage_denominator=in_period,
        segments=segments,
        url=_submission_url(context),
        notes=(
            _ERA_NOTE,
            "Ainult adressaadid. Rollis „teadmiseks“ olevad saajad ei ole siin.",
        ),
    )


def submissions_by_kind(context: ReportingContext) -> MetricResult:
    spec = definition(keys.SUBMISSIONS_BY_KIND)
    population = sent_submissions(context)
    labels = dict(SubmissionKind.choices)
    rows = population.values("kind").annotate(total=grouped_count()).order_by("-total")
    segments = tuple(
        Segment(
            label=labels.get(row["kind"], row["kind"]),
            value=row["total"],
            url=_submission_url(context, arvamus=row["kind"]),
        )
        for row in rows
    )
    return simple_result(
        spec,
        context=context,
        value=count(population),
        population_count=count(all_sent(context).exclude(kind__in=NOT_AN_OPINION_KINDS)),
        segments=segments,
        url=_submission_url(context),
        notes=(_ERA_NOTE,),
    )


def visible_sent_count(context: ReportingContext) -> Coalesce:
    """How many sent opinions on the outer Matter **this viewer may read**.

    Authorization before aggregation (docs/adr/0005): a correlated count over
    ``Submission.objects.visible_to(viewer)``, never ``Count("submissions")``
    over the raw relation. A restricted opinion on a Matter the reader may see
    otherwise moved the reader's buckets and so disclosed that it exists
    (QA-STATS-03). The Matter population itself is the caller's, unchanged.
    """
    sent = (
        Submission.objects.visible_to(context.viewer)
        .filter(status=SubmissionStatus.SENT, matter=OuterRef("pk"))
        # An official «no comments» answer is a send, not an opinion (docs/adr/0174).
        .exclude(kind__in=NOT_AN_OPINION_KINDS)
        .order_by()
        .values("matter")
        .annotate(total=Count("pk"))
        .values("total")
    )
    return Coalesce(Subquery(sent, output_field=IntegerField()), Value(0))


#: The «0» bucket of «Teemad arvamuste arvu järgi»: registered documents, not every sent opinion.
ZERO_REGISTERED = "Eelnõude töölaual registreeritud arvamust ei ole"


def matters_by_submission_count(context: ReportingContext) -> MetricResult:
    """0, 1, 2+. Kept as three buckets because the tail is what is interesting.

    A Matter with several submissions is the case the register's single sent
    date could never represent — an opinion in the consultation round, a
    supplementary letter, then a submission to the committee.
    """
    spec = definition(keys.MATTERS_BY_SUBMISSION_COUNT)
    population = population_for(context, spec)
    annotated = population.annotate(sent_count=visible_sent_count(context))

    # The zero bucket says what it counts: a Teema with no *registered*
    # document may still have a sent opinion in the one reader (the register's
    # «välja saadetud», an answered request), so «Arvamust ei ole saadetud»
    # stated something these rows cannot know (r101, audit DATA-05).
    buckets = (
        (ZERO_REGISTERED, annotated.filter(sent_count=0)),
        ("Üks arvamus", annotated.filter(sent_count=1)),
        ("Kaks või rohkem", annotated.filter(sent_count__gte=2)),
    )
    #: No link on the buckets: the register has no "how many submissions" filter
    #: and inventing one for three numbers would be a lot of surface for little
    #: gain. The data table beneath the chart carries the exact values, which is
    #: what a reader needs here (Stage-2E brief 39, 60).
    segments = tuple(
        Segment(label=label, value=queryset.distinct().count()) for label, queryset in buckets
    )
    return simple_result(
        spec,
        context=context,
        value=count(population),
        segments=segments,
        url=register_url(context, liik=RecordMode.FULL.value),
        notes=(_ERA_NOTE,),
    )


def matters_with_multiple_submissions(context: ReportingContext) -> MetricResult:
    spec = definition(keys.MATTERS_WITH_MULTIPLE_SUBMISSIONS)
    population = population_for(context, spec)
    several = (
        population.annotate(sent_count=visible_sent_count(context))
        .filter(sent_count__gte=2)
        .distinct()
        .count()
    )
    return simple_result(
        spec,
        context=context,
        value=several,
        population_count=count(population),
        url=register_url(context, liik=RecordMode.FULL.value),
        notes=(_ERA_NOTE,),
    )


def list_rows(context: ReportingContext, **filters: Any) -> QuerySet[Submission]:
    """The drill-through list, from the same selector the numbers used.

    Ordered on three keys because this list is paginated, and an OFFSET slice
    only returns each row once if the ordering is total. `sent_at` is nowhere
    near unique — the archive import writes a whole day's letters at one anchor
    time (`opinion_apply._write_one_submission`) — so `-sent_at` alone left the
    tied rows in whatever order the planner produced, and a reader paging
    through them could see one row twice and another not at all.

    `-created_at` is not a new rule: it is the second key `Submission.Meta`
    already declares, which this `order_by` was replacing outright. `pk` then
    resolves rows that tie on both. It says nothing about the records — it is
    row identity, ascending, the same final key `search_documents` and
    `OpinionArchiveSearchDocument` use for the same reason.
    """
    return (
        sent_submissions(context, **filters)
        .select_related("matter", "matter__owner", "sent_by")
        # What the list's `Adressaadid` cell prints, from the shared collection
        # (`addressee_prefetch`, ENG-061). The CSV, which also writes the
        # «teadmiseks» column, asks for the other role itself.
        .prefetch_related(addressee_prefetch())
        .distinct()
        .order_by("-sent_at", "-created_at", "pk")
    )
