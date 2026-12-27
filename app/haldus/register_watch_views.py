"""Haldus → Registrite jälgimine: the nightly register watch's log (ADR 0217 §8).

Read-only. Three pages: the runs, newest first, with what each read, found and
cost in model tokens; one run's documents and errors; and every source the
watch reads. Opens for whoever reads business content, like the lawyer's own
review page (`register_watch:review`). A Teema, its search words and its
documents are shown only through `Matter.objects.visible_to`, so a restricted
Teema's title never reaches a reader who may not see it; a run's totals are
counts and show nothing of one.
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from django.db.models import Count, Q, QuerySet, Sum
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app.haldus.views import NOT_HERE, _context, _require
from app.matters.models import Matter
from app.register_watch import coverage
from app.register_watch.models import FindingStatus, WatchFinding, WatchRun, WatchTarget
from app.register_watch.watch import watch_health

logger = logging.getLogger(__name__)

RUNS_SHOWN = 60
TOTAL_DAYS = 30


def _pages(active: str) -> list[dict[str, Any]]:
    return [
        {
            "label": "Käivitused",
            "url": reverse("haldus:register_watch"),
            "active": active == "runs",
        },
        {
            "label": "Allikad",
            "url": reverse("haldus:register_watch_sources"),
            "active": active == "sources",
        },
    ]


def _visible(request: HttpRequest) -> QuerySet[Matter]:
    return Matter.objects.visible_to(request.user)


def _duration(run: WatchRun) -> str:
    if run.finished_at is None:
        return ""
    seconds = int((run.finished_at - run.started_at).total_seconds())
    minutes, seconds = divmod(max(seconds, 0), 60)
    return f"{minutes} min {seconds} s" if minutes else f"{seconds} s"


@never_cache
@require_http_methods(["GET"])
def runs(request: HttpRequest) -> HttpResponse:
    """Every run, newest first, and the last thirty days in sum."""
    _require(request, "registrid")
    rows = list(WatchRun.objects.order_by("-started_at")[:RUNS_SHOWN])
    since = timezone.now() - dt.timedelta(days=TOTAL_DAYS)
    totals = WatchRun.objects.filter(started_at__gte=since).aggregate(
        runs=Count("pk"),
        offered=Sum("findings_offered"),
        calls=Sum("ai_calls"),
        judged=Sum("ai_judged"),
        failures=Sum("ai_failures"),
        input_tokens=Sum("ai_input_tokens"),
        output_tokens=Sum("ai_output_tokens"),
    )
    return render(
        request,
        "haldus/register_watch.html",
        _context(
            request,
            "registrid",
            pages=_pages("runs"),
            runs=[{"run": run, "duration": _duration(run)} for run in rows],
            latest=rows[0] if rows else None,
            health=watch_health(),
            totals=totals,
            total_days=TOTAL_DAYS,
            # The Riigikogu cycle, stage by stage (docs/adr/0224 §6): never a
            # failed or unrun stage shown as a clean one.
            riigikogu=_riigikogu_stages(),
            riigikogu_timing=_riigikogu_timing(),
            # «Valitsuse päevakord» (r95): each night's verdict for its week, so a
            # page not yet published reads differently from a failure.
            agenda_checks=_agenda_checks(),
            agenda_summary=_agenda_summary(),
            # The nightly cycle's last verdict per step (ADR 0231): a step stopped
            # at its execution budget shows here even when it left no record.
            nightly_steps=_nightly_steps(),
            waiting=WatchFinding.objects.filter(
                status=FindingStatus.PENDING, matter__in=_visible(request)
            ).count(),
        ),
    )


#: The newest agenda checks shown (about a week of nights, a backfill included).
AGENDA_CHECKS_SHOWN = 8
#: The states the page marks as a problem; the waiting ones are plain.
AGENDA_PROBLEMS = frozenset(
    {"INACCESSIBLE", "UNCONFIRMED", "ACCESS_REFUSED", "SOURCE_ERROR", "PARSE_ERROR"}
)


def _agenda_summary() -> dict[str, Any]:
    """The last night the site's listings were read, and the newest stored agenda (r95)."""
    from app.register_watch.models import GovernmentAgenda, GovernmentAgendaCheck

    return {
        "discovered": GovernmentAgendaCheck.objects.filter(discovery_ok=True)
        .order_by("-created_at")
        .first(),
        "latest": GovernmentAgenda.objects.order_by("-session_date").first(),
    }


def _agenda_checks() -> list[dict[str, Any]]:
    from app.register_watch.models import GovernmentAgendaCheck

    return [
        {
            "check": check,
            "problem": check.state in AGENDA_PROBLEMS
            or check.missing
            or check.discovery_ok is False,
        }
        for check in GovernmentAgendaCheck.objects.order_by("-created_at")[:AGENDA_CHECKS_SHOWN]
    ]


#: The cycle's steps and outcomes in the page's words (app/core/nightly_outcome.py).
NIGHTLY_STEP_LABELS = {
    "lovable": "Lovable'i sünkroonimine",
    "register-watch": "Registrite jälgimine",
    "riigikogu": "Riigikogu kontroll",
    "register-sweep": "Uute eelnõude otsing",
    "government-agenda": "Valitsuse päevakord",
    "ecb-fx": "EKP vahetuskurss (AI kasutus)",
    "maintenance": "Hooldus (MCP kutsete ja aegunud seansside kustutamine)",
    "documents": "Uute failide lugemine otsingu jaoks",
    "survey-stats": "Küsimustike vastuste arvud (LimeSurvey)",
    "ai-helpers": "AI abilised (Haldus → AI abilised)",
}
NIGHTLY_OUTCOME_LABELS = {
    "SUCCEEDED": "Õnnestus",
    "SUCCEEDED_NO_NEW": "Õnnestus, uut ei olnud",
    "PARTIAL": "Osaline",
    "SKIPPED_DELIBERATE": "Teadlikult vahele jäetud",
    "SKIPPED_UNEXPECTED": "Jäi vahele",
    "FAILED": "Ebaõnnestus",
    "INTERRUPTED": "Katkes",
}


def _nightly_steps() -> list[dict[str, Any]] | None:
    """Each step's last verdict, or ``None`` when the record cannot be read."""
    from app.core import nightly_outcome

    try:
        rows = nightly_outcome.remembered()
    except Exception as error:  # the cache table is a diagnostic aid, never the page's failure
        logger.warning("nightly steps unreadable: %s", type(error).__name__)
        return None
    for row in rows:
        row["label"] = NIGHTLY_STEP_LABELS.get(row["step"], row["step"])
        row["outcome_label"] = NIGHTLY_OUTCOME_LABELS.get(row["outcome"], row["outcome"])
        row["timeout"] = str(row.get("reason", "")).startswith(("TIMEOUT", "BUSY", "STUCK"))
    return rows


def _riigikogu_timing() -> dict[str, int]:
    """The figures the page states, from where they are kept (ADR 0229, ADR 0224 §5)."""
    from app.core import nightly_schedule
    from app.riigikogu import cycle

    return {
        "limit_minutes": int(cycle.CYCLE_TIME_LIMIT.total_seconds() // 60),
        "finish_hours": int(nightly_schedule.FINISH_BY["riigikogu"].total_seconds() // 3600),
        "cycle_hours": int(nightly_schedule.CYCLE_COMPLETE_BY.total_seconds() // 3600),
    }


def _riigikogu_stages() -> list[dict[str, Any]]:
    from app.riigikogu import cycle

    rows = []
    for health in cycle.health():
        last = health.last_attempt
        rows.append(
            {
                "health": health,
                "last": last,
                # Numbers only; the refused protocols are named on their own line.
                "counts": ", ".join(
                    f"{k} {v}" for k, v in (last.counts or {}).items() if isinstance(v, int)
                )
                if last
                else "",
                "errors": len(last.errors or []) if last else 0,
                "refused": [
                    str(item.get("protokoll", ""))
                    for item in (last.counts or {}).get("refused", [])
                    if isinstance(item, dict)
                ]
                if last
                else [],
            }
        )
    return rows


@never_cache
@require_http_methods(["GET"])
def run(request: HttpRequest, pk: Any) -> HttpResponse:
    """One run: the documents it found on Teemad the reader may see, and its errors."""
    _require(request, "registrid")
    record = WatchRun.objects.filter(pk=pk).first()
    if record is None:
        raise Http404(NOT_HERE)
    window = Q(created_at__gte=record.started_at)
    if record.finished_at is not None:
        window &= Q(created_at__lte=record.finished_at)
    else:
        # A run that never ended owns nothing the next one found.
        following = (
            WatchRun.objects.filter(started_at__gt=record.started_at)
            .order_by("started_at")
            .values_list("started_at", flat=True)
            .first()
        )
        if following is not None:
            window &= Q(created_at__lt=following)
    found = WatchFinding.objects.filter(window, matter__in=_visible(request))
    references = set(
        _visible(request)
        .filter(watch_targets__isnull=False)
        .distinct()
        .values_list("reference_year", "reference_number")
    )
    shown_references = {f"{year}_{number}" for year, number in references}
    errors = [
        error
        for error in record.errors
        if not error.get("teema") or error.get("teema") in shown_references
    ]
    return render(
        request,
        "haldus/register_watch_run.html",
        _context(
            request,
            "registrid",
            pages=_pages(""),
            run=record,
            duration=_duration(record),
            findings=list(
                found.exclude(status=FindingStatus.BASELINE)
                .select_related("matter", "target")
                .order_by("matter__reference_year", "matter__reference_number", "-occurred_on")
            ),
            earlier=found.filter(status=FindingStatus.BASELINE).count(),
            errors=errors,
        ),
    )


@never_cache
@require_http_methods(["GET"])
def sources(request: HttpRequest) -> HttpResponse:
    """Every register search the watch runs, per Teema, with its last check."""
    _require(request, "registrid")
    targets = (
        WatchTarget.objects.filter(matter__in=_visible(request))
        .select_related("matter")
        .annotate(
            found=Count("findings", filter=~Q(findings__status=FindingStatus.BASELINE)),
        )
        .order_by("matter__reference_year", "matter__reference_number", "source", "identifier")
    )
    rows = list(targets)
    return render(
        request,
        "haldus/register_watch_sources.html",
        _context(
            request,
            "registrid",
            pages=_pages("sources"),
            registers=coverage.register_rows(),
            targets=rows,
            failing=sum(1 for target in rows if target.last_error),
        ),
    )
