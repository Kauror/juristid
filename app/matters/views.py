"""The Matter page and the acts on it. Teemad, Minu asjad, Saabunud,
creating a Teema, editing one, its current work and its history have their own
files beside this one.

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
from typing import Any

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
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
from app.core.authorization import (
    may_write_business_content,
)
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.core.request_params import bounded_int
from app.core.text import folded_contains
from app.documents.enums import DocumentRole
from app.documents.filenames import NFC
from app.documents.models import Document
from app.documents.pending import human_size
from app.documents.services import (
    offered_document_roles,
)
from app.matters import (
    legal_process,
    selectors,
    step_launch,
    workspace,
)
from app.matters.document_context import related_records
from app.matters.forms import (
    ENGAGEMENT_UNCHANGED,
    FOLLOW_UP_CLOSURE_FIELD,
    CompactClosureForm,
    CompactEffectiveDateForm,
    CompactEngagementForm,
    CompactImportantDateForm,
    CompactMeetingForm,
    CompactOtherForm,
    CompactResponseDeadlineForm,
    CompactWebsiteOverviewForm,
    CompactWorkVictoryForm,
    DevelopmentEvidenceForm,
    EngagementEvidenceForm,
    EngagementFeedbackForm,
    EngagementForm,
    EngagementWaitForm,
    ExternalPositionEditForm,
    ExternalPositionEvidenceForm,
    KodaOpinionForm,
    PlanRevisionForm,
    ProceduralDevelopmentEditForm,
    ProceduralLinkEditForm,
    RailStepDateForm,
    StartPlanStepForm,
    TimelineStepsForm,
    WebsiteOverviewLinkForm,
    WorkingDocumentForm,
    development_period_initial,
    external_position_period_initial,
)
from app.matters.intake import (
    named_addressees,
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
    WEBSITE_OVERVIEW_READ_PARAM,
    WEBSITE_OVERVIEW_READ_QUERY,
    WEBSITE_OVERVIEW_READ_VALUE,
    _closure_needs_confirmation,
    _engagement_feedback_form,
    _evidence_refusal,
    _external_position_for_correction,
    _external_position_row,
    _header_context,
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
    _website_overview_link_form,
    _with_current_work_rows,
    _workspace_refusal,
    attach_feedback_form,
    attach_wait_form,
    feedback_deadline_choices,
)
from app.matters.models import (
    WEBSITE_OVERVIEW_TITLE_MAX_LENGTH,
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
    request_response_deadline,
)
from app.matters.return_link import results_return_url
from app.matters.services import (
    EngagementEditConflict,
    ExternalPositionConflict,
    ProceduralDevelopmentConflict,
    ProceduralLinkConflict,
    TimelineStepsConflict,
    WebsiteOverviewConflict,
    correct_engagement,
    correct_external_position,
    correct_procedural_development,
    engagement_revision_token,
    open_engagement_feedback_wait,
    resolve_addressee,
    set_rail_step_date,
    set_timeline_steps,
    timeline_steps_revision_token,
)
from app.matters.source_ownership import (
    lovable_commencement_ids,
)
from app.matters.stage_episodes import (
    offered_next_stages,
)
from app.matters.timeline import (
    attach_round_positions,
    development_milestone,
    engagement_milestone,
)
from app.matters.view_support import (
    get_visible_matter,
)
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
from app.workflow.enums import PlanStepOperation
from app.workflow.follow_ups import FollowUpClosureUnconfirmed, pending_checks
from app.workflow.models import MatterPlanStep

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
