"""The work surfaces: Minu töö, Saabunud, Teemad and the Matter page.

Views resolve authorization, parse input through a form, call one service
function and render. They contain no workflow rules.

Two conventions worth knowing:

* Every Matter lookup goes through :func:`get_visible_matter`, which raises 404
  rather than 403 for a Matter the user may not see. A 403 would confirm the
  record exists, which is itself a disclosure on a restricted file.
* HTMX fragments re-render the whole surface they belong to rather than patching
  pieces. One render from one query set cannot disagree with itself, which is
  what keeps `Järgmiseks` and the timeline consistent after a composer save.
"""

from __future__ import annotations

import dataclasses
import functools
import unicodedata
import uuid
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any, cast

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Page, Paginator
from django.db import transaction
from django.db.models import Count, F, Q, prefetch_related_objects
from django.db.models.functions import ExtractYear
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
    QueryDict,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.text import Truncator
from django.views.decorators.http import require_GET, require_http_methods, require_safe

from app.accounts.models import User
from app.accounts.naming import disambiguated_names
from app.accounts.selectors import (
    assignable_business_users,
    assignable_including,
    is_person_identifier,
    named_owner_in,
    owner_filter_choices,
)
from app.ai_helpers import teema as ai_teema
from app.ai_helpers.enums import Helper
from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.audit.provenance import source_actor_label
from app.audit.visibility import (
    READER_LINE_EVENT_TYPES,
    change_log_event_types,
    scope_change_events,
)
from app.core.authorization import (
    distinct_if_fans_out,
    may_assign_work,
    may_write_business_content,
)
from app.core.client_ip import client_ip
from app.core.dates import (
    add_months,
    format_estonian_date,
    parse_flexible_date,
    short_day_month,
    weekday_letter,
)
from app.core.decorators import business_write_required
from app.core.enums import Visibility
from app.core.errors import DomainError
from app.core.middleware import is_htmx
from app.core.request_params import bounded_int, digits_or_none, safe_local_path
from app.core.text import folded_contains
from app.documents import pending as pending_uploads
from app.documents.enums import DocumentRole, ExtractionState
from app.documents.filenames import NFC
from app.documents.models import Document
from app.documents.pending import human_size
from app.documents.services import (
    DocumentFormAlreadySaved,
    link_working_document,
    offered_document_roles,
)
from app.documents.uploads import check_upload_batch
from app.intelligence import commencements
from app.intelligence.selectors import (
    VISIBLE_VICTORY_STATUS,
    matter_intelligence,
)
from app.intelligence.selectors import work_victory_years as victory_years
from app.legacy_import.lovable_errors import error_lines as lovable_error_lines
from app.legacy_import.register_display import (
    register_facts_for,
    snapshot_label,
    source_instruction_for,
    source_instructions_for,
)
from app.matters import (
    date_order,
    department_dashboard,
    duplicate_intake,
    intake_staging,
    legal_process,
    presence,
    rail_events,
    register_columns,
    register_filters,
    register_selection,
    saved_views,
    selectors,
    step_launch,
    timeline_links,
    work_items,
    workspace,
)
from app.matters import person_work as person_workspace
from app.matters.change_lines import word_for_reader
from app.matters.current_work import chronological_rows
from app.matters.deletion import (
    DELETION_CONFIRMATION_STALE,
    DeletionConfirmationStale,
    deletion_may_be_offered,
    may_delete_permanently,
    permanently_delete_matter,
    plan_matter_deletion,
    record_refused_deletion,
)
from app.matters.department_dashboard import SeisFigure
from app.matters.document_context import related_records
from app.matters.edit_merge import merge_link, merge_page, page_base, read_base
from app.matters.entry_enums import EntryKind
from app.matters.enums import (
    MatterDataClass,
    MatterOrigin,
    RecordMode,
)
from app.matters.episode_timeline import (
    GROUPED_WINDOW,
    is_period_boundary,
    matter_episode_timeline,
)
from app.matters.follow_up_restart import restart_offers
from app.matters.forms import (
    ENGAGEMENT_UNCHANGED,
    FOLLOW_UP_CLOSURE_FIELD,
    BriefSummaryForm,
    CompactClosureForm,
    CompactEffectiveDateForm,
    CompactEngagementForm,
    CompactImportantDateForm,
    CompactMeetingForm,
    CompactOtherForm,
    CompactResponseDeadlineForm,
    CompactWebsiteOverviewForm,
    CompactWorkVictoryForm,
    CompleteCurrentActionForm,
    CompletePlannedActionForm,
    DatedEntryEditForm,
    DevelopmentEvidenceForm,
    EngagementEvidenceForm,
    EngagementFeedbackForm,
    EngagementForm,
    EngagementWaitForm,
    EntryEditForm,
    ExternalPositionEditForm,
    ExternalPositionEvidenceForm,
    FeedbackForm,
    FollowUpCheckForm,
    FollowUpDateForm,
    FollowUpRestartForm,
    IncomingIntakeForm,
    KodaOpinionForm,
    MatterCreateForm,
    MatterEditForm,
    MatterFieldForm,
    MatterLinkForm,
    NextActionForm,
    OtherEntryEditForm,
    PersonalNoteForm,
    PlannedActionForm,
    PlanRevisionForm,
    ProceduralDevelopmentEditForm,
    ProceduralLinkEditForm,
    RailStepDateForm,
    ReopenForm,
    ResponseDeadlineForm,
    ReviewActionForm,
    StartPlanStepForm,
    TimelineStepsForm,
    WebsiteOverviewLinkForm,
    WorkingDocumentForm,
    development_period_initial,
    edit_initial,
    external_position_period_initial,
    matter_edit_conflict_changes,
    period_initial,
    read_organisation_choices,
)
from app.matters.initiative import (
    KODA_INITIATIVE_LABEL,
    is_koda_initiative,
    names_koda_proposal,
)
from app.matters.intake import (
    CreateFormAlreadySubmitted,
    IncomingFormAlreadySubmitted,
    check_incoming_batch,
    create_from_form,
    named_addressees,
    read_incoming_files,
    register_incoming,
)
from app.matters.intake_suggestions import (
    CurrentValues,
    SuggestedField,
    analyse_intake,
    analyse_matter,
    create_form_suggestions_offered,
    prefill_controls,
    prefill_initial,
)
from app.matters.legal_process import (
    KODA_STOPPED_LABEL,
    legal_process_rail,
    matter_rail,
    without_unused_start,
)
from app.matters.models import (
    WEBSITE_OVERVIEW_TITLE_MAX_LENGTH,
    Entry,
    Matter,
    MatterAssignmentNotice,
    MatterEngagement,
    MatterExternalPosition,
    MatterProceduralDevelopment,
    MatterProceduralLink,
    MatterWebsiteOverview,
)
from app.matters.my_work import (
    HORIZON_PARAM,
    VIEW_PARAM,
    build_my_work,
    horizon_from,
    view_from,
)
from app.matters.next_step import upcoming_milestone
from app.matters.plan_view import Recommendation, recommendation_for
from app.matters.process_timeline import process_steps
from app.matters.publication_kind import classify_publication_url, overview_fulfils_step
from app.matters.removal import (
    RecordRemovalConflict,
    kind_for,
    remove_matter_record,
)
from app.matters.response_deadlines import (
    OUTCOME_REFUSALS,
    StaleDeadline,
    answerable_submissions,
    change_response_deadline,
    deadline_revision,
    ended_deadlines,
    linkable_answers,
    request_response_deadline,
    resolve_response_deadline,
)
from app.matters.return_link import results_return_url
from app.matters.services import (
    GUARDED_MATTER_FIELDS,
    MATTER_EDIT_CONFLICT,
    REOPEN_NEEDS_A_STAGE,
    EngagementEditConflict,
    EntryEditConflict,
    ExternalPositionConflict,
    MatterEditConflict,
    MatterFieldConflict,
    PersonalNoteConflict,
    ProceduralDevelopmentConflict,
    ProceduralLinkConflict,
    TimelineStepsConflict,
    WebsiteOverviewConflict,
    acknowledge_assignment_notice,
    assign_matter,
    change_stage,
    correct_engagement,
    correct_external_position,
    correct_procedural_development,
    correct_procedural_link,
    edit_entry,
    engagement_revision_token,
    entry_revision_token,
    guard_matter_field_revision,
    matter_field_revision,
    matter_field_revisions,
    matter_revision_token,
    open_engagement_feedback_wait,
    personal_note_record,
    personal_note_revision,
    reopen_matter_into_stage,
    resolve_addressee,
    resolve_source_organisations,
    save_personal_note,
    set_brief_summary,
    set_matter_dates,
    set_organisations,
    set_policy_area_other,
    set_policy_areas,
    set_rail_step_date,
    set_timeline_steps,
    timeline_steps_revision_token,
)
from app.matters.source_ownership import (
    SOURCE_OWNED_NOTICE,
    lovable_commencement_ids,
    ownership,
)
from app.matters.stage_episodes import (
    episodes_of,
    offered_next_stages,
    offered_reopening_stages,
)
from app.matters.timeline import (
    TIMELINE_FILTER_ALL,
    TIMELINE_FILTERS,
    attach_round_positions,
    development_milestone,
    engagement_milestone,
    entry_completes_a_step,
    entry_opening,
    entry_plain_text,
    external_position_milestone,
    matter_timeline,
)
from app.organisations.models import Organisation
from app.related_materials.selectors import related_materials_for
from app.related_materials.views import LINK_ON_CREATE_CHOSEN_FIELD, LINK_ON_CREATE_FIELD
from app.search import services as search_services
from app.submissions import embedded as opinions
from app.submissions.forms import (
    REGISTER_PREFIX,
    MarkSentForm,
    RegisterSentOpinionForm,
    SentOpinionEditForm,
)
from app.submissions.opinions import (
    OPINION_ROLE_FILTER,
    open_drafts,
    opinion_document_ids,
    opinion_rail,
    opinions_url,
    sent_submission_by_document,
    unregistered_opinion_documents,
)
from app.taxonomy.legal_instruments import OTHER_LEGAL_INSTRUMENT_KEYS
from app.taxonomy.models import LegalInstrumentType, PolicyArea
from app.taxonomy.vocabulary import selectable_policy_areas
from app.workflow import plan as work_plan
from app.workflow.consistency import current_work_alerts
from app.workflow.enums import DatePrecision, PlanStepOperation, Track
from app.workflow.follow_ups import FOLLOW_UP_CHANGED, FollowUpClosureUnconfirmed, pending_checks
from app.workflow.models import MatterPlanStep, NextAction, StageVocabulary
from app.workflow.selectors import stages_including
from app.workflow.services import acknowledge_review
from app.workflow.stage_guidance import stage_guidance_payload

#: `TWO_FIRST_STEPS_REFUSAL` stood here, and is retired with the question that
#: needed it.
#:
#: `Uus teema` used to offer two ways to give a Matter its first step — a
#: free-text `Järgmiseks` panel and a `Koostan arvamuse` date — and a Matter has
#: one open `NextAction`, so only one of the two could become it. Dropping either
#: silently would have left somebody who answered both with one of their two
#: facts missing and nothing said about it, so the save was refused and named the
#: choice (docs/adr/0091 §1.3).
#:
#: `Järgmiseks` is off the creation page altogether and `Arvamuse tähtaeg` is the
#: one date it asks, so there is no second answer left to collide with and
#: nothing for the sentence to say (docs/adr/0094 §5, §6). The rule underneath is
#: untouched and still enforced where it always was, in the database:
#: `workflow_one_open_action_per_matter`.

#: How many register rows a page holds, and the sizes a reader may choose
#: instead. Twelve by default: the v2 design puts the Arvamused section under
#: the register, and twenty-five rows made a reader scroll past the whole
#: register to find out that the page had a second half (02-EKRAANID §C).
#:
#: `koik` is a real option and is bounded rather than unlimited — a register of
#: two and a half thousand rows rendered in one response is a page nobody waits
#: for, and the bound is high enough that «kõik» means it for every filtered
#: view anybody actually opens.
PAGE_SIZE = 12
PAGE_SIZE_PARAM = "kaupa"
PAGE_SIZE_CHOICES: tuple[int, ...] = (12, 30, 50)
PAGE_SIZE_ALL = "koik"
PAGE_SIZE_ALL_BOUND = 2000
TIMELINE_PAGE_SIZE = 30
#: `?kaik=koik` reads the grouped `Teema käik` whole (AUD-008).
TIMELINE_HISTORY_PARAM = "kaik"
TIMELINE_HISTORY_ALL = "koik"


def page_size_from(raw: str | None) -> tuple[int, str]:
    """How many rows this request asks for, and which chip is marked.

    Anything unrecognised falls back to the default rather than raising or
    emptying the list: a hand-edited URL should show the register, not an
    argument about it.
    """
    value = (raw or "").strip()
    if value == PAGE_SIZE_ALL:
        return PAGE_SIZE_ALL_BOUND, PAGE_SIZE_ALL
    # ASCII digits only: `²` passed `isdigit()` and raised in `int()`
    # (QA-SUBDOCS-01).
    number = digits_or_none(value)
    if number is not None and number in PAGE_SIZE_CHOICES:
        return number, str(number)
    return PAGE_SIZE, str(PAGE_SIZE)


#: The private note's form prefix. It shares a field name with the composer —
#: both are called `body` — and two elements with the same id on one page make
#: every label ambiguous for a screen reader and for a browser test.
NOTE_PREFIX = "markmed"


def get_visible_matter(request: HttpRequest, pk: Any) -> Matter:
    """Fetch a Matter the signed-in user is allowed to read, or 404.

    404 rather than 403 on purpose: distinguishing "forbidden" from "missing"
    tells an unauthorized caller that a restricted Matter with that id exists.
    """
    queryset = (
        Matter.objects.visible_to(request.user)
        .select_related(
            "owner",
            "stage",
            "addressee_organisation",
            # The derived register row. Joined rather than reached for, because
            # the page asks it two separate questions — what the register's own
            # JÄRGMISEKS says, and what it observed around the outreach — and a
            # reverse one-to-one costs a query at the first access even when the
            # answer is that there is no row at all.
            "current_register_state",
        )
        .prefetch_related(
            "source_organisations",
            "policy_areas",
            "tags",
            "collaborators",
        )
    )
    return get_object_or_404(queryset, pk=pk)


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


def _safe_next(request: HttpRequest) -> str:
    """A redirect target, only if it points back at this site.

    The same guard `app.accounts.views` applies to the persona switch: a `next`
    a browser sent is somebody's input until it has been checked.
    """
    # A path on this site and nothing else: `/teemad/`, never a host (even
    # this one), `//elsewhere`, `teemad/` or a bare URL name, which
    # `redirect()` would resolve as a view (ENG-046). Callers hand the answer to
    # `HttpResponseRedirect`, never to `redirect()`.
    return safe_local_path(
        request.POST.get("next"), host=request.get_host(), require_https=request.is_secure()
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


# ---------------------------------------------------------------------------
# Teemad
# ---------------------------------------------------------------------------


#: Human labels for the filter chips. The chip and the query string are built
#: from the same place, so what is on screen cannot disagree with the URL.
FILTER_LABELS = {
    "ulatus": "Ulatus",
    "vastutaja": "Vastutaja",
    "hetkeseis": "Hetkeseis",
    "menetlusliik": "Menetlusliik",
    "valdkond": "Valdkond",
    "silt": "Silt",
    "liik": "Kirje liik",
    # Three dimensions the register gained so that a statistic can open the
    # exact population it counted. Each one is the *same* condition the chart
    # used — imported from `selectors`, not restated — because a drill-through
    # that filters slightly differently from the bar above it is worse than no
    # drill-through at all (Stage-2E brief 38, 66).
    "aasta": "Aruandlusaasta",
    "paritolu": "Päritolu",
    "allikas": "Ajalooline allikas",
    "tegevus": "Järgmine tegevus",
    # The dated-work populations Ülevaade counts. A dimension of its own rather
    # than more values on `tegevus`, because it is not about the open action at
    # all: a passed `Oluline tähtaeg` is late work on a Matter that may carry no
    # action whatsoever (app/matters/work_items.py).
    "too": "Töö seis",
    "too_vastutaja": "Töö vastutaja",
    # The window `?too=tahtaeg-vahemik` reads. Companions to `?too=`, like the
    # responsible above them: they narrow it and select nothing on their own.
    "too_alates": "Töö alates",
    "too_kuni": "Töö kuni",
    # What the register recorded about the drafting step. A dimension of its own
    # rather than a synonym for `tegevus`: a Matter can carry a next action and
    # an unfinished opinion at the same time, and they are different questions
    # (app/matters/register_filters.py, ADR 0021).
    "arvamus": "Arvamus",
    # Two organisation filters, never one. `KELLELT` and `KELLELE` are
    # different facts and the register itself changed which one its single
    # counterparty column meant in 2020, so a combined filter would answer a
    # question nobody asked (Stage-2E brief 27).
    "saatja": "Algataja või saatja",
    "adressaat": "Adressaat",
    # The two structured facts Teemad became the discovery surface for when the
    # separate Tähtajad destination was retired. Properties of a Matter, so they
    # narrow the register like any other dimension rather than opening a list of
    # their own (docs/adr/0071).
    "toovoit": "Töövõit",
    "joustumine": "Jõustumine",
    "joustub_alates": "Jõustub alates",
    "joustub_kuni": "Jõustub kuni",
    # Stage 2E.1. The convenience filter sits *beside* the two precise ones and
    # never replaces them: `asutus` asks "was this body involved at all", which
    # is the question somebody has when they cannot remember which direction a
    # letter went (Stage-2E.1 brief 11F).
    "asutus": "Asutus",
    "loodud_alates": "Loodud alates",
    "loodud_kuni": "Loodud kuni",
    "saabus_alates": "Saabus alates",
    "saabus_kuni": "Saabus kuni",
    "tahtaeg_alates": "Tähtaeg alates",
    "tahtaeg_kuni": "Tähtaeg kuni",
    # Owner's brief of 2026-11-02. The legal instrument is a governed
    # vocabulary (taxonomy.LegalInstrumentType); the windows read child records
    # as this reader may see them (register_filters.apply_child_windows), and
    # «Muudetud» is the record's own modification stamp, never «Viimane
    # tegevus».
    register_filters.LEGAL_INSTRUMENT_PARAM: "Õigusakt",
    register_filters.SENT_START_PARAM: "Saadetud alates",
    register_filters.SENT_END_PARAM: "Saadetud kuni",
    register_filters.STEP_START_PARAM: "Järgmise tegevuse kuupäev alates",
    register_filters.STEP_END_PARAM: "Järgmise tegevuse kuupäev kuni",
    register_filters.ACTIVITY_START_PARAM: "Viimane tegevus alates",
    register_filters.ACTIVITY_END_PARAM: "Viimane tegevus kuni",
    "muudetud_alates": "Muudetud alates",
    "muudetud_kuni": "Muudetud kuni",
    "materjalid": "Materjalid",
    # Real business data or development data. Sits with the other dimensions
    # rather than beside the status segments, because it narrows the population
    # like any filter and belongs in the same chip row and the same shared URL
    # (Agent-C brief 24, 26).
    "andmed": "Andmed",
    # The closing year, which is not the reporting year. Ülevaade's Aruandlus
    # rail counts what the department finished this year and used to link to
    # every closed Matter there has ever been.
    "suletud": "Suletud aastal",
}

#: What `?materjalid=` reads as in a chip.
MATERIAL_LABELS = {
    selectors.MATERIALS_PRESENT: "Failid olemas",
    selectors.MATERIALS_ABSENT: "Failid puuduvad",
}

#: What `?andmed=` reads as, in the chip and in the control. `Kõik` is the
#: default and therefore never becomes a chip — a chip for the absence of a
#: filter is noise the reader has to learn to ignore.
DATA_CLASS_LABELS = {
    selectors.DATA_CLASS_ALL: "Kõik",
    selectors.DATA_CLASS_REAL: "Päris",
    selectors.DATA_CLASS_TEST: "Test",
}

#: Every filter parameter the register understands, plus the sort and the free
#: text. Used to decide whether `Tühjenda kõik` has anything to clear and to
#: build the hidden inputs the search box carries, so a dimension added to
#: `FILTER_LABELS` is picked up by both without a second list to keep in step.
#:
#: The commencement presentation's own parameters are in it too
#: (docs/adr/0158): `Tühjenda kõik` returns to the bare register, and a view
#: switch left behind with no Jõustumine filter would be a word nothing reads.
REGISTER_PARAMS = (
    *FILTER_LABELS,
    "olek",
    "jarjestus",
    "q",
    *commencements.PRESENTATION_PARAMS,
)

#: The dimensions a commencement presentation is a presentation *of*. Removing
#: the last of them by its chip also removes the presentation parameters.
COMMENCEMENT_DIMENSIONS = (
    register_filters.COMMENCEMENT_PARAM,
    register_filters.COMMENCEMENT_START_PARAM,
    register_filters.COMMENCEMENT_END_PARAM,
)

#: Suffix of a parameter that steers a *control* rather than the population.
#: The organisation chooser's own search box lives inside the filter form, so
#: submitting the form carries whatever was typed into it. That text narrows a
#: list of options and nothing else — it must not survive into a shared link,
#: and `Tühjenda kõik` must not leave it behind looking like a filter that is
#: still applied.
CONTROL_PARAM_SUFFIX = "_otsing"


def _is_control_param(name: str) -> bool:
    return name.endswith(CONTROL_PARAM_SUFFIX)


def _page_size_options(params: Any, current: str) -> list[dict[str, Any]]:
    """The «näita korraga» chips, each carrying the whole address it belongs to."""
    options: list[dict[str, Any]] = []
    for key in (*(str(size) for size in PAGE_SIZE_CHOICES), PAGE_SIZE_ALL):
        query = params.copy()
        query.pop("leht", None)
        query[PAGE_SIZE_PARAM] = key
        options.append(
            {
                "key": key,
                "label": "kõik" if key == PAGE_SIZE_ALL else key,
                "query": query.urlencode(),
                "active": key == current,
            }
        )
    return options


#: How each `?arvamus=` value reads in a chip and in the control.
OPINION_LABELS = {
    register_filters.OPINION_DRAFTING: "Koostamisel",
    register_filters.OPINION_SENT: "Saadetud",
}

#: How each `?tegevus=` value reads in the control and in a filter chip.
#: Wording matters here: a review date that has arrived is "ülevaatus käes",
#: never "hilinenud". Neither option names the stored kind — the classification
#: is not something a reader is asked to hold (ADR 0054).
#:
#: `hilinenud` reads «Üle aja» and not «Tähtaeg möödas». This filter selects
#: exactly one thing — an open `DO` + `DEADLINE` whose own date has passed
#: (`selectors._open_action_condition`) — and that date is the lawyer's own
#: plan, which the product no longer calls a tähtaeg anywhere it is displayed.
#: The register's *mixed* deadline populations keep the word, because they
#: genuinely hold `Arvamuse tähtaeg` and `Oluline tähtaeg` as well
#: (`work_items.WORK_POPULATION_LABELS`, docs/adr/0054 §Amendment).
NEXT_ACTION_LABELS = {
    "puudub": "Puudub",
    "hilinenud": "Üle aja",
    selectors.REVIEW_DUE: "Ülevaatus käes",
}

#: How each `?toovoit=` value reads in the control and in a chip. A year is not
#: in here: it is offered as its own option list, and read back as itself.
VICTORY_LABELS = {
    register_filters.FACT_PRESENT: "Töövõiduga",
    register_filters.FACT_ABSENT: "Ilma töövõiduta",
}

#: The same for `?joustumine=`. Two words rather than a checkbox, because the
#: absence is a question people genuinely ask of this register — «millised aktid
#: ei ole veel jõustumas».
COMMENCEMENT_LABELS = {
    register_filters.FACT_PRESENT: "Jõustumisega",
    register_filters.FACT_ABSENT: "Ilma jõustumiseta",
}

#: The register's status tabs: Avatud | Suletud | Kõik (owner's brief of
#: 2026-11-06, UI-06). «Arhiiv» is no longer one of them. It never was a
#: status: archive is a record mode (`RecordMode.ARCHIVE`) and an archived file
#: is open or closed like any other, so the tab answered a Kirje liik question
#: from the status row. That question is asked in Täpsem otsing under Kirje
#: liik (`?liik=ARCHIVE`, with any status).
STATUS_SEGMENTS = (
    ("avatud", "Avatud"),
    ("suletud", "Suletud"),
    ("koik", "Kõik"),
)

#: An address that still carries the retired tab's `?olek=arhiiv` keeps
#: exactly what it meant — every archive record, open or closed
#: (`register_filters.status_q`) — and says so in the chip row, because no tab
#: lights up for it any more. Its `×` widens to every status, which is the
#: archive filter removed and nothing else.
LEGACY_ARCHIVE_STATUS = "arhiiv"
LEGACY_ARCHIVE_CHIP = ("Kirje liik", "Arhiiv (avatud ja suletud)")


def _narrows_beyond_status(params: Any) -> bool:
    """Whether the address names a search word or a filter, not only a status."""
    return any(
        value
        for name in ("q", *FILTER_LABELS)
        for value in (params.getlist(name) if hasattr(params, "getlist") else [params.get(name)])
    )


#: The extra figure `_segment_counts` reads beside the segments (A-08).
OPEN_ARCHIVE_COUNT = "avatud_arhiiv"


def _open_archive_split(params: Any, counts: dict[str, int]) -> dict[str, Any] | None:
    """«Avatud» split into open work and open archive records, each a link (A-08).

    Only on the open view with no record-mode filter of its own, and only when
    the population holds an open archive record: otherwise «Avatud» already is
    the open work Osakond counts. Each link is the current address with `liik`
    set, so it opens exactly the rows its number counts.
    """
    if params.get("olek", "avatud") != "avatud" or params.getlist("liik"):
        return None
    archive = counts.get(OPEN_ARCHIVE_COUNT, 0)
    if not archive:
        return None

    def narrowed(mode: str) -> str:
        query = params.copy()
        query["olek"] = "avatud"
        query["liik"] = mode
        query.pop("leht", None)
        return query.urlencode()

    return {
        "full": counts["avatud"] - archive,
        "full_query": narrowed(RecordMode.FULL.value),
        "archive": archive,
        "archive_query": narrowed(RecordMode.ARCHIVE.value),
    }


def _segment_counts(user: Any, params: Any = None, searched: Any = None) -> dict[str, int]:
    """Every segment's count in one statement, scoped before anything is counted.

    One filtered `COUNT(DISTINCT id)` per segment over the reader's own
    population, each segment's condition being `register_filters.status_q` —
    the one the list it opens is filtered by. Distinct, because the scope joins
    the collaborators table (`app.core.authorization.scoped_count`).

    Each segment links to the current address with only `olek` changed, so
    when that address searches or filters, the count is of *that* population:
    «Suletud · 1» opens one row (QA-02, QA01-N4). Still one statement — the
    search and the filters narrow the population as a subquery, the same
    pipeline the list itself runs (`register_selection`), with every status.

    ``searched`` is the list's own population after the search and before the
    status (`before_status`): its matched ids were read once, so the counts
    narrow by them rather than searching again (QRY-06).
    """
    population = Matter.objects.visible_to(user)
    if params is not None and _narrows_beyond_status(params):
        every_status = params.copy()
        every_status["olek"] = "koik"
        every_status.pop("leht", None)
        selection = register_selection.selection_from(user, every_status)
        base = searched if searched is not None else selection.searched(population)
        narrowed, _echo = selection.filtered(base)
        population = population.filter(pk__in=narrowed.values("pk"))
    counts = {
        key: Count("id", distinct=True, filter=register_filters.status_q(key))
        for key, _label in STATUS_SEGMENTS
        if key != "koik"
    }
    # A-08: «Avatud» holds open ARCHIVE records as well as open work, while
    # Osakond and every work surface count open FULL only. The split is read in
    # the same statement, so the page can say what the number holds.
    counts[OPEN_ARCHIVE_COUNT] = Count(
        "id",
        distinct=True,
        filter=register_filters.status_q("avatud") & Q(record_mode=RecordMode.ARCHIVE),
    )
    return population.aggregate(koik=Count("id", distinct=True), **counts)


def _status_options(
    request: HttpRequest,
    params: Any,
    searched: Any = None,
    counts: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    current = params.get("olek", "avatud")
    if counts is None:
        counts = _segment_counts(request.user, params, searched)
    options = []
    for key, label in STATUS_SEGMENTS:
        query = params.copy()
        query["olek"] = key
        query.pop("leht", None)
        options.append(
            {
                "key": key,
                "label": label,
                "active": current == key,
                "count": counts[key],
                "query": query.urlencode(),
            }
        )
    return options


#: The sort vocabulary is the selection pipeline's (app/matters/register_selection.py),
#: so the table and its export cannot order differently. Re-exported under the
#: names this module has always used.
SORT_FIELDS = register_selection.SORT_FIELDS
DEFAULT_SORT = register_selection.DEFAULT_SORT
DATE_SORT_ASC = register_selection.DATE_SORT_ASC
DATE_SORT_DESC = register_selection.DATE_SORT_DESC
ACTIVITY_SORT_NEWEST = register_selection.ACTIVITY_SORT_NEWEST
ACTIVITY_SORT_OLDEST = register_selection.ACTIVITY_SORT_OLDEST

#: How each sort reads in the Järjestus control. Every value the register
#: understands is offered there, including the four a heading sets: a sort a
#: heading can reach and the panel cannot is a state somebody arrives at and
#: then loses the moment they submit the panel — the select would post its first
#: option and silently undo their ordering (brief 16, 20).
SORT_LABELS = {
    # `Vaikimisi`, not `Viide`: the reference is no longer anywhere on this page,
    # so an option naming it asked somebody to sort by a value they cannot see.
    # The value behind it is untouched (review of PR #72, §18).
    "reference": "Vaikimisi",
    # Named for what it sorts by. `?jarjestus=updated` orders on
    # `Matter.updated_at` — when the row was last *written* — which the Viimane
    # tegevus column deliberately does not show (ADR 0026).
    "updated": "Viimati muudetud",
    # Named for the column it reads rather than for the word «Tähtaeg», which
    # now belongs to two different sorts on one page: this one orders on the
    # Matter's own `Arvamuse tähtaeg`, and the Kuupäev pair below orders on
    # whatever the row is actually showing.
    "deadline": "Arvamuse tähtaeg",
    "title": "Pealkiri",
    DATE_SORT_ASC: "Kuupäev — varaseim enne",
    DATE_SORT_DESC: "Kuupäev — hiliseim enne",
    ACTIVITY_SORT_NEWEST: "Viimane tegevus — uusim enne",
    ACTIVITY_SORT_OLDEST: "Viimane tegevus — vanim enne",
}


# ---------------------------------------------------------------------------
# The register's interactive column headings
#
# Hetkeseis, Vastutaja and Järgmiseks filter; Kuupäev and Viimane tegevus sort.
# Nothing here is a second filter system: a heading writes the same `?`
# parameter Täpsem otsing writes, produces the same chip, and reads its own
# active state back out of the address — so the panel, the chips and the heading
# cannot disagree, because there is only one of them (docs/adr/0071).
#
# The *option lists* are deliberately not built here. Hetkeseis offers
# `stages`, Vastutaja offers `owners` and Järgmiseks offers
# `next_action_options` — the same three context variables the Täpsem otsing
# panel's own selects are rendered from. A heading with its own catalogue would
# be a second population to keep in step, which is exactly the defect the
# organisation chooser cost a round to find (docs/adr/0071, Asutus pool).
# ---------------------------------------------------------------------------

#: What a register link is, reused rather than redefined — so a heading, a value
#: inside a row and a sort arrow cannot each invent their own idea of which
#: parameters survive (app/matters/register_filters.py).
register_query = register_filters.register_query

#: Each filtering heading: the word the column has always carried, and how its
#: trigger is named to assistive technology. The visible label is *inside* the
#: accessible name, so the two cannot drift apart and a voice user asking for
#: «Hetkeseis» reaches the control they can see (WCAG 2.5.3).
#:
#: The heading's own word, not the chip's. `?tegevus=` appears above the table
#: as «Järgmine tegevus» because a chip has to say which dimension it is; the
#: column it belongs to has been «Järgmiseks» since the register was drawn, and
#: renaming a column to match a chip would be this change editing a product
#: decision it was not asked about.
#:
#: The third entry is the column's own width class, which stays with the
#: heading: `table-layout: fixed` takes the register's geometry from the head
#: row, so a `<th>` that lost its class would resize the column under it
#: (static/css/app.css, `.table--register`).
COLUMN_FILTERS = (
    ("hetkeseis", "Hetkeseis", "table__stage", "filtreeri hetkeseisu järgi"),
    ("vastutaja", "Vastutaja", "table__owner", "filtreeri vastutaja järgi"),
    ("tegevus", "Järgmiseks", "table__action", "filtreeri järgmise tegevuse järgi"),
)


#: Each sortable heading, as the label it carries and the two orderings its
#: activations cycle through. A cycle entry is (parameter value, what
#: ``aria-sort`` calls the resulting order, what the link that reaches it does).
#:
#: **`aria-sort` describes the column, not the click.** Kuupäev opens on
#: *varaseim enne* and that is an ascending column; Viimane tegevus opens on
#: *uusim enne*, which is the same first click and a **descending** column. A
#: heading that announced "ascending" while showing the newest date at the top
#: would be telling a screen-reader user the opposite of what is on the screen
#: (WAI-ARIA 1.2, `aria-sort`).
#:
#: The two open differently on purpose: earliest-first is what somebody means by
#: sorting a column of things still to come, and newest-first is what they mean
#: by sorting a column of things that have already happened.
SORT_COLUMNS: dict[str, tuple[str, tuple[str, str, str], tuple[str, str, str]]] = {
    "kuupaev": (
        "Kuupäev",
        (DATE_SORT_ASC, "ascending", "järjesta varaseim enne"),
        (DATE_SORT_DESC, "descending", "järjesta hiliseim enne"),
    ),
    "viimane": (
        "Viimane tegevus",
        (ACTIVITY_SORT_NEWEST, "descending", "järjesta uusim enne"),
        (ACTIVITY_SORT_OLDEST, "ascending", "järjesta vanim enne"),
    ),
}


def _sort_column(
    params: Any,
    current: str,
    label: str,
    first: tuple[str, str, str],
    second: tuple[str, str, str],
) -> dict[str, Any]:
    """One sortable heading: where its next activation goes, and where it is now.

    Three states, in one cycle. Unsorted, then this column one way, then the
    other, then back to the register's own order — so the heading that turned
    the ordering on is also the heading that turns it off, and nobody has to
    find the Järjestus control to undo a click (brief 9, 12).

    ``aria-sort`` carries the same three states to a screen reader, which is the
    only reason the arrow beside the label may stay decorative.
    """
    following: str | None
    if current == first[0]:
        direction, following, hint = first[1], second[0], second[2]
    elif current == second[0]:
        direction, following, hint = second[1], None, "taasta vaikimisi järjestus"
    else:
        direction, following, hint = "none", first[0], first[2]
    return {
        "label": label,
        "direction": direction,
        "hint": hint,
        "query": register_query(params, jarjestus=following),
    }


#: Which catalogue column each filtering heading belongs to.
_FILTER_COLUMN = {"hetkeseis": "hetkeseis", "vastutaja": "vastutaja", "tegevus": "jargmiseks"}


def _column_headings(params: Any, keys: Any) -> dict[str, Any]:
    """The interactive headings for the columns actually shown."""
    headings = register_heading_controls(params)
    headings["column_filters"] = {
        name: column
        for name, column in headings["column_filters"].items()
        if _FILTER_COLUMN[name] in keys
    }
    return headings


def _extra_heading(params: Any, column: Any, sort: str) -> dict[str, Any]:
    """One added column's heading: its words, and a sort link where the register sorts it."""
    return {
        "key": column.key,
        "heading": column.heading,
        "sort_query": register_query(params, jarjestus=column.sort) if column.sort else "",
        "is_sorted": bool(column.sort) and sort == column.sort,
    }


def register_heading_controls(params: Any) -> dict[str, Any]:
    """What the interactive headings need, beside the option lists they share.

    Built before the fragment branch in :func:`matter_list`, because the live
    search replaces the results region and the table's own head is inside it: a
    heading that lost its menu or its sort arrow on the first keystroke would be
    a control that works until you use the control beside it (brief 21).
    """
    sort = params.get("jarjestus", DEFAULT_SORT)
    return {
        "column_filters": {
            name: {
                "value": (
                    register_filters.values_of(params, name)
                    if name in register_filters.MULTI_VALUE_PARAMS
                    else params.get(name, "")
                ),
                "label": label,
                "cell": cell,
                "accessible": accessible,
                # What *Kõik* points at: this address minus this one dimension.
                "clear_query": register_query(params, **{name: None}),
            }
            for name, label, cell, accessible in COLUMN_FILTERS
        },
        "column_sorts": {
            key: _sort_column(params, sort, label, first, second)
            for key, (label, first, second) in SORT_COLUMNS.items()
        },
    }


def _named_by_pk(model: Any, raw: str) -> Any:
    """Look a row up by primary key without trusting the string.

    `Model.objects.filter(pk="mitte-uuid")` is not an empty result — it is a
    `ValidationError` from the field, and it takes the whole register page down
    with a 500. The register's own *filters* already guard against this by
    parsing the UUID first; the code that renders a filter *chip* did not, so a
    hand-edited or truncated URL crashed the page it was describing.

    Returns None for anything unparseable, and the caller falls back to showing
    the raw value — which is the honest thing to put in a chip for a filter that
    matched nothing.
    """
    try:
        return model.objects.filter(pk=uuid.UUID(raw)).first()
    except (ValueError, AttributeError, TypeError):
        return None


def _filter_display(request: HttpRequest, name: str, value: str) -> str:
    """Show the reader a name, not a primary key.

    The `puudub` sentinel is resolved *first*. Every branch below looks a value
    up by primary key, and `pk="puudub"` is not a failed lookup — it is a
    ValidationError that takes the whole register page down with it. Found by
    the first CI round, on `?vastutaja=puudub`.

    Malformed UUIDs are the same failure one step along, and were found the same
    way: `?asutus=mitte-uuid` 500ed while `?asutus=puudub` did not. Both go
    through `_named_by_pk` now.
    """
    if value == selectors.MISSING:
        return "Määramata"
    if name == "vastutaja":
        # Resolved inside this reader's own authorized register, not against
        # `User.objects`. A crafted `?vastutaja=<uuid>` must not answer with the
        # name of somebody who owns only work this reader may not see — the
        # option list is already bounded that way and the chip has to agree
        # (app/accounts/selectors.py `named_owner_in`, AUTH-003).
        if not is_person_identifier(value):
            # Not an identifier at all, so it names nobody and hiding it would
            # only leave the reader guessing what they had filtered by.
            return value
        person = named_owner_in(Matter.objects.visible_to(request.user), value)
        # The short name, matching the control the filter was chosen from: a
        # chip that reads "Vastutaja: Sandra Näidis" beside a select offering
        # "Sandra" looks like two different filters.
        #
        # An unresolvable value prints as unknown rather than as the raw UUID:
        # echoing the identifier back confirms nothing but reads like a fact.
        return person.get_short_name() if person else "tundmatu"
    if name == "hetkeseis":
        stage = StageVocabulary.objects.filter(key=value).first()
        return stage.label_et if stage else value
    if name == "menetlusliik":
        return dict(Track.choices).get(value, value)
    if name == "valdkond":
        area = PolicyArea.objects.filter(key=value).first()
        return area.name_et if area else value
    if name == register_filters.LEGAL_INSTRUMENT_PARAM:
        instrument = LegalInstrumentType.objects.filter(key=value).first()
        return instrument.label_et if instrument else value
    if name == "liik":
        return dict(RecordMode.choices).get(value, value)
    if name == "ulatus":
        return "Minu omad" if value == "minu" else "Kõik nähtavad"
    if name == "paritolu":
        labels = dict(MatterOrigin.choices)
        return ", ".join(labels.get(part, part) for part in value.split(","))
    if name == "aasta":
        return "Teadmata aasta" if value == selectors.UNKNOWN_YEAR else value
    if name == "allikas":
        if value == register_filters.SOURCE_SEVERAL:
            return "Mitu lähtelehte"
        return "Olemas" if value == register_filters.SOURCE_PRESENT else "Puudub"
    if name == "tegevus":
        return NEXT_ACTION_LABELS.get(value, value)
    if name == "too":
        return work_items.WORK_POPULATION_LABELS.get(value, value)
    if name == "too_vastutaja":
        person = _named_by_pk(User, value)
        return person.get_short_name() if person else value
    if name == "arvamus":
        return OPINION_LABELS.get(value, value)
    if name == register_filters.VICTORY_PARAM:
        # A year reads as the year. It is neither of the two words, and echoing
        # it back as typed is what makes «Töövõit: 2024» a chip somebody can act
        # on rather than a key.
        return VICTORY_LABELS.get(value, value)
    if name == register_filters.COMMENCEMENT_PARAM:
        return COMMENCEMENT_LABELS.get(value, value)
    if name in {"saatja", "adressaat", "asutus"}:
        organisation = _named_by_pk(Organisation, value)
        return organisation.name if organisation else value
    if name == "materjalid":
        return MATERIAL_LABELS.get(value, value)
    if name == "andmed":
        return DATA_CLASS_LABELS.get(value, value)
    if (
        name
        in (
            register_filters.WORK_WINDOW_START_PARAM,
            register_filters.WORK_WINDOW_END_PARAM,
            register_filters.COMMENCEMENT_START_PARAM,
            register_filters.COMMENCEMENT_END_PARAM,
        )
        or name in register_filters.DATE_FILTERS
        or any(name in pair for pair in register_filters.CHILD_WINDOWS)
    ):
        # The parameter may carry either form — the control submits Estonian and
        # an older link carries ISO — and the chip reads back the one way this
        # application writes a date. An unparseable value is shown as typed, so
        # a chip above an empty register says what emptied it.
        parsed = parse_flexible_date(value)
        return format_estonian_date(parsed) if parsed else value
    return value


def _without_dimension(params: Any, name: str, also: tuple[str, ...] = ()) -> str:
    """The same address, minus one narrowing dimension. The chip `×` contract.

    Every `×` in the chip row means the same thing — *stop narrowing by this
    one* — so every `×` is built here. It was not always: the free-text chip
    carried `cleared_query`, the address `Tühjenda kõik` uses, and therefore
    removed `q`, every structured filter and the sort together (R2-04). A
    control that says `Otsing: eelnõu ×` and silently clears `Hetkeseis`,
    `Vastutaja` and `Järjestus` is not a slower way to reach the same place;
    it is a different answer, and the reader has no way to see it happen.

    `leht` goes with it for the reason every other filter change drops it:
    widening the population renumbers the pages, so page 4 of the narrower
    list addresses rows that are no longer there. The page size (`kaupa`) and
    every dimension the reader did not click stay exactly as they were.
    """
    without = params.copy()
    without.pop(name, None)
    without.pop("leht", None)
    for companion in also:
        without.pop(companion, None)
    return without.urlencode()


def _owner_choices(owners: Any) -> list[tuple[str, str]]:
    """Vastutaja as (id, name) pairs, each name told apart among the same people."""
    people = list(owners)
    names = disambiguated_names(people)
    return [(str(person.pk), names.get(person.pk, str(person))) for person in people]


def _without_value(params: Any, name: str, value: str) -> str:
    """The same address minus one value of a multi-valued dimension (the chip `×`).

    «Hetkeseis: Ettevalmistus ×» beside «Hetkeseis: Kooskõlastus ×» removes the
    first and keeps the second; only the last value's `×` stops narrowing by the
    dimension altogether. `leht` goes for the reason `_without_dimension` gives.
    """
    without = params.copy()
    without.setlist(name, [kept for kept in params.getlist(name) if kept.strip() != value])
    if not without.getlist(name):
        without.pop(name, None)
    without.pop("leht", None)
    return without.urlencode()


def _active_filters(request: HttpRequest, params: Any) -> list[dict[str, Any]]:
    chips = []
    for name, label in FILTER_LABELS.items():
        if name in register_filters.MULTI_VALUE_PARAMS:
            for value in register_filters.values_of(params, name):
                chips.append(
                    {
                        "name": name,
                        "label": label,
                        "value": _filter_display(request, name, value),
                        "remove_query": _without_value(params, name, value),
                    }
                )
            continue
        value = params.get(name, "")
        if not value or (name == "ulatus" and value == "koik"):
            continue
        if name == "andmed" and value == selectors.DATA_CLASS_ALL:
            continue
        # `?too_vastutaja=` narrows `?too=` and does nothing on its own. A chip
        # for a parameter that changed no rows is a chip that says the list is
        # narrower than it is.
        if name in (
            register_filters.WORK_RESPONSIBLE_PARAM,
            register_filters.WORK_WINDOW_START_PARAM,
            register_filters.WORK_WINDOW_END_PARAM,
        ) and not params.get(register_filters.WORK_PARAM):
            continue
        # The last Jõustumine filter takes the commencement presentation with
        # it: what is left is the ordinary register, and the switch has nothing
        # to present (docs/adr/0158).
        also: tuple[str, ...] = ()
        if name in COMMENCEMENT_DIMENSIONS:
            remaining = params.copy()
            remaining.pop(name, None)
            if not commencements.presentation_available(remaining):
                also = commencements.PRESENTATION_PARAMS
        chips.append(
            {
                "name": name,
                "label": label,
                "value": _filter_display(request, name, value),
                "remove_query": _without_dimension(params, name, also),
            }
        )
    if params.get("olek") == LEGACY_ARCHIVE_STATUS:
        widened = params.copy()
        widened["olek"] = "koik"
        widened.pop("leht", None)
        label, value = LEGACY_ARCHIVE_CHIP
        chips.append(
            {"name": "olek", "label": label, "value": value, "remove_query": widened.urlencode()}
        )
    return chips


#: The one ordering, shared with every export of the table (register_selection).
_ordered = register_selection.ordered


# ---------------------------------------------------------------------------
# Täpsem otsing, grouped (owner's brief of 2026-11-06, UI-07 and UI-08)
#
# Presentation only. Every control writes the parameter it always wrote, so the
# grouping changes where a control sits and nothing about what an address means
# (tests/test_ui07_url_semantics.py holds a fixed list of incoming addresses to
# the result sets they had before).
# ---------------------------------------------------------------------------

#: The date block, in reading order: (legend, start parameter, end parameter).
#: Each window is its own fact and any number apply at once — arrival, the
#: Matter's own opinion deadline, the open step's date, an opinion actually
#: sent, a commencement, the last piece of work, the last save. Never one range
#: with a «which date» switch: that would make two constraints impossible.
PANEL_DATE_RANGES: tuple[tuple[str, str, str], ...] = (
    ("Saabunud", "saabus_alates", "saabus_kuni"),
    ("Arvamuse tähtaeg", "tahtaeg_alates", "tahtaeg_kuni"),
    (
        "Järgmise tegevuse kuupäev",
        register_filters.STEP_START_PARAM,
        register_filters.STEP_END_PARAM,
    ),
    ("Arvamus saadetud", register_filters.SENT_START_PARAM, register_filters.SENT_END_PARAM),
    (
        "Jõustub",
        register_filters.COMMENCEMENT_START_PARAM,
        register_filters.COMMENCEMENT_END_PARAM,
    ),
    (
        "Viimane tegevus",
        register_filters.ACTIVITY_START_PARAM,
        register_filters.ACTIVITY_END_PARAM,
    ),
    ("Kirjet muudetud", "muudetud_alates", "muudetud_kuni"),
)

#: The two disclosures and the parameters each holds. A shut group still lists
#: its active constraints as removable chips under its heading.
PANEL_GROUPS: dict[str, tuple[str, ...]] = {
    # The keys of `ORGANISATION_CHOOSER_FIELDS`, which is defined further down.
    "asutused": ("asutus", "saatja", "adressaat"),
    "muud": (
        "liik",
        register_filters.LEGAL_INSTRUMENT_PARAM,
        "paritolu",
        register_filters.VICTORY_PARAM,
        register_filters.COMMENCEMENT_PARAM,
        "materjalid",
        "andmed",
    ),
}

#: Dimensions a figure or a link can set and the panel has no control for.
#: Each is kept, deliberately, rather than given a control nobody asked for:
#: `silt` (Statistika's tag bars), `allikas` (source coverage), `suletud`
#: (Aruandlus' closing year), `loodud_*` (Saabunud's «loodud» figures) and the
#: three `?too=` companions (Osakond's per-person and windowed work). The form
#: carries them as hidden inputs, so «Filtreeri» never drops one, and says them
#: as chips with their own `×`.
PANEL_LINK_ONLY: tuple[str, ...] = (
    "silt",
    "allikas",
    register_filters.CLOSED_YEAR_PARAM,
    "loodud_alates",
    "loodud_kuni",
    register_filters.WORK_RESPONSIBLE_PARAM,
    register_filters.WORK_WINDOW_START_PARAM,
    register_filters.WORK_WINDOW_END_PARAM,
)


def _panel_context(
    params: Any, chips: list[dict[str, Any]], echo: dict[str, Any]
) -> dict[str, Any]:
    """What the grouped Täpsem otsing renders beyond the option lists."""
    chooser_terms = any(
        (params.get(f"{field}{CONTROL_PARAM_SUFFIX}") or "").strip()
        for field in ORGANISATION_CHOOSER_FIELDS
    )
    groups = {
        key: {"chips": [chip for chip in chips if chip["name"] in names], "open": False}
        for key, names in PANEL_GROUPS.items()
    }
    # A no-JavaScript institution search lands back here; its answer is inside.
    groups["asutused"]["open"] = chooser_terms

    def shown(name: str) -> str:
        # The parsed echo where there is one; the raw value otherwise, so a
        # window the pipeline stopped reading at (it returns at the first
        # unreadable date) is still in its box and survives the next submit.
        return str(echo.get(name) or params.get(name) or "")

    origins = dict(MatterOrigin.choices)
    origin = params.get("paritolu", "")
    return {
        "date_ranges": [
            {
                "label": label,
                "start": start,
                "end": end,
                "start_value": shown(start),
                "end_value": shown(end),
            }
            for label, start, end in PANEL_DATE_RANGES
        ],
        "panel_groups": groups,
        "panel_carried": [
            (name, value)
            for name in PANEL_LINK_ONLY
            for value in params.getlist(name)
            if value.strip()
        ],
        "panel_carried_chips": [
            chip for chip in chips if chip["name"] in PANEL_LINK_ONLY or chip["name"] == "olek"
        ],
        "paritolu_listed": origin in origins,
        "paritolu_label": ", ".join(origins.get(part, part) for part in origin.split(",")),
    }


def _wants_fragment(request: HttpRequest) -> bool:
    """Whether this request wants the results block rather than the whole page.

    The register answers on **one** URL. A dedicated fragment route would be the
    house pattern (``matters:timeline_page`` is one), but the live search has to
    push the address it was answered from, and pushing a fragment route would
    leave people with ``/teemad/tulemused/?q=...`` in the address bar and in the
    links they share.

    ``HX-History-Restore-Request`` is the exception that makes Back work. HTMX
    sends it when its history cache has expired and it needs the whole page
    again; answering that with a fragment would replace the document with a bare
    table (Stage-2E.1 brief 7).
    """
    return is_htmx(request) and request.headers.get("HX-History-Restore-Request") != "true"


#: What the empty register offers when the matches are simply somewhere else.
#:
#: `/teemad/?q=QA hiline` answered `0 teemat otsingule „QA hiline”` while the
#: filter chips on the same page read `Avatud · 17 · Suletud · 1 · Arhiiv · 1`
#: and the global search found the file immediately. The scoping is right — the
#: register opens on open work and must not silently widen itself — but a
#: dead-end empty state on a page that already knows the answer is not
#: (QA-019).
ELSEWHERE_HINT = "Vasteid leidub ka teistes olekutes."

#: The label on the link that widens the status filter. `Kõik`, because that is
#: the segment it switches to and the word already on the chip beside it — a
#: second name for one destination is a second thing to learn.
ELSEWHERE_LINK = "Kuva kõik olekud"


def _matches_elsewhere(request: HttpRequest, params: Any, queryset: Any) -> dict[str, Any] | None:
    """Whether this same search finds anything under a wider status, and where.

    **Only on an empty page, and only when a status filter is narrowing.** The
    count is one extra `COUNT(*)` over a queryset that is already built, run at
    most once per request and never when there are rows to show — so the
    ordinary register pays nothing for it.

    **Scoped before counted, like every other figure here.** ``queryset``
    arrives from `matter_list_queryset` through `visible_to` and through the
    free-text projection, so a restricted Matter cannot make the sentence
    appear. A count computed before authorization would be exactly the leak
    `_segment_counts` is careful about: «there is something you cannot see»
    is a disclosure.

    It does **not** widen the filter on the reader's behalf. It says a wider
    view has matches and offers the address; pressing it is their decision.
    """
    if params.get("olek", "avatud") == "koik":
        return None
    widened = params.copy()
    widened["olek"] = "koik"
    widened.pop("leht", None)
    total = register_filters.apply_register_filters(queryset, request.user, widened)[0]
    count = _count_matters(total)
    if not count:
        return None
    return {"count": count, "query": widened.urlencode(), "label": ELSEWHERE_LINK}


def _count_matters(queryset: Any) -> int:
    """How many distinct Matters a register queryset holds.

    Counted on the primary key alone. The register's queryset carries the eight
    correlated subqueries `matter_list_queryset` annotates for its columns, and
    `queryset.distinct().count()` makes the database evaluate all of them for
    every matching row just to count rows — about half a second per page for a
    reader on 5,000 Matters, against a few milliseconds this way. The filters
    stay: an annotation the WHERE clause refers to is kept under `values()`.
    """
    return queryset.order_by().values("pk").distinct().count()


class _RegisterPaginator(Paginator):
    """`Paginator`, counting the way `_count_matters` does, and paging before annotating.

    **The page is chosen on the primary key, then its rows are read** (2026-10-17
    audit, JPERF-007). The register's row query carries the correlated
    subqueries `matter_list_queryset` annotates for its cells, and PostgreSQL
    evaluated the ones it believes cheap for *every* visible Matter under the
    top-N sort, before the limit — ten thousand loops each to show twelve rows.
    So the page is first drawn as ids — the same filters, the same order, the
    same boundary, and an annotation stays in that query only where the filter
    or the sort refers to it — and the full row query then runs for those ids
    alone, its rows put back in the order the ids came in. Same rows, same
    order, same visibility; one more query, a few cheap ones instead of every
    subquery for every row.
    """

    @cached_property
    def count(self) -> int:
        return _count_matters(self.object_list)

    def page(self, number: Any) -> Any:
        number = self.validate_number(number)
        bottom = (number - 1) * self.per_page
        top = bottom + self.per_page
        if top + self.orphans >= self.count:
            top = self.count
        queryset = cast(Any, self.object_list)
        ids = list(queryset.values_list("pk", flat=True)[bottom:top])
        rows = {row.pk: row for row in queryset.filter(pk__in=ids)} if ids else {}
        return Page([rows[pk] for pk in ids if pk in rows], number, self)


#: Under the commencement presentation, always. A record that nobody entered is
#: not a commencement that does not exist, and the register cannot tell the
#: two apart — so it says how many files in the same narrowing carry none, and
#: that nothing is read out of a title or a sentence to fill the gap.
COMMENCEMENT_COVERAGE_NOTE = (
    "Jõustumised on näha ainult siis, kui need on teemale struktureeritult lisatud. "
    "Kuupäevi ei tuletata pealkirjast, Hetkeseisust ega Järgmiseks-tekstist."
)


def _commencement_context(
    request: HttpRequest,
    params: Any,
    queryset: Any,
    before_status: Any,
    status: str = "avatud",
    status_defaulted: bool = True,
) -> dict[str, Any]:
    """The register's Jõustumised presentation, when one is asked for.

    Nothing at all unless a Jõustumine filter is active, so the ordinary
    register renders exactly as before (docs/adr/0158). With one active, the
    switch is offered; with ``?vaade=`` set, the commencements of the
    already-filtered ``queryset`` are read through
    `app.intelligence.commencements` — reader-scoped before anything is
    bucketed or counted.

    ``before_status`` is the searched but otherwise unfiltered population, from
    which the coverage figure asks the register's own question: the same
    narrowing, with ``?joustumine=puudub`` instead of the commencement filter.

    ``status`` is the status the register was filtered by and
    ``status_defaulted`` whether the reader left it unchosen
    (`commencements.status_scope`). Under a presentation the unchosen status is
    `koik`, so the switch back to the Matter table writes it out: the three
    readings of one register keep one population.
    """
    if not commencements.presentation_available(params):
        return {}
    view = commencements.requested_view(params)
    switch = [
        {
            "key": key,
            "label": label,
            "active": key == view,
            "query": register_filters.register_query(
                params,
                **{
                    commencements.VIEW_PARAM: key or None,
                    # Leaving a presentation that defaulted to every status:
                    # the table would otherwise fall back to `avatud` and the
                    # same click would silently drop the closed files.
                    "olek": (
                        status if not key and status_defaulted and view else params.get("olek")
                    ),
                    # The month and the list's order are the presentation's
                    # own; leaving them behind on the Matter table would be
                    # parameters nothing on that page reads.
                    commencements.MONTH_PARAM: None,
                    commencements.SORT_PARAM: (
                        params.get(commencements.SORT_PARAM)
                        if key == commencements.VIEW_LIST
                        else None
                    ),
                    commencements.EXPAND_PARAM: (
                        params.get(commencements.EXPAND_PARAM)
                        if key == commencements.VIEW_LIST
                        else None
                    ),
                },
            ),
        }
        for key, label in commencements.VIEW_CHOICES
    ]
    context: dict[str, Any] = {"commencement_switch": switch, "commencement_view": view}
    if not view:
        return context

    window, _echo = register_filters.commencement_window(params)
    records = commencements.active_commencements(request.user, queryset, window)
    day = commencements.today()

    missing_params = params.copy()
    for name in (*COMMENCEMENT_DIMENSIONS, *commencements.PRESENTATION_PARAMS, "leht"):
        missing_params.pop(name, None)
    missing_params[register_filters.COMMENCEMENT_PARAM] = register_filters.FACT_ABSENT
    # The same status as the rows above it, written out: the link opens the
    # Matter table, whose own default would be `avatud`.
    missing_params["olek"] = status
    missing = _count_matters(
        register_filters.apply_register_filters(before_status, request.user, missing_params)[0]
    )
    context |= {
        "commencement_total": len(records),
        "commencement_coverage": {
            "note": COMMENCEMENT_COVERAGE_NOTE,
            "missing": missing,
            "missing_query": missing_params.urlencode(),
        },
        # Which files are in the view, by status, always said: the default
        # here (`koik`) is not the register's (`avatud`), so a reader must not
        # have to infer it from the segments (docs/adr/0158 §2). One link
        # narrows or widens it, writing `?olek=` explicitly.
        "commencement_status": {
            "label": commencements.STATUS_SCOPE_LABELS.get(
                status, commencements.STATUS_SCOPE_LABELS["koik"]
            ),
            "is_default": status_defaulted,
            "all": status not in ("avatud", "suletud", "arhiiv"),
            "open_query": register_filters.register_query(params, olek="avatud"),
            "all_query": register_filters.register_query(params, olek="koik"),
        },
    }

    if view == commencements.VIEW_LIST:
        sort = commencements.requested_sort(params)
        next_date_sort = (
            commencements.SORT_DATE_DESC
            if sort == commencements.SORT_DATE
            else commencements.SORT_DATE
        )
        context |= {
            # Bounded per bucket, counts exact (docs/adr/0158 §4, measured
            # 2026-10-13). The bound is in Python over rows already read, so the
            # query count does not move with the number of commencements.
            "commencement_buckets": commencements.bucketed(
                records,
                day=day,
                sort=sort,
                limit=commencements.BUCKET_LIMIT,
                expanded=(params.get(commencements.EXPAND_PARAM) or "").strip(),
                expand_query=lambda key: register_filters.register_query(
                    params, **{commencements.EXPAND_PARAM: key}
                ),
            ),
            "commencement_sort": sort,
            "commencement_sort_date_query": register_filters.register_query(
                params, **{commencements.SORT_PARAM: next_date_sort}
            ),
            "commencement_sort_matter_query": register_filters.register_query(
                params, **{commencements.SORT_PARAM: commencements.SORT_MATTER}
            ),
        }
        return context

    month = commencements.month_from(params.get(commencements.MONTH_PARAM), window, day)

    def day_query(cell: date) -> str:
        text = format_estonian_date(cell)
        return register_filters.register_query(
            params,
            **{
                commencements.VIEW_PARAM: commencements.VIEW_LIST,
                commencements.MONTH_PARAM: None,
                register_filters.COMMENCEMENT_START_PARAM: text,
                register_filters.COMMENCEMENT_END_PARAM: text,
            },
        )

    def month_query(target: date) -> str:
        return register_filters.register_query(
            params, **{commencements.MONTH_PARAM: commencements.month_key(target)}
        )

    context |= {
        "commencement_calendar": commencements.month_calendar(
            records, month=month, day=day, day_query=day_query
        ),
        "commencement_previous_month": month_query(commencements.shift_month(month, -1)),
        "commencement_next_month": month_query(commencements.shift_month(month, 1)),
        "commencement_this_month": month_query(day.replace(day=1)),
        "commencement_previous_label": commencements.month_label(
            commencements.shift_month(month, -1)
        ),
        "commencement_next_label": commencements.month_label(commencements.shift_month(month, 1)),
        # Where the undated rows are: the list has a bucket for them, a
        # calendar has no honest cell.
        "commencement_list_query": register_filters.register_query(
            params,
            **{commencements.VIEW_PARAM: commencements.VIEW_LIST, commencements.MONTH_PARAM: None},
        ),
        # The whole month as the list's window. Containment, so it holds this
        # month's days and the rows recorded to this month, and no quarter.
        "commencement_month_query": register_filters.register_query(
            params,
            **{
                commencements.VIEW_PARAM: commencements.VIEW_LIST,
                commencements.MONTH_PARAM: None,
                register_filters.COMMENCEMENT_START_PARAM: format_estonian_date(month),
                register_filters.COMMENCEMENT_END_PARAM: format_estonian_date(
                    commencements.month_end(month)
                ),
            },
        ),
    }
    return context


@require_safe
@login_required
def matter_list(request: HttpRequest) -> HttpResponse:
    """The register. Dense, filtered through the URL, paginated server-side.

    Stage 2E.1 puts a search box on it. ``?q=`` narrows the *whole* filtered
    population through the search projection — not the rows already rendered on
    the current page — and composes with every structured filter as an
    intersection, so ``?q=pakend&aasta=2024&vastutaja=...`` means all three at
    once (Stage-2E.1 brief 8, 9, 10).
    """
    params = request.GET
    # Contract A: search, status default, filters and sort are read once, by
    # the pipeline «Laadi Excel tabelis kuvatud infoga» reads too, so the
    # export cannot hold a row the table does not (app/matters/register_selection.py).
    selection = register_selection.selection_from(request.user, params)
    # Contract B: which columns Teemad shows. A heading sort that reads a
    # column the reader has hidden falls back to the default order, visibly,
    # and the export applies the same rule (app/matters/register_columns.py).
    column_keys = register_columns.chosen_keys(params)
    effective, sort_notice = register_columns.effective_sort(selection.sort, column_keys)
    if effective != selection.sort:
        selection = dataclasses.replace(selection, sort=effective)
    query = selection.query
    query_was_refused = selection.query_was_refused
    status, status_defaulted = selection.status, selection.status_defaulted
    status_params = selection.status_params
    sort = selection.sort
    scope = params.get("ulatus", "koik")
    # Applied first, so everything below narrows an already-searched population
    # and the count beside the box is the count of the list under it. A query
    # the search refuses is never run, and the page says so in the words
    # `/otsing/` uses rather than «0 teemat … ei andnud tulemusi».
    #
    # Held before the status filter narrows it, so an empty answer can ask the
    # one further question that is worth asking: «are the matches simply in
    # another status» (`_matches_elsewhere`, QA-019). Nothing is evaluated here.
    before_status = selection.searched(selectors.matter_list_queryset(request.user))
    queryset, date_echo = selection.filtered(before_status)
    segment_counts = _segment_counts(request.user, status_params, before_status)

    # The database orders, and it orders before the page boundary is drawn. A
    # sort applied to `page.object_list` would order the twenty-five rows that
    # happened to land on this page and call the result a sorted register
    # (brief 26).
    queryset = _ordered(queryset, sort, request.user)

    per_page, page_size_key = page_size_from(params.get(PAGE_SIZE_PARAM))
    # DISTINCT only when a join can repeat a row (AUD-001): on the default
    # register it bought nothing and cost every row's subqueries before the
    # page limit — and, in the production image, JIT compilation besides.
    paginator = _RegisterPaginator(distinct_if_fans_out(queryset), per_page)
    page = paginator.get_page(_page_number(params.get("leht")))

    query_without_page = params.copy()
    query_without_page.pop("leht", None)

    # `Tuhjenda koik` returns to the bare register rather than to "everything
    # except the one dimension I forgot to list".
    cleared = params.copy()
    for parameter in REGISTER_PARAMS:
        cleared.pop(parameter, None)
    cleared.pop("leht", None)
    for parameter in [name for name in cleared if _is_control_param(name)]:
        cleared.pop(parameter, None)

    chips = _active_filters(request, params)
    extra_columns = [
        column for column in register_columns.columns_for(column_keys) if not column.base
    ]
    if extra_columns and page.object_list:
        rows = list(page.object_list)
        facts = register_columns.load_facts(request.user, rows, extra_columns)
        cells = register_columns.row_cells(rows, column_keys, facts)
        for matter in rows:
            matter.register_cells = cells[matter.pk]
    workers = list(assignable_business_users())
    context: dict[str, Any] = {
        "page": page,
        "paginator": paginator,
        "total": paginator.count,
        "query": query,
        "query_was_refused": query_was_refused,
        "max_query_characters": search_services.MAX_QUERY_CHARACTERS,
        "query_string": query_without_page.urlencode(),
        "cleared_query": cleared.urlencode(),
        # The free-text chip's own `×`, built like every sibling chip's rather
        # than aliased to `Tühjenda kõik` (R2-04).
        "cleared_search_query": _without_dimension(params, "q"),
        "has_any_filter": bool(chips or query),
        "source_instructions": source_instructions_for(page.object_list),
        "source_snapshot": snapshot_label(),
        # What the search box submits alongside `q`, so typing narrows the
        # chosen filters rather than silently widening the population.
        "carried_params": [
            (name, value)
            for name, values in params.lists()
            for value in values
            if name not in {"q", "leht"} and value and not _is_control_param(name)
        ],
        # The «näita korraga» control. Each option carries the whole current
        # address minus the page number, so choosing a size keeps every filter
        # and lands on the first page of the same population rather than on a
        # page number the smaller size no longer has.
        "page_size": page_size_key,
        "page_size_options": _page_size_options(params, page_size_key),
        # «kõik» is bounded (PAGE_SIZE_ALL_BOUND), so when the population is
        # larger the page says how many it shows and where the rest are, rather
        # than letting «kõik» read as all of them (PERF-05).
        "page_size_bound": (
            {"shown": per_page, "total": paginator.count}
            if page_size_key == PAGE_SIZE_ALL and paginator.count > per_page
            else None
        ),
        "status_options": _status_options(
            request, status_params, before_status, counts=segment_counts
        ),
        "open_archive_split": _open_archive_split(status_params, segment_counts),
        # `None` unless the page is empty *and* a status filter is narrowing —
        # the one case where the register knows something useful it was not
        # asked. One extra `COUNT(*)`, never on a page with rows.
        "matches_elsewhere": (
            _matches_elsewhere(request, status_params, before_status)
            if not page.object_list
            else None
        ),
        "elsewhere_hint": ELSEWHERE_HINT,
        "active_filters": chips,
        # Offered in the narrowing panel as well as reachable from a link: a
        # dimension a figure can set and the panel cannot is one somebody can
        # arrive at and never reproduce (Stage-2E brief 38).
        "work_state_options": list(work_items.WORK_POPULATION_LABELS.items()),
        "filters": {
            "olek": status,
            "ulatus": scope,
            "q": query,
            "asutus": params.get("asutus", ""),
            "materjalid": params.get("materjalid", ""),
            "andmed": params.get("andmed", selectors.DATA_CLASS_ALL),
            **date_echo,
            "vastutaja": register_filters.values_of(params, "vastutaja"),
            "hetkeseis": register_filters.values_of(params, "hetkeseis"),
            "menetlusliik": register_filters.values_of(params, "menetlusliik"),
            "valdkond": register_filters.values_of(params, "valdkond"),
            "silt": register_filters.values_of(params, "silt"),
            "liik": register_filters.values_of(params, "liik"),
            "paritolu": params.get("paritolu", ""),
            "aasta": params.get("aasta", ""),
            "allikas": params.get("allikas", ""),
            "tegevus": params.get("tegevus", ""),
            "arvamus": register_filters.values_of(params, "arvamus"),
            "toovoit": params.get(register_filters.VICTORY_PARAM, ""),
            "joustumine": params.get(register_filters.COMMENCEMENT_PARAM, ""),
            "too": params.get("too", ""),
            "saatja": params.get("saatja", ""),
            "adressaat": params.get("adressaat", ""),
            "oigusakt": register_filters.values_of(params, register_filters.LEGAL_INSTRUMENT_PARAM),
            "jarjestus": sort,
        },
        "nav_active": "teemad",
        # This page's table is the interactive one. The partial is shared with
        # Saabunud, which keeps its static headings and its plain cells: a
        # filtering control on a surface that has no filter parameters to write
        # would be a control that changes nothing (brief 23).
        "register_interactive": True,
        # A filter, not a chooser. `Vastutaja` here describes stored work, so
        # it offers the current department workers *and* everybody who actually
        # owns something in this register — a colleague who left with seventeen
        # files still open is precisely who somebody comes to this control
        # looking for, and the earlier narrowing left them reachable only by
        # typing a UUID into the address bar.
        #
        # Bounded by `visible_to`, and by that alone: the option list must not
        # name somebody who appears only on Matters this reader may not open.
        # Read before the register's own `vastutaja` filter, so selecting a name
        # does not reduce the select to that one name
        # (app/accounts/selectors.py `owner_filter_choices`, docs/adr/0036).
        #
        # These three are read *above* the fragment branch, unlike the option
        # lists below it, because the Vastutaja, Hetkeseis and Järgmiseks
        # headings are inside the results region the live search replaces. Two
        # small queries per keystroke — a vocabulary table of nine rows and one
        # union over owners — buy a heading that still has its menu after
        # somebody types (brief 21).
        "owners": owner_filter_choices(Matter.objects.visible_to(request.user)),
        "stages": StageVocabulary.objects.filter(is_active=True).order_by("sort_order"),
        "next_action_options": list(NEXT_ACTION_LABELS.items()),
        **_column_headings(params, column_keys),
        # «Vali veerud» (Teemad only): the chosen keys, the extra columns'
        # headings, the chooser and its reset. `columns` is what
        # matter_row.html reads; Saabunud passes none and keeps its six.
        "columns": column_keys,
        "extra_columns": [_extra_heading(params, column, sort) for column in extra_columns],
        "column_chooser": register_columns.chooser_options(column_keys),
        "columns_param": register_columns.columns_value(column_keys),
        "columns_are_default": register_columns.is_default(column_keys),
        "columns_reset_query": register_query(params, **{register_columns.COLUMNS_PARAM: None}),
        "chooser_carried": [
            (name, value)
            for name, values in params.lists()
            for value in values
            if name not in {register_columns.COLUMNS_PARAM, "leht"}
            and value
            and not _is_control_param(name)
        ],
        "sort_notice": sort_notice,
        # Jõustumised as a presentation of this same filtered register, never
        # a page of its own (docs/adr/0158). Inside the fragment, because the
        # switch and the calendar sit in the results region a keystroke in the
        # search box replaces. Empty unless a Jõustumine filter is active.
        **_commencement_context(request, params, queryset, before_status, status, status_defaulted),
    }

    if _wants_fragment(request):
        # The whole results surface, not a patched piece of it: one render from
        # one queryset cannot disagree with itself about how many rows there are
        # (the convention this module opens with).
        #
        # Returned before the rest of the filter-control options are built.
        # Those populate selects that are not in this fragment, and a keystroke
        # must not pay for a list of organisations nobody is going to see
        # (brief 14). The three the column headings share are above, because
        # the headings *are* in this fragment.
        # The status segments and «Täpsem otsing»'s own search word sit outside
        # the swapped region; they come along out of band, so a tab or
        # «Filtreeri» pressed after typing keeps the word typed (QA01-N4).
        context["register_oob"] = True
        return render(request, "matters/partials/register_results.html", context)

    # Only on the full page, so after the fragment has returned. The chips sit
    # above the filter bar, outside the results region a keystroke swaps, and
    # four extra counts per keystroke would be four queries for something the
    # reader cannot even see move (Stage-2E.1 brief 14).
    context["saved_views"] = register_filters.saved_views(request.user, params)
    # The view is still the address, and «Kopeeri» still hands it over. Since
    # docs/adr/0222 a person may also keep it under a name of their own: what is
    # stored is the canonical query of the register's parameters, and the chips
    # are counted through the register's own pipeline in one statement
    # (app/matters/saved_views.py).
    context["current_view_url"] = request.build_absolute_uri()
    personal = saved_views.personal_views(request.user, params)
    context["personal_views"] = personal
    context["personal_views_shown"] = personal[: saved_views.VISIBLE_CHIPS]
    context["personal_views_hidden"] = max(0, len(personal) - saved_views.VISIBLE_CHIPS)
    context["personal_views_narrow"] = saved_views.NARROW_CHIPS
    context["personal_views_hidden_narrow"] = max(0, len(personal) - saved_views.NARROW_CHIPS)
    context["personal_views_max"] = saved_views.MAX_VIEWS
    context["current_view_query"] = saved_views.canonical_query(params)

    context |= {
        "tracks": Track.choices,
        # The governed vocabulary, so the register's filter offers exactly what
        # Uus teema and the Teema header offer (app/taxonomy/vocabulary.py).
        "policy_areas": selectable_policy_areas(),
        # The checkbox groups of Täpsem otsing (register_choice_group.html):
        # (value, words) pairs, values as the address carries them.
        "owner_choices": _owner_choices(context["owners"]),
        "stage_choices": [(stage.key, stage.label_et) for stage in context["stages"]],
        "area_choices": [(area.key, area.name_et) for area in selectable_policy_areas()],
        "instrument_choices": list(
            LegalInstrumentType.objects.filter(is_active=True)
            .order_by("sort_order", "label_et")
            .values_list("key", "label_et")
        ),
        "page_size_param": params.get(PAGE_SIZE_PARAM, ""),
        "record_modes": RecordMode.choices,
        "origins": MatterOrigin.choices,
        # Every ordering the register understands, including the four a column
        # heading sets. Built from one mapping rather than written out in the
        # template, so a sort the headings can reach and the panel cannot is not
        # expressible (brief 16).
        "sort_options": list(SORT_LABELS.items()),
        "opinion_options": list(OPINION_LABELS.items()),
        "victory_options": list(VICTORY_LABELS.items()),
        "commencement_options": list(COMMENCEMENT_LABELS.items()),
        # The years a work victory this reader may see was actually recorded
        # for, so choosing one shows something. Scoped by the same selector the
        # retired page used, over the same visible population — a year built
        # from rows the register cannot show would be a filter that empties the
        # page it is attached to (app/intelligence/selectors.py).
        "victory_years": victory_years(request.user, status=VISIBLE_VICTORY_STATUS),
        "material_options": sorted(MATERIAL_LABELS.items()),
        # Kõik first: it is the default, and the control should open on the
        # state the page is actually in.
        "data_class_options": [
            (selectors.DATA_CLASS_ALL, DATA_CLASS_LABELS[selectors.DATA_CLASS_ALL]),
            (selectors.DATA_CLASS_REAL, DATA_CLASS_LABELS[selectors.DATA_CLASS_REAL]),
            (selectors.DATA_CLASS_TEST, DATA_CLASS_LABELS[selectors.DATA_CLASS_TEST]),
        ],
        # One per dimension. The three controls are one partial over one
        # catalogue, and each has to offer and redisplay the body *it* filters
        # by (docs/adr/0071).
        "organisation_choosers": _organisation_choosers(params),
        **_panel_context(params, chips, date_echo),
        # Who a row may be handed to, current reader first. The same population
        # the Matter header's own control offers, so the two cannot disagree
        # about who work may be given to (app/accounts/selectors.py, ADR 0036).
        "assignable_people": _assignable_first(request.user, workers),
        # The same people, in the order `department_workers` reads them, as the
        # `colleagues` a first name is told apart among — the context
        # processor's lazy list, already read here (2026-10-28 audit, D-04).
        "colleagues": workers,
        # The row control is an assignment. Drawn by the `work.assign`
        # capability — both lawyer roles by default — and enforced by the route
        # and by `assign_matter` beneath it (docs/adr/0145 §3).
        "can_assign_owner": may_assign_work(request.user),
    }

    # Arvamused, as this page's second section. Built after the fragment branch
    # above has already returned, so a keystroke in the register's search box
    # does not pay for an opinion list nobody is going to see — and the
    # section's own keystrokes go to its own route, never through here.
    #
    # Composed, not re-implemented: every population, every count and the whole
    # archive boundary come from the selectors the standalone Arvamused
    # workspace uses. This page decides where the section sits and nothing else
    # (app/submissions/embedded.py, docs/adr/0047).
    context |= opinions.embedded_context(request)

    return render(request, "matters/matter_list.html", context)


def _assignable_first(reader: Any, people: list[User] | None = None) -> list[User]:
    """Everybody work may be given to, with the reader at the top.

    "(mina)" first because the commonest triage decision is *I will take this*,
    and a list that made somebody hunt for their own name in an alphabetical
    column would make the two-click gesture a three-click one. ``people`` is
    `assignable_business_users()` already read by the caller.
    """
    people = list(assignable_business_users()) if people is None else people
    return sorted(people, key=lambda person: (person.pk != getattr(reader, "pk", None),))


#: The register dimensions that name an institution, and what each is called on
#: screen. A parameter outside this mapping is a 404 rather than a field name
#: reflected back into the page.
#:
#: These strings are the legends the Täpsem otsing panel renders, read from here
#: rather than written into the template beside the include. The panel and the
#: HTMX fragment are the same partial, so two spellings of one legend meant the
#: control silently renamed itself the first time somebody typed into it — it
#: opened as «Asutus (saatja või adressaat)» and came back as «Asutus»
#: (docs/adr/0071).
ORGANISATION_CHOOSER_FIELDS = {
    "asutus": "Asutus (saatja või adressaat)",
    "saatja": "Saatja / algataja",
    "adressaat": "Adressaat",
}

#: How many organisations the chooser offers at a time. Enough to scan, few
#: enough that the response stays small on a catalogue with hundreds of rows.
ORGANISATION_CHOICES = 20


@login_required
@business_write_required
@require_http_methods(["POST"])
def assign_owner(request: HttpRequest, pk: Any) -> HttpResponse:
    """Give an unassigned Matter an owner, from the row it was read on.

    Nothing is done differently here from the header's own owner control: the
    same form validates the choice against `assignable_including`, and the same
    `assign_matter` service writes it, moves the open step that was following
    the previous owner — or, on a first assignment, the one nobody held — and
    records the change event. What is different is only
    where the reader ends up — back on the register, with their filters intact,
    because triaging four unassigned files should not cost four round trips
    through four Matter pages (app/matters/services.py, docs/adr/0036).
    """
    matter = get_visible_matter(request, pk)
    form = MatterFieldForm(request.POST, matter=matter)
    if not form.is_valid():
        messages.error(request, "Vigane väärtus.")
        return HttpResponseRedirect(_safe_next(request) or reverse("matters:matter_list"))

    try:
        with transaction.atomic():
            # **The owner the row showed, or nothing** (QA-WORKFLOW-03,
            # docs/adr/0166 §1): the row posts the `owner` revision it was drawn
            # with, and a colleague's assignment since is refused rather than
            # silently handed on — the same guard, under the same lock, as the
            # header's `Vastutaja`. A missing token is a conflict here too.
            matter = guard_matter_field_revision(
                matter=matter, field="owner", expected=request.POST.get("revision")
            )
            assign_matter(matter=matter, owner=form.cleaned_data.get("owner"), actor=request.user)
    except MatterFieldConflict as conflict:
        current = conflict.current
        messages.error(
            request,
            f"«{current.title}» vastutajat on vahepeal mujal muudetud — "
            + (
                f"see on nüüd {current.owner.get_short_name()}."
                if current.owner
                else "teema on nüüd vastutajata."
            )
            + " Vaata see üle ja vali uuesti.",
        )
        # A plain form on a full page, so the answer is the register again with
        # the refusal on it and the stored owner in the row — the page-level
        # form of the header's 409.
        return HttpResponseRedirect(_safe_next(request) or reverse("matters:matter_list"))
    except DomainError as error:
        messages.error(request, str(error))
    else:
        matter.refresh_from_db()
        messages.success(
            request,
            f"«{matter.title}» vastutaja on {matter.owner.get_short_name()}."
            if matter.owner
            else f"«{matter.title}» on nüüd vastutajata.",
        )

    return HttpResponseRedirect(_safe_next(request) or reverse("matters:matter_list"))


def _organisation_options(term: str) -> list[Organisation]:
    """Organisations whose name or recorded alias matches what was typed.

    The canonical catalogue, ordered by name and carrying no counts.
    Deliberately not ordered by usage and deliberately not narrowed to bodies
    that appear on Matters this reader may see: either would make the *order* or
    the *membership* of this list a statement about restricted work
    (Stage-2E.1 brief 13).

    ``Organisation`` is shared reference data that the existing pickers already
    render in full, so listing it here discloses nothing new. Aliases
    participate because they are reviewed data — searching ``MKM`` should find
    the ministry filed under its full name (master specification 14.7).
    """
    catalogue = Organisation.objects.order_by("name")
    text = term.strip()
    if text:
        catalogue = catalogue.filter(
            Q(name__icontains=text) | Q(aliases__alias__icontains=text)
        ).distinct()
    return list(catalogue[:ORGANISATION_CHOICES])


def _organisation_or_none(raw: str) -> Organisation | None:
    """The chosen body, so the chooser keeps showing it after a search."""
    organisation: Organisation | None = _named_by_pk(Organisation, raw)
    return organisation


def _organisation_choosers(params: Any) -> list[dict[str, Any]]:
    """The three institution controls the Täpsem otsing panel renders.

    One catalogue, one partial, three dimensions — built here so the panel and
    the HTMX fragment cannot drift apart in what they offer, what they call
    themselves or what they redisplay (docs/adr/0071).

    **The typed term is read from the parameters, not assumed empty.** With
    scripting on, the search box swaps itself through
    :func:`organisation_choices` and this never matters. With scripting off — or
    before HTMX has loaded, or after it has failed — pressing Enter in that box
    submits the enclosing filter form, which lands back here carrying
    ``?asutus_otsing=kliima``. Rendering the unsearched first page in answer to
    that would be the control ignoring what somebody just typed into it, and
    since the unsearched page is the first twenty bodies alphabetically, the
    institution they were looking for is precisely the one it would not show.

    ``_otsing`` is a control parameter: `_is_control_param` keeps it out of the
    chips, out of `Tühjenda kõik` and out of the search box's carried inputs, so
    reading it here does not turn it into a filter.
    """
    choosers: list[dict[str, Any]] = []
    # The three choosers read one catalogue; with no term typed — the usual
    # page — they ask it the same question. Answered once per term (D-04).
    options: dict[str, list[Organisation]] = {}
    for field, label in ORGANISATION_CHOOSER_FIELDS.items():
        term = (params.get(f"{field}{CONTROL_PARAM_SUFFIX}") or "").strip()
        chosen = params.get(field, "")
        if term not in options:
            options[term] = _organisation_options(term)
        choosers.append(
            {
                "field": field,
                "field_label": label,
                "term": term,
                # A copy per chooser, so no template mutating one changes another.
                "organisation_options": list(options[term]),
                "chosen_organisation": _organisation_or_none(chosen),
                "chosen_value": chosen,
            }
        )
    return choosers


@require_safe
@login_required
def organisation_choices(request: HttpRequest) -> HttpResponse:
    """The searchable organisation control, re-rendered for what was typed.

    A server-backed chooser rather than a select carrying every institution: the
    real catalogue runs to hundreds, and the alternative the brief rules out — a
    wall of radio buttons — is unusable at that size. No frontend library is
    introduced; this is one HTMX swap of one labelled ``<select>`` (brief 13).

    All three institution dimensions come through here, and the context is built
    by the same function the full page builds it with — so a search cannot
    answer with a differently-labelled control, a different catalogue or a
    forgotten selection (:func:`_organisation_choosers`).
    """
    field = request.GET.get("vali", "asutus")
    if field not in ORGANISATION_CHOOSER_FIELDS:
        raise Http404("Tundmatu vali.")
    chooser = next(item for item in _organisation_choosers(request.GET) if item["field"] == field)
    return render(request, "matters/partials/organisation_choices.html", chooser)


# ---------------------------------------------------------------------------
# Creating a Teema
# ---------------------------------------------------------------------------


def _may_create_test_data(request: HttpRequest) -> bool:
    """Whether `Uus teema` offers «Testandmed» (owner's decision of 2026-11-30, docs/adr/0241).

    The owner works through the shared gate's personas, so the choice is the
    department head's (`department.view_management`, the persona the owner uses for
    the department's own work) and a verified administrator's. Never a
    specialist's or a reader's: ADR 0067 took the box off the lawyers' daily
    page because there it could only be ticked by mistake, and that stands.
    Which records may be TEST is unchanged (`validate_test_classification`:
    natively created only).
    """
    from app.accounts import admin_session
    from app.accounts.enums import Capability
    from app.core.authorization import has_capability

    return has_capability(
        request.user, Capability.VIEW_DEPARTMENT_MANAGEMENT
    ) or admin_session.may_administer_accounts(request)


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def matter_create(request: HttpRequest) -> HttpResponse:
    """Create a Matter, with the files it arrived with.

    A matter arrives as a title, a document and a person, so all three are
    captured in one step. The files are read and validated *before* anything is
    written: one rejected attachment must not leave a Matter behind carrying the
    other three, which is the failure mode the intake surface already avoids
    (Stage-2E.1 brief 23).

    **A refusal keeps the files.** It did not, and that was the reported defect:
    a browser cannot put a file back into a file input, so every answer that
    re-rendered this form came back with the file area empty. Somebody who chose
    a file, was told about a valdkond they had ticked without naming, corrected
    it and pressed the button again filed a Matter with no documents — having
    been told about neither the loss nor its consequence. The bytes had reached
    the server and been validated by then; they were dropped because the answer
    was a page rather than a redirect.

    So the validated uploads are held for the length of the refusal, the
    re-rendered form carries the keys naming them, and the next attempt resumes
    them. They are unioned with anything chosen again, in the order they were
    first offered, and they go through `intake.attach_form_upload` exactly as they
    would have the first time (app/documents/pending.py).

    **And the files are read before the Teema exists.** Where the browser can
    upload, choosing a file stages it (`intake_stage`), the worker reads it
    behind the same scan gate as every other file, and what the rules find
    appears on this form while it is still being filled in. What arrives here
    is then a session identifier rather than bytes: `promote_intake_files`
    turns each staged file into one Document with one immutable version, inside
    this transaction, from the exact bytes the browser sent
    (app/matters/intake_staging.py, docs/adr/0064).

    Three paths into the same place, and they compose. Staged files first, then
    what a refusal is holding, then anything chosen again — the order somebody
    offered them in. With scripting off the first is simply empty and the page
    behaves exactly as it did before. The one overlap that is not a choice — a
    file staged into this form's session *and* still in its input, because the
    save was pressed while the upload was in flight — is filed once
    (`intake_staging.without_staged_copies`).
    """
    # «Uus teema» from «Uued eelnõud» (docs/adr/0218 §4): the candidate fills
    # what the registers say — title, sender ministry, when it appeared — as
    # the form's starting values, never as a decision. It is carried through
    # the form and closed only when this save succeeds.
    from app.register_watch import candidates as topic_candidates

    from_candidate = topic_candidates.for_create(
        request.user, (request.POST if request.method == "POST" else request.GET).get("kandidaat")
    )
    form = MatterCreateForm(
        request.POST or None,
        viewer=request.user,
        initial=topic_candidates.create_initial(from_candidate) if from_candidate else None,
        # «Testandmed» for a verified administrator only (docs/adr/0241,
        # owner 2026-11-30; the form's `data_class`).
        offer_test_data=_may_create_test_data(request),
    )
    # **No second form for the first step, and no second date.**
    #
    # Two blocks used to be bound conditionally here: a free-text `Järgmiseks`
    # panel and a `Koostan arvamuse` date box, each with its own prefix, each
    # bound only when somebody had answered it — because an unconditionally bound
    # optional form prints "See lahter on nõutav." under controls nobody touched,
    # which reads as "this is mandatory after all" (specification 3.8).
    #
    # Neither is on the page. `Järgmiseks` is answered where a lawyer changes a
    # plan, in the Teema composer, and the first step now comes from
    # `Arvamuse tähtaeg` — `MatterCreateForm.response_deadline`, a field on the
    # form above, so there is nothing extra to bind and nothing that can refuse
    # on its own (docs/adr/0094 §5, §6).
    #
    # Which also closes the collision the two blocks had with each other: a
    # Matter has one open step, so answering both had to be a refusal. One
    # question cannot disagree with itself.
    # **No `Menetluse link` here** (owner's decision of 2026-10-12, docs/adr/0130
    # amendment). A lawyer does not need to answer it while filing a Teema; the
    # link is added and corrected on the Teema page, where it always could be,
    # and every stored link is untouched. A forged `menetlus-url=` binds to
    # nothing on this page.
    uploads: list[Any] = []
    upload_refusals: tuple[str, ...] = ()
    # What an earlier refusal is holding, and which of it this attempt still
    # wants. A key the session is not holding — a stale form, a second tab, a
    # swept object — is simply not there; it is never a reason to refuse a save
    # somebody can otherwise complete (app/documents/pending.py).
    held_keys: list[str] = []
    chosen: list[Any] = []
    # The staging this attempt names, if it is this person's and still open.
    # Somebody else's, an expired one and one a Matter has already consumed all
    # read as absent, and absent is "no staged files" (app/matters/intake_staging.py,
    # task §23) — unless the form still shows staged rows: those are lost
    # files, and the save is refused naming them (FUNA-01, below).
    intake_session = (
        _requested_intake_session(request, request.POST) if request.method == "POST" else None
    )
    if request.method == "POST":
        asked = [key for key in request.POST.getlist("pending") if key]
        # Described first, so the keys carried forward are the ones this session
        # is genuinely holding and a stale form does not keep re-offering a file
        # that is no longer there.
        held_keys = [item.key for item in pending_uploads.describe(request.session, asked)]
        resumed = pending_uploads.resume(request.session, held_keys)
        chosen, upload_refusals = _read_new_matter_files(request)
        # Held first, then chosen: the order somebody offered them in. A file
        # picked again after a refusal is a second file and is filed as one —
        # the preview lists both, so nothing is deduplicated behind their back.
        uploads = [*resumed, *chosen]
        # Held and new together are one save, so they meet the aggregate
        # upload policy together: the request boundary counted only what this
        # request carried (docs/adr/0182). Sizes only; nothing is read.
        try:
            check_upload_batch([upload.size for upload in uploads])
        except DomainError as error:
            upload_refusals = (*upload_refusals, str(error))

        # **No save may silently lose a file the form still shows** (FUNA-01).
        # A staged row whose staging expired (the 12-hour grace) or was swept,
        # and a held file whose bytes are gone, used to be skipped: the Teema
        # was filed without them under an unqualified «Teema … on loodud». Now
        # the save is refused, naming each file, with everything typed kept.
        # Not for a form already saved: its replay is answered with its Teema
        # (`create_from_form`), and the first save released what it held.
        lost_files = ""
        referenced = intake_staging.referenced_staged_files(request.POST)
        if (referenced or asked) and intake_staging.spent_token(
            owner=request.user, session_id=request.POST.get("intake")
        ) is None:
            lost_staged = intake_staging.lost_staged_files(
                owner=request.user, session=intake_session, referenced=referenced
            )
            lost_held = pending_uploads.unavailable(request.session, asked)
            if lost_staged or lost_held:
                lost_files = intake_staging.lost_files_message(
                    [*lost_staged, *(name for _key, name in lost_held if name)],
                    unnamed=sum(1 for _key, name in lost_held if not name),
                )
                # Not offered again: a held file whose bytes are gone would
                # refuse the corrected save as well.
                gone = {key for key, _name in lost_held}
                held_keys = [key for key in held_keys if key not in gone]
                resumed = pending_uploads.resume(request.session, held_keys)
                uploads = [*resumed, *chosen]

        valid = form.is_valid()
        refused = bool(upload_refusals) or bool(lost_files) or not valid
        # `Arvamuse tähtaeg` is a field on `form`, so a badly typed date is
        # already counted above and comes back in its own box. There is no
        # separate next-step form left to validate (docs/adr/0094 §5).

        if refused:
            if lost_files:
                # Above the form, `role="alert"`, like every other refused save.
                form.add_error(None, lost_files)
            # One message per refused file. The messages block renders each as
            # its own paragraph, so four chosen files with three problems reads
            # as three named problems rather than as one unnamed one (QA-02).
            hold_refusals: list[str] = []
            # Everything that passed validation survives the refusal, including
            # the good half of a batch whose other half was rejected. Files
            # already held stay held — `resume` reads without consuming — so
            # only what arrived on this request has to be added. Unless the
            # volume is full: then nothing is held and the person is told
            # (docs/adr/0177).
            newly_held = pending_uploads.hold(
                request.session,
                _not_already_staged(chosen, intake_session),
                refusals=hold_refusals,
            )
            for refusal in [*upload_refusals, *hold_refusals]:
                messages.error(request, refusal)
            held_keys = [*held_keys, *(item.key for item in newly_held)]
            return render(
                request,
                "matters/matter_create.html",
                _create_context(
                    request,
                    form,
                    held_keys=held_keys,
                    # Always a token on the re-rendered form, so the corrected
                    # save is protected like the first one (ENG-074).
                    intake_session=intake_session
                    or intake_staging.open_session(owner=request.user),
                ),
                status=400,
            )

    if request.method == "POST" and form.is_valid():
        # **The save is one named use case** (HR-13): the form token, the
        # recent-duplicate check, the Teema with its files, the sent proposal,
        # the note, the links and the candidate, in that order and in one
        # transaction (`app.matters.intake.create_from_form`). What stays here
        # is the request's: what was posted, and what a refusal shows.
        try:
            created = create_from_form(
                actor=request.user,
                data=form.cleaned_data,
                data_class=form.data_class,
                # The form's one-time token (ENG-074) and the earlier tokens
                # a Back-restored page names (docs/adr/0166 §2).
                form_token=request.POST.get("intake"),
                earlier_tokens=request.POST.getlist(duplicate_intake.EARLIER_FIELD),
                confirmed=bool(request.POST.get(duplicate_intake.CONFIRM_FIELD)),
                intake_session=intake_session,
                # The display title typed on each staged row
                # (templates/matters/partials/intake_files.html).
                staged_titles=intake_staging.referenced_staged_files(request.POST),
                resumed=resumed,
                chosen=chosen,
                # `Sarnased teemad → Seo uue teemaga` and `Seo olemasoleva
                # teemaga`: one list of targets (docs/adr/0150 §3).
                link_targets=[
                    *request.POST.getlist(LINK_ON_CREATE_FIELD),
                    *request.POST.getlist(LINK_ON_CREATE_CHOSEN_FIELD),
                ],
                from_candidate=from_candidate,
            )
        except CreateFormAlreadySubmitted as replay:
            return _answer_repeated_create(request, replay.session)
        except DomainError as error:
            # An ambiguous typed sender or addressee, or any other rule the
            # services refuse. The transaction is already rolled back by the
            # time this runs, so nothing — least of all a newly created
            # institution — survives the refusal (§6).
            #
            # The files do, though, and they have to: this is the refusal
            # somebody is most likely to hit twice while they work out which
            # institution the catalogue means, and it is no more a reason to
            # take their attachment away than a mistyped valdkond is.
            # The just-filed duplicate is answered by its own block, with the
            # Teema it found and «Loo siiski uus», not as a form error.
            recent = getattr(error, "existing", None)
            if recent is None:
                form.add_error(None, str(error))
            hold_refusals = []
            newly_held = pending_uploads.hold(
                request.session,
                _not_already_staged(chosen, intake_session),
                refusals=hold_refusals,
            )
            for refusal in hold_refusals:
                messages.error(request, refusal)
            context = _create_context(
                request,
                form,
                held_keys=[*held_keys, *(item.key for item in newly_held)],
                # Always a token on the re-rendered form, so the corrected
                # save is protected like the first one (ENG-074). A refused
                # duplicate rolled its claim back, so its token is still open
                # and «Loo siiski uus» files under it exactly once.
                intake_session=intake_session or intake_staging.open_session(owner=request.user),
            )
            context["recent_duplicate"] = recent
            context["recent_duplicate_confirm_field"] = duplicate_intake.CONFIRM_FIELD
            return render(request, "matters/matter_create.html", context, status=400)

        # The save survived, so the hold is over. Released after the commit
        # rather than inside it: deleting the held bytes is not part of the
        # business operation, and a delete that failed must not take a written
        # Matter with it.
        pending_uploads.release(request.session, held_keys)
        # And the staging is over. After the commit for the same reason: the
        # Teema is written, its evidence is written, and a storage backend
        # having a bad minute must not take either with it. Anything left
        # behind is the sweeper's (`consume_session`).
        if intake_session is not None:
            intake_staging.consume_session(intake_session)

        matter = created.matter
        count = created.files
        if form.cleaned_data.get("koda_sent"):
            messages.success(
                request,
                f"Teema „{Truncator(matter.title).chars(160)}” on loodud ja saadetud "
                "Koja arvamus on salvestatud.",
            )
        elif count:
            messages.success(
                request,
                f"Teema „{Truncator(matter.title).chars(160)}” on loodud koos {count} failiga.",
            )
        else:
            messages.success(request, f"Teema „{Truncator(matter.title).chars(160)}” on loodud.")
        # Straight into the file: creation is the start of work, not the end.
        return redirect("matters:matter_detail", pk=matter.pk)

    # GET only. Every POST above returns: refused ones answer 400 from the
    # branch that holds their files, and a successful one redirects. A refusal
    # answering 200 used to make the three refusals on this page
    # indistinguishable to anything reading the status rather than the HTML.
    #
    # Each rendered form carries its own session: the staging for its files and
    # its one-time submission token (ENG-074, `intake_staging.open_session`).
    return render(
        request,
        "matters/matter_create.html",
        _create_context(
            request,
            form,
            intake_session=intake_staging.open_session(owner=request.user),
        ),
        status=200,
    )


def _sent_proposal_offered(form: Any, *, has_files: bool) -> bool:
    """Whether «Märgi saadetud Koja arvamuseks» applies to the form as it stands:
    `Õigusakt` «Koja ettepanek või pöördumine» and at least one file."""
    if not has_files or not form.is_bound:
        return False
    chosen = form.cleaned_data.get("legal_instruments") if hasattr(form, "cleaned_data") else None
    return names_koda_proposal(chosen or [])


#: What a repeated submission of an already saved `Uus teema` form is told.
CREATE_FORM_ALREADY_SUBMITTED = "See vorm on juba salvestatud — teist teemat ei loodud."


def _answer_repeated_create(request: HttpRequest, session: Any) -> HttpResponse:
    """The Teema the first submission created, not a second one.

    Where the first submission's Teema is still readable to this person, the
    answer is the page the first submission would have landed on, with a
    sentence saying why; otherwise the register. Never an error page — a
    retried request is an ordinary event, and what the person wanted exists.
    """
    messages.info(request, CREATE_FORM_ALREADY_SUBMITTED)
    matter_id = getattr(session, "matter_id", None)
    if (
        matter_id is not None
        and Matter.objects.visible_to(request.user).filter(pk=matter_id).exists()
    ):
        return redirect("matters:matter_detail", pk=matter_id)
    return redirect("matters:matter_list")


def _create_context(
    request: HttpRequest,
    form: Any,
    *,
    # **Keyword-only, all of them, and that is the point.**
    #
    # `Uus teema` grew two optional blocks in one round — `Koostan arvamuse` from
    # docs/adr/0091 and `Menetluse link` from docs/adr/0089 — and while they were
    # positional the merge that brought them together handed each block the
    # other's form. Both were `Any`, so nothing complained; what a person saw was
    # a refused save with everything they had typed gone from the page. Neither
    # block is on the page now (docs/adr/0130, amendment of 2026-10-12), and what
    # is left stays keyword-only, because the reason was never the count.
    held_keys: list[str] | None = None,
    intake_session: Any = None,
) -> dict[str, Any]:
    held_files = pending_uploads.describe(request.session, held_keys or [])
    intake = _intake_context(intake_session, answered=CurrentValues.answered_on(form))
    from app.register_watch import candidates as topic_candidates

    return {
        # «Uus teema» from «Uued eelnõud» (docs/adr/0218 §4): carried as a
        # hidden field so a refused save still closes the candidate.
        "from_candidate": topic_candidates.for_create(
            request.user,
            (request.POST if request.method == "POST" else request.GET).get("kandidaat"),
        ),
        # `Õigusakt -> Hetkeseis` guidance, for the page's script: which stages
        # stay normal for which instrument. Presentation only — nothing on the
        # write path reads it (app/workflow/stage_guidance.py, docs/adr/0130).
        # With the conservative prefill, which is this page's alone (docs/adr/0130,
        # amendment of 2026-10-09, «a stage chosen from the instrument»).
        "stage_guidance": stage_guidance_payload(prefill=True),
        # The form's own answers, so a refused save's redisplay does not propose
        # a sender over one the person has already given. On a GET the form is
        # unbound and `answered_on` is empty, which is what it was before
        # (R2-03, `app.matters.intake_suggestions.analysis.CurrentValues`).
        **intake,
        "form": form,
        # «Märgi saadetud Koja arvamuseks» drawn open by the server too — on a
        # refused save that comes back holding the instrument and files — so a
        # page whose script has not run yet does not hide what was answered. The
        # script decides it from then on (`bindSentProposal`).
        "sent_proposal_offered": _sent_proposal_offered(
            form, has_files=bool(held_files or intake.get("intake_files"))
        ),
        # The files a refusal is holding, described for the page: the same
        # filename and size the browser's own preview shows, plus the key the
        # next attempt carries them back on. Empty on every GET, so a fresh form
        # never offers somebody an attachment they abandoned an hour ago
        # (app/documents/pending.py).
        "held_files": held_files,
        # `action_form` and `opinion_action_form` were here, and both are gone with
        # the blocks they drew. `Järgmiseks` is not a question `Uus teema` asks any
        # more, and `Arvamuse tähtaeg` is a field on `form` — so the page has one
        # form for the Teema and one for the link, and nothing on it can be handed
        # somebody else's (docs/adr/0094 §5, §6).
        # `secondary_fields` is gone with the disclosure it fed. The template
        # named the primary fields and looped this tuple for the rest, which was
        # the right shape while the rest were hidden behind "+ Täpsusta teema
        # andmeid". Nothing on the page is hidden now, so every field is placed
        # by name — and a field added to the form later has to be placed
        # deliberately rather than appearing in a panel nobody opened
        # (Uus teema redesign §3).
        "today": timezone.localdate(),
        # `quick_dates` was here, for the `Millal?` chip row inside `Järgmiseks`.
        # There is no such row on this page: the one date it asks is typed, and
        # `Täna` / `Homme` / `+1 nädal` / `+2 nädalat` belong to the composer,
        # which still gets them from `quick_date_choices` in Europe/Tallinn
        # (docs/adr/0094 §6, ADR 0052 §4).
        # Which offered suggestions the person had explicitly chosen, handed
        # back untouched so a save refused for some *other* reason does not also
        # forget their decisions.
        #
        # **Echoed, never interpreted.** The server does not read this, does not
        # validate it against the analysis and does not store it: whether a
        # suggestion is in use is a fact about an unsaved form, and the browser
        # is the only thing that knows it. Deriving it here from «does the field
        # equal the suggestion» is exactly the guess this exists to avoid — a
        # person may have typed the same words by hand
        # (docs/adr/0064 amended 2026-09-12, static/js/app.js).
        "suggestion_state": _echoed_suggestion_state(request),
        # The related Matters a refused save was carrying, handed back so the
        # choice survives the refusal (docs/adr/0150 §3): the ones chosen by
        # hand as rows of the list they were chosen into, the ticked
        # suggestions as the values the cards' re-read posts back. Both are
        # re-resolved through what this reader may open — nothing invisible is
        # echoed — and both are empty on every GET.
        **_echoed_related_choices(request),
        "nav_active": "teemad",
    }


def _echoed_related_choices(request: HttpRequest) -> dict[str, Any]:
    if request.method != "POST":
        return {"related_chosen": [], "similar_ticked": []}

    def visible(name: str) -> list[Matter]:
        wanted: list[uuid.UUID] = []
        for value in request.POST.getlist(name)[:50]:
            try:
                pk = uuid.UUID(str(value))
            except ValueError:
                continue
            if pk not in wanted:
                wanted.append(pk)
        found = {
            item.pk: item
            for item in Matter.objects.visible_to(request.user).filter(
                pk__in=wanted, data_class=MatterDataClass.REAL
            )
        }
        return [found[pk] for pk in wanted if pk in found]

    return {
        "related_chosen": visible(LINK_ON_CREATE_CHOSEN_FIELD),
        "similar_ticked": [str(item.pk) for item in visible(LINK_ON_CREATE_FIELD)],
    }


#: Long enough for five fields of chosen values and their baselines, short
#: enough that a hand-made POST cannot make the next render enormous. Over the
#: limit the page comes back with no remembered choices, which is the behaviour
#: before this existed and costs a click.
SUGGESTION_STATE_LIMIT = 4000


def _echoed_suggestion_state(request: HttpRequest) -> str:
    """The browser's own unsaved selection state, on its way back to it."""
    if request.method != "POST":
        return ""
    value = request.POST.get("suggestion_state", "")
    return value if len(value) <= SUGGESTION_STATE_LIMIT else ""


# ---------------------------------------------------------------------------
# Uus teema: reading the files while the form is still open
# ---------------------------------------------------------------------------
#
# Three small routes and one fragment. Selecting a file on `Uus teema` uploads
# it before the Teema exists, the extraction worker reads it through exactly the
# parsers and the scan gate every other file goes through, and what the rules
# find appears on the form the person is still filling in (docs/adr/0064).
#
# What none of them do is create business data. No Matter, no Document, no
# version, no audit event, no search row, no Organisation. The only thing that
# exists after any of them is one person's staging session, which expires.


#: How each staged file's reading state reads on the page, and which tone it
#: takes. Words a person filing a Teema can act on, never the stored state:
#: PENDING, PROCESSING and «Teksti eraldamine ei kohaldu» are how the extraction
#: system talks to an operator, and on this surface they are noise at best
#: (task §5, `app.documents.preview` is the operator-facing vocabulary).
INTAKE_STATE_LABELS: dict[str, tuple[str, str]] = {
    ExtractionState.PENDING: ("Loen faili…", "waiting"),
    ExtractionState.PROCESSING: ("Loen faili…", "waiting"),
    ExtractionState.DONE: ("Loetud", "ok"),
    ExtractionState.FAILED: ("Ei saanud lugeda", "warn"),
    ExtractionState.NOT_APPLICABLE: ("Sisu ei loeta", "quiet"),
}


def _intake_context(
    session: Any, *, errors: Sequence[str] = (), answered: CurrentValues | None = None
) -> dict[str, Any]:
    """Everything the intake fragment renders, decided here rather than there.

    One read of the staged files answers all three questions the page asks —
    what is on the form, whether anything is still being read, and what the
    rules found — so the template judges nothing and a poll costs one pass.

    **The analysis runs only once something has been read.** While every file is
    still PENDING there is provably nothing to suggest, and running the analyser
    anyway would load the organisation catalogue and the policy vocabulary on
    every poll to produce an empty answer.
    """
    # Whether this page may say anything at all about what is *in* the files.
    #
    # Read once and consulted three times below, because the withdrawal has to
    # be one decision: a panel suppressed while the prefill markers still
    # rendered would be exactly the "invisible automatic form mutation behind a
    # hidden UI" the product decision forbids, and a reading state printed with
    # nothing to report at the end of it is a spinner that promises something
    # that is never coming (docs/adr/0091).
    offered = create_form_suggestions_offered()

    files = intake_staging.live_files(session) if session is not None else []
    rows = []
    for staged in files:
        label, tone = INTAKE_STATE_LABELS.get(staged.extraction_state, ("Loen faili…", "waiting"))
        rows.append(
            {
                "id": staged.pk,
                "filename": staged.original_filename,
                "size": human_size(staged.size_bytes),
                # «Loen faili…» / «Loetud» describe a reading whose result this
                # page no longer shows. With suggestions withdrawn the staged
                # row says what the browser's own preview and the held-file list
                # say — a name, a size and a way to drop it — because that is
                # all that is true about it here (task §1, §6).
                "label": label if offered else "",
                "tone": tone if offered else "quiet",
            }
        )

    if not files:
        state = "empty"
    elif offered and any(staged.is_reading for staged in files):
        state = "reading"
    else:
        # Never `reading` with the suggestions withdrawn, and that is what stops
        # the poll rather than a second switch in the browser: `schedule()` asks
        # again only while the panel says `reading`, so a page that never says
        # it stages its files, renders their rows once and then leaves the
        # network alone (static/js/app.js).
        state = "ready"

    assisted = None
    prefill: list[tuple[str, str]] = []
    if offered and any(staged.extraction_state == ExtractionState.DONE for staged in files):
        assisted = analyse_intake(session)
        # The same pre-fill decision `Muuda teemat` makes, asked here so that
        # the two surfaces cannot drift apart about which confidence may fill a
        # control. What differs is only who applies it: there the GET renders it
        # into an unbound form, here the browser writes it into a live one and
        # only where the person has not (task §10, §11).
        #
        # **And the analysis the panel renders is the unannotated one.** That is
        # the whole of the difference and it is deliberate. `prefill_initial`
        # marks the candidates it chose so the edit page can print «vormil
        # eeltäidetud» beside exactly those — true there, because that page
        # filled the control itself. Here the server proposes and the *browser*
        # decides, and it declines wherever somebody has already typed. Printing
        # «vormil eeltäidetud» over a box holding a person's own value would be
        # the page stating something it cannot know, and it would take away the
        # «Kasuta» they would need to change their mind.
        #
        # So every candidate is offered, and the button says what happened: it
        # is bound to the live control, so one the browser filled reads as
        # chosen and one it declined reads as available (static/js/app.js,
        # `bindSuggestionUse`).
        # `allow_title=True`, and only here. On `Uus teema` the browser can
        # see what no saved record can — whether the person has typed in the
        # Pealkiri box — so a strong formal title may fill an empty untouched
        # one, and may never touch anything else
        # (app/matters/intake_suggestions/prefill.py, task §12).
        #
        # `answered` is what the *bound* form already says, and it is empty on
        # every GET and every poll. The browser is the right judge of a live
        # control it can see somebody typing into; it is not the judge of a page
        # that has just been re-rendered, because its own record of what has
        # been touched went with the old document. A refused save used to come
        # back proposing a sender over the one the person had typed and
        # committed through `+`, and the next save then persisted both (R2-03).
        _initial, decided = prefill_initial(
            assisted,
            base={},
            current=answered or CurrentValues(),
            allow_title=True,
        )
        prefill = prefill_controls(decided)

    unreadable = ""
    if offered and files and not any(staged.is_reading for staged in files) and assisted is None:
        # Every file finished and none of them produced text. Said as one calm
        # sentence rather than as a per-file error: what a person needs to know
        # is that the automatic help is not coming and that nothing is lost
        # (task §21).
        unreadable = "Faili sisu ei õnnestunud automaatselt lugeda."

    return {
        "intake_session": session,
        "intake_files": rows,
        "intake_state": state,
        "intake_prefill": prefill,
        # Every refused file, one line each. A tuple rather than one joined
        # sentence, because the panel prints them as separate lines and the
        # create form hands each to `messages.error` on its own (QA-02).
        "intake_errors": tuple(errors),
        "intake_unreadable": unreadable,
        "assisted": assisted,
        # The template renders the reading's own furniture — the stalled and
        # abandoned sentences, the «Jätka ilma automaatse lugemiseta» button —
        # on every visit and lets CSS decide which is on screen. With the
        # reading withdrawn none of those states is reachable, so the markup
        # for them is not rendered either: a page that cannot stall must not
        # carry a sentence about stalling (`intake_panel.html`).
        "intake_suggestions_offered": offered,
    }


def _intake_fragment(
    request: HttpRequest, session: Any, *, errors: Sequence[str] = (), status: int = 200
) -> HttpResponse:
    return render(
        request,
        "matters/partials/intake_region.html",
        _intake_context(session, errors=errors),
        status=status,
    )


def _requested_intake_session(request: HttpRequest, source: Any) -> Any:
    """The staging session this request names, if it is this person's and open.

    Fail-closed in one place. Somebody else's session, an expired one and one a
    Matter has already consumed all read as absent, and the caller answers 404 —
    the refusal this application gives for a record somebody may not touch, so
    that a guessed identifier learns nothing, not even whether it named a row
    (`app.core.decorators`, task §23).
    """
    return intake_staging.get_session(
        owner=request.user, session_id=(source.get("intake") or "").strip()
    )


@login_required
@business_write_required
@require_http_methods(["POST"])
def intake_stage(request: HttpRequest) -> HttpResponse:
    """Keep the files somebody just chose, so the extractor may read them.

    The same validator the save path uses, on the same bytes: `read_upload`
    checks the size, the extension allowlist and the content signature, and a
    file that fails it is refused here exactly as it would be at `Loo teema`.
    Nothing is parsed in this request — the worker does that, behind the scan
    gate, in its own process (docs/adr/0014, docs/adr/0064).
    """
    session = _requested_intake_session(request, request.POST)
    # The staging quotas, asked first with the sizes the request declared, so
    # a request that cannot fit is answered before its files are read and
    # validated. `stage_uploads` asks again under its lock with the bytes that
    # arrived, and that answer is the one that decides (docs/adr/0177).
    declared = sum(handle.size or 0 for handle in request.FILES.getlist("files") if handle)
    over_quota = intake_staging.quota_refusal(
        owner=request.user, session=session, incoming_bytes=declared
    )
    if over_quota:
        return _intake_fragment(request, session, errors=(over_quota,))
    accepted, refusals = _read_new_matter_files(request)
    # A form left open past the grace: what it staged has expired, and the
    # answer below replaces its file list with a fresh session's. Said, so the
    # expired rows do not leave the page without a word (FUNA-01). A notice,
    # not a refusal: the file chosen now is taken.
    expired = (
        intake_staging.expired_files(
            owner=request.user, session_id=(request.POST.get("intake") or "").strip()
        )
        if session is None
        else []
    )
    notices = (intake_staging.lost_files_message(expired, refused_save=False),) if expired else ()
    if not accepted and session is None:
        # Nothing to keep and nothing to keep it in. Answered rather than
        # refused, so the page can show why the file was not taken.
        return _intake_fragment(
            request, None, errors=notices + refusals, status=400 if refusals else 200
        )

    result = intake_staging.stage_uploads(owner=request.user, uploads=accepted, session=session)
    # Both, when there are both: the files this request could not read, and
    # whatever the staging service then refused — a limit on how many may be
    # held at once is a different problem from a file that is not a PDF, and a
    # person holding one of each has to be told about both.
    return _intake_fragment(
        request,
        result.session,
        errors=notices + refusals + ((result.refusal,) if result.refusal else ()),
        status=400 if refusals else 200,
    )


@login_required
@business_write_required
@require_http_methods(["GET"])
def intake_status(request: HttpRequest) -> HttpResponse:
    """Where the reading has got to, and what has been found so far.

    A read, and small: the staged rows and whatever the rules have to say. It
    carries no file bytes and re-reads none — the point of polling this rather
    than anything else is that it costs a couple of indexed queries whatever
    the files weigh (task §22, §37).
    """
    session = _requested_intake_session(request, request.GET)
    if session is None:
        raise Http404
    return _intake_fragment(request, session)


@login_required
@business_write_required
@require_http_methods(["POST"])
def intake_remove(request: HttpRequest) -> HttpResponse:
    """Take one staged file back off the form.

    Answered with the same fragment as everything else here, so the list, the
    suggestions and what `Loo teema` would promote are recomputed together and
    cannot disagree. A file removed while it was being read stops contributing
    immediately: the analysis reads the live set (task §17).
    """
    session = _requested_intake_session(request, request.POST)
    if session is None:
        raise Http404
    if not intake_staging.remove_file(session=session, file_id=(request.POST.get("fail") or "")):
        raise Http404
    return _intake_fragment(request, session)


def _not_already_staged(chosen: list[Any], intake_session: Any) -> list[Any]:
    """What a refused save should hold: the chosen files not already staged.

    Staged files survive a refusal in their session, so holding a copy of one
    as well would put it on the re-rendered form twice and file it twice on
    the next press (`intake_staging.without_staged_copies`).
    """
    if intake_session is None:
        return chosen
    return intake_staging.without_staged_copies(chosen, intake_staging.live_files(intake_session))


def _read_new_matter_files(request: HttpRequest) -> tuple[list[Any], tuple[str, ...]]:
    """Read and validate every attachment before a single row is written.

    Reading is what validates: `read_upload` enforces the size, the MIME type
    and the signature rules the rest of the system already relies on. Doing all
    of it up front is the whole point — a Matter created with three of four
    files, and an error message about the fourth, is worse than no Matter.

    Returns what passed *and* **every** refusal, each naming the file it is
    about. It used to return the first one only, and unnamed: somebody who chose
    four files, two of them unusable, saw one file in the list and one line of
    red that did not say which file it meant — so they could not tell that a
    second one had been dropped, and found out about it one save at a time. That
    is precisely the failure this function reads everything up front to prevent,
    and stopping at the first refusal reintroduced it by a different door
    (adversarial QA 2026-09-12, QA-02).

    The good half of a batch still survives. The caller still refuses the save;
    what changes is that the person is told about all of what they have to
    replace, at once.
    """
    from app.documents.uploads import read_upload

    accepted: list[Any] = []
    refusals: list[str] = []
    for handle in request.FILES.getlist("files"):
        if not handle:
            continue
        try:
            accepted.append(read_upload(handle))
        except DomainError as error:
            # The filename first, because a refusal that does not name its file
            # is unactionable the moment there is more than one. An em dash
            # rather than a colon: the reason is already a sentence of its own.
            refusals.append(f"{handle.name} — {error}")
    return accepted, tuple(refusals)


# ---------------------------------------------------------------------------
# The Matter page
# ---------------------------------------------------------------------------


def _timeline_filter(request: HttpRequest) -> str:
    """Which slice of the chronology the reader asked for.

    A query-string value, like every other filter in this product, so a
    filtered chronology is a link somebody can send. An unknown value falls
    back to everything rather than to nothing: a hand-edited URL should show
    too much, never silently hide the file's history.
    """
    value = (request.GET.get("ajajoon") or "").strip()
    known = {key for key, _label in TIMELINE_FILTERS}
    return value if value in known else TIMELINE_FILTER_ALL


def _overview_context(request: HttpRequest, matter: Matter) -> dict[str, Any]:
    timeline_only = _timeline_filter(request)
    feedback_waits = _feedback_waits_of(request, matter)
    # One scoped read of the structured facts, shared by the chronology, the
    # process strip and whatever else asks. Built before the timeline rather than
    # beside it so the three surfaces cannot ask differently scoped questions
    # about one Matter — the rule `matter_intelligence` itself was written for.
    intelligence = matter_intelligence(matter, request.user)
    # `selectors.current_action_of`, not `workflow.services.current_next_action`.
    # The service answers "which action is open on this Matter" for the domain,
    # which is a question about the file; a *page* asks "which action may this
    # reader see", and a `NextAction` can be restricted below the Matter it
    # hangs off. Read unscoped, the Järgmiseks row printed a restricted step's
    # text and date to anybody who could open the Matter — the same leak
    # `open_action_prefetch` closed on the register row (AUTH-003).
    #
    # Read before the chronology and handed to it, because the history has to
    # know which step is open in order *not* to print it a second time, and two
    # differently scoped answers to that on one page would be a row appearing or
    # vanishing for reasons a reader could not see (docs/adr/0092 §8).
    current_action = selectors.current_action_of(matter, request.user)
    # The planned future actions this reader may see, earliest first, each with
    # its own `Muuda` form (docs/adr/0143).
    planned_actions = selectors.planned_actions_of(matter, request.user)
    for planned in planned_actions:
        planned.edit_form = PlannedActionForm(  # type: ignore[attr-defined]
            auto_id=f"id_planeeritud_{planned.pk}_%s",
            initial={"text": planned.text, "target_date": planned.target_date},
        )
        # `✓ Tehtud` on the row (docs/adr/0144 §1).
        planned.done_form = CompletePlannedActionForm(  # type: ignore[attr-defined]
            action_id=planned.pk
        )
    # An `Arvamuse järelkontroll` — current or planned — draws its own two
    # forms instead (what the check found; its day) and the line naming its
    # opinion, read through the opinion's own visibility (docs/adr/0146 §7).
    _attach_follow_up_forms([current_action, *planned_actions], request.user)
    # `Soovitatud järgmisena` — one suggestion, read once (docs/adr/0141,
    # `app.matters.plan_view`). A queued action outranks it: it is the fallback
    # when nothing is current and nothing is planned.
    recommendation = (
        None if planned_actions else recommendation_for(matter, current_action, request.user)
    )
    # The file's `Õigusakt` and its `Hetkeseis` periods, read **once** for the
    # rail's pattern, the grouped chronology and the next-stage order — three
    # readers of the same two facts (docs/adr/0131 §7). Prefetched onto the
    # Matter rather than read as keys, so the header's `Õigusakt` line
    # (`_legal_instrument_line`), built next from the same instance, reads
    # these rows instead of asking again (HR-12).
    prefetch_related_objects([matter], "legal_instruments")
    instrument_keys = frozenset(instrument.key for instrument in matter.legal_instruments.all())
    episodes = episodes_of(matter)
    # The file's pattern and current stage, resolved **once** for both surfaces.
    phases = legal_process.phase_context(matter=matter, instrument_keys=instrument_keys)
    # `Teema käik`, under the `Hetkeseis` period each act was done in
    # (docs/adr/0131 §7) — or, for a Matter that has never had a period, the
    # flat chronology paged exactly as before.
    #
    # **Bounded unless the whole history is asked for** (AUD-008, D-2): the
    # newest rows on every page view and every column re-render, every row on
    # `?kaik=koik` — «Näita kogu käik» in the section.
    whole_history = request.GET.get(TIMELINE_HISTORY_PARAM) == TIMELINE_HISTORY_ALL
    episode_timeline = matter_episode_timeline(
        matter=matter,
        user=request.user,
        only=timeline_only,
        intelligence=intelligence,
        current_action=current_action,
        episodes=episodes,
        whole_history=whole_history,
    )
    if episode_timeline is None:
        items, has_more = matter_timeline(
            matter=matter,
            user=request.user,
            limit=TIMELINE_PAGE_SIZE,
            only=timeline_only,
            intelligence=intelligence,
            current_action=current_action,
        )
    else:
        items = [item for group in episode_timeline.groups for item in group.items]
        has_more = episode_timeline.has_more
    # «Näita varasemaid» continues after the rows drawn — 30, or more where a
    # link to an older row asked for them.
    next_offset = TIMELINE_PAGE_SIZE
    # **A link to one row** (`?kirje=`, `app.matters.timeline_links`). Where the
    # row is not among the newest rows drawn, the page reads — once, bounded,
    # through the same reader-scoped chronology — where it stands and draws
    # enough rows to include it. An unknown key and one this reader may not see
    # both find nothing and leave the page exactly as it is without a key.
    linked_row = timeline_links.requested_row(request)
    if linked_row and has_more and not any(item.row_key == linked_row for item in items):
        located, located_more, index = timeline_links.locate_row(
            matter=matter,
            user=request.user,
            key=linked_row,
            only=timeline_only,
            intelligence=intelligence,
            current_action=current_action,
        )
        if index is not None and episode_timeline is None:
            next_offset = timeline_links.window_reaching(index, TIMELINE_PAGE_SIZE)
            items = located[:next_offset]
            has_more = len(located) > next_offset or located_more
        elif index is not None and not is_period_boundary(located[index]):
            # A stage move the period headings already say draws no row in the
            # grouped list, so a link to one widens nothing.
            episode_timeline = matter_episode_timeline(
                matter=matter,
                user=request.user,
                only=timeline_only,
                intelligence=intelligence,
                current_action=current_action,
                episodes=episodes,
                window=timeline_links.window_reaching(index, GROUPED_WINDOW),
            )
            if episode_timeline is not None:
                items = [item for group in episode_timeline.groups for item in group.items]
                has_more = episode_timeline.has_more
    if linked_row and episode_timeline is not None:
        # The period holding the linked row is drawn open, so the row is in view
        # without scripting too.
        for group in episode_timeline.groups:
            if any(item.row_key == linked_row for item in group.items):
                group.is_open = True
    # Each `Kaasamine` row on the chronology gets its own `Lõpeta kaasamine`
    # form, with its own ids and its own revision token. Here rather than in the
    # template because a template must not build a form, and on the record
    # rather than in this dict because there are many rows (`attach_feedback_form`).
    attach_round_positions([item.record for item in items if item.is_engagement], request.user)
    for item in items:
        if item.is_engagement:
            attach_wait_form(attach_feedback_form(item.record))
    # **The next upcoming step where no `Järgmiseks` is set**: the nearest
    # active `Oluline tähtaeg` still ahead, chosen by the one rule every surface
    # asks (`app.matters.next_step`, docs/adr/0120). From the milestones
    # `matter_intelligence` has already read and scoped, so choosing costs no
    # query.
    upcoming_step = None if current_action else upcoming_milestone(intelligence.upcoming_dates)
    # The register's own `JÄRGMISEKS`, and only where no structured action
    # exists. Read here rather than in the template so the page cannot start
    # asking the database a question of its own — and read *conditionally*,
    # because on a Matter that has a real next step neither answer is rendered
    # and both are a query for nothing (ADR 0021).
    source_instruction = "" if current_action or upcoming_step else source_instruction_for(matter)
    # Built before the dict because two entries read it: the strip renders them
    # and `matter_rail` merges the dated points into the rail.
    steps = process_steps(matter=matter, user=request.user, intelligence=intelligence)
    # The rail's own rows, read once: the rail's states, its placement and the
    # `+ Märge` offer to date a phase all read them (docs/adr/0128).
    step_rows = legal_process.timeline_step_rows(matter=matter, user=request.user)
    # Built once and read twice: the rail draws its nodes and `matter_rail`
    # merges the dated points into them.
    rail = legal_process_rail(matter=matter, user=request.user, context=phases, step_rows=step_rows)
    consistency_alerts = current_work_alerts(matter, current_action, request.user)
    return {
        **_reopen_context(matter, episodes=episodes, instrument_keys=instrument_keys),
        # `Menetluse kulg` — where the external procedure stands, which one to
        # three phases may follow, and the dated points the file actually holds.
        # A deterministic read-only projection over `Hetkeseis`, the explicit
        # stage history and — to choose the pattern — `Menetlusliik` or the
        # reviewed `Õigusakt` grouping. `None` where no pattern can be chosen or
        # where the file records nothing that places it on one, and the section
        # is then not rendered at all (app/matters/legal_process.py).
        "legal_process": rail,
        "legal_process_stopped_label": KODA_STOPPED_LABEL,
        # **The one rail.** Phases and the dated points the file holds, in one
        # ordered list — the second strip is gone and its content is here, still
        # read by `process_timeline.process_steps` and handed over rather than
        # read again (app/matters/legal_process.py `matter_rail`).
        # The phases before the first one the file reached are left out
        # (owner, 2026-11-22, `without_unused_start`).
        # With each phase's acts from `Tegevused` and the year where it
        # changes (owner, 2026-11-23, learned from the Riigikogu's strip).
        "rail_steps": rail_events.with_acts_and_years(
            without_unused_start(
                matter_rail(
                    matter=matter,
                    user=request.user,
                    rail=rail,
                    milestones=steps,
                    step_rows=step_rows,
                )
            ),
            rail_events.acts_by_phase(episode_timeline, phases.pattern),
        ),
        # Which rail items a click dates (`rail_step_date_view`): this file's
        # own phases and the steps somebody added — never an event, a sent
        # opinion or a deadline, which are records with their own surfaces.
        "rail_datable": _rail_datable_keys(phases, step_rows),
        "matter": matter,
        "current_action": current_action,
        # Read-only workflow-consistency alerts about that step, for this reader
        # — today one: a standard step the record shows done since it was set
        # (docs/adr/0161, `app.workflow.consistency`). Shown under the step only.
        "consistency_alerts": consistency_alerts,
        # A current step started from a structured standard step — «Saada Koja
        # arvamus», say — is finished through its canonical form: `✓ Tehtud`
        # opens it (docs/adr/0168 §4). Not while the record already shows the
        # work done: then the alert above asks for the plain `✓ Tehtud`.
        "current_launch": _current_step_launch(current_action, consistency_alerts),
        # Which canonical form a launched save came from — set by `?ava=` on a
        # full page and by a refusal carrying its `samm` (docs/adr/0168 §2).
        "launch": None,
        "recommendation": recommendation,
        "planned_actions": planned_actions,
        # The current step, the waiting rounds and the planned actions as one
        # list, earliest day first — the order `PRAEGUNE TEGEVUS` draws them in
        # (#525). The same records as the three entries around it, interleaved
        # for display only.
        "work_rows": chronological_rows(
            current_action=current_action,
            feedback_waits=feedback_waits,
            planned_actions=planned_actions,
        ),
        # «Planeeri järelkontroll» — each check this reopened Teema's closure
        # ended, offered to be planned again; never revived on its own (owner
        # decision D9, `app.matters.follow_up_restart`).
        "follow_up_restarts": restart_offers(
            matter, request.user, can_write=may_write_business_content(request.user)
        ),
        "upcoming_step": upcoming_step,
        # Work already scheduled in the file's own lifecycle — a round waiting
        # for feedback, a planned action — is the next step, and «Järgmine tegevus
        # on määramata» above it would contradict it (docs/adr/0144 §3). The
        # same rule `next_step.without_next_step` counts by.
        "scheduled_work": bool(feedback_waits) or bool(planned_actions),
        "source_instruction": source_instruction,
        "source_snapshot": snapshot_label() if source_instruction else "",
        "timeline_items": items,
        # The same rows in their `Hetkeseis` periods, or `None` for the flat list.
        "timeline_groups": episode_timeline.groups if episode_timeline is not None else None,
        # Older rows exist beyond the grouped read: the section offers them.
        "timeline_groups_more": episode_timeline is not None and episode_timeline.has_more,
        "timeline_history_param": TIMELINE_HISTORY_PARAM,
        # `Teema käik` — the file's course above the chronology that explains
        # it: `Tagasiside tähtaeg`, `Koja arvamus`, `Arvamuse tähtaeg`,
        # `Jõustumine`, `Lõpetatud`, the pattern's own phases, and nothing else.
        # `Alustatud` was the sixth until docs/adr/0100 §1 retired it.
        #
        # The same `intelligence` the chronology reads is handed over rather
        # than re-read, because `Jõustumine` is a structured fact with its own
        # visibility and the two surfaces must not ask differently scoped
        # questions about one Matter. `Oluline tähtaeg`
        # is deliberately not among them and keeps its own section
        # (app/matters/process_timeline.py, docs/adr/0074 §12).
        "process_steps": steps,
        # No `timeline_rows` and no `timeline_preview`. The approved target has
        # two row kinds and no folded system runs, and its `Ajajoon` head is the
        # label and the count — the preview sentence and the duplicated current
        # step are gone from it (docs/adr/0074 §16).
        "timeline_has_more": has_more,
        "timeline_next_offset": next_offset,
        "timeline_count": len(items) + (1 if has_more else 0),
        "timeline_only": timeline_only,
        "timeline_filters": TIMELINE_FILTERS,
        # The eight workspace forms, unbound. `PRAEGUNE TEGEVUS` takes one and
        # `LISA TEEMALE` takes the rest; a refused save replaces exactly one of
        # them with its bound self and opens that panel alone
        # (docs/adr/0075 §2, `workspace_forms`).
        **workspace_forms(
            current_action,
            matter=matter,
            viewer=request.user,
            ai_will_write=Helper.KODA_SAID in ai_teema.helpers_on(request),
            open_rounds=feedback_waits,
            recommendation=recommendation,
            phases=phases,
            phase_offers=_phase_date_offers(request, matter, phases, step_rows),
            next_stages=(
                offered_next_stages(matter, episodes=episodes, instrument_keys=instrument_keys)
                if matter.is_open
                else []
            ),
        ),
        # `summary_form` and `note_form` are deliberately absent: the header
        # context carries them, it is merged over this one, and reading the
        # private note twice per page is two queries for one answer.
        # The OneNote source pages are not summarised here any more: their way
        # in is `Dokumendid → Ajalooline OneNote` (owner, 20.10.2026).
        # Stage 2G's structured facts. Read through their own selector, which
        # scopes them like every other child record.
        "intelligence": intelligence,
        # Seotud materjalid: the confirmed relations and chosen background,
        # scoped to this reader. Two queries; the suggestions are not read
        # here at all (app/related_materials/selectors.py).
        "related_materials": related_materials_for(matter, request.user),
        # What the register observed *around* the outreach: how many members
        # were asked and how many answered, whether the opinion went out, and
        # whether KELLELE named more bodies than the canonical field can hold.
        #
        # Decided in Python because a template cannot tell `None` from `0`, and
        # that distinction is the whole point of the two counts: `{{ value|
        # default:"—" }}` renders a measured zero as a missing one
        # (`register_display.MemberFeedback`).
        "register_facts": register_facts_for(matter, request.user),
        # The standing `Kaasamine` section's state is gone with the section.
        # `engagement_rows`, `engagement_count`, `engagement_form`,
        # `engagement_editing`, `engagement_open` and `engagement_add_open`
        # described a list-plus-composer that docs/adr/0074 §9 folded into
        # `+ Kaasamine` and the chronology; the three templates reading them
        # had not been included by anything since, and they are removed with
        # this round rather than left to render an `EngagementForm` whose new
        # `Tagasisidet ootame kuni` box they know nothing about. A consultation
        # is read on its chronology row and corrected in place there
        # (`matters/partials/engagement_row.html`).
        # `Ülevaated / uudised`, and only the ones this Matter still owes.
        #
        # Read here for the reason everything else on this dict is: the template
        # must not be able to start querying. Planned rows only — a published
        # overview reads in the chronology, off the record that holds it, and a
        # strip that listed both would state one fact in two places
        # (docs/adr/0081 §4).
        #
        # The strip renders nothing at all when this is empty, which is the
        # ordinary case: there are no permanently visible empty sections on this
        # page (TEEMA_TARGET_SPEC §F).
        # `(record, form)`, one pair per planned row. The form is this row's own
        # — its ids are derived from the record's id, because a Matter may owe
        # several write-ups and two controls sharing an id is enough to make a
        # label reach the wrong box — and it carries the row's revision token, so
        # a publication cannot land on a plan that has moved on
        # (`_planned_website_overview_rows`).
        "planned_website_overviews": _planned_website_overview_rows(matter, request.user),
        # What a refused `Avalda` came back as. Empty on an ordinary render; a
        # refusal replaces the pair for its own row and fills these two
        # (`_website_overview_refusal`).
        "website_overview_open": "",
        "website_overview_error": "",
        # `Menetluse lingid` — where this Matter's official proceedings live.
        #
        # Read here for the reason everything else on this dict is: the template
        # must not be able to start querying. Every row, not a filtered subset,
        # because a procedural link has no lifecycle and no state that would
        # make one of them not worth showing — a Matter carries the addresses
        # it carries (docs/adr/0089 §7).
        #
        # The card renders nothing at all when this is empty, which is the
        # ordinary case on a Matter nobody has recorded one for: there are no
        # permanently visible empty sections on this page, and the one compact
        # add affordance is the launcher's own chip (TEEMA_TARGET_SPEC §F).
        #
        # `(record, form)`, one pair per row. The form is this row's own — its
        # ids are derived from the record's id, because a Matter may carry
        # several links and two controls sharing an id is enough to make a label
        # reach the wrong box — and it carries the row's revision token, so a
        # correction cannot land on a link that has moved on
        # (`_procedural_link_rows`).
        "procedural_links": _procedural_link_rows(matter, request.user),
        # What a refused `Paranda` came back as. Empty on an ordinary render; a
        # refusal replaces the pair for its own row and fills these two
        # (`_procedural_link_refusal`).
        "procedural_link_open": "",
        "procedural_link_error": "",
        "can_write": may_write_business_content(request.user),
        "quick_dates": quick_date_choices(timezone.localdate()),
        "today": timezone.localdate(),
        # `Tagasisidet ootame kuni`'s quick spans, resolved to real days here so
        # the chips can print the date each one lands on.
        "feedback_deadline_choices": feedback_deadline_choices(timezone.localdate()),
        # `✓ Tehtud` → `Millal?`'s quick spans, the same way (docs/adr/0140 §4).
        "next_step_date_choices": next_step_date_choices(timezone.localdate()),
        # The consultation rounds this file is still waiting on, newest deadline
        # last. Read here rather than in the template, like everything else on
        # this dict, and read through the child's own `visible_to`: a restricted
        # round must not put a line on `PRAEGUNE TEGEVUS` for a reader who may
        # not open it (AUTH-003, docs/adr/0086 §4).
        #
        # Beside the open step rather than instead of it. Both are true, both
        # are the reader's, and a page that showed one of them would be choosing
        # which of two facts about their day to withhold.
        "feedback_waits": feedback_waits,
        # What a `Koja arvamus` save may name as finished with it: the rounds
        # still open, each with the token the save checks it against — the waits
        # above, read once.
        "opinion_open_rounds": [
            (engagement, engagement_revision_token(engagement)) for engagement in feedback_waits
        ],
        # Requests ended «Vastatud» without a document that this opinion may be
        # named as (owner decision J-05 / FUNB-03). A callable, so the query
        # runs only where the opinion form is drawn.
        "opinion_linkable_answers": lambda: linkable_answers(matter),
        # One fresh `salvestus` per save-once form: a second save of the same
        # drawn form is refused (`workspace._spend_once`). One per form, not one
        # per page, because a draft kept in one panel across another panel's
        # save keeps the token it was drawn with (static/js/app.js
        # `keepDrafts`), and that token must still be unspent (docs/adr/0167,
        # amendment of 2026-10-17).
        "save_once_tokens": {key: uuid.uuid4() for key in SAVE_ONCE_FORMS},
    }


def _current_step_launch(current_action: Any, alerts: Sequence[Any]) -> Any:
    """`step_launch.Launch` for a current step whose work has a canonical form.

    Only a plain current `DO` step started from a structured standard step,
    still ahead, with no alert saying the record already shows it done. One
    query, and only when the step carries a plan step at all.
    """
    if current_action is None or current_action.plan_step_id is None or alerts:
        return None
    if current_action.follow_up_id is not None:
        return None
    step = current_action.plan_step
    if step is None or not step.is_open:
        return None
    return step_launch.launch_for_step(step)


@require_safe
@login_required
def matter_detail(request: HttpRequest, pk: Any) -> HttpResponse:
    matter = get_visible_matter(request, pk)
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    # The `Saatja` checkboxes iterate the institution catalogue the bar's forms
    # have already read (`workspace_forms`, the same `order_by("name")`), so the
    # header's own lazy read of it is never evaluated on this page (HR-12).
    context["organisations"] = context["organisation_catalogue"]
    # `?ava=…` — a structured step's control without scripting: the page with
    # its canonical form open (docs/adr/0168 §2). Reads only; writes nothing.
    step_launch.apply_open_request(request, matter, context)
    context["tab"] = "teema"
    context["nav_active"] = "teemad"
    # «Tagasi tulemustesse», only when this page was opened from a narrowed
    # Teemad list (`app.matters.return_link`).
    context["results_return_url"] = results_return_url(request)
    return render(request, "matters/matter_detail.html", context)


@require_safe
@login_required
def matter_registers(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Registritest»: the register watch on this one Teema (owner, 2026-11-21).

    The Teema tab's column context as well, because the rail stands beside this
    column exactly as it does there: switching tabs must not move it. The
    findings and the watch come from `app.register_watch.views.teema_panel`,
    which reads only what `pending_for` lets this reader see.
    """
    from app.register_watch.views import teema_panel

    matter = get_visible_matter(request, pk)
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    context.update(teema_panel(request.user, matter))
    context["tab"] = "registrid"
    context["nav_active"] = "teemad"
    return render(request, "matters/matter_registers.html", context)


@require_GET
def matter_ai(request: HttpRequest, pk: Any) -> HttpResponse:
    """«AI»: what the switched-on AI helpers prepared for this one Teema (ADR 0255).

    Owner, 16.12.2026. The same wrapper, header and rail as `Registritest`. The
    findings come from `app.ai_helpers.teema.panels`, which reads opinions and
    Kaasamised through `visible_to` for this reader; a Teema with nothing to show
    (or every helper off) answers 404, as a tab that is not drawn should.
    """
    matter = get_visible_matter(request, pk)
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    if context["ai_waiting"] is None:
        raise Http404(AI_NOT_HERE)
    context["ai_panels"] = ai_teema.panels(request.user, matter)
    context["ai_may_decide"] = may_write_business_content(request.user)
    context["tab"] = "ai"
    context["nav_active"] = "teemad"
    return render(request, "matters/matter_ai.html", context)


@business_write_required
@require_http_methods(["POST"])
def matter_ai_decide(request: HttpRequest, pk: Any, helper: str, finding: Any) -> HttpResponse:
    """«Kinnita» or «Jäta kõrvale» one finding on the «AI» tab, as the signed-in writer.

    The finding must belong to this Teema, its helper must be switched on, and the
    reader must see the opinion or Kaasamine it rests on; anything else is 404.
    The decision goes through the helper's own service, which writes the Teema
    through the ordinary services (`set_policy_areas`, `change_track`,
    `update_engagement`) and refuses a decided or stale finding.
    """
    from app.ai_helpers import survey_match, switches, valdkond
    from app.ai_helpers.models import SurveyMatch, ValdkondProposal

    matter = get_visible_matter(request, pk)
    chosen = {
        "valdkond": Helper.VALDKOND,
        "kusimustik": Helper.SURVEY_MATCH,
    }.get(helper)
    if chosen is None or not switches.is_on(chosen):
        raise Http404(AI_NOT_HERE)
    decision = request.POST.get("otsus")
    try:
        if chosen == Helper.VALDKOND:
            proposal = ValdkondProposal.objects.filter(pk=finding, matter=matter).first()
            if proposal is None:
                raise Http404(AI_NOT_HERE)
            if decision == "kinnita":
                valdkond.accept(proposal, actor=request.user)
                messages.success(request, "Valdkond ja menetlusliik lisati teemale.")
            elif decision == "jata":
                valdkond.dismiss(proposal, actor=request.user)
                messages.success(request, "Ettepanek jäeti kõrvale.")
            else:
                raise DomainError("Tundmatu otsus.")
        else:
            match = SurveyMatch.objects.filter(
                pk=finding, engagement__in=ai_teema._engagements(request.user, matter)
            ).first()
            if match is None:
                raise Http404(AI_NOT_HERE)
            if decision == "kinnita":
                survey_match.accept(match, actor=request.user)
                messages.success(request, f"Küsimustik {match.survey_id} seoti kaasamisega.")
            elif decision == "jata":
                survey_match.dismiss(match, actor=request.user)
                messages.success(request, f"Küsimustiku {match.survey_id} ettepanek jäeti kõrvale.")
            else:
                raise DomainError("Tundmatu otsus.")
    except DomainError as refusal:
        messages.error(request, str(refusal))
    return HttpResponseRedirect(
        reverse("matters:matter_ai", kwargs={"pk": matter.pk}) + f"#ai-{chosen.lower()}"
    )


@business_write_required
@require_http_methods(["POST"])
def matter_ai_decide_key(request: HttpRequest, pk: Any, helper: str) -> HttpResponse:
    """A decision on a finding of a helper that brings its own section (ADR 0264).

    ``helper`` is the slug the helper registered (`ai_teema.DECIDERS`); the finding
    (``leid``) and the pressed button (``otsus``) are in the body. The helper must be
    switched on and the reader must see the Teema; the helper's own function refuses a
    finding that is not this Teema's (404) or one already decided.
    """
    from app.ai_helpers import switches

    matter = get_visible_matter(request, pk)
    ai_teema.load()
    found = ai_teema.DECIDERS.get(helper)
    if found is None or not switches.is_on(found[0]):
        raise Http404(AI_NOT_HERE)
    chosen, decide = found
    try:
        note = decide(
            request.user,
            matter,
            str(request.POST.get("leid", "")),
            str(request.POST.get("otsus", "")),
            request.POST,
        )
        if note:
            messages.success(request, note)
    except DomainError as refusal:
        messages.error(request, str(refusal))
    return HttpResponseRedirect(
        reverse("matters:matter_ai", kwargs={"pk": matter.pk}) + f"#ai-{chosen.lower()}"
    )


def _legal_instrument_line(matter: Matter) -> list[str]:
    """`Õigusakt` as the rail reads it: the labels, with `Muu` carrying its text.

    **The fact this application asked for and never once read back.** `Uus
    teema` asks which instrument a Matter concerns, `Muuda teemat` corrects the
    answer, the search index carries it and `Seotud materjalid` matches on it —
    and no surface a lawyer *reads* a Matter from showed it at all. Somebody
    could file a Matter as a `Määrus`, reopen it the next morning, and find
    nothing on the page saying they had (post-QA R2-08).

    `Muu` is a real vocabulary row here rather than a checkbox beside one
    (docs/adr/0070 §8), so `legal_instrument_other` is folded *onto* that row —
    `["Määrus", "Muu: rohepöörde tegevuskava"]` — rather than appended after it
    as a fourth nameless value. Deciding that here keeps the vocabulary's own
    key out of a template, which is the one place a rename would not be found.

    Free text with no `Muu` row is a state both forms refuse and no importer
    produces. It is still rendered, on a row of its own, because a rendering
    that silently drops a stored value because its shape was unexpected is how
    a data problem becomes invisible.

    Ordered by the vocabulary's `sort_order`, so two Matters carrying the same
    pair list them the same way round. Read here rather than in the template for
    the reason `matter_policy_areas` is: the rail renders on all three Matter
    surfaces, and `.all()` inside a loop would be a query per render of each.
    """
    other = (matter.legal_instrument_other or "").strip()
    labels: list[str] = []
    matched = False
    for instrument in matter.legal_instruments.all():
        # Onto the *first* `Muu` row only. There are three of them now — version
        # 1.0's `Muu` and the reviewed `Muu siseriiklik` and `Muu ELi dokument`
        # — and `legal_instrument_other` is one column, so a Matter carrying two
        # of them would otherwise read as having said the same sentence twice
        # (docs/adr/0090 §3).
        if instrument.key in OTHER_LEGAL_INSTRUMENT_KEYS and other and not matched:
            labels.append(f"{instrument.label_et}: {other}")
            matched = True
        else:
            labels.append(instrument.label_et)
    if other and not matched:
        labels.append(f"Muu: {other}")
    return labels


def _opinion_rail_deadline(matter: Any, viewer: Any) -> Any:
    """The `Arvamuse tähtaeg` `KOJA ARVAMUS` shows while no opinion exists, or None.

    Display only. «An opinion exists» is any send this reader may see that went
    out (`historically_sent`), with or without a file — so a letter recorded
    without its bytes still keeps the deadline off this card.
    """
    if matter.response_deadline is None:
        return None
    from app.submissions.models import Submission

    sent = Submission.objects.filter(matter=matter).visible_to(viewer).historically_sent()
    return None if sent.exists() else matter.response_deadline


#: The Matter tab an htmx request was sent from, read off `HX-Current-URL`.
DOCUMENTS_TAB_PATH = "/dokumendid/"


def _on_documents_tab(request: HttpRequest) -> bool:
    """Whether the page that sent this request is a Matter's `Dokumendid` tab.

    The header is shared by both tabs, and only `Teema` has a `#teema-vaade`
    column to answer into.
    """
    return DOCUMENTS_TAB_PATH in request.headers.get("HX-Current-URL", "")


#: The `Registritest` tab's path, read like `DOCUMENTS_TAB_PATH`.
REGISTERS_TAB_PATH = "/registrid/"


def _on_registers_tab(request: HttpRequest) -> bool:
    """Whether the page that sent this request is a Matter's `Registritest` tab."""
    return REGISTERS_TAB_PATH in request.headers.get("HX-Current-URL", "")


#: The «AI» tab's 404: a finding not on this Teema, or a helper switched off.
AI_NOT_HERE = "Seda AI leidu siin ei ole."

#: The «AI» tab's path (owner, 16.12.2026), read like `DOCUMENTS_TAB_PATH`.
AI_TAB_PATH = "/ai/"


def _on_ai_tab(request: HttpRequest) -> bool:
    """Whether the page that sent this request is a Matter's «AI» tab."""
    return request.headers.get("HX-Current-URL", "").rstrip("/").endswith(AI_TAB_PATH.rstrip("/"))


def _without_column(request: HttpRequest) -> bool:
    """Whether the asking tab has no Teema column for a header save to redraw."""
    return _on_documents_tab(request) or _on_registers_tab(request) or _on_ai_tab(request)


def register_waiting_count(user: Any, matter: Matter) -> int:
    """`Registritest`'s badge; imported here, like the other register reads, lazily."""
    from app.register_watch.views import waiting_count

    return waiting_count(user, matter)


def _open_tab(request: HttpRequest) -> str:
    if _on_documents_tab(request):
        return "dokumendid"
    if _on_ai_tab(request):
        return "ai"
    return "registrid" if _on_registers_tab(request) else "teema"


def _date_order_confirmation(request: HttpRequest) -> dict[str, Any]:
    """The confirming button for a header date save the warning stopped.

    Posts exactly what was submitted, to where it was submitted, with
    `kinnita_kuupaevad` — so the revision it carried still guards it
    (docs/adr/0166 §4).
    """
    return {
        "url": request.path,
        "fields": date_order.repost_fields(request.POST),
        "flag": date_order.CONFIRM_FIELD,
        "label": date_order.CONFIRM_LABEL,
    }


def _closure_hold_context(request: HttpRequest, matter: Matter, *, held: bool) -> dict[str, Any]:
    """The banner of a closure Lovable made and Juristid holds (TL-02).

    Counts only (`LiveWork.phrases`), so it says nothing about a record the
    reader may not open. The release form only for somebody who may release
    (`may_release`: the owner here; an administrator releases in Haldus), and
    only while the synchronisation writes (`sync_writes`). In COMPARE the
    banner is informational: what would be held once it writes, no release
    and no promise about the night (lead decision 12.11.2026, review P2-1)."""
    if not held or not matter.is_open:
        return {}
    from app.legacy_import.lovable_closure_hold import (
        may_release,
        release_preview,
        sync_writes,
    )
    from app.matters.closure_work import (
        CLOSURE_HOLD_BANNER,
        CLOSURE_HOLD_DONE,
        CLOSURE_HOLD_HELP,
        CLOSURE_HOLD_PROPOSED,
        CLOSURE_HOLD_PROPOSED_NO_WORK,
        CLOSURE_HOLD_RELEASE_LABEL,
        CLOSURE_HOLD_RELEASE_TIP,
        joined_phrases,
    )

    preview = release_preview(matter)
    if preview is None:
        return {}
    writes = sync_writes()
    return {
        "closure_hold": {
            "writes": writes,
            "proposed": CLOSURE_HOLD_PROPOSED,
            "proposed_no_work": CLOSURE_HOLD_PROPOSED_NO_WORK,
            "read_at": preview.read_at,
            "banner": CLOSURE_HOLD_BANNER,
            # What is live now, not what the night counted: work finished today
            # is no longer named.
            "phrases": joined_phrases(preview.local),
            "done": CLOSURE_HOLD_DONE,
            "since": preview.hold.since,
            "help": CLOSURE_HOLD_HELP,
            "statement": preview.statement,
            "digest": preview.digest,
            "label": CLOSURE_HOLD_RELEASE_LABEL,
            "tip": CLOSURE_HOLD_RELEASE_TIP,
            # Not offered where it would be refused: outside APPLY, or when a
            # newer stored reading disagrees (review P3-E).
            "can_release": writes and not preview.stale and may_release(request.user, matter),
        }
    }


#: The header's inline editors that post a revision back (ENG-028), read together.
HEADER_REVISION_FIELDS = (
    "policy_areas",
    "source_organisations",
    "brief_summary",
    "stage",
    "owner",
    "received_date",
)


def _header_context(request: HttpRequest, matter: Matter) -> dict[str, Any]:
    # One read for the private note: its body fills the box and its `updated_at`
    # fills `Salvestatud HH:mm`.
    note_record = personal_note_record(matter=matter, author=request.user)
    can_write = may_write_business_content(request.user)
    # The six inline editors' revisions (ENG-028): the row's columns read once.
    revisions = matter_field_revisions(matter, HEADER_REVISION_FIELDS)
    # **What Lovable owns is read-only here** on a synchronised Teema (audit
    # 2026-11-11 TL-01): its editors are not drawn, an `i` says where the value
    # is changed, and the services refuse it anyway
    # (`app.matters.source_ownership`). Read once, here, because the header,
    # the rail and `PRAEGUNE TEGEVUS` all ask.
    own = ownership(matter)
    if not matter.is_open and own.held:
        # A held closure frees nothing once the Teema is closed (TL-02, review
        # P3-2): «Ava uuesti» is not offered after a release.
        from app.legacy_import.lovable_closure_hold import effective_ownership

        own = effective_ownership(matter, own)
    return {
        "matter": matter,
        # A closure from Lovable held for Juristid-only work (TL-02): asked only
        # where the lock already found an open hold on the closure, so a Teema
        # without one pays no query for it.
        **_closure_hold_context(request, matter, held="close" in own.held),
        "source_owned": own.active,
        # Per field: what is locked now (a field under an open hold is not),
        # and the line that says why a held one is editable.
        "source_locked": own.locked,
        "source_held_note": own.held_note,
        "source_owned_notice": SOURCE_OWNED_NOTICE,
        "lovable_commencement_ids": lovable_commencement_ids(
            matter, source_owned=own.locks("commencement")
        ),
        # The open tab, which the header's tab bar marks (`aria-current`, the
        # underline). The header is redrawn by every inline edit and by saves
        # that send it out of band, and an answer drawn without this left both
        # tabs unmarked until a reload (QA-BROWSER-01). A full page sets its own
        # after this; a fragment answers for the page that asked.
        "tab": _open_tab(request),
        # `Koja ettepanek või pöördumine` — said on the meta line, and the two
        # incoming dates it does not have are not offered (docs/adr/0151 §3).
        "koda_initiative": is_koda_initiative(matter),
        "koda_initiative_label": KODA_INITIATIVE_LABEL,
        # **`Kustuta` only where deleting can succeed** (docs/adr/0120, UQ-13).
        # Asked of `plan_matter_deletion` — the plan `matter_delete` renders and
        # `delete_matter` rebuilds under the row lock — so the header states the
        # authoritative answer rather than a template's guess at it, and a file
        # that has records whose history is kept for good is not offered an act
        # that can only end on «Seda teemat ei saa kustutada». Only for a writer:
        # nobody else is shown the control, so nobody else pays for the walk. The
        # route keeps every refusal it had; hiding the link is an offer withheld,
        # not the guard (docs/adr/0096 §4).
        #
        # **Not the whole plan any more** (AUD-002). The walk was most of a
        # writer's page (105–109 queries, 127–205 ms) to decide one link, so the
        # offer asks `deletion_may_be_offered`'s handful of `EXISTS` instead; the
        # plan is built where it is acted on — the confirmation page and
        # `delete_matter` under the lock — and refuses whatever the offer did
        # not ask about (docs/adr/0120 §7, amended 2026-10-10). Still a callable,
        # so the check runs only where `header.html` is drawn.
        #
        # **And only to somebody who may delete permanently** (docs/adr/0165,
        # owner decision D6): the department head, or a writer granted the
        # capability by name. A specialist is not offered the link at all.
        "can_delete": functools.cache(
            lambda: (
                can_write
                and may_delete_permanently(request.user)
                and deletion_may_be_offered(matter)
            )
        ),
        # No `submission_count`. The tab that displayed it is gone, and a count
        # nothing renders is a query nothing needs.
        "document_count": Document.objects.filter(matter=matter).visible_to(request.user).count(),
        # The `Registritest` tab's badge: documents the register watch found and
        # nobody has decided yet (docs/adr/0217). One count, none when closed.
        "register_waiting": register_waiting_count(request.user, matter),
        # The «AI» tab (owner, 16.12.2026): None draws no tab; otherwise the
        # number of findings waiting. One query while every helper is off.
        "ai_waiting": ai_teema.tab_badge(request.user, matter, ai_teema.switched_on(request)),
        # The inline owner control. Current department workers plus this
        # Matter's own owner, so a file held by a departed colleague still says
        # who holds it and can still be handed to somebody who is here — the
        # same population `MatterFieldForm` validates against, because a select
        # offering more than the form accepts is a save that fails on submit
        # (app/accounts/selectors.py).
        "owners": assignable_including(matter.owner),
        # The offered vocabulary plus whatever this Matter already stands in,
        # for the reason the owner list above is widened: a select offering less
        # than the form accepts refuses the value it is displaying, and
        # `Hetkeseis` being optional that refusal would read as a cleared stage
        # rather than as an error (app/workflow/selectors.py, docs/adr/0032
        # §Amendment).
        "stages": stages_including(matter.stage),
        "organisations": Organisation.objects.order_by("name"),
        # Resolved once here rather than read off the Matter inside the loop
        # over every organisation: the sender checkboxes iterate the whole
        # reference table, and a membership test that re-queried per row would
        # be an N+1 nobody notices until the institution list grows.
        "selected_sender_ids": matter.source_organisation_ids,
        # No `tracks` and no `visibilities`. The rail rows that read them are
        # gone with the questions the two Teema forms stopped asking, and a
        # vocabulary handed to a template that draws no control is how a
        # withdrawn question survives its own removal (docs/adr/0097 §3).
        # No `current_action` either. The header band no longer shows the next
        # step — the Järgmiseks row does — and the overview context reads it
        # once for both.
        # The governed vocabulary plus whatever this Matter already carries, so
        # a file classified years ago under a retired area still shows it and
        # can still be corrected (app/taxonomy/vocabulary.py).
        "policy_area_choices": selectable_policy_areas(),
        "selected_policy_area_ids": {area.pk for area in matter.policy_areas.all()},
        # What each inline whole-value editor was rendered against, posted back
        # with it and checked under the Matter lock (ENG-028).
        # Read above: the row's four columns in one query (HR-12).
        "policy_areas_revision": revisions["policy_areas"],
        "senders_revision": revisions["source_organisations"],
        "summary_revision": revisions["brief_summary"],
        # What the header's `Hetkeseis` menu showed, sent back with the choice
        # and with the closure confirmation (docs/adr/0156).
        "stage_revision": revisions["stage"],
        # `Vastutaja` and `Saabus` carry theirs since QA-WORKFLOW-03: a stale
        # choice must not reverse a colleague's (docs/adr/0166 §1).
        "owner_revision": revisions["owner"],
        "received_revision": revisions["received_date"],
        # **`+ Saabus` starts from today only on ordinary open work** (D5,
        # docs/adr/0166 §5). On a closed file or an archive record today is
        # never a plausible arrival day, and one Salvesta would store an
        # invented historical date; the box starts empty there.
        "received_prefill_today": matter.is_open and matter.record_mode != RecordMode.ARCHIVE,
        "matter_policy_areas": list(matter.policy_areas.all()),
        "matter_legal_instruments": _legal_instrument_line(matter),
        # A title, `Õigusakt` or `Saabus` Lovable has wrong, while it still does.
        "lovable_error_lines": lovable_error_lines(matter),
        # **The header's `Tähtaeg` is `Arvamuse tähtaeg`, and only that.** The
        # approved target reads `Saabus` and `Tähtaeg` as a pair — when it
        # arrived, when Koda's answer is due — so the slot cannot be filled by
        # whichever `MatterImportantDate` happens to be nearest
        # (TEEMA_TARGET_SPEC §B, docs/adr/0074 §2). The work model answers that
        # broader question for the surfaces that ask it (`work_items`).
        "response_deadline": selectors.response_deadline_of(matter, request.user),
        # The deadline's history and the form's choices. Callables, cached, so
        # only a surface that draws them pays: the header asks for the last
        # ended one when no deadline is current, the rail lists them all, and
        # the editor offers the sent opinions to a writer
        # (`app/matters/response_deadlines.py`).
        "deadline_revision": deadline_revision(matter),
        "ended_deadlines": functools.cache(lambda: ended_deadlines(matter, request.user)),
        "answerable_submissions": functools.cache(
            lambda: answerable_submissions(matter, request.user) if can_write else []
        ),
        "summary_form": BriefSummaryForm(initial={"brief_summary": matter.brief_summary}),
        # The rail travels with the header — it is on all three Matter surfaces
        # — so the private note and the write flag are read here rather than
        # three times over.
        # Prefixed, because the composer's own field is called `body` too and
        # two `id="id_body"` on one page break every `for=` on both of them —
        # the composer's textarea was announcing itself as "Tegevuse kirjeldus
        # Märkmed".
        "note_form": PersonalNoteForm(
            prefix=NOTE_PREFIX,
            initial={
                "body": note_record.body if note_record is not None else "",
                # Which version this box was filled from, so the autosave can be
                # refused rather than allowed to overwrite a newer one (QA-09).
                "revision": personal_note_revision(note_record),
            },
        ),
        # When this reader's own note was last written, for the `Salvestatud
        # HH:mm` hint. `None` on a Matter they have never made a note on, and the
        # hint renders nothing at all rather than a placeholder.
        "note_saved_at": note_record.updated_at if note_record is not None else None,
        "can_write": can_write,
        # **The header's `Hetkeseis` control is for an open file** (RULE-03).
        # `can_write` says what this person may do; a closed Matter keeps its
        # stage until `Ava uuesti`, which the closed banner offers, and the
        # service refuses any other move — so the closed header states the
        # stage rather than inviting a save that can only be refused. Not
        # `can_write` itself: other corrections on a closed file stay allowed.
        "can_change_stage": can_write and matter.is_open and not own.locks("stage"),
        # The rail renders on every Matter surface, so what the rail reads is
        # read here rather than three times over. Each opinion file with the
        # send that tells it apart and its working documents (docs/adr/0129 §9).
        "opinion_rail": opinion_rail(matter, viewer=request.user),
        # `KOJA ARVAMUS` states the `Arvamuse tähtaeg` until Koda has sent an
        # opinion on this file, and never after — a later request's deadline
        # is the header's and the process strip's (owner's round, 2026-10-07).
        "opinion_rail_deadline": _opinion_rail_deadline(matter, request.user),
        "today": timezone.localdate(),
    }


@require_safe
@login_required
def matter_position(request: HttpRequest, pk: Any) -> HttpResponse:
    """The retired per-Matter `Arvamused` address, kept so bookmarks still work.

    What this page was is now two things that already existed. An opinion is a
    file, so it is a row on **Dokumendid** — badged `Arvamus`, carrying the date
    it went out and who it went to, with the send's own details and
    `Võta tagasi` behind the row's `⋯`. Finding an opinion *across* the
    department is still the Arvamused workspace at `/arvamused/`, which this
    change does not touch (docs/adr/0047, docs/adr/0061).

    What it was in between those two was a third copy of the same letter, under
    a heading that repeated the rail above it, with the file's checksum, its
    byte size and the archive importer's match reasoning printed under every
    row — and `Võta tagasi` as the most prominent control on a reading surface.

    **A redirect and not a 404**, because the contract this route owes is that
    an old link still reaches the Matter's opinion material — not that a page
    keeps existing. It lands on Dokumendid filtered to `Arvamus`, so a reader
    who saved this address to see one Matter's opinions still opens exactly
    that; the drafts block and `Seotud arhiivikirjad` render there regardless of
    the filter, so nothing the old page listed is missing from where it lands.

    **Authorization first.** `get_visible_matter` runs before anything is
    reversed, so an unauthorized caller gets the same 404 they always did rather
    than a redirect that confirms the Matter exists — the whole reason that
    helper answers 404 instead of 403.

    Temporary rather than permanent, deliberately: a 301 is cached by the
    browser until it is cleared, and this address should keep passing through a
    view that checks who is asking.
    """
    matter = get_visible_matter(request, pk)
    return redirect(opinions_url(matter))


def _historical_context(matter: Any, user: Any) -> dict:
    """Historical source material for a Matter, or nothing at all.

    Imported lazily: `app.legacy_import` imports the matters app, and doing this
    at module scope closes the circle. A Matter with no OneNote history gets an
    empty dict and the templates render nothing — a heading over an empty list
    reads as a data-quality problem rather than as an absence (Stage-2D 35).
    """
    from app.legacy_import.historical_views import historical_summary

    return historical_summary(matter, user)


def _lovable_source_links(matter: Any) -> list[dict[str, str]]:
    """The OneNote page a Lovable-imported Teema's register row linked, if any.

    Read from the immutable `MatterSourceReference`, exactly as Lovable held it,
    and only an ``https://`` address: a stored value is a link to follow, never
    markup or a script scheme (docs/adr/0191 §6). The page behind it is not
    fetched; the reader's own Microsoft sign-in decides what they see.

    **The newest observation's link** (docs/adr/0192 §5): when the nightly
    synchronisation sees Lovable point at another page it appends a new
    reference beside the pilot's, which stays as it was, and the Teema links
    where Lovable links now.
    """
    from app.legacy_import.lovable_pilot import SOURCE_SYSTEM
    from app.legacy_import.models import MatterSourceReference

    urls = (
        MatterSourceReference.objects.filter(matter=matter, source_system=SOURCE_SYSTEM)
        .exclude(onenote_url="")
        .order_by("-created_at")
        .values_list("onenote_url", flat=True)
    )
    return [{"url": url} for url in urls[:1] if url.startswith("https://")]


#: The `aasta` value of the OneNote files whose addition date is unknown.
UNKNOWN_YEAR = "teadmata"


def with_list_dates(documents: Any) -> Any:
    """Annotate and order Dokumendid rows by the date each row prints (docs/adr/0206).

    * ``onenote_imported`` — the OneNote capture or archive import brought this
      file (an `IMPORTED` `LegacySourceResourceImport` row names it);
    * ``onenote_added_at`` — when the source says it was added to OneNote
      (`LegacySourceResource.source_added_at`, the block's creation time), or
      ``None`` when the source has none: never the import, the copy or the
      block's modification time;
    * ``list_at`` — the row's date: ``onenote_added_at`` for an imported file,
      ``created_at`` (the upload) for every other one, ``None`` for an imported
      file with no known addition time.

    * ``onenote_date_conflict`` — the import rows naming this file disagree on
      its addition time. It then reads as unknown and says why; no MIN or MAX
      is chosen for it.

    Ordered newest first by ``list_at``, the undated OneNote files after every
    dated row (where they claim nothing), ties by upload, then by id, so a page
    boundary never moves between two loads. A person's upload keeps its own date
    and its order among the other uploads.
    """
    from django.db.models import (
        Case,
        Count,
        DateTimeField,
        Exists,
        IntegerField,
        OuterRef,
        Subquery,
        Value,
        When,
    )
    from django.db.models.functions import Coalesce

    from app.legacy_import.source_pages import LegacySourceResourceImport, ResourceImportState

    imports = LegacySourceResourceImport.objects.filter(
        document=OuterRef("pk"), state=ResourceImportState.IMPORTED
    )
    distinct_dates = (
        imports.order_by()
        .values("document")
        .annotate(n=Count("resource__source_added_at", distinct=True))
        .values("n")[:1]
    )
    return (
        documents.annotate(
            onenote_imported=Exists(imports),
            onenote_dates=Coalesce(Subquery(distinct_dates, output_field=IntegerField()), Value(0)),
        )
        .annotate(
            onenote_date_conflict=Case(
                When(onenote_dates__gt=1, then=Value(True)),
                default=Value(False),
            ),
            onenote_added_at=Case(
                When(
                    onenote_dates=1,
                    then=Subquery(
                        imports.exclude(resource__source_added_at__isnull=True)
                        .order_by("created_at")
                        .values("resource__source_added_at")[:1]
                    ),
                ),
                default=Value(None),
                output_field=DateTimeField(),
            ),
        )
        .annotate(
            list_at=Case(
                When(onenote_imported=True, then=F("onenote_added_at")),
                default=F("created_at"),
                output_field=DateTimeField(),
            )
        )
        .order_by(F("list_at").desc(nulls_last=True), "-created_at", "-pk")
    )


#: How many evidence rows the Dokumendid table renders before it offers
#: "Näita rohkem". A file with forty documents is real; forty rows above the
#: fold is not what somebody opening the tab is looking for.
DOCUMENT_PAGE_SIZE = 12


#: What each Dokumendid filter is called on the chip that removes it.
DOCUMENT_FILTER_LABELS: dict[str, str] = {
    "otsi": "Otsing",
    "roll": "Roll",
    "aasta": "Aasta",
}


def _document_filter_chips(params: Any, *, roll_labels: dict[str, str]) -> list[dict[str, str]]:
    """The active Dokumendid filters, each with the link that takes it off.

    **A count under a heading has to say what it counted.** Attaching evidence to
    an opinion redirects to this page carrying `?roll=arvamus`, so `Failid` came
    back reading «1 faili» on a Matter holding nine — technically the filtered
    result count, and visually indistinguishable from the total. Nobody had
    asked for a filter; the redirect applied one on their behalf, and the only
    thing on the page admitting it was a `<select>` further up (post-QA R2-13).

    The filter is not removed: landing on the opinion you just filed, with the
    other eight files out of the way, is what the redirect is *for*. What is
    added is the sentence saying so, in the chip language the register already
    uses — name the filter, name its value, and make the chip itself the way
    back (`_active_filters`, templates/matters/partials/register_results.html).

    `roll` is displayed through the menu's own labels, so the chip reads
    «Roll: Arvamus» rather than «Roll: arvamus» or, worse, the stored
    `KODA_SUBMISSION_FINAL` a saved link may still carry.
    """
    chips: list[dict[str, str]] = []
    for name, label in DOCUMENT_FILTER_LABELS.items():
        value = (params.get(name) or "").strip()
        if not value:
            continue
        without = params.copy()
        without.pop(name, None)
        chips.append(
            {
                "name": name,
                "label": label,
                "value": roll_labels.get(value, value) if name == "roll" else value,
                "remove_query": without.urlencode(),
            }
        )
    return chips


def _role_filter_choices() -> list[tuple[str, str]]:
    """The Roll filter's vocabulary, with `Arvamus` where the stored role was.

    `KODA_SUBMISSION_FINAL` is substituted rather than added beside, for two
    reasons. It is an implementation label and a lawyer should never read one;
    and it is the *narrower* of the two questions — it cannot express "…or the
    exact file of a sent opinion", which is the other half of what an opinion is
    (`app/submissions/opinions.py`). Offering both would put two options on the
    menu that look like synonyms and are not.

    Substituted in place rather than moved to the front: the rest of the list
    keeps the order it has always had, and reordering a menu is how somebody's
    muscle memory picks the wrong filter.
    """
    return [
        (OPINION_ROLE_FILTER, "Arvamus")
        if value == DocumentRole.KODA_SUBMISSION_FINAL
        else (value, label)
        for value, label in DocumentRole.choices
    ]


def _upload_role_choices() -> list[tuple[str, str]]:
    """The upload panel's roles, over the *stored* vocabulary.

    The filter may invent a value because it only has to survive a round trip
    through the query string. This select posts a `Document.role`, so every
    value here is a real one.

    Narrower than the filter in two respects. `UPLOAD_ROLES_NOT_OFFERED` is
    dropped here and nowhere else, so a role that is no longer a sensible thing
    to *choose* is still a role a stored document may *have*. And
    `UPLOAD_REFUSED_ROLES` — `Arvamus` — is dropped because the upload service
    refuses it: a file filed here under it was an opinion nobody had said was
    sent, and the Chamber's opinion is recorded on the Teema page with its send
    (docs/adr/0061, amendment of 2026-09-27). The filter still offers `Arvamus`,
    because finding the opinions a Matter holds is exactly what it is for.
    """
    return offered_document_roles()


def _document_display_name(document: Any) -> str:
    """What the row prints as the file's name — the title, or the filename.

    The same choice the template makes, made once here so the duplicate check
    and the rendering cannot disagree about which string is on the page.
    """
    if document.title:
        return str(document.title)
    version = document.current_version
    return str(version.original_filename) if version is not None else ""


def _mark_duplicate_names(documents: Sequence[Any]) -> None:
    """Give rows that print the same name something that tells them apart.

    Two different files both called `dup.txt` rendered as four cells identical
    in every visible column — name, role, date, person — and the stored bytes
    were correct and distinct all along. The defect was display ambiguity, so
    the fix is display (QA-016).

    **Nothing is rejected.** Identical filenames and identical bytes are both
    legitimate evidence acts: a ministry sends the same annex twice, a
    colleague files a copy under a second step. This only makes them
    distinguishable.

    **Human-readable, and nothing internal.** The upload's own clock time, which
    a person recognises from their mail client and their download folder, and
    the file's size — never a storage key, a UUID or a path. An ordinal is the
    last resort and is used only where two rows are otherwise identical down to
    the minute, because «(1)» says nothing about the file and is worth printing
    only when the alternative is silence.

    Set on rows the page already holds, so it costs no query: the duplicate
    check reads the same list that is about to be rendered.
    """
    seen: dict[str, list[Any]] = {}
    for document in documents:
        # Keyed in NFC: the same name spelled with decomposed letters is the
        # same name on the page, and exactly the twin this exists to mark
        # (ENG-088).
        key = unicodedata.normalize("NFC", _document_display_name(document))
        seen.setdefault(key, []).append(document)

    for rows in seen.values():
        if len(rows) < 2:
            continue
        marks: list[str] = []
        for document in rows:
            parts = [timezone.localtime(document.created_at).strftime("%H:%M")]
            version = document.current_version
            if version is not None and version.size_bytes:
                parts.append(human_size(version.size_bytes))
            marks.append(" · ".join(parts))
        for index, (document, mark) in enumerate(zip(rows, marks, strict=True), start=1):
            # An ordinal only where the mark itself repeats — two files of the
            # same size uploaded in the same minute.
            document.duplicate_hint = mark if marks.count(mark) == 1 else f"{mark} · {index}."


@require_safe
@login_required
def matter_documents(request: HttpRequest, pk: Any) -> HttpResponse:
    """The file workspace: immutable evidence, then living working references.

    The two are queried together and split in Python — one query, one ordering
    — because `has_working_document` is a property of the row rather than a
    column, and the tab has to be able to say how many of each there are before
    it decides what to render.

    Filename search, role and year are ordinary query-string filters, like the
    register's: a filtered view is a link somebody can send.

    **This is also where a Matter's opinions live** since the separate
    per-Matter Arvamused page was retired. An opinion is a file, so it is a row
    in this table with an `Arvamus` badge, the date it went out and who it went
    to; the send's own details and every write action sit behind that row's `...`
    and in the collapsed `Arvamused` block under the table. What the page does
    *not* do is print the evidence mechanics again — the checksum, the importer's
    match reasoning, the version and the size a second time — which is what made
    the retired surface a third copy of the same letter (docs/adr/0061).

    The table is four columns: `Fail`, `Roll`, `Kuupäev`, `Lisas`. `Versioon`
    and `Maht` went the same way as the mechanics above, and the per-version
    prefetch went with them: nothing on this page reads a document's history any
    more, so asking for every version of every row was a query bought for a cell
    that is not rendered. The history is on the document's own page, which loads
    it for the one document a reader is looking at.
    """
    matter = get_visible_matter(request, pk)
    documents = (
        Document.objects.filter(matter=matter)
        .visible_to(request.user)
        # `matter` too (ENG-079): every row's Piiratud badge asks
        # `is_restricted`, which reads the parent Matter's visibility, and without
        # the join that was one query per document — 70 on a dense `?koik=1`.
        .select_related("current_version", "created_by", "matter")
    )
    # Each row's own date and what kind of date it is, ordered by it
    # (docs/adr/0206): a file the OneNote import brought reads on the day it
    # was added to OneNote, every other file on its upload day as before.
    documents = with_list_dates(documents)

    term = (request.GET.get("otsi") or "").strip()
    role = (request.GET.get("roll") or "").strip()
    year = (request.GET.get("aasta") or "").strip()

    # Which documents are the Chamber's opinion, asked once for the whole page.
    # The badge, the filter and the per-row send all read this one answer, so no
    # arrangement of them can disagree about what an opinion is.
    opinion_ids = opinion_document_ids(matter, viewer=request.user)
    sends = sent_submission_by_document(matter, viewer=request.user)

    # A saved `?roll=KODA_SUBMISSION_FINAL` link keeps working and is read as
    # the union rather than as the bare role. It returns a strict superset of
    # what it used to — everything the role matched, plus the sent opinions
    # whose file was never reclassified — which is what somebody who saved that
    # link was looking for, and it leaves the menu below agreeing with the URL
    # instead of showing «Roll — kõik» over an active filter.
    if role == DocumentRole.KODA_SUBMISSION_FINAL:
        role = OPINION_ROLE_FILTER

    if term:
        # Both sides in NFC (ENG-088). The term as typed, and the stored names
        # at read time: a file named on a Mac holds `õ` as two code points, and
        # that row cannot be rewritten.
        #
        # Then folded, as every other list a reader narrows by typing is
        # (`folded_contains`, QA26-ARCH-09): «markused» finds «Märkused» here
        # as it does in the header search, Arvamused and Ajaloolised kirjad
        # (FUNB-08).
        needle = unicodedata.normalize("NFC", term)
        documents = documents.annotate(
            title_nfc=NFC("title"),
            filename_nfc=NFC("current_version__original_filename"),
        ).filter(folded_contains(needle, "title_nfc", "filename_nfc"))
    if role == OPINION_ROLE_FILTER:
        documents = documents.filter(pk__in=opinion_ids)
    elif role in DocumentRole.values:
        documents = documents.filter(role=role)
    # A year PostgreSQL can compare with, or no year filter. `isdigit()` alone
    # let `999999999999` through to a `bigint out of range` (ENG-046); the
    # chip below names the year only when it was applied.
    applied_year = bounded_int(year, default=0, minimum=1, maximum=9999)
    if year == UNKNOWN_YEAR:
        # The OneNote files whose source has no addition time (owner decision
        # D8): a year of their own to find them by, never a year guessed.
        documents = documents.filter(onenote_imported=True, onenote_added_at__isnull=True)
    else:
        year = str(applied_year) if applied_year else ""
        if applied_year:
            documents = documents.filter(list_at__year=applied_year)

    # The filters as they were actually applied, which is what the chips name
    # and what their removal links rebuild. `koik` is deliberately not carried:
    # taking a filter off starts the list again from the top, the same way the
    # register drops `leht` (`_active_filters`).
    applied_filters = QueryDict(mutable=True)
    for name, value in (("otsi", term), ("roll", role), ("aasta", year)):
        if value:
            applied_filters[name] = value

    # Counted and sliced in the database (ENG-125). The table shows twelve rows
    # of evidence, and a Matter holding hundreds used to load every one of them
    # — and every working reference — to throw all but twelve away.
    # `has_working_document` is `sharepoint_item_id` being set, so the split is
    # a column filter rather than a property read per row.
    evidence = documents.filter(sharepoint_item_id="")
    working = list(documents.exclude(sharepoint_item_id=""))
    show_all = request.GET.get("koik") == "1"
    evidence_total = evidence.count()
    visible_evidence = list(evidence if show_all else evidence[:DOCUMENT_PAGE_SIZE])

    # `Seotud kirje` — the record each file on this page was captured with, from
    # the explicit links and nothing else, read once for the page and through
    # both ends' visibility (JUR-CASE-12, docs/adr/0129 §10).
    contexts = related_records(visible_evidence, viewer=request.user)
    for document in visible_evidence:
        # Resolved per row here rather than in the template, so the page cannot
        # start asking the database a question of its own inside a loop.
        document.is_opinion = document.pk in opinion_ids
        document.opinion_send = sends.get(document.pk)
        document.related_records = contexts.get(document.pk, [])
        document.role_label = (
            "Arvamus"
            if document.role == DocumentRole.KODA_SUBMISSION_FINAL
            else document.get_role_display()
        )
    _mark_duplicate_names(visible_evidence)

    # Opinion files this Matter holds that no Submission has ever accounted for.
    # They are the candidates for «Registreeri saatmine», and the only reason
    # that control is still on this page at all: a file uploaded as `Arvamus`
    # before that choice left `Lae dokument` records that Koda has it, never that
    # Koda sent it, and only a person can close that gap (§18). Nothing creates
    # a new one — the upload refuses the role — so on almost every Matter this
    # list is empty and the block it feeds is not rendered (docs/adr/0061,
    # amendment of 2026-09-27).
    #
    # The rule lives in `unregistered_opinion_documents` rather than here,
    # because it also lived in `app/submissions/views.py` — and a candidate rule
    # written as two list comprehensions is one that gets fixed in one of them.
    # A draft's own final evidence is excluded by it: that file's correct
    # operation is `Märgi saadetuks` on the draft below, and offering it here as
    # well produced a second, parallel SENT Submission for the same bytes, on a
    # Matter that then read `1 koostamisel` beside a sent opinion of the same
    # text (R2-01).
    unregistered = unregistered_opinion_documents(matter, viewer=request.user)
    drafts: list[Any] = open_drafts(matter, viewer=request.user)
    # `Märgi saadetuks` asks who the letter goes to, on each draft that has its
    # file, opening on the addressees the draft already names (ENG-041).
    for draft in drafts:
        if draft.final_version_id:
            draft.send_form = MarkSentForm(draft=draft)

    # Historical letters already filed onto this Matter. Imported lazily for the
    # same reason `_historical_context` is: `app.legacy_import` imports the
    # matters app, and a module-level import here would close the circle.
    from app.legacy_import.opinion_links import archive_letters_for_matter

    # The rail stands beside the files as on the other two tabs (owner,
    # 2026-11-22), so the Teema column's context is read here too.
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    context.update(
        {
            "source_links": _lovable_source_links(matter),
            "tab": "dokumendid",
            "nav_active": "teemad",
            "evidence_documents": visible_evidence,
            "evidence_total": evidence_total,
            "evidence_hidden": max(evidence_total - len(visible_evidence), 0),
            "working_documents": working,
            "document_roles": _role_filter_choices(),
            "upload_roles": _upload_role_choices(),
            # Only the years this Matter actually has files from. A dropdown
            # offering ten empty years is a dropdown that teaches people the
            # filter does not work.
            # Asked of the database, in the active zone (Europe/Tallinn) — the
            # same year `created_at__year` filters on above and the row's date
            # prints. In UTC a file uploaded 1.01 at 00:30 was offered as the
            # year before and then filtered out of it (bounty A-03).
            #
            # The year of each row's own date (docs/adr/0206), so a 2021
            # OneNote file is offered under 2021 and not under its import year.
            "document_years": list(
                documents.exclude(list_at__isnull=True)
                .annotate(list_year=ExtractYear("list_at"))
                .order_by("-list_year")
                .values_list("list_year", flat=True)
                .distinct()
            ),
            "document_year_unknown": documents.filter(
                onenote_imported=True, onenote_added_at__isnull=True
            ).exists(),
            "document_filters": {"otsi": term, "roll": role, "aasta": year},
            "document_filters_active": bool(term or role or year),
            # Built from the *applied* values rather than from `request.GET`, so
            # the chip says what actually narrowed the table: a saved
            # `?roll=KODA_SUBMISSION_FINAL` link was read as the opinion union
            # above, and a chip echoing the raw parameter would name a filter
            # the page is not running (post-QA R2-13).
            "document_filter_chips": _document_filter_chips(
                applied_filters, roll_labels=dict(_role_filter_choices())
            ),
            "working_document_form": WorkingDocumentForm(),
            # Each add form's one-time token (`salvestus`): a replayed or
            # double-sent save of the same drawn form adds no second Document
            # (`documents.services.spend_document_form`).
            "document_save_once_tokens": {"dokument": uuid.uuid4(), "toodokument": uuid.uuid4()},
            "can_write": may_write_business_content(request.user),
            # Two different questions, and this page has to ask both.
            #
            # `can_write` is about the **reader**: may this person record
            # business content anywhere. `can_add_content` is about the
            # **Matter** as well: a closed teema accepts no new canonical
            # content from normal interactive work — no upload, no new opinion,
            # no registered send, and no advancing of a draft that is sitting
            # there. Reopening it is how work continues, and the banner above
            # the table offers exactly that (docs/adr/0075 §12).
            #
            # It hides controls; it decides nothing. Every route behind them
            # takes the Matter's row lock and refuses a closed one on its own,
            # because the browser that posts may be holding a page from before
            # the closure (`app/submissions/services.py`,
            # `app/documents/services.py`).
            #
            # Reading is untouched: the files, the sent opinions, their
            # details, `Ava`, `↓` and the archive letters are all still here.
            "can_add_content": may_write_business_content(request.user) and matter.is_open,
            "historical": _historical_context(matter, request.user),
            # Unfinished opinion records from before the Dokumendid creation
            # surface was retired, and nothing else. The block that reads these
            # renders only when one of them exists, offers no way to start a new
            # opinion, and never lists the sent opinions already in the table
            # above it. A new opinion is `Lisa teemale → Koja arvamus`.
            "opinion_drafts": drafts,
            "unregistered_opinions": unregistered,
            "register_form": RegisterSentOpinionForm(
                prefix=REGISTER_PREFIX, documents=unregistered
            ),
            # Two different kinds of record, and the weaker one is kept visually
            # apart from the file table. A canonical Submission says Koda sent an
            # opinion; an archive letter says we hold a file somebody judged to
            # concern this Matter, with no date or recipient promoted to a
            # canonical fact. `archive_letters_for_matter` asks `may_read_archive`
            # itself and answers with an empty list where it must, so a reader
            # without the corpus gets no rows, no count and no hint there are any
            # (docs/adr/0028, docs/adr/0056).
            "archive_letters": archive_letters_for_matter(matter, reader=request.user),
            **_reopen_context(matter),
        }
    )
    return render(request, "matters/matter_documents.html", context)


def _reopen_context(
    matter: Matter, *, episodes: Any = None, instrument_keys: Any = None
) -> dict[str, Any]:
    """«Ava uuesti»'s stage picker, for the closed banner — and nothing for an open Matter."""
    if matter.is_open:
        return {"reopen_form": None}
    offered = offered_reopening_stages(matter, episodes=episodes, instrument_keys=instrument_keys)
    return {"reopen_form": ReopenForm(offered=offered)}


# ---------------------------------------------------------------------------
# HTMX actions
# ---------------------------------------------------------------------------


def _render_overview(
    request: HttpRequest,
    matter: Matter,
    status: int = 200,
    *,
    header_out_of_band: bool = False,
) -> HttpResponse:
    """Re-render the whole overview column.

    One render from one set of queries, so `Järgmiseks` and the timeline can
    never show different pictures of the same save.

    ``header_out_of_band`` appends the header band to the same response, marked
    `hx-swap-oob`, for the one save that changes the header wholesale — a
    closure, which moves the state badge. Every other answer carries two small
    out-of-band fragments instead, `Hetkeseis` and the `Dokumendid` count: the
    two header facts a column save can move, since `+ Märge` may set the stage
    and any save may carry a file (ENG-091). The rest of the header is left
    alone, because re-rendering it would rebuild five inline editors on every
    note somebody writes (docs/adr/0074 §10).
    """
    # The instance a view fetched before its service ran is not the row the
    # service locked and wrote: a `+ Märge` that moved the stage wrote it on
    # `locked_matter`, and this one would render the stage it had before.
    matter.refresh_from_db(fields=["stage"])
    if _on_registers_tab(request) or _on_documents_tab(request) or _on_ai_tab(request):
        # A rail save on `Registritest` or `Dokumendid` (a `Menetluse link`,
        # say; the rail stands on both since 2026-11-22) answers into
        # `#teema-vaade`, which there holds the register column. Drawing the
        # Teema column under the `Registritest` marker would be the wrong page;
        # the save is stored, so the tab is simply drawn again.
        response = HttpResponse(status=status)
        response["HX-Refresh"] = "true"
        return response
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    # The column exists only on `Teema`, so an answer that carries it answers
    # for that tab — on both branches below. Set only on the second until
    # QA-BROWSER-01, so a save sending the whole header out of band drew a tab
    # bar with neither tab marked.
    context["tab"] = "teema"
    # The rows this save wrote, marked so the page can show — briefly, and only
    # now that the server has confirmed it — where the saved record landed
    # (`app.matters.timeline_links.saved_row_keys`).
    context["timeline_saved_keys"] = timeline_links.saved_row_keys(request, matter, status)
    body = render_to_string("matters/partials/overview.html", context, request=request)
    if header_out_of_band:
        context["header_out_of_band"] = True
        body += render_to_string("matters/partials/header.html", context, request=request)
    else:
        # The two facts in the header a column save can move: `Hetkeseis`, which
        # `+ Märge` may set, and the `Dokumendid` count, which any save carrying
        # a file raises. Each is its own small out-of-band fragment, so the
        # header states what the save just stored without the header's inline
        # editors being rebuilt under the person (ENG-091).
        context["stage_out_of_band"] = True
        context["tabs_out_of_band"] = True
        body += render_to_string("matters/partials/header_stage.html", context, request=request)
        body += render_to_string("matters/partials/tabs.html", context, request=request)
        if context.get("can_write"):
            # The ⋯ menu appears with the first file, and the first file
            # usually arrives through exactly this kind of save
            # (QA-BROWSER-07). Its slot is drawn only for a writer, so only a
            # writer is sent it.
            context["menu_out_of_band"] = True
            body += render_to_string("matters/partials/header_menu.html", context, request=request)
    return HttpResponse(body, status=status)


def _named_engagement_context(form: EngagementForm, posted: Any) -> dict[str, str]:
    """`url` and `note` for `correct_engagement`, each only if the POST carried its box."""
    return {name: form.cleaned_data.get(name) or "" for name in ("url", "note") if name in posted}


#: How `Tühista` asks for a `Kaasamine` row back in its read state.
#:
#: The same two constants `edit_entry_view` uses, under their own names because
#: the two rows are two swap targets and a shared spelling would suggest one
#: control opens both (`ENTRY_READ_PARAM`).
ENGAGEMENT_READ_PARAM = "vaade"
ENGAGEMENT_READ_VALUE = "lugemine"
ENGAGEMENT_READ_QUERY = f"?{ENGAGEMENT_READ_PARAM}={ENGAGEMENT_READ_VALUE}"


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


def _engagement_feedback_form(
    engagement: MatterEngagement, data: Any = None, files: Any = None
) -> EngagementFeedbackForm:
    """One round's `Lõpeta kaasamine` form, with ids nothing else can share.

    Per record, exactly as `_engagement_edit_form` is: a chronology may show
    several waiting rounds at once, and two controls sharing an id is enough to
    make a label reach the wrong textarea.

    Filled from the record, because a round may already carry feedback somebody
    typed when they created it — an empty box would invite them to overwrite
    their own words with nothing. A bound form ignores `initial`, so a refused
    completion comes back carrying what was typed.

    **``files`` is not optional in practice, and the parameter exists because
    leaving it out was silent.** This form declares `attachments`, and a Django
    form bound with `data` alone never sees an upload — `cleaned_data` holds an
    empty list, the service is handed nothing, and a PDF a member sent in is
    discarded with no error and no row anywhere. `Lõpeta kaasamine` was the one
    file-bearing form in the product bound without `request.FILES`. The binding
    is done here rather than at the call site so the answer cannot go missing
    again on a second caller.
    """
    auto_id = f"id_kaasamine_{engagement.pk}_tagasiside_%s"
    form = (
        EngagementFeedbackForm(data, files, auto_id=auto_id)
        if data is not None
        else EngagementFeedbackForm(
            initial={
                "feedback_received": engagement.feedback_received,
                "revision": engagement_revision_token(engagement),
            },
            auto_id=auto_id,
        )
    )
    # The file control's id, per record, **overriding the widget's own**.
    # `workspace_attachments` puts a fixed `id` in the widget's attrs precisely
    # because six of these render on one page, and an explicit attrs id beats
    # `auto_id` in `BoundField.id_for_label` — so a Matter waiting on three
    # rounds would otherwise render three inputs called
    # `id_kaasamine_tagasiside_failid` and the second `<label for>` would open
    # the first round's picker. Mutating `fields` is safe: Django deep-copies
    # `base_fields` per instance (docs/adr/0075 §2).
    form.fields["attachments"].widget.attrs["id"] = f"id_kaasamine_{engagement.pk}_tagasiside"
    return form


def attach_wait_form(
    engagement: MatterEngagement, *, form: EngagementWaitForm | None = None
) -> MatterEngagement:
    """Hang this round's `Ootan tagasisidet` form on the record, or nothing.

    On the record rather than in the context, for the reason
    :func:`attach_feedback_form` gives: the chronology renders many rounds from
    one loop, and a single context variable would give every row the same form
    with the same ids and the same revision token.

    Offered only on a round **filed as history** — the one kind that is neither
    open nor completed (docs/adr/0132). ``None`` for every round with a
    lifecycle: an open one is already waiting, with or without a deadline, and
    moving or adding its deadline is a correction that lives on `Muuda`; a
    completed one is not reopened from here.

    The `row_id` is the record's own primary key, so two waiting-eligible rounds
    on one page do not share `id_ootus_feedback_deadline` — the duplicate-id
    defect docs/adr/0086 §6 names for the completion form.
    """
    offered = not engagement.lifecycle_tracked
    engagement.wait_form = (  # type: ignore[attr-defined]
        (
            form
            if form is not None
            else EngagementWaitForm(
                # The version this row was rendered from, so a save whose record
                # has moved on since can be refused rather than silently
                # overwriting it — the token `_engagement_feedback_form` seeds
                # for the same reason.
                initial={"revision": engagement_revision_token(engagement)},
                row_id=f"-{engagement.pk}",
            )
        )
        if offered
        else None
    )
    return engagement


def attach_feedback_form(
    engagement: MatterEngagement,
    *,
    form: EngagementFeedbackForm | None = None,
    open_panel: bool = False,
) -> MatterEngagement:
    """Hang this round's `Lõpeta kaasamine` form on the record, or nothing.

    **On the record rather than in the context, because the chronology renders
    many of them.** A Matter may be running three consultations at once, and
    `matters/partials/engagement_row.html` is included once per row from inside
    a loop — so a single context variable would give every row the same form,
    with the same ids and the same revision token, and pressing `Lõpeta` on the
    second round would post the first one's version (docs/adr/0086 §6).

    One name, set by both callers: the page render walks its timeline items
    through here, and the fragment view does the same for the one row it is
    answering, so a row cannot mean different things on the two paths.

    ``None`` for a round that is not open — a round filed as history and one
    somebody finished both get no control, and the template asks this rather
    than re-deriving the state. An open round with no deadline gets it like any
    other (docs/adr/0132).
    """
    engagement.feedback_form = (  # type: ignore[attr-defined]
        form
        if form is not None
        else (_engagement_feedback_form(engagement) if engagement.has_open_feedback_wait else None)
    )
    engagement.feedback_form_open = open_panel  # type: ignore[attr-defined]
    # `+ Lisa fail` on a round still collecting answers, beside `Lõpeta`
    # (historical regression, UX-006): adding a paper finishes nothing.
    engagement.evidence_form = (  # type: ignore[attr-defined]
        EngagementEvidenceForm(record=engagement) if engagement.has_open_feedback_wait else None
    )
    return engagement


def _row_saved(request: HttpRequest, matter: Matter, record: Any, status: int) -> bool:
    """Whether this answer is a successful save that wrote ``record``.

    The in-place twin of the column's `data-salvestatud`: the row's own
    renderer answers `Muuda`, its `Tühista` and its save alike, and only the
    last of them — a 2xx POST whose audit rows name the record — marks it
    (`app.matters.timeline_links.saved_row_keys`).
    """
    return str(record.pk) in timeline_links.saved_row_keys(request, matter, status)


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


def _with_current_work_rows(
    request: HttpRequest,
    matter: Matter,
    response: HttpResponse,
    *,
    redraw: Sequence[Any] = (),
) -> HttpResponse:
    """`response` with `PRAEGUNE TEGEVUS`'s date-ordered list out of band.

    ``redraw`` names follow-up checks (`NextAction` ids) whose rows the save
    itself changed, so the page's own element would be the stale one: they
    are sent drawn in full — day, words, controls, the opinion's line — and
    without `hx-preserve`. Every other row keeps the page's element, with
    whatever is typed in it.
    """
    # The round's answer changes what `PRAEGUNE TEGEVUS` says it is waiting on:
    # finished, given a reply-by day, or a deadline moved or cleared. Only the
    # row is swapped, so the zone's date-ordered list rides along out of band
    # (`matters/partials/current_work_rows.html`) — re-read now, after the
    # write, for every open round on the file, so a second open round stays
    # listed and a moved deadline takes its new place among the steps (#525).
    # The current step and the planned rows go as read-only lines marked
    # `hx-preserve`: the page keeps its own elements for them, forms and
    # anything typed in them included, and only their position is new. A closed
    # file draws no such list, so nothing is sent for one.
    if matter.is_open and request.headers.get("HX-Request"):
        current_action = selectors.current_action_of(matter, request.user)
        planned_actions = selectors.planned_actions_of(matter, request.user)
        # Only rows this reader is drawn anyway: `redraw` narrows the
        # preservation and never adds a row the scoped reads left out.
        named = set(redraw)
        fresh = [
            action
            for action in (current_action, *planned_actions)
            if action is not None and action.follow_up_id and action.pk in named
        ]
        _attach_follow_up_forms(fresh, request.user)
        response.content += render_to_string(
            "matters/partials/current_work_rows.html",
            {
                "matter": matter,
                "work_rows": chronological_rows(
                    current_action=current_action,
                    feedback_waits=_feedback_waits_of(request, matter),
                    planned_actions=planned_actions,
                ),
                # `Tehtud` on each waiting line is a write control.
                "can_write": may_write_business_content(request.user),
                "oob": True,
                "redraw_rows": {action.pk for action in fresh},
                # A redrawn current check brings the read-only alerts drawn
                # under the step, as the page render does (docs/adr/0161).
                "consistency_alerts": (
                    current_work_alerts(matter, current_action, request.user)
                    if current_action is not None and current_action in fresh
                    else []
                ),
            },
            request=request,
        ).encode(response.charset or "utf-8")
    return response


#: The `LISA TEEMALE` forms that carry a save-once token (`salvestus`), by
#: their `workspace_forms` key: `Koja arvamus` since docs/adr/0135, every
#: compact door since owner decision D3 of 2026-10-17 (docs/adr/0167,
#: amendment of 2026-10-17; JQA-005).
SAVE_ONCE_FORMS = (
    "koda_opinion_form",
    "add_engagement_form",
    "engagement_reply_form",
    "important_date_form",
    "effective_date_form",
    "work_victory_form",
    "other_form",
    "meeting_form",
    "closure_form",
)


def _posted_once_token(request: HttpRequest) -> Any:
    """The drawn form's `salvestus` token, ``None`` when absent, a refusal when garbled."""
    return _posted_uuid(request, "salvestus")


def _posted_uuid(request: HttpRequest, name: str) -> Any:
    """A UUID the form posted under ``name``, ``None`` when absent, a refusal when garbled."""
    raw = (request.POST.get(name) or "").strip()
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError as error:
        raise DomainError("Vigane valik.") from error


def _named_rounds_to_finish(request: HttpRequest, matter: Matter) -> list[tuple[Any, str]]:
    """The rounds a `Koja arvamus` save names to finish, as ``(id, revision)`` pairs.

    Only rounds of this Matter this reader may see; any other id refuses the
    save rather than being skipped, so the person learns their choice did not
    stand (`workspace._named_open_rounds` checks the rest under the lock).
    """
    pairs: list[tuple[Any, str]] = []
    for raw in dict.fromkeys(request.POST.getlist("lopeta_kaasamine")):
        engagement_id, _, revision = raw.partition(":")
        try:
            pairs.append((uuid.UUID(engagement_id), revision))
        except ValueError as error:
            raise DomainError(workspace.ROUND_NOT_OPEN) from error
    if not pairs:
        return []
    visible = set(
        MatterEngagement.objects.visible_to(request.user)
        .filter(matter=matter, pk__in=[pk for pk, _ in pairs])
        .values_list("pk", flat=True)
    )
    if any(pk not in visible for pk, _ in pairs):
        raise DomainError(workspace.ROUND_NOT_OPEN)
    return pairs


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


def _feedback_waits_of(request: HttpRequest, matter: Matter) -> list[MatterEngagement]:
    """The open rounds `PRAEGUNE TEGEVUS` lists for this reader, in its order.

    A round with no deadline is listed too, after the dated ones: it is open
    work with no due date, never a date of today (docs/adr/0132). One reading
    for the page render and for a round's own answer, so the two cannot list
    different rounds.
    """
    return list(
        work_items.open_feedback_waits(request.user)
        .filter(matter=matter)
        .order_by(F("feedback_deadline").asc(nulls_last=True), "pk")
    )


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


def _named_action_id(request: HttpRequest, matter: Matter, form: Any) -> Any:
    """The step a ticked `Märgi praegune tegevus tehtuks` names, or ``None``.

    Read off the form's `complete_action`, which is absent unless the box was
    ticked. **Fetched through `visible_to` before it reaches a service**, the
    rule `complete_current_action` already follows: an identifier for a step
    restricted below this reader — or on another Matter — answers 404, the same
    answer a guessed one gets, rather than a refusal that confirms it exists
    (AUTH-003). Whether the visible step is still *the open one* is not asked
    here; the use case asks it under the Matter's row lock
    (`workspace._named_open_action`, docs/adr/0126 §2).
    """
    named = form.cleaned_data.get("complete_action")
    if named is None:
        return None
    return get_object_or_404(
        NextAction.objects.visible_to(request.user), pk=named, matter=matter
    ).pk


#: Refused when a `PRAEGUNE TEGEVUS` panel was drawn from a revision of the
#: current step that another save has since replaced (UI-10).
STALE_REVISION_REFUSAL = (
    "Praegune tegevus muutus vahepeal, seda vormi ei salvestatud. "
    "Vaata tegevuse uus seis üle ja salvesta siis uuesti."
)


def current_action_revision(action: NextAction) -> str:
    """The revision token of a current step, exactly as its panels post it.

    The step's id and its ``updated_at`` — the token every corrected record
    here already uses (`MatterWebsiteOverview.revision_token`): ``auto_now``
    moves it on every write, PostgreSQL keeps the microseconds, and it costs no
    migration. Spelled once here and once in `current_action_task.html`
    (``{{ current_action.pk }}@{{ current_action.updated_at.isoformat }}``),
    both off the same UTC value, and held to each other by
    `tests/test_ui10_current_action_toolbar.py`.
    """
    return f"{action.pk}@{action.updated_at.isoformat()}"


def _hold_the_drawn_revision(matter: Matter, action_id: Any, posted: str) -> NextAction | None:
    """Lock the step a toolbar panel names and refuse it if it is not the drawn revision.

    `✓ Tehtud`, `Vaatasin üle` and `Muuda` may all be open at once (UI-10), so
    one of them is often saved while the others stay open on the page. The id
    alone does not catch a stale one: `Vaatasin üle` changes the step **in
    place** — the same row with a new review day — so a `Muuda` drawn before it
    would post the old day back over the new one under the same id. (`Muuda`
    itself, and a day moved from Minu asjad or the calendar, replace the step
    with a new row, which the id check already refuses.)

    **Any write to the open row moves the revision, by design.** Reassigning
    the Matter re-points the open step's `responsible` and so bumps its
    ``updated_at``: a `✓ Tehtud` or `Vaatasin üle` open at that moment is
    refused once as stale, and the redrawn panel saves on the next press. That
    is the honest rule — the step changed while the panel was open — and it is
    deliberately not narrowed to per-field tokens.

    Called inside the caller's transaction, before the service. **A closed
    Matter is refused first**, with the closed-Matter sentence, through the same
    `lock_open_matter_for_business_write` the services take; then the action, at
    `FOR NO KEY UPDATE` — the order and strength every transition takes
    (`workflow.services._lock_for_transition`) — so the answer cannot change
    between this check and the write. Returns the locked row, or ``None`` when
    nothing was posted: a form drawn before this release, or a caller other than
    the Teema page, keeps exactly the id check it had. Raises
    `STALE_REVISION_REFUSAL` with nothing written.

    The views also ask `_drawn_from_an_older_revision` **before validating the
    form**, so a stale panel is never answered by a validation refusal that
    redraws it under the fresh token; this locked compare decides at save time.
    """
    if not posted:
        return None
    from app.matters.locks import lock_open_matter_for_business_write

    lock_open_matter_for_business_write(matter.pk)
    action = (
        NextAction.objects.select_for_update(no_key=True)
        .filter(pk=action_id, matter=matter)
        .first()
    )
    if action is None or current_action_revision(action) != posted:
        raise DomainError(STALE_REVISION_REFUSAL)
    return action


def _drawn_from_an_older_revision(request: HttpRequest, matter: Matter, action_id: Any) -> bool:
    """Whether a toolbar panel was drawn from a revision the step no longer has.

    Asked **before** the form is validated (UI-10 review, P2): a validation
    refusal redraws the panel with the step's fresh token beside the posted,
    old fields, and the corrected save would then pass the guard and write the
    old day back. So a stale panel always gets `STALE_REVISION_REFUSAL` first.

    Unlocked and read-only — the decision at save time is
    `_hold_the_drawn_revision`'s, under the locks. ``False`` when no revision
    was posted, when the id is not one, and on a closed Matter: there the
    closed-Matter refusal is the one that must be said, and the save path says
    it.
    """
    posted = request.POST.get("revision", "")
    if not posted or not action_id:
        return False
    try:
        named = uuid.UUID(str(action_id))
    except ValueError:
        return False
    if not Matter.objects.filter(pk=matter.pk, is_open=True).exists():
        return False
    action = NextAction.objects.filter(pk=named, matter=matter).first()
    return action is None or current_action_revision(action) != posted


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


def _attach_follow_up_forms(actions: list[Any], viewer: Any) -> None:
    """Give each follow-up check on the page its two forms and its opinion's line."""
    from app.matters.follow_up_display import attach_follow_up_subjects

    checks = [action for action in actions if action is not None and action.follow_up_id]
    attach_follow_up_subjects(checks, viewer)
    for check in checks:
        check.check_form = FollowUpCheckForm(action_id=check.pk)
        check.date_form = FollowUpDateForm(
            action_id=check.pk, initial={"target_date": check.target_date}
        )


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


#: What the composer's «Millal?» row offers. Four spans that cover almost every
#: next step somebody sets from a meeting they have just come back from; the
#: exact box behind «Kuupäev…» covers the rest, and it is the field that is
#: actually submitted either way (design handoff 1d).
QUICK_DATES: tuple[tuple[int, str], ...] = (
    (0, "Täna"),
    (1, "Homme"),
    (7, "+1 nädal"),
    (14, "+2 nädalat"),
)


def quick_date_choices(today: date) -> list[dict[str, Any]]:
    """The quick spans, each carrying the day it resolves to.

    Resolved on the server, in Europe/Tallinn, and delivered on the control. The
    chip shows the actual date once it is chosen — «+1 nädal → N 03.09» — so
    nobody sets a step for a day they did not read. Working it out in the
    browser would answer in the reader's own timezone, which is the whole class
    of defect `app/core/dates.py` exists to prevent.
    """
    return [
        {
            "value": format_estonian_date(today + timedelta(days=days)),
            "label": label,
            "when": f"{weekday_letter(today + timedelta(days=days))} "
            f"{short_day_month(today + timedelta(days=days))}",
        }
        for days, label in QUICK_DATES
    ]


#: What `Tagasisidet ootame kuni` offers beside its box.
#:
#: Three spans and a calendar, which is what a consultation round actually asks
#: for. They are spelled as the periods themselves — `1 nädal`, not `+1 nädal` —
#: because the question above them is «until when», not «how much later»
#: (docs/adr/0086 §2).
#:
#: `1 kuu` is a **calendar** month and is therefore not in this tuple: a span in
#: days cannot say «the 31st of January plus one month», and the whole point of
#: offering a month is that somebody who picks it means the same day next month
#: (`app.core.dates.add_months`).
FEEDBACK_DEADLINE_SPANS: tuple[tuple[int, str], ...] = (
    (7, "1 nädal"),
    (14, "2 nädalat"),
)


def feedback_deadline_choices(today: date) -> list[dict[str, Any]]:
    """The reply-by spans, each carrying the day it resolves to.

    Resolved on the server, in Europe/Tallinn, and delivered on the control —
    the contract :func:`quick_date_choices` keeps and for the same reason:
    working it out in the browser would answer in the reader's own timezone,
    which is the class of defect `app/core/dates.py` exists to prevent.

    They write into the date box beside them and store nothing of their own, so
    the server sees one value however it was chosen and the panel works with the
    chips ignored entirely — including with scripting off, where the box is
    pre-filled and typing over it is the whole interaction
    (`static/js/ux.js`, `bindQuickDates`).
    """
    spans = [(today + timedelta(days=days), label) for days, label in FEEDBACK_DEADLINE_SPANS]
    spans.append((add_months(today, 1), "1 kuu"))
    return _resolved_date_choices(spans)


def next_step_date_choices(today: date) -> list[dict[str, Any]]:
    """What `✓ Tehtud` → `Millal?` offers beside its box (docs/adr/0140 §4).

    `+1 päev`, `+1 nädal` and `+1 kuu` — spelled as *how much later*, because
    the question is when to do the next thing — and the calendar box they write
    into, which is the field that is submitted either way. The same contract as
    :func:`feedback_deadline_choices`: resolved here, in Europe/Tallinn, and
    `+1 kuu` is a calendar month (`app.core.dates.add_months`).
    """
    return _resolved_date_choices(
        [
            (today + timedelta(days=1), "+1 päev"),
            (today + timedelta(days=7), "+1 nädal"),
            (add_months(today, 1), "+1 kuu"),
        ]
    )


def _resolved_date_choices(spans: list[tuple[date, str]]) -> list[dict[str, Any]]:
    """Each span as the chip row draws it: the box's own value, and the day it lands on."""
    return [
        {
            "value": format_estonian_date(when),
            "label": label,
            "when": f"{weekday_letter(when)} {short_day_month(when)}",
        }
        for when, label in spans
    ]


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

    Read the way the header's form reads it (`EstonianDateField`); a day that
    does not parse is no day, and the service then takes today.
    """
    from django.core.exceptions import ValidationError

    from app.core.widgets import EstonianDateField

    raw = post.get("previous_answered_on") or ""
    if not raw.strip():
        return None
    try:
        return EstonianDateField(required=False).clean(raw)
    except ValidationError:
        return None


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
            # (app/matters/services.py, `_UNSET`).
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
            previous_answered_on=_posted_answer_day(post),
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
    except ProceduralLinkConflict as conflict:
        # Somebody else corrected the same address between this page being
        # opened and being saved. Refused rather than overwritten, and the
        # refusal lands under the address box rather than at the top of a page
        # whose other twelve fields were fine — the rule `correct_procedural_link`
        # enforces and `procedural_links.html` reports on its own card.
        #
        # Caught *before* `DomainError`, which it subclasses: the generic
        # handler below would otherwise answer a stale-copy conflict with 400
        # and a non-field error, losing both the status and the place.
        link_form.add_error(None, str(conflict))
        matter.refresh_from_db()
        return render(
            request,
            "matters/matter_edit.html",
            _edit_context(request, matter, form, link_form),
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
    # would answer "Vigane väärtus." (app/matters/forms.py).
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
        request.POST, submissions=answerable_submissions(matter, request.user)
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
    writes no `ChangeEvent` (app/matters/services.py).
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


@require_safe
@login_required
def timeline_page(request: HttpRequest, pk: Any) -> HttpResponse:
    """Load the next slice of chronology without reloading the page."""
    matter = get_visible_matter(request, pk)
    # Bounded, not only non-negative: `?nihe=999999999999` was a `bigint out of
    # range` in the SQL `OFFSET` (ENG-046). Past the end is the first slice,
    # as any other unreadable offset is.
    offset = bounded_int(request.GET.get("nihe"), default=0)

    only = _timeline_filter(request)
    items, has_more = matter_timeline(
        matter=matter, user=request.user, limit=TIMELINE_PAGE_SIZE, offset=offset, only=only
    )
    return render(
        request,
        "matters/partials/timeline_items.html",
        {
            "matter": matter,
            "timeline_items": items,
            "timeline_has_more": has_more,
            "next_offset": offset + TIMELINE_PAGE_SIZE,
            "timeline_only": only,
        },
    )


#: How many technical change rows `Kõik muudatused` shows at a time.
#:
#: Larger than the chronology's page, because this is a log somebody scans for a
#: particular write rather than a history they read — and every row is one line.
CHANGE_LOG_PAGE_SIZE = 100

#: The furthest `?nihe=` this page will honour, and the reason it has a ceiling
#: at all.
#:
#: `OFFSET` is a 64-bit signed integer in PostgreSQL, and `?nihe=` arrives as
#: text from a URL somebody can type. Handing `2**63` straight to a slice earns a
#: `DataError` from the driver and an HTTP 500 from a read-only audit page —
#: a malformed query string is a bad request, not a server fault.
#:
#: A *clamp* rather than a rejection, because there is nothing on the far side
#: of this number for anybody: a million rows is beyond the longest history this
#: product will hold by two orders of magnitude, and a reader who reached the end
#: of the log by pressing «Näita varasemaid» can never arrive here. Clamping
#: shows the last honourable page; refusing would show an error to somebody who
#: mistyped a digit.
CHANGE_LOG_MAX_OFFSET = 1_000_000


def _change_log_offset(raw: Any) -> int:
    """`?nihe=` as a number this page can put in a SQL `OFFSET`.

    Text that is not a number, a negative number and a number past
    :data:`CHANGE_LOG_MAX_OFFSET` all resolve to a page that exists. Nothing
    here raises, because every one of those is a URL a person can type and none
    of them is a fault of the server's.
    """
    try:
        offset = int(raw)
    except (TypeError, ValueError):
        return 0
    return min(max(0, offset), CHANGE_LOG_MAX_OFFSET)


#: How a closure-reason change names a successor this reader may not open: that
#: the work continues elsewhere, never where (LK-01, AUTH-003).
HIDDEN_SUCCESSOR = "jätkub teise teema all"


def closure_reason_change_line(event: ChangeEvent, user: Any) -> str:
    """`MATTER_CLOSURE_REASON_CHANGED` as one line of `Kõik muudatused`.

    Built from what the event recorded — the reason before and after, each in
    `Lõpeta teema`'s words, and each side's successor — and never from its
    summary or its source's words, which may name a successor. A successor is
    named («jätkub teemas 2099_7», or by its title when it has no reference yet)
    only when this reader may open it, through `visible_to`, in one query for
    both sides; otherwise the line says the work continues elsewhere and
    nothing about where (docs/adr/0213 §10.9, LK-01).
    """
    from app.workflow.enums import closure_reason_label

    payload = event.payload or {}
    raw_before, raw_after = payload.get("from"), payload.get("to")
    before: dict[str, Any] = raw_before if isinstance(raw_before, dict) else {}
    after: dict[str, Any] = raw_after if isinstance(raw_after, dict) else {}
    wanted = [str(side.get("successor")) for side in (before, after) if side.get("successor")]
    visible = {
        str(found.pk): found
        for found in Matter.objects.visible_to(user)
        .filter(pk__in=wanted)
        .only(
            "pk",
            "title",
            "reference_year",
            "reference_number",
            "native_reference_year",
            "native_reference_number",
        )
    }

    def side(recorded: dict[str, Any]) -> str:
        words = closure_reason_label(str(recorded.get("disposition") or "")) or "põhjuseta"
        successor_id = recorded.get("successor")
        if not successor_id:
            return words
        successor = visible.get(str(successor_id))
        if successor is None:
            return f"{words}; {HIDDEN_SUCCESSOR}"
        if successor.display_reference:
            name = successor.display_reference
        else:
            name = f"«{successor.title}»"
        return f"{words}; jätkub teemas {name}"

    return f"{side(before)} → {side(after)}"


@require_http_methods(["POST"])
@login_required
def also_open(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Praegu avatud ka: Marko»: this page is open, and who else's is (ADR 0266).

    One short sentence, or an empty one. `leht` names the open page, `lahkun` says
    it is being left. A Teema this person may not open answers 404 like every other route, so an
    entry is only ever written for, and a name only ever read by, somebody who
    may see it. Nothing is recorded in the change log.
    """
    matter = get_visible_matter(request, pk)
    page = request.POST.get("leht", "")
    if request.POST.get("lahkun"):
        presence.note_left(matter.pk, request.user, page)
        return HttpResponse(status=204)
    presence.note_open(matter.pk, request.user, page)
    return JsonResponse({"line": presence.also_open_line(matter.pk, request.user)})


@require_safe
@login_required
def matter_changes(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Kõik muudatused` — the technical change history, read-only.

    **The other half of docs/adr/0092.** `Teema käik` reads as a professional
    case history because it projects canonical acts and leaves field-level
    writes out; this is where those writes stay readable, so the primary history
    was made legible without auditability being traded away (§11).

    **Permission-safe by construction, not by filtering afterwards.**
    `scope_change_events` is applied to the queryset, so a row about a child this
    reader may not see is never in the population: it cannot be counted, cannot
    shift the pagination and cannot appear as a gap. That is the same chokepoint
    the chronology reads through, and the reason this page could be added at all
    — an audit surface that needed a new authorization story would not have been
    worth the risk of getting one wrong (AUTH-003, app/audit/visibility.py).

    **And fail-closed about which families it asks for.** `change_log_event_types`
    is an explicit vocabulary: Matter-level types somebody has classified as safe
    at Matter visibility, plus the child families `scope_change_events` knows how
    to scope. It exists because this is the first surface that wanted
    «everything», and `scope_change_events` passes an *unclassified* family
    through as Matter-level — which is right for `MATTER_CREATED` and wrong for
    `MATTER_RELATION_ADDED`, whose summary names another Matter this reader may
    be refused with a 404 (its line is built for the reader instead,
    `change_lines.word_for_reader`). Unknown therefore means absent here, not allowed, and
    a family arrives on this page when somebody classifies it rather than when
    somebody adds it (docs/adr/0092 §11).

    **No payloads and no identifiers.** When, who, which kind of change, and the
    summary the write recorded. `ChangeEvent.payload` is not rendered, no primary
    key is printed and no `operation_id` is: an operation identifier is a fact
    about how something was written, not something a lawyer has any use for.

    `SecurityAuditEvent` is a different record with different readers and is not
    reachable from here (master specification 16.5).
    """
    matter = get_visible_matter(request, pk)
    offset = _change_log_offset(request.GET.get("nihe", 0))

    # **The database does the skipping.** The queryset is sliced to this window
    # and no other, so page four costs four hundred rows less than it used to:
    # the previous spelling fetched `offset + 101` rows and threw the first
    # `offset` of them away in Python, which made the tenth page ten times the
    # work of the first for the same hundred lines on screen.
    #
    # One row past the page, and that row is the whole of `has_more` — a second
    # `COUNT(*)` over a scoped population to answer a yes/no question is a query
    # this page does not need (`timeline_page` pages the chronology the same way).
    page = list(
        scope_change_events(
            ChangeEvent.objects.filter(
                matter=matter,
                event_type__in=change_log_event_types() | READER_LINE_EVENT_TYPES,
            ),
            request.user,
        )
        .select_related("actor")
        .order_by("-occurred_at", "-created_at", "-id")[offset : offset + CHANGE_LOG_PAGE_SIZE + 1]
    )
    has_more = len(page) > CHANGE_LOG_PAGE_SIZE
    del page[CHANGE_LOG_PAGE_SIZE:]
    for row in page:
        # Who wrote it when no person did: the Lovable synchronisation, read
        # off the run's provenance on the row (LS-03); a person's row and a
        # system row without provenance read as before.
        row.source_actor = (  # type: ignore[attr-defined]
            "" if row.actor_id else source_actor_label(row.payload)
        )
        if row.event_type == ChangeEventType.MATTER_CLOSURE_REASON_CHANGED:
            # In memory only, never saved: the line this reader may be shown.
            row.summary = closure_reason_change_line(row, request.user)
    word_for_reader(page, request.user)
    return render(
        request,
        "matters/matter_changes.html",
        {
            "matter": matter,
            "changes": page,
            "has_more": has_more,
            "offset": offset,
            "next_offset": min(offset + CHANGE_LOG_PAGE_SIZE, CHANGE_LOG_MAX_OFFSET),
            "previous_offset": max(0, offset - CHANGE_LOG_PAGE_SIZE),
        },
    )


#: How `Tühista` asks for the row back in its read state.
#:
#: Named once and handed to the template as `entry_read_query`, rather than
#: spelled in both places. The view reads the parameter and the button writes
#: it, and a query string written twice is two places for one of them to be
#: changed alone — after which the cancel button silently reopens the editor
#: instead of leaving it.
ENTRY_READ_PARAM = "vaade"
ENTRY_READ_VALUE = "lugemine"
ENTRY_READ_QUERY = f"?{ENTRY_READ_PARAM}={ENTRY_READ_VALUE}"

#: The same question, for the `Ülevaade / uudis` link a chronology row shows.
#: Its own constants rather than the entry's reused, so the two controls can
#: never be tied to each other by a value one of them changes.
WEBSITE_OVERVIEW_READ_PARAM = "vaade"
WEBSITE_OVERVIEW_READ_VALUE = "lugemine"
WEBSITE_OVERVIEW_READ_QUERY = f"?{WEBSITE_OVERVIEW_READ_PARAM}={WEBSITE_OVERVIEW_READ_VALUE}"


def _entry_edit_form(entry: Entry, data: Any = None) -> EntryEditForm:
    """One entry's edit form, with ids nothing else on the page can share.

    Field *names* stay `body` and `revision` — the POST handler and its tests
    read one spelling — while the ids, and the `<label for>` that follows them,
    are per row. Two rows in edit mode at once is an ordinary thing to do on a
    page whose whole subject is a list, and two elements sharing an id is enough
    to make a label reach the wrong box (`workspace_attachments` in
    `app/matters/forms.py` names the same defect, on the same page).
    """
    auto_id = f"id_sissekanne_{entry.pk}_%s"
    # A `Muu` entry corrects its link with its description (docs/adr/0097,
    # amendment of 2026-10-15); `Muu` and `Kohtumine` also their day (QA-04,
    # R4-01); every other kind keeps the body-only form.
    form_class: type[EntryEditForm] = EntryEditForm
    if entry.kind == EntryKind.OTHER:
        form_class = OtherEntryEditForm
    elif entry.kind == EntryKind.MEETING:
        form_class = DatedEntryEditForm
    if data is not None:
        return form_class(data, auto_id=auto_id)
    initial: dict[str, Any] = {"body": entry.body, "revision": entry_revision_token(entry)}
    if form_class is OtherEntryEditForm:
        initial["url"] = entry.url
    if issubclass(form_class, DatedEntryEditForm):
        initial["occurred_on"] = timezone.localdate(entry.occurred_at)
    return form_class(initial=initial, auto_id=auto_id)


def _entry_for_correction(request: HttpRequest, matter: Matter, entry_id: Any) -> Entry:
    """The entry this request is allowed to correct, or a 404.

    Scoped through the child's own `visible_to` and not fetched by id off the
    Matter, exactly as `update_engagement_view` does it: an entry may carry a
    stricter visibility override than its parent, and reading it any other way
    would bypass that. A restricted entry inside a Matter somebody may see is
    therefore indistinguishable here from an entry that does not exist, which is
    the contract the rest of the product keeps (AUTH-003).
    """
    return get_object_or_404(
        Entry.objects.visible_to(request.user).filter(matter=matter), pk=entry_id
    )


def _entry_row(
    request: HttpRequest,
    matter: Matter,
    entry: Entry,
    *,
    form: EntryEditForm | None = None,
    error: str = "",
    conflict: Entry | None = None,
    status: int = 200,
) -> HttpResponse:
    """The corrected entry back in place, or the form that could not save.

    One renderer for both, because they swap the same element: `Muuda` replaces
    the body region with the form, and every answer replaces it again — with
    the corrected text, or with the form still open and what the person typed
    still in it. The row itself, its dot, its time, its files and its next-step
    pill are never in the response, so nothing can move them.
    """
    return render(
        request,
        "matters/partials/entry_body.html",
        {
            # A correction this request saved shows its row for a moment, as a
            # column save does (`_row_saved`, docs/adr/0190 §3).
            "row_saved": _row_saved(request, matter, entry, status),
            "matter": matter,
            "entry": entry,
            "entry_edit_form": form,
            "entry_edit_error": error,
            "entry_conflict": conflict,
            # The `muudetud` marker lives in the meta line above this element, so
            # a correction has to reach it out of band. Rendered on every answer
            # and not only the successful one: it is idempotent, and a response
            # that left it out after a refusal would be indistinguishable from
            # one that meant to clear it.
            "entry_edit_swap_marker": True,
            "entry_read_query": ENTRY_READ_QUERY,
            # An authored row's closed line carries its first words
            # (timeline_items.html), so a correction renews them too.
            "entry_gist": (
                entry_opening(entry) if form is None and not entry_completes_a_step(entry) else None
            ),
            # A completion row's headline is this note (timeline_items.html).
            "entry_done_text": (
                entry_plain_text(entry) if form is None and entry_completes_a_step(entry) else None
            ),
        },
        status=status,
    )


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def edit_entry_view(request: HttpRequest, pk: Any, entry_id: Any) -> HttpResponse:
    """`Muuda` — correct what an already-filed Sissekanne says.

    **Available on a closed Matter too, and that is the point.** Closure means
    no new business work: no note, no next step, no consultation, no upload,
    every one of those still refused by its own route's row lock. It has never
    meant that a fact recorded wrongly in 2023 must stay wrong. Correcting one
    creates no `Entry`, moves nothing in the chronology, reopens nothing and
    leaves `is_open`, `closed_at` and `disposition` exactly as they were —
    `edit_entry` does not so much as read them (docs/adr/0075 §12,
    tests/test_entry_correction.py).

    Behind `business_write_required` and nothing narrower. A colleague who may
    author business content may correct it; this is not an owner-only, a
    head-only or a creator-only capability, because a typo in a colleague's
    entry is the department's problem and not that colleague's alone
    (docs/adr/0042, `may_write_business_content`). A
    reader gets the decorator's 404 — the same answer the route gives for a
    Matter that does not exist, so a refusal describes no surface.

    GET opens the form; POST saves it. One route, because they are one
    interaction and the second is only reachable from the first.
    """
    matter = get_visible_matter(request, pk)
    entry = _entry_for_correction(request, matter, entry_id)

    if request.method == "GET":
        # `Tühista`. Leaving edit mode is a re-read rather than a client-side
        # hide: the box may be holding text that was never saved, and the only
        # honest way out of it is to go and fetch what the record actually says.
        # Nothing is written on this path — it is a GET, and it takes no lock.
        if request.GET.get(ENTRY_READ_PARAM) == ENTRY_READ_VALUE:
            return _entry_row(request, matter, entry)
        return _entry_row(request, matter, entry, form=_entry_edit_form(entry))

    form = _entry_edit_form(entry, request.POST)
    if not form.is_valid():
        # The form comes back bound, so what the person typed is still in the
        # box — and the entry is untouched, so nothing was lost either way.
        return _entry_row(request, matter, entry, form=form, status=400)

    day_before = entry.occurred_at
    try:
        edit_entry(
            entry=entry,
            body=form.cleaned_data["body"],
            actor=request.user,
            expected_revision=form.cleaned_data.get("revision") or "",
            # Only the `Muu` form has a link box; for every other kind `None`
            # leaves the column exactly as it is.
            url=form.cleaned_data["url"] if isinstance(form, OtherEntryEditForm) else None,
            occurred_on=(
                form.cleaned_data["occurred_on"] if isinstance(form, DatedEntryEditForm) else None
            ),
        )
    except EntryEditConflict as conflict:
        # 409, and nothing was written. The form stays open holding this
        # person's words, and the version that beat them arrives beside it to
        # read — neither is chosen for them. The hidden token is **not**
        # advanced: adopting the newer one here would be this view deciding that
        # the next submit may overwrite what the other writer saved, which is
        # the defect with one more step in it (`_note_conflict`, QA-09).
        return _entry_row(
            request,
            matter,
            entry,
            form=form,
            error=str(conflict),
            conflict=conflict.current,
            status=409,
        )
    except DomainError as error:
        return _entry_row(request, matter, entry, form=form, error=str(error), status=400)

    entry.refresh_from_db()
    response = _entry_row(request, matter, entry)
    if entry.occurred_at != day_before:
        # A corrected day moves the row in `Tegevused` (QA-04, R4-01): the row's
        # own date and place are outside this fragment, so the page is drawn
        # again with the row where its day now puts it.
        response["HX-Refresh"] = "true"
    return response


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


def _website_overview_link_form(
    overview: MatterWebsiteOverview, data: Any = None
) -> WebsiteOverviewLinkForm:
    """One overview's address form, with ids nothing else on the page can share.

    Field *names* stay `url`, `published_on` and `revision` — the POST handler
    and its tests read one spelling — while the ids, and the `<label for>` that
    follows them, are per row. A Matter may owe or hold several overviews, and
    two elements sharing an id is enough to make a label reach the wrong box
    (`_entry_edit_form`, `workspace_attachments`).

    **A planned row is given no `published_on` initial, and that is not an
    oversight.** Passing `None` explicitly would override the field's own
    default and leave the box empty; leaving it out lets today through, which is
    what somebody recording a publication almost always wants — visibly, in a
    box they can change or clear (docs/adr/0078 §2). A published row is filled
    from what it actually says, because there the form is a correction.
    """
    auto_id = f"id_kodulehe_ulevaade_{overview.pk}_%s"
    if data is not None:
        return WebsiteOverviewLinkForm(data, auto_id=auto_id)
    initial: dict[str, Any] = {"revision": overview.revision_token}
    if overview.is_published:
        initial["url"] = overview.url
        initial["published_on"] = overview.published_on
        initial["title"] = overview.title
    return WebsiteOverviewLinkForm(initial=initial, auto_id=auto_id)


def _planned_website_overview_rows(
    matter: Matter,
    user: Any,
    *,
    bound_for: Any = None,
    form: WebsiteOverviewLinkForm | None = None,
) -> list[tuple[MatterWebsiteOverview, WebsiteOverviewLinkForm]]:
    """Each planned overview with the form that publishes it.

    Paired here rather than in the template for the reason the retired
    `engagement_rows` was (docs/adr/0074 §9, removed with the standing
    `Kaasamine` section): exactly one row may render a *bound* form — the one a
    refusal came back for — and deciding that in the template would mean
    comparing ids in three places. Every other row gets its own unbound form,
    so a refused `Avalda` on one plan cannot put somebody's typed address into
    the box beside another.
    """
    rows = []
    for record in selectors.planned_website_overviews(matter, user):
        if form is not None and bound_for is not None and str(record.pk) == str(bound_for):
            rows.append((record, form))
        else:
            rows.append((record, _website_overview_link_form(record)))
    return rows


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
    context["website_overview_error"] = error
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
    from app.matters.services import normalize_overview_news_url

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
# The Teema workspace: PRAEGUNE TEGEVUS and LISA TEEMALE
# ---------------------------------------------------------------------------
#
# Eight endpoints where there was one. Each takes one form, calls one use case
# and re-renders the column; a refused save comes back with its own panel open,
# its own errors, and every other panel shut and untouched. That last part is
# the point of splitting them: a single global save meant an invalid `Töövõit`
# could refuse a note somebody had also typed, and a valid one could write a
# closure they had merely opened (docs/adr/0075 §2).


#: Which controls a refusal has to reopen, per operation: the top-level family
#: and, where the family asks a second question, the choice inside it.
#:
#: A refusal reopens exactly the path it came from — reopening the whole group
#: would answer a refusal by offering six other forms, and reopening none would
#: print the error inside a panel nobody can see (brief §33).
#:
#: **Two levels since docs/adr/0097 §8**, because `LISA TEEMALE` is four choices
#: rather than twelve. `+ Oluline tähtaeg` is no longer a chip; it is
#: `Märke liik · Oluline tähtaeg` inside `+ Märge`, so a refused deadline has to
#: reopen both or the person is looking at the wrong form — or at no form at
#: all, holding a sentence about a panel that is shut.
#:
#: An empty second element means the family asks no further question and its own
#: panel is the form.
WORKSPACE_PANELS: dict[str, tuple[str, str]] = {
    # `+ Lisa` — one visible family, four truthful record types underneath.
    # `Tavaline` left it on 2026-10-07: ordinary work is `PRAEGUNE TEGEVUS →
    # + Lisa tegevus` and `✓ Tehtud`; no sub-choice of it is a `Märge` now, and
    # `add_note`, the route that kept its refusal, is gone (INV-04).
    "response_deadline_form": ("lisa-marge", "marge-arvamuse-tahtaeg"),
    "important_date_form": ("lisa-marge", "marge-tahtaeg"),
    "effective_date_form": ("lisa-marge", "marge-joustumine"),
    "work_victory_form": ("lisa-marge", "marge-toovoit"),
    "other_form": ("lisa-marge", "marge-muu"),
    # `+ Kaasamine` — start a round, or record a position: a member's
    # feedback sent to Koda or a view published elsewhere, with or without a
    # round (docs/adr/0142, docs/adr/0091 amendment of 2026-10-15).
    "add_engagement_form": ("lisa-kaasamine", "kaasamine-alusta"),
    "engagement_reply_form": ("lisa-kaasamine", "kaasamine-tagasiside"),
    # `+ Koja arvamus / kohtumine` — Koda's own opinion, since the feedback
    # doors moved under `+ Kaasamine` (owner's UX round, stage 3), and a
    # meeting held (stage 4, docs/adr/0097 amendment of 2026-10-17).
    "koda_opinion_form": ("lisa-arvamus", "arvamus-koja"),
    "meeting_form": ("lisa-arvamus", "arvamus-kohtumine"),
    # `+ Ülevaade / uudis` — one question, no sub-choice.
    "website_overview_form": ("lisa-koduleht", ""),
    # `Lõpeta teema` — the launcher's last chip, outside the `lisa-` prefix
    # because it ends the file rather than adding to it (docs/adr/0131,
    # amendment of 2026-10-25).
    "closure_form": ("teema-lopeta", ""),
    # `PRAEGUNE TEGEVUS` → `Muuda`, which is not in the launcher.
    "action_form": ("lisa-jargmine", ""),
    # `PRAEGUNE TEGEVUS` → `Vaatasin üle`, beside a step that waits (ENG-021).
    "review_form": ("vaatasin-ule", ""),
    # `PRAEGUNE TEGEVUS` → `✓ Tehtud`: `Mida tegid?`, `Uus hetkeseis` and
    # `Järgmine tegevus` (docs/adr/0140).
    "current_action_form": ("tehtud", ""),
    # `Soovitatud järgmisena` → `Alusta` and `×` (docs/adr/0141).
    "start_plan_form": ("alusta-samm", ""),
    "plan_revision_form": ("soovitus", ""),
    # `+ Määra järgmine tegevus` beside a current action, and a planned row's
    # `Muuda` / `×` (docs/adr/0143).
    "planned_action_form": ("lisa-planeeritud", ""),
    "planned_edit_form": ("planeeritud", ""),
    # A planned row's `✓ Tehtud` (docs/adr/0144 §1).
    "planned_done_form": ("planeeritud", ""),
}

#: The planned-row forms, each drawn once per row: a refusal reopens that row.
PLANNED_ROW_FORMS = {"planned_edit_form": "edit", "planned_done_form": "done"}


#: Which sub-choice each family falls back to when no refusal names one of its
#: own. Both are the ordinary case rather than the first alphabetically: a
#: `Märge` is usually just a note, and most of what reaches a department is
#: somebody answering it.
WORKSPACE_DEFAULT_CHOICES: dict[str, str] = {
    # The first of `+ Lisa`'s four since `Tavaline` left (2026-10-07).
    "marge_choice": "marge-arvamuse-tahtaeg",
    "arvamus_choice": "arvamus-koja",
}

#: Which family each sub-choice belongs to, so a refusal can be routed to the
#: one variable that owns it.
WORKSPACE_CHOICE_FAMILY: dict[str, str] = {
    "marge-arvamuse-tahtaeg": "marge_choice",
    "marge-tahtaeg": "marge_choice",
    "marge-joustumine": "marge_choice",
    "marge-toovoit": "marge_choice",
    "marge-muu": "marge_choice",
    "arvamus-koja": "arvamus_choice",
    "arvamus-kohtumine": "arvamus_choice",
    "kaasamine-alusta": "kaasamine_choice",
    "kaasamine-tagasiside": "kaasamine_choice",
}


def _workspace_choices(open_choice: str, *, has_open_round: bool = False) -> dict[str, str]:
    """One variable per sub-choice group, each naming one of that group's own ids.

    The template cannot do this with `open_choice` alone, and the failure is
    quiet rather than loud. `open_choice` is global to the page: when a refusal
    comes from `+ Koja arvamus / kohtumine` it names one of *that* family's
    children, so every `if open_choice == "marge-…"` test in the `+ Lisa` group
    is false at once and that group renders with **no radio checked**. Opening
    `+ Lisa` afterwards then shows its chips and no form — nothing errors,
    nothing logs, and the page is simply missing a control.

    So each group is told which of *its* ids is chosen, and the answer is always
    one of them (docs/adr/0097 §8.3).

    **`+ Kaasamine` opens on what this Matter needs** (docs/adr/0142):
    `Lisa tagasiside` while a round is open, `Alusta kaasamist` otherwise.
    ``has_open_round`` is the page's own `feedback_waits` — the canonical
    `work_items.open_feedback_waits` for this reader — and nothing else: not a
    deadline, a title or which round is newest. A refusal from either form
    still reopens the one it came from.
    """
    choices = dict(WORKSPACE_DEFAULT_CHOICES)
    choices["kaasamine_choice"] = "kaasamine-tagasiside" if has_open_round else "kaasamine-alusta"
    family = WORKSPACE_CHOICE_FAMILY.get(open_choice)
    if family is not None:
        choices[family] = open_choice
    return choices


def workspace_forms(
    current_action: Any = None,
    *,
    matter: Any = None,
    viewer: Any = None,
    phases: Any = None,
    phase_offers: Any = None,
    next_stages: Any = None,
    recommendation: Recommendation | None = None,
    open_rounds: list[Any] | None = None,
    ai_will_write: bool = False,
) -> dict[str, Any]:
    """One unbound form per write intention, for an ordinary render.

    Built here rather than in the template because a template that constructed
    its own forms would be a template deciding what may be written.

    `NextActionForm` is prefilled from the open step, because the control that
    renders it while one exists is `Muuda` — an editor, and an editor that opens
    empty is asking somebody to retype what is already on the screen. With no
    open step the same form is `+ Määra järgmine tegevus` and has nothing to
    prefill from (docs/adr/0126 §1). A bound form ignores `initial` either way,
    so a refused save still comes back carrying what was typed (brief §9, §15).

    **The institution catalogue is read once for the whole bar.** Three of these
    forms ask the same question over the same catalogue, and each of them used to
    answer it with four queries of its own — which was the right trade while
    `+ Väline seisukoht` was the only such panel and is not one when there are
    three: the page went from 38 queries to 49 and blew the budget
    `tests/test_teema_redesign.py` holds. One `read_organisation_choices` here,
    handed to each control, and every shortlist is still sliced per control in
    Python exactly as before (docs/adr/0091 §3.5).
    """
    organisations = read_organisation_choices(viewer)
    # `Uus hetkeseis`, in the file's likely order, read once for the two panels
    # that offer it (docs/adr/0131 §7) — handed in by a caller that has already
    # read the Matter's periods.
    if next_stages is None and matter is not None:
        next_stages = offered_next_stages(matter)
    return {
        "current_action_form": CompleteCurrentActionForm(next_stages=next_stages),
        # `+ Määra järgmine tegevus` beside a current action (docs/adr/0143).
        "planned_action_form": PlannedActionForm(),
        # `Soovitatud järgmisena` → `Alusta`, opened on the step's own words so
        # nobody retypes them (docs/adr/0141).
        "start_plan_form": StartPlanStepForm(
            initial={"text": recommendation.step.title} if recommendation else None
        ),
        # No `progress_form` (`+ Lisa · Tavaline`) since 2026-10-07: the panel
        # is gone from the page, and its route `add_note` since INV-04. The
        # records it wrote read and correct as before (docs/adr/0097 §6).
        #
        # `+ Lisa → Arvamuse tähtaeg`, drawn with the revision of the deadline
        # it was drawn beside so a tab behind a change elsewhere is refused.
        "response_deadline_form": CompactResponseDeadlineForm(
            initial={"revision": deadline_revision(matter) if matter is not None else ""}
        ),
        # The period travels with the text. Reopening the editor on `Täpne
        # päev` / `01.10.2026` for a step recorded as *oktoober 2026* would
        # invite somebody to save the invented day back, which is the whole
        # defect arriving through the edit path (docs/adr/0079 §3).
        "action_form": NextActionForm(
            periods=True,
            current=current_action,
            initial=(
                {
                    "text": current_action.text,
                    **period_initial(
                        "next",
                        current_action.target_date,
                        current_action.date_precision,
                        date_field="target_date",
                    ),
                }
                if current_action is not None
                else None
            ),
        ),
        # `Vaatasin üle` beside a step that waits on somebody else. Unbound and
        # empty: the next review date is a decision, and a box pre-filled with
        # the date that has just come round would invite saving it back — a
        # review that moves nothing (ENG-021).
        "review_form": ReviewActionForm(),
        # `Ülevaate link` opens on the newest Ülevaade the Matter has — never a
        # news item (docs/adr/0142 §C).
        "add_engagement_form": CompactEngagementForm(
            initial=(
                {"website_url": selectors.latest_overview_url(matter, viewer)} if matter else None
            ),
            # `Arvamuse tähtaeg`, marked in `Tagasisidet ootame kuni`'s calendar.
            opinion_deadline=matter.response_deadline if matter else None,
        ),
        # `+ Kaasamine · Lisa tagasiside` — every position recorded on the
        # Teema. The open rounds the page has already read are its round
        # choices (the field's queryset still validates), and `Organisatsioon`
        # is ranked by the institutions this reader's visible Matters involve,
        # read once for the page (docs/adr/0091 §3.5).
        "engagement_reply_form": FeedbackForm(
            matter=matter, viewer=viewer, open_rounds=open_rounds, choices=organisations
        ),
        "important_date_form": CompactImportantDateForm(),
        "effective_date_form": CompactEffectiveDateForm(),
        "work_victory_form": CompactWorkVictoryForm(),
        "other_form": CompactOtherForm(),
        # `Kohtumine / arutelu` (docs/adr/0097, amendment of 2026-10-17).
        "meeting_form": CompactMeetingForm(),
        # `+ Ülevaade / uudis`. Two optional boxes and no kind selector: an
        # empty submit is the plan, both boxes filled record a page that is
        # already up, and which of the two kinds of publication it is, is what
        # the address says (docs/adr/0083, docs/adr/0085 §1). Built here like
        # the other seven so that a refusal comes back through the same
        # machinery.
        "website_overview_form": CompactWebsiteOverviewForm(),
        # `Lõpeta teema` (docs/adr/0131, amendment of 2026-10-25). Static
        # choices and no query: the live work it would end is counted by
        # `close_matter` under the lock and named only if there is any.
        "closure_form": CompactClosureForm(),
        # `Menetluse link` is **not** built here any more, because it is not a
        # thing that happened to this Matter. It is where the proceeding the
        # Matter is about is taking place — a fact about the file, in the same
        # way its `Saatja` and its `Õigusakt` are — and it is asked on
        # `Uus teema`, corrected on `Muuda teemat` and read on the rail
        # (`MatterLinkForm`, docs/adr/0097 §5).
        # `+ Koja arvamus`. The one panel here that writes a `Submission` rather
        # than a Matter child: Koda's own opinion is what the product has always
        # called a submission, and this is a second door onto it rather than a
        # second record of it (docs/adr/0091 §6).
        "koda_opinion_form": KodaOpinionForm(
            matter=matter,
            viewer=viewer,
            choices=organisations,
            next_stages=next_stages,
            ai_will_write=ai_will_write,
        ),
        # **No `closure_form`** (docs/adr/0131 §11). `+ Lõpeta teema` is gone:
        # a Matter ends when its `Hetkeseis` says so — «Jõustunud» or «Rohkem ei
        # tegele» — and `close_matter` behind it is unchanged.
        "open_panel": "",
        "open_choice": "",
        **_workspace_choices("", has_open_round=bool(open_rounds)),
        "workspace_error": "",
        # The catalogue read above, whole and in name order, so the Teema page
        # can hand the header's `Saatja` checkboxes these rows rather than read
        # the same table a second time (`matter_detail`, HR-12).
        "organisation_catalogue": organisations.catalogue,
    }


#: Fields that are never the person's own words, and so never worth handing
#: back in a recovery block.
#:
#: A hidden identifier, the CSRF token, a choice made from a fixed list — none of
#: those is retyped from memory, and a block that printed them would bury the
#: paragraph that is.
UNSAVED_CONTENT_SKIP: frozenset[str] = frozenset(
    # The closure confirmation is an answer to a warning, not typed content
    # (docs/adr/0152 §7): its value is a digest nobody wrote.
    {"action_id", "attachments", "complete_action", FOLLOW_UP_CLOSURE_FIELD}
)


def unsaved_content(form: Any) -> list[tuple[str, str]]:
    """What somebody typed into a form whose panel is not coming back.

    A stale-tab refusal on a **closed** Matter is correct and writes nothing —
    that boundary is not in question and is not moved. What it also did was
    re-render the workspace without the closed Matter's add panels, so the text
    went with them, while the message asked the person to reopen the Teema and
    «salvesta uuesti» something the page was no longer holding. A long note had
    to be retyped from memory (adversarial QA 2026-09-12, QA-06).

    So the words come back as **content**, not as a form: a labelled, read-only
    block they can copy. Deliberately not re-rendered controls — a `Salvesta`
    beside a closed Teema would be the page offering a write the boundary is
    there to refuse, and somebody would press it.

    Read off `form.data`, not `cleaned_data`: the refusal may be *why* there is no
    cleaned value, and what has to survive is what they typed rather than what
    validated. Bound forms only; an unbound one has nothing of anybody's in it.
    """
    if not getattr(form, "is_bound", False):
        return []
    recovered: list[tuple[str, str]] = []
    for name, field in form.fields.items():
        if name in UNSAVED_CONTENT_SKIP or isinstance(field, forms.ChoiceField):
            continue
        raw = form.data.get(form.add_prefix(name), "")
        if not isinstance(raw, str) or not raw.strip():
            continue
        recovered.append((str(field.label or name), raw.strip()))
    return recovered


def _closure_needs_confirmation(
    request: HttpRequest, matter: Matter, *, key: str, form: Any, refusal: Any = None
) -> HttpResponse:
    """The save would close a Matter with live work — a pending check among it.

    The same form comes back, opened, with the owner's warning and the box
    `Sulge teema ja lõpeta ka järelkontroll` beside the stage — unticked; the
    person ticks it and saves again, or chooses another stage. Nothing was
    written: the refusal came before the save stored anything (docs/adr/0146 §8).
    """
    _mark_closure_refused(form, refusal)
    response = _workspace_refusal(request, matter, key=key, form=form)
    _expose_closure_digest(response, refusal)
    return response


#: The response header a refused closure names its digest in, beside the box that
#: carries it — for a caller whose panel is not on the page (docs/adr/0152 §7).
CLOSURE_DIGEST_HEADER = "X-Closure-Digest"


def _expose_closure_digest(response: HttpResponse, refusal: Any) -> None:
    digest = getattr(refusal, "digest", "")
    if digest:
        response[CLOSURE_DIGEST_HEADER] = digest


def _mark_closure_refused(form: Any, refusal: Any) -> None:
    """Draw the confirmation beside the stage, in the words this closure needs.

    The sentence names what the closure would end (`app.matters.closure_work`);
    the box reads «Sulge teema ja lõpeta ka järelkontroll» when that is all, and
    «Sulge teema ja lõpeta pooleli töö» otherwise (docs/adr/0152).
    """
    form.follow_up_closure_refused = True
    if refusal is not None:
        form.closure_warning = str(refusal)
        # What the box posts back: the digest of exactly the work this warning
        # counted, so a confirmation never covers work added after it
        # (QA-WORKFLOW-02, docs/adr/0152 §7).
        form.closure_digest = getattr(refusal, "digest", "")
        field = form.fields.get(FOLLOW_UP_CLOSURE_FIELD)
        if field is not None:
            field.label = refusal.label
            # A bound field copies its label when first built, which validation
            # has already done.
            form[FOLLOW_UP_CLOSURE_FIELD].label = refusal.label


def _workspace_refusal(
    request: HttpRequest,
    matter: Matter,
    *,
    key: str,
    form: Any,
    error: str = "",
    redraw: bool = False,
) -> HttpResponse:
    """Re-render the column with one bound form, so nothing typed is lost.

    **``redraw``: a panel drawn from an older revision of the current step**
    (UI-10, `STALE_REVISION_REFUSAL`). The bound form does *not* go back: it
    would carry the old day under the fresh revision token, and the next press
    would save it. The panel is drawn afresh from the step as it is now, opened
    with the refusal, and what was typed comes back read-only as «Salvestamata
    sisu».

    400 rather than 200, like every other refused write on this page, and the
    bound form goes back under its own key so the panel that failed is the panel
    that shows why.

    **Unless that panel is not on the page any more.** The column is re-rendered
    from the Matter as it is *now*, and two stale-tab refusals arrive at a page
    that no longer holds the form they came from: `PRAEGUNE TEGEVUS` →
    `Salvesta` (or `Vaatasin üle`) after a colleague finished the step and set
    no new one — the fresh column has no open step, so no completion form and
    no paragraph to print the sentence in; and any `LISA TEEMALE` save,
    `+ Lõpeta teema` and the next-step editor included, after the Matter was
    closed elsewhere, where `overview.html` renders no launcher at all. `Muuda`
    beside a finished step was a third from docs/adr/0097 §8.2 until
    docs/adr/0126 §1: its `#lisa-jargmine` is now drawn on a file with no step
    too, as `+ Määra järgmine tegevus`, so its refusal has a panel again.

    Put the sentence in the panel and the browser
    swaps in a 400 that looks exactly like somebody else's successful save,
    with what the person typed gone and not a word about why. So the refusal
    goes to the workspace-level slot `overview.html` already keeps for «a
    refusal no panel owns», and it is shown there, above the fresh state.

    `is_open` is re-read for that decision rather than trusted from the
    instance the view fetched before the lock: the closure this refusal is
    about may have committed between the two.

    **And a closed Matter's header rides along**, out of band, exactly as it
    does on the one successful save that closes a Matter
    (`close_from_workspace`). The refusal is telling the stale tab that the
    file is shut; leaving its header saying `Avatud` beside a column with no
    workspace would be the page contradicting itself about the one fact the
    refusal is about (docs/adr/0074 §10).
    """
    matter.refresh_from_db(fields=["is_open"])
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    if not redraw:
        context[key] = form
    # **The refused form is the same drawn form**, so it keeps the token it was
    # posted with. A refusal before the save spent nothing, so the corrected
    # save still saves once; an `ALREADY_SAVED` refusal keeps the spent token,
    # so pressing again is refused again rather than handed a fresh token that
    # would file the record a second time (docs/adr/0167, amendment of
    # 2026-10-17). A garbled token is not put back.
    if key in SAVE_ONCE_FORMS:
        posted = (request.POST.get("salvestus") or "").strip()
        try:
            context["save_once_tokens"][key] = uuid.UUID(posted)
        except ValueError:
            pass
    # A canonical form opened from a step comes back still naming that step, so
    # the corrected save still finishes it (docs/adr/0168 §3).
    context["launch"] = step_launch.launched_context(
        matter, key, request.POST.get(step_launch.STEP_PARAM)
    )
    # A planned row's `Muuda` or `✓ Tehtud`: the bound form goes back into that
    # row, opened, so the field's own message prints beside what was typed
    # rather than the save failing in silence (docs/adr/0144 §1).
    row_kind = PLANNED_ROW_FORMS.get(key)
    refused_id = str(getattr(form, "planned_action_id", "") or "")
    row_is_drawn = False
    if row_kind and refused_id:
        for planned in context.get("planned_actions") or []:
            if str(planned.pk) == refused_id:
                setattr(planned, f"{row_kind}_form", form)
                setattr(planned, f"open_{row_kind}", True)
                row_is_drawn = True
    # What else the refused save named — the deadline, the rounds — comes back
    # ticked, so correcting the file and saving again does not quietly drop it
    # (`opinion_completion_links.html`).
    context["refused_choices"] = {
        "answers_deadline": bool(request.POST.get("vastab_tahtajale")),
        "answers_earlier": request.POST.get("vastas_varem") or "",
        "rounds": {raw.partition(":")[0] for raw in request.POST.getlist("lopeta_kaasamine")},
    }
    # The forms that live beside the current task and nowhere else: the
    # completion box and `Vaatasin üle`. `action_form` was one of them from
    # docs/adr/0097 §8.2 until docs/adr/0126 §1: its panel, `#lisa-jargmine`, is
    # `Muuda` beside an open step and `+ Määra järgmine tegevus` on a file with
    # none, so it is on every open Matter's column and its refusal reopens it.
    needs_current_action = {"current_action_form", "review_form"}
    panel_is_rendered = matter.is_open and (
        key not in needs_current_action or context["current_action"] is not None
    )
    if key in ("start_plan_form", "plan_revision_form") and panel_is_rendered:
        # `Alusta` and `×` are drawn only while a suggestion is (docs/adr/0141).
        panel_is_rendered = (
            context["current_action"] is None and context["recommendation"] is not None
        )
    # A refusal with no panel of its own on the column, which until
    # docs/adr/0170 printed — by accident — inside `Meile saadetud tagasiside`,
    # whose error slot followed the family default: a planned row's `Muuda` /
    # `✓ Tehtud` after the row stopped being planned. It goes to the
    # workspace-level slot instead. (`add_note`'s `progress_form` was the other
    # one until the route went, INV-04.)
    if row_kind and not row_is_drawn:
        panel_is_rendered = False
    if key == "review_form" and panel_is_rendered:
        # `Vaatasin üle` is drawn only beside a step that waits: a replacement
        # that is a plan has no such panel to print the refusal in (ENG-021).
        panel_is_rendered = context["current_action"].is_review_kind
    if not error and not panel_is_rendered:
        # A *validation* refusal whose panel is not on the fresh column.
        #
        # `error` is a service's sentence and has always had this fallback; a
        # form error had none, because until docs/adr/0097 §8.2 every form
        # whose panel could vanish was refused by a service rather than by
        # itself. A stale `Salvesta tegevus` or `Vaatasin üle` on a Matter
        # whose step somebody else finished arrives here with `form.errors` and
        # nothing to print them in — a 400 that looks exactly like somebody
        # else's successful save.
        #
        # The first sentence, because these forms refuse one thing at a time
        # and a list of every message would be a paragraph about a form the
        # reader cannot see. What they typed comes back below it either way.
        error = next(
            (
                str(message)
                for messages in form.errors.values()
                for message in messages
                if str(message).strip()
            ),
            "",
        )
    if error and not panel_is_rendered:
        context["composer_error"] = error
        context["workspace_error"] = ""
        context["open_panel"] = ""
        context["open_choice"] = ""
        context.update(_workspace_choices("", has_open_round=bool(context.get("feedback_waits"))))
    else:
        context["workspace_error"] = error
        # Both halves, and the template checks each against its own radio: the
        # family is what puts the person back in `+ Märge`, and the choice is
        # what puts them back on `Oluline tähtaeg` rather than on the ordinary
        # note (docs/adr/0097 §8).
        family, choice = WORKSPACE_PANELS.get(key, ("", ""))
        context["open_panel"] = family
        context["open_choice"] = choice
        context.update(
            _workspace_choices(choice, has_open_round=bool(context.get("feedback_waits")))
        )
    if not panel_is_rendered or redraw:
        # The panel that held their words is not on the fresh column — or is
        # drawn afresh from a newer revision — so the words come back beside
        # the refusal instead, read-only and labelled as unsaved (QA-06, UI-10).
        context["unsaved_content"] = unsaved_content(form)
    body = render_to_string("matters/partials/overview.html", context, request=request)
    if not matter.is_open:
        context["header_out_of_band"] = True
        body += render_to_string("matters/partials/header.html", context, request=request)
    return HttpResponse(body, status=400)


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


def _phase_date_offers(
    request: HttpRequest,
    matter: Matter,
    phases: Any,
    rows: tuple[dict[str, Any], list[Any]] | None = None,
) -> dict[str, Any]:
    """`legal_process.phase_date_offers` for this page, from rows already read if given."""
    phase_rows, _added = (
        rows
        if rows is not None
        else legal_process.timeline_step_rows(matter=matter, user=request.user)
    )
    return legal_process.phase_date_offers(phases=phases, rows=phase_rows)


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


# ---------------------------------------------------------------------------
# `Väline seisukoht`
# ---------------------------------------------------------------------------


def _external_position_for_correction(
    request: HttpRequest, matter: Matter, position_id: Any
) -> MatterExternalPosition:
    """The position this request may correct, or a 404.

    Scoped through the child's own `visible_to` and not fetched by id off the
    Matter: a `Väline seisukoht` may carry a stricter visibility override than
    its parent, and reading it any other way would bypass that. A restricted
    position inside a Matter somebody may see is therefore indistinguishable
    here from one that does not exist, which is the contract the rest of the
    product keeps (AUTH-003, docs/adr/0038).
    """
    return get_object_or_404(
        MatterExternalPosition.objects.visible_to(request.user)
        .filter(matter=matter)
        # Not `engagement`: the round a position answered has its own
        # visibility and removal, and is read through them where it is shown
        # (`_answered_engagement`, ENG-047).
        .select_related("organisation", "matter"),
        pk=position_id,
    )


def _answered_engagement(request: HttpRequest, position: MatterExternalPosition) -> Any:
    """The round this position answered, as this reader may see it, or ``None``.

    Through `MatterEngagement.visible_to`, which leaves out a round restricted
    below the Matter and one taken off the file — never through the foreign
    key, which does neither (ENG-047).
    """
    if position.engagement_id is None:
        return None
    return (
        MatterEngagement.objects.visible_to(request.user).filter(pk=position.engagement_id).first()
    )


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


def _external_position_row(
    request: HttpRequest,
    matter: Matter,
    position: MatterExternalPosition,
    *,
    form: ExternalPositionEditForm | None = None,
    evidence_form: ExternalPositionEvidenceForm | None = None,
    error: str = "",
    conflict: MatterExternalPosition | None = None,
    status: int = 200,
) -> HttpResponse:
    """The corrected position back in place, the form that failed, or the picker.

    One renderer for both, because they swap the same element: `Muuda` replaces
    the milestone's text region with the form, and every answer replaces it
    again — with the corrected record, or with the form still open and what the
    person typed still in it. The `<article>` around it, its dot, its
    spine and its attached files are never in the response, so a correction
    cannot move the row or turn into a second line in the chronology
    (`_engagement_row`, which this deliberately mirrors).

    The milestone is rebuilt through `external_position_milestone`, the same
    function the chronology itself renders from, so a corrected row cannot come
    back worded differently from the way it will read on the next page load.

    ``evidence_form`` is the third thing this region can hold: the `+ Lisa fail`
    picker, which a position did not have at all until QA-021 — files could only
    arrive with the capture, so a position paper that turned up a week later had
    nowhere on the file to go. It is a separate argument rather than a mode flag
    for the reason `_development_row` gives: the two forms are two acts, and a
    single «the row is in edit mode» is the shape in which somebody later gives
    the correction an upload field. Only one is ever passed. A successful
    capture does not come back through here — the file it added is rendered by
    the chronology around this element, so that answer is the whole column.
    """
    return render(
        request,
        "matters/partials/external_position_row.html",
        {
            # A correction this request saved shows its row for a moment, as a
            # column save does (`_row_saved`, docs/adr/0190 §3).
            "row_saved": _row_saved(request, matter, position, status),
            "matter": matter,
            "position": position,
            "milestone": external_position_milestone(
                position, engagement=_answered_engagement(request, position)
            ),
            "external_position_edit_form": form,
            "external_position_evidence_form": evidence_form,
            "external_position_edit_error": error,
            "external_position_conflict_milestone": (
                external_position_milestone(
                    conflict, engagement=_answered_engagement(request, conflict)
                )
                if conflict is not None
                else None
            ),
            "external_position_read_query": ENGAGEMENT_READ_QUERY,
            # One picker per record, because a chronology may hold several of
            # these and the shared organisation control derives every id it
            # writes — the search box, the results list, the status region —
            # from this one string. Two of them sharing it would put duplicate
            # ids in the document and make a `<label for>` reach the wrong
            # control (docs/adr/0073, `organisation_picker.html`).
            "external_position_picker_id": f"valine-seisukoht-{position.pk}",
        },
        status=status,
    )


def _record_external_position(request: HttpRequest, pk: Any) -> HttpResponse:
    """Record one `MatterExternalPosition` from a creation form.

    Since the owner's UX round (stage 3, 2026-10-15) the one creation form is
    `+ Kaasamine · Lisa tagasiside` (`FeedbackForm`). This view is the form's
    handling and nothing else: the save — the institution, the repeat refusal,
    the record and finishing the round's wait — is the use case
    `workspace.record_position_reply`, one transaction under the Matter's lock,
    so a second caller gets the same guarantees (JARCH-001).

    **The provenance is stated, never inferred** (docs/adr/0091 §3.2). The form
    carries it as a required radio with no default, validated against the two
    creation provenances and fixed at RECEIVED when a round is linked. Nothing
    is guessed from the organisation, the round, the link or the text.

    **Only a linked round is answered.** With a round, a repeat is refused and
    the first answer to an open round finishes its wait; a standalone position
    — received or published elsewhere — touches no wait (docs/adr/0167 §2).

    The institution is answered either by the picker's radio group or by the
    name somebody typed into it; both halves are handed to the use case, which
    applies `resolve_addressee`'s rule inside its own transaction, so a refusal
    further down leaves no institution behind (docs/adr/0073, docs/adr/0084
    §4). **Received feedback may name no institution at all** (docs/adr/0101);
    a published opinion («Avaldatud mujal») must name its author, and the form
    refuses it before this (docs/adr/0091 §3.3).

    A refusal comes back through `_workspace_refusal` with the form still bound,
    so the link somebody pasted and the explanation they wrote are still in
    their boxes — losing them would cost the person the record they opened the
    panel to make. The closed-Matter refusal is the service's, answered under
    the Matter's row lock, because a POST may arrive from a tab that was open
    before somebody else shut the file (R2-02).
    """
    matter = get_visible_matter(request, pk)
    key = "engagement_reply_form"
    form = FeedbackForm(request.POST, request.FILES, matter=matter, viewer=request.user)
    if not form.is_valid():
        return _workspace_refusal(request, matter, key=key, form=form)
    try:
        # The institution, the repeat refusal, the record and the wait are one
        # use case and one transaction (JARCH-001, docs/adr/0167 §2).
        workspace.record_position_reply(
            matter=matter,
            author=request.user,
            organisation=form.cleaned_data.get("organisation"),
            organisation_name=form.cleaned_data.get("organisation_name") or "",
            # Stated by the person — the validated radio, which the form has
            # already fixed at RECEIVED for a linked round (docs/adr/0091 §3.2,
            # amended 2026-10-15).
            provenance=form.cleaned_data["provenance"],
            # `Allikas` and `Märkus` are not declared by `FeedbackForm`, so
            # these are the empty answer whatever a POST carries; `Muuda`
            # still asks both on rows that have them (docs/adr/0095 §5).
            source_label=form.cleaned_data.get("source_label") or "",
            url=form.cleaned_data.get("url") or "",
            # The day box itself at `EXACT`: the period fields are not on the
            # form, so a crafted `..._precision=QUARTER` is read by nothing
            # (`ExternalPositionFieldsMixin.offers_precision`).
            stated_on=form.cleaned_data.get("stated_on_value"),
            stated_on_precision=form.cleaned_data["stated_on_precision"],
            summary=form.cleaned_data.get("summary") or "",
            lawyer_note=form.cleaned_data.get("lawyer_note") or "",
            # `Liige` — refused off RECEIVED by the form, the service and a
            # `CHECK` (docs/adr/0095 §4).
            source_is_member=bool(form.cleaned_data.get("source_is_member")),
            # A position linked to a round is an answer to it; one with no
            # round is a standalone position and touches no wait (owner's UX
            # round, stage 3).
            engagement=form.cleaned_data.get("engagement"),
            uploads=form.cleaned_data.get("attachments") or (),
            # One drawn form, one position — with a round or without
            # (docs/adr/0170 §4, amendment of 2026-10-17).
            once_token=_posted_once_token(request),
        )
    except DomainError as error:
        return _workspace_refusal(request, matter, key=key, form=form, error=str(error))
    return _render_overview(request, matter)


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


def _procedural_link_rows(
    matter: Matter,
    user: Any,
    *,
    bound_for: Any = None,
    form: Any = None,
) -> list[tuple[MatterProceduralLink, Any]]:
    """Each recorded link with the form that corrects it.

    Paired here rather than in the template for `_planned_website_overview_rows`'
    reason: exactly one row may render a *bound* form — the one a refusal came
    back for — and deciding that in the template would mean comparing ids in
    three places. Every other row gets its own unbound form filled from the
    record, so a refused correction on one link cannot put somebody's typed
    address into the box beside another.
    """
    rows: list[tuple[MatterProceduralLink, Any]] = []
    for record in selectors.procedural_links(matter, user):
        if form is not None and bound_for is not None and str(record.pk) == str(bound_for):
            rows.append((record, form))
        else:
            rows.append((record, ProceduralLinkEditForm(link=record)))
    return rows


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


# ---------------------------------------------------------------------------
# Correcting a recorded `Marge`
# ---------------------------------------------------------------------------


def _development_for_correction(
    request: HttpRequest, matter: Matter, development_id: Any
) -> MatterProceduralDevelopment:
    """The development this request may correct, or a 404.

    Scoped through the child's own `visible_to` and not fetched by id off the
    Matter: a `Menetluse areng` may carry a stricter visibility override than its
    parent, and reading it any other way would bypass that. A restricted
    development inside a Matter somebody may see is therefore indistinguishable
    here from one that does not exist — the same answer, in the same shape, to a
    GET of the form and to a POST guessing the UUID, so that neither can be used
    to learn that the row is there (AUTH-003, docs/adr/0038,
    `_external_position_for_correction`).
    """
    return get_object_or_404(
        MatterProceduralDevelopment.objects.visible_to(request.user)
        .filter(matter=matter)
        .select_related("matter"),
        pk=development_id,
    )


def _development_edit_form(
    request: HttpRequest, development: MatterProceduralDevelopment, data: Any = None
) -> ProceduralDevelopmentEditForm:
    """The correction form for one development, opened on what the record says.

    `auto_id` is derived from the record's primary key because a chronology may
    show several of these and two controls sharing an id is enough to make a
    `<label for>` reach the wrong box — the same reason
    `_external_position_edit_form` derives its own.

    **The date reopens on the record and never on today.** An undated development
    opens with an empty box, not with the day somebody is reading the page; an
    approximate one reopens on its own chip with the day box left empty, because
    the stored anchor is a place in a sort and not a day to hand back to somebody
    to re-save (docs/adr/0079 §2, `development_period_initial`).
    """
    auto_id = f"id_menetluse_areng_{development.pk}_%s"
    # The Matter's own pattern, so `Etapp` — offered only on a record that already
    # stores a phase — lists this file's procedure and not a generic one, and the
    # stored phase survives a reclassification that took it out of the pattern
    # (`attach_phase_choices`).
    phases = legal_process.phase_context(matter=development.matter)
    if data is not None:
        return ProceduralDevelopmentEditForm(
            data, auto_id=auto_id, record=development, phases=phases
        )
    return ProceduralDevelopmentEditForm(
        initial={
            "title": development.title,
            "note": development.note,
            # The phase the record actually holds, never the file's current one:
            # this is a correction form, and reopening a step filed under `VTK` on
            # today's `Riigikogus` would be one `Salvesta` away from re-filing it
            # (the rule the day box above keeps, for the same reason).
            "process_phase": development.process_phase,
            # Explicit, and not merely absent. `development_period_initial`
            # returns `{}` for a row with no date at all, so a bare `**` would
            # leave the day box to whatever default it could find — which is the
            # mistake `external_position_period_initial` carries its own `None`
            # to prevent. This form declares no `initial` on the field either, so
            # this says the same thing a second time rather than trusting two
            # declarations to stay apart (docs/adr/0078 §2).
            "occurred_on": None,
            **development_period_initial(development),
            "revision": development.revision_token,
        },
        auto_id=auto_id,
        record=development,
        phases=phases,
    )


def _development_row(
    request: HttpRequest,
    matter: Matter,
    development: MatterProceduralDevelopment,
    *,
    form: ProceduralDevelopmentEditForm | None = None,
    evidence_form: DevelopmentEvidenceForm | None = None,
    error: str = "",
    conflict: MatterProceduralDevelopment | None = None,
    status: int = 200,
) -> HttpResponse:
    """The development back in place, the form that could not save, or the picker.

    One renderer for both, because they swap the same element: `Muuda` replaces
    the milestone's text region with the form, and every answer replaces it
    again — with the corrected record, or with the form still open and what the
    person typed still in it. The `<article>` around it, its dot, its spine
    and its attached files are never in the response, so a correction cannot move
    the row and cannot turn into a second line in the chronology
    (`_external_position_row`, which this deliberately mirrors).

    The milestone is rebuilt through `development_milestone`, the same function
    the chronology itself renders from, so a corrected row cannot come back
    worded differently from the way it will read on the next page load — and so
    that `Juristi märkus` keeps its own label and its own attribution after a
    correction exactly as it has after an initial save (docs/adr/0091 §4).

    ``evidence_form`` is the third thing this region can hold: the `+ Lisa fail`
    picker. It is a separate argument rather than a mode flag because the two
    forms are two acts — one changes what the row says and one adds a paper to
    what it says — and a single «the row is in edit mode» would be the shape in
    which somebody later gave the correction an upload field. Only one of them is
    ever passed; they replace the same region, so a row cannot be correcting and
    capturing at once. A successful capture does **not** come back through here:
    the file it added is rendered by the chronology around this element, so that
    answer is the whole column (`add_development_evidence_view`).
    """
    return render(
        request,
        "matters/partials/development_row.html",
        {
            # A correction this request saved shows its row for a moment, as a
            # column save does (`_row_saved`, docs/adr/0190 §3).
            "row_saved": _row_saved(request, matter, development, status),
            "matter": matter,
            "development": development,
            "milestone": development_milestone(development),
            "development_edit_form": form,
            "development_evidence_form": evidence_form,
            "development_edit_error": error,
            "development_conflict_milestone": (
                development_milestone(conflict) if conflict is not None else None
            ),
            "development_read_query": ENGAGEMENT_READ_QUERY,
        },
        status=status,
    )


def _timeline_steps_form(
    request: HttpRequest, matter: Matter, data: Any = None
) -> TimelineStepsForm:
    """The `Muuda kulgu` panel, opened on what this file actually says.

    The pattern, the stored rows, which phase the file is standing on and which
    phases carry a canonical dated fact — read once and handed to the form, so
    the panel offers this file's own procedure and refuses the two removals
    that would leave the rail saying something untrue.

    **A date box on every phase now.** The panel used to withhold one wherever a
    `Märge` already dated the phase, because the rail borrowed that date. It no
    longer does — the rail is the roadmap and `Teema käik` is the history — so
    withholding the box would leave a phase with no date and no way to give it
    one (QA-006, QA-007).
    """
    phases = legal_process.phase_context(matter=matter)
    # The step rows read once and handed to both rail helpers, as the Matter
    # page does (`_overview_context`); each re-read them on its own before.
    step_rows = legal_process.timeline_step_rows(matter=matter, user=request.user)
    rows, added_rows = step_rows
    # **`+ Lisa samm` places a step after something the person can see**, so the
    # panel reads the rail exactly as the page draws it — the same three reads,
    # the same merge — and offers its items, in its order (docs/adr/0119 §2).
    drawn = without_unused_start(
        matter_rail(
            matter=matter,
            user=request.user,
            rail=legal_process_rail(
                matter=matter, user=request.user, context=phases, step_rows=step_rows
            ),
            milestones=process_steps(matter=matter, user=request.user),
            step_rows=step_rows,
        )
    )
    # An event marker is placed by its own date and may be removed or moved
    # with its record, so it is never offered as the place an added step goes.
    drawn = [step for step in drawn if not step.is_event]
    placed_after = {
        step.key: (drawn[index - 1].key if index else "")
        for index, step in enumerate(drawn)
        if step.kind == legal_process.KIND_STEP
    }
    by_key = {row.rail_key: row for row in added_rows}
    added = [by_key[step.key] for step in drawn if step.key in by_key]
    return TimelineStepsForm(
        data,
        phases=phases,
        rows=rows,
        current_phase=phases.current_phase,
        anchored=legal_process.anchored_phase_keys(matter=matter, user=request.user),
        revision=timeline_steps_revision_token(matter),
        added=added,
        positions=[(step.key, f"{step.label} {step.display_date}".strip()) for step in drawn],
        placed_after=placed_after,
        records=_phase_records(matter, request.user),
    )


def _phase_records(matter: Matter, user: Any) -> dict[str, list[dict[str, str]]]:
    """QA-04: the recorded commencements on `Jõustumine`, for `Muuda kulgu`.

    Active, dated `MatterEffectiveDate` rows the reader may see — the records
    that anchor the phase (`legal_process.anchored_phase_keys`). Each carries its
    own editor's address unless Lovable owns it (`source_ownership`).
    """
    from app.intelligence.enums import EffectiveDateKind, FactStatus
    from app.intelligence.models import MatterEffectiveDate
    from app.matters.process_phases import PHASE_JOUSTUMINE
    from app.matters.source_ownership import lovable_commencement_ids

    owned = {str(pk) for pk in lovable_commencement_ids(matter)}
    rows = []
    for record in MatterEffectiveDate.objects.visible_to(user).filter(
        matter=matter, status=FactStatus.ACTIVE, kind=EffectiveDateKind.KNOWN_DATE
    ):
        rows.append(
            {
                "display": record.display_date,
                "description": record.description,
                "edit_url": ""
                if str(record.pk) in owned
                else reverse(
                    "intelligence:edit_effective_date",
                    kwargs={"matter_id": matter.pk, "pk": record.pk},
                ),
                "lovable": str(record.pk) in owned,
            }
        )
    return {PHASE_JOUSTUMINE: rows} if rows else {}


@login_required
@business_write_required
@require_http_methods(["POST"])
def remove_record_view(request: HttpRequest, pk: Any, kind: str, record_id: Any) -> HttpResponse:
    """`Kustuta` on a user-created block of `Teema käik`.

    One route for all eight removable families, because the act is one act: two
    columns are set on the canonical record, one audit event is written in that
    family's own words, and the projection follows. What differs between them —
    the model, the event, the word the confirmation uses — is `removal.REMOVABLE`
    rather than eight copies of this function (OWNER-04, docs/adr/0102).

    **POST only, and the record is fetched through its own `visible_to`.** A
    reader never reaches here at all (`business_write_required`), and a writer
    who may open the Matter but not the child gets the same 404 a guessed
    identifier gets — the rule `_development_for_correction` states, for the
    reason it states it: a distinguishable refusal is how somebody learns that
    a restricted row is there.

    **No GET, and therefore no confirmation page.** The confirmation is a
    native disclosure in the row — it names what is going and offers `Loobu` —
    so there is nothing for a GET to render and no second address a stale tab
    can sit on (`templates/matters/partials/row_remove.html`).

    **The whole Teema view is re-rendered, header included.** Taking a row off
    the file can change the rail, the phase a later row is grouped under, the
    `Järgmiseks` beside it and — for an `Oluline tähtaeg` — the deadline the
    header states. Swapping only the row would leave four surfaces describing a
    record that is not there.
    """
    matter = get_visible_matter(request, pk)
    try:
        removable = kind_for(kind)
    except DomainError:
        raise Http404 from None
    # Through the child's own chokepoint, so a restricted row inside a Matter
    # this writer may see is indistinguishable from one that does not exist.
    record = get_object_or_404(
        removable.rows.visible_to(request.user).filter(matter=matter), pk=record_id
    )

    try:
        remove_matter_record(
            matter_id=matter.pk,
            kind_key=kind,
            record_id=record.pk,
            actor=request.user,
            expected_revision=request.POST.get("revision") or None,
        )
    except RecordRemovalConflict as conflict:
        return _removal_refusal(request, matter, str(conflict), status=409)
    except DomainError as error:
        # A closed Matter lands here, and so does any refusal the service makes.
        return _removal_refusal(request, matter, str(error), status=400)

    matter.refresh_from_db()
    return _render_overview(request, matter, header_out_of_band=True)


def _removal_refusal(
    request: HttpRequest, matter: Matter, error: str, *, status: int
) -> HttpResponse:
    """Say why the row is still there, on the page the row is on.

    The refusal reuses the workspace's own unowned-error line rather than
    inventing a banner for this one act: it is the slot that exists for exactly
    this — a server refusal no open panel owns — and the disclosure the button
    sat in has closed by the time the answer arrives.
    """
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    context["composer_error"] = error
    return render(request, "matters/partials/overview.html", context, status=status)


def _timeline_steps_refusal(
    request: HttpRequest,
    matter: Matter,
    form: Any,
    *,
    status: int,
    error: str = "",
) -> HttpResponse:
    """Put a refused `Muuda kulgu` back where the person is looking.

    **The success path and the refusal path have different targets, and that is
    not a detail.** A saved panel re-renders the whole Teema view, because
    hiding a phase changes the rail and dating one changes what the rail says
    about every other — so the form declares `hx-target="#teema-vaade"`. A
    *refusal* re-renders the panel, and swapping a panel into that target
    replaces the entire page with a bare form: the rail, the chronology and the
    launcher all gone, and the only way back a manual reload.

    `HX-Retarget` says so per response rather than per form, which is the only
    place the distinction exists. Without it the 400 path had been quietly
    doing the same thing since it was written; the conflict path would have
    joined it.
    """
    response = render(
        request,
        "matters/partials/timeline_steps_form.html",
        {
            "matter": matter,
            "timeline_steps_form": form,
            "timeline_steps_error": error,
            **_rail_removals(request, matter),
        },
        status=status,
    )
    response["HX-Retarget"] = "#menetluse-kulg-muuda"
    response["HX-Reswap"] = "innerHTML"
    return response


def _rail_removals(request: HttpRequest, matter: Matter) -> dict[str, Any]:
    """The expected commencements `Muuda` lists, each with its removal (UX-001).

    The rail drew a ✕ beside every estimate; it is here instead, in the one
    editing panel the rail has. The same population the rail draws — this
    reader's visible, live, active estimates — and the same rule: a colleague's
    may be removed by a writer on an open file (`row_remove.html`, re-checked by
    `remove_record_view`), one from Lovable is listed with where it is changed
    and has no control (`source_ownership`).
    """
    from app.intelligence.enums import COMMENCEMENT_ESTIMATE_KINDS, FactStatus
    from app.intelligence.models import MatterImportantDate

    # Commencement estimates only: a Riigikogu date on the Teema is
    # informational but no expected commencement (docs/adr/0225 §3, CODE-09).
    records = list(
        MatterImportantDate.objects.filter(
            matter=matter,
            kind__in=COMMENCEMENT_ESTIMATE_KINDS,
            status=FactStatus.ACTIVE,
        )
        .visible_to(request.user)
        .select_related("created_by")
        .order_by("period_end", "pk")
    )
    lovable = lovable_commencement_ids(matter) if records else frozenset()
    return {
        "rail_removals": [
            {
                "record": record,
                "lovable": str(record.pk) in lovable,
                "named_by": f"kulg-eemalda-{record.pk}-nimi",
            }
            for record in records
        ],
        "rail_can_remove": matter.is_open and may_write_business_content(request.user),
    }


def _rail_datable_keys(phases: Any, step_rows: Any) -> frozenset[str]:
    """The rail keys a click may date: the pattern's phases and the added steps."""
    keys = {node.phase_key for node in phases.pattern.nodes} if phases.pattern else set()
    keys.update(row.rail_key for row in step_rows[1])
    return frozenset(keys)


def _rail_step(request: HttpRequest, matter: Matter, key: str) -> tuple[str, Any]:
    """The label and stored row of one datable rail step, or a 404.

    Datable means what `_rail_datable_keys` offers the page — a phase of this
    file's pattern, or one of its own added steps read through `visible_to`.
    Anything else is the same 404 an unknown key gets.
    """
    phases = legal_process.phase_context(matter=matter)
    rows, added = legal_process.timeline_step_rows(matter=matter, user=request.user)
    if not matter.is_open or key not in _rail_datable_keys(phases, (rows, added)):
        raise Http404
    # A phase a recorded fact dates — `Jõustumine` with its commencement — is
    # dated by that record and draws no button (`legal_process.html`).
    if key in legal_process.anchored_phase_keys(matter=matter, user=request.user):
        raise Http404
    for row in added:
        if row.rail_key == key:
            return row.title, row
    pattern = phases.pattern
    node = next(node for node in pattern.nodes if node.phase_key == key) if pattern else None
    if node is None:  # pragma: no cover — `_rail_datable_keys` offered it
        raise Http404
    return node.label, rows.get(key)


def _rail_step_date_panel(
    request: HttpRequest,
    matter: Matter,
    *,
    key: str,
    label: str,
    form: RailStepDateForm,
    status: int = 200,
    error: str = "",
) -> HttpResponse:
    response = render(
        request,
        "matters/partials/rail_step_date_form.html",
        {
            "matter": matter,
            "step_key": key,
            "step_label": label,
            "rail_date_form": form,
            "rail_date_error": error,
        },
        status=status,
    )
    if status != 200:
        # Back into the panel slot, never over the whole Teema view — the
        # reason `_timeline_steps_refusal` gives.
        response["HX-Retarget"] = "#menetluse-kulg-muuda"
        response["HX-Reswap"] = "innerHTML"
    return response


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def rail_step_date_view(request: HttpRequest, pk: Any, key: str) -> HttpResponse:
    """A click on a `Menetluse kulg` step — when is it expected?

    GET opens a small panel under the rail with the one `Täpsus` composer,
    opened on what the step holds; POST saves through `set_rail_step_date`
    and re-renders the whole Teema view, because a date moves the rail
    (`timeline_steps_view` explains why). A refusal comes back in the panel
    holding what was chosen. Writers on an open Matter only: the service
    takes the open-Matter lock, and the page draws no button otherwise.
    """
    matter = get_visible_matter(request, pk)
    label, row = _rail_step(request, matter, key)
    occurs_on = row.occurs_on if row is not None else None
    precision = row.occurs_on_precision if row is not None else ""
    if request.method == "GET":
        form = RailStepDateForm(
            occurs_on=occurs_on,
            precision=precision,
            revision=timeline_steps_revision_token(matter),
        )
        return _rail_step_date_panel(request, matter, key=key, label=label, form=form)
    form = RailStepDateForm(request.POST, occurs_on=occurs_on, precision=precision)
    if not form.is_valid():
        return _rail_step_date_panel(request, matter, key=key, label=label, form=form, status=400)
    chosen_on, chosen_precision = form.period
    try:
        set_rail_step_date(
            matter=matter,
            rail_key=key,
            occurs_on=chosen_on,
            precision=chosen_precision,
            actor=request.user,
            expected_revision=form.cleaned_data.get("revision") or None,
        )
    except TimelineStepsConflict as conflict:
        # What was chosen comes back, on the current version, so pressing
        # `Salvesta` again saves it — the retry `timeline_steps_view` gives.
        # Rebuilt from the step as it is *now*, so a kept «Muutmata» chip keeps
        # the period somebody else just saved, not the one this panel opened on.
        retry = request.POST.copy()
        retry["revision"] = timeline_steps_revision_token(matter)
        _label, fresh = _rail_step(request, matter, key)
        form = RailStepDateForm(
            retry,
            occurs_on=fresh.occurs_on if fresh is not None else None,
            precision=fresh.occurs_on_precision if fresh is not None else "",
        )
        form.is_valid()
        status, error = 409, str(conflict)
    except DomainError as error_raised:
        status, error = 400, str(error_raised)
    else:
        return _render_overview(request, matter)
    return _rail_step_date_panel(
        request, matter, key=key, label=label, form=form, status=status, error=error
    )


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def timeline_steps_view(request: HttpRequest, pk: Any) -> HttpResponse:
    """`Muuda kulgu` — open the panel, or save it.

    One small panel that swaps itself in place, like every other correction on
    this page. A GET opens it; a POST saves and re-renders the whole Teema view,
    because hiding a phase changes the rail, and on a file whose phases carry
    dates it changes what the rail says about every one of them.

    **A closed file has no panel**: the GET answers 404, the shape
    `rail_step_date_view` gives (docs/adr/0119 §1). A POST is not stopped
    here — a panel opened before the closure, or a crafted request, reaches
    `set_timeline_steps`, which re-reads the closure under the Matter's row
    lock and refuses with `CLOSED_MATTER_REFUSAL`; nothing is written.
    """
    matter = get_visible_matter(request, pk)
    if request.method == "GET":
        if not matter.is_open:
            raise Http404
        return render(
            request,
            "matters/partials/timeline_steps_form.html",
            {
                "matter": matter,
                "timeline_steps_form": _timeline_steps_form(request, matter),
                **_rail_removals(request, matter),
            },
        )
    form = _timeline_steps_form(request, matter, request.POST)
    if not form.is_valid():
        return _timeline_steps_refusal(request, matter, form, status=400)
    try:
        set_timeline_steps(
            matter=matter,
            steps=form.steps(),
            added=form.added_steps(),
            actor=request.user,
            # What the panel was opened on. Checked under the Matter's row lock
            # inside the service, so two panels open on the same rail cannot
            # both post the whole set and have the second one win silently
            # (QA-004, `timeline_steps_revision_token`).
            expected_revision=form.cleaned_data.get("revision") or None,
        )
    except TimelineStepsConflict as conflict:
        # Refused rather than overwritten, and the panel comes back holding
        # what this person typed: a conflict somebody cannot see their own side
        # of is a conflict they cannot resolve. 409 rather than 400 — the shape
        # `matter_edit` uses for the same situation — because nothing about
        # what they submitted was wrong.
        #
        # Caught before `DomainError`, which it subclasses, so neither the
        # status nor the place is lost to the generic handler below.
        retry = request.POST.copy()
        retry["revision"] = timeline_steps_revision_token(matter)
        form = _timeline_steps_form(request, matter, retry)
        form.is_valid()
        return _timeline_steps_refusal(request, matter, form, status=409, error=str(conflict))
    except DomainError as error:
        return _timeline_steps_refusal(request, matter, form, status=400, error=str(error))
    return _render_overview(request, matter)


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def update_development_view(request: HttpRequest, pk: Any, development_id: Any) -> HttpResponse:
    """`Muuda` on a `Menetluse areng` — a wrong value on a step that happened.

    A step that never happened on this file is `Kustuta`, which is a different
    act with its own route and its own audit event (`remove_record_view`).

    GET opens the form in the chronology row; POST saves it. One route, because
    they are one interaction and the second is only reachable from the first —
    the shape `update_external_position_view`, `update_engagement_view` and
    `edit_entry_view` already use.

    **It corrects this record and nothing beside it.** A `+ Menetluse areng` save
    may have moved `Matter.stage` and set a `Järgmiseks` in the same atomic
    operation; correcting the sentence it recorded does not rewind either of
    them. Those are separate canonical facts with their own correction surfaces,
    and what ties the original three writes together is the `operation_id` they
    share — not a claim that this row owns them. Nor are the development's files
    touched: they are not re-posted here, so a correction can neither detach one
    nor replace an immutable `DocumentVersion` (docs/adr/0084 §8,
    docs/adr/0091 §5.4, docs/adr/0092 §6).

    **Refused on a closed Matter**, like a `Kaasamine` correction and unlike an
    entry's. Every field on this record is substantive — what happened, when, and
    what this office made of it — so correcting one is normal interactive
    business work and a finished file refuses it; reopening is the way out and
    leaves somebody's name on both decisions. The rule is enforced under the
    Matter's row lock inside `correct_procedural_development`, never by whether
    this page rendered a button (docs/adr/0076 §2, docs/adr/0084 §8).
    """
    matter = get_visible_matter(request, pk)
    development = _development_for_correction(request, matter, development_id)

    if request.method == "GET":
        # `Tühista`. Leaving edit mode is a re-read rather than a client-side
        # hide: the boxes may be holding values that were never saved, and the
        # only honest way out of them is to fetch what the record actually says.
        if request.GET.get(ENGAGEMENT_READ_PARAM) == ENGAGEMENT_READ_VALUE:
            return _development_row(request, matter, development)
        return _development_row(
            request, matter, development, form=_development_edit_form(request, development)
        )

    form = _development_edit_form(request, development, request.POST)
    if not form.is_valid():
        return _development_row(request, matter, development, form=form, status=400)

    try:
        corrected = correct_procedural_development(
            development=development,
            title=form.cleaned_data["title"],
            # The resolved anchor and its precision, not the day box: `Kuu`,
            # `Kvartal` and `Aasta` leave that box empty on purpose, and an
            # emptied one is «kuupäev teadmata» rather than a refusal.
            occurred_on=form.cleaned_data.get("occurred_on_value"),
            occurred_on_precision=form.cleaned_data["occurred_on_precision"],
            note=form.cleaned_data.get("note") or "",
            # `None` where this Matter's procedure offers no phases at all, so a
            # title correction on such a record leaves the column alone rather
            # than silently clearing it (`correct_procedural_development`).
            process_phase=(
                form.cleaned_data.get("process_phase") or ""
                if "process_phase" in form.fields
                else None
            ),
            actor=request.user,
            expected_revision=form.cleaned_data.get("revision") or "",
        )
    except ProceduralDevelopmentConflict as conflict:
        # 409, and nothing was written. The form stays open holding this person's
        # values and the version that beat them arrives beside it to read;
        # neither is chosen for them. The hidden token is **not** advanced:
        # adopting the newer one here would be this view deciding that the next
        # submit may overwrite what the other writer saved (QA-09).
        return _development_row(
            request,
            matter,
            development,
            form=form,
            error=str(conflict),
            conflict=conflict.current,
            status=409,
        )
    except DomainError as error:
        # A closed Matter lands here, and so does any refusal the service makes.
        # The sentence goes into the form that is still open rather than into a
        # panel this row does not have.
        return _development_row(
            request, matter, development, form=form, error=str(error), status=400
        )

    return _development_row(request, matter, corrected)


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def add_development_evidence_view(
    request: HttpRequest, pk: Any, development_id: Any
) -> HttpResponse:
    """`+ Lisa fail` — another paper supporting a step the file already records.

    GET opens the picker in the chronology row; POST captures what was chosen.
    One route, because they are one interaction and the second is only reachable
    from the first — the shape `update_development_view` beside it already uses,
    and the picker replaces the same region, so `Muuda` and this cannot both be
    open on one row.

    **It adds, and it does not touch the record.** `Sündmus`, the period,
    `Juristi märkus`, the `Hetkeseis` the original save may have moved and the
    `Järgmiseks` it may have opened are all left exactly as that operation left
    them; the files the development already carries are not re-posted, so nothing
    here can detach one or supersede an immutable `DocumentVersion`. This is not
    `Muuda` widened — it is the act `Muuda` deliberately does not perform
    (`ProceduralDevelopmentEditForm`, docs/adr/0084 §8, docs/adr/0091 §5.4).

    **The answer is the whole column, not the row**, and that is the one place
    this differs from the correction beside it. A correction changes words inside
    the row and the row is the honest swap target; an addition puts a *file*
    under the row, and the file list is rendered by the chronology around it
    (`timeline_items.html`, `timeline._with_linked_files`). Coming back with the
    row alone would answer a successful upload with a row that looks exactly as
    it did before. So this returns the re-rendered column, which is what every
    other addition on this workspace returns and what makes the new file appear
    where a reader is already looking.

    A refusal takes the same route for the same reason, through
    `_workspace_refusal`: the column comes back with the sentence above it. There
    is nothing to preserve in the form — a browser will not repopulate a file
    picker whatever the server sends — so the usual «bring their words back»
    concern does not arise here, and a refusal that left a stale picker open
    would be the page suggesting the choice survived.

    **Every rule is the service's**, taken under the Matter's row lock rather
    than decided by whether this page drew a button: a closed Matter, a
    development that is not on this Teema, and an upload the evidence rules
    refuse are all answered inside `add_development_evidence`. The browser that
    posts may be holding a page from before somebody else closed the file.

    The development is resolved through its **own** `visible_to` scope before
    anything else, so a restricted step inside a Matter this reader may see is
    indistinguishable here from one that does not exist — the same answer, in the
    same shape, to a GET of the picker and to a POST guessing the UUID
    (AUTH-003, `_development_for_correction`).
    """
    matter = get_visible_matter(request, pk)
    development = _development_for_correction(request, matter, development_id)

    if request.method == "GET":
        # `Tühista`. Leaving the picker is a re-read rather than a client-side
        # hide, exactly as it is for the correction: the row is rendered from
        # what the record actually says.
        if request.GET.get(ENGAGEMENT_READ_PARAM) == ENGAGEMENT_READ_VALUE:
            return _development_row(request, matter, development)
        return _development_row(
            request,
            matter,
            development,
            evidence_form=DevelopmentEvidenceForm(record=development),
        )

    form = DevelopmentEvidenceForm(request.POST, request.FILES, record=development)
    if not form.is_valid():
        return _evidence_refusal(request, matter, key="development_evidence_form", form=form)

    try:
        workspace.add_development_evidence(
            development=development,
            author=request.user,
            uploads=form.cleaned_data["attachments"],
        )
    except DomainError as error:
        return _evidence_refusal(
            request, matter, key="development_evidence_form", form=form, error=str(error)
        )

    return _render_overview(request, matter)


def _evidence_refusal(
    request: HttpRequest, matter: Matter, *, key: str, form: Any, error: str = ""
) -> HttpResponse:
    """Re-render the column with a refused `+ Lisa fail` back on its own row.

    Deliberately **not** `_workspace_refusal`, for the reason
    `_website_overview_refusal` gives: that helper answers by reopening a
    `LISA TEEMALE` panel, and this act has none. Routed through it, the refused
    form became a page-wide variable — so every row of the same kind drew the
    picker, all with one id, all with the same error — and the sentence, owned
    by no panel, landed under `PRAEGUNE TEGEVUS` (ENG-036).

    Here the form goes back under ``key`` and carries its own record
    (`RecordEvidenceForm.record`); the row template draws the picker only where
    that record is the row's. The sentence is the field's own error — the
    service's refusal is added to the field — so it prints under the picker it
    is about, associated with it, and nowhere else. Nothing about the record is
    stored on the model to get there.

    A closed Matter's header rides along out of band, as it does for every
    refusal that tells a stale tab the file was shut (`_workspace_refusal`).
    """
    if error:
        form.add_error("attachments", error)
    matter.refresh_from_db(fields=["is_open"])
    context = _overview_context(request, matter)
    context.update(_header_context(request, matter))
    context[key] = form
    # The reopened `+ Lisa töödokument` picker's `Tühista` re-reads the row, as
    # it does when the row drew the picker itself (`_sent_opinion_row`).
    context["sent_opinion_read_query"] = ENGAGEMENT_READ_QUERY
    body = render_to_string("matters/partials/overview.html", context, request=request)
    if not matter.is_open:
        context["header_out_of_band"] = True
        body += render_to_string("matters/partials/header.html", context, request=request)
    return HttpResponse(body, status=400)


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


def _page_number(raw: Any) -> Any:
    """``?leht=0`` or a negative page is the first page, not the last (L-177).

    Django's `get_page` answers any page below 1 with the last one.
    """
    try:
        number = int(str(raw))
    except (TypeError, ValueError):
        return raw
    return max(number, 1)
