"""The nightly helpers' spending limit (docs/adr/0255 amendments 15.12 and 24.12.2026).

Read from the AI usage ledger, never from the helpers' own counts: what every
helper asked the model this night, the nightly runs and the LimeSurvey step's
matching alike. A night begins at 18:00 in Tallinn (`NIGHT_STARTS`), so a run that is
started again the same night gets no fresh limit, and last night's requests take
nothing from this one's. «Käivita kohe» is outside it both ways: it is never stopped
by the limit, and what it asked takes nothing from the night's. Two limits,
whichever comes first:

* the known cost in euros (`AI_HELPERS_NIGHT_EUR`), the same estimate the AI usage
  page shows (`app.ai_usage.report.attempt_cost`);
* the number of requests (`AI_HELPERS_NIGHT_REQUESTS`), which still holds when a
  price or an exchange rate is missing and the cost of a request is unknown.

A helper asks `Gate.allows()` before each request; once it says no, the night's
remaining items wait for the next night (each helper takes only what it has not
asked about before).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.utils import timezone

#: When a night's count begins, Tallinn time: well before the cycle (00:00) and after the
#: last night's helpers, also when these were started again by hand in the morning.
NIGHT_STARTS = dt.time(18, 0)
#: The ledger services of the helpers (`app.ai_usage.models.Service`).
SERVICES = (
    "ai_helper_valdkond",
    "ai_helper_koda_said",
    "ai_helper_bill_changes",
    "ai_helper_survey_match",
    "ai_helper_addressees",
    "ai_helper_positions",
    "ai_helper_proposals",
    "ai_helper_outcomes",
    "ai_helper_past_positions",
    # Not a helper, but a nightly AI step KO asked for beside them (17.12.2026):
    # the Government agenda's «same Teema?» check counts against the same limit.
    "government_agenda_auto",
)
STOPPED = "öö kululimiit täis, ülejäänu järgmisel ööl"


def ceiling_eur() -> Decimal:
    raw = str(getattr(settings, "AI_HELPERS_NIGHT_EUR", "3") or "0")
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return Decimal(0)  # a limit that cannot be read allows nothing
    return value if value.is_finite() and value > 0 else Decimal(0)


def ceiling_requests() -> int:
    return max(int(getattr(settings, "AI_HELPERS_NIGHT_REQUESTS", 60) or 0), 0)


@dataclass(frozen=True)
class Spent:
    requests: int
    known_eur: Decimal
    unknown: int  # requests whose cost is not known (no price or rate)


def night_began(now: dt.datetime | None = None) -> dt.datetime:
    """The latest 18:00 in Tallinn that has passed, by the wall clock on either side of a
    clock change."""
    tallinn = timezone.get_default_timezone()  # settings.TIME_ZONE, whatever zone is active
    local = timezone.localtime(now, tallinn)
    day = local.date()
    if local.time() < NIGHT_STARTS:
        day -= dt.timedelta(days=1)
    return dt.datetime.combine(day, NIGHT_STARTS, tzinfo=tallinn)


def spent(now: dt.datetime | None = None) -> Spent:
    from app.ai_usage import report
    from app.ai_usage.models import AiAttempt, AiOperation
    from app.register_watch.ai_call import BUTTON_RUN

    operations = AiOperation.objects.filter(
        service__in=SERVICES, started_at__gte=night_began(now)
    ).exclude(run_ref=BUTTON_RUN)
    requests = operations.filter(attempts__isnull=False).distinct().count()
    book = report.PriceBook.load()
    known, unknown = Decimal(0), 0
    for attempt in AiAttempt.objects.filter(operation__in=operations):
        cost = report.attempt_cost(book, attempt)
        if cost.eur is None:
            if cost.reason != "no_usage":
                unknown += 1
            continue
        known += cost.eur
    return Spent(requests, known, unknown)


class Gate:
    """Asked before each request of a nightly run; once closed it stays closed."""

    def __init__(self) -> None:
        self.closed = False

    def allows(self) -> bool:
        if self.closed:
            return False
        found = spent()
        if found.requests >= ceiling_requests() or found.known_eur >= ceiling_eur():
            self.closed = True
        return not self.closed


class Open:
    """No limit: «Käivita kohe» (at most `runner.NOW_LIMIT` items) and the tests."""

    closed = False

    def allows(self) -> bool:
        return True
