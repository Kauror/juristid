"""Adding to a Teema: the overviews and news items, the suggested next steps,
and the compact «Lisa teemale» forms, down to closing the Teema from there.

Each act calls one use case and answers with the redrawn overview; a refusal
comes back beside the form it was sent from.

Out of `app/matters/views.py`, which was split by page. What the parts of the
Teema page share comes from `app/matters/matter_page_support.py` and what every
page shares from `app/matters/view_support.py`, never from `views.py`. The
routes in `urls.py` name this file; `views.py` does not carry these names any more.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import (
    HttpRequest,
    HttpResponse,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.views.decorators.http import require_http_methods

from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.matters import (
    step_launch,
    workspace,
)
from app.matters.action_forms import PlanRevisionForm
from app.matters.engagement_forms import CompactEngagementForm
from app.matters.form_fields import FOLLOW_UP_CLOSURE_FIELD
from app.matters.matter_edit_forms import CompactClosureForm
from app.matters.matter_page_support import (
    WEBSITE_OVERVIEW_READ_PARAM,
    WEBSITE_OVERVIEW_READ_QUERY,
    WEBSITE_OVERVIEW_READ_VALUE,
    _closure_needs_confirmation,
    _header_context,
    _overview_context,
    _planned_website_overview_rows,
    _posted_once_token,
    _record_external_position,
    _render_overview,
    _website_overview_link_form,
    _workspace_refusal,
    unsaved_content,
)
from app.matters.models import (
    WEBSITE_OVERVIEW_TITLE_MAX_LENGTH,
    Matter,
    MatterWebsiteOverview,
)
from app.matters.publication_kind import classify_publication_url, overview_fulfils_step
from app.matters.record_add_forms import (
    CompactEffectiveDateForm,
    CompactImportantDateForm,
    CompactMeetingForm,
    CompactOtherForm,
    CompactResponseDeadlineForm,
    CompactWebsiteOverviewForm,
    CompactWorkVictoryForm,
    StartPlanStepForm,
    WebsiteOverviewLinkForm,
)
from app.matters.response_deadlines import (
    request_response_deadline,
)
from app.matters.view_support import (
    get_visible_matter,
)
from app.matters.website_overview_services import WebsiteOverviewConflict
from app.workflow import plan as work_plan
from app.workflow.enums import PlanStepOperation
from app.workflow.follow_ups import FollowUpClosureUnconfirmed
from app.workflow.models import MatterPlanStep

# ---------------------------------------------------------------------------
# `Ülevaade / uudis`
# ---------------------------------------------------------------------------
#
# Four routes for four things that happen to one record: a plan is recorded, it
# is published, it is dropped, or an address already on the file turns out to be
# wrong. Three of them are new business content and take the closed-Matter lock
# in `app.matters.workspace`; the fourth is a correction and deliberately does
# not (docs/adr/0081 §5).


def _website_overview_for(
    request: HttpRequest, matter: Matter, overview_id: Any
) -> MatterWebsiteOverview:
    """The overview this request may act on, or a 404.

    Scoped through the child's own `visible_to` rather than fetched by id off
    the Matter, exactly as `_entry_for_correction` and `update_engagement_view`
    do it: the record carries its own `visibility_override`, and reading it any
    other way would bypass that. A restricted overview inside a Matter somebody
    may see is indistinguishable here from one that does not exist (AUTH-003).
    """
    return get_object_or_404(
        MatterWebsiteOverview.objects.visible_to(request.user).filter(matter=matter),
        pk=overview_id,
    )


def _website_overview_refusal(
    request: HttpRequest,
    matter: Matter,
    *,
    overview: MatterWebsiteOverview | None,
    form: Any = None,
    error: str = "",
    status: int = 400,
) -> HttpResponse:
    """Re-render the column with the strip's own refusal in the row it came from.

    Deliberately **not** `_workspace_refusal`. That helper answers a refusal by
    reopening a launcher panel, and these two operations have no launcher panel:
    `Avalda` and `Tühista` live on a planned row in the strip, which is rendered
    from the Matter's own records rather than from a chip somebody clicked. A
    refusal routed through the panel machinery would set `open_panel` to the
    empty string and the sentence would render nowhere at all.

    The bound form and the refused row's id travel together, so the strip
    reopens exactly the disclosure the words were typed into and puts them back
    in it — the same promise every other refused save on this page keeps.

    **There is no separate «the version that beat you» block here**, and there
    does not need to be. The strip is re-rendered from `_overview_context`, which
    has just re-read the records, so the row beside the refusal already *is* what
    the file now says — published by the other tab, or gone from the planned list
    entirely — and the sentence explains why this save did not land. Nothing was
    written. The stale token deliberately stays in the bound form: advancing it
    would be this view deciding that the next submit may overwrite what the other
    writer saved (`edit_entry_view`, QA-09).
    """
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    if overview is not None and form is not None:
        # A refused `Avalda`: the disclosure reopens on this row and the form
        # comes back bound, so what was typed is still in the boxes.
        context["website_overview_open"] = str(overview.pk)
        context["planned_website_overviews"] = _planned_website_overview_rows(
            matter, request.user, bound_for=overview.pk, form=form
        )
    # A refused `Tühista` has no form and therefore no panel to reopen — opening
    # `Avalda` to explain why a cancellation failed would answer a refusal by
    # offering a different operation. Its sentence goes under the list instead,
    # which is where the strip prints a refusal no row owns.
    drawn = {row.pk for row, _form in context["planned_website_overviews"]}
    if overview is None or overview.pk in drawn:
        context["website_overview_error"] = error
    else:
        # The row went while this page was open, and its sentence with it: said at
        # the top of the column, with what was typed beside it.
        context["website_overview_open"] = ""
        context["composer_error"] = error
        context["unsaved_content"] = unsaved_content(form)
    body = render_to_string("matters/partials/overview.html", context, request=request)
    return HttpResponse(body, status=status)


@login_required
@business_write_required
@require_http_methods(["POST"])
def preview_website_overview(request: HttpRequest, pk: Any) -> HttpResponse:
    """What `+ Ülevaade / uudis` would record for this address, before the save.

    The kind is `classify_publication_url`'s — the rule the save applies again
    on its own (`CompactWebsiteOverviewForm.clean`) — and the title is the
    koda.ee page's own, read by `fetch_publication_title`, which contacts no
    other host. Unknown addresses answer no kind and no title: the person says.
    Nothing is written; a refused or malformed address answers empty.

    ``url`` is echoed back so the page can drop an answer for an address that
    is no longer the one in the box (static/js/ux.js `bindPublicationPreview`).
    """
    from app.matters.publication_title import fetch_publication_title, fetchable_url
    from app.matters.website_overview_services import normalize_overview_news_url

    get_visible_matter(request, pk)
    raw = str(request.POST.get("url", "")).strip()
    try:
        url = normalize_overview_news_url(raw) if raw else ""
    except DomainError:
        url = ""
    attempted = bool(url and settings.PUBLICATION_TITLE_FETCH and fetchable_url(url))
    title = fetch_publication_title(url)[:WEBSITE_OVERVIEW_TITLE_MAX_LENGTH] if attempted else ""
    # `found`, `failed` (a koda.ee page that could not be read), or `""` where
    # nothing was asked — another site, or the fetch switched off.
    title_status = ("found" if title else "failed") if attempted else ""
    return JsonResponse(
        {
            "url": raw,
            "kind": classify_publication_url(url),
            "title": title,
            "title_status": title_status,
        }
    )


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_website_overview(request: HttpRequest, pk: Any) -> HttpResponse:
    """`+ Ülevaade / uudis` — a page that is already published.

    The panel's two boxes record a publication. The address is required and the
    day opens on today, so an empty save is a refusal naming the address rather
    than a plan filed by somebody who thought they had cancelled
    (docs/adr/0095 §5).

    **Plans are not gone.** `plan_website_overview` still writes one, every
    stored plan still reads on the file, and `Avalda` and `Tühista` still act on
    it. What this endpoint no longer does is create one from a blank form.

    A refusal comes back through `_workspace_refusal` with the form still bound,
    so an address somebody pasted is still in the box — losing it would cost
    them the one fact they opened the panel to record. The closed-Matter refusal
    is the service's, answered under the row lock, because a POST may arrive
    from a tab that was open before somebody else shut the file (R2-02).
    """
    matter = get_visible_matter(request, pk)
    key = "website_overview_form"
    # «Koosta kodulehe ülevaade» → `Alusta` opened this form (docs/adr/0168 §3):
    # a published Ülevaade finishes that step in the same transaction. A news
    # item is not the overview the step asked for and finishes nothing.
    launched_id = step_launch.posted_step_id(request, matter)
    form = CompactWebsiteOverviewForm(request.POST)
    if not form.is_valid():
        return _workspace_refusal(request, matter, key=key, form=form)
    publication = form.cleaned_data.get("publication")
    try:
        step_launch.launch(
            matter=matter,
            step_id=launched_id,
            operation=PlanStepOperation.WEBSITE_OVERVIEW,
            actor=request.user,
            save=lambda: workspace.add_matter_website_overview(
                matter=matter,
                author=request.user,
                url=publication[0] if publication else "",
                published_on=publication[1] if publication else None,
                title=form.cleaned_data.get("overview_title") or "",
                kind=form.cleaned_data.get("kind") or "",
            ),
            fulfils=overview_fulfils_step,
        )
    except DomainError as error:
        return _workspace_refusal(request, matter, key=key, form=form, error=str(error))
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["POST"])
def publish_website_overview_view(request: HttpRequest, pk: Any, overview_id: Any) -> HttpResponse:
    """`Avalda` — the page is up, and this is where it is.

    New business content, so a closed Matter refuses it under the lock rather
    than by not rendering the control. The address goes through
    `normalize_overview_news_url` on the form *and* in the service: the first is
    where a person sees the refusal beside what they typed, and the second is
    what a crafted POST meets.
    """
    matter = get_visible_matter(request, pk)
    overview = _website_overview_for(request, matter, overview_id)
    # The row's own form, so a refusal comes back with this row's ids rather
    # than Django's defaults: the strip draws every other planned row with its
    # own form, and a bare `WebsiteOverviewLinkForm` here put a second
    # `id_url` and `id_published_on` beside them, which sent the labels and
    # the date helper to the wrong row (ENG-093). The field names are the
    # same, so what is read from the POST is unchanged.
    form = _website_overview_link_form(overview, data=request.POST)
    if not form.is_valid():
        return _website_overview_refusal(request, matter, overview=overview, form=form)
    try:
        workspace.publish_planned_website_overview(
            matter=matter,
            author=request.user,
            overview=overview,
            url=form.cleaned_data["url"],
            published_on=form.cleaned_data["published_on"],
            expected_revision=form.cleaned_data.get("revision") or None,
            title=form.cleaned_data.get("title") or "",
        )
    except WebsiteOverviewConflict as conflict:
        return _website_overview_refusal(
            request,
            matter,
            overview=overview,
            form=form,
            error=str(conflict),
            status=409,
        )
    except DomainError as error:
        return _website_overview_refusal(
            request, matter, overview=overview, form=form, error=str(error)
        )
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["POST"])
def cancel_website_overview_view(request: HttpRequest, pk: Any, overview_id: Any) -> HttpResponse:
    """`Tühista` — the write-up is not going to happen after all.

    The row stays on the file as a cancelled plan and reads in the chronology.
    Nothing is deleted here, and a published overview is refused: a record
    claiming a page was never published would be the file disagreeing with the
    website (docs/adr/0081 §1).
    """
    matter = get_visible_matter(request, pk)
    overview = _website_overview_for(request, matter, overview_id)
    try:
        workspace.cancel_matter_website_overview(
            matter=matter,
            author=request.user,
            overview=overview,
            expected_revision=request.POST.get("revision") or None,
        )
    except WebsiteOverviewConflict as conflict:
        return _website_overview_refusal(
            request,
            matter,
            overview=overview,
            error=str(conflict),
            status=409,
        )
    except DomainError as error:
        return _website_overview_refusal(request, matter, overview=overview, error=str(error))
    return _render_overview(request, matter)


def _website_overview_link_row(
    request: HttpRequest,
    matter: Matter,
    overview: MatterWebsiteOverview,
    *,
    form: WebsiteOverviewLinkForm | None = None,
    error: str = "",
    conflict: MatterWebsiteOverview | None = None,
    status: int = 200,
) -> HttpResponse:
    """The published overview's link region, read-only or in correction mode.

    One renderer for both, because they swap the same element: `Paranda link`
    replaces the link with the form, and every answer replaces it again — with
    the corrected address, or with the form still open and what the person typed
    still in it. The chronology row around it, its dot, its date and its
    position are never in the response, so a correction cannot move the line
    (`_entry_row`, which this mirrors exactly).
    """
    return render(
        request,
        "matters/partials/website_overview_link.html",
        {
            "matter": matter,
            "overview": overview,
            "website_overview_link_form": form,
            "website_overview_link_error": error,
            "website_overview_link_conflict": conflict,
            "website_overview_read_query": WEBSITE_OVERVIEW_READ_QUERY,
            # The milestone's date cell rides along, out of band. Set here and
            # nowhere else: the chronology includes this same element on every
            # ordinary render, and emitting the cell there would print the day
            # twice inside the row that already shows it (docs/adr/0089 §10).
            "website_overview_oob": True,
        },
        status=status,
    )


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def correct_website_overview_view(request: HttpRequest, pk: Any, overview_id: Any) -> HttpResponse:
    """`Paranda link` — what the file says about an existing page was wrong.

    **Available on a closed Matter too, and that is the point.** Closure means
    no new business content: no new plan, no publication, no cancellation, each
    refused by its own route's row lock. It has never meant that an address
    recorded wrongly must stay wrong. Correcting one creates no record, moves
    nothing in the chronology, reopens nothing and leaves `is_open`, `closed_at`
    and `disposition` exactly as they were — `correct_website_overview_link`
    does not so much as read them (docs/adr/0075 §12, docs/adr/0081 §5).

    It also cannot become a way to publish a plan on a closed file: the service
    refuses anything whose status, read under the lock, is not already
    `Avaldatud`.

    Behind `business_write_required` and nothing narrower, for the reason
    `edit_entry_view` gives: a wrong address on the file is the department's
    problem and not its author's alone (docs/adr/0042).

    GET opens the form; POST saves it. One route, because they are one
    interaction and the second is only reachable from the first.
    """
    matter = get_visible_matter(request, pk)
    overview = _website_overview_for(request, matter, overview_id)

    if request.method == "GET":
        # `Tühista`. Leaving correction mode is a re-read rather than a
        # client-side hide: the boxes may be holding an address that was never
        # saved, and the only honest way out is to fetch what the record says.
        if request.GET.get(WEBSITE_OVERVIEW_READ_PARAM) == WEBSITE_OVERVIEW_READ_VALUE:
            return _website_overview_link_row(request, matter, overview)
        return _website_overview_link_row(
            request, matter, overview, form=_website_overview_link_form(overview)
        )

    form = _website_overview_link_form(overview, request.POST)
    if not form.is_valid():
        return _website_overview_link_row(request, matter, overview, form=form, status=400)

    try:
        workspace.correct_matter_website_overview(
            author=request.user,
            overview=overview,
            url=form.cleaned_data["url"],
            published_on=form.cleaned_data["published_on"],
            expected_revision=form.cleaned_data.get("revision") or None,
            # The box is on the correction form, so its answer — an emptied box
            # included — is the person's. A POST that does not carry it (a page
            # rendered before docs/adr/0127) asked nothing about the name, and
            # `None` leaves the stored one where it is.
            title=(form.cleaned_data.get("title") or "") if "title" in request.POST else None,
        )
    except WebsiteOverviewConflict as conflict:
        # 409, and nothing was written. The form stays open holding this
        # person's address, and the version that beat them arrives beside it to
        # read. The hidden token is **not** advanced: adopting the newer one
        # here would be this view deciding that the next submit may overwrite
        # what the other writer saved (`edit_entry_view`, QA-09).
        return _website_overview_link_row(
            request,
            matter,
            overview,
            form=form,
            error=str(conflict),
            conflict=conflict.current,
            status=409,
        )
    except DomainError as error:
        return _website_overview_link_row(
            request, matter, overview, form=form, error=str(error), status=400
        )

    overview.refresh_from_db()
    return _website_overview_link_row(request, matter, overview)


# ---------------------------------------------------------------------------
# `Soovitatud järgmisena` (docs/adr/0141)
# ---------------------------------------------------------------------------
#
# The two acts left on the background sequence, each through one use case in
# `app.workflow.plan`, each answering with the column. A refusal comes back
# through `_workspace_refusal` beside the suggestion, or above the column when
# the suggestion is gone. Neither writes a chronology row.


def _plan_step_of(matter: Matter, step_id: Any) -> MatterPlanStep:
    """A step of **this** Matter's sequence, or a 404 — never by id alone (AUTH-003)."""
    return get_object_or_404(MatterPlanStep, pk=step_id, matter=matter)


@login_required
@business_write_required
@require_http_methods(["POST"])
def start_plan_step(request: HttpRequest, pk: Any, step_id: Any) -> HttpResponse:
    """`Alusta` — the suggestion is the work now: the Matter's one `NextAction`.

    Through `activate_plan_step`, which writes the action with the canonical
    service, links it to the step and refuses while another action is open or
    once the step is no longer ahead. The step's own words unless the person
    changed them; a day only if they gave one.
    """
    matter = get_visible_matter(request, pk)
    step = _plan_step_of(matter, step_id)
    form = StartPlanStepForm(request.POST)
    if not form.is_valid():
        return _workspace_refusal(request, matter, key="start_plan_form", form=form)
    try:
        work_plan.activate_plan_step(
            matter=matter,
            step=step,
            actor=request.user,
            text=form.cleaned_data.get("text") or "",
            target_date=form.cleaned_data.get("target_date"),
        )
    except DomainError as error:
        return _workspace_refusal(
            request, matter, key="start_plan_form", form=form, error=str(error)
        )
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["POST"])
def dismiss_plan_step(request: HttpRequest, pk: Any, step_id: Any) -> HttpResponse:
    """`×` — `Eemalda soovitus`: this suggestion is not wanted on this Matter.

    The exact step the page showed, at the revision it was drawn from
    (`skip_plan_step`): a stale tab refuses instead of dismissing whatever is
    suggested now. Stored as `SKIPPED`, so it never comes back, and the next
    step still ahead is suggested in its place.
    """
    matter = get_visible_matter(request, pk)
    step = _plan_step_of(matter, step_id)
    form = PlanRevisionForm(request.POST)
    form.is_valid()
    try:
        work_plan.skip_plan_step(
            step=step, actor=request.user, expected_revision=form.expected_revision
        )
    except DomainError as error:
        return _workspace_refusal(
            request, matter, key="plan_revision_form", form=form, error=str(error)
        )
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_engagement_compact(request: HttpRequest, pk: Any) -> HttpResponse:
    """`+ Kaasamine` — one consultation, what it asked for, and what came back.

    **Both dates come off the form, and neither is invented here.** This view
    used to pass `timezone.localdate()` for `occurred_on` no matter what,
    because the panel had no date box — so a consultation from March, written
    down in September, was stored as a September consultation. What the person
    left in a box is what is stored: an emptied `Kaasamise kuupäev` stores
    nothing, and `Tagasisidet ootame kuni` — empty unless somebody fills it —
    opens a wait only when it carries a day (docs/adr/0086 §2, docs/adr/0120).
    """
    matter = get_visible_matter(request, pk)
    key = "add_engagement_form"
    # «Kaasa liikmeid / küsi tagasisidet» → `Alusta` opened this form: the step
    # it names is finished by the round, in the same transaction, and a second
    # press finds it finished and writes nothing (docs/adr/0168 §3).
    launched_id = step_launch.posted_step_id(request, matter)
    form = CompactEngagementForm(
        request.POST, request.FILES, opinion_deadline=matter.response_deadline
    )
    if not form.is_valid():
        return _workspace_refusal(request, matter, key=key, form=form)
    try:
        step_launch.launch(
            matter=matter,
            step_id=launched_id,
            operation=PlanStepOperation.ENGAGEMENT,
            actor=request.user,
            save=lambda: _add_engagement_from_form(
                request, matter, form, once_token=_posted_once_token(request)
            ),
        )
    except DomainError as error:
        return _workspace_refusal(request, matter, key=key, form=form, error=str(error))
    return _render_overview(request, matter)


def _add_engagement_from_form(
    request: HttpRequest, matter: Matter, form: Any, *, once_token: Any = None
) -> Any:
    """`workspace.add_matter_engagement` with what `Alusta kaasamist` asked."""
    return workspace.add_matter_engagement(
        matter=matter,
        author=request.user,
        audience=form.cleaned_data["audience"],
        smaily_url=form.cleaned_data.get("smaily_url") or "",
        alchemer_url=form.cleaned_data.get("alchemer_url") or "",
        # `Veebileht` and `Märkus`, into the record's own `url` and `note`
        # (docs/adr/0127 §2).
        url=form.cleaned_data.get("website_url") or "",
        note=form.cleaned_data.get("engagement_note") or "",
        occurred_on=form.cleaned_data.get("occurred_on_value"),
        occurred_on_precision=form.cleaned_data["occurred_on_precision"],
        # Optional, and `None` when the box was left empty: no wait is opened
        # and nothing is defaulted (docs/adr/0120).
        feedback_deadline=form.cleaned_data.get("feedback_deadline"),
        uploads=form.cleaned_data.get("attachments") or (),
        record_overview=True,
        # The drawn form's token: one form, one round (docs/adr/0167,
        # amendment of 2026-10-17).
        once_token=once_token,
    )


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_engagement_reply(request: HttpRequest, pk: Any) -> HttpResponse:
    """`+ Kaasamine · Lisa tagasiside` — every position recorded on a Teema.

    One `MatterExternalPosition` through `_record_external_position`: a member's
    feedback sent to Koda («Saadeti Kojale», RECEIVED) or a view published
    elsewhere («Avaldatud mujal», DISCOVERED), stated explicitly, with an
    optional `Seotud kaasamine` (`FeedbackForm`, docs/adr/0091 and 0167,
    amendments of 2026-10-15). It replaced `add_received_feedback` and
    `add_external_position`.

    **The save contract** (docs/adr/0167 §2, relied on by `Ootame tagasisidet →
    Tehtud`, which opens this form with the round named): POST `provenance`
    and at least one of `summary`, `url` or `attachments` (docs/adr/0084 §3);
    `organisation`/`organisation_name` — required for «Avaldatud mujal»,
    optional for «Saadeti Kojale» (docs/adr/0101) — and optionally
    `source_is_member`, `engagement` and `stated_on`. With
    a round, the provenance is RECEIVED, a repeat is refused, and the first
    answer to an open round finishes its wait in the same transaction; a round
    already finished keeps its closure and gains the answer. Without one, no
    wait is touched. Success re-renders the Teema view (200); a refusal is 400
    with the form still bound and writes nothing.
    """
    return _record_external_position(request, pk)


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_response_deadline(request: HttpRequest, pk: Any) -> HttpResponse:
    """`+ Lisa → Arvamuse tähtaeg` — Koda is asked for an opinion again.

    A new current deadline with a fresh request time, through
    `request_response_deadline`, which refuses — never overwrites — a request
    that is still current; moving or replacing that one is the header editor's.
    The header answers out of band, because it shows the deadline too.
    """
    matter = get_visible_matter(request, pk)
    key = "response_deadline_form"
    form = CompactResponseDeadlineForm(request.POST)
    if not form.is_valid():
        return _workspace_refusal(request, matter, key=key, form=form)
    try:
        request_response_deadline(
            matter=matter,
            deadline=form.cleaned_data["response_deadline_date"],
            actor=request.user,
            expected_revision=form.cleaned_data.get("revision") or None,
        )
    except DomainError as error:
        return _workspace_refusal(request, matter, key=key, form=form, error=str(error))
    matter.refresh_from_db()
    return _render_overview(request, matter, header_out_of_band=True)


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_important_date(request: HttpRequest, pk: Any) -> HttpResponse:
    """`+ Oluline tähtaeg` — a milestone somebody announced, and its letter."""
    matter = get_visible_matter(request, pk)
    form = CompactImportantDateForm(request.POST, request.FILES)
    if not form.is_valid():
        return _workspace_refusal(request, matter, key="important_date_form", form=form)
    try:
        workspace.add_matter_important_date(
            matter=matter,
            author=request.user,
            uploads=form.cleaned_data["attachments"],
            once_token=_posted_once_token(request),
            **form.cleaned_data["important_date_kwargs"],
        )
    except DomainError as error:
        return _workspace_refusal(
            request, matter, key="important_date_form", form=form, error=str(error)
        )
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_effective_date(request: HttpRequest, pk: Any) -> HttpResponse:
    """`+ Jõustumine` — what commences, the day it does, and the act itself."""
    matter = get_visible_matter(request, pk)
    form = CompactEffectiveDateForm(request.POST, request.FILES)
    if not form.is_valid():
        return _workspace_refusal(request, matter, key="effective_date_form", form=form)
    try:
        workspace.add_matter_effective_date(
            matter=matter,
            author=request.user,
            uploads=form.cleaned_data["attachments"],
            once_token=_posted_once_token(request),
            **form.cleaned_data["effective_date_kwargs"],
        )
    except DomainError as error:
        return _workspace_refusal(
            request, matter, key="effective_date_form", form=form, error=str(error)
        )
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_work_victory(request: HttpRequest, pk: Any) -> HttpResponse:
    """`+ Töövõit` — what changed, with the evidence that it did.

    Closes nothing and completes nothing. A win is its own canonical fact.
    """
    matter = get_visible_matter(request, pk)
    form = CompactWorkVictoryForm(request.POST, request.FILES)
    if not form.is_valid():
        return _workspace_refusal(request, matter, key="work_victory_form", form=form)
    try:
        workspace.add_matter_work_victory(
            matter=matter,
            author=request.user,
            uploads=form.cleaned_data["attachments"],
            once_token=_posted_once_token(request),
            **form.cleaned_data["work_victory_kwargs"],
        )
    except DomainError as error:
        return _workspace_refusal(
            request, matter, key="work_victory_form", form=form, error=str(error)
        )
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_other(request: HttpRequest, pk: Any) -> HttpResponse:
    """`+ Lisa · Muu` — supporting material that fits no structured kind.

    One `Entry(kind=OTHER)` dated by the day the person gives, with its optional
    link and files, saved together or not at all. Creates no task, changes no
    stage or plan, and is refused on a closed Teema like every other new record
    (docs/adr/0097, amendment of 2026-10-15).
    """
    matter = get_visible_matter(request, pk)
    form = CompactOtherForm(request.POST, request.FILES)
    if not form.is_valid():
        return _workspace_refusal(request, matter, key="other_form", form=form)
    try:
        workspace.add_matter_other(
            matter=matter,
            author=request.user,
            description=form.cleaned_data["description"],
            occurred_on=form.cleaned_data["occurred_on"],
            url=form.cleaned_data["url"],
            uploads=form.cleaned_data["attachments"],
            once_token=_posted_once_token(request),
        )
    except DomainError as error:
        return _workspace_refusal(request, matter, key="other_form", form=form, error=str(error))
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_meeting(request: HttpRequest, pk: Any) -> HttpResponse:
    """`+ Koja arvamus / kohtumine · Kohtumine / arutelu` — a meeting held.

    One `Entry(kind=MEETING)` dated by the day the person gives, with its
    optional files, saved together or not at all. Creates no task, changes no
    stage, plan or deadline, opens no wait, and is refused on a closed Teema
    like every other new record (docs/adr/0097, amendment of 2026-10-17).
    """
    matter = get_visible_matter(request, pk)
    form = CompactMeetingForm(request.POST, request.FILES)
    if not form.is_valid():
        return _workspace_refusal(request, matter, key="meeting_form", form=form)
    try:
        workspace.add_matter_meeting(
            matter=matter,
            author=request.user,
            summary=form.cleaned_data["summary"],
            occurred_on=form.cleaned_data["occurred_on"],
            uploads=form.cleaned_data["attachments"],
            once_token=_posted_once_token(request),
        )
    except DomainError as error:
        return _workspace_refusal(request, matter, key="meeting_form", form=form, error=str(error))
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["POST"])
def close_from_workspace(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Lõpeta teema` — Koda is finished with this file (docs/adr/0131, amendment of 2026-10-25).

    `Põhjus`, an optional `Selgitus`, and `close_matter` behind them. The
    Matter is read through `visible_to` (404 otherwise) by somebody who may
    write business content (404 otherwise); `close_matter` locks it and refuses
    one closed in the meantime — a second tab, a double press — with «Teema on
    juba suletud.», answered with the column as it now stands.

    **Live work is never ended unseen.** A file with a current step, planned
    steps or checks, a planned overview or an open feedback wait is refused the
    first time with the sentence naming what would end and the box that
    confirms exactly that work (docs/adr/0152); the person ticks it and presses
    again, or leaves the file open.

    The header rides along out of band, as it does on every save that closes a
    Matter: its state badge is the one fact the column swap cannot reach
    (docs/adr/0074 §10).

    **`Lisa failid`** — optional, any number — are stored with the closure and
    tied to it by its operation, or not at all (docs/adr/0131, closure files
    amendment). A refused closure, the live-work confirmation included, stores
    no byte; the browser cannot carry the chosen files through that round
    trip, so the panel comes back naming them to be chosen again
    (`static/js/app.js` `showFilesAgain`), as every panel with files does.
    """
    matter = get_visible_matter(request, pk)
    form = CompactClosureForm(request.POST, request.FILES)
    if not form.is_valid():
        return _workspace_refusal(request, matter, key="closure_form", form=form)
    try:
        workspace.close_matter_from_workspace(
            matter=matter,
            author=request.user,
            disposition=form.cleaned_data["disposition"],
            explanation=form.cleaned_data["explanation"],
            follow_ups_confirmed=form.cleaned_data.get(FOLLOW_UP_CLOSURE_FIELD, False),
            uploads=form.cleaned_data["attachments"],
            once_token=_posted_once_token(request),
        )
    except FollowUpClosureUnconfirmed as refusal:
        return _closure_needs_confirmation(
            request, matter, key="closure_form", form=form, refusal=refusal
        )
    except DomainError as error:
        return _workspace_refusal(request, matter, key="closure_form", form=form, error=str(error))
    matter.refresh_from_db()
    return _render_overview(request, matter, header_out_of_band=True)
