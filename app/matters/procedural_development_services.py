"""A `Märge` about the proceeding, and the steps of `Muuda kulgu` with the dates on
the rail.

The rules for all services are at the top of `app/matters/service_support.py`.
"""

from __future__ import annotations

import hashlib
from typing import Any

from django.db import transaction
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.services import record_change_event
from app.core.errors import DomainError
from app.matters.locks import (
    lock_open_matter_for_business_write,
)
from app.matters.models import (
    DEVELOPMENT_TITLE_MAX_LENGTH,
    Matter,
    MatterProceduralDevelopment,
)
from app.matters.service_support import (
    _normalised_precision,
)
from app.workflow.enums import DatePrecision

#: What a `Märge` holding nothing at all is told.
#:
#: **Not «the title is missing».** A title is optional since docs/adr/0105 §4,
#: and what this refuses is a save with no sentence, no file, no stage *and* no
#: next step — a press that would leave a dated row on the file saying nothing.
#: So the sentence names the four ways to answer rather than one of them, and it
#: is raised where the four can be seen together: the operation
#: (`app.matters.workspace.add_procedural_development`), repeated by the panel
#: beside the controls (`MatterProgressForm.clean`).
#:
#: «Kirjuta tegevus» because the one control that writes these asks `Tegevus`
#: (docs/adr/0124): it was «Kirjuta, mis juhtus», and before that «mis
#: menetluses juhtus», each the panel's own word at the time. It no longer
#: names «järgmine tegevus» as a fourth answer — the panel has no box of that
#: name, and a step made from it is the sentence itself, which this already
#: asks for. The operation still counts a separate ``next_text`` as content
#: for the callers that pass one (docs/adr/0097 §6).
DEVELOPMENT_NEEDS_SOMETHING = "Kirjuta tegevus, lisa fail või vali uus hetkeseis."
#: What a `Muuda` that would take the last words off a file-less `Märge` is told.
#:
#: Its own sentence, because the correction form has no file control, no
#: `Hetkeseis` and no next step to offer: telling somebody to add one of those
#: would point at controls the form does not have. The way out of a row that
#: should not be there at all is `Kustuta` (docs/adr/0102), and the sentence says
#: so (ENG-060).
DEVELOPMENT_CORRECTION_LEAVES_NOTHING = (
    "Märge ei saa jääda tühjaks. Kirjuta, mis juhtus, või kustuta märge, kui see on vale."
)


def development_row_says_something(*, title: Any, note: Any, has_files: bool) -> bool:
    """What a `Märge` row itself holds: a sentence, a note, or a file.

    **The row's own content, and nothing the save beside it did.** A `Märge` may
    also have moved the `Hetkeseis` or set the next step, and those are real
    effects of the operation that wrote it — but they are facts about the Matter
    and the `NextAction`, correctable on their own surfaces, not something this
    row says. Reading them as row content would make a correction's answer depend
    on whether removing the `Märge` should take them with it, which is an open
    question this rule must not decide (ENG-020). The date and `Etapp` are not
    content either: the panel fills both in, so every press would carry them.
    """
    return bool((title or "").strip() or (note or "").strip() or has_files)


def development_save_says_something(
    *, title: Any, note: Any, has_files: bool, moves_stage: bool, next_text: Any
) -> bool:
    """docs/adr/0105 §4: a `Märge` saves if it writes *something*.

    The row's own content (:func:`development_row_says_something`), or a
    `Hetkeseis` that actually **moves**, or a next step. ``moves_stage`` is the
    effect and not the request: choosing the stage the file already has makes
    `change_stage` write nothing, so it is not content (ENG-060). The operation
    answers it on the Matter row it has locked; the panel answers it early, from
    the stage the page was drawn with, so a person reads the refusal beside the
    controls — and whichever answer is later decides.
    """
    return (
        development_row_says_something(title=title, note=note, has_files=has_files)
        or moves_stage
        or bool((next_text or "").strip())
    )


#: A `Märge` may be dated in the past, today or the future (docs/adr/0121 §3):
#: «istung 12.11» written down ahead of the sitting is a real note. ENG-004's
#: refusal is gone. What the date *means* is read elsewhere — a `Märge` ahead
#: of us is marked `Eesolev` in Teema käik, is not evidence that a phase was
#: reached (`app.matters.legal_process`) and never becomes the next step by
#: being ahead (`app.matters.next_step`). A step is made from one only when the
#: person ticks `Märgi järgmiseks tegevuseks`, and it is then a `NextAction` of
#: its own, written through the ordinary service (docs/adr/0124).
#: What a stale correction is told. The sibling of `EXTERNAL_POSITION_EDIT_CONFLICT`
#: and deliberately the same shape of sentence.
DEVELOPMENT_EDIT_CONFLICT = "Märget on vahepeal mujal muudetud."


class ProceduralDevelopmentConflict(DomainError):
    """The development changed elsewhere between rendering a form and saving it.

    Carries the row as it now stands, because a conflict a person cannot see the
    other side of is a conflict they cannot resolve — the same reasoning, and
    deliberately the same shape, as :class:`ExternalPositionConflict`.
    """

    def __init__(self, current: MatterProceduralDevelopment) -> None:
        super().__init__(DEVELOPMENT_EDIT_CONFLICT)
        self.current = current


def development_revision(development: MatterProceduralDevelopment) -> str:
    """Which version of a development a rendered correction form was filled from."""
    return development.updated_at.isoformat()


@transaction.atomic
def record_procedural_development(
    *,
    matter: Matter,
    title: str,
    occurred_on: Any = None,
    occurred_on_precision: str = DatePrecision.EXACT.value,
    note: str = "",
    process_phase: str = "",
    actor: Any = None,
) -> MatterProceduralDevelopment:
    """Record one step the external procedure took.

    «Ministeerium saatis eelnõu uue versiooni», «Eelnõu jõudis Riigikokku». The
    canonical fact, written once, on the Matter it belongs to.

    **Writes nothing else.** No `Entry` — one act must not become two records
    that can disagree, which is the rule `add_engagement` and
    `record_external_position` both state. No `Submission`, no
    `MatterImportantDate`, no `NextAction` and no work item: a development is
    something that has already happened, and a record that generated work would
    make every Matter carrying one read as owing something (docs/adr/0078 §3,
    docs/adr/0084 §5). A stage change and a next step may be saved *beside* it,
    and that is one atomic operation over three canonical services rather than
    three columns on this row (`app.matters.workspace.add_procedural_development`).

    **Nothing is derived from the title.** No stage is inferred from «Eelnõu
    jõudis Riigikokku», no vocabulary is matched, and no procedural link is
    created or read. Package B's links are references — where a proceeding lives
    — and a reference is not an event (docs/adr/0091 §5.6).

    ``occurred_on`` is **optional**, and that is the whole reason this record
    exists rather than an `Entry`: a development learned about months later
    frequently has no day anybody could defend. ``occurred_on_precision`` says
    how exactly it is known and ``occurred_on`` is then the **anchor** of that
    period, normalised through the same composer as every other period on this
    product. An unknown date is normalised back to `EXACT`: absence has no
    precision (docs/adr/0079 §2).

    ``title`` is **optional too, since docs/adr/0105 §4**, and an empty one is
    stored as the empty string rather than derived from anything: not from the
    note, not from a filename, not from the stage saved beside it. The chronology
    headline falls back to the word `Märge`, in the presentation layer, on a row
    whose content is the file or the step under it
    (`app.matters.timeline.development_milestone`).

    **What may not be empty is the whole operation**, and that rule is one level
    up: this function writes one record and cannot see the file, the stage or the
    next step that may be arriving with it
    (`app.matters.workspace.add_procedural_development`).

    **Takes no closed-Matter lock of its own.** The person's door is
    `app.matters.workspace.add_procedural_development`, which locks the Matter and
    refuses a closed one before it calls this — the shape `record_external_position`
    already has, and the reason is the same one R2-02 states: a page is not a
    boundary.
    """
    # Imported here rather than at module scope: `app.matters.timeline` reads this
    # module's records, so a top-level import would close the cycle.
    from app.matters.timeline import DEVELOPMENT_HEADLINE

    clean_title = (title or "").strip()[:DEVELOPMENT_TITLE_MAX_LENGTH]
    clean_note = (note or "").strip()
    precision = _normalised_precision(occurred_on, occurred_on_precision)
    development = MatterProceduralDevelopment.objects.create(
        matter=matter,
        title=clean_title,
        occurred_on=occurred_on,
        occurred_on_precision=precision,
        note=clean_note,
        process_phase=_development_phase(process_phase),
        created_by=actor,
    )
    record_change_event(
        event_type=ChangeEventType.PROCEDURAL_DEVELOPMENT_RECORDED,
        matter=matter,
        actor=actor,
        obj=development,
        # The headline the row will read, so a titleless `Märge` is a named line
        # in `Kõik muudatused` rather than an empty one. The same word the
        # chronology falls back to, from the same constant.
        summary=(clean_title or DEVELOPMENT_HEADLINE)[:200],
        payload={
            # The date and its precision together, never the anchor on its own: a
            # payload carrying `2026-10-01` and nothing else says «1 October» to
            # whoever reads it back, which is the invention docs/adr/0079 §2
            # exists to refuse.
            "occurred_on": development.occurred_on.isoformat() if development.occurred_on else None,
            "occurred_on_precision": development.occurred_on_precision,
            # **That the lawyer wrote a note, never the note.** It is this
            # office's judgement of what happened, and an audit payload holding it
            # beside the event's own title is the one place the two could be read
            # back as one statement (docs/adr/0091 §4, §5).
            "has_note": bool(development.note),
            # Which phase the step was placed in, so the audit trail can answer
            # «who filed this under Kooskõlastusring, and when» without reading
            # the record's current value back.
            "process_phase": development.process_phase,
        },
    )
    return development


#: A phase key this product does not know places nothing, and is not an error.
#:
#: A crafted value on a form that never offered it, and a key a later vocabulary
#: retired, are the same thing to every reader: the record is unplaced. Refusing
#: the save would make a *presentation* association able to block a business
#: write, which is a worse answer than storing nothing (`process_phases.py`).
def _development_phase(value: Any) -> str:
    from app.matters.process_phases import PHASE_KEYS

    phase = (value or "").strip()
    return phase if phase in PHASE_KEYS else ""


#: What a stale `Muuda kulgu` save is told. The sibling of
#: `MATTER_EDIT_CONFLICT`, and the same shape of sentence for the same reason:
#: the panel posts every phase at once, so a stale copy of it is stale about
#: all of them.
TIMELINE_STEPS_CONFLICT = "Menetluse kulgu on vahepeal mujal muudetud."


class TimelineStepsConflict(DomainError):
    """The rail's stored steps changed between the panel opening and saving."""


def timeline_steps_revision_token(matter: Matter) -> str:
    """Which version of the stored rail a rendered `Muuda kulgu` panel holds.

    A digest of the rows themselves rather than a timestamp, because the
    ordinary answer here *is the absence of a row*: a phase that is shown and
    undated stores nothing, so a save that restores a default deletes rows, and
    there is no `updated_at` left behind to compare against. `MAX(updated_at)`
    would go backwards on such a save and `COUNT` would collide across
    different states; the state itself does neither.

    Two identical states therefore share a token, and that is correct rather
    than the weakness `entry_revision_token` warns about in `edit_count`: a
    panel filled from a state indistinguishable from the committed one is not
    proposing to undo anything. What it excludes is the case this guard exists
    for — somebody else moved a date or hid a phase, and a panel that never saw
    it posts the whole set back.
    """
    from app.matters.models import MatterTimelineStep

    rows = (
        MatterTimelineStep.objects.filter(matter=matter)
        .order_by("phase_key", "id")
        .values_list(
            "id", "phase_key", "hidden", "occurs_on", "occurs_on_precision", "title", "after_key"
        )
    )
    lines: list[str] = []
    for pk, phase_key, hidden, occurs_on, precision, title, after_key in rows:
        day = occurs_on.isoformat() if occurs_on else ""
        if phase_key:
            lines.append(f"{phase_key}|{int(hidden)}|{day}|{precision}")
        else:
            # An added step. Its own line shape, so a file with none keeps the
            # token it had before added steps existed (docs/adr/0119).
            lines.append(f"samm:{pk}|{title}|{day}|{precision}|{after_key}")
    state = "\n".join(lines)
    return hashlib.sha256(state.encode("utf-8")).hexdigest()


@transaction.atomic
def set_timeline_steps(
    *,
    matter: Matter,
    steps: Any,
    added: Any = (),
    actor: Any = None,
    expected_revision: str | None = None,
) -> int:
    """`Muuda kulgu` — which phases this file's rail shows, and when.

    ``added`` is an iterable of ``(step_id, title, occurs_on, precision,
    after_key, remove)`` — the steps a person added to the rail (docs/adr/0119).
    ``step_id=None`` creates one; an id names an added step of *this* Matter,
    and one that is not there is skipped rather than guessed at; ``remove``
    deletes it, and the audit event keeps its name. A phase row is never
    reached through ``added``, and an added step never through ``steps``: the
    two kinds cannot be confused by a crafted value.

    ``steps`` is an iterable of ``(phase_key, hidden, occurs_on, precision)``,
    one per phase the panel offered. The panel offers the pattern's own phases
    and nothing else, and a key outside the vocabulary is dropped rather than
    refused: a presentation preference may never block a business write, and a
    crafted key places nothing (`app/matters/process_phases.py`).

    **The ordinary answer writes no row.** A phase that is shown and carries no
    date is the default, so its row is deleted rather than stored — the table
    holds what somebody has said and stays empty for every file nobody edits.
    That is also what makes «put it back» work: removing the row restores the
    pattern, rather than storing a second kind of default.

    **Nothing else moves.** Not `Hetkeseis`, not a `Menetluse areng`, not an
    `Oluline tähtaeg`, not the chronology, and no `NextAction`: hiding a phase
    makes no Matter late and a date here is not a deadline anybody is measured
    against (docs/adr/0078 §3).

    Returns the number of rows that actually changed, so a save that moved
    nothing records nothing.
    """
    from app.matters.models import MatterTimelineStep
    from app.matters.process_phases import PHASE_KEYS

    locked_matter = lock_open_matter_for_business_write(matter.pk)
    # Read *after* the Matter row lock, so the version compared against is the
    # one that is committed rather than the one that was on screen — the
    # discipline `guard_matter_revision` and `edit_entry` follow. An absent
    # token is not a conflict, for the reason given there.
    if expected_revision and timeline_steps_revision_token(locked_matter) != expected_revision:
        raise TimelineStepsConflict(TIMELINE_STEPS_CONFLICT)
    locked_rows = list(
        MatterTimelineStep.objects.select_for_update(no_key=True).filter(matter=locked_matter)
    )
    existing = {row.phase_key: row for row in locked_rows if not row.is_added}
    existing_added = {str(row.pk): row for row in locked_rows if row.is_added}
    changed: list[str] = []
    for phase_key, hidden, occurs_on, precision in steps:
        if phase_key not in PHASE_KEYS:
            continue
        clean_precision = _normalised_precision(occurs_on, precision)
        row = existing.get(phase_key)
        # The default — shown, undated — is the absence of a row.
        if not hidden and occurs_on is None:
            if row is not None:
                row.delete()
                changed.append(phase_key)
            continue
        if (
            row is not None
            and row.hidden == hidden
            and row.occurs_on == occurs_on
            and row.occurs_on_precision == clean_precision
        ):
            continue
        MatterTimelineStep.objects.update_or_create(
            matter=locked_matter,
            phase_key=phase_key,
            defaults={
                "hidden": hidden,
                "occurs_on": occurs_on,
                "occurs_on_precision": clean_precision,
                "updated_by": actor,
            },
        )
        changed.append(phase_key)

    step_changes = _apply_added_steps(
        matter=locked_matter, answers=added, existing=existing_added, actor=actor
    )

    if not changed and not step_changes:
        # Nothing moved, so nothing is recorded. An audit row for a save that
        # changed no value would be a history of somebody pressing a button.
        return 0
    payload: dict[str, Any] = {"phases": sorted(changed)}
    if step_changes:
        # What each added step was called when it changed — so a removed one
        # is still named in `Kõik muudatused` after its row is gone.
        payload["steps"] = step_changes
    summary = [*sorted(changed), *(f"{one['change']}: {one['title']}" for one in step_changes)]
    record_change_event(
        event_type=ChangeEventType.TIMELINE_STEPS_CHANGED,
        matter=locked_matter,
        actor=actor,
        obj=locked_matter,
        summary=", ".join(summary)[:200],
        payload=payload,
    )
    return len(changed) + len(step_changes)


#: What a click on the rail dating a phase out of the procedure's order is told —
#: the order rule `Muuda kulgu` keeps on its own boxes (docs/adr/0100 §5).
RAIL_DATE_OUT_OF_ORDER = (
    "Kuupäev ei sobi menetluse järjekorda: see ei saa olla varem kui eelmise etapi "
    "kuupäev ega hiljem kui järgmise oma."
)
#: What a click on a rail item this file does not offer to date is told.
RAIL_STEP_NOT_DATABLE = "Seda menetluse sammu ei saa siin dateerida."


@transaction.atomic
def set_rail_step_date(
    *,
    matter: Matter,
    rail_key: str,
    occurs_on: Any,
    precision: str,
    actor: Any = None,
    expected_revision: str | None = None,
) -> int:
    """A click on one `Menetluse kulg` step — when it is expected, at the precision known.

    The shortcut beside `Muuda kulgu` for its commonest edit: one phase of the
    file's own procedure, or one step a person added, gets a date — a day, or
    a month, quarter, half-year or year when that is all anybody knows — or
    loses the one it had (``occurs_on=None``).

    **Nothing but `set_timeline_steps`**, handed that one row: the same table,
    the same «shown, undated is no row» rule, the same `TIMELINE_STEPS_CHANGED`
    event and the same revision check against the panel. Whether the phase is
    shown is kept as it is; an added step keeps its name and its place.

    **The procedure's order is kept here too**: a phase date earlier than an
    earlier phase's or later than a later phase's is refused, the rule
    `TimelineStepsForm.clean` keeps on the panel's boxes, compared on the
    periods by overlap (`phase_period_fits`): `Riigikogus 1.3.2027` and then
    `Jõustumine 2027` is in order.

    ``rail_key`` is a phase of this file's pattern or ``samm:<id>`` for one of
    its added steps; anything else is refused rather than guessed at.
    """
    from app.matters.legal_process import phase_context
    from app.matters.models import MatterTimelineStep
    from app.matters.process_phases import phase_period_fits
    from app.workflow.lateness import period_end_for

    locked = lock_open_matter_for_business_write(matter.pk)
    if expected_revision and timeline_steps_revision_token(locked) != expected_revision:
        raise TimelineStepsConflict(TIMELINE_STEPS_CONFLICT)
    rows = list(MatterTimelineStep.objects.select_for_update(no_key=True).filter(matter=locked))
    prefix = MatterTimelineStep.ADDED_KEY_PREFIX
    if rail_key.startswith(prefix):
        step = next((row for row in rows if row.is_added and row.rail_key == rail_key), None)
        if step is None:
            raise DomainError(RAIL_STEP_NOT_DATABLE)
        return set_timeline_steps(
            matter=locked,
            steps=(),
            added=[(step.pk, step.title, occurs_on, precision, step.after_key, False)],
            actor=actor,
        )
    pattern = phase_context(matter=locked).pattern
    if pattern is None or pattern.index_of_phase(rail_key) is None:
        raise DomainError(RAIL_STEP_NOT_DATABLE)
    phases = {row.phase_key: row for row in rows if not row.is_added}
    if occurs_on is not None:
        dated = {
            key: (row.occurs_on, period_end_for(row.occurs_on, row.occurs_on_precision))
            for key, row in phases.items()
            if key != rail_key and row.occurs_on is not None
        }
        period = (occurs_on, period_end_for(occurs_on, precision))
        if not phase_period_fits(pattern, rail_key, period, dated):
            raise DomainError(RAIL_DATE_OUT_OF_ORDER)
    current = phases.get(rail_key)
    hidden = current.hidden if current is not None else False
    return set_timeline_steps(
        matter=locked, steps=[(rail_key, hidden, occurs_on, precision)], actor=actor
    )


@transaction.atomic
def record_confirmed_phase_date(
    *,
    matter: Matter,
    pattern: Any,
    phase_key: str,
    day: Any,
    actor: Any = None,
) -> bool:
    """`Märgi ka menetluse kulgu` — the day a confirmed stage move began its phase.

    The second writer of a phase row's date, beside `Muuda kulgu`, and only ever
    on a person's word: `add_procedural_development` calls it when the `+ Märge`
    that moved the file's `Hetkeseis` carried the ticked box, inside that save's
    Matter lock and `composer_operation`. Nothing calls it from a bare stage
    edit, from `Uus teema`, from a page load or from the stage history — the
    rail is still dated by the roadmap and never by history; this is the
    roadmap, stated once instead of twice (JUR-CASE-10, docs/adr/0128 §1).

    **Writes nothing, and says so by returning `False`, unless all of it
    holds**, re-read here under the row lock because a form is not a boundary:

    * a day that has come — a day ahead is a plan, and a phase is not reached by
      somebody choosing a future date;
    * the phase carries **no date yet**: an explicit date is never overwritten,
      whoever set it and whenever (docs/adr/0100 §5);
    * the day keeps the roadmap in the procedure's order against the dates the
      other phases carry — the rule `Muuda kulgu` refuses on its own boxes.

    Inert rather than refusing, as a stale `Märgi järgmiseks tegevuseks` is
    (docs/adr/0124 §3): the `Märge` and the stage move are what the person
    saved, and a phase somebody dated in another tab meanwhile is not a reason
    to throw either away.

    The row is a phase row like any other — the same table, the same
    `TIMELINE_STEPS_CHANGED` event, corrected and cleared in `Muuda kulgu`. It is
    not a `Teema käik` row (`app/matters/timeline.py`), and correcting the
    `Märge` or the stage later never moves it (docs/adr/0124 §4's rule).
    """
    from app.matters.models import MatterTimelineStep
    from app.matters.process_phases import phase_period_fits
    from app.workflow.lateness import period_end_for

    if pattern is None or not phase_key or day is None or day > timezone.localdate():
        return False
    rows = {
        row.phase_key: row
        for row in MatterTimelineStep.objects.select_for_update(no_key=True).filter(matter=matter)
        if not row.is_added
    }
    existing = rows.get(phase_key)
    if existing is not None and existing.occurs_on is not None:
        return False
    dated = {
        key: (row.occurs_on, period_end_for(row.occurs_on, row.occurs_on_precision))
        for key, row in rows.items()
        if row.occurs_on is not None
    }
    if not phase_period_fits(pattern, phase_key, (day, day), dated):
        return False
    MatterTimelineStep.objects.update_or_create(
        matter=matter,
        phase_key=phase_key,
        # `hidden` is not named: a new row is shown, and an existing one keeps
        # what a person chose — a phase the file now stands on is drawn either
        # way (docs/adr/0119 §3).
        defaults={
            "occurs_on": day,
            "occurs_on_precision": DatePrecision.EXACT.value,
            "updated_by": actor,
        },
    )
    record_change_event(
        event_type=ChangeEventType.TIMELINE_STEPS_CHANGED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary=phase_key,
        # `phases` as `Muuda kulgu` writes it, and which save wrote it: the
        # `Märge` sharing this event's `operation_id` is the act it came from.
        payload={"phases": [phase_key], "occurs_on": day.isoformat(), "via": "hetkeseis"},
    )
    return True


#: The words an added step's audit line uses for what happened to it.
ADDED_STEP_ADDED = "lisatud"
ADDED_STEP_CHANGED = "muudetud"
ADDED_STEP_REMOVED = "eemaldatud"


def _apply_added_steps(
    *, matter: Matter, answers: Any, existing: dict[str, Any], actor: Any
) -> list[dict[str, str]]:
    """Create, correct and delete the steps a person added to the rail.

    Runs inside `set_timeline_steps`, under the Matter's row lock and after its
    revision check, so the whole panel is one save. Returns one line per step
    that actually changed, for the audit payload.

    **Deleted, not hidden.** An added step is not the pattern's, so there is no
    default for it to fall back to: taking it off is taking it out. The row goes;
    the audit event keeps what it was called (docs/adr/0119 §5).

    **Nothing else moves** — the same promise the phase rows make. An added step
    is not a `Menetluse areng`, not a deadline and not work.
    """
    from app.matters.models import TIMELINE_STEP_TITLE_MAX_LENGTH, MatterTimelineStep

    changes: list[dict[str, str]] = []
    for step_id, title, occurs_on, precision, after_key, remove in answers:
        row = existing.get(str(step_id)) if step_id is not None else None
        if step_id is not None and row is None:
            # Not an added step of this Matter — gone meanwhile, or crafted.
            continue
        if remove:
            if row is not None:
                changes.append(
                    {"change": ADDED_STEP_REMOVED, "title": row.title, "step": str(row.pk)}
                )
                row.delete()
            continue
        clean_title = (title or "").strip()
        if not clean_title:
            raise DomainError("Sammul peab olema nimetus.")
        if len(clean_title) > TIMELINE_STEP_TITLE_MAX_LENGTH:
            raise DomainError(
                f"Sammu nimetus võib olla kuni {TIMELINE_STEP_TITLE_MAX_LENGTH} märki."
            )
        clean_precision = _normalised_precision(occurs_on, precision)
        anchor = (after_key or "")[:80]
        if row is None:
            created = MatterTimelineStep.objects.create(
                matter=matter,
                phase_key="",
                title=clean_title,
                occurs_on=occurs_on,
                occurs_on_precision=clean_precision,
                after_key=anchor,
                updated_by=actor,
            )
            changes.append(
                {"change": ADDED_STEP_ADDED, "title": clean_title, "step": str(created.pk)}
            )
            continue
        if (
            row.title == clean_title
            and row.occurs_on == occurs_on
            and row.occurs_on_precision == clean_precision
            and row.after_key == anchor
        ):
            continue
        row.title = clean_title
        row.occurs_on = occurs_on
        row.occurs_on_precision = clean_precision
        row.after_key = anchor
        row.updated_by = actor
        row.save(
            update_fields=[
                "title",
                "occurs_on",
                "occurs_on_precision",
                "after_key",
                "updated_by",
                "updated_at",
            ]
        )
        changes.append({"change": ADDED_STEP_CHANGED, "title": clean_title, "step": str(row.pk)})
    return changes


def record_procedural_development_document(
    *, development: MatterProceduralDevelopment, document: Any, actor: Any = None
) -> None:
    """Record that one captured file is the evidence for this development.

    `DOCUMENT_CREATED` and `EVIDENCE_VERSION_ADDED` already say that bytes arrived
    on the Matter; neither of them says that they are the ministry's revised draft
    rather than something else that turned up the same afternoon, which is the
    fact the `DocumentLink` row carries and the reason this event exists.
    """
    record_change_event(
        event_type=ChangeEventType.PROCEDURAL_DEVELOPMENT_DOCUMENT_LINKED,
        matter=development.matter,
        actor=actor,
        obj=development,
        summary=document.title[:200],
        payload={"document": str(document.pk)},
    )


@transaction.atomic
def correct_procedural_development(
    *,
    development: MatterProceduralDevelopment,
    title: Any,
    occurred_on: Any,
    occurred_on_precision: Any,
    note: Any,
    process_phase: Any = None,
    actor: Any = None,
    expected_revision: str | None = None,
) -> MatterProceduralDevelopment:
    """`Muuda` on a recorded `Menetluse areng`, by a person, on an open Matter.

    **Correcting and removing are two different acts, and this is the first.**
    Until OWNER-04 there was no delete at all, on the reasoning that what the
    file recorded and who recorded it is part of the file. That is right about a
    record of something that *happened* and wrong about a row filed on the wrong
    Teema, which is not history: correcting it leaves a sentence nobody wrote,
    dated a day nobody chose, attributed to whoever was fixing it. Removal is
    `remove_matter_record`, it is a column rather than a `DELETE`, and it leaves
    the whole trail in `Kõik muudatused` (docs/adr/0102).

    **Refused on a closed Matter**, like a `Kaasamine` correction and unlike an
    entry's: every field on this record is substantive — what happened, when, and
    what this office made of it — and correcting any of them is normal interactive
    business work, which a finished file refuses. Reopening is the way out, and it
    leaves somebody's name on both decisions (docs/adr/0076 §2, docs/adr/0084 §8).

    **Optimistic concurrency, and a stale save writes nothing at all.** The row is
    locked, the token is compared against the *locked* row — so the version
    compared against is the committed one — and the comparison happens before any
    value is decided, so a refusal cannot have half-applied the record.

    The files a development already carries are not re-posted here and cannot be
    detached by a correction: adding evidence is a different act with a different
    audit trail (`ExternalPositionEditForm`, docs/adr/0084 §8).
    """
    locked_matter = lock_open_matter_for_business_write(development.matter_id)
    try:
        current = MatterProceduralDevelopment.objects.select_for_update(no_key=True).get(
            pk=development.pk, matter=locked_matter
        )
    except MatterProceduralDevelopment.DoesNotExist:
        raise DomainError("Seda menetluse arengut ei ole sellel teemal.") from None

    if expected_revision is not None and development_revision(current) != expected_revision:
        raise ProceduralDevelopmentConflict(current)

    # **A title may be cleared, since docs/adr/0105 §4.** A record must be
    # correctable into every shape it could have been created in, and `+ Märge`
    # creates titleless ones — a sentence somebody typed and then decided was
    # restating the file under it has to have a way out.
    clean_title = (title or "").strip()[:DEVELOPMENT_TITLE_MAX_LENGTH]
    precision = _normalised_precision(occurred_on, occurred_on_precision)

    proposed: dict[str, Any] = {
        "title": clean_title,
        "occurred_on": occurred_on,
        "occurred_on_precision": precision,
        "note": (note or "").strip(),
    }
    # **`None` means «this caller is not answering», and is not «clear it».**
    #
    # The phase select is removed from the form entirely on a Matter whose
    # `Õigusakt` chooses no procedure, so a correction of the *title* on such a
    # record posts no `process_phase` at all — and a missing key read as an empty
    # string would silently unplace a step somebody had placed. Only a caller that
    # was actually offered the control may change it.
    if process_phase is not None:
        proposed["process_phase"] = _development_phase(process_phase)
    changed = [field for field, value in proposed.items() if getattr(current, field) != value]
    if not changed:
        # Nothing moved, so nothing is recorded. An audit row for a save that
        # changed no value would be a history of somebody pressing a button.
        return current
    # **A correction may not take the last words off a file-less row** (ENG-060).
    # `+ Märge` refuses to create a row saying nothing, and a correction that
    # could produce one would be the same row by a second door. Only when this
    # save removes words: a row whose content was always somewhere else — a
    # `Märge` that was only a stage change — stays correctable in its date, since
    # correcting it takes nothing off it. What the original save moved is not
    # counted as this row's content (`development_row_says_something`).
    if {"title", "note"} & set(changed) and not development_row_says_something(
        title=proposed["title"],
        note=proposed["note"],
        has_files=current.document_links.exists(),
    ):
        raise DomainError(DEVELOPMENT_CORRECTION_LEAVES_NOTHING)

    payload: dict[str, Any] = {"fields": sorted(changed)}
    if "occurred_on" in changed:
        payload["occurred_on_from"] = (
            current.occurred_on.isoformat() if current.occurred_on else None
        )
        payload["occurred_on_to"] = occurred_on.isoformat() if occurred_on else None
    if "occurred_on_precision" in changed:
        # Recorded whenever it moves, including when the anchor did not:
        # *oktoober 2026* corrected to *IV kvartal 2026* keeps `2026-10-01` and
        # changes what that number means, so a payload carrying only the date
        # would say nothing had happened.
        payload["occurred_on_precision_from"] = current.occurred_on_precision
        payload["occurred_on_precision_to"] = precision
    if "process_phase" in changed:
        # Both sides, because «moved out of Kooskõlastusring» and «placed, having
        # been unplaced» are different corrections and the audit trail is where
        # the difference is answerable.
        payload["process_phase_from"] = current.process_phase
        payload["process_phase_to"] = proposed["process_phase"]

    for field, value in proposed.items():
        setattr(current, field, value)
        setattr(development, field, value)
    current.save(update_fields=[*changed, "updated_at"])

    record_change_event(
        event_type=ChangeEventType.PROCEDURAL_DEVELOPMENT_CORRECTED,
        matter=locked_matter,
        actor=actor,
        obj=current,
        summary=current.title[:200],
        payload=payload,
    )
    return current
