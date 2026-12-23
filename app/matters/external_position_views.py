"""The opinions on a Teema: other people's positions, the procedural links, and
Koda's own opinions, from recording one to correcting a sent one.

A corrected record answers with its own row, and a sent opinion also with the
rail and header lines that state the same facts.

Out of `app/matters/views.py`, which was split by page. What the parts of the
Teema page share comes from `app/matters/matter_page_support.py` and what every
page shares from `app/matters/view_support.py`, never from `views.py`. The
routes in `urls.py` name this file; `views.py` does not carry these names any more.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import (
    HttpRequest,
    HttpResponse,
)
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from app.ai_helpers import teema as ai_teema
from app.ai_helpers.enums import Helper
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.matters import (
    step_launch,
    workspace,
)
from app.matters.external_position_forms import (
    ENGAGEMENT_UNCHANGED,
    ExternalPositionEditForm,
    ExternalPositionEvidenceForm,
    KodaOpinionForm,
    external_position_period_initial,
)
from app.matters.external_position_services import (
    ExternalPositionConflict,
    correct_external_position,
)
from app.matters.intake import (
    named_addressees,
)
from app.matters.matter_edit_services import resolve_addressee
from app.matters.matter_page_support import (
    ENGAGEMENT_READ_PARAM,
    ENGAGEMENT_READ_QUERY,
    ENGAGEMENT_READ_VALUE,
    _closure_needs_confirmation,
    _evidence_refusal,
    _external_position_for_correction,
    _external_position_row,
    _header_context,
    _named_action_id,
    _named_rounds_to_finish,
    _overview_context,
    _posted_once_token,
    _posted_uuid,
    _procedural_link_rows,
    _render_overview,
    _row_saved,
    _with_current_work_rows,
    _workspace_refusal,
)
from app.matters.models import (
    Matter,
    MatterExternalPosition,
    MatterProceduralLink,
)
from app.matters.procedural_link_forms import ProceduralLinkEditForm
from app.matters.procedural_link_services import ProceduralLinkConflict
from app.matters.stage_episodes import (
    offered_next_stages,
)
from app.matters.view_support import (
    get_visible_matter,
)
from app.submissions.forms import (
    SentOpinionEditForm,
)
from app.workflow.enums import PlanStepOperation
from app.workflow.follow_ups import FollowUpClosureUnconfirmed, pending_checks

# ---------------------------------------------------------------------------
# `Väline seisukoht`
# ---------------------------------------------------------------------------


def _external_position_edit_form(
    request: HttpRequest, position: MatterExternalPosition, data: Any = None
) -> ExternalPositionEditForm:
    """The correction form for one position, opened on what the record says.

    `auto_id` is derived from the record's primary key because a chronology may
    show several of these and two controls sharing an id is enough to make a
    `<label for>` reach the wrong box — the same reason
    `_website_overview_link_form` derives its own.

    An approximate date reopens on its own chip with the day box left empty: the
    stored anchor is a place in a sort, not a day to hand back to somebody to
    re-save (docs/adr/0079 §2, `external_position_period_initial`).

    **Every field this form renders is opened on what the record holds.** The
    correction writes back the whole record — `correct_external_position` is
    handed each value, not a diff — so a box this function forgets is a box that
    comes up empty and is *saved* empty by somebody who only came to fix a typo
    in the summary. `Liige` was the one that mattered: the owner asked for the
    mark to be correctable through the supported edit flow, and an editor that
    silently clears it is the opposite of correctable (OWNER-01, QA-014).
    `Allikas` and `Juristi märkus` are the same field on the same form and are
    opened here for the same reason — both were reachable by this route and
    neither survived a no-op save.
    """
    auto_id = f"id_valine_seisukoht_{position.pk}_%s"
    if data is not None:
        return ExternalPositionEditForm(data, auto_id=auto_id, record=position, viewer=request.user)
    return ExternalPositionEditForm(
        initial={
            "organisation": position.organisation_id,
            "url": position.url,
            "summary": position.summary,
            "lawyer_note": position.lawyer_note,
            # Both are dropped from the form on a discovered position, and
            # `initial` for a field that is not there is simply ignored — so
            # this says «open on the record» once rather than asking the same
            # question the form already answered in `__init__`.
            "source_label": position.source_label,
            "source_is_member": position.source_is_member,
            "engagement": position.engagement_id,
            **external_position_period_initial(position),
            "revision": position.revision_token,
        },
        auto_id=auto_id,
        record=position,
        viewer=request.user,
    )


def _procedural_link_for(
    request: HttpRequest, matter: Matter, link_id: Any
) -> MatterProceduralLink:
    """The procedural link this request may act on, or a 404.

    Scoped through the child's own `visible_to` rather than fetched by id off
    the Matter, exactly as `_website_overview_for` and `_entry_for_correction`
    do it: the record carries its own `visibility_override`, and reading it any
    other way would bypass that. A restricted link inside a Matter somebody may
    see is indistinguishable here from one that does not exist (AUTH-003).
    """
    return get_object_or_404(
        MatterProceduralLink.objects.visible_to(request.user).filter(matter=matter),
        pk=link_id,
    )


def _procedural_link_refusal(
    request: HttpRequest,
    matter: Matter,
    *,
    link: MatterProceduralLink,
    form: Any,
    error: str = "",
    status: int = 400,
) -> HttpResponse:
    """Re-render the workspace with one correction disclosure reopened on its row.

    Deliberately **not** `_workspace_refusal`, for the reason
    `_website_overview_refusal` is not: that helper reopens a *launcher* panel,
    and a correction has none — it lives on a row in the rail card, rendered
    from the Matter's own records rather than from a chip somebody clicked.

    The bound form and the refused row's id travel together, so the card reopens
    exactly the disclosure the words were typed into and puts them back in it.
    The stale token deliberately stays in the bound form: advancing it would be
    this view deciding that the next submit may overwrite what the other writer
    saved (`edit_entry_view`, QA-09).
    """
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    context["procedural_link_open"] = str(link.pk)
    context["procedural_links"] = _procedural_link_rows(
        matter, request.user, bound_for=link.pk, form=form
    )
    context["procedural_link_error"] = error
    body = render_to_string("matters/partials/overview.html", context, request=request)
    return HttpResponse(body, status=status)


@login_required
@business_write_required
@require_http_methods(["POST"])
def correct_procedural_link_view(request: HttpRequest, pk: Any, link_id: Any) -> HttpResponse:
    """`Paranda` — the kind, the name or the address on a recorded link was wrong.

    **Allowed on a closed Matter**, like an `Ülevaade / uudis` link correction
    and unlike a `Väline seisukoht`'s. Closure means no new business content; it
    has never meant that an address recorded wrongly must stay wrong, and a
    procedural link carries no date, no organisation and no chronology row for a
    correction to move — it is a pointer, and a pointer to the wrong page is
    simply wrong (docs/adr/0075 §12, docs/adr/0081 §5, docs/adr/0089 §6).

    **There is no route that deletes one**, on an open Matter or a closed one.

    A conflict answers 409 with the form still open on this person's values; the
    card beside it has just been re-read, so what the other writer saved is
    already on the page.
    """
    matter = get_visible_matter(request, pk)
    link = _procedural_link_for(request, matter, link_id)
    form = ProceduralLinkEditForm(request.POST, link=link)
    if not form.is_valid():
        return _procedural_link_refusal(request, matter, link=link, form=form)
    try:
        workspace.correct_matter_procedural_link(
            author=request.user,
            link=link,
            kind=form.cleaned_data.get("kind"),
            url=form.cleaned_data.get("url"),
            label=form.cleaned_data.get("label") or "",
            expected_revision=form.cleaned_data.get("revision") or "",
        )
    except ProceduralLinkConflict as conflict:
        return _procedural_link_refusal(
            request, matter, link=link, form=form, error=str(conflict), status=409
        )
    except DomainError as error:
        return _procedural_link_refusal(request, matter, link=link, form=form, error=str(error))
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def update_external_position_view(request: HttpRequest, pk: Any, position_id: Any) -> HttpResponse:
    """`Muuda` on a `Väline seisukoht` — a wrong value on a position really held.

    A position this file should never have carried is `Kustuta`, which is a
    different act with its own route and its own audit event
    (`remove_record_view`).

    GET opens the form in the chronology row; POST saves it. One route, because
    they are one interaction and the second is only reachable from the first —
    the shape `update_engagement_view` and `edit_entry_view` already use.

    **Refused on a closed Matter**, like a `Kaasamine` correction and unlike an
    entry's. Correcting a position moves the organisation, the date, the source
    and the relation of a structured record the chronology reads, so it is
    normal interactive business work and a finished file refuses it; reopening
    is the way out and leaves somebody's name on both decisions. The rule is
    enforced under the Matter's row lock inside `correct_external_position`,
    never by whether this page rendered a button (docs/adr/0084 §8).

    **There is no route that deletes one**, on an open Matter or a closed one.
    A mistaken position is corrected, because what the file recorded and who
    recorded it is part of the file — the rule `MatterEngagement` has kept since
    it was written.
    """
    matter = get_visible_matter(request, pk)
    position = _external_position_for_correction(request, matter, position_id)

    if request.method == "GET":
        # `Tühista`. Leaving edit mode is a re-read rather than a client-side
        # hide: the boxes may be holding values that were never saved, and the
        # only honest way out of them is to fetch what the record actually says.
        if request.GET.get(ENGAGEMENT_READ_PARAM) == ENGAGEMENT_READ_VALUE:
            return _external_position_row(request, matter, position)
        return _external_position_row(
            request, matter, position, form=_external_position_edit_form(request, position)
        )

    form = _external_position_edit_form(request, position, request.POST)
    if not form.is_valid():
        return _external_position_row(request, matter, position, form=form, status=400)

    try:
        # One transaction around the resolution and the save. A typed name the
        # picker does not know becomes a new institution *while the arguments
        # are evaluated*, which is before the use case's own transaction opens;
        # without this, a refusal under the lock — a closed Matter in a stale
        # tab, a rejected upload — left that institution in the catalogue.
        with transaction.atomic():
            corrected = correct_external_position(
                position=position,
                organisation=resolve_addressee(
                    chosen=form.cleaned_data.get("organisation"),
                    typed_name=form.cleaned_data.get("organisation_name") or "",
                ),
                url=form.cleaned_data.get("url") or "",
                stated_on=form.cleaned_data.get("stated_on_value"),
                stated_on_precision=form.cleaned_data["stated_on_precision"],
                summary=form.cleaned_data.get("summary") or "",
                lawyer_note=form.cleaned_data.get("lawyer_note") or "",
                # `Allikas` only where the record may have one — the box is not on
                # the form otherwise, and passing a value the record's provenance
                # forbids is what `_external_position_authorship` refuses.
                source_label=form.cleaned_data.get("source_label") or "",
                # `Liige`, on the same terms. `None` where the form does not render
                # the box, so a correction through that shape cannot clear a mark;
                # `bool(...)` where it does, because an unticked box is a decision
                # and not an absence (QA-014).
                source_is_member=(
                    bool(form.cleaned_data.get("source_is_member"))
                    if "source_is_member" in form.fields
                    else None
                ),
                # **Not asked and not moved.** `None` is the sentinel for «this form
                # did not render the control», which is what keeps a `LEGACY` row's
                # unspecified provenance through a correction and what stops one press
                # turning received feedback into a discovered opinion
                # (docs/adr/0091 §3.4, §3.5).
                provenance=None,
                # `Seotud kaasamine` as the person left it. «Jääb samaks» is what
                # the form offers — and pre-selects — when the stored round is one
                # this reader may not see, so a correction of the date or the text
                # leaves that relation exactly as it was instead of clearing it
                # because the round was not in the list (ENG-047).
                engagement=(
                    position.engagement
                    if form.cleaned_data.get("engagement") == ENGAGEMENT_UNCHANGED
                    else form.cleaned_data.get("engagement")
                ),
                actor=request.user,
                expected_revision=form.cleaned_data.get("revision") or "",
            )
    except ExternalPositionConflict as conflict:
        # 409, and nothing was written — not the metadata and not the source.
        # The form stays open holding this person's values and the version that
        # beat them arrives beside it to read; neither is chosen for them. The
        # hidden token is **not** advanced: adopting the newer one here would be
        # this view deciding that the next submit may overwrite what the other
        # writer saved (QA-09).
        return _external_position_row(
            request,
            matter,
            position,
            form=form,
            error=str(conflict),
            conflict=conflict.current,
            status=409,
        )
    except DomainError as error:
        # A closed Matter lands here, and so does any refusal the service makes.
        # The sentence goes into the form that is still open rather than into a
        # panel this row does not have.
        return _external_position_row(
            request, matter, position, form=form, error=str(error), status=400
        )

    # A correction can move the answer that finished a round's wait off that
    # round, which reopens it (docs/adr/0167, amendment of 2026-10-24), or onto
    # an open one, which finishes it — so the zone's list rides along exactly
    # as it does for the round's own row.
    return _with_current_work_rows(
        request, matter, _external_position_row(request, matter, corrected)
    )


def _koda_opinion_recipients(form: Any) -> list[Any]:
    """The addressees this save names: the ones ticked, then the one typed.

    Two intentions, one control. The picker's search box posts nothing at all;
    `+` moves what was typed into `recipient_name`, and only that says «this is a
    body you do not have». Which of the two a save means is therefore decidable
    here rather than guessable, and it is `resolve_addressee` — shared with
    `Saatja`, `Adressaat` and both feedback panels — that decides what the name
    means: reuse an exact or alias match, create only a genuinely new body,
    refuse a spelling that names two (docs/adr/0073).

    **De-duplicated**, because a name that resolves to a body the person also
    ticked is one addressee rather than two. `set_recipients` would collapse it
    in any case; doing it here keeps what this function returns honest about how
    many bodies the letter went to.
    """
    return named_addressees(
        form.cleaned_data.get("recipients"), form.cleaned_data.get("recipient_name")
    )


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_koda_opinion(request: HttpRequest, pk: Any) -> HttpResponse:
    """`+ Koja arvamus` — the Chamber's opinion went out, recorded where the work is.

    **A second door onto the one canonical act**, and deliberately not a second
    implementation of it. `workspace.add_matter_koda_opinion` composes the same
    `register_sent_opinion_on_open_matter` the `Dokumendid` panel posts to, so the
    kind validation, the evidence checks, the two row locks, the send event and the
    outbound statistics are all exactly where they were (docs/adr/0061 §17,
    docs/adr/0091 §6).

    `UploadRejected` and `DomainError` both come back through
    `_workspace_refusal` with the form still bound. A file cannot be put back into
    a file input by a browser, so the person reloads that one control — but the
    date, the title and the addressees they chose are still on the page, which is
    the difference between correcting a refusal and starting again (QA-02).
    """
    matter = get_visible_matter(request, pk)
    key = "koda_opinion_form"
    # «Saada Koja arvamus» → `Alusta` opened this form (docs/adr/0168 §3).
    # Opening it wrote nothing; this save, once the opinion is recorded as
    # sent, finishes that step in the same transaction.
    launched_id = step_launch.posted_step_id(request, matter)
    form = KodaOpinionForm(
        request.POST,
        request.FILES,
        matter=matter,
        viewer=request.user,
        next_stages=offered_next_stages(matter),
        ai_will_write=Helper.KODA_SAID in ai_teema.helpers_on(request),
    )
    if not form.is_valid():
        return _workspace_refusal(request, matter, key=key, form=form)
    try:
        # One transaction around the resolution and the save: `launch` calls
        # `save` inside its own. A typed name the picker does not know becomes a
        # new institution *while the arguments are evaluated*, which is before
        # the use case's own transaction opens; without this, a refusal under the
        # lock — a closed Matter in a stale tab, a rejected upload — left that
        # institution in the catalogue.
        result = step_launch.launch(
            matter=matter,
            step_id=launched_id,
            operation=PlanStepOperation.SUBMISSION,
            actor=request.user,
            save=lambda: workspace.add_matter_koda_opinion(
                # What else this save finishes, each named by the person and
                # each checked again under the lock (historical regression,
                # stage II). Nothing is chosen for them.
                answers_deadline=request.POST.get("vastab_tahtajale") or None,
                # A request already ended «Vastatud» without a document that
                # this opinion was (FUNB-03); checked under the lock.
                answers_earlier=_posted_uuid(request, "vastas_varem"),
                close_rounds=_named_rounds_to_finish(request, matter),
                once_token=_posted_once_token(request),
                # The step `Märgi praegune tegevus tehtuks` named, when it was
                # ticked: fetched through `visible_to` first, so an identifier for a
                # step this reader may not see answers 404 rather than confirming it
                # exists, and whether it is still the open one is the use case's
                # question under the lock (docs/adr/0126 §2).
                complete_action_id=_named_action_id(request, matter, form),
                matter=matter,
                author=request.user,
                uploads=form.cleaned_data["upload"],
                # The bodies chosen, plus at most one somebody named through the
                # picker's `+`. `resolve_addressee` is asked only when there is a
                # name — the same rule the feedback panels use, and it runs inside
                # the save's own transaction, so a refused upload leaves no
                # institution behind (docs/adr/0073, docs/adr/0095 §1).
                recipients=_koda_opinion_recipients(form),
                sent_on=form.cleaned_data["sent_on"],
                # **No title from this panel.** `Pealkiri` is not asked any more, so
                # the blank that `add_matter_koda_opinion` has always answered with
                # the uploaded file's own name is what it gets — a truthful identity
                # somebody chose, rather than a headline cut out of the summary
                # (docs/adr/0095 §2).
                summary=form.cleaned_data.get("summary") or "",
                # `Uus hetkeseis`: the file moves on after the opinion, which stays
                # in the period it was written in (docs/adr/0131 §5).
                stage=form.cleaned_data.get("stage"),
                # A stage that also closes the Matter ends the check this send
                # schedules, and any earlier one: confirmed, or refused before a
                # byte is stored (docs/adr/0146 §8).
                follow_ups_confirmed=form.cleaned_data.get("confirm_follow_up_closure", False),
            ),
        )
    except FollowUpClosureUnconfirmed as refusal:
        return _closure_needs_confirmation(request, matter, key=key, form=form, refusal=refusal)
    except DomainError as error:
        return _workspace_refusal(request, matter, key=key, form=form, error=str(error))
    if result.closed or request.POST.get("vastab_tahtajale"):
        # A closure, or an answered `Arvamuse tähtaeg`, changes the header too.
        matter.refresh_from_db()
        return _render_overview(request, matter, header_out_of_band=True)
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def add_external_position_evidence_view(
    request: HttpRequest, pk: Any, position_id: Any
) -> HttpResponse:
    """`+ Lisa fail` — another paper supporting a position the file already holds.

    The act `add_development_evidence_view` performs, on the other record that
    carries evidence, and it exists for the reason QA-021 found: the position
    panel took files only at the moment of capture, and `Muuda` deliberately
    does not take bytes — so an association that sent its position paper a week
    after somebody wrote down what it said on the telephone had nowhere on the
    file to put it.

    GET opens the picker in the chronology row; POST captures what was chosen.
    One route, because they are one interaction and the second is only reachable
    from the first. The picker replaces the same region `Muuda` does, so a row
    cannot be correcting and capturing at once.

    **The answer is the whole column, not the row.** A correction changes words
    inside the row; an addition puts a *file* under it, and the file list is
    rendered by the chronology around the row. Coming back with the row alone
    would answer a successful upload with a row that looks exactly as it did
    before. A refusal takes the same route through `_workspace_refusal`: a
    browser will not repopulate a file picker whatever the server sends, so
    there is nothing to preserve and a stale picker left open would suggest the
    choice survived.

    Every rule is the service's, taken under the Matter's row lock rather than
    decided by whether this page drew a button, and the position is resolved
    through its **own** `visible_to` scope first — so a restricted position
    inside a Matter this reader may see is indistinguishable from one that does
    not exist (AUTH-003, `_external_position_for_correction`).
    """
    matter = get_visible_matter(request, pk)
    position = _external_position_for_correction(request, matter, position_id)

    if request.method == "GET":
        # `Tühista`. Leaving the picker is a re-read rather than a client-side
        # hide, exactly as it is for the correction beside it.
        if request.GET.get(ENGAGEMENT_READ_PARAM) == ENGAGEMENT_READ_VALUE:
            return _external_position_row(request, matter, position)
        return _external_position_row(
            request,
            matter,
            position,
            evidence_form=ExternalPositionEvidenceForm(record=position),
        )

    form = ExternalPositionEvidenceForm(request.POST, request.FILES, record=position)
    if not form.is_valid():
        return _evidence_refusal(request, matter, key="external_position_evidence_form", form=form)

    try:
        workspace.add_external_position_evidence(
            position=position,
            author=request.user,
            uploads=form.cleaned_data["attachments"],
        )
    except DomainError as error:
        return _evidence_refusal(
            request, matter, key="external_position_evidence_form", form=form, error=str(error)
        )

    return _render_overview(request, matter)


def _sent_opinion_for_correction(request: HttpRequest, matter: Matter, submission_id: Any) -> Any:
    """The recorded send this request may correct, or a 404.

    Scoped through the submission's own `visible_to` and not fetched by id off
    the Matter: a `Submission` may carry a stricter visibility override than its
    parent, and reading it any other way would bypass that. Restricted to the
    rows the chronology actually draws — `historically_sent()` — so the address
    of a draft is a 404 rather than a form whose every save the service would
    refuse (`_external_position_for_correction`, docs/adr/0092 §3).
    """
    from app.submissions.models import Submission

    return get_object_or_404(
        Submission.objects.visible_to(request.user)
        .historically_sent()
        .filter(matter=matter)
        .select_related("matter"),
        pk=submission_id,
    )


def _sent_opinion_row(
    request: HttpRequest,
    matter: Matter,
    submission: Any,
    *,
    form: SentOpinionEditForm | None = None,
    error: str = "",
    conflict: Any = None,
    status: int = 200,
) -> HttpResponse:
    """The corrected opinion back in place, or the form that could not save.

    One renderer for both, because they swap the same element — the shape
    `_external_position_row` and `_development_row` already use, and the reason
    a correction cannot move the row or turn into a second line in the
    chronology.

    The milestone is rebuilt through `submission_milestone`, the same function
    the chronology itself renders from, so a corrected row cannot come back
    worded differently from the way it will read on the next page load.
    """
    from app.matters.timeline import submission_milestone
    from app.submissions.services import addressees_of

    def milestone_of(record: Any) -> Any:
        return submission_milestone(
            record, [organisation.name for organisation in addressees_of(record)]
        )

    return render(
        request,
        "matters/partials/submission_row.html",
        {
            # A correction this request saved shows its row for a moment, as a
            # column save does (`_row_saved`, docs/adr/0190 §3).
            "row_saved": _row_saved(request, matter, submission, status),
            "matter": matter,
            "submission": submission,
            "milestone": milestone_of(submission),
            "sent_opinion_edit_form": form,
            "sent_opinion_edit_error": error,
            "sent_opinion_conflict_milestone": (
                milestone_of(conflict) if conflict is not None else None
            ),
            "sent_opinion_read_query": ENGAGEMENT_READ_QUERY,
            # `can_write_business_content` is not set here: it is a context
            # processor, so every render with a request already carries it —
            # and the three sibling row renderers rely on the same thing
            # (`app/core/context_processors.py`).
        },
        status=status,
    )


def _sent_opinion_edit_form(
    request: HttpRequest, submission: Any, data: Any = None
) -> SentOpinionEditForm:
    """The correction form for one recorded send, opened on what the record says.

    The organisation catalogue is the field's **queryset**, which is what
    validates a posted id — so a crafted POST naming a body the catalogue does
    not hold is refused by the field itself, before the service is reached.
    """
    from app.organisations.models import Organisation
    from app.submissions.services import addressees_of, sent_opinion_revision

    if data is not None:
        return SentOpinionEditForm(
            data, organisations=Organisation.objects.all(), record=submission
        )
    return SentOpinionEditForm(
        organisations=Organisation.objects.all(),
        record=submission,
        initial={
            "sent_on": timezone.localtime(submission.sent_at).date(),
            "kind": submission.kind,
            "summary": submission.summary,
            "recipients": addressees_of(submission),
            "revision": sent_opinion_revision(submission),
        },
    )


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def update_sent_opinion_view(request: HttpRequest, pk: Any, submission_id: Any) -> HttpResponse:
    """`Muuda` on a recorded `Koja arvamus` — the row that had no correction.

    GET opens the form in the chronology row; POST saves it. One route, because
    they are one interaction and the second is only reachable from the first —
    the shape `update_external_position_view` and `update_development_view`
    already use.

    **It corrects what the file says about a send, never the send.** The
    evidence, the status and `sent_by` are not on the form and cannot be
    reached: a letter whose text was wrong is a new letter, and un-sending or
    withdrawing are acts with their own services and their own meaning
    (`correct_sent_opinion`, docs/adr/0084 §8).

    **No open-Matter requirement**, which is the existing contract rather than
    an exception invented here: `withdraw_submission` corrects a recorded send
    on a closed file, and `SubmissionMetadataForm` edits an opinion's own
    metadata on one. Every rule is still the service's, taken under the
    Matter's lock.
    """
    from app.submissions.enums import SentAtPrecision
    from app.submissions.services import SentOpinionConflict, correct_sent_opinion
    from app.submissions.views import as_midnight

    matter = get_visible_matter(request, pk)
    submission = _sent_opinion_for_correction(request, matter, submission_id)

    if request.method == "GET":
        # `Tühista`. Leaving edit mode is a re-read rather than a client-side
        # hide: the boxes may be holding values that were never saved.
        if request.GET.get(ENGAGEMENT_READ_PARAM) == ENGAGEMENT_READ_VALUE:
            return _sent_opinion_row(request, matter, submission)
        return _sent_opinion_row(
            request, matter, submission, form=_sent_opinion_edit_form(request, submission)
        )

    form = _sent_opinion_edit_form(request, submission, request.POST)
    # What the opinion's check reads from it, before the correction: its day,
    # its words and the line naming the opinion under it (docs/adr/0146 §6).
    check_inputs_before = _check_inputs_of(submission)
    if not form.is_valid():
        return _sent_opinion_row(request, matter, submission, form=form, status=400)

    # The box shows the stored send as a local day. Where the day that comes
    # back is that same day, the send time is not what this save is about: the
    # stored instant and its precision stay exactly as recorded. `Märgi
    # saadetuks` records the moment with TIMESTAMP precision, and every
    # unrelated correction used to overwrite it with local midnight at DATE
    # precision (ENG-024). Only a day the person actually changed is re-anchored.
    if form.cleaned_data["sent_on"] == timezone.localtime(submission.sent_at).date():
        sent_at, sent_at_precision = submission.sent_at, submission.sent_at_precision
    else:
        # A day, stored as aware midnight with `DATE` precision, so the UI
        # never reads the anchor back as «00:00» — the rule
        # `RegisterSentOpinionForm` established for the same field.
        sent_at = as_midnight(form.cleaned_data["sent_on"])
        sent_at_precision = SentAtPrecision.DATE

    try:
        correct_sent_opinion(
            submission=submission,
            sent_at=sent_at,
            sent_at_precision=sent_at_precision,
            summary=form.cleaned_data.get("summary") or "",
            kind=form.cleaned_data["kind"],
            addressees=list(form.cleaned_data["recipients"]),
            actor=request.user,
            expected_revision=form.cleaned_data.get("revision") or "",
        )
    except SentOpinionConflict as conflict:
        # 409, and nothing was written. The form stays open holding this
        # person's values and the version that beat them arrives beside it to
        # read; neither is chosen for them, and the hidden token is not
        # advanced.
        return _sent_opinion_row(
            request,
            matter,
            submission,
            form=form,
            error=str(conflict),
            conflict=conflict.current,
            status=409,
        )
    except DomainError as error:
        return _sent_opinion_row(
            request, matter, submission, form=form, error=str(error), status=400
        )

    submission.refresh_from_db()
    # A corrected day or addressee list moves the opinion's check — its day
    # while nobody chose one, its words with the addressees, and always the
    # line naming the opinion under it (docs/adr/0146 §6). Only the row is
    # swapped, so `PRAEGUNE TEGEVUS` rides along with this opinion's live
    # checks drawn afresh; every other row keeps what is typed in it.
    # A correction of the summary alone changes nothing a check row shows, and
    # redrawing it would drop what is typed in its open `✓ Tehtud`.
    redraw = (
        list(
            pending_checks(matter)
            .filter(follow_up__submission=submission)
            .values_list("pk", flat=True)
        )
        if _check_inputs_of(submission) != check_inputs_before
        else []
    )
    response = _with_current_work_rows(
        request, matter, _sent_opinion_row(request, matter, submission), redraw=redraw
    )
    return _with_opinion_facts(request, matter, response)


def _with_opinion_facts(
    request: HttpRequest, matter: Matter, response: HttpResponse
) -> HttpResponse:
    """`response` with everything beside the row that states the same opinion.

    `KOJA ARVAMUS` and `ARVAMUSE TÄHTAJAD` in the rail and the header's «N p
    hiljem» are read from the opinion's day and addressees; they kept the old
    ones until the page was reloaded (UI test 22.12.2026, P3-017).
    """
    if not request.headers.get("HX-Request"):
        return response
    matter.refresh_from_db()
    context = {
        **_header_context(request, matter),
        "matter": matter,
        "tab": "teema",
        "header_out_of_band": True,
        "rail_out_of_band": True,
    }
    for template in ("opinion_rail", "response_deadline_rail", "header"):
        response.content += render_to_string(
            f"matters/partials/{template}.html", context, request=request
        ).encode(response.charset or "utf-8")
    return response


def _check_inputs_of(submission: Any) -> tuple[Any, ...]:
    """The parts of a sent opinion its follow-up check row is drawn from."""
    return (
        submission.sent_at,
        submission.sent_at_precision,
        submission.kind,
        frozenset(submission.recipients.values_list("pk", flat=True)),
    )
