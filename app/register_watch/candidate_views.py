"""«Uued eelnõud»: drafts in the registers that are not a Teema yet (ADR 0218).

The department head's page. Each candidate is a proposal: «Uus teema» opens
Uus teema filled from it, «Seo olemasolevaga» writes its register addresses on
a Teema that already exists, «Märgi loetuks» only records the decision.
"""

from __future__ import annotations

import uuid
from typing import Any, cast

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from app.core import integration_status
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.register_watch import already_teema, candidate_notices, candidates
from app.register_watch.models import GovernmentAgenda, Strength, SweepRun
from app.search.services import clean_query, search_matters

NOT_HERE = "Lehte ei leitud."
NO_TEEMA = "Sellist avatud teemat ei leitud."
RETRY_DONE = "Kandidaat hinnatakse järgmisel öisel otsingul uuesti."


def _visible_open_teema(user: Any, reference: str) -> Any:
    from app.matters.models import Matter

    # Either namespace: «2026_241» is Lovable's, «J-2026-001» Juristid's own
    # (docs/adr/0241) — the field is filled with `display_reference`.
    condition = Matter.reference_q(reference or "")
    if condition is None:
        return None
    return (
        Matter.objects.visible_to(user)
        .filter(condition, is_open=True, deleted_at__isnull=True)
        .first()
    )


def _visible_open_teema_by_pk(user: Any, raw_pk: str) -> Any:
    """The Teema a person picked from «Seo»'s list, if they may still link it.

    The list was drawn for them a moment ago, but nothing in a posted value is
    trusted: the same visibility and openness `_visible_open_teema` asks of a
    typed number is asked again here.
    """
    from app.matters.models import Matter

    try:
        pk = uuid.UUID(raw_pk)
    except (TypeError, ValueError):
        return None
    return (
        Matter.objects.visible_to(user).filter(pk=pk, is_open=True, deleted_at__isnull=True).first()
    )


#: How many Teemad «Seo» offers for what was typed, and from how many letters.
TEEMA_CHOICE_LIMIT = 6
TEEMA_CHOICE_MIN_CHARACTERS = 3


def teema_choices_for(user: Any, query: str) -> list[Any]:
    """Open Teemad matching what was typed into «Seo», best first. Read only.

    The header search's own ranking and boundary (`search_matters`), so a Teema
    this person may not open is never offered, by title, reference or keyword
    (docs/adr/0038). Open ones only, as the link itself requires.
    """
    query = clean_query(query)
    if len(query) < TEEMA_CHOICE_MIN_CHARACTERS:
        return []
    found = search_matters(query=query, user=user, limit=TEEMA_CHOICE_LIMIT * 3)
    open_matters = [
        result.matter
        for result in found
        if result.matter.is_open and result.matter.deleted_at is None
    ]
    return open_matters[:TEEMA_CHOICE_LIMIT]


@login_required
@business_write_required
@require_http_methods(["GET"])
def teema_choices(request: HttpRequest) -> HttpResponse:
    """«Seo» on a new draft: the Teemad that match what was typed (owner, 2026-12-14).

    A number alone was the only way in, and nobody carries `2026_280` in their
    head. Typing a few letters of the title now lists the open Teemad that match,
    each a button that links the draft to it at once. Writes nothing itself;
    the choice posts to `decide`, which checks it again.
    """
    if not candidate_notices.may_decide(request.user):
        raise Http404(NOT_HERE)
    query = str(request.GET.get("teema", ""))
    return render(
        request,
        "register_watch/_teema_choices.html",
        {
            "choices": teema_choices_for(request.user, query),
            "asked": len(clean_query(query)) >= TEEMA_CHOICE_MIN_CHARACTERS,
        },
    )


#: Monitooring's sections, in the order of its tabs (ADR 0219).
SECTIONS = (
    ("eelnoud", "Uued eelnõud", "register_watch:candidates"),
    ("valitsus", "Valitsuse info", "register_watch:agendas"),
    ("riigikogu", "Riigikogu", "register_watch:riigikogu"),
    ("registrid", "Registrite dokumendid", "register_watch:review"),
)


def section_counts(user: Any) -> dict[str, int]:
    """What waits in each section, for its tab (owner, 2026-11-22).

    «Uued eelnõud»: the drafts on the list's open part. «Valitsuse info»: the items of
    the newest agenda judged to matter. «Registrite dokumendid»: the Teemad with new
    documents waiting (not the documents), among those the reader may see.
    """
    from app.register_watch import agenda, watch
    from app.register_watch.models import AgendaItem, Relevance

    newest = GovernmentAgenda.objects.order_by("-session_date").values_list("pk", flat=True).first()
    return {
        "eelnoud": candidates.worth_telling().count(),
        "valitsus": (
            AgendaItem.objects.filter(
                agenda_id=newest, strength__in=agenda.SHOWN, source_removed_at__isnull=True
            ).count()
            if newest
            else 0
        ),
        # Riigikogu invitations to koda nobody has decided yet (docs/adr/0226).
        "riigikogu": _riigikogu_waiting(),
        "registrid": watch.pending_for(user)
        .exclude(relevance=Relevance.UNRELATED)
        .values("matter_id")
        .distinct()
        .count(),
    }


def _riigikogu_waiting() -> int:
    from app.riigikogu import selectors

    return selectors.counts(None)


#: What a tab's count says on hover.
COUNT_TITLES = {
    "riigikogu": "Riigikogu kutset kojale ootab otsust",
    "eelnoud": "uut eelnõu ootab otsust",
    "valitsus": "olulist punkti viimases päevakorras",
    "registrid": "teemal on registrites uusi dokumente",
}


def monitooring_context(request: HttpRequest, active: str) -> dict[str, Any]:
    """What every Monitooring page shares: the tab strip with its counts."""
    counts = section_counts(request.user)
    return {
        "nav_active": "monitooring",
        "monitooring_sections": [
            {
                "key": key,
                "label": label,
                "url": reverse(name),
                "count": counts[key],
                "title": f"{counts[key]} {COUNT_TITLES[key]}",
            }
            for key, label, name in SECTIONS
        ],
        "monitooring_active": active,
    }


@login_required
@require_http_methods(["GET"])
def agenda_list(request: HttpRequest) -> HttpResponse:
    """«Valitsuse info»: the Government's weekly agendas, newest open (ADR 0219)."""
    if not candidate_notices.may_see(request.user):
        raise Http404(NOT_HERE)
    from app.matters.models import Matter
    from app.register_watch import agenda

    agendas = list(GovernmentAgenda.objects.prefetch_related("items")[:12])
    related_ids = {
        item.related_matter_id for a in agendas for item in a.items.all() if item.related_matter_id
    }
    # A TEST Teema is never offered as an agenda item's Teema (audit HR-09).
    visible = {
        m.pk: m
        for m in Matter.objects.visible_to(request.user).filter(pk__in=related_ids).real_data()
    }
    weeks = []
    for a in agendas:
        groups: dict[str, list[Any]] = {"shown": [], "check": [], "rest": []}
        for item in a.items.all():
            # A Teema the reader may not see is not named to them.
            cast(Any, item).related_shown = visible.get(item.related_matter_id)
            if item.strength in agenda.SHOWN:
                groups["shown"].append(item)
            elif item.strength in agenda.CHECK:
                groups["check"].append(item)
            else:
                groups["rest"].append(item)
        groups["shown"].sort(key=lambda i: (i.strength != Strength.STRONG, i.number))
        # Items no model verdict was read for, said in so many words (audit HR-02):
        # a partial answer leaves them «Hindamata», never quietly «Ei puutu».
        unjudged = sum(1 for item in a.items.all() if item.strength == Strength.UNJUDGED)
        weeks.append({"agenda": a, **groups, "total": len(a.items.all()), "unjudged": unjudged})
    return render(
        request,
        "register_watch/agendas.html",
        {
            **monitooring_context(request, "valitsus"),
            "weeks": weeks,
            "missing": agenda.missing_this_week(),
            "watch_on": agenda.enabled(),
        },
    )


@login_required
@require_http_methods(["GET"])
def candidate_list(request: HttpRequest) -> HttpResponse:
    if not candidate_notices.may_see(request.user):
        raise Http404(NOT_HERE)
    from app.matters.models import Matter

    rows = list(
        candidates.waiting()
        .prefetch_related("items", "invitations")
        .select_related("related_matter")
    )
    visible = set(
        Matter.objects.visible_to(request.user)
        .filter(pk__in=[row.related_matter_id for row in rows if row.related_matter_id])
        # A TEST Teema is never suggested as a draft's Teema (audit HR-09).
        .real_data()
        .values_list("pk", flat=True)
    )
    shown: list[Any] = []
    folded: list[Any] = []
    nameless: list[Any] = []
    for row in rows:
        # A Teema the reader may not see is not named to them.
        cast(Any, row).related_shown = (
            row.related_matter if row.related_matter_id in visible else None
        )
        cast(Any, row).judging_exhausted = candidates.judging_exhausted(row)
        cast(Any, row).invited_back = candidates.returned_for_an_invitation(row)
        if not row.match_key:
            nameless.append(row)
        elif row.strength in candidates.FOLDED:
            folded.append(row)
        else:
            shown.append(row)
    rank = {Strength.STRONG: 0, Strength.POSSIBLE: 1, Strength.UNJUDGED: 2}
    shown.sort(key=lambda row: rank.get(row.strength, 3))
    last_run = SweepRun.objects.order_by("-started_at").first()
    # QA-03 / R17-01: «nothing new» after a search that has not succeeded for
    # a night and a half is not the same as nothing new. The freshness rule is
    # the integration overview's (`integration_status._sweep`): only a run that
    # finished without errors counts.
    last_success = (
        SweepRun.objects.filter(finished_at__isnull=False, errors=[])
        .order_by("-finished_at")
        .first()
    )
    sweep_stale = candidates.enabled() and (
        last_success is None
        or last_success.finished_at is None
        or timezone.now() - last_success.finished_at > integration_status.DAILY_STALE_AFTER
    )
    return render(
        request,
        "register_watch/candidates.html",
        {
            **monitooring_context(request, "eelnoud"),
            "shown": shown,
            "folded": folded,
            "nameless": nameless,
            "matched": already_teema.matched(request.user),
            "may_decide": candidate_notices.may_decide(request.user),
            "last_run": last_run,
            "last_run_problem": candidates.run_problem(last_run),
            "sweep_on": candidates.enabled(),
            "sweep_stale": sweep_stale,
            "last_success": last_success,
        },
    )


def _back() -> HttpResponseRedirect:
    return HttpResponseRedirect(reverse("register_watch:candidates"))


@login_required
@business_write_required
@require_http_methods(["POST"])
def decide(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Uus teema», «Seo olemasolevaga», «Märgi loetuks» or «Hinda uuesti» (INTB-14)."""
    if not candidate_notices.may_decide(request.user):
        raise Http404(NOT_HERE)
    if request.POST.get("otsus") == "tagasi":
        taken_off = already_teema.matched(request.user).filter(pk=pk).first()
        try:
            if taken_off is None:
                raise DomainError(already_teema.NOT_BROUGHT_BACK)
            already_teema.bring_back(taken_off, actor=request.user)
        except DomainError as refusal:
            messages.error(request, str(refusal))
        return _back()
    candidate = candidates.waiting().filter(pk=pk).first()
    if candidate is None:
        messages.error(request, candidates.ALREADY_DECIDED)
        return _back()
    # A Teema picked from «Seo»'s list is its own submit button, so it carries
    # the Teema rather than `otsus` — and means «Seo».
    decision = "seo" if request.POST.get("seo_teema") else request.POST.get("otsus")
    if decision == "lisa":
        return HttpResponseRedirect(f"{reverse('matters:matter_create')}?kandidaat={candidate.pk}")
    try:
        if decision == "hinda":
            # «Hinda uuesti» (INTB-14): once, for a candidate whose attempts are spent.
            candidates.retry_judging(candidate, actor=request.user)
            messages.success(request, RETRY_DONE)
            return _back()
        if decision == "seo":
            picked = request.POST.get("seo_teema")
            matter = (
                _visible_open_teema_by_pk(request.user, str(picked))
                if picked
                else _visible_open_teema(request.user, str(request.POST.get("teema", "")))
            )
            if matter is None:
                messages.error(request, NO_TEEMA)
                return _back()
            candidates.attach(candidate, matter, actor=request.user)
            messages.success(request, f"Seotud teemaga „{matter.title}”.")
        else:
            candidates.dismiss(candidate, actor=request.user)
    except DomainError as refusal:
        messages.error(request, str(refusal))
    return _back()


@login_required
@business_write_required
@require_http_methods(["POST"])
def agenda_decide(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Lisa teemale» or «Märgi loetuks» on a Government agenda item tied to a Teema.

    From Monitooring → «Valitsuse info» or from the Teema's «Registritest» tab
    (``tagasi=teema``), and back there. Only a waiting item on an open Teema the
    reader may see; anything else is a 404.
    """
    from app.register_watch import agenda

    item = agenda.own_pending(request.user, pk)
    if item is None:
        raise Http404("Päevakorrapunkti ei leitud.")
    try:
        if request.POST.get("otsus") == "lisa":
            from app.register_watch.views import own_files

            agenda.add_to_teema(
                item,
                actor=request.user,
                comment=request.POST.get("markus", "")[:4000],
                uploads=own_files(request),
            )
            messages.success(request, "Päevakorrapunkt lisati teemale.")
        else:
            agenda.dismiss(item, actor=request.user)
    except DomainError as refusal:
        messages.error(request, str(refusal))
    if request.POST.get("tagasi") == "teema":
        return HttpResponseRedirect(
            reverse("matters:matter_registers", kwargs={"pk": item.related_matter_id})
        )
    return HttpResponseRedirect(reverse("register_watch:agendas"))


@login_required
@business_write_required
@require_http_methods(["POST"])
def audience(request: HttpRequest) -> HttpResponse:
    """The head opens Monitooring to every reader, or keeps it to the head (ADR 0219).

    Pressed in Haldus → Osakonna töökorraldus (owner, 2026-11-22), and back there.
    """
    if not candidate_notices.is_head(request.user):
        raise Http404(NOT_HERE)
    candidate_notices.set_everyone(request.POST.get("koigile") == "1")
    # Back to the section it was pressed on, one of Monitooring's own (never a free URL).
    names = {key: name for key, _label, name in SECTIONS} | {"haldus": "haldus:osakond"}
    return HttpResponseRedirect(
        reverse(names.get(str(request.POST.get("tagasi", "")), "register_watch:candidates"))
    )
