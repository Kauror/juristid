"""Minu töö: Minu asjad, a colleague's desk, Minu statistika, the notepad,
«Uus asi», Saabunud and filing material that has just arrived.

Out of `app/matters/views.py`, which was split by page. Shared helpers come
from `app/matters/view_support.py`, never from `views.py`. The routes in
`urls.py` name this file; `views.py` does not carry these names any more.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_safe

from app.core.dates import format_estonian_date
from app.core.decorators import business_write_required
from app.core.enums import Visibility
from app.core.errors import DomainError
from app.core.middleware import is_htmx
from app.documents import pending as pending_uploads
from app.legacy_import.register_display import snapshot_label, source_instructions_for
from app.matters import (
    department_dashboard,
    intake_staging,
    register_filters,
    selectors,
    work_items,
)
from app.matters import person_work as person_workspace
from app.matters.assignment_services import acknowledge_assignment_notice
from app.matters.department_dashboard import SeisFigure
from app.matters.enums import RecordMode
from app.matters.intake import (
    IncomingFormAlreadySubmitted,
    check_incoming_batch,
    read_incoming_files,
    register_incoming,
)
from app.matters.matter_create_forms import IncomingIntakeForm
from app.matters.models import Matter, MatterAssignmentNotice
from app.matters.my_work import (
    HORIZON_PARAM,
    VIEW_PARAM,
    build_my_work,
    horizon_from,
    view_from,
)
from app.matters.view_support import _answer_repeated_create, get_visible_matter

# ---------------------------------------------------------------------------
# Minu töö
# ---------------------------------------------------------------------------


@require_safe
@login_required
def my_work(request: HttpRequest) -> HttpResponse:
    """Minu asjad — one chronological answer to "what do I do now".

    Every population on the page is read once, through the shared work model, so
    the strip's counts and the bands under them come from the same list and
    cannot disagree (app/matters/work_items.py).
    """
    return _render_person_work(request, subject=request.user, is_self=True)


@login_required
@require_GET
def my_statistics(request: HttpRequest) -> HttpResponse:
    """Minu statistika — the signed-in person's own figures (FUNC-003, docs/adr/0223).

    Self only: there is no address for anybody else's, so the route takes no
    person, and a department head opening it reads their own figures.
    """
    from app.matters import stat_periods
    from app.matters.my_statistics import my_statistics as build

    today = timezone.localdate()
    # The period, the figure and «Näita kõiki» are the whole state, all in the
    # URL (docs/adr/0223 §11); no parameter names a person.
    period = stat_periods.parse(request.GET, today)
    stats = build(
        request.user,
        today,
        period,
        request.GET.get("naitaja", ""),
        show_all=request.GET.get("kaik") == "1",
        path=request.path,
        selected_bucket=request.GET.get("valik", ""),
    )
    return render(
        request,
        "matters/my_statistics.html",
        {
            "stats": stats,
            "first_day": stat_periods.FIRST_DAY,
            "nav_active": "minu_asjad",
        },
    )


@require_safe
@login_required
def person_work(request: HttpRequest, pk: Any) -> HttpResponse:
    """One colleague's desk, for that colleague or for the department head.

    The same page, the same read model and the same template as Minu asjad.
    What differs is three things and they are all in `_render_person_work`: the
    crumb and switcher above the heading, Kiirvaade where the notes are, and the
    notes themselves — which are not fetched here at all
    (app/matters/person_work.py).

    404 rather than 403 for anybody else, and 404 for an id that names nobody:
    the two answers are identical on purpose, so the route cannot be used to
    find out who exists.
    """
    subject = person_workspace.resolve_subject(pk)
    if subject is None or not person_workspace.may_open_person_work(request.user, subject):
        raise Http404("See töölaud ei ole sinu oma.")
    return _render_person_work(request, subject=subject, is_self=subject.pk == request.user.pk)


def _person_calendar(request: HttpRequest, *, subject: Any, today: Any, items: Any = None) -> Any:
    """The rail's calendar (app/matters/calendar.py), its links on this page's address.

    Every link keeps the page's other parameters — `kuni`, `vaade` — exactly as
    they are and changes only the calendar's two, so moving the calendar never
    moves the timeline or the portfolio filter beside it.
    """
    from app.matters import calendar as work_calendar

    def query_for(changes: dict[str, str | None]) -> str:
        params = request.GET.copy()
        for key, value in changes.items():
            if value is None:
                params.pop(key, None)
            else:
                params[key] = value
        encoded = params.urlencode()
        return f"{request.path}?{encoded}" if encoded else request.path

    return work_calendar.build_calendar(
        request.user, subject, params=request.GET, today=today, query_for=query_for, items=items
    )


def _wants_calendar_fragment(request: HttpRequest) -> bool:
    """An HTMX swap of the calendar alone — never a history restore (see `_wants_fragment`)."""
    from app.matters.calendar import ELEMENT_ID

    return (
        is_htmx(request)
        and request.headers.get("HX-History-Restore-Request") != "true"
        and request.headers.get("HX-Target") == ELEMENT_ID
    )


def _render_person_work(request: HttpRequest, *, subject: Any, is_self: bool) -> HttpResponse:
    today = timezone.localdate()
    if _wants_calendar_fragment(request):
        # The calendar's own navigation: nothing else on the page is read.
        return render(
            request,
            "matters/partials/work_calendar.html",
            {
                "calendar": _person_calendar(request, subject=subject, today=today),
                "is_self": is_self,
            },
        )
    horizon = horizon_from(request.GET.get(HORIZON_PARAM), today)
    view = view_from(request.GET.get(VIEW_PARAM))
    work = build_my_work(request.user, today=today, horizon=horizon, subject=subject, view=view)

    context: dict[str, Any] = {
        "today": today,
        "work": work,
        "is_self": is_self,
        "subject": subject,
        # One query for the whole rail, not one per row. The register's own
        # sentence is the context a lawyer needs in order to set a next
        # step, and these Matters are by definition the ones where only the
        # register has anything to say (ADR 0021).
        "source_instructions": source_instructions_for([row.matter for row in work.quiet]),
        # Which approved workbook that wording is a photograph of. Excel is
        # still being edited, so an undated "Excelist" chip invites somebody
        # to act on a sentence that has since moved (ADR 0021).
        "source_snapshot": snapshot_label(),
        "nav_active": "minu_asjad",
        "calendar": _person_calendar(request, subject=subject, today=today, items=work.items),
    }
    if is_self:
        # Fetched only here, and only for `request.user`. The manager branch
        # does not read it, so the block it feeds is absent from that response
        # rather than hidden in it (01-EHITUSJUHIS §3.5).
        context["scratchpad"] = person_workspace.scratchpad_for(request.user)
        # Which stored version the box is being filled from, so a second tab's
        # autosave can be refused rather than allowed to overwrite it (QA-09).
        context["scratchpad_revision"] = person_workspace.scratchpad_revision(context["scratchpad"])
        # The rows' «!» markers: the reader's own unread notices, by Teema
        # (owner, 2026-11-16). The same population as the bell and the block.
        from app.notifications import inbox as notification_inbox

        # Read once: the block reuses it (`notifications_block`).
        context["inbox_items"] = notification_inbox.inbox_for(request.user, today)
        context["row_notices"] = notification_inbox.by_matter(context["inbox_items"])
        # «Uus asi» and every other notification are read by the template's
        # `{% notifications_block %}`, inside the `is_self` branch, for
        # `request.user` only (docs/adr/0198 §6). A colleague's unread
        # hand-overs are their own workflow state: the department head's branch
        # below never draws the block, so there is no section, no heading and no
        # Matter title from this queue anywhere in that response
        # (app/matters/person_work.py, docs/adr/0051).
    else:
        context["switcher"] = person_workspace.build_switcher(subject)
        # The switcher's people are the department's workers, which is exactly
        # the context processor's `colleagues`: one read for both (D-04).
        context["colleagues"] = context["switcher"].people
    return render(request, "matters/my_work.html", context)


@login_required
@require_http_methods(["POST"])
def open_assignment_notice(request: HttpRequest, notice_id: Any) -> HttpResponse:
    """Open a newly assigned Matter *from* «Uus asi», and mark it seen.

    A POST rather than a link, and its own route rather than a side effect of
    `matter_detail`, because the two are different facts. Opening the Matter
    says the page was rendered; this says *the recipient acted on the notice*.
    They come apart in the case the product explicitly requires: somebody who
    creates a Teema and puts their own name on it is redirected straight into
    it, and if rendering counted, their own «Uus asi» would clear itself before
    they ever saw Minu asjad (docs/adr/0051).

    Four refusals, all 404 and all in the order that leaks least:

    * a notice that is not this person's does not resolve — `recipient` is in
      the lookup, so user A cannot acknowledge user B's row and cannot learn
      that it exists;
    * a **superseded** notice does not resolve either. The block on the rail is
      gone the moment the file is handed on, but the page somebody already has
      open is not: a browser sitting on Minu asjad from before the reassignment
      still carries the form. That stale POST must not turn a retired receipt
      into a viewed one — `superseded_at` and `viewed_at` are two different
      terminal reasons, and «the file left this desk» must never be recorded as
      «this person looked at it» (docs/adr/0051);
    * the Matter goes through `get_visible_matter` like every other route, so a
      restricted file is 404 here as it is everywhere else. Ownership is not
      authorization;
    * an unknown id is the same 404 as the other three.

    A notice that is merely *already viewed* still resolves, and deliberately.
    That is not a stale form, it is the same live receipt submitted twice — a
    double click, a resend, a back button — and the stamp is one conditional
    UPDATE, so the second POST changes nothing and lands the reader on the
    Matter exactly as the first did.
    """
    notice = get_object_or_404(
        MatterAssignmentNotice.objects.select_related("matter"),
        pk=notice_id,
        recipient=request.user,
        superseded_at__isnull=True,
    )
    matter = get_visible_matter(request, notice.matter_id)
    acknowledge_assignment_notice(notice=notice, actor=request.user)
    return redirect(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))


@login_required
@require_http_methods(["POST"])
def save_scratchpad(request: HttpRequest) -> HttpResponse:
    """Autosave the signed-in person's own notepad.

    `request.user`, and nothing else. There is no subject parameter, this view
    does not read one, and the service it calls has no signature that could
    accept one — so there is no URL, form field or header that widens this to
    another person's notes (03-BACKEND §2).

    Answers the saved timestamp as a fragment, because the only thing the page
    needs back is the meta line under the textarea.

    **A stale autosave is refused, not applied.** Minu asjad is the page most
    likely to be open in a second tab all day, and this pad files no history — so
    a last-write-wins overwrite left nothing anywhere to recover the overwritten
    version from. 409 with the newer text beside the box, the person's own words
    untouched in it, and no write at all (QA-09, `_note_conflict`'s sibling).
    """
    try:
        row = person_workspace.save_scratchpad(
            request.user,
            request.POST.get("body", ""),
            expected_revision=request.POST.get("revision", ""),
        )
    except person_workspace.ScratchpadConflict as conflict:
        return render(
            request,
            "matters/partials/scratchpad_conflict.html",
            {
                "scratchpad_conflict": str(conflict),
                "scratchpad_server": conflict.current,
            },
            status=409,
        )
    return render(
        request,
        "matters/partials/scratchpad_meta.html",
        {
            "scratchpad": row,
            # `_saved_`, not `scratchpad_revision`: the page's own context carries
            # that name for the form's hidden field, and one name for both put two
            # elements with the same id on the first render (QA-09).
            "scratchpad_saved_revision": person_workspace.scratchpad_revision(row),
        },
    )


@require_safe
@login_required
def inbox(request: HttpRequest) -> HttpResponse:
    """Saabunud — the triage entry point.

    Deliberately thin: what has arrived and nobody has taken, and what was
    opened lately. Machine intake and an `IntakeItem` queue are later work and
    are not faked here.

    The strip's three figures are counted through the register's own filter
    pipeline over the parameters that *are* their definition, so each number and
    the list its link opens are one query rather than two similar ones
    (`register_population`, 01-EHITUSJUHIS §3.3).
    """
    today = timezone.localdate()
    # The strip's «vastutajata teemat» population — open, FULL, no owner — so
    # the heading's count and the figure above it are one number (UX-12): the
    # list used to include open archive rows the figure never counted.
    unassigned_queryset = (
        selectors.matter_list_queryset(request.user)
        .filter(owner__isnull=True, is_open=True, record_mode=RecordMode.FULL)
        .order_by("-created_at")
    )
    unassigned_total = unassigned_queryset.count()
    unassigned = list(unassigned_queryset[:INBOX_LIMIT])
    recent = (
        selectors.matter_list_queryset(request.user)
        .filter(is_open=True)
        .order_by("-created_at")[:10]
    )
    return render(
        request,
        "matters/inbox.html",
        {
            # Four rows on screen and the rest behind «Näita veel N ▾» — the
            # same list, sliced here rather than fetched twice, so the number in
            # the heading and what the accordion opens cannot disagree
            # (02-EKRAANID §F).
            "unassigned": unassigned[:INBOX_PREVIEW],
            "unassigned_rest": unassigned[INBOX_PREVIEW:],
            "unassigned_total": unassigned_total,
            "recent": recent,
            "seis": inbox_figures(request.user, today),
            "source_instructions": source_instructions_for([*unassigned, *recent]),
            "source_snapshot": snapshot_label(),
            "nav_active": "saabunud",
        },
    )


#: How many unassigned rows the table shows before the rest go behind
#: «Näita veel N ▾», and how many the accordion may hold at all
#: (02-EKRAANID §F). The honest total is in the heading either way, and the
#: strip's own figure links to the register for the rest.
INBOX_PREVIEW = 4
INBOX_LIMIT = 25


def inbox_figures(user: Any, today: date) -> list[SeisFigure]:
    """«vastutajata teemat», «loodud sel nädalal», «loodud sel kuul».

    Counted and linked through the same register parameters, so a reader who
    follows a number lands on exactly the rows it counted.
    """
    population = Matter.objects.visible_to(user)

    def figure(key: str, caption: str, tone: str, **params: Any) -> SeisFigure:
        query = {"olek": "avatud", "liik": RecordMode.FULL.value, **params}
        return SeisFigure(
            key=key,
            value=register_filters.register_population(
                user, query, today=today, population=population
            ).count(),
            caption=caption,
            url=department_dashboard.register_url(**query),
            tone=tone,
        )

    week_start = work_items.start_of_iso_week(today)
    return [
        figure("unassigned", "vastutajata teemat", "warning", vastutaja=selectors.MISSING),
        figure(
            "week",
            "loodud sel nädalal",
            "",
            loodud_alates=format_estonian_date(week_start),
            loodud_kuni=format_estonian_date(today),
        ),
        figure(
            "month",
            "loodud sel kuul",
            "",
            loodud_alates=format_estonian_date(today.replace(day=1)),
            loodud_kuni=format_estonian_date(today),
        ),
    ]


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def intake(request: HttpRequest) -> HttpResponse:
    """File material that has just arrived, files first.

    The second legitimate way into a Matter. `Uus teema` stays title-first and
    needs nothing but a title; this path starts from the PDF a ministry sent,
    which is how most incoming work actually begins.

    Every upload is validated *before* anything is written, so a rejected file
    cannot leave a half-made Matter behind looking like real work.

    **A refusal keeps the files** (app/documents/pending.py), as on `Uus
    teema`: a browser cannot put a file back into a file input, so the good
    files of a refused save are held and the re-rendered form names them with
    their `pending` keys. The corrected save files them without a re-pick.
    """
    form = IncomingIntakeForm(request.POST or None, viewer=request.user)

    if request.method == "POST":
        # **This form, exactly once** (ENG-074, docs/adr/0112): the drawn
        # form's `intake` token is claimed by `register_incoming` before any
        # row or reference number is written. A refused save re-renders with
        # the same token, so the corrected save is protected like the first.
        posted_token = (request.POST.get("intake") or "").strip()
        # A form already saved is answered with its Teema before anything it
        # carries is checked: the first save released the files it held, so a
        # replay of a corrected save names none and would otherwise be refused
        # «Vali vähemalt üks fail.» right after the Teema was filed (V-02).
        spent = intake_staging.spent_token(owner=request.user, session_id=posted_token)
        if spent is not None:
            return _answer_repeated_create(request, spent)
        # What an earlier refusal is holding and this attempt still wants. A
        # key this session is not holding is simply not there.
        asked = [key for key in request.POST.getlist("pending") if key]
        held_keys = [item.key for item in pending_uploads.describe(request.session, asked)]
        chosen, refusals = read_incoming_files(request.FILES.getlist("uploads"))
        # A held file the form still shows but whose bytes are gone refuses
        # the save, naming it, rather than filing the Teema without it
        # (FUNA-01, as on `Uus teema`).
        lost_held = pending_uploads.unavailable(request.session, asked)
        if lost_held:
            gone = {key for key, _name in lost_held}
            held_keys = [key for key in held_keys if key not in gone]
            refusals.append(
                intake_staging.lost_files_message(
                    [name for _key, name in lost_held if name],
                    unnamed=sum(1 for _key, name in lost_held if not name),
                )
            )
        if form.is_valid() and not refusals:
            try:
                uploads = [*pending_uploads.resume(request.session, held_keys), *chosen]
                check_incoming_batch(uploads)
                data = form.cleaned_data
                result = register_incoming(
                    uploads=uploads,
                    title=data.get("title", ""),
                    actor=request.user,
                    owner=data.get("owner"),
                    source_organisations=list(data.get("source_organisations") or []),
                    sender_name=data.get("sender_name") or "",
                    # Exactly as the box was left. The unbound form shows today
                    # as a prefill the person can clear; a cleared box means
                    # the date is not known, and the server does not invent
                    # today in its place — the rule `Uus teema` keeps too (D-3,
                    # AUD-010).
                    received_date=data.get("received_date"),
                    response_deadline=data.get("response_deadline"),
                    # Decided here, never read from the form — the same rule
                    # `matter_create` follows one screen over. The control is
                    # gone from this page and the field is gone from
                    # `IncomingIntakeForm`, so a crafted `visibility=` reaches
                    # nothing (docs/adr/0096 §3).
                    visibility=Visibility.NORMAL,
                    brief_summary=data.get("brief_summary", ""),
                    handover_note=data.get("handover_note", ""),
                    # A person filing real work that has just arrived: the
                    # background sequence behind `Soovitatud järgmisena` is
                    # seeded, as on `Uus teema` (docs/adr/0133 §5, 0141).
                    seed_plan=True,
                    form_token=posted_token,
                )
            except IncomingFormAlreadySubmitted as replay:
                # The Teema the first submission filed, never a second one.
                return _answer_repeated_create(request, replay.session)
            except DomainError as error:
                refusals.append(str(error))
            else:
                # The save survived, so the hold is over.
                pending_uploads.release(request.session, held_keys)
                messages.success(
                    request,
                    f"Teema „{result.matter.title}” loodud · {result.documents} faili lisatud.",
                )
                return redirect("matters:matter_detail", pk=result.matter.pk)

        # Refused: the files that passed are held for the corrected save,
        # unless the volume is full — then the person is told (docs/adr/0177).
        hold_refusals: list[str] = []
        newly_held = pending_uploads.hold(request.session, chosen, refusals=hold_refusals)
        for refusal in [*refusals, *hold_refusals]:
            messages.error(request, refusal)
        held_keys = [*held_keys, *(item.key for item in newly_held)]
        return render(
            request,
            "matters/intake.html",
            {
                "form": form,
                "nav_active": "saabunud",
                "held_files": pending_uploads.describe(request.session, held_keys),
                "intake_token": intake_staging.kept_token(
                    owner=request.user, session_id=posted_token
                ).pk,
            },
            status=400,
        )

    # Every rendered form carries its own one-time token (ENG-074).
    return render(
        request,
        "matters/intake.html",
        {
            "form": form,
            "nav_active": "saabunud",
            "intake_token": intake_staging.open_session(owner=request.user).pk,
        },
    )
