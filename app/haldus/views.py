"""The Haldus shell's own pages: Ülevaade, Kuvamine, Osakonna töökorraldus, Süsteemi seis.

Every view decides for itself, from `app.haldus.sections`, whether this reader
may open it, and answers 404 otherwise — the convention every restricted
surface here follows, because a 403 would confirm the page is there. None of
them shows business content beyond counts already shown to the same reader
elsewhere, and none runs a command, a query a reader chose, or anything that
writes (docs/adr/0186).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from django.conf import settings
from django.db import DatabaseError
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app.accounts import admin_session, administration, capabilities
from app.accounts.enums import AuthMode
from app.core.authorization import (
    effective_capabilities,
    may_review_work_victory,
    may_view_department_management,
)
from app.haldus.sections import Section, section, visible_sections
from app.legacy_import.lovable_display import JuristidNames, juristid_names, juristid_text
from app.legacy_import.lovable_sync_labels import LOVABLE_FIELD_LABELS, LOVABLE_REASONS

NOT_HERE = "Lehte ei leitud."


def _context(request: HttpRequest, active: str, **extra: Any) -> dict[str, Any]:
    return {
        "haldus_sections": visible_sections(request),
        "haldus_active": active,
        "nav_active": "haldus",
        **extra,
    }


def _require(request: HttpRequest, key: str) -> Section:
    found = section(key)
    if not found.visible(request):
        raise Http404(NOT_HERE)
    # A Haldus page is administration activity; business pages are not
    # (`admin_session.note_activity`).
    admin_session.note_activity(request)
    return found


def _session_summary(request: HttpRequest) -> dict[str, Any] | None:
    """Who the verified administrator is, and what that session may do — for display."""
    principal = admin_session.verified_administrator(request)
    if principal is None:
        return None
    held = effective_capabilities(principal)
    return {
        "principal": principal,
        "capabilities": [
            capabilities.TEXT[name].label
            for name in capabilities.ADMINISTRATIVE_CAPABILITIES
            if name in held
        ],
        "technical": admin_session.is_technical_administrator(request),
        "idle_minutes": admin_session.idle_seconds() // 60,
        "absolute_minutes": admin_session.absolute_seconds() // 60,
        "shared_gate": admin_session.is_available(),
    }


@never_cache
@require_http_methods(["GET"])
def index(request: HttpRequest) -> HttpResponse:
    """Haldus → Ülevaade: what needs this reader's attention, and little else (docs/adr/0221).

    Opens for every signed-in reader since 2026-10-28 (`may_open_overview`).
    One short line per thing the reader administers — the integrations, the
    department's waiting work, the system — each asked only when the reader may
    open the item it points at (`app.haldus.overview`); what is fine takes one
    line together. What is privileged follows the verified administrator
    session, never the persona: the session panel and the two-administrator
    rule. Below them, the running build in one line. Every destination is in
    the sidebar; the personal settings moved to Isiklikud seaded → Kuvamine.
    """
    from app.haldus import overview

    _require(request, "ulevaade")
    summary = _session_summary(request)
    found = overview.signals(request, administrator=summary is not None)
    return render(
        request,
        "haldus/index.html",
        _context(
            request,
            "ulevaade",
            session=summary,
            # The two-administrator rule, for whoever administers: the persona's
            # holding of the capability is not enough to be shown it.
            continuity=administration.continuity_status() if summary is not None else None,
            **overview.summary(found),
        ),
    )


@never_cache
@require_http_methods(["GET"])
def settings_page(request: HttpRequest) -> HttpResponse:
    """Isiklikud seaded → Kuvamine: the persona's own display choices (docs/adr/0221).

    Moved here from Ülevaade's «Seaded» row: the light/dark switch and the text
    size (both kept in the browser, docs/adr/0147, 0221), the landing page (on
    the server, `app.accounts.landing`) and «Taasta plokkide vaikeseaded» (the
    persona's remembered blocks, docs/adr/0194). Nothing here is anybody
    else's, and nothing here administers anything.
    """
    from app.accounts import landing

    _require(request, "kuvamine")
    return render(
        request,
        "haldus/settings.html",
        _context(
            request,
            "kuvamine",
            # Where `/` opens: only the pages this persona may open now
            # (docs/adr/0221); the choice is checked again at every redirect.
            landing_choices=landing.choices(request.user),
            landing_current=landing.landing_page(request.user).key,
            text_sizes=TEXT_SIZES,
        ),
    )


#: Haldus → Kuvamine's text sizes: (value on <html data-text-size>, label).
#: Tavaline is no attribute at all (static/js/text-size.js).
TEXT_SIZES = (
    ("vaike", "Väike"),
    ("tavaline", "Tavaline"),
    ("suur", "Suur"),
    ("vaga-suur", "Väga suur"),
)


def _waiting_victories(user: Any) -> Any:
    """The Töövõit candidates waiting for review; ``None`` for somebody who may not review."""
    if not may_review_work_victory(user):
        return None
    from app.intelligence.enums import WorkVictoryStatus
    from app.intelligence.models import MatterWorkVictory
    from app.matters.models import Matter

    # Its own vocabulary: a work victory is a candidate, confirmed or not realised, and
    # never «active» as a date is.
    waiting = MatterWorkVictory.objects.visible_to(user).filter(status=WorkVictoryStatus.CANDIDATE)
    return waiting.exclude(matter__in=Matter.objects.onenote_archive())  # docs/adr/0285


def _candidate_victories(user: Any) -> int | None:
    waiting = _waiting_victories(user)
    return None if waiting is None else waiting.count()


@never_cache
@require_http_methods(["GET"])
def osakond(request: HttpRequest) -> HttpResponse:
    """Osakonna töökorraldus: links to the existing Osakond surfaces, and one count.

    Not a second Osakond dashboard: the management view is where it always was
    (`matters:department`). This page gathers the way in, the colleagues'
    desks the same capability opens, and how many work victories wait for the
    reader's review.
    """
    _require(request, "osakond")
    from app.accounts.selectors import department_workers

    user = request.user
    return render(
        request,
        "haldus/osakond.html",
        _context(
            request,
            "osakond",
            colleagues=list(department_workers()) if may_view_department_management(user) else [],
            candidate_victories=_candidate_victories(user),
            waiting_victories=_shown_victories(user),
            # «Monitooring» for everyone or the head only (docs/adr/0219; moved here
            # from the Monitooring pages, owner 2026-11-22). The head's to set.
            monitooring_everyone=_monitooring_everyone(user),
        ),
    )


def _shown_victories(user: Any) -> list[Any]:
    waiting = _waiting_victories(user)
    return [] if waiting is None else list(waiting.select_related("matter")[:50])


def _monitooring_everyone(user: Any) -> bool | None:
    from app.register_watch import candidate_notices

    if not candidate_notices.is_head(user):
        return None
    return candidate_notices.audience().everyone


def _safely(read: Any) -> Any:
    try:
        return read()
    except DatabaseError:
        return None


def _search_freshness() -> dict[str, Any] | None:
    from app.search.freshness import status

    state = _safely(status)
    if state is None:
        return None
    stale_after = int(getattr(settings, "SEARCH_REBUILD_DEBT_STALE_SECONDS", 0) or 0)
    seconds = 0 if state.is_clear else int(state.seconds_owed())
    return {
        "clear": state.is_clear,
        "owed": state.owed,
        "failed_attempts": state.failed_attempts,
        "minutes_owed": seconds // 60,
        # The same verdict `production_status` reaches: pending debt is the
        # system working, a failed or outlived one is a finding.
        "ok": state.is_clear or (not state.failed_attempts and seconds < stale_after),
    }


def _readiness() -> dict[str, Any] | None:
    from app.core import deployment

    report = _safely(deployment.readiness_report)
    if report is None:
        return None
    return {"ok": report.ok, "problems": len(report.problems)}


def _processing_errors() -> dict[str, Any]:
    """Failed text extraction and failed OneNote content, as counts only.

    Extraction counts the reader's real failures only, the same number as the
    «Dokumentide töötlus» row: a file that simply held no text is not an error
    (audit FUNB-06; 14.12.2026 the two rows disagreed)."""
    from app.documents import processing_health
    from app.legacy_import.enums import OneNoteContentStatus
    from app.legacy_import.models import MatterSourceReference

    return {
        "extraction_failed": _safely(processing_health.real_failure_count),
        "onenote_failed": _safely(
            lambda: MatterSourceReference.objects.filter(
                onenote_content_status=OneNoteContentStatus.FAILED
            ).count()
        ),
    }


@never_cache
@require_http_methods(["GET"])
def susteem(request: HttpRequest) -> HttpResponse:
    """Süsteemi seis: version, search freshness, readiness, processing errors. Counts only.

    For a verified technical administrator. Nothing here names a record, a
    file, a person or a secret, and nothing runs a command: it reads the same
    aggregate verdicts `manage.py production_status` prints, and says which
    command gives the full answer.
    """
    _require(request, "susteem")
    return render(
        request,
        "haldus/susteem.html",
        _context(
            request,
            "susteem",
            revision=settings.APPLICATION_REVISION,
            environment=settings.APPLICATION_ENVIRONMENT,
            stage=settings.APPLICATION_STAGE,
            auth_mode=AuthMode(admin_session.shared_gate.current_mode()).label,
            freshness=_search_freshness(),
            readiness=_readiness(),
            errors=_processing_errors(),
            continuity=administration.continuity_status(),
            mcp_writes=_mcp_write_budgets(),
        ),
    )


def _mcp_write_budgets() -> dict[str, Any] | None:
    """The MCP write gateway's budgets, counts only (SEC-014); None when writes are off."""
    from app.mcp_writes import budgets

    try:
        return budgets.summary()
    except DatabaseError:
        return {"unreadable": True}


#: Haldus → Lovable lists at most this many of the run's changes by name.
LOVABLE_ROWS_SHOWN = 200


@never_cache
@require_http_methods(["GET"])
def lovable(request: HttpRequest) -> HttpResponse:
    """Lovable sünkroonimine (docs/adr/0192): the night's result and what waits.

    Since LS-C (2026-11) a sub-page of Andmete sünkroonimine («Lovable'i
    üksikasjad»), at the same address and under the same predicate.

    For a verified technical administrator, like Süsteemi seis: the run ledger
    and its counts. **What changed is business content**, so a pending change is
    shown with its wording only for a Teema this reader may already open
    (`Matter.objects.visible_to`); the rest are counted, never named.
    """
    from app.haldus.data_sync_views import sync_pages
    from app.legacy_import.lovable_sync import STALE_AFTER, summary_lines, sync_health
    from app.legacy_import.lovable_sync_models import SyncOutcome
    from app.matters.models import Matter

    _require(request, "lovable")
    from app.legacy_import.lovable_sync_models import LovableSyncRun

    health = sync_health()
    from app.legacy_import.lovable_sync import control

    # QA-03 / F-15: the mode in the page's own words, for the Estonian line.
    health_mode = control().get_mode_display()
    # The newest run of any kind, `Kontrolli muudatusi` included, is what the
    # table below explains; the verdict above it is the nightly job's alone.
    latest = LovableSyncRun.objects.order_by("-started_at").first()
    pending: list[dict[str, Any]] = []
    hidden = 0
    historical = 0
    more = 0
    if latest is not None:
        from app.legacy_import.lovable_sync import historical_hold_q

        visible = Matter.objects.visible_to(request.user).values("pk")
        changed = latest.decisions.exclude(
            outcome__in=[SyncOutcome.UNCHANGED, SyncOutcome.ALREADY_CONVERGED]
        )
        # The historical register's import holds are counted, not listed
        # (docs/adr/0213 §9.9); the rest is listed up to a cap, in counts beyond it.
        historical = changed.filter(historical_hold_q()).count()
        changed = changed.exclude(historical_hold_q())
        hidden = changed.exclude(state__matter_id__in=visible).count()
        shown = changed.filter(state__matter_id__in=visible)
        more = max(0, shown.count() - LOVABLE_ROWS_SHOWN)
        decisions = list(
            shown.select_related("state", "state__matter").order_by("state__reference", "field")[
                :LOVABLE_ROWS_SHOWN
            ]
        )
        names = juristid_names((d.field, d.current) for d in decisions)
        for decision in decisions:
            pending.append(
                {
                    "matter": decision.state.matter,
                    "field": LOVABLE_FIELD_LABELS.get(decision.field, decision.field),
                    "outcome": SyncOutcome(decision.outcome).label,
                    "reason": LOVABLE_REASONS.get(decision.reason, decision.reason),
                    "baseline": _shown(decision.baseline),
                    "current": _juristid_shown(decision.field, decision.current, names),
                    "source": _shown(decision.source),
                }
            )
    observation = _observation_summary(request)
    # Closures Lovable made that Juristid holds for Juristid-only work (TL-02):
    # explained holds, listed with their age — by reference and kind of work
    # only, never a record's words.
    from django.utils import timezone

    from app.legacy_import.lovable_closure_hold import standing_holds, sync_writes

    today = timezone.localdate()
    holds_write = sync_writes()
    from app.legacy_import.lovable_sync import control

    holds_mode = control().mode
    closure_holds = [
        {
            "reference": hold.reference,
            "since": hold.since,
            "age": hold.age_days(today),
            "escalated": hold.escalated(today),
            "work": hold.phrases,
        }
        for hold in standing_holds()
    ]
    diag = _lovable_diagnostics(request)
    return render(
        request,
        "haldus/lovable.html",
        _context(
            request,
            "lovable",
            diag=diag,
            sync_pages=sync_pages("lovable"),
            observation=observation,
            health=health,
            health_mode=health_mode,
            # The verdict's own run, never a `Kontrolli muudatusi` that came after
            # a failed night and would read like a success.
            summary=summary_lines(health.last_run) if health.last_run is not None else [],
            table_run=latest,
            stale_hours=int(STALE_AFTER.total_seconds() // 3600),
            pending=pending,
            hidden=hidden,
            historical=historical,
            more=more,
            closure_holds=closure_holds,
            closure_holds_write=holds_write,
            closure_holds_mode=holds_mode,
        ),
    )


def _lovable_diagnostics(request: HttpRequest) -> Any:
    """The run ledger and the independent verification in counts and references; a Teema
    is linked only for a reader who may already open it, and the links are to the existing
    authorised workflows (nothing here resolves anything or writes to Lovable)."""
    from django.db.models import Q

    from app.legacy_import import lovable_diagnostics
    from app.matters.models import Matter

    diag = lovable_diagnostics.collect()
    shown = {d.reference for view in diag.parity for d in view.discrepancies}
    numbers: dict[tuple[int, int], str] = {}
    for reference in shown:
        year, _, number = reference.partition("_")
        if year.isdigit() and number.isdigit():
            numbers[(int(year), int(number))] = reference
    visible: dict[str, str] = {}
    if numbers:
        wanted = Q()
        for pair in numbers:
            wanted |= Q(reference_year=pair[0], reference_number=pair[1])
        for matter in Matter.objects.visible_to(request.user).filter(wanted):
            reference = numbers.get((matter.reference_year, matter.reference_number), "")
            visible[reference] = reverse("matters:matter_detail", args=[matter.pk])
    for view in diag.parity:
        for item in view.discrepancies:
            item.matter_url = visible.get(item.reference, "")
            if item.kind == "held":
                item.hold_url = (
                    f"{reverse('haldus:data_sync_release_hold')}?viide={quote(item.reference)}"
                )
    return diag


def _observation_summary(request: HttpRequest) -> dict[str, Any]:
    """The wider observation and the readiness assessment, in counts only
    (docs/adr/0201 §5, §7): the same read service Uuendused → Lovable asks.

    `status()` and `readiness()` give every caller their counts — they name no
    Teema — and the per-Teema plan rows, which do, are left out here whoever is
    reading. So a technical administrator sees how much there is, never what it
    says."""
    from app.core.views import readiness_summary
    from app.legacy_import import lovable_observability as obs

    status = obs.status(request.user)
    readiness = obs.readiness(request.user)
    return {
        "status": status,
        "readiness": readiness,
        "ready": readiness_summary(readiness),
    }


def _juristid_shown(name: str, value: Any, names: JuristidNames) -> str:
    """Juristid's own value (B) as the panel shows it: the owner's name, the
    stage's label, the opinion outcome in words (`lovable_display`, the panel's
    ISO day kept); anything else, missing and unknown included, as `_shown`."""
    shown = juristid_text(name, value, names, day=str)
    return _shown(value) if shown is None else shown


def _shown(value: Any) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, dict):
        return " · ".join(str(v) for k, v in value.items() if k != "id" and v not in (None, ""))
    if isinstance(value, list):
        return (
            "; ".join(
                " ".join(str(x) for x in item if x) if isinstance(item, list) else str(item)
                for item in value
            )
            or "—"
        )
    if isinstance(value, bool):
        return "jah" if value else "ei"
    return str(value)


@never_cache
@require_http_methods(["POST"])
def lovable_check(request: HttpRequest) -> HttpResponse:
    """`Kontrolli muudatusi`: the newest stored snapshot against Juristid now.

    Report-only. It reads no source and writes no Teema; it records one run in
    the ledger, so what it found is what the page then shows."""
    from app.haldus.data_sync_views import request_check

    _require(request, "lovable")
    request_check(request)
    return redirect("haldus:lovable")
