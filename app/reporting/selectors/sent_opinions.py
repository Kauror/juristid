"""«Arvamusi välja» — every count of sent opinions, from the one reader.

Since the owner's decision of 2026-11-19 (quality audit Q1, docs/adr/0214 §6)
every figure that says how many opinions Koda sent reads
:func:`app.reporting.opinions.opinion_facts`: Juristid's own sent `Koja arvamus`,
a request a person ended as answered without a document, and the register's
imported «välja saadetud». Before that, Statistika's Ülevaade counted all three
and Seis, Tegevus, Osakond and Minu asjad counted the first only, so one question
had two answers under one label (2026: 227 and 96).

What stays on `Submission` is what only a `Submission` has: its recipients, its
kind, its file and the `/statistika/arvamused/` register with its CSV. Those
lists say «Juristides registreeritud arvamused» and are not this count.

Each count links to `reporting:opinion_rows`, the list of exactly the facts it
counted. That list narrows by period and owner only, so a figure computed
under any other narrowing of the filter bar carries no link rather than one to
a list that would not add up to it.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone

from app.reporting import opinions
from app.reporting.context import ReportingContext
from app.reporting.opinions import OpinionFact
from app.reporting.selectors.base import visible_matters

#: Where a count's list lives.
ROWS_URL_NAME = "reporting:opinion_rows"


def facts(context: ReportingContext) -> list[OpinionFact]:
    """Every sent opinion on the Teemad this page's filters keep, oldest first. Read once.

    The owner filter keeps the opinions counted for that person, which may stand
    on a Teema somebody else owns (docs/adr/0259), as the list behind them does.
    """

    def compute() -> list[OpinionFact]:
        owner_id = context.owner_id
        kept = set(visible_matters(replace(context, owner_id=None)).values_list("pk", flat=True))
        known = {
            key: matter
            for key, matter in opinions.matter_facts(context.viewer).items()
            if key in kept
        }
        found = opinions.opinion_facts(context.viewer, known)
        if owner_id is None:
            return found
        return [fact for fact in found if fact.matter.owner_id == owner_id]

    return context.shared("sent_opinions.facts", compute)


def in_window(
    rows: list[OpinionFact],
    *,
    year: int | None = None,
    month: int | None = None,
    through: date | None = None,
    since: date | None = None,
    until: date | None = None,
) -> list[OpinionFact]:
    """The facts sent in a calendar year (and month, up to a day), or between two days."""
    out = rows
    if year is not None:
        out = [f for f in out if f.sent_on.year == year]
        if month is not None:
            out = [f for f in out if f.sent_on.month == month]
        if through is not None:
            out = [f for f in out if f.sent_on <= through]
    if since is not None:
        out = [f for f in out if f.sent_on >= since]
    if until is not None:
        out = [f for f in out if f.sent_on <= until]
    return out


def in_period(context: ReportingContext) -> list[OpinionFact]:
    """The facts inside the page's period (whole years, days, or all of them)."""
    rows = facts(context)
    if context.period.is_all:
        return rows
    return [f for f in rows if context.period.contains_day(f.sent_on)]


def first_day(context: ReportingContext) -> date | None:
    rows = facts(context)
    return rows[0].sent_on if rows else None


def _linkable(context: ReportingContext) -> bool:
    """The list narrows by period and owner only: no link under any other narrowing."""
    return not replace(context, owner_id=None).has_matter_narrowing


#: The quick periods Ülevaade and the other tabs both read by the same key.
_SHARED_QUICK = ("kaesolev", "12kuud", "viimased5", "koik")


def period_params(
    context: ReportingContext,
    *,
    year: int | None = None,
    since: date | None = None,
    until: date | None = None,
) -> dict[str, str] | None:
    """The opinion list's own period for one year, two days or the page's period.

    None when that span is not one the list can show — a year before
    :func:`opinions_first_year` or after today, or a span starting before it
    (DATA-13). The list would refuse it and fall back to the last 12 months, so
    a count over such a span carries no link rather than one to other rows.
    """
    # The list accepts days up to the real today (`opinion_stats.parse_period`).
    today = max(context.today, timezone.localdate())
    first = date(opinions_first_year(), 1, 1)
    if since is not None or until is not None:
        start = since or first
        end = min(until or today, today)
        if start < first or start > end:
            return None
        return {"periood": "vali", "alates": start.isoformat(), "kuni": end.isoformat()}
    if year is None and context.period.key in _SHARED_QUICK:
        # The quick choices read the same on both sides (ADR 0261).
        return {"periood": context.period.key}
    if year is None and context.period.is_all:
        return {"periood": "vali", "alates": first.isoformat(), "kuni": today.isoformat()}
    if year is None and context.period.is_day_range:
        # A span of days is the list's own «Vali periood», clipped to what it can show.
        return period_params(
            context, since=context.period.start_date, until=context.period.end_date
        )
    if year is None and context.period.start_year == context.period.end_year:
        year = context.period.start_year
    if year is not None:
        if not first.year <= year <= today.year:
            return None
        return {"periood": "aasta", "aasta": str(year)}
    start_year = context.period.start_year or first.year
    end_year = context.period.end_year or today.year
    if start_year < first.year or start_year > today.year:
        return None
    return {
        "periood": "vali",
        "alates": date(start_year, 1, 1).isoformat(),
        "kuni": min(date(end_year, 12, 31), today).isoformat(),
    }


def rows_url(
    context: ReportingContext,
    *,
    year: int | None = None,
    since: date | None = None,
    until: date | None = None,
) -> str:
    """The opinion list behind a count: one year, two days, or the page's period."""
    if not _linkable(context):
        return ""
    params = period_params(context, year=year, since=since, until=until)
    if params is None:
        return ""
    if context.owner_id is not None:
        params["vastutaja"] = str(context.owner_id)
    return f"{reverse(ROWS_URL_NAME)}?{urlencode(params)}"


def opinions_first_year() -> int:
    """The earliest year the opinion list accepts in a period."""
    from app.reporting.opinion_stats import FIRST_YEAR

    return FIRST_YEAR
