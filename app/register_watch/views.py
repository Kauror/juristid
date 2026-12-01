"""«Uued dokumendid registrites»: what the watch found, for a lawyer to add or skip (ADR 0217)."""

from __future__ import annotations

import uuid
from collections import OrderedDict
from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.register_watch import register_files, watch
from app.register_watch.models import Relevance, WatchSource

WHOSE = ("minu", "koik")


def _filters(source: Any) -> dict[str, str]:
    whose = str(source.get("kelle", "") or "")
    from app.matters.models import Matter

    teema = str(source.get("teema", "") or "").strip()
    year, _, number = teema.partition("_")
    # «2026_190», «J-2026-001» (docs/adr/0241), or the Teema's id: the Teema
    # page links by id, so its own number stays on that page once
    # (tests/test_identifier_free_ui.py).
    known = (
        (year.isdigit() and number.isdigit())
        or Matter.parse_native_reference(teema) is not None
        or _is_uuid(teema)
    )
    return {"kelle": whose if whose in WHOSE else "minu", "teema": teema if known else ""}


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def _rows(request: HttpRequest, chosen: dict[str, str]) -> Any:
    rows = watch.pending_for(request.user)
    if chosen["teema"]:
        from app.matters.models import Matter

        condition = Matter.reference_q(chosen["teema"], prefix="matter__")
        if condition is None:  # the Teema's id
            return rows.filter(matter_id=chosen["teema"])
        return rows.filter(condition)
    if chosen["kelle"] == "minu":
        rows = rows.filter(matter__owner_id=request.user.pk)
    return rows


def _teema(request: HttpRequest, reference: str) -> Any:
    from app.matters.models import Matter

    visible = Matter.objects.visible_to(request.user).filter(deleted_at__isnull=True)
    if _is_uuid(reference):
        return visible.filter(pk=reference).first()
    condition = Matter.reference_q(reference)
    if condition is None:
        return None
    return visible.filter(condition).first()


def waiting_count(user: Any, matter: Any) -> int:
    """For the Teema page's «Registritest» tab: how many documents wait on it.

    One query, and none on a closed Teema (the watch reads open ones only).
    What the model called unrelated is not counted: it waits folded away.
    """
    if not matter.is_open:
        return 0
    # Register documents and the Government's agenda items tied to the Teema
    # (docs/adr/0219, amendment 2026-11-22), counted together in one query.
    from django.db.models import Count, IntegerField, OuterRef, Subquery
    from django.db.models.functions import Coalesce

    from app.matters.models import Matter
    from app.register_watch import agenda

    documents = (
        watch.pending_for(user)
        .filter(matter=OuterRef("pk"))
        .exclude(relevance=Relevance.UNRELATED)
        .order_by()
        .values("matter")
        .annotate(n=Count("pk"))
        .values("n")
    )
    items = (
        agenda.proposals()
        .filter(related_matter=OuterRef("pk"))
        .order_by()
        .values("related_matter")
        .annotate(n=Count("pk"))
        .values("n")
    )
    row = (
        Matter.objects.filter(pk=matter.pk)
        .annotate(
            d=Coalesce(Subquery(documents), 0, output_field=IntegerField()),
            a=Coalesce(Subquery(items), 0, output_field=IntegerField()),
        )
        .values_list("d", "a")
        .first()
    )
    return sum(row) if row else 0


#: Senders whose document registers the watch does not read (ADR 0217 §3 and
#: `docs/adr/0217`'s «deliberately not read»): their Teemad are not updated
#: automatically, and the tab says so instead of waiting for nothing.
UNREAD_REGISTERS = frozenset(
    {
        "Siseministeerium",
        "Regionaal- ja Põllumajandusministeerium",
        "Maaeluministeerium",
        "Välisministeerium",
        "Riigikantselei",
    }
)

#: The «Registritest» tab's three states besides being watched.
CLOSED_LINE = "Lõpetatud teemat registrites ei jälgita."
#: A restricted or TEST Teema: nothing about it leaves the application, its
#: search words included (`outbound.may_send`, audit INTB-09).
NOT_SENT_LINE = (
    "Piiratud ligipääsuga või testteemat registrites ei jälgita: selle pealkirja ega "
    "otsingusõnu ei saadeta väljapoole."
)
UNREAD_LINE = (
    "Seda teemat ei uuendata automaatselt: {sender} dokumendiregistrit ei saa masinaga "
    "lugeda. Kontrolli registrit käsitsi."
)
UNKNOWN_LINE = (
    "Seda teemat ei uuendata automaatselt: pealkirjast ega saatjast ei selgu, millises "
    "registris otsida. Vali register ja lisa otsingusõnad, siis kontrollitakse seda igal ööl."
)
WATCHED_LINE = (
    "Registreid kontrollitakse automaatselt igal ööl. Leitud dokument jõuab teemasse "
    "alles siis, kui sa selle lisad."
)


def _sender_name(matter: Any) -> str:
    """The Teema's ministry as the watch would read it: confirmed sender, else the proposed one."""
    for organisation in matter.source_organisations.all():
        return str(organisation.name)
    suggestion = getattr(matter, "classification_suggestion", None)
    sender = suggestion.sender if suggestion is not None else None
    return str(sender.name) if sender is not None else ""


def watch_state(matter: Any, watching: list[Any]) -> dict[str, str]:
    """Whether the nightly check covers this Teema, and the one line that says so.

    Watched when it already has an active source, or when the next run would
    give it one (`watch.ensure_targets`: a bill number in the title, or words
    from the title in its ministry's register). Read without the network.
    """
    from app.register_watch import outbound, phrases
    from app.register_watch.sources import riigikogu

    if not matter.is_open:
        return {"state": "closed", "line": CLOSED_LINE}
    if not outbound.may_send(matter):
        return {"state": "not_sent", "line": NOT_SENT_LINE}
    if watching or riigikogu.bill_mark(matter.title) is not None:
        return {"state": "watched", "line": WATCHED_LINE}
    if phrases.ministry_source(matter) is not None and phrases.words(matter.title):
        return {"state": "watched", "line": WATCHED_LINE}
    sender = _sender_name(matter)
    if sender in UNREAD_REGISTERS:
        return {"state": "unread", "line": UNREAD_LINE.format(sender=sender)}
    return {"state": "unknown", "line": UNKNOWN_LINE}


def teema_panel(user: Any, matter: Any) -> dict[str, Any]:
    """The «Registritest» tab's own context: this Teema's waiting documents and its watch."""
    shown: list[Any] = []
    unrelated: list[Any] = []
    for finding in watch.pending_for(user).filter(matter=matter):
        (unrelated if finding.relevance == Relevance.UNRELATED else shown).append(finding)
    watching = list(matter.watch_targets.filter(active=True).order_by("source"))
    from app.register_watch import agenda
    from app.riigikogu import bills
    from app.riigikogu import selectors as parliament

    return {
        # The Riigikogu: this Teema's tied bills, invitations, dates, sittings (ADR 0226 §3).
        # Not drawn at all while the monitoring is off (ADR 0224 «What the switch
        # disables»): the tab is then exactly the register watch's.
        "parliament": parliament.teema(user, matter) if bills.switched_on() else None,
        # The Government's agenda items tied to this Teema, waiting for a decision.
        "agenda_proposals": agenda.teema_proposals(matter) if matter.is_open else [],
        "register_shown": shown,
        "register_unrelated": unrelated,
        "register_watching": watching,
        "register_state": watch_state(matter, watching),
        "home_source": _home_source(matter),
        "phrase_sources": [
            (value, label) for value, label in WatchSource.choices if value in watch.SEARCHED
        ],
        # The decide and phrase forms come back to this tab, not the review page.
        "filters": {"kelle": "", "teema": ""},
        "register_return": "teema",
    }


def _home_source(teema: Any) -> str:
    """The register the phrase form starts on: the one searched by words, else the ministry's."""
    if teema is None:
        return ""
    from app.register_watch import phrases

    active = teema.watch_targets.filter(origin__in=watch.PHRASE_ORIGINS, active=True).first()
    if active is not None:
        return str(active.source)
    home = phrases.ministry_source(teema)
    return str(home) if home else ""


@require_safe
@login_required
def review(request: HttpRequest) -> HttpResponse:
    """Monitooring → «Registrite dokumendid»: every Teema's waiting documents (ADR 0219).

    The head's, like the rest of Monitooring, until the head opens it to everyone. A
    lawyer decides on a Teema's documents on its own «Registritest» tab.
    """
    from app.register_watch import candidate_notices, candidate_views

    if not candidate_notices.may_see(request.user):
        raise Http404(candidate_views.NOT_HERE)
    chosen = _filters(request.GET)
    teema = _teema(request, chosen["teema"]) if chosen["teema"] else None
    if chosen["teema"]:
        chosen["teema"] = teema.display_reference if teema is not None else ""
    groups: OrderedDict[Any, dict[str, Any]] = OrderedDict()
    for finding in _rows(request, chosen):
        group = groups.setdefault(
            finding.matter_id, {"matter": finding.matter, "shown": [], "unrelated": []}
        )
        bucket = "unrelated" if finding.relevance == Relevance.UNRELATED else "shown"
        group[bucket].append(finding)
    for group in groups.values():
        group["count"] = len(group["shown"]) + len(group["unrelated"])
    return render(
        request,
        "register_watch/review.html",
        {
            **candidate_views.monitooring_context(request, "registrid"),
            "filters": chosen,
            "groups": list(groups.values()),
            "total": sum(len(g["shown"]) + len(g["unrelated"]) for g in groups.values()),
            "teema": teema,
            "watching": (
                list(teema.watch_targets.filter(active=True).order_by("source")) if teema else []
            ),
            "home_source": _home_source(teema),
            "phrase_sources": [
                (value, label) for value, label in WatchSource.choices if value in watch.SEARCHED
            ],
        },
    )


def _back(request: HttpRequest, matter_id: Any = None) -> HttpResponseRedirect:
    """Where a decision returns: the Teema's «Registritest» tab when it came from there.

    The tab is built from the finding's own Teema, never from the request, so the
    field can only choose between two of this application's own pages.
    """
    if matter_id is not None and request.POST.get("tagasi") == "teema":
        return HttpResponseRedirect(reverse("matters:matter_registers", kwargs={"pk": matter_id}))
    query = {key: value for key, value in _filters(request.POST).items() if value}
    return HttpResponseRedirect(f"{reverse('register_watch:review')}?{urlencode(query)}")


def own_files(request: HttpRequest) -> list[Any]:
    """The files a lawyer added to «Lisa märkena» (``failid``), refused as a batch over the limits.

    Each one is then validated by `+ Märge`'s own use case like any other
    upload: one unusable file refuses the whole save, with its reason.
    """
    from app.documents.uploads import check_upload_batch

    files = [handle for handle in request.FILES.getlist("failid") if handle]
    check_upload_batch([handle.size or 0 for handle in files])
    return files


def _tell_about_files(request: HttpRequest, fetched: register_files.Fetched) -> None:
    if fetched.unreachable:
        messages.warning(request, "Registrist ei saanud faili alla laadida; märkes on link.")
    elif fetched.missed:
        messages.warning(
            request,
            "Neid faile ei saanud lisada (link on märkes): " + ", ".join(fetched.missed) + ".",
        )


def _add(
    request: HttpRequest,
    finding: Any,
    own: list[Any],
    fetched: register_files.Fetched,
    comment: str,
) -> None:
    for handle in own:
        handle.seek(0)  # a retried save reads the lawyer's files again
    watch.add_to_teema(
        finding,
        actor=request.user,
        comment=comment,
        uploads=[*own, *fetched.uploads],
        missed_links=(list(finding.files or []) if fetched.unreachable else fetched.missed_links),
    )


@login_required
@business_write_required
@require_http_methods(["POST"])
def decide(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Lisa märkena» or «Märgi loetuks»."""
    finding = watch.own_pending(request.user, pk)
    if finding is None:
        raise Http404("Dokumenti ei leitud.")
    try:
        decision = request.POST.get("otsus")
        if decision == "lisa":
            # The register's own files come with the note (owner, 2026-11-22),
            # fetched before the save so no row lock waits on a register.
            # The lawyer's own files first (dropped on «Märkus», owner
            # 2026-11-23), checked as one request's batch, then the register's.
            # The fetch has one time budget (HR-04): a slow register costs the
            # files, never the note, and a missed file's link goes into it. When
            # the register did not answer at all, the links found by the nightly
            # look-up (`WatchFinding.files`) stand in.
            # A register file `+ Märge` refuses (an error page saved as .pdf)
            # must not cost the note either: each one is checked first and a
            # refused one, or one over the request limits, goes to the note as
            # a link (`Fetched.screen`). Should the save still refuse, it is
            # tried once more without the register's files. A refusal that
            # comes from the lawyer's own file refuses again.
            from app.documents.uploads import UploadRejected

            own = own_files(request)
            fetched = register_files.fetch(finding.target.source, finding.external_id)
            fetched.screen([int(handle.size or 0) for handle in own])
            comment = request.POST.get("markus", "")[:4000]
            try:
                _add(request, finding, own, fetched, comment)
            except UploadRejected:
                if not fetched.uploads:
                    raise
                fetched.give_up_uploads()
                _add(request, finding, own, fetched, comment)
            _tell_about_files(request, fetched)
        else:
            watch.dismiss(finding, actor=request.user)
    except DomainError as refusal:
        messages.error(request, str(refusal))
    return _back(request, finding.matter_id)


@login_required
@business_write_required
@require_http_methods(["POST"])
def dismiss_all(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Märgi kõik loetuks»: skip every document still waiting on one Teema (owner, 2026-11-22).

    For when the ones that matter have been added: the rest go in one press. Only
    the reader's own waiting findings on a Teema they may see; each is skipped
    through `watch.dismiss`, exactly as one «Märgi loetuks» would.

    From the Teema's own «Registritest» tab (``tagasi=teema``, owner 2026-11-23)
    «kõik» is everything that tab lists, so the Government's agenda items tied
    to the Teema go too, each through `agenda.dismiss`; the tab is where it
    returns. Folded-away «Ei puutu teemasse» findings are waiting findings and
    go with the rest, as they do from Monitooring.
    """
    from app.matters.models import Matter
    from app.register_watch import agenda

    waiting: list[Any] = list(watch.pending_for(request.user).filter(matter_id=pk))
    from_teema = request.POST.get("tagasi") == "teema"
    items: list[Any] = []
    if from_teema:
        teema = (
            Matter.objects.visible_to(request.user)
            .filter(pk=pk, is_open=True, deleted_at__isnull=True)
            .first()
        )
        items = agenda.teema_proposals(teema) if teema is not None else []
    if not waiting and not items:
        raise Http404("Ootel dokumente ei leitud.")
    skipped = 0
    for finding in waiting:
        try:
            watch.dismiss(finding, actor=request.user)
            skipped += 1
        except DomainError:
            continue  # decided by somebody else meanwhile
    for item in items:
        try:
            agenda.dismiss(item, actor=request.user)
            skipped += 1
        except DomainError:
            continue
    messages.success(
        request,
        "1 dokument märgiti loetuks." if skipped == 1 else f"{skipped} dokumenti märgiti loetuks.",
    )
    return _back(request, pk if from_teema else None)


@login_required
@business_write_required
@require_http_methods(["POST"])
def phrase(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Otsingusõnad»: the words a Teema is searched by in one ministry register."""
    from app.matters.models import Matter

    matter = (
        Matter.objects.visible_to(request.user)
        .filter(pk=pk, is_open=True, deleted_at__isnull=True)
        .first()
    )
    if matter is None:
        raise Http404("Teemat ei leitud.")
    try:
        watch.set_phrase(
            matter,
            source=str(request.POST.get("allikas", "") or ""),
            text=str(request.POST.get("sonad", "") or ""),
        )
    except DomainError as refusal:
        messages.error(request, str(refusal))
    if request.POST.get("tagasi") == "teema":
        return HttpResponseRedirect(reverse("matters:matter_registers", kwargs={"pk": matter.pk}))
    query = urlencode({"teema": matter.display_reference})
    return HttpResponseRedirect(f"{reverse('register_watch:review')}?{query}")
