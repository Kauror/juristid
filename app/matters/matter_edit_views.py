"""Changing what a Teema says: «Muuda teemat» with its assisted twin, deletion,
the header's inline fields and the response deadline, the summary, the note, a
working document, reopening and the closure hold.

A field changed on its own and the same field on the edit page go through the
same services, so the two cannot disagree about what a change means.

Out of `app/matters/views.py`, which was split by page. What the parts of
the Teema page share comes from `app/matters/matter_page_support.py` and what
every page shares from `app/matters/view_support.py`, never from `views.py`. The
routes in `urls.py` name this file; `views.py` does not carry these names any more.
"""

from __future__ import annotations

from typing import Any, cast

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    QueryDict,
)
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from app.core.client_ip import client_ip
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.documents.models import Document
from app.documents.services import (
    DocumentFormAlreadySaved,
    link_working_document,
)
from app.matters import (
    date_order,
    workspace,
)
from app.matters.assignment_services import assign_matter
from app.matters.closure_services import (
    REOPEN_NEEDS_A_STAGE,
    change_stage,
    reopen_matter_into_stage,
)
from app.matters.deletion import (
    DELETION_CONFIRMATION_STALE,
    DeletionConfirmationStale,
    deletion_may_be_offered,
    may_delete_permanently,
    permanently_delete_matter,
    plan_matter_deletion,
    record_refused_deletion,
)
from app.matters.edit_merge import merge_link, merge_page, page_base, read_base, rebase_link
from app.matters.enums import ResponseDeadlineOutcome
from app.matters.initiative import (
    is_koda_initiative,
    names_koda_proposal,
)
from app.matters.intake_suggestions import (
    CurrentValues,
    SuggestedField,
    analyse_matter,
    prefill_initial,
)
from app.matters.matter_edit_forms import (
    BriefSummaryForm,
    MatterEditForm,
    MatterFieldForm,
    PersonalNoteForm,
    ReopenForm,
    ResponseDeadlineForm,
    WorkingDocumentForm,
    edit_initial,
    matter_edit_conflict_changes,
)
from app.matters.matter_edit_services import (
    GUARDED_MATTER_FIELDS,
    MATTER_EDIT_CONFLICT,
    MatterEditConflict,
    MatterFieldConflict,
    PersonalNoteConflict,
    guard_matter_field_revision,
    matter_field_revision,
    matter_revision_token,
    personal_note_revision,
    resolve_source_organisations,
    save_personal_note,
    set_brief_summary,
    set_matter_dates,
    set_organisations,
    set_policy_area_other,
    set_policy_areas,
)
from app.matters.matter_page_support import (
    _date_order_confirmation,
    _expose_closure_digest,
    _header_context,
    _mark_closure_refused,
    _posted_once_token,
    _render_overview,
    _without_column,
)
from app.matters.models import (
    Matter,
)
from app.matters.procedural_link_forms import MatterLinkForm
from app.matters.procedural_link_services import (
    PROCEDURAL_LINK_CONFLICT_BOTH_SHOWN,
    ProceduralLinkConflict,
    correct_procedural_link,
)
from app.matters.removal import (
    remove_matter_record,
)
from app.matters.response_deadlines import (
    OUTCOME_REFUSALS,
    StaleDeadline,
    answerable_submissions,
    change_response_deadline,
    resolve_response_deadline,
)
from app.matters.source_ownership import (
    SOURCE_OWNED_NOTICE,
)
from app.matters.stage_episodes import (
    offered_reopening_stages,
)
from app.matters.view_support import (
    NOTE_PREFIX,
    get_visible_matter,
)
from app.organisations.models import Organisation
from app.related_materials.selectors import related_materials_for
from app.workflow.follow_ups import FollowUpClosureUnconfirmed
from app.workflow.stage_guidance import stage_guidance_payload

FIELD_SERVICES = {
    "owner",
    "stage",
    "source_organisations",
    "received_date",
    "response_deadline",
    # `visibility` is deliberately absent, so this endpoint answers 404 for it.
    # The ordinary Teema UI does not ask who may see a Matter, and a field left
    # in this set would be an accepted POST parameter behind a control nobody
    # draws — which is exactly the shape the removal exists to close
    # (docs/adr/0096 §3).
    #
    # `track` and `addressee_organisation` joined it on 2026-09-20, with the
    # rail rows that posted to them. Removed from the *set*, not merely from
    # the templates: a branch left standing behind a control nobody is offered
    # is a working write path reachable by a crafted POST, and «the button is
    # gone» is not an answer to that. `update_field` 404s on a field it does
    # not name, so the two addresses are now simply not routes (docs/adr/0097
    # §3, §4).
    #
    # Nothing about the stored columns changed. The importers, the register
    # refresh and the cutover all still write both.
    "policy_area_other",
    "policy_areas",
}


def _named_answer(request: HttpRequest, matter: Matter, post: QueryDict) -> Any:
    """The sent opinion a deadline form named as the answer, if this reader may see it.

    Looked up among this Matter's sent opinions visible to the reader, so a
    crafted id names nothing; an unknown one is no answer rather than an error.
    """
    wanted = post.get("previous_submission") or ""
    if not wanted:
        return None
    return next(
        (item for item in answerable_submissions(matter, request.user) if str(item.pk) == wanted),
        None,
    )


def _posted_answer_day(post: QueryDict) -> Any:
    """«Millal vastus läks?» as `Muuda teemat` posted it, or ``None`` (FUNB-01).

    Read the way the header's form reads it (`EstonianDateField`), and refused
    in its words: only an *empty* box means today. Read for an answered request
    alone, so a day left behind under another outcome stops nothing.
    """
    from django.core.exceptions import ValidationError

    from app.core.widgets import EstonianDateField

    raw = post.get("previous_answered_on") or ""
    if not raw.strip() or post.get("previous_outcome") != ResponseDeadlineOutcome.ANSWERED:
        return None
    try:
        return EstonianDateField(required=False).clean(raw)
    except ValidationError as error:
        raise DomainError(" ".join(error.messages)) from error


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def matter_edit(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Muuda teemat` — the whole record, edited once.

    The inline controls in the header and the rail stay, and remain the right
    tool for changing one field. This page is for the other case: a Matter that
    was filed wrongly, where five facts are wrong at once and five separate
    inline saves is one job pretending to be five (Teema QA §2).

    **One transaction.** Either every field on the form is applied or none is.
    A half-saved correction is worse than a refused one: it leaves a record
    stating a combination of facts nobody chose, and a timeline claiming
    somebody chose it.

    **One service per field.** Nothing here writes a model attribute; every
    value goes through the named service that already owns that fact, so each
    change is audited exactly as it is when made inline, and a title change on
    an unchanged owner writes one event rather than thirteen — every service
    returns early when the value it was given is the value already there.

    The save itself — the transaction, the period and the order of those
    services — is the use case `workspace.edit_matter`; this view handles the
    two forms and the four ways the save can be refused (JARCH-001).
    """
    matter = get_visible_matter(request, pk)
    # `Menetluse link` is a Matter fact and is answered on this page, so it
    # rides in the same `<form>` element under its own prefix — exactly the
    # arrangement `Uus teema` uses, for the same reason: two form classes,
    # namespaced POST keys, and neither able to collide with a field name in the
    # other (docs/adr/0089 §13, docs/adr/0097 §5).
    link = _primary_procedural_link(matter)
    if request.method == "GET":
        form = MatterEditForm(
            initial={**edit_initial(matter), "base": page_base(matter, link)},
            matter=matter,
            viewer=request.user,
        )
        return render(
            request,
            "matters/matter_edit.html",
            _edit_context(request, matter, form, MatterLinkForm(link=link, prefix="menetlus")),
        )

    post: QueryDict = request.POST
    form = MatterEditForm(post, matter=matter, viewer=request.user)
    # Somebody else saved since this page was opened: what this person did not
    # touch is taken over from the record, and only what both changed comes
    # back as a question (`app.matters.edit_merge`, owner 22.12.2026).
    base = read_base(post.get("base"))
    revision = matter_revision_token(matter)
    if base is not None and post.get("revision") not in (None, "", revision):
        merged = merge_page(
            post=post, base=base, current=matter, link=link, form=form, revision=revision
        )
        post = merged.post
        form = MatterEditForm(post, matter=matter, viewer=request.user)
        if merged.both_changed:
            form.is_valid()
            changes = matter_edit_conflict_changes(
                current=matter, submitted=form.cleaned_data, only=merged.both_changed
            )
            form.add_error(None, MATTER_EDIT_CONFLICT)
            context = _edit_context(
                request, matter, form, MatterLinkForm(post, link=link, prefix="menetlus")
            )
            context["conflict_changes"] = changes
            return render(request, "matters/matter_edit.html", context, status=409)
    elif base is not None:
        # A link moves without moving the Teema's own revision.
        post = post.copy()
        merge_link(post, base=base, link=link)
    link_form = MatterLinkForm(post, link=link, prefix="menetlus")
    # Both, and `and` after both have run rather than short-circuiting: a page
    # refused for a wrong title must still come back with the address refusal
    # under the address box, and `is_valid()` is what fills `errors` at all.
    forms_valid = form.is_valid()
    forms_valid = link_form.is_valid() and forms_valid
    if not forms_valid:
        # The bound forms are re-rendered, so everything typed is still there.
        return render(
            request,
            "matters/matter_edit.html",
            _edit_context(request, matter, form, link_form),
            status=400,
        )

    data = form.cleaned_data
    try:
        # One use case, one transaction, one `Hetkeseis` period; the order of
        # the services it calls is its contract (`workspace.edit_matter`).
        workspace.edit_matter(
            matter=matter,
            actor=request.user,
            # Compared against the committed row first, so a copy of this page
            # filled before somebody else's save is refused (QA-002).
            expected_revision=data.get("revision") or None,
            title=data["title"],
            # «Tuntud ka kui»: ``None`` when the POST did not carry the box.
            aliases=data.get("aliases"),
            brief_summary=data.get("brief_summary") or "",
            owner=data.get("owner"),
            track=data.get("track", None),
            # `Menetlusliik` is on this page again (docs/adr/0254), resolved
            # against `Õigusakt` by the form. No tags or visibility: `Sildid`
            # and `Nähtavus` are off this page and `MatterEditForm`, so a
            # crafted value in this POST changes nothing (docs/adr/0096 §3,
            # docs/adr/0097 §2). Nor `addressee_organisation`: the use case
            # leaves it alone, so a register addressee survives (docs/adr/0097
            # §4).
            source_organisations=data.get("source_organisations"),
            sender_name=data.get("sender_name") or "",
            # `list(...)` rather than the queryset on both set-valued fields,
            # so an empty POST arrives as "none of them" — a decision somebody
            # made — and never as the sentinel that means "leave them alone"
            # (app/matters/service_support.py, `_UNSET`).
            legal_instruments=list(data.get("legal_instruments") or []),
            legal_instrument_other=data.get("legal_instrument_other") or "",
            received_date=data.get("received_date"),
            # The deadline asks what a changed date means, here as in the
            # header (`matters/partials/response_deadline_fields.html`): the
            # same request moved, or a new one replacing it with an outcome
            # chosen.
            response_deadline=data.get("response_deadline"),
            deadline_change=post.get("change", ""),
            previous_outcome=post.get("previous_outcome", ""),
            previous_submission=_named_answer(request, matter, post),
            previous_note=post.get("previous_note", ""),
            previous_answer_kind=post.get("previous_answer_kind", ""),
            previous_answered_on=(
                _posted_answer_day(post)
                if data.get("response_deadline") != matter.response_deadline
                else None
            ),
            policy_areas=list(data.get("policy_areas") or []),
            policy_area_other=data.get("policy_area_other") or "",
            stage=data.get("stage"),
            follow_ups_confirmed=data.get("confirm_follow_up_closure", False),
            # `Menetluse link` rides in the same `<form>` under its own prefix
            # and is saved inside the same transaction, just before the stage.
            # Looked up from this module at call time: it is the seam the
            # late-failure test replaces (tests/test_addressee_free_entry.py).
            save_procedural_link=lambda: _save_procedural_link(
                matter=matter, form=link_form, actor=request.user
            ),
        )
    except FollowUpClosureUnconfirmed as refusal:
        # Closing this file would end live work: the page comes back with
        # everything typed, the warning naming what, and the box that confirms
        # it beside `Hetkeseis` (docs/adr/0146 §8, docs/adr/0152).
        _mark_closure_refused(form, refusal)
        matter.refresh_from_db()
        response = render(
            request,
            "matters/matter_edit.html",
            _edit_context(request, matter, form, link_form),
            status=400,
        )
        _expose_closure_digest(response, refusal)
        return response
    except MatterEditConflict as conflict:
        # Somebody else changed this Matter between the page opening and this
        # save. Refused rather than applied, and the page comes back with every
        # value this person typed still in it, so the two versions are
        # reconciled by a person rather than by whoever pressed `Salvesta` last.
        #
        # The token is refreshed to the version the refusal was measured
        # against, so a second press — by somebody who has now read the other
        # side — saves against what is stored rather than bouncing forever.
        #
        # Caught before `DomainError`, which it subclasses: the generic handler
        # would answer 400 and lose the status this deserves.
        if base is not None:
            # Saved between the comparison above and this save's lock: compare
            # the same page again, against the record as it now stands.
            return cast(HttpResponse, matter_edit(request, pk))
        retry = post.copy()
        retry["revision"] = matter_revision_token(conflict.current)
        form = MatterEditForm(retry, matter=matter, viewer=request.user)
        form.is_valid()
        form.add_error(None, str(conflict))
        # What actually moved, stated beside the refusal. Without it the page
        # comes back showing this person's own stale values, and the only
        # obvious next action is to press `Salvesta` again — which is the
        # silent revert the guard exists to prevent, performed by hand.
        changes = matter_edit_conflict_changes(current=conflict.current, submitted=data)
        matter.refresh_from_db()
        context = _edit_context(request, matter, form, link_form)
        context["conflict_changes"] = changes
        return render(request, "matters/matter_edit.html", context, status=409)
    except ProceduralLinkConflict:
        # Somebody else corrected the same address between this page being
        # opened and being saved. Refused rather than overwritten, and the
        # refusal lands under the address box rather than at the top of a page
        # whose other twelve fields were fine — the rule `correct_procedural_link`
        # enforces and `procedural_links.html` reports on its own card.
        #
        # Caught *before* `DomainError`, which it subclasses: the generic
        # handler below would otherwise answer a stale-copy conflict with 400
        # and a non-field error, losing both the status and the place.
        #
        # Bound again on the link as it now stands, with the address stored now
        # stated beside the one typed: the second press is an informed decision.
        matter.refresh_from_db()
        link = _primary_procedural_link(matter)
        retry = post.copy()
        retry["menetlus-revision"] = link.revision_token if link is not None else ""
        retry["base"] = rebase_link(post.get("base"), link)
        form = MatterEditForm(retry, matter=matter, viewer=request.user)
        form.is_valid()
        typed = str(retry.get("menetlus-url") or "").strip()
        link_form = MatterLinkForm(retry, link=link, prefix="menetlus")
        link_form.is_valid()
        link_form.add_error("url", PROCEDURAL_LINK_CONFLICT_BOTH_SHOWN)
        context = _edit_context(request, matter, form, link_form)
        context["conflict_changes"] = [
            {
                "label": str(link_form.fields["url"].label),
                "current": link.url if link is not None else "—",
                "submitted": typed or "—",
            }
        ]
        return render(
            request,
            "matters/matter_edit.html",
            context,
            status=409,
        )
    except DomainError as error:
        form.add_error(None, str(error))
        matter.refresh_from_db()
        return render(
            request,
            "matters/matter_edit.html",
            _edit_context(request, matter, form, link_form),
            status=400,
        )

    messages.success(request, "Teema andmed on salvestatud.")
    return redirect("matters:matter_detail", pk=matter.pk)


@login_required
@business_write_required
@require_http_methods(["GET"])
def matter_edit_assisted(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Kontrolli dokumendist leitud andmeid` — the edit page, with suggestions.

    The same form as `matter_edit`, rendered once more with what the
    extraction system already read off this Matter's documents beside it: a
    proposed title, sender, deadline, Menetlusliik and Valdkonnad, each with
    the excerpt it came from, and the facts that have no field of their own —
    who wrote, from which address, under which reference.

    **A read.** This view accepts only GET and writes nothing: no Matter
    field, no Organisation, no taxonomy row, no audit event. A high-confidence
    suggestion may appear already filled into an *empty* control; it stays
    unsaved. The form posts to `matter_edit` exactly as it does from the plain
    edit page, so saving is the existing write path with the existing audit
    trail, and a refused save re-renders what the person typed without
    re-running the analysis over it (docs/adr/0060).

    **The same authorization, twice.** The Matter through `get_visible_matter`,
    and the documents — inside the analyser — through
    ``Document.objects.visible_to``, so a restricted annex on a normal Matter
    contributes no evidence to a reader who may not open it.

    That second gate changes nothing on *this* surface today, and the honest
    reading of it is worth writing down: the page is behind
    `business_write_required`, and the two roles that hold business write —
    SPECIALIST and DEPARTMENT_HEAD — are inside `ROLES_WITH_BUSINESS_READ`, so
    everybody who can open this page already reads every document on the Matter
    (docs/adr/0181). The gate is what keeps the surface correct the day a role
    may edit without reading, and `build_analysis_input` is tested through
    somebody who reads nothing.
    """
    matter = get_visible_matter(request, pk)
    analysis = analyse_matter(matter, request.user)
    current = CurrentValues.of(matter)
    initial, analysis = prefill_initial(analysis, base=edit_initial(matter), current=current)
    link = _primary_procedural_link(matter)
    initial["base"] = page_base(matter, link)
    suggested = analysis.fields.get(SuggestedField.SOURCE_ORGANISATIONS)
    suggested_senders = (
        list(
            Organisation.objects.filter(
                pk__in=[candidate.value for candidate in suggested.offered]
            ).order_by("name")
        )
        if suggested is not None and suggested.offered
        else []
    )
    form = MatterEditForm(
        initial=initial, matter=matter, viewer=request.user, suggested_senders=suggested_senders
    )
    context = _edit_context(
        request,
        matter,
        form,
        # Unbound, and the assisted review proposes nothing about it: the
        # extraction reads facts off a document, and where the proceeding lives
        # is not one of them. The block renders holding whatever the Matter
        # already has (app/matters/intake_suggestions).
        MatterLinkForm(link=link, prefix="menetlus"),
    )
    context["assisted"] = analysis
    return render(request, "matters/matter_edit.html", context)


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def matter_delete(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Kustuta teema` — a confirmation that asks, and a POST that does it.

    **A route of its own, not a second button on the edit form.** The question
    "should this record exist" is a different question from "are these facts
    right", and a destructive control inside the form that saves is one stray
    Enter away from the wrong submit. The GET renders the confirmation dialog;
    the POST removes the Teema. There is no third way in — `matters:matter_edit`
    cannot delete, whatever it is sent (docs/adr/0096 §4.3).

    **Who** (docs/adr/0165 §2, owner decision D6): only somebody holding the
    `matter.delete_permanently` capability — the department head by default, or
    a writer granted it by name. `business_write_required` turns away a READER,
    a technical ADMINISTRATOR and the shared-gate visitor first (404, as every
    business write does); a SPECIALIST without the grant is then a 403 on the GET
    and on a crafted POST alike, and the POST leaves an `ACCESS_REFUSED` trace.
    `get_visible_matter` stays the record-level gate, so a restricted Matter is a
    404 to somebody who may not see it.

    **GET writes nothing.** `plan_matter_deletion` is a read; its `digest` goes
    into the form, and the POST is refused unless the plan rebuilt under the row
    lock still has that digest — a confirmation drawn before a new file or
    opinion arrived is shown again, with the new counts, rather than honoured.
    A second POST of the same confirmation finds no live Matter and is a 404;
    nothing is deleted or audited twice.
    """
    if not may_delete_permanently(request.user):
        if request.method == "POST":
            record_refused_deletion(
                actor=request.user,
                matter_id=pk,
                ip_address=client_ip(request),
                user_agent=request.META.get("HTTP_USER_AGENT", ""),
            )
        raise PermissionDenied
    matter = get_visible_matter(request, pk)

    if request.method == "POST":
        try:
            permanently_delete_matter(
                matter=matter,
                actor=request.user,
                confirmation=request.POST.get("confirm_digest", ""),
                ip_address=client_ip(request),
                user_agent=request.META.get("HTTP_USER_AGENT", ""),
            )
        except DomainError as error:
            # The refusal, on the dialog that offered the button, with a fresh
            # plan behind it — a blocker that appeared, or new content that
            # makes the old confirmation stale, is exactly what this is for.
            stale = isinstance(error, DeletionConfirmationStale)
            return render(
                request,
                "matters/matter_delete.html",
                _delete_context(
                    matter,
                    plan_matter_deletion(matter),
                    error=DELETION_CONFIRMATION_STALE if stale else str(error),
                ),
                status=409 if stale else 400,
            )
        messages.success(request, "Teema kustutati.")
        # The register, never the Matter's own address: that URL answers 404
        # now, and redirecting a successful deletion to a 404 would read as a
        # failure (docs/adr/0096 §4.5).
        return redirect("matters:matter_list")

    return render(
        request, "matters/matter_delete.html", _delete_context(matter, plan_matter_deletion(matter))
    )


@login_required
@business_write_required
@require_http_methods(["GET"])
def matter_deletion_reasons(request: HttpRequest, pk: Any) -> HttpResponse:
    """Why this Teema cannot be deleted, for «Muuda teemat»'s danger zone (PERF-08).

    Loaded when the department head opens «Teema kustutamine» on a Teema the
    cheap offer withheld, so the edit page itself never walks the plan. The
    words are the plan's own refusals — the ones `matter_delete` prints — and
    the gate is that route's: the capability first, then the record.
    """
    if not may_delete_permanently(request.user):
        raise PermissionDenied
    matter = get_visible_matter(request, pk)
    return render(
        request,
        "matters/partials/deletion_reasons.html",
        {"matter": matter, "deletion_plan": plan_matter_deletion(matter)},
    )


def _delete_context(matter: Matter, plan: Any, error: str = "") -> dict[str, Any]:
    """What the confirmation dialog reads.

    The counts are named per business record rather than per table. A person
    deciding whether to destroy a file needs to know it holds four entries and
    two opinions — and how many of those went out, because a sent opinion's
    final evidence is otherwise immutable (docs/adr/0165 §3);
    `matters.MatterSourceOrganisation` is a join row and telling them about it
    would bury the sentence that matters.
    """
    labelled = [
        (label, plan.count_of(model))
        for label, model in DELETION_SUMMARY_ROWS
        if plan.count_of(model)
    ]
    return {
        "matter": matter,
        "plan": plan,
        "summary": labelled,
        "sent_opinions": plan.sent_opinions,
        "withdrawn_opinions": plan.withdrawn_opinions,
        "anchored_entries": plan.anchored_entries,
        "evidence_objects": len(plan.evidence_keys),
        "delete_error": error,
    }


#: What the confirmation page names, in the order it names them. A shortlist of
#: the records a lawyer would recognise, deliberately not the whole inventory:
#: the page's job is to make the size of the act legible, not to print a schema.
DELETION_SUMMARY_ROWS: tuple[tuple[str, str], ...] = (
    ("sissekannet", "matters.Entry"),
    ("järgmist tegevust", "workflow.NextAction"),
    ("kaasamist", "matters.MatterEngagement"),
    ("välist seisukohta", "matters.MatterExternalPosition"),
    # `märget`, not «menetluse arengut». The launcher calls this record a
    # `Märge` and has never called it anything else to a lawyer; the
    # confirmation screen for a destructive act is the last place to introduce
    # a second name for the thing being destroyed (QA-012).
    ("märget", "matters.MatterProceduralDevelopment"),
    ("ülevaadet või uudist", "matters.MatterWebsiteOverview"),
    ("arvamust", "submissions.Submission"),
    ("dokumenti", "documents.Document"),
)


def _primary_procedural_link(matter: Matter) -> Any:
    """The one `Menetluse link` `Muuda teemat` puts in a box, or `None`.

    Oldest first, so the address a Matter was filed with is the one the page
    offers to correct — and so the choice is stable across renders rather than
    depending on the order a query happened to come back in.

    A Matter carrying several keeps every one of them; the rest are read and
    corrected on the Teema page's `Menetluse lingid` card, which has held a
    `Paranda` per row since docs/adr/0089 §6.

    Never a removed one: `correct_procedural_link` refuses it, so a Teema whose
    first link had been taken off could not be saved here at all (22.12.2026).
    """
    return (
        matter.procedural_links.filter(removed_at__isnull=True).order_by("created_at", "pk").first()
    )


def _save_procedural_link(*, matter: Matter, form: Any, actor: Any) -> None:
    """Record, correct or remove this Matter's `Menetluse link`, or do nothing.

    Four cases, and the last is the ordinary one:

    * the Matter has a link and the form holds an address — a correction,
      through `correct_procedural_link` under the revision the page was drawn
      from, so a stale copy is refused rather than allowed to overwrite a newer
      one;
    * the Matter has a link and the box was emptied — the removal the rail's ×
      makes (`remove_matter_record`), under the same revision;
    * the Matter has none and somebody typed an address — a new row under
      `STORED_KIND`, as `Uus teema` filed one until 2026-10-12;
    * nobody answered the block — nothing at all. No row, no event, no empty
      record (docs/adr/0089 §7).

    Called inside `workspace.edit_matter`'s transaction (as its
    ``save_procedural_link`` step), so an address the service refuses takes the
    whole correction back with it. A page that saved twelve fields and
    then reported that the thirteenth was wrong would have left the record in a
    state nobody chose.
    """
    data = getattr(form, "cleaned_data", None) or {}
    url = (data.get("url") or "").strip()
    if form.link is not None:
        if not url:
            remove_matter_record(
                matter_id=matter.pk,
                kind_key="menetluslink",
                record_id=form.link.pk,
                actor=actor,
                expected_revision=data.get("revision") or "",
            )
            return
        correct_procedural_link(
            link=form.link,
            # The kind this row already carries, not `STORED_KIND`. A correction
            # of the address must not silently reclassify a link somebody
            # deliberately filed as `EIS` — the kind is stated on the Teema
            # page's own `Paranda`, which is the only control that offers the
            # vocabulary (docs/adr/0094 §3, docs/adr/0097 §5).
            kind=form.link.kind,
            url=url,
            # The name this row already carries, carried across unchanged.
            # `Muuda teemat` no longer asks `Nimetus`, and an absent box must
            # not read as «empty it»: a historical name is kept until somebody
            # corrects it deliberately through the row's own `Paranda`
            # (docs/adr/0130 §3).
            label=form.link.label,
            actor=actor,
            expected_revision=data.get("revision") or "",
        )
        return
    if form.wants_link:
        # The **workspace** wrapper, not `record_procedural_link` directly.
        #
        # Recording an address is new business content, and new business
        # content is refused on a closed Teema — a rule that lives in
        # `lock_open_matter_for_business_write` rather than in whether a page
        # drew a control, so that it holds against a POST from a tab that was
        # open before somebody else shut the file (R2-02).
        #
        # `Uus teema` no longer files an address of its own (2026-10-12); the
        # links a register candidate brings go through this same wrapper
        # (`register_watch.candidates._link_items`). This page is the one that
        # can be looking at a finished file. Correcting an existing address
        # stays direct, through `correct_procedural_link`, for the opposite
        # reason — closure has never meant that an address recorded wrongly
        # must stay wrong.
        workspace.add_matter_procedural_link(
            matter=matter,
            author=actor,
            kind=MatterLinkForm.STORED_KIND,
            url=url,
            label="",
        )


def _edit_context(
    request: HttpRequest, matter: Matter, form: Any, link_form: Any
) -> dict[str, Any]:
    return {
        "matter": matter,
        "form": form,
        "source_owned_notice": SOURCE_OWNED_NOTICE,
        # Under the name `procedural_link_create.html` reads, because it is the
        # same block: `Uus teema` and `Muuda teemat` draw one control from one
        # partial, which is what stops `Link` and `Nimetus` drifting apart
        # between the page somebody files from and the page they correct from
        # (docs/adr/0097 §1, §5).
        "procedural_link_form": link_form,
        # Named here rather than derived in the template: the page states, in
        # words, which facts about this Matter it will not let anybody change,
        # so their absence reads as a decision rather than as an omission
        # (Teema QA §2.2).
        "immutable_facts": _immutable_facts(matter),
        # What `initiative_after_edit` starts from, for the page's script: the
        # track as stored, and whether the stored instrument is «Koja ettepanek
        # või pöördumine» (docs/adr/0151, amendment of 2026-10-12).
        "koda_initiative": is_koda_initiative(matter),
        "holds_koda_proposal_instrument": names_koda_proposal(list(matter.legal_instruments.all())),
        # The `Õigusakt -> Hetkeseis` guidance, the matrix `Uus teema` reads
        # (docs/adr/0130, amendment of 2026-10-09, «Muuda teemat»).
        "stage_guidance": stage_guidance_payload(),
        # The sent opinions a changed deadline may name as its answer
        # (`matters/partials/response_deadline_fields.html`).
        "answerable_submissions": answerable_submissions(matter, request.user),
        # Whether the page may offer the assisted review at all: only a Matter
        # with material to read has anything to be read. The count is the
        # same scoped read the header makes for the Dokumendid tab.
        "has_documents": Document.objects.filter(matter=matter).visible_to(request.user).exists(),
        # **Whether deleting can succeed, from the deletion plan itself.**
        # Reaching this page is still the *permission* — `business_write_required`
        # plus `get_visible_matter` is the cohort that may delete (docs/adr/0096
        # §4.2) — but a file whose records keep their history for good cannot be
        # deleted by anybody, and offering `Kustuta teema` there only led to the
        # refusal page. The plan is the one `matter_delete` renders and
        # `delete_matter` rebuilds under the lock, so the page says what the route
        # will say; the route still re-checks every blocker (docs/adr/0120).
        #
        # **Only for somebody who may delete permanently** (docs/adr/0165): the
        # section is not drawn for anybody else, and the walk is not paid for.
        #
        # **Without walking the plan** (PERF-08): the offer asks the header's
        # `deletion_may_be_offered` — one statement — and a blocked Teema's
        # reasons, which only the plan can word, load when the head opens
        # «Teema kustutamine» (`matter_deletion_reasons`). The walk was most of
        # this GET: 122–133 statements for the department head in the audit.
        "may_delete": may_delete_permanently(request.user),
        "deletion_offered": (
            deletion_may_be_offered(matter) if may_delete_permanently(request.user) else False
        ),
    }


def _immutable_facts(matter: Matter) -> list[tuple[str, str]]:
    """What the edit page shows and refuses to edit.

    Provenance, not fields. Where a record came from is not somebody's to
    decide, and a page that simply omitted that would read as an oversight.

    **No ``display_reference``.** This panel was the last ordinary surface
    printing it, kept on the argument that here it was a labelled fact rather
    than an identity. Review rejected that: `Muuda teemat` is the ordinary
    application, not admin, import tooling or a diagnostic view, and the rule is
    about who is looking rather than about how the value is framed. The
    reference is unchanged system data — ``Matter.display_reference``,
    ``__str__``, exact search, the CSV export and the import tooling all still
    carry it — and no ordinary user is shown it (review of PR #72, §2).

    What stays is provenance a colleague can act on: which kind of record this
    is, and which source row it came from.
    """
    facts: list[tuple[str, str]] = [("Päritolu", matter.get_origin_display())]
    reference = matter.source_references.order_by("created_at").first()
    if reference is not None:
        where = reference.source_file_name or reference.source_system
        if reference.source_system == "LOVABLE":
            # A register table, not a worksheet: its "row" is the reference
            # number, which this panel deliberately never prints (docs/adr/0191).
            where = "Lovable"
        elif reference.source_row_number:
            where = f"{where}, rida {reference.source_row_number}"
        facts.append(("Algallikas", where))
    return facts


@login_required
@business_write_required
@require_http_methods(["POST"])
def update_field(request: HttpRequest, pk: Any, field: str) -> HttpResponse:
    """Inline header edits. One field, one service call, one re-render."""
    if field not in FIELD_SERVICES:
        raise Http404("Tundmatu väli.")

    matter = get_visible_matter(request, pk)
    surface = _FIELD_SURFACES.get(field, "matters/partials/header.html")
    # The Matter is handed to the form so the owner field accepts the owner
    # already on it. The header renders that owner as the selected option, and
    # without this the control would refuse the value it is displaying: pressing
    # Salvesta on a Matter held by a departed colleague, having changed nothing,
    # would answer "Vigane väärtus." (app/matters/matter_edit_forms.py).
    form = MatterFieldForm(request.POST, matter=matter)
    if not form.is_valid():
        context = _field_surface_context(request, matter, surface)
        context["field_error"] = "Vigane väärtus."
        if _reopens_on_refusal(field, matter):
            _reopen_header_editor(context, request, editor=field, error=_first_error(form, field))
        return render(request, surface, context, status=400)

    value = form.cleaned_data.get(field)
    was_open = matter.is_open
    try:
        with transaction.atomic():
            if field in GUARDED_MATTER_FIELDS:
                # The whole-value set editors check what they showed against
                # the locked row, and hold that lock through the write and its
                # search refresh (ENG-028, ENG-029). The token is the field's own
                # revision, rendered into the form beside the checkboxes.
                matter = guard_matter_field_revision(
                    matter=matter, field=field, expected=request.POST.get("revision")
                )
            if (
                field == "received_date"
                and not date_order.confirmed(request.POST)
                and date_order.deadline_precedes_received(
                    received=value, deadline=matter.response_deadline
                )
            ):
                # A `Saabus` after the stored `Arvamuse tähtaeg`: warned, and
                # saved only from the confirming button (docs/adr/0166 §4).
                raise date_order.DateOrderUnconfirmed()
            _apply_inline_field(request, matter, field, value, form)
    except date_order.DateOrderUnconfirmed as warning:
        matter.refresh_from_db()
        context = _field_surface_context(request, matter, surface)
        context["field_error"] = str(warning)
        context["date_order_confirm"] = _date_order_confirmation(request)
        return render(request, surface, context, status=400)
    except MatterFieldConflict as conflict:
        # Refused, with the surface re-rendered from what is stored now, so the
        # person sees the colleague's value where theirs would have gone and
        # decides again — rather than having silently reverted it. 409, which
        # the page swaps in like a validation answer (static/js/app.js).
        matter = conflict.current
        context = _field_surface_context(request, matter, surface)
        context["field_error"] = str(conflict)
        return render(request, surface, context, status=409)
    except FollowUpClosureUnconfirmed as refusal:
        # The stage would close a file with a pending `Arvamuse järelkontroll`:
        # the warning, and one button that posts the same stage again with the
        # confirmation (docs/adr/0146 §8). Read back first: the refused move was
        # rolled back, and the instance it was tried on must not show the
        # header a stage that was never saved.
        matter.refresh_from_db()
        context = _field_surface_context(request, matter, surface)
        context["field_error"] = str(refusal)
        context["follow_up_closure_stage"] = getattr(value, "pk", value)
        context["follow_up_closure_label"] = refusal.label
        # The one button posts back the digest of what this warning counted
        # (docs/adr/0152 §7).
        context["follow_up_closure_digest"] = refusal.digest
        response = render(request, surface, context, status=400)
        _expose_closure_digest(response, refusal)
        return response
    except DomainError as error:
        matter.refresh_from_db()
        context = _field_surface_context(request, matter, surface)
        context["field_error"] = str(error)
        if _reopens_on_refusal(field, matter):
            _reopen_header_editor(context, request, editor=field, error=str(error))
        return render(request, surface, context, status=400)

    matter.refresh_from_db()
    if field == "stage" and matter.is_open and not _without_column(request):
        # **A stage change is not a header-only fact.** `Tegevused` groups the
        # chronology by `Hetkeseis` period and marks the current one, and
        # `Menetluse kulg` and the offered next stages read the same stage; a
        # swap of `#teema-pais` alone left the old period standing as current
        # until a reload (QA-BROWSER-02). So the answer is the one a column
        # save gives — the column, with the header out of band — retargeted at
        # the column, which is also what lets the page carry any draft typed
        # there across the swap (static/js/app.js `keepDrafts`). `Dokumendid`
        # has no column and keeps the header-only answer below; a stage that
        # closed the Matter reloads the page instead.
        response = _render_overview(request, matter, header_out_of_band=True)
        response["HX-Retarget"] = "#teema-vaade"
        response["HX-Reswap"] = "outerHTML"
        return response
    # Each field re-renders the surface it lives on. `Muu valdkond` sits in the
    # facts rail rather than the header strip, and swapping the header for it
    # would leave the value on screen unchanged while claiming it had saved.
    response = render(request, surface, _field_surface_context(request, matter, surface))
    if was_open and not matter.is_open:
        # «Jõustunud» or «Rohkem ei tegele» chosen here closed the Matter
        # (docs/adr/0131 §10). The banner, the workspace and `Teema käik` all
        # change, and none of them is the header — so the whole page is
        # reloaded rather than three fragments guessed at.
        response["HX-Refresh"] = "true"
    return response


@login_required
@business_write_required
@require_http_methods(["POST"])
def response_deadline_view(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Arvamuse tähtaeg` in the header: save a date, or end the current one.

    A date that changes an existing deadline asks what it means — the same
    request moved, or a new request that replaces it — and a replaced one ends
    with the outcome the person chose. `Lõpeta tähtaeg` ends it as answered
    (naming a sent `Koja arvamus` or saying where it was answered), declined or
    withdrawn. Both answer with the whole column and the header, because the
    deadline is read by the header, `PRAEGUNE TEGEVUS`, `Menetluse kulg` and the
    rail's history at once (`app/matters/response_deadlines.py`).
    """
    matter = get_visible_matter(request, pk)
    form = ResponseDeadlineForm(
        request.POST, matter=matter, submissions=answerable_submissions(matter, request.user)
    )
    if not form.is_valid():
        context = _header_context(request, matter)
        context["field_error"] = "Vigane väärtus."
        _reopen_header_editor(
            context, request, editor="response_deadline", error=_first_error(form)
        )
        return render(request, "matters/partials/header.html", context, status=400)
    data = form.cleaned_data
    if (
        data["tegevus"] != "lopeta"
        and not date_order.confirmed(request.POST)
        and date_order.deadline_precedes_received(
            received=matter.received_date, deadline=data.get("response_deadline")
        )
    ):
        # An `Arvamuse tähtaeg` before the stored `Saabus`: warned, and saved
        # only from the confirming button, which re-posts this same form
        # (docs/adr/0166 §4). Nothing was written.
        context = _header_context(request, matter)
        context["field_error"] = date_order.DEADLINE_BEFORE_RECEIVED
        context["date_order_confirm"] = _date_order_confirmation(request)
        return render(request, "matters/partials/header.html", context, status=400)
    try:
        if data["tegevus"] == "lopeta":
            resolve_response_deadline(
                matter=matter,
                outcome=data.get("previous_outcome") or "",
                actor=request.user,
                submission=data.get("previous_submission"),
                note=data.get("previous_note") or "",
                expected_revision=data.get("revision") or None,
                # Asked on the form, so a string: «Vastatud» without a named
                # opinion is refused until written or oral is chosen (FUNB-01).
                answer_kind=data.get("previous_answer_kind") or "",
                answered_on=data.get("previous_answered_on"),
            )
        else:
            change_response_deadline(
                matter=matter,
                deadline=data.get("response_deadline"),
                actor=request.user,
                change=data.get("change") or "",
                previous_outcome=data.get("previous_outcome") or "",
                previous_submission=data.get("previous_submission"),
                previous_note=data.get("previous_note") or "",
                expected_revision=data.get("revision") or None,
                previous_answer_kind=data.get("previous_answer_kind") or "",
                previous_answered_on=data.get("previous_answered_on"),
            )
    except StaleDeadline as error:
        # The deadline moved under this form. Redrawn from what is stored, the
        # editor closed and nothing posted echoed: reopening it with the choices
        # made about the old deadline, under a fresh revision, would let one more
        # click apply them to a deadline this person never saw.
        matter.refresh_from_db()
        context = _header_context(request, matter)
        context["field_error"] = str(error)
        return render(request, "matters/partials/header.html", context, status=400)
    except DomainError as error:
        matter.refresh_from_db()
        context = _header_context(request, matter)
        context["field_error"] = str(error)
        _reopen_header_editor(
            context,
            request,
            editor="response_deadline",
            error=str(error),
            about="outcome" if str(error) in OUTCOME_REFUSALS else "date",
        )
        return render(request, "matters/partials/header.html", context, status=400)
    matter.refresh_from_db()
    if _without_column(request):
        # The header is shared by every tab, and neither `Dokumendid` nor
        # `Registritest` has the Teema column to answer into: there the header
        # alone is the answer.
        return render(request, "matters/partials/header.html", _header_context(request, matter))
    response = _render_overview(request, matter, header_out_of_band=True)
    response["HX-Retarget"] = "#teema-vaade"
    response["HX-Reswap"] = "outerHTML"
    return response


#: `update_field` fields whose header editor reopens on a refusal (E-04).
#:
#: A refusal used to redraw the header from the stored values: the editor
#: closed, the typed date reverted, and the message stood detached above a band
#: that no longer showed what it was about. These editors come back open, with
#: what was posted and the reason beside the field, so correcting the one thing
#: refused is one more Salvesta rather than retyping everything. A conflict
#: (409) still redraws from what is stored — there the stored value is the news.
_REOPENED_ON_REFUSAL = frozenset({"received_date"})


def _reopens_on_refusal(field: str, matter: Matter) -> bool:
    """Whether ``field``'s header editor is drawn, and so can carry the refusal.

    `Saabus` is not drawn on a Chamber initiative that holds no date
    (docs/adr/0151 §3): there the refusal stays in the banner, or nobody would
    see it.
    """
    if field not in _REOPENED_ON_REFUSAL:
        return False
    if field == "received_date":
        return not is_koda_initiative(matter) or matter.received_date is not None
    return True


def _first_error(form: Any, field: str | None = None) -> str:
    """The form's own words for what it refused, or the generic refusal."""
    errors = form.errors.get(field, []) if field else [e for v in form.errors.values() for e in v]
    return str(errors[0]) if errors else "Vigane väärtus."


def _reopen_header_editor(
    context: dict[str, Any],
    request: HttpRequest,
    *,
    editor: str,
    error: str,
    about: str = "date",
) -> None:
    """Draw ``editor`` open again, filled with what was posted, the error beside it.

    `templates/matters/partials/header.html` reads ``reopen``: the editor named
    here renders ``<details open>`` with ``reopen.values`` (the POST) in its
    controls — the date, and for `Arvamuse tähtaeg` the change, outcome,
    opinion and note too — and the reason inside the form instead of the
    detached banner above the band. ``about`` names the control the reason is
    about: ``"date"``, or ``"outcome"`` for a refusal of «Mis sai tähtajast»,
    which then carries the error and ``aria-invalid`` instead of the date box.
    """
    context["reopen"] = {"editor": editor, "error": error, "values": request.POST, "about": about}


def _apply_inline_field(
    request: HttpRequest, matter: Matter, field: str, value: Any, form: Any
) -> None:
    """The one service call an inline header or rail field stands for."""
    if field == "owner":
        assign_matter(matter=matter, owner=value, actor=request.user)
    elif field == "stage":
        change_stage(
            matter=matter,
            stage=value,
            actor=request.user,
            follow_ups_confirmed=form.cleaned_data.get("confirm_follow_up_closure", False),
        )
    elif field == "source_organisations":
        # `list(...)` rather than the queryset, so an empty POST arrives as
        # `[]` — "clear every sender" — and never as the `_UNSET` that means
        # "leave them alone" (Agent-E brief 20, 34).
        #
        # Wrapped, because two writes have to survive or fail together: a
        # typed name may create an institution, and `set_organisations`
        # refusing afterwards must not leave it in the catalogue. Every
        # other branch here is one service call and already atomic in
        # itself (docs/adr/0063).
        with transaction.atomic():
            set_organisations(
                matter=matter,
                source_organisations=resolve_source_organisations(
                    chosen=list(value or []),
                    typed_name=form.cleaned_data.get("sender_name") or "",
                ),
                actor=request.user,
            )
    elif field == "received_date":
        set_matter_dates(matter=matter, received_date=value, actor=request.user)
    elif field == "response_deadline":
        # A deadline set where there is none is a new request; changing or
        # clearing one asks what it means, which is `response_deadline_view`'s
        # form. This door only ever gives a first one or none.
        change_response_deadline(matter=matter, deadline=value, actor=request.user)
    elif field == "policy_area_other":
        set_policy_area_other(matter=matter, value=value or "", actor=request.user)
    elif field == "policy_areas":
        # `list(...)` rather than the queryset, for the same reason the
        # sender set uses one: an empty POST means "none of them", which is
        # a decision somebody made, not a field they left alone.
        set_policy_areas(matter=matter, policy_areas=list(value or []), actor=request.user)


def _field_surface_context(request: HttpRequest, matter: Matter, surface: str) -> dict[str, Any]:
    """The context an inline field's surface re-renders with.

    The rail carries «Seotud materjalid», which `_header_context` does not read:
    without it a Saatja save redrew the rail with the whole section gone until
    the next load, and its earlier stages with it (docs/adr/0209).
    """
    context = _header_context(request, matter)
    if surface == "matters/partials/rail.html":
        context["related_materials"] = related_materials_for(matter, request.user)
    return context


#: Fields whose control is not in the header band. `_header_context` already
#: carries everything the rail reads, so one context serves both.
#:
#: The redesign moved four of them: Menetlusliik, Saatja, Kellele and Saabus
#: are looked-up facts rather than glance facts, so they are edited in the rail
#: where they are now shown. Swapping the header for one of them would leave the
#: value on screen unchanged while claiming it had saved (Teema redesign §22.1).
_FIELD_SURFACES = {
    # **`policy_area_other` renders the header now.** It is read in the
    # `Valdkond` slot beside the canonical areas — the filing decision and the
    # words qualifying it are one answer and belong in one place — so a save
    # that swapped the rail would leave the value on screen unchanged while
    # claiming it had saved, which is the exact failure this mapping exists to
    # prevent (post-QA R2-07, `templates/matters/partials/header.html`).
    "policy_area_other": "matters/partials/header.html",
    "source_organisations": "matters/partials/rail.html",
    # **`received_date` renders the header now.** It moved into the metaline
    # with the approved target, so the surface it re-renders has to move with
    # it — a control that swaps `#teema-pais` with the rail replaces the header
    # band with a rail and the value it just wrote disappears
    # (docs/adr/0074 §2, templates/matters/partials/header.html).
}


@login_required
@business_write_required
@require_http_methods(["POST"])
def update_summary(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Lühikokkuvõte`, edited in place under the meta line.

    Its own endpoint rather than another `update_field` case: the summary is a
    paragraph rather than a value on the facts strip, it has its own form and
    its own audit event, and it re-renders the header band it sits in.
    """
    matter = get_visible_matter(request, pk)
    form = BriefSummaryForm(request.POST)
    if not form.is_valid():
        context = _header_context(request, matter)
        context["summary_form"] = form
        context["field_error"] = "Vigane väärtus."
        return render(request, "matters/partials/header.html", context, status=400)

    try:
        with transaction.atomic():
            # The summary this form was opened on, checked against the locked
            # row: a stale tab must not replace a colleague's newer paragraph
            # with an edit of the older one (ENG-028).
            matter = guard_matter_field_revision(
                matter=matter, field="brief_summary", expected=request.POST.get("revision")
            )
            set_brief_summary(
                matter=matter,
                value=form.cleaned_data.get("brief_summary") or "",
                actor=request.user,
            )
    except MatterFieldConflict as conflict:
        # The paragraph above the box shows what is stored now; the box keeps
        # what this person typed, and the token moves to the stored version so
        # that pressing Salvesta again — having read both — is a decision
        # rather than another refusal. Nothing they wrote is thrown away.
        matter = conflict.current
        context = _header_context(request, matter)
        context["summary_form"] = form
        context["summary_revision"] = matter_field_revision(matter, "brief_summary")
        context["summary_open"] = True
        context["field_error"] = str(conflict)
        return render(request, "matters/partials/header.html", context, status=409)
    matter.refresh_from_db()
    context = _header_context(request, matter)
    context["summary_form"] = BriefSummaryForm(initial={"brief_summary": matter.brief_summary})
    return render(request, "matters/partials/header.html", context)


@login_required
@business_write_required
@require_http_methods(["POST"])
def save_note(request: HttpRequest, pk: Any) -> HttpResponse:
    """Autosave the private `Märkmed` draft, and say when it landed.

    **The textarea is never swapped.** The person is mid-sentence, and replacing
    the box they are typing into would move their cursor. What comes back is the
    hint beside it — `Salvestatud 14:16` — which is the approved target's whole
    feedback for this control now that it has no save button
    (TEEMA_TARGET_SPEC §G.4, docs/adr/0074 §18).

    It used to answer 204 and swap nothing, on the reasoning that there was
    nothing to show. There was, and the target names it: a box that saves
    silently and has no button is a box a person cannot tell has saved.

    A refusal still answers 400 and htmx still swaps nothing on it, so a failed
    save leaves the previous time in place rather than claiming one that did not
    happen. The note is still private, still one row per author, and still
    writes no `ChangeEvent` (app/matters/matter_edit_services.py).
    """
    matter = get_visible_matter(request, pk)
    form = PersonalNoteForm(request.POST, prefix=NOTE_PREFIX)
    if not form.is_valid():
        return HttpResponse(status=400)
    try:
        record = save_personal_note(
            matter=matter,
            author=request.user,
            body=form.cleaned_data.get("body") or "",
            expected_revision=form.cleaned_data.get("revision") or "",
            # What this page sent earlier and has had no answer to, if anything
            # (static/js/app.js, `autosaveUnanswered`).
            sent_before=request.POST.getlist(f"{NOTE_PREFIX}-sent"),
        )
    except PersonalNoteConflict as conflict:
        return _note_conflict(request, conflict)
    except DomainError:
        return HttpResponse(status=400)
    return render(
        request,
        "matters/partials/note_saved.html",
        {
            "note_saved_at": record.updated_at,
            "note_revision": personal_note_revision(record),
            # The hidden field's own name and id, so the out-of-band swap that
            # moves the token forward addresses the element the form rendered
            # rather than a spelling of the prefix copied into a template.
            "note_revision_name": f"{NOTE_PREFIX}-revision",
            "note_revision_id": f"id_{NOTE_PREFIX}-revision",
        },
    )


def _note_conflict(request: HttpRequest, conflict: PersonalNoteConflict) -> HttpResponse:
    """Somebody else's newer note, and the one this tab could not save.

    **409, and nothing was written.** The status is the honest one for a
    conflict, and `app.js`'s `htmx:beforeSwap` allows it through so that the
    answer is actually shown — dropping it would leave the box looking as though
    the autosave had worked.

    What comes back is deliberately *not* the textarea. The person's own words
    stay exactly where they are, cursor included; what arrives is the hint slot
    carrying the sentence, and, out of band, the newer version to read. The
    hidden revision is **not** updated: adopting the newer token here would be
    this view deciding that the next keystroke may overwrite what the other tab
    saved, which is the defect with one more step in it (QA-09).
    """
    return render(
        request,
        "matters/partials/note_conflict.html",
        {
            "note_conflict": str(conflict),
            "note_server_body": conflict.current.body,
            "note_server_saved_at": conflict.current.pk and conflict.current.updated_at,
        },
        status=409,
    )


@login_required
@business_write_required
@require_http_methods(["POST"])
def add_working_document(request: HttpRequest, pk: Any) -> HttpResponse:
    """Reference a living SharePoint file from the Dokumendid tab."""
    matter = get_visible_matter(request, pk)
    form = WorkingDocumentForm(request.POST)
    if form.is_valid():
        try:
            link_working_document(
                matter=matter,
                title=form.cleaned_data["title"],
                web_url=form.cleaned_data["web_url"],
                site_path=form.cleaned_data.get("site_path") or "",
                created_by=request.user,
                # One drawn form, one reference (`spend_document_form`).
                once_token=_posted_once_token(request),
            )
            messages.success(request, "Töödokumendi viide on lisatud.")
        except DocumentFormAlreadySaved as replay:
            messages.info(request, str(replay))
        except DomainError as error:
            messages.error(request, str(error))
    else:
        messages.error(request, "Kontrolli töödokumendi nime ja aadressi.")
    return redirect("matters:matter_documents", pk=matter.pk)


@login_required
@business_write_required
@require_http_methods(["POST"])
def reopen(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Ava uuesti» — the closed Matter becomes current work again, in the stage named.

    One act (`reopen_matter_into_stage`): the terminal period ends, the named
    stage's period begins and the closure is cleared, so the file is never open
    while still reading «Jõustunud» (docs/adr/0131 §12).
    """
    matter = get_visible_matter(request, pk)
    form = ReopenForm(request.POST, offered=offered_reopening_stages(matter))
    if not form.is_valid():
        messages.error(
            request, " ".join(str(e) for e in form.errors.get("stage", [])) or REOPEN_NEEDS_A_STAGE
        )
        return redirect("matters:matter_detail", pk=matter.pk)
    try:
        reopen_matter_into_stage(
            matter=matter,
            stage=form.cleaned_data["stage"],
            actor=request.user,
            keep_response_deadline=bool(form.cleaned_data.get("keep_response_deadline")),
        )
        messages.success(request, "Teema on taasavatud.")
    except DomainError as error:
        messages.error(request, str(error))
    return redirect("matters:matter_detail", pk=matter.pk)


@login_required
@business_write_required
@require_http_methods(["POST"])
def closure_hold_release(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Sulge teema ja tühista pooleli töö» on a closure Lovable made that is held
    for Juristid-only work (TL-02, docs/adr/0213 §10.13).

    The Teema's owner confirms the counts the banner showed; the confirming box
    posts their digest back, and `release_closure_hold` reads the latest
    reading and the work again under the Matter's lock: a hold that cleared,
    or Lovable reopening, changes nothing; work that changed is refused with
    the renewed counts."""
    from app.legacy_import.lovable_closure_hold import release_closure_hold

    matter = get_visible_matter(request, pk)
    try:
        result = release_closure_hold(
            matter=matter, actor=request.user, confirmed=request.POST.get("kinnitus", "")
        )
    except DomainError as error:
        messages.error(request, str(error))
        return redirect("matters:matter_detail", pk=matter.pk)
    (messages.success if result.closed else messages.info)(request, result.message)
    return redirect("matters:matter_detail", pk=matter.pk)
