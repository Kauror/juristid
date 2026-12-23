"""The consultation rounds of a Teema: correcting one, adding its evidence, and
opening and finishing the wait for feedback.

A round answers with its own row; when finishing it closes a planned task, the
whole overview is redrawn.

Out of `app/matters/views.py`, which was split by page. What the parts of the
Teema page share comes from `app/matters/matter_page_support.py` and what every
page shares from `app/matters/view_support.py`, never from `views.py`. The
routes in `urls.py` name this file; `views.py` does not carry these names any more.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth.decorators import login_required
from django.http import (
    HttpRequest,
    HttpResponse,
)
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.matters import (
    selectors,
    workspace,
)
from app.matters.engagement_forms import (
    EngagementEvidenceForm,
    EngagementFeedbackForm,
    EngagementForm,
    EngagementWaitForm,
)
from app.matters.engagement_services import (
    EngagementEditConflict,
    correct_engagement,
    engagement_revision_token,
    open_engagement_feedback_wait,
)
from app.matters.matter_page_support import (
    ENGAGEMENT_READ_PARAM,
    ENGAGEMENT_READ_QUERY,
    ENGAGEMENT_READ_VALUE,
    _engagement_feedback_form,
    _evidence_refusal,
    _named_action_id,
    _render_overview,
    _row_saved,
    _with_current_work_rows,
    attach_feedback_form,
    attach_wait_form,
    feedback_deadline_choices,
)
from app.matters.models import (
    Matter,
    MatterEngagement,
)
from app.matters.timeline import (
    attach_round_positions,
    engagement_milestone,
)
from app.matters.view_support import (
    get_visible_matter,
)

# ---------------------------------------------------------------------------
# HTMX actions
# ---------------------------------------------------------------------------


def _named_engagement_context(form: EngagementForm, posted: Any) -> dict[str, str]:
    """`url` and `note` for `correct_engagement`, each only if the POST carried its box."""
    return {name: form.cleaned_data.get(name) or "" for name in ("url", "note") if name in posted}


def _engagement_edit_form(engagement: MatterEngagement, data: Any = None) -> EngagementForm:
    """One engagement's correction form, with ids nothing else can share.

    Field *names* stay what the POST handler and its tests read; the ids, and
    the `<label for>` that follows them, are per record — a reader may open two
    chronology rows at once, and two elements sharing an id is enough to make a
    label reach the wrong box (`_entry_edit_form` names the same defect).

    **Filled from the record, every field of it.** An editor that opened empty,
    or with today in the date box, would be asking somebody to retype what is
    already on the screen and inviting them to save a change they did not mean.
    A bound form ignores `initial`, so a refused save still comes back carrying
    what was typed.
    """
    auto_id = f"id_kaasamine_{engagement.pk}_%s"
    # `record=` on both branches, and on the bound one it is load-bearing: it is
    # what tells `EngagementForm.clean` that this row is dated to a period, and
    # therefore that an empty day box means «leave it alone» rather than «clear
    # it». A bound form built without it would quietly destroy the period on
    # every refused-and-resubmitted save (docs/adr/0086 §1).
    if data is not None:
        return EngagementForm(data, auto_id=auto_id, record=engagement)
    return EngagementForm(
        initial={
            "title": engagement.title,
            "url": engagement.url,
            "note": engagement.note,
            "smaily_url": engagement.smaily_url,
            "alchemer_url": engagement.alchemer_url,
            # `Kaasamise kuupäev`, and **only** when it is a day. A record dated
            # to a month, a quarter or a year opens with this box empty and its
            # period stated in words beside it: the stored anchor is a place in
            # a sort and not a day anybody named, so handing back `01.10.2025`
            # would invite somebody to re-save an invented day
            # (docs/adr/0079 §2, docs/adr/0086 §1).
            "occurred_on": (None if engagement.has_approximate_date else engagement.occurred_on),
            # `Vastuseid`, as stored and only as stored. A row counted at zero
            # opens holding `0` and a row nobody counted opens blank, because
            # those are two different facts and a blank box defaulted to zero
            # would invent the second one on somebody's behalf (QA-03).
            "response_count": engagement.response_count,
            "feedback_deadline": engagement.feedback_deadline,
            "feedback_received": engagement.feedback_received,
            "revision": engagement_revision_token(engagement),
        },
        auto_id=auto_id,
        record=engagement,
    )


def _engagement_for_correction(
    request: HttpRequest, matter: Matter, engagement_id: Any
) -> MatterEngagement:
    """The engagement this request may correct, or a 404.

    Scoped through the child's own `visible_to` and not fetched by id off the
    Matter: a `Kaasamine` may carry a stricter visibility override than its
    parent, and reading it any other way would bypass that. A restricted
    consultation inside a Matter somebody may see is therefore indistinguishable
    here from one that does not exist, which is the contract the rest of the
    product keeps (AUTH-003, docs/adr/0038).
    """
    return get_object_or_404(
        MatterEngagement.objects.visible_to(request.user).filter(matter=matter), pk=engagement_id
    )


def _engagement_row(
    request: HttpRequest,
    matter: Matter,
    engagement: MatterEngagement,
    *,
    form: EngagementForm | None = None,
    feedback_form: EngagementFeedbackForm | None = None,
    feedback_open: bool = False,
    wait_form: EngagementWaitForm | None = None,
    error: str = "",
    conflict: MatterEngagement | None = None,
    status: int = 200,
) -> HttpResponse:
    """The corrected `Kaasamine` back in place, or the form that could not save.

    One renderer for both, because they swap the same element: `Muuda` replaces
    the milestone's text region with the form, and every answer replaces it
    again — with the corrected record, or with the form still open and what the
    person typed still in it. The `<article>` around it, its dot, its
    spine and its attached files are never in the response, so a correction
    cannot move the row or turn into a second line in the chronology.

    The milestone is rebuilt through `engagement_milestone`, the same function
    the chronology itself renders from, so a corrected row cannot come back
    worded differently from the way it will read on the next page load.
    """
    attach_round_positions([engagement], request.user)
    response = render(
        request,
        "matters/partials/engagement_row.html",
        {
            # A correction this request saved shows its row for a moment, as a
            # column save does (`_row_saved`, docs/adr/0190 §3).
            "row_saved": _row_saved(request, matter, engagement, status),
            "matter": matter,
            # `Lõpeta kaasamine` rides on the record, exactly as it does on the
            # page render. A refused completion comes back bound and asks for
            # its own panel to reopen (`attach_feedback_form`).
            "engagement": attach_wait_form(
                attach_feedback_form(engagement, form=feedback_form, open_panel=feedback_open),
                form=wait_form,
            ),
            "milestone": engagement_milestone(engagement),
            "engagement_edit_form": form,
            "engagement_edit_error": error,
            "engagement_conflict_milestone": (
                engagement_milestone(conflict) if conflict is not None else None
            ),
            "engagement_read_query": ENGAGEMENT_READ_QUERY,
            # The open step this reader may see, for `Lõpeta kaasamine`'s
            # `Märgi praegune tegevus tehtuks` — the same question the page
            # render answers for the same row, so the box cannot appear on one
            # path and not the other (docs/adr/0126 §2).
            "current_action": selectors.current_action_of(matter, request.user),
            # `Ootan tagasisidet`'s quick spans, resolved to real days here so
            # each chip can print the one it lands on. Also on the workspace
            # dict, because the row renders on both paths and a span that
            # existed on only one of them would be a control that appears and
            # disappears as the page is swapped (docs/adr/0086 §2).
            "feedback_deadline_choices": feedback_deadline_choices(timezone.localdate()),
        },
        status=status,
    )
    return _with_current_work_rows(request, matter, response)


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_engagement_evidence_view(request: HttpRequest, pk: Any, engagement_id: Any) -> HttpResponse:
    """`+ Lisa fail` on a round still collecting answers. The round stays open.

    The round through the Matter and `visible_to`, so a round this reader may
    not see is a 404; the closed-Matter and not-open refusals are the use
    case's, under the lock. Answers with the whole column: the file reaches the
    round's row and `Dokumendid`'s count at once. A refusal answers with the
    column too — the form targets it — with the refused picker back on this
    row only (`_evidence_refusal`).
    """
    matter = get_visible_matter(request, pk)
    engagement = get_object_or_404(
        MatterEngagement.objects.visible_to(request.user), pk=engagement_id, matter=matter
    )
    form = EngagementEvidenceForm(request.POST, request.FILES, record=engagement)
    if not form.is_valid():
        return _evidence_refusal(request, matter, key="engagement_evidence_form", form=form)
    try:
        workspace.add_engagement_evidence(
            engagement=engagement, author=request.user, uploads=form.cleaned_data["attachments"]
        )
    except DomainError as error:
        return _evidence_refusal(
            request, matter, key="engagement_evidence_form", form=form, error=str(error)
        )
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def update_engagement_view(request: HttpRequest, pk: Any, engagement_id: Any) -> HttpResponse:
    """`Muuda` on a `Kaasamine` — a wrong value on a round that really happened.

    A round that never happened at all is `Kustuta`, which is a different act
    with its own route and its own audit event (`remove_record_view`).

    GET opens the form in the chronology row; POST saves it. One route, because
    they are one interaction and the second is only reachable from the first —
    the shape `edit_entry_view` already uses for a Sissekanne.

    **Refused on a closed Matter, deliberately, and unlike an entry
    correction.** `edit_entry` is available on a closed file because rewriting
    the wording of a narrative touches no canonical fact. A `Kaasamine`
    correction moves the dates, the channel, the audience and the links of a
    structured record that the chronology, the register's activity date and the
    search projection all read, so it is normal interactive business work and
    a finished file refuses it. Reopening is the way out, and it leaves
    somebody's name on both decisions (docs/adr/0075 §12, docs/adr/0076 §2).
    The rule is enforced under the Matter's row lock inside
    `correct_engagement`, never by whether this page rendered a button: the
    browser that posts may be holding a page from before the closure.

    Behind `business_write_required` and nothing narrower, like every other
    correction: a wrong date on a colleague's consultation is the department's
    problem and not that colleague's alone (docs/adr/0042). A reader gets the
    decorator's 404 — the same answer the route gives for a Matter that does
    not exist, so a refusal describes no surface.
    """
    matter = get_visible_matter(request, pk)
    engagement = _engagement_for_correction(request, matter, engagement_id)

    if request.method == "GET":
        # `Tühista`. Leaving edit mode is a re-read rather than a client-side
        # hide: the boxes may be holding values that were never saved, and the
        # only honest way out of them is to fetch what the record actually says.
        # Nothing is written on this path — it is a GET, and it takes no lock.
        if request.GET.get(ENGAGEMENT_READ_PARAM) == ENGAGEMENT_READ_VALUE:
            return _engagement_row(request, matter, engagement)
        return _engagement_row(request, matter, engagement, form=_engagement_edit_form(engagement))

    form = _engagement_edit_form(engagement, request.POST)
    if not form.is_valid():
        # Bound, so what the person typed is still in the boxes — and the
        # engagement is untouched, so nothing was lost either way.
        return _engagement_row(request, matter, engagement, form=form, status=400)

    try:
        corrected = correct_engagement(
            engagement=engagement,
            # No `kind`. The editor stopped offering it, so `_UNSET` leaves
            # whatever is stored exactly as it is — a historical `Kaasamiskutse
            # veebis` keeps saying so (docs/adr/0086 §1).
            title=form.cleaned_data["title"],
            # `Veebileht` and `Märkus`, named because the editor offers both
            # again (docs/adr/0127 §2), so an emptied box clears the column.
            # A POST that does not carry the box — a row opened before
            # docs/adr/0127 was released — asked nothing about it, and leaving
            # it unnamed keeps what the record holds (`_UNSET`).
            **_named_engagement_context(form, request.POST),
            smaily_url=form.cleaned_data.get("smaily_url") or "",
            alchemer_url=form.cleaned_data.get("alchemer_url") or "",
            # Both dates, named explicitly on every save, so an emptied box
            # clears the column. `update_engagement`'s `_UNSET` sentinel is what
            # protects a field a caller does *not* name — the importer and the
            # register refresh rely on it — and naming a field is how this form
            # says «I am the editor of this value» (docs/adr/0078 §3).
            #
            # `occurred_on` is the date the save *results in*, which for a
            # record dated to a period and left alone is the period it already
            # had — the form resolves that, because only it knows what the
            # empty day box was showing (`EngagementForm.clean`).
            occurred_on=form.cleaned_data.get("occurred_on_value"),
            occurred_on_precision=form.cleaned_data["occurred_on_precision"],
            feedback_deadline=form.cleaned_data.get("feedback_deadline"),
            feedback_received=form.cleaned_data.get("feedback_received") or "",
            # `Vastuseid`, named on every save for the same reason both dates
            # are: naming a field is how this form says «I am the editor of this
            # value», and it is the only way an emptied box can clear a count
            # somebody no longer stands behind. `None` here is «keegi ei
            # lugenud» and `0` is «keegi ei vastanud» — the service keeps them
            # apart, and `_UNSET` still protects every caller that names neither
            # (`update_engagement`, QA-03).
            response_count=form.cleaned_data.get("response_count"),
            actor=request.user,
            expected_revision=form.cleaned_data.get("revision") or "",
        )
    except EngagementEditConflict as conflict:
        # 409, and nothing was written. The form stays open holding this
        # person's values, and the version that beat them arrives beside it to
        # read — neither is chosen for them. The hidden token is **not**
        # advanced: adopting the newer one here would be this view deciding that
        # the next submit may overwrite what the other writer saved, which is
        # the defect with one more step in it (`edit_entry_view`, QA-09).
        return _engagement_row(
            request,
            matter,
            engagement,
            form=form,
            error=str(conflict),
            conflict=conflict.current,
            status=409,
        )
    except DomainError as error:
        # A closed Matter lands here, and so does any refusal the service
        # makes. The sentence goes into the form that is still open rather
        # than into a panel this row does not have.
        return _engagement_row(request, matter, engagement, form=form, error=str(error), status=400)

    return _engagement_row(request, matter, corrected)


@login_required
@business_write_required
@require_http_methods(["POST"])
def open_engagement_wait_view(request: HttpRequest, pk: Any, engagement_id: Any) -> HttpResponse:
    """`Ootan tagasisidet` — start this round waiting, as its own act.

    The other half of the change that took the reply-by date off `+ Kaasamine`.
    Filing a consultation and deciding the file is waiting on an answer are two
    acts, and only the second one puts a row on somebody's desk — so only the
    second one asks a question (lawyer feedback 11, docs/adr/0091 §2).

    Deliberately the same shape as `complete_engagement_feedback_view` beside it:
    one row is the swap target, the refusal comes back into that row with what was
    typed still in it, and the closed-Matter rule, the state refusals and the
    revision check are all the service's, taken under the Matter's row lock.
    """
    matter = get_visible_matter(request, pk)
    engagement = _engagement_for_correction(request, matter, engagement_id)
    form = EngagementWaitForm(request.POST, row_id=f"-{engagement.pk}")
    if not form.is_valid():
        return _engagement_row(request, matter, engagement, wait_form=form, status=400)
    try:
        open_engagement_feedback_wait(
            engagement=engagement,
            deadline=form.cleaned_data["feedback_deadline"],
            actor=request.user,
            expected_revision=form.cleaned_data.get("revision") or "",
        )
    except EngagementEditConflict as conflict:
        return _engagement_row(
            request,
            matter,
            engagement,
            wait_form=form,
            error=str(conflict),
            conflict=conflict.current,
            status=409,
        )
    except DomainError as error:
        return _engagement_row(
            request, matter, engagement, wait_form=form, error=str(error), status=400
        )
    engagement.refresh_from_db()
    return _engagement_row(request, matter, engagement)


@login_required
@business_write_required
@require_http_methods(["POST"])
def complete_engagement_feedback_view(
    request: HttpRequest, pk: Any, engagement_id: Any
) -> HttpResponse:
    """`Lõpeta kaasamine` — the round stopped waiting, and here is what came back.

    POST only. The form it posts is rendered inside the chronology row by
    `_engagement_row`, which is also every answer's swap target — saved, refused
    or conflicted, the reader is looking at one element and the answer lands in
    it (docs/adr/0086 §6).

    **Every rule is the service's.** A closed Matter, a round nobody is waiting
    on, a wait somebody already finished and a stale revision are all refused
    under the Matter's row lock inside `complete_engagement_feedback`, never by
    whether this page drew a button: the browser that posts may be holding a
    page from before the closure, or from before a colleague finished the same
    round.

    Behind `business_write_required` and nothing narrower, like every other
    correction on this record: an unanswered consultation is the department's
    problem and not one lawyer's (docs/adr/0042). A reader gets the decorator's
    404.

    The files ride with the decision, through the ordinary evidence path, so an
    answer that arrived as a PDF is attached to the round it answers rather than
    to the Matter in general — and a refused upload unwinds the completion with
    it, because `add_engagement_feedback` writes both in one transaction.
    """
    matter = get_visible_matter(request, pk)
    engagement = _engagement_for_correction(request, matter, engagement_id)
    form = _engagement_feedback_form(engagement, request.POST, request.FILES)
    if not form.is_valid():
        return _engagement_row(
            request, matter, engagement, feedback_form=form, feedback_open=True, status=400
        )

    complete_action_id = _named_action_id(request, matter, form)
    try:
        completed = workspace.add_engagement_feedback(
            engagement=engagement,
            author=request.user,
            feedback_received=form.cleaned_data.get("feedback_received") or "",
            uploads=form.cleaned_data["attachments"],
            expected_revision=form.cleaned_data.get("revision") or "",
            complete_action_id=complete_action_id,
        )
    except EngagementEditConflict as conflict:
        # 409, and nothing was written — not the words, not the timestamp. The
        # form stays open holding this person's text, the version that beat them
        # arrives beside it to read, and the hidden token is **not** advanced:
        # adopting it here would be this view deciding that the next submit may
        # overwrite what the other writer saved (`update_engagement_view`).
        return _engagement_row(
            request,
            matter,
            engagement,
            feedback_form=form,
            feedback_open=True,
            error=str(conflict),
            conflict=conflict.current,
            status=409,
        )
    except DomainError as error:
        # A closed Matter lands here, and so does a wait that is already
        # finished or was never opened. The sentence goes into the panel that is
        # still open rather than into a page-level banner this row does not have.
        return _engagement_row(
            request,
            matter,
            engagement,
            feedback_form=form,
            feedback_open=True,
            error=str(error),
            status=400,
        )

    if complete_action_id is not None:
        # **The step finished too, so the answer is the column, not the row.**
        # `PRAEGUNE TEGEVUS` no longer has that step — it now offers
        # `+ Määra järgmine tegevus` — and the work surfaces have moved with it;
        # swapping only this row would leave the zone above still asking about a
        # task that is done. Retargeted per response, the way `Muuda kulgu`
        # answers, so the form keeps its own row as the target for every other
        # outcome (docs/adr/0126 §3).
        response = _render_overview(request, matter)
        response["HX-Retarget"] = "#teema-vaade"
        response["HX-Reswap"] = "outerHTML"
        return response
    return _engagement_row(request, matter, completed)
