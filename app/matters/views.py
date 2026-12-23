"""The Matter page and the acts on it. Teemad, Minu asjad, Saabunud and
creating a Teema have their own files beside this one.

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

import unicodedata
import uuid
from collections.abc import Sequence
from typing import Any, cast

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F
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
from django.views.decorators.http import require_GET, require_http_methods, require_safe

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
    may_write_business_content,
)
from app.core.client_ip import client_ip
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.core.request_params import bounded_int
from app.core.text import folded_contains
from app.documents.enums import DocumentRole
from app.documents.filenames import NFC
from app.documents.models import Document
from app.documents.pending import human_size
from app.documents.services import (
    DocumentFormAlreadySaved,
    link_working_document,
    offered_document_roles,
)
from app.matters import (
    date_order,
    legal_process,
    presence,
    selectors,
    step_launch,
    workspace,
)
from app.matters.change_lines import word_for_reader
from app.matters.deletion import (
    DELETION_CONFIRMATION_STALE,
    DeletionConfirmationStale,
    deletion_may_be_offered,
    may_delete_permanently,
    permanently_delete_matter,
    plan_matter_deletion,
    record_refused_deletion,
)
from app.matters.document_context import related_records
from app.matters.edit_merge import merge_link, merge_page, page_base, read_base
from app.matters.entry_enums import EntryKind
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
    FollowUpCheckForm,
    FollowUpDateForm,
    FollowUpRestartForm,
    KodaOpinionForm,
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
)
from app.matters.initiative import (
    is_koda_initiative,
    names_koda_proposal,
)
from app.matters.intake import (
    named_addressees,
)
from app.matters.intake_suggestions import (
    CurrentValues,
    SuggestedField,
    analyse_matter,
    prefill_initial,
)
from app.matters.legal_process import (
    legal_process_rail,
    matter_rail,
    without_unused_start,
)
from app.matters.matter_page_support import (
    ENGAGEMENT_READ_PARAM,
    ENGAGEMENT_READ_QUERY,
    ENGAGEMENT_READ_VALUE,
    STALE_REVISION_REFUSAL,
    WEBSITE_OVERVIEW_READ_PARAM,
    WEBSITE_OVERVIEW_READ_QUERY,
    WEBSITE_OVERVIEW_READ_VALUE,
    _closure_needs_confirmation,
    _date_order_confirmation,
    _drawn_from_an_older_revision,
    _engagement_feedback_form,
    _evidence_refusal,
    _expose_closure_digest,
    _external_position_for_correction,
    _external_position_row,
    _header_context,
    _hold_the_drawn_revision,
    _mark_closure_refused,
    _named_action_id,
    _named_rounds_to_finish,
    _overview_context,
    _planned_website_overview_rows,
    _posted_once_token,
    _posted_uuid,
    _procedural_link_rows,
    _rail_datable_keys,
    _record_external_position,
    _render_overview,
    _reopen_context,
    _row_saved,
    _timeline_filter,
    _website_overview_link_form,
    _with_current_work_rows,
    _without_column,
    _workspace_refusal,
    attach_feedback_form,
    attach_wait_form,
    feedback_deadline_choices,
)
from app.matters.models import (
    WEBSITE_OVERVIEW_TITLE_MAX_LENGTH,
    Entry,
    Matter,
    MatterEngagement,
    MatterExternalPosition,
    MatterProceduralDevelopment,
    MatterProceduralLink,
    MatterWebsiteOverview,
)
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
    matter_revision_token,
    open_engagement_feedback_wait,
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
)
from app.matters.stage_episodes import (
    offered_next_stages,
    offered_reopening_stages,
)
from app.matters.timeline import (
    attach_round_positions,
    development_milestone,
    engagement_milestone,
    entry_completes_a_step,
    entry_opening,
    entry_plain_text,
    matter_timeline,
)
from app.matters.view_support import (
    NOTE_PREFIX,
    TIMELINE_PAGE_SIZE,
    get_visible_matter,
)
from app.organisations.models import Organisation
from app.related_materials.selectors import related_materials_for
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
    opinions_url,
    sent_submission_by_document,
    unregistered_opinion_documents,
)
from app.workflow import plan as work_plan
from app.workflow.enums import DatePrecision, PlanStepOperation
from app.workflow.follow_ups import FOLLOW_UP_CHANGED, FollowUpClosureUnconfirmed, pending_checks
from app.workflow.models import MatterPlanStep, NextAction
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


# ---------------------------------------------------------------------------
# The Matter page
# ---------------------------------------------------------------------------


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


#: The «AI» tab's 404: a finding not on this Teema, or a helper switched off.
AI_NOT_HERE = "Seda AI leidu siin ei ole."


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
