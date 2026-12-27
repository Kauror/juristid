"""Correcting what a Teema's history says: a recorded `Marge` and its evidence,
removing a record, and the steps and dates of the timeline rail.

A corrected `Marge` answers with its own row; what the rail also states is
redrawn with it.

Out of `app/matters/views.py`, which was split by page. What the parts of the
Teema page share comes from `app/matters/matter_page_support.py` and what every
page shares from `app/matters/view_support.py`, never from `views.py`. The
routes in `urls.py` name this file; `views.py` does not carry these names any more.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth.decorators import login_required
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
)
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from app.core.authorization import (
    may_write_business_content,
)
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.matters import (
    legal_process,
    workspace,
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
    _evidence_refusal,
    _header_context,
    _overview_context,
    _rail_datable_keys,
    _render_overview,
    _row_saved,
)
from app.matters.models import (
    Matter,
    MatterProceduralDevelopment,
)
from app.matters.procedural_development_services import (
    TIMELINE_STEPS_CONFLICT,
    ProceduralDevelopmentConflict,
    TimelineStepsConflict,
    correct_procedural_development,
    set_rail_step_date,
    set_timeline_steps,
    timeline_steps_revision_token,
)
from app.matters.process_timeline import process_steps
from app.matters.rail_and_note_forms import (
    DevelopmentEvidenceForm,
    ProceduralDevelopmentEditForm,
    RailStepDateForm,
    TimelineStepsForm,
    development_period_initial,
)
from app.matters.removal import (
    RecordRemovalConflict,
    kind_for,
    remove_matter_record,
)
from app.matters.source_ownership import (
    lovable_commencement_ids,
)
from app.matters.timeline import (
    development_milestone,
)
from app.matters.view_support import (
    get_visible_matter,
)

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


def _timeline_steps_conflict(request: HttpRequest, matter: Matter) -> HttpResponse:
    """The panel again, after somebody else changed the rail while it was open.

    Refused rather than overwritten, and holding what this person typed: a
    conflict somebody cannot see their own side of is one they cannot resolve.
    What they did not touch takes the value it has now, and a date both changed
    is stated beside its box, so the second `Salvesta` puts back nothing they
    have not seen (docs/adr/0104 §2). 409 rather than 400, because nothing about
    what they submitted was wrong.
    """
    # Read before the rows, so a save in between is refused once more.
    revision = timeline_steps_revision_token(matter)
    retry, both_changed = _timeline_steps_form(request, matter).merged_post(request.POST)
    retry["revision"] = revision
    form = _timeline_steps_form(request, matter, retry)
    form.both_changed = both_changed
    form.is_valid()
    return _timeline_steps_refusal(request, matter, form, status=409, error=TIMELINE_STEPS_CONFLICT)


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
    # A closed file opens no panel; a save from a page opened before the closure
    # goes on to the service, which refuses it with the sentence that says so.
    if not matter.is_open and request.method == "GET":
        raise Http404
    if key not in _rail_datable_keys(phases, (rows, added)):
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
    held_now: str = "",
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
            "rail_date_held_now": held_now,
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
    held_now = ""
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
        # The other person's date beside the one typed here, in the words
        # `Muuda kulgu` uses for it (`TimelineStepsForm._their_answers`).
        held_on = fresh.occurs_on if fresh is not None else None
        same = held_on == chosen_on and (
            held_on is None or fresh.occurs_on_precision == chosen_precision
        )
        if not same:
            held_now = f"Eeldatav: {fresh.display_date if held_on else '—'}"
        status, error = 409, str(conflict)
    except DomainError as error_raised:
        status, error = 400, str(error_raised)
    else:
        return _render_overview(request, matter)
    return _rail_step_date_panel(
        request,
        matter,
        key=key,
        label=label,
        form=form,
        status=status,
        error=error,
        held_now=held_now,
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
    # Before the answers are judged: a panel opened before somebody else added a
    # step holds no boxes for it, and those would read as emptied ones. The
    # service compares again, under the lock.
    opened_on = request.POST.get("revision")
    if matter.is_open and opened_on and opened_on != timeline_steps_revision_token(matter):
        return _timeline_steps_conflict(request, matter)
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
    except TimelineStepsConflict:
        return _timeline_steps_conflict(request, matter)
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
