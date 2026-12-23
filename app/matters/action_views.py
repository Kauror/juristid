"""What the Teema's current work asks for: naming the next step, the planned
actions and follow-ups beside it, moving, completing and reviewing them, and
«✓ Tehtud» on the current action.

Each act calls one use case and answers with the redrawn overview; a refusal
comes back beside the row or panel it was pressed on.

Out of `app/matters/views.py`, which was split by page. What the parts of
the Teema page share comes from `app/matters/matter_page_support.py` and what
every page shares from `app/matters/view_support.py`, never from `views.py`. The
routes in `urls.py` name this file; `views.py` does not carry these names any more.
"""

from __future__ import annotations

from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import (
    HttpRequest,
    HttpResponse,
)
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.matters import (
    selectors,
    workspace,
)
from app.matters.action_forms import (
    CompleteCurrentActionForm,
    CompletePlannedActionForm,
    FollowUpCheckForm,
    FollowUpDateForm,
    FollowUpRestartForm,
    NextActionForm,
    PlannedActionForm,
    PlanRevisionForm,
    ReviewActionForm,
)
from app.matters.matter_page_support import (
    STALE_REVISION_REFUSAL,
    _closure_needs_confirmation,
    _drawn_from_an_older_revision,
    _header_context,
    _hold_the_drawn_revision,
    _overview_context,
    _render_overview,
    _workspace_refusal,
)
from app.matters.models import (
    Matter,
)
from app.matters.stage_episodes import (
    offered_next_stages,
)
from app.matters.view_support import (
    get_visible_matter,
)
from app.workflow.enums import DatePrecision
from app.workflow.follow_ups import FOLLOW_UP_CHANGED, FollowUpClosureUnconfirmed
from app.workflow.models import NextAction
from app.workflow.services import acknowledge_review


@login_required
@business_write_required
@require_http_methods(["POST"])
def set_action(request: HttpRequest, pk: Any) -> HttpResponse:
    matter = get_visible_matter(request, pk)
    form = NextActionForm(
        request.POST,
        periods=True,
        current=selectors.current_action_of(matter, request.user),
    )
    # A stale `Muuda` first, before its fields are judged (UI-10).
    if _drawn_from_an_older_revision(request, matter, request.POST.get("action_id")):
        return _workspace_refusal(
            request,
            matter,
            key="action_form",
            form=form,
            error=STALE_REVISION_REFUSAL,
            redraw=True,
        )

    # Both refusals through `_workspace_refusal`, which is where every other
    # workspace save's already went. This view hand-rolled its own render, and
    # the difference stopped being cosmetic when `+ Järgmine tegevus` left the
    # launcher (docs/adr/0097 §8.2): a refusal could name a panel the page did
    # not render. `#lisa-jargmine` is drawn on every open Matter again since
    # docs/adr/0126 §1 — `Muuda` beside a step, `+ Määra järgmine tegevus`
    # without one — and the shared helper still falls back to the
    # workspace-level slot for a Matter closed meanwhile, bringing its header.
    #
    # **This is the direct route and the `Muuda` route at once.** `Muuda`
    # names its step and keeps that step's kind and date meaning; the direct
    # route names none and writes new work (`DO` / `DEADLINE`). Either way the
    # step is written by the one canonical `set_next_action_for_new_work` that
    # `+ Märge`'s ticked day ahead and `Uus teema` call too — there is no second
    # way to write a step (docs/adr/0124 §2, docs/adr/0126 §1).
    if not form.is_valid():
        return _workspace_refusal(request, matter, key="action_form", form=form)

    # **`Muuda` names the step it was drawn beside** (docs/adr/0133 §4). With an
    # `action_id`, the save is an edit of that step: it is re-read under the
    # Matter's lock, a stale one refuses, and the replacement keeps the step's
    # restriction (docs/adr/0139). The id is fetched through `visible_to` first,
    # so a foreign or hidden one is a 404.
    #
    # **Without one it is new work, decided under the lock** (AUD-004,
    # AUD-040): the current step if none is open by then, a planned one if a
    # step has appeared and this one has a day, a refusal if it has none — never
    # a supersession of a step this page did not draw. Always `DO` /
    # `DEADLINE`: the kind of a step somebody else wrote is not this one's.
    named = form.cleaned_data.get("action_id")
    try:
        if named is not None:
            action = get_object_or_404(
                NextAction.objects.visible_to(request.user), pk=named, matter=matter
            )
            with transaction.atomic():
                _hold_the_drawn_revision(matter, action.pk, request.POST.get("revision", ""))
                workspace.change_current_action(
                    matter=matter,
                    actor=request.user,
                    action_id=action.pk,
                    **form.as_service_kwargs(),
                )
        else:
            step = form.as_service_kwargs()
            workspace.add_unnamed_step(
                matter=matter,
                actor=request.user,
                text=step["text"],
                target_date=step["target_date"],
                date_precision=step["date_precision"],
                responsible=step["responsible"],
            )
    except DomainError as error:
        return _workspace_refusal(
            request,
            matter,
            key="action_form",
            form=form,
            error=str(error),
            redraw=str(error) == STALE_REVISION_REFUSAL,
        )

    return _render_overview(request, matter)


# ---------------------------------------------------------------------------
# Planned actions (docs/adr/0143)
# ---------------------------------------------------------------------------


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_planned_action_view(request: HttpRequest, pk: Any) -> HttpResponse:
    """`+ Määra järgmine tegevus` beside a current action — a dated future one.

    Never replaces the current action. On a Matter with no current action at
    all the same save becomes the current one, as `+ Määra järgmine tegevus`
    always made it (a stale tab drawn while one was current). Which of the two
    is decided under the Matter's lock (`workspace.add_unnamed_step`, AUD-004).
    """
    matter = get_visible_matter(request, pk)
    form = PlannedActionForm(request.POST)
    if not form.is_valid():
        return _workspace_refusal(request, matter, key="planned_action_form", form=form)
    try:
        workspace.add_unnamed_step(
            matter=matter,
            actor=request.user,
            text=form.cleaned_data["text"],
            target_date=form.cleaned_data["target_date"],
        )
    except DomainError as error:
        return _workspace_refusal(
            request, matter, key="planned_action_form", form=form, error=str(error)
        )
    return _render_overview(request, matter)


#: The two follow-up row forms, each drawn once per check: a refusal reopens
#: that check's own panel with what was typed (docs/adr/0146 §7).
FOLLOW_UP_ROW_FORMS = {"follow_up_check_form": "check", "follow_up_date_form": "date"}


def _follow_up_refusal(
    request: HttpRequest, matter: Matter, *, key: str, form: Any, action_id: Any, error: str = ""
) -> HttpResponse:
    """Re-render the column with the refused follow-up form back in its own row.

    The row is found on the fresh column — current or planned. A check that is
    no longer there (finished in another tab) has no row to reopen, so the
    sentence goes to the column's own slot above the fresh state, as every
    stale refusal on this page does (`_workspace_refusal`).
    """
    matter.refresh_from_db(fields=["is_open"])
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    rows = [context.get("current_action"), *(context.get("planned_actions") or [])]
    row = next(
        (
            action
            for action in rows
            if action is not None
            and action.follow_up_id is not None
            and str(action.pk) == str(action_id)
        ),
        None,
    )
    if row is not None and matter.is_open:
        if error:
            form.add_error(None, error)
        kind = FOLLOW_UP_ROW_FORMS[key]
        setattr(row, f"{kind}_form", form)
        setattr(row, f"open_{kind}", True)
    else:
        context["composer_error"] = error or next(
            (str(message) for messages in form.errors.values() for message in messages),
            FOLLOW_UP_CHANGED,
        )
    body = render_to_string("matters/partials/overview.html", context, request=request)
    return HttpResponse(body, status=400)


def _visible_check(request: HttpRequest, matter: Matter, action_id: Any) -> NextAction:
    """A follow-up check of this Matter that this reader may see, or a 404 (AUTH-003)."""
    return get_object_or_404(
        NextAction.objects.visible_to(request.user),
        pk=action_id,
        matter=matter,
        follow_up__isnull=False,
    )


@login_required
@business_write_required
@require_http_methods(["POST"])
def check_follow_up_view(request: HttpRequest, pk: Any, action_id: Any) -> HttpResponse:
    """`✓ Tehtud` on an `Arvamuse järelkontroll` — what the check found (docs/adr/0146 §5).

    Fetched through `visible_to` first, so a check this reader may not see
    answers 404; whether it is still planned or current is the use case's
    question under the lock.
    """
    matter = get_visible_matter(request, pk)
    check = _visible_check(request, matter, action_id)
    form = FollowUpCheckForm(request.POST, request.FILES, action_id=check.pk)
    key = "follow_up_check_form"
    if not form.is_valid():
        return _follow_up_refusal(request, matter, key=key, form=form, action_id=check.pk)
    try:
        workspace.check_opinion_follow_up(
            matter=matter,
            author=request.user,
            action_id=check.pk,
            outcome=form.cleaned_data["outcome"],
            body=form.cleaned_data["body"],
            next_check_on=form.cleaned_data.get("next_check_on"),
            uploads=form.cleaned_data["attachments"],
        )
    except DomainError as error:
        return _follow_up_refusal(
            request, matter, key=key, form=form, action_id=check.pk, error=str(error)
        )
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["POST"])
def reschedule_follow_up_view(request: HttpRequest, pk: Any, action_id: Any) -> HttpResponse:
    """`Muuda` on an `Arvamuse järelkontroll`: the same check, another day (docs/adr/0146 §6)."""
    from app.workflow.follow_ups import reschedule_check

    matter = get_visible_matter(request, pk)
    check = _visible_check(request, matter, action_id)
    form = FollowUpDateForm(request.POST, action_id=check.pk)
    key = "follow_up_date_form"
    if not form.is_valid():
        return _follow_up_refusal(request, matter, key=key, form=form, action_id=check.pk)
    try:
        reschedule_check(
            matter=matter,
            action_id=check.pk,
            target_date=form.cleaned_data["target_date"],
            actor=request.user,
        )
    except DomainError as error:
        return _follow_up_refusal(
            request, matter, key=key, form=form, action_id=check.pk, error=str(error)
        )
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["POST"])
def restart_follow_up_view(request: HttpRequest, pk: Any, follow_up_id: Any) -> HttpResponse:
    """«Planeeri järelkontroll» on a reopened Teema (owner decision D9, docs/adr/0146 §8).

    A check the closure cancelled is planned again on the day the person chose,
    through `restart_follow_up`; the cancelled one stays in the history. The
    follow-up is reached through an opinion this reader may see, or it is a 404
    (AUTH-003). A refusal comes back beside the offer it was made from, or —
    when that offer is gone — above the column.
    """
    from app.submissions.models import Submission
    from app.workflow.follow_ups import restart_follow_up
    from app.workflow.models import OpinionFollowUp

    matter = get_visible_matter(request, pk)
    follow_up = get_object_or_404(
        OpinionFollowUp,
        pk=follow_up_id,
        submission__in=Submission.objects.visible_to(request.user).filter(matter=matter),
    )
    form = FollowUpRestartForm(request.POST, follow_up_id=follow_up.pk)
    error = ""
    if form.is_valid():
        try:
            restart_follow_up(
                matter=matter,
                follow_up_id=follow_up.pk,
                target_date=form.cleaned_data["target_date"],
                actor=request.user,
            )
        except DomainError as refusal:
            error = str(refusal)
        else:
            return _render_overview(request, matter)
    matter.refresh_from_db(fields=["is_open"])
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    offer = next(
        (
            row
            for row in context.get("follow_up_restarts") or []
            if str(row.follow_up_id) == str(follow_up.pk)
        ),
        None,
    )
    if offer is not None:
        if error:
            form.add_error(None, error)
        offer.form = form
    else:
        context["composer_error"] = error or next(
            (str(message) for messages in form.errors.values() for message in messages),
            FOLLOW_UP_CHANGED,
        )
    body = render_to_string("matters/partials/overview.html", context, request=request)
    return HttpResponse(body, status=400)


def _visible_planned(request: HttpRequest, matter: Matter, action_id: Any) -> NextAction:
    """A planned action of this Matter that this reader may see, or a 404 (AUTH-003)."""
    return get_object_or_404(
        NextAction.objects.visible_to(request.user), pk=action_id, matter=matter
    )


@login_required
@business_write_required
@require_http_methods(["POST"])
def change_planned_action_view(request: HttpRequest, pk: Any, action_id: Any) -> HttpResponse:
    """`Muuda` on a planned row — that exact action; the current one is untouched."""
    from app.workflow.services import change_planned_action

    matter = get_visible_matter(request, pk)
    action = _visible_planned(request, matter, action_id)
    form = PlannedActionForm(request.POST, auto_id=f"id_planeeritud_{action.pk}_%s")
    form.planned_action_id = action.pk  # type: ignore[attr-defined]
    if not form.is_valid():
        return _workspace_refusal(request, matter, key="planned_edit_form", form=form)
    try:
        change_planned_action(
            matter=matter,
            action_id=action.pk,
            actor=request.user,
            text=form.cleaned_data["text"],
            target_date=form.cleaned_data["target_date"],
        )
    except DomainError as error:
        return _workspace_refusal(
            request, matter, key="planned_edit_form", form=form, error=str(error)
        )
    return _render_overview(request, matter)


#: Where «Nihuta kuupäeva» may send the person back to: the desk it was pressed
#: on, by route name, never an arbitrary address the form carried.
SHIFT_RETURN_ROUTES = ("matters:my_work", "matters:person_work")


def _shift_return_url(request: HttpRequest) -> str:
    """The Minu asjad page the form was drawn on, with its own query — or Minu asjad.

    The form posts the page's path and query (`tagasi`) so a saved shift lands
    back on the same timeline horizon and calendar period. Only a path that
    resolves to one of `SHIFT_RETURN_ROUTES` on this host is followed; anything
    else — another host, another page, garbage — returns to plain Minu asjad.
    """
    from urllib.parse import urlsplit

    from django.urls import Resolver404, resolve

    fallback = reverse("matters:my_work")
    raw = request.POST.get("tagasi", "")
    parts = urlsplit(raw)
    if parts.scheme or parts.netloc or not parts.path.startswith("/"):
        return fallback
    try:
        match = resolve(parts.path)
    except Resolver404:
        return fallback
    if f"{match.namespace}:{match.url_name}" not in SHIFT_RETURN_ROUTES:
        return fallback
    return f"{parts.path}?{parts.query}" if parts.query else parts.path


@login_required
@business_write_required
@require_http_methods(["POST"])
def shift_action_date_view(request: HttpRequest, pk: Any, action_id: Any) -> HttpResponse:
    """«Nihuta kuupäeva» — move one current or planned task's day (app/matters/date_shift.py).

    The action is resolved through the reader's `visible_to` on this Matter
    first, so an identifier of a hidden row or of another Matter answers 404;
    eligibility, staleness and the canonical edit are the use case's, under the
    Matter's lock. Post/redirect/get back to the desk it was pressed on, with
    the outcome as a message — success only once the save has committed.
    """
    from datetime import date as date_type

    from app.matters.date_shift import shift_action_date

    matter = get_visible_matter(request, pk)
    action = get_object_or_404(
        NextAction.objects.visible_to(request.user), pk=action_id, matter=matter
    )
    back = _shift_return_url(request)
    shift = request.POST.get("nihe", "")

    def day(name: str) -> date_type | None:
        try:
            return date_type.fromisoformat(request.POST.get(name, ""))
        except ValueError:
            return None

    source = day("kuupaev")
    if source is None:
        messages.error(request, "Kuupäeva ei muudetud: vorm oli puudulik. Laadi leht uuesti.")
        return redirect(back)
    try:
        result = shift_action_date(
            matter=matter,
            action_id=action.pk,
            actor=request.user,
            shift=shift,
            source_date=source,
            proposed_date=day(f"uus_{shift}"),
        )
    except DomainError as error:
        messages.error(request, str(error))
        return redirect(back)
    messages.success(request, result.message)
    return redirect(back)


@login_required
@business_write_required
@require_http_methods(["POST"])
def complete_planned_action_view(request: HttpRequest, pk: Any, action_id: Any) -> HttpResponse:
    """`✓ Tehtud` on a planned row — what happened; that exact action is done.

    The current action, its date and every other planned row are untouched, and
    nothing is promoted (docs/adr/0144 §1). The row is fetched through
    `visible_to` first, so an identifier this reader may not see answers 404;
    whether it is still planned is the use case's question under the lock.
    """
    matter = get_visible_matter(request, pk)
    action = _visible_planned(request, matter, action_id)
    form = CompletePlannedActionForm(request.POST, request.FILES, action_id=action.pk)
    form.planned_action_id = action.pk  # type: ignore[attr-defined]
    if not form.is_valid():
        return _workspace_refusal(request, matter, key="planned_done_form", form=form)
    try:
        workspace.complete_planned_action(
            matter=matter,
            author=request.user,
            action_id=action.pk,
            body=form.cleaned_data["body"],
            uploads=form.cleaned_data["attachments"],
        )
    except DomainError as error:
        return _workspace_refusal(
            request, matter, key="planned_done_form", form=form, error=str(error)
        )
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["POST"])
def cancel_planned_action_view(request: HttpRequest, pk: Any, action_id: Any) -> HttpResponse:
    """`×` — `Kustuta planeeritud tegevus`: off the plan, cancelled and kept in the history."""
    from app.workflow.services import cancel_planned_action

    matter = get_visible_matter(request, pk)
    action = _visible_planned(request, matter, action_id)
    form = PlanRevisionForm(request.POST)
    form.is_valid()
    try:
        cancel_planned_action(matter=matter, action_id=action.pk, actor=request.user)
    except DomainError as error:
        return _workspace_refusal(
            request, matter, key="planned_edit_form", form=form, error=str(error)
        )
    return _render_overview(request, matter)


def _review_lands_once(action: NextAction, form: Any) -> bool:
    """Whether a valid `Vaatasin üle` asks for exactly the day the step has now."""
    current = NextAction.objects.filter(pk=action.pk).first()
    wanted = (form.cleaned_data.get("next_review_date"), DatePrecision.EXACT)
    return current is not None and (current.target_date, current.date_precision) == wanted


@login_required
@business_write_required
@require_http_methods(["POST"])
def review_action(request: HttpRequest, pk: Any, action_id: Any) -> HttpResponse:
    """`Vaatasin üle` — a WAIT or MONITOR was checked, and when to check again.

    Reviewing is not completing: the Matter is still waiting on the same thing,
    so the action keeps its identity and only its review date moves.

    **Posted from `PRAEGUNE TEGEVUS`**, where the control sits beside the step
    it reviews, and where Minu asjad's `Vaatasin üle…` lands. From 2026-09-11
    until ENG-021 no template posted here at all: the row controls went with
    ADR 0074 §20 and the work row's link was left pointing at a zone that
    offered only `Muuda` and completion.

    The box is the Estonian date control like every other one, so `7.9.2026`
    reaches here as a date and ISO still parses. Empty means "no next review
    date" and is an ordinary answer. A value that is not a day is refused on the
    box with nothing written: read as empty, `31.02.2026` used to *clear* the
    date somebody was trying to set (ENG-046). Both refusals — the box's and the
    service's — come back through `_workspace_refusal`, into the panel that was
    pressed, or into the workspace slot when a replacement means that panel is
    no longer drawn.
    """
    matter = get_visible_matter(request, pk)
    action = get_object_or_404(
        NextAction.objects.visible_to(request.user), pk=action_id, matter=matter
    )
    form = ReviewActionForm(request.POST)
    # A stale panel is refused before its date is judged (UI-10) — except the
    # second press of the same review, which asks for the day the step already
    # has: one review landing once (ENG-021).
    if _drawn_from_an_older_revision(request, matter, action.pk) and not (
        form.is_valid() and _review_lands_once(action, form)
    ):
        return _workspace_refusal(
            request,
            matter,
            key="review_form",
            form=form,
            error=STALE_REVISION_REFUSAL,
            redraw=True,
        )
    if not form.is_valid():
        return _workspace_refusal(request, matter, key="review_form", form=form)

    try:
        with transaction.atomic():
            try:
                _hold_the_drawn_revision(matter, action.pk, request.POST.get("revision", ""))
            except DomainError as refusal:
                # **A second press of the same review is still one review**
                # (ENG-021): the first moved the revision on, so the second
                # arrives stale — and asks for exactly the day the step now
                # has. That is the review landing once, not an obsolete form,
                # and `acknowledge_review` answers it by writing nothing.
                # Anything else drawn from an older revision is refused.
                if str(refusal) != STALE_REVISION_REFUSAL or not _review_lands_once(action, form):
                    raise
            acknowledge_review(
                action=action,
                actor=request.user,
                next_review_date=form.cleaned_data.get("next_review_date"),
            )
    except DomainError as error:
        return _workspace_refusal(
            request,
            matter,
            key="review_form",
            form=form,
            error=str(error),
            redraw=str(error) == STALE_REVISION_REFUSAL,
        )

    return _render_overview(request, matter)


# ---------------------------------------------------------------------------
# The Teema workspace: PRAEGUNE TEGEVUS and LISA TEEMALE
# ---------------------------------------------------------------------------
#
# Eight endpoints where there was one. Each takes one form, calls one use case
# and re-renders the column; a refused save comes back with its own panel open,
# its own errors, and every other panel shut and untouched. That last part is
# the point of splitting them: a single global save meant an invalid `Töövõit`
# could refuse a note somebody had also typed, and a valid one could write a
# closure they had merely opened (docs/adr/0075 §2).


@login_required
@business_write_required
@require_http_methods(["POST"])
def complete_current_action(request: HttpRequest, pk: Any) -> HttpResponse:
    """`PRAEGUNE TEGEVUS` → `Salvesta`. The result is written and the step is done.

    **One operation.** There is no `Märgi tehtuks` on this page any more and no
    second confirmation: describing what was done about the current task *is*
    completing it, which is what a lawyer means by finishing something and what
    the two-save version could never guarantee (docs/adr/0075 §3).

    The action is fetched through `visible_to` before anything else, so an
    identifier naming a step this reader may not see answers 404 rather than
    confirming that it exists — the same rule `complete_action` follows
    (AUTH-003). Whether it is still *the current one* is a different question,
    asked inside the service under a row lock (docs/adr/0075 §4).
    """
    matter = get_visible_matter(request, pk)
    form = CompleteCurrentActionForm(
        request.POST, request.FILES, next_stages=offered_next_stages(matter)
    )
    # A stale panel first, before its words are judged (UI-10).
    if _drawn_from_an_older_revision(request, matter, request.POST.get("action_id")):
        return _workspace_refusal(
            request,
            matter,
            key="current_action_form",
            form=form,
            error=STALE_REVISION_REFUSAL,
            redraw=True,
        )
    if not form.is_valid():
        return _workspace_refusal(request, matter, key="current_action_form", form=form)

    action = get_object_or_404(
        NextAction.objects.visible_to(request.user),
        pk=form.cleaned_data["action_id"],
        matter=matter,
    )
    try:
        # The drawn revision first, under the locks the completion takes next
        # and before it stores a byte of any file (UI-10).
        with transaction.atomic():
            _hold_the_drawn_revision(matter, action.pk, request.POST.get("revision", ""))
            result = workspace.complete_current_action(
                matter=matter,
                author=request.user,
                action_id=action.pk,
                body=form.cleaned_data["body"],
                uploads=form.cleaned_data["attachments"],
                # `Järgmine tegevus` and `Uus hetkeseis` (docs/adr/0140): a
                # sentence of the person's own or nothing, and a stage or
                # `Jätan muutmata`.
                next_text=form.cleaned_data.get("next_text") or "",
                next_date=form.cleaned_data.get("next_date"),
                stage=form.cleaned_data.get("stage"),
                # `Sulge teema ja lõpeta ka järelkontroll`, when the person
                # ticked it after the warning (docs/adr/0146 §8).
                follow_ups_confirmed=form.cleaned_data.get("confirm_follow_up_closure", False),
            )
    except FollowUpClosureUnconfirmed as refusal:
        return _closure_needs_confirmation(
            request, matter, key="current_action_form", form=form, refusal=refusal
        )
    except DomainError as error:
        return _workspace_refusal(
            request,
            matter,
            key="current_action_form",
            form=form,
            error=str(error),
            redraw=str(error) == STALE_REVISION_REFUSAL,
        )
    if result.closed:
        # «Jõustunud» or «Rohkem ei tegele» ended the Matter (docs/adr/0131 §10):
        # the header's state badge moves, as it does from `+ Lisa`.
        matter.refresh_from_db()
        return _render_overview(request, matter, header_out_of_band=True)
    return _render_overview(request, matter)
