"""What the parts of the Teema page share: the page's own contexts and tabs, the
redrawn overview an HTMX act answers with, the workspace's forms and refusals,
and the rows more than one act redraws.

A helper is here when two or more parts of the page use it, or when one that
does needs it. No route points at this file.

Out of `app/matters/views.py`, which was split by page. What every page
shares comes from `app/matters/view_support.py`; nothing here comes from
`views.py`, which imports the names its own code still uses.
"""

from __future__ import annotations

import functools
import uuid
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

from django import forms
from django.db.models import F, prefetch_related_objects
from django.http import (
    HttpRequest,
    HttpResponse,
)
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.utils import timezone

from app.accounts.selectors import (
    assignable_including,
)
from app.ai_helpers import teema as ai_teema
from app.ai_helpers.enums import Helper
from app.core.authorization import (
    may_write_business_content,
)
from app.core.dates import (
    add_months,
    format_estonian_date,
    short_day_month,
    weekday_letter,
)
from app.core.errors import DomainError
from app.documents.models import Document
from app.intelligence.selectors import (
    matter_intelligence,
)
from app.legacy_import.lovable_errors import error_lines as lovable_error_lines
from app.legacy_import.register_display import (
    register_facts_for,
    snapshot_label,
    source_instruction_for,
)
from app.matters import (
    date_order,
    legal_process,
    rail_events,
    selectors,
    step_launch,
    timeline_links,
    work_items,
    workspace,
)
from app.matters.action_forms import (
    CompleteCurrentActionForm,
    CompletePlannedActionForm,
    FollowUpCheckForm,
    FollowUpDateForm,
    NextActionForm,
    PlannedActionForm,
    ReviewActionForm,
)
from app.matters.current_work import chronological_rows
from app.matters.deletion import (
    deletion_may_be_offered,
    may_delete_permanently,
)
from app.matters.engagement_forms import (
    CompactEngagementForm,
    EngagementEvidenceForm,
    EngagementFeedbackForm,
    EngagementWaitForm,
)
from app.matters.engagement_services import engagement_revision_token
from app.matters.enums import (
    RecordMode,
)
from app.matters.episode_timeline import (
    GROUPED_WINDOW,
    is_period_boundary,
    matter_episode_timeline,
)
from app.matters.external_position_forms import (
    ExternalPositionEditForm,
    ExternalPositionEvidenceForm,
    FeedbackForm,
    KodaOpinionForm,
)
from app.matters.follow_up_restart import restart_offers
from app.matters.form_fields import FOLLOW_UP_CLOSURE_FIELD
from app.matters.initiative import (
    KODA_INITIATIVE_LABEL,
    is_koda_initiative,
)
from app.matters.legal_process import (
    KODA_STOPPED_LABEL,
    legal_process_rail,
    matter_rail,
    without_unused_start,
)
from app.matters.matter_edit_forms import (
    BriefSummaryForm,
    CompactClosureForm,
    PersonalNoteForm,
    ReopenForm,
)
from app.matters.matter_edit_services import (
    matter_field_revisions,
    personal_note_record,
    personal_note_revision,
)
from app.matters.models import (
    Matter,
    MatterEngagement,
    MatterExternalPosition,
    MatterProceduralLink,
    MatterWebsiteOverview,
)
from app.matters.next_step import upcoming_milestone
from app.matters.organisation_fields import read_organisation_choices
from app.matters.period_fields import period_initial
from app.matters.plan_view import Recommendation, recommendation_for
from app.matters.procedural_link_forms import ProceduralLinkEditForm
from app.matters.process_timeline import process_steps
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
    answerable_submissions,
    deadline_revision,
    ended_deadlines,
    linkable_answers,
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
    external_position_milestone,
    matter_timeline,
)
from app.matters.view_support import (
    NOTE_PREFIX,
    TIMELINE_PAGE_SIZE,
    get_visible_matter,
)
from app.organisations.models import Organisation
from app.related_materials.selectors import related_materials_for
from app.submissions.opinions import (
    opinion_rail,
)
from app.taxonomy.legal_instruments import OTHER_LEGAL_INSTRUMENT_KEYS
from app.taxonomy.vocabulary import selectable_policy_areas
from app.workflow.consistency import current_work_alerts
from app.workflow.models import NextAction
from app.workflow.selectors import stages_including
from app.workflow.stage_guidance import ATYPICAL_STAGE_NOTE, atypical_stage_keys

#: `?kaik=koik` reads the grouped `Teema käik` whole (AUD-008).
TIMELINE_HISTORY_PARAM = "kaik"
TIMELINE_HISTORY_ALL = "koik"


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


#: The «AI» tab's path (owner, 16.12.2026), read like `DOCUMENTS_TAB_PATH`.
AI_TAB_PATH = "/ai/"


def _on_ai_tab(request: HttpRequest) -> bool:
    """Whether the page that sent this request is a Matter's «AI» tab."""
    return request.headers.get("HX-Current-URL", "").rstrip("/").endswith(AI_TAB_PATH.rstrip("/"))


def _without_column(request: HttpRequest) -> bool:
    """Whether the asking tab has no Teema column for a header save to redraw."""
    return _on_documents_tab(request) or _on_registers_tab(request) or _on_ai_tab(request)


def register_notes(user: Any, matter: Matter) -> list[Any]:
    """The failing registers of this Teema that ``user`` has not seen said yet."""
    from app.register_watch import coverage

    return coverage.unseen(user, matter)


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
    # The menu and its dimming read one list, and `Õigusakt` once for the two
    # readers below (a no-op where the overview has prefetched it already).
    stages = list(stages_including(matter.stage))
    prefetch_related_objects([matter], "legal_instruments")
    ended = functools.cache(lambda: ended_deadlines(matter, request.user))
    response_deadline = selectors.response_deadline_of(matter, request.user)
    opinion_lines = opinion_rail(matter, viewer=request.user)
    opinion_rail_deadline = _opinion_rail_deadline(matter, request.user)
    # `KOJA ARVAMUS` prints its deadline only where it lists no file, and a file
    # may stand there with no send recorded: then it states neither.
    stated_above = opinion_rail_deadline is not None and not opinion_lines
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
        # Its register keeps failing (docs/adr/0278).
        # Callable: asked only where `matter_banner.html` is drawn.
        "register_notes": functools.cache(lambda: register_notes(request.user, matter)),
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
        "stages": stages,
        # Which of them do not normally fit the file's `Õigusakt`: drawn quieter
        # and still pressable (docs/adr/0130, amendment of 2026-12-24).
        "atypical_stage_keys": atypical_stage_keys(
            [stage.key for stage in stages],
            [instrument.key for instrument in matter.legal_instruments.all()],
        ),
        "atypical_stage_note": ATYPICAL_STAGE_NOTE,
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
        "response_deadline": response_deadline,
        # What `ARVAMUSE TÄHTAJAD` states: the deadline still owed, unless
        # `KOJA ARVAMUS` just above it already does.
        "rail_deadline": (
            response_deadline
            if response_deadline and not response_deadline.settled and not stated_above
            else None
        ),
        # The deadline's history and the form's choices. Callables, cached, so
        # only a surface that draws them pays: the header asks for the last
        # ended one when no deadline is current, the rail for those whose answer
        # was withdrawn, and the editor offers the sent opinions to a writer
        # (`app/matters/response_deadlines.py`).
        "deadline_revision": deadline_revision(matter),
        "ended_deadlines": ended,
        "deadlines_to_review": functools.cache(
            lambda: [row for row in ended() if row.needs_review]
        ),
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
        "opinion_rail": opinion_lines,
        # `KOJA ARVAMUS` states the `Arvamuse tähtaeg` until Koda has sent an
        # opinion on this file, and never after — a later request's deadline
        # is the header's and the process strip's (owner's round, 2026-10-07).
        "opinion_rail_deadline": opinion_rail_deadline,
        "today": timezone.localdate(),
    }


def _opinion_cards_out_of_band(request: HttpRequest, context: dict[str, Any]) -> str:
    """`KOJA ARVAMUS` and `ARVAMUSE TÄHTAJAD`, for a save that does not redraw the rail.

    ``context`` is `_header_context`'s. Both cards are always on the page, the
    second as a hidden place when it has nothing to say, so each swap lands.
    """
    context = {**context, "rail_out_of_band": True}
    return "".join(
        render_to_string(f"matters/partials/{card}.html", context, request=request)
        for card in ("opinion_rail", "response_deadline_rail")
    )


def _reopen_context(
    matter: Matter, *, episodes: Any = None, instrument_keys: Any = None
) -> dict[str, Any]:
    """«Ava uuesti»'s stage picker, for the closed banner — and nothing for an open Matter."""
    if matter.is_open:
        return {"reopen_form": None}
    offered = offered_reopening_stages(matter, episodes=episodes, instrument_keys=instrument_keys)
    return {"reopen_form": ReopenForm(offered=offered)}


# ---------------------------------------------------------------------------
# The HTMX actions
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


#: How `Tühista` asks for a `Kaasamine` row back in its read state.
#:
#: The same two constants `edit_entry_view` uses, under their own names because
#: the two rows are two swap targets and a shared spelling would suggest one
#: control opens both (`ENTRY_READ_PARAM`).
ENGAGEMENT_READ_PARAM = "vaade"
ENGAGEMENT_READ_VALUE = "lugemine"
ENGAGEMENT_READ_QUERY = f"?{ENGAGEMENT_READ_PARAM}={ENGAGEMENT_READ_VALUE}"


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


# ---------------------------------------------------------------------------
# Planned actions
# ---------------------------------------------------------------------------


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


#: The same question, for the `Ülevaade / uudis` link a chronology row shows.
#: Its own constants rather than the entry's reused, so the two controls can
#: never be tied to each other by a value one of them changes.
WEBSITE_OVERVIEW_READ_PARAM = "vaade"
WEBSITE_OVERVIEW_READ_VALUE = "lugemine"
WEBSITE_OVERVIEW_READ_QUERY = f"?{WEBSITE_OVERVIEW_READ_PARAM}={WEBSITE_OVERVIEW_READ_VALUE}"


# ---------------------------------------------------------------------------
# `Ülevaade / uudis`
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# The Teema workspace
# ---------------------------------------------------------------------------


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
        if (
            name in UNSAVED_CONTENT_SKIP
            or isinstance(field, forms.ChoiceField)
            or field.widget.is_hidden
        ):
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


# ---------------------------------------------------------------------------
# `Soovitatud järgmisena`
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Correcting a recorded `Marge`
# ---------------------------------------------------------------------------


def _rail_datable_keys(phases: Any, step_rows: Any) -> frozenset[str]:
    """The rail keys a click may date: the pattern's phases and the added steps."""
    keys = {node.phase_key for node in phases.pattern.nodes} if phases.pattern else set()
    keys.update(row.rail_key for row in step_rows[1])
    return frozenset(keys)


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
