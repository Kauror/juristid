"""A `Kaasamine`: recording a consultation round, correcting it, and opening and
finishing the wait for its feedback, including when the Teema closes.

The rules for all services are at the top of `app/matters/service_support.py`.
"""

from __future__ import annotations

from typing import Any

from django.db import transaction
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.services import record_change_event
from app.core.errors import DomainError
from app.matters.enums import (
    EngagementKind,
)
from app.matters.locks import (
    lock_open_matter_for_business_write,
)
from app.matters.models import (
    Matter,
    MatterEngagement,
)
from app.matters.service_support import (
    _UNSET,
    _normalised_precision,
    normalize_engagement_url,
)
from app.workflow.dates import period_bounds
from app.workflow.enums import DatePrecision


def _engagement_kind(value: str) -> str:
    if value not in EngagementKind.values:
        raise DomainError(f"Tundmatu kaasamise liik {value!r}.")
    return value


#: What a reply-by date typed before the round it belongs to is told.
#:
#: One string, beside the one rule, because every writer of the two dates says
#: it: the `+ Kaasamine` correction form, `Ootan tagasisidet`, and the services
#: under both (ENG-043).
DEADLINE_BEFORE_ENGAGEMENT = "Tagasiside tähtaeg ei saa olla enne kaasamise kuupäeva."


def feedback_deadline_precedes_engagement(
    occurred_on: Any, occurred_on_precision: Any, feedback_deadline: Any
) -> bool:
    """Does `Tagasisidet ootame kuni` fall before the round could have begun?

    **The one relationship between the two engagement dates, and no other rule.**
    A reply-by day *before* the day the round started is not a late
    consultation, it is a slip of the keyboard — nothing was ever asked to be
    answered before it was asked. Same day is fine («vastake tänaseks»), later is
    the normal case, and either date on its own relates to nothing: a deadline
    with no engagement date is a person who remembers what they asked for and not
    when, and a deadline already in the past is a consultation recorded late
    (docs/adr/0078 §3).

    **Period semantics, not the stored number** (docs/adr/0079 §2). Since
    docs/adr/0082 the engagement date may be a month, a quarter, a half-year or a
    year, and such a date *covers* every day of its period; the reply-by day
    stays an exact day (docs/adr/0079 §11). So «cannot precede» means the
    deadline falls before the **first day of the whole period** — «kaasamine
    oktoobris, vastused 20. septembriks» is refused, «kaasamine oktoobris,
    vastused 15. oktoobriks» is the commonest thing a round run over a month
    says and is accepted. Comparing against the period's end would refuse that;
    comparing against the raw value would too, for a caller that stored 20
    October at `MONTH`. The period is read through `period_bounds`, so a row
    whose anchor was never normalised is still read as the period it names.
    `EXACT` and `INFERRED` are days, and their period is the day itself.
    """
    if occurred_on is None or feedback_deadline is None:
        return False
    start, _end = period_bounds(occurred_on, occurred_on_precision or DatePrecision.EXACT)
    return bool(feedback_deadline < start)


def _refuse_deadline_before_engagement(
    occurred_on: Any, occurred_on_precision: Any, feedback_deadline: Any
) -> None:
    if feedback_deadline_precedes_engagement(occurred_on, occurred_on_precision, feedback_deadline):
        raise DomainError(DEADLINE_BEFORE_ENGAGEMENT)


#: **A `Kaasamine` may be dated in the past, today or the future**
#: (docs/adr/0121 §3). ENG-004 refused a round dated after today because Teema
#: käik then hid it until its day came; a round being planned is a real thing to
#: record, so the refusal is gone and the chronology shows such a round marked
#: `Eesolev` instead (`app.matters.timeline.projected_milestones`). What a date
#: *means* is decided where it is read — a round ahead of us is not activity yet
#: (`app.matters.activity`), and only the reply-by rule relates the two dates.


def _engagement_response_count(value: Any) -> int | None:
    """`Vastuseid`, or nothing at all.

    ``None`` passes through: not answering is the ordinary case and it is a
    different fact from answering zero. Anything else has to be a whole
    non-negative number, because the column is one and a refusal here is far
    better than an `IntegrityError` from inside a composer transaction that has
    already written a note and a next step (docs/adr/0074 §5).
    """
    if value is None:
        return None
    try:
        count = int(value)
    except (TypeError, ValueError):
        raise DomainError("Vastuste arv peab olema täisarv.") from None
    if count < 0:
        raise DomainError("Vastuste arv ei saa olla negatiivne.")
    return count


@transaction.atomic
def record_engagement(
    *,
    matter: Matter,
    kind: str,
    title: str,
    url: str = "",
    smaily_url: str = "",
    alchemer_url: str = "",
    note: str = "",
    occurred_on: Any = None,
    occurred_on_precision: str = DatePrecision.EXACT.value,
    feedback_deadline: Any = None,
    feedback_received: str = "",
    response_count: Any = None,
    actor: Any = None,
) -> MatterEngagement:
    """`Kaasamine`, recorded by a person on a Matter that is open. The UI's door.

    A thin use case over :func:`add_engagement`, and it exists for one reason:
    the leaf below has a second, legitimate writer that must *not* be held to
    this rule. `app.legacy_import.register_outreach` files consultations onto
    imported Matters, and most of those are closed — the register is full of
    finished work, and refusing to record what was already done to it would
    break the import rather than protect anything.

    So the closed-Matter rule is stated where a *person* writes, not where the
    row is created (R2-02). The Teema overview's `Kaasamine` form posts here;
    the workspace's `+ Kaasamine` takes the same lock itself in
    `app/matters/workspace.py`; the importer keeps the leaf.

    ``feedback_deadline`` is passed straight through, like every other field.
    It was the one column this door could not carry: `add_engagement` has taken
    it since docs/adr/0078 §3 and this function did not, so a save arriving
    here wrote `NULL` however carefully the form had been filled in. A door
    that silently drops a field is worse than one that does not offer it.
    """
    locked = lock_open_matter_for_business_write(matter.pk)
    return add_engagement(
        matter=locked,
        kind=kind,
        title=title,
        url=url,
        smaily_url=smaily_url,
        alchemer_url=alchemer_url,
        note=note,
        occurred_on=occurred_on,
        occurred_on_precision=occurred_on_precision,
        feedback_deadline=feedback_deadline,
        feedback_received=feedback_received,
        response_count=response_count,
        actor=actor,
    )


@transaction.atomic
def add_engagement(
    *,
    matter: Matter,
    kind: str,
    title: str,
    url: str = "",
    smaily_url: str = "",
    alchemer_url: str = "",
    note: str = "",
    occurred_on: Any = None,
    occurred_on_precision: str = DatePrecision.EXACT.value,
    feedback_deadline: Any = None,
    feedback_received: str = "",
    response_count: Any = None,
    lifecycle_tracked: bool = True,
    from_historical_register: bool = False,
    actor: Any = None,
) -> MatterEngagement:
    """Record one act of asking members or stakeholders for input.

    Writes no `Entry`. One action must not become two records — a structured
    engagement and a narrative note saying the same thing — because the day they
    disagree there is no way to tell which was meant (brief 45).

    ``title`` is what the approved Teema target asks as `Keda kaasati`, and what
    the older five-field form asked as `Pealkiri`. One column, one meaning — the
    line that identifies this engagement to a reader — and the question printed
    above it is the surface's to choose (docs/adr/0074 §4).

    ``smaily_url`` and ``alchemer_url`` are pointers and nothing more. They go
    through the same scheme allow-list as ``url``, nothing here contacts either
    provider, and a link on its own has never been enough to make an
    engagement: ``title`` is still required, so a row cannot come into
    existence as two addresses and no statement of who was engaged
    (docs/adr/0027, amended 2026-09-12).

    ``feedback_deadline`` is `Tagasisidet ootame kuni` — the day the people who
    were asked were told to answer by. Optional, stored exactly as given, and
    never derived: a caller that does not name it writes ``NULL`` rather than
    borrowing ``occurred_on`` or today. **It stays an exact day**: docs/adr/0082
    widened `Kaasamise kuupäev` and deliberately left this one on
    docs/adr/0079 §11's list, because a reply-by date is a day somebody named to
    other people.

    **The round is OPEN whether or not it names one** (docs/adr/0132). It is
    work until somebody finishes it (:func:`complete_engagement_feedback`), and
    the deadline only says when that work falls due: blank, today, tomorrow and
    a month out are all ordinary, and nothing here supplies one. What an open
    round does *not* do is create anything: no `NextAction`, no
    `MatterImportantDate`, no `Matter.response_deadline`, no deadline row and no
    count. The open round is a *reading* of this record by
    `app/matters/work_items.py`, which is why closing it is one column on this
    table rather than a state machine somewhere else (docs/adr/0086 §3).

    ``lifecycle_tracked`` is `False` for two importers only: the register
    outreach importer, which files past consultations as history and must not
    turn a decade of them into open work (`MatterEngagement.lifecycle_tracked`),
    and the evidence pilot, for a round its package reconstructs from an earlier
    year (docs/adr/0173 §3).
    A deadline given alongside it still starts the lifecycle, because a reply-by
    date on a round nobody is waiting for is not a statement anybody can make.

    ``from_historical_register`` is `True` for that same caller and no other: it
    is what lets an address carrying a user name or a password through, because
    the register recorded it and nobody here can re-issue it. Every person's
    door refuses one (`normalize_engagement_url`, owner decision D10).

    ``feedback_received`` is `Saadud tagasiside / arvamused`, and it is
    independent of the deadline: a round recorded after the fact may arrive
    with the answers already written down and no wait ever opened. Nothing is
    completed here — a row created carrying feedback and a deadline is a wait
    that is open and already has something in it, because writing down what
    came back and deciding the round is over are two acts and only the second
    one is a decision (docs/adr/0086 §6).

    ``occurred_on_precision`` says how exactly ``occurred_on`` is known, and
    ``occurred_on`` is then the **anchor** of that period — the normalisation
    every surface goes through is `app.workflow.dates.bounds_for`, so a quarter
    stated in `+ Kaasamine` is the same stored value as a quarter stated
    anywhere else. `EXACT` by default, which is what a caller that knows
    nothing about precision means and what every historical row holds.

    **An unknown date is normalised back to `EXACT`.** A `NULL` date with a
    stored `MONTH` beside it would be a period with nothing to qualify — a row
    that renders as neither a date nor «kuupäev teadmata» but as whichever of
    the two the reading surface guessed. Absence has no precision.

    **A reply-by date before the round began is refused here**, not only on the
    form that happened to render it (:func:`feedback_deadline_precedes_engagement`,
    ENG-043). A form is what one browser was shown; this is what every writer
    goes through.
    """
    clean_title = title.strip()
    if not clean_title:
        raise DomainError("Kaasamisel peab olema pealkiri.")
    precision = _normalised_precision(occurred_on, occurred_on_precision)
    _refuse_deadline_before_engagement(occurred_on, precision, feedback_deadline)

    engagement = MatterEngagement.objects.create(
        matter=matter,
        kind=_engagement_kind(kind),
        title=clean_title[:500],
        url=normalize_engagement_url(url, historical=from_historical_register),
        smaily_url=normalize_engagement_url(smaily_url, historical=from_historical_register),
        alchemer_url=normalize_engagement_url(alchemer_url, historical=from_historical_register),
        note=note.strip(),
        occurred_on=occurred_on,
        occurred_on_precision=precision,
        feedback_deadline=feedback_deadline,
        feedback_received=(feedback_received or "").strip(),
        response_count=_engagement_response_count(response_count),
        lifecycle_tracked=bool(lifecycle_tracked) or feedback_deadline is not None,
        created_by=actor,
    )
    record_change_event(
        event_type=ChangeEventType.ENGAGEMENT_ADDED,
        matter=matter,
        actor=actor,
        obj=engagement,
        summary=engagement.title[:200],
        payload={
            "kind": engagement.kind,
            # Whether this save opened a round, so the history can tell a
            # round somebody started from a consultation filed as history.
            "lifecycle_tracked": engagement.lifecycle_tracked,
            "occurred_on": engagement.occurred_on.isoformat() if engagement.occurred_on else None,
            # The precision beside the value, never on its own. The stored date
            # is a period's first day, so an audit row carrying `2026-10-01`
            # with nothing else says «1 October» to whoever reads it back,
            # which is the invention docs/adr/0079 §2 exists to refuse.
            "occurred_on_precision": engagement.occurred_on_precision,
            # The date itself, like `occurred_on` beside it: it is a small
            # value, it is the thing a correction would change, and an audit
            # row saying only «a deadline was set» cannot answer «to when».
            "feedback_deadline": (
                engagement.feedback_deadline.isoformat() if engagement.feedback_deadline else None
            ),
            # Whether anything came back in writing, not what it said. The
            # words are on the record where they can be corrected; an audit
            # table holding a second copy of them would be a worse copy nobody
            # maintains (Agent-F brief 26).
            "has_feedback_received": bool(engagement.feedback_received),
            "has_url": bool(engagement.url),
            # Whether the round carries a `Märkus`, not what it says, for
            # `has_feedback_received`'s reason (docs/adr/0127 §2).
            "has_note": bool(engagement.note),
            "has_smaily_url": bool(engagement.smaily_url),
            "has_alchemer_url": bool(engagement.alchemer_url),
            # Whether it was counted, not what the count was. The number is on
            # the record where a reader can correct it; the audit row says a
            # question was answered (brief 26).
            "has_response_count": engagement.response_count is not None,
        },
    )
    return engagement


#: What a stale correction is told, in one place because a view, a template and
#: a test all have to agree about it. The sibling of `ENTRY_EDIT_CONFLICT`, and
#: deliberately the same shape of sentence.
ENGAGEMENT_EDIT_CONFLICT = "Kaasamist on vahepeal mujal muudetud."


class EngagementEditConflict(DomainError):
    """The engagement changed elsewhere between rendering a form and saving it.

    Carries the row as it now stands, because a conflict a person cannot see
    the other side of is a conflict they cannot resolve — the same reasoning,
    and deliberately the same shape, as :class:`EntryEditConflict`.
    """

    def __init__(self, current: MatterEngagement) -> None:
        super().__init__(ENGAGEMENT_EDIT_CONFLICT)
        self.current = current


def engagement_revision_token(engagement: MatterEngagement) -> str:
    """Which version of an engagement a rendered correction form was filled from.

    ``updated_at``, for the reasons `entry_revision_token` gives: `auto_now`
    sets it on every write, PostgreSQL stores it to the microsecond so two
    saves cannot share one, and having it costs no migration — which matters
    here, because this round adds no schema at all.
    """
    return engagement.updated_at.isoformat()


@transaction.atomic
def update_engagement(
    *,
    engagement: MatterEngagement,
    kind: str = _UNSET,
    title: str = _UNSET,
    url: Any = _UNSET,
    smaily_url: Any = _UNSET,
    alchemer_url: Any = _UNSET,
    note: Any = _UNSET,
    occurred_on: Any = _UNSET,
    occurred_on_precision: Any = _UNSET,
    feedback_deadline: Any = _UNSET,
    feedback_received: Any = _UNSET,
    response_count: Any = _UNSET,
    actor: Any = None,
    expected_revision: str | None = None,
    from_historical_register: bool = False,
) -> MatterEngagement:
    """Correct an engagement, and say nothing when nothing changed.

    The payload names the fields that moved and carries values only for the
    small ones. A note can run to paragraphs, and copying every version of it
    into the audit table would turn the history into a second, worse copy of
    the notes themselves (brief 26).

    **`_UNSET` is what protects `feedback_deadline` and `response_count`.**
    Every caller that existed before a column did — the register enrichment, the
    opinion mapping refresh, the importer — names the fields it is correcting
    and no others, so a correction to a title or a date cannot quietly clear a
    reply-by date or a response count somebody typed. An explicit ``None`` still
    clears it, which is how a wrong value is removed rather than only
    overwritten, and it is how `Muuda` answers an emptied box.

    ``response_count`` therefore has three readings and they are three different
    things: not named at all leaves what is stored, ``None`` says nobody counted,
    and ``0`` says nobody answered. The last two are distinct facts about a
    consultation and no layer here collapses them (docs/adr/0086 §2, QA-03).

    **The row is locked and re-read before anything is decided**, and the
    comparison that produces `changed` is made against *that* row rather than
    against the instance the caller arrived with. Two people correcting one
    consultation would otherwise each diff against their own stale copy, and
    the second writer would file an audit row naming fields that had already
    moved — or none, and silently discard their own correction as a no-op.
    `no_key=True` for the reason `app/matters/locks.py` gives: `SearchDocument`
    carries an `engagement` foreign key and its targeted refresh runs from
    `post_save` inside this transaction.

    **Optimistic concurrency**, exactly as `edit_entry` has it. A caller that
    knows which version its form was filled from says so in
    ``expected_revision``, and a save whose token is not the stored one raises
    :class:`EngagementEditConflict` and **writes nothing**. ``None`` means «no
    opinion» and is what every non-interactive caller passes — the importer,
    the register enrichment, a data fix, a test — none of which is holding an
    earlier version of anything. The token is compared *before* the no-op
    check: a stale form carrying the values somebody else already saved has
    still been overtaken, and answering it with a silent success would teach
    the person that their copy was current when it was not.

    ``engagement`` is kept consistent with what was written, so a caller that
    goes on reading the instance it passed — `app.legacy_import.register_outreach`
    compares its own fields before and after — sees the stored values.

    **A link carrying a user name or a password is refused unless it is the one
    the row already holds** (owner decision D10, 2026-10-17). The comparison is
    against the *locked* row, so a correction of the title of a historical round
    whose link nobody touched still saves, and a newly typed credential does not.
    ``from_historical_register`` is the importer's, as on :func:`add_engagement`.
    """
    locked = MatterEngagement.objects.select_for_update(no_key=True).get(pk=engagement.pk)
    if expected_revision is not None and engagement_revision_token(locked) != expected_revision:
        # Read *after* the lock, so the version compared against is the one that
        # is committed rather than the one that was on screen.
        raise EngagementEditConflict(locked)

    proposed: dict[str, Any] = {}
    if kind is not _UNSET:
        proposed["kind"] = _engagement_kind(kind)
    if title is not _UNSET:
        clean_title = title.strip()
        if not clean_title:
            raise DomainError("Kaasamisel peab olema pealkiri.")
        proposed["title"] = clean_title[:500]
    historical = from_historical_register
    if url is not _UNSET:
        proposed["url"] = normalize_engagement_url(url, stored=locked.url, historical=historical)
    # `_UNSET`, not `""`. A caller that does not mention a provider link leaves
    # it exactly as it was: the importer names only `url`, so a mapping refresh
    # cannot silently erase a Smaily address somebody typed on the Teema page.
    if smaily_url is not _UNSET:
        proposed["smaily_url"] = normalize_engagement_url(
            smaily_url, stored=locked.smaily_url, historical=historical
        )
    if alchemer_url is not _UNSET:
        proposed["alchemer_url"] = normalize_engagement_url(
            alchemer_url, stored=locked.alchemer_url, historical=historical
        )
    if note is not _UNSET:
        proposed["note"] = (note or "").strip()
    if feedback_received is not _UNSET:
        proposed["feedback_received"] = (feedback_received or "").strip()
    # The same validator `add_engagement` writes through, so a count cannot be
    # corrected into a shape it could not have been created in — and so «7.2»,
    # «-1» and «kolm» are one sentence rather than three different errors
    # depending on which door they arrived at (`_engagement_response_count`).
    if response_count is not _UNSET:
        proposed["response_count"] = _engagement_response_count(response_count)
    if occurred_on is not _UNSET:
        proposed["occurred_on"] = occurred_on
    if feedback_deadline is not _UNSET:
        proposed["feedback_deadline"] = feedback_deadline
    if occurred_on_precision is not _UNSET:
        proposed["occurred_on_precision"] = occurred_on_precision

    # The two columns are one fact and are normalised together, against the
    # date this save *results in* rather than the one it named. Clearing
    # `Kaasamise kuupäev` on a record stored as *oktoober 2026* would otherwise
    # leave `MONTH` behind on a row with no anchor — a period the record can no
    # longer render (`_engagement_precision`). A correction naming neither
    # column touches neither: the normalised value then equals what is stored
    # and drops out of `changed`.
    if "occurred_on" in proposed or "occurred_on_precision" in proposed:
        proposed["occurred_on_precision"] = _normalised_precision(
            proposed.get("occurred_on", locked.occurred_on),
            proposed.get("occurred_on_precision", locked.occurred_on_precision),
        )

    # **The deadline is a due date on the round, not its lifecycle**
    # (docs/adr/0132). Adding, moving or clearing it on an open round leaves the
    # round open, on a completed one leaves it completed, and never opens a
    # second round — so nothing here touches the closure columns.
    #
    # The one thing a deadline does to the lifecycle is start it on a round that
    # had none: a historical row the register importer filed is neither open nor
    # completed, and a reply-by date on it is a wait somebody has now decided
    # on (`matters_engagement_deadline_needs_lifecycle`). Clearing that date
    # again does not end the round it started — ending is `Lõpeta kaasamine`.
    if proposed.get("feedback_deadline", locked.feedback_deadline) is not None:
        if not locked.lifecycle_tracked:
            proposed["lifecycle_tracked"] = True

    changed = [field for field, value in proposed.items() if getattr(locked, field) != value]
    if not changed:
        return locked

    # **The two dates are checked against what this save results in**, so a
    # correction moving the round past a deadline somebody set months ago is
    # refused as surely as one typing the deadline wrong (ENG-043). Only when
    # the save moves one of them: a row that already holds the impossible pair
    # — written before the rule reached this service — is a finding for
    # `check_domain_invariants`, and refusing a correction of its title would
    # freeze it without making it any less wrong.
    if {"occurred_on", "occurred_on_precision", "feedback_deadline"} & set(changed):
        _refuse_deadline_before_engagement(
            proposed.get("occurred_on", locked.occurred_on),
            proposed.get("occurred_on_precision", locked.occurred_on_precision),
            proposed.get("feedback_deadline", locked.feedback_deadline),
        )

    payload: dict[str, Any] = {"fields": sorted(changed)}
    if "kind" in changed:
        payload["kind_from"] = locked.kind
        payload["kind_to"] = proposed["kind"]
    if "occurred_on" in changed:
        payload["occurred_on_from"] = locked.occurred_on.isoformat() if locked.occurred_on else None
        payload["occurred_on_to"] = (
            proposed["occurred_on"].isoformat() if proposed["occurred_on"] else None
        )
    if "occurred_on_precision" in changed:
        # Recorded whenever it moves, including when the date itself did not:
        # *oktoober 2026* corrected to *IV kvartal 2026* keeps `2026-10-01` and
        # changes what that number means, so an audit row carrying only the
        # anchor would say nothing had happened.
        payload["occurred_on_precision_from"] = locked.occurred_on_precision
        payload["occurred_on_precision_to"] = proposed["occurred_on_precision"]
    if "feedback_received" in changed:
        # Whether the field is now filled, never its contents. Feedback runs to
        # paragraphs and lives on the record where it can be corrected.
        payload["feedback_received_filled"] = bool(proposed["feedback_received"])
    if "lifecycle_tracked" in changed:
        # A historical round given a reply-by date has started a lifecycle; the
        # history says so, as `open_engagement_feedback_wait` does for the act.
        payload["wait_opened"] = True
    # **No `response_count_from`/`_to`, deliberately.** `ENGAGEMENT_ADDED` files
    # this column as `has_response_count` — «whether it was counted, not what the
    # count was» — on brief 26's reasoning that the number belongs on the record,
    # where a reader can correct it. That reasoning was a promise this product
    # could not keep until `Muuda` grew the box (QA-03); keeping the number out
    # of the correction payload now is what makes the two halves of one column's
    # history follow one convention instead of the correction row disclosing what
    # the creation row withheld. `fields` names it, which is what says a person
    # changed it and when.
    if "feedback_deadline" in changed:
        payload["feedback_deadline_from"] = (
            locked.feedback_deadline.isoformat() if locked.feedback_deadline else None
        )
        payload["feedback_deadline_to"] = (
            proposed["feedback_deadline"].isoformat() if proposed["feedback_deadline"] else None
        )

    for field in changed:
        setattr(locked, field, proposed[field])
        # The caller's own instance, kept in step with the row. `register_outreach`
        # reads its fields back after this returns to decide whether the refresh
        # changed anything, and an instance left holding pre-write values would
        # report every corrected row as untouched.
        setattr(engagement, field, proposed[field])
    locked.save(update_fields=[*changed, "updated_at"])
    record_change_event(
        event_type=ChangeEventType.ENGAGEMENT_CHANGED,
        matter=locked.matter,
        actor=actor,
        obj=locked,
        summary=locked.title[:200],
        payload=payload,
    )
    return locked


@transaction.atomic
def correct_engagement(
    *,
    engagement: MatterEngagement,
    kind: str = _UNSET,
    title: str = _UNSET,
    url: Any = _UNSET,
    smaily_url: Any = _UNSET,
    alchemer_url: Any = _UNSET,
    note: Any = _UNSET,
    occurred_on: Any = _UNSET,
    occurred_on_precision: Any = _UNSET,
    feedback_deadline: Any = _UNSET,
    feedback_received: Any = _UNSET,
    response_count: Any = _UNSET,
    actor: Any = None,
    expected_revision: str | None = None,
) -> MatterEngagement:
    """`Muuda` on a `Kaasamine`, by a person, on a Matter that is open.

    The correction sibling of :func:`record_engagement`, and it exists for the
    same reason: :func:`update_engagement` has a second, legitimate writer that
    must **not** be held to the open-Matter rule.
    `app.legacy_import.register_outreach` refreshes consultations on imported
    Matters and most of those are closed, so a guard in the leaf would break
    the import rather than protect anything. The rule is therefore stated where
    a *person* writes (R2-02).

    **Correcting a consultation is normal interactive business work, and a
    closed Matter refuses it.** This is deliberately *not* the rule
    `edit_entry` keeps. An entry correction rewrites the wording of a narrative
    somebody authored and touches no canonical fact; a `Kaasamine` correction
    moves the dates, the channel, the audience and the links of a structured
    record that the chronology, the register's activity date and the search
    projection all read. If that has to change on a finished file, the file is
    reopened, the work is done and it is closed again — which leaves somebody's
    name on both decisions (docs/adr/0075 §12, docs/adr/0076 §2).

    The lock is `lock_open_matter_for_business_write`, taken on the way in and
    held for the whole transaction, so the refusal cannot be raced: a closure
    committing first makes this refuse, and this committing first makes the
    engagement part of the file the closure then shuts.

    The child is re-read **through the locked Matter**, so the row about to be
    corrected provably belongs to the file whose state the lock just answered
    for. The view has already scoped it through `visible_to`; this is the same
    invariant stated where the write happens, because a page is not a boundary.
    """
    locked_matter = lock_open_matter_for_business_write(engagement.matter_id)
    try:
        current = MatterEngagement.objects.get(pk=engagement.pk, matter=locked_matter)
    except MatterEngagement.DoesNotExist:
        raise DomainError("Seda kaasamist ei ole sellel teemal.") from None

    return update_engagement(
        engagement=current,
        kind=kind,
        title=title,
        url=url,
        smaily_url=smaily_url,
        alchemer_url=alchemer_url,
        note=note,
        occurred_on=occurred_on,
        occurred_on_precision=occurred_on_precision,
        feedback_deadline=feedback_deadline,
        feedback_received=feedback_received,
        response_count=response_count,
        actor=actor,
        expected_revision=expected_revision,
    )


# ---------------------------------------------------------------------------
# Finishing a feedback wait
# ---------------------------------------------------------------------------
#
# `Lõpeta kaasamine`. A `Kaasamine` carrying `Tagasisidet ootame kuni` is an
# open wait and shows as current work; this is the one act that ends it
# (docs/adr/0086 §6).
#
# Every rule is here rather than on a form, because a form is what one browser
# was shown and a POST is what arrives.

#: What a completion aimed at a round with no lifecycle is told — a
#: consultation filed as history, which is neither open nor completed. Never
#: what a round with no deadline is told: that round is open and completes
#: like any other (docs/adr/0132).
ENGAGEMENT_FEEDBACK_NOT_AWAITED = (
    "See kaasamine on salvestatud ajaloona ega ole avatud, nii et seda ei saa lõpetada."
)
#: What a second completion is told. Named, because the view prints it and the
#: tests assert on it, and a sentence spelled twice drifts.
ENGAGEMENT_FEEDBACK_ALREADY_CLOSED = "Selle kaasamise tagasiside ootamine on juba lõpetatud."

#: Why a wait stopped, in the audit payload. Two values and no third: a person
#: said the round was finished, or the Matter shut underneath it.
FEEDBACK_CLOSED_BY_PERSON = "completed"
FEEDBACK_CLOSED_BY_MATTER_CLOSURE = "matter_closed"


def _close_one_feedback_wait(
    engagement: MatterEngagement,
    *,
    matter: Matter,
    actor: Any,
    reason: str,
    feedback_received: Any = _UNSET,
    closing_reply: Any = None,
    provenance: dict[str, Any] | None = None,
) -> MatterEngagement:
    """Write the closure on one already-locked row, and audit it.

    The leaf both doors share. It does not lock, does not check the Matter and
    does not decide whether the wait may be closed — its callers have done all
    three, under the Matter's own row lock, and a second opinion here would be a
    second place for those rules to be written out.

    ``matter`` is the row the caller is already holding, passed rather than read
    off ``engagement.matter``: both callers have it under lock, and the lazy
    descriptor would fetch it again — once per round on a closure that ends
    three of them.

    ``feedback_received`` is `_UNSET` for the Matter-closure path, which writes
    no words of anybody's: a file being shut is not a statement about what came
    back (docs/adr/0086 §7).

    ``closing_reply`` is the `Lisa tagasiside` answer whose recording finished
    the wait (docs/adr/0167 §2.2), named in the payload by identifier. It is
    what lets removing that answer as a mistake reopen the wait it alone
    finished (`engagement_replies.reopen_wait_after_reply_removed`, docs/adr/0102
    §1) without ever reopening a round a person finished.
    """
    engagement.feedback_closed_at = timezone.now()
    engagement.feedback_closed_by = actor
    fields = ["feedback_closed_at", "feedback_closed_by", "updated_at"]
    if feedback_received is not _UNSET:
        engagement.feedback_received = (feedback_received or "").strip()
        fields.insert(0, "feedback_received")
    engagement.save(update_fields=fields)
    record_change_event(
        event_type=ChangeEventType.ENGAGEMENT_FEEDBACK_CLOSED,
        matter=matter,
        actor=actor,
        obj=engagement,
        summary=engagement.title[:200],
        payload={
            "reason": reason,
            # The deadline the wait was closed against, so the history can say
            # whether it was finished before or after the day it asked for.
            "feedback_deadline": (
                engagement.feedback_deadline.isoformat()
                if engagement.feedback_deadline is not None
                else None
            ),
            "closed_at": engagement.feedback_closed_at.isoformat(),
            # Whether anything was written down, never what it said.
            "has_feedback_received": bool(engagement.feedback_received),
            **({"closing_reply": str(closing_reply.pk)} if closing_reply is not None else {}),
            **({"provenance": provenance} if provenance else {}),
        },
    )
    return engagement


@transaction.atomic
def complete_engagement_feedback(
    *,
    engagement: MatterEngagement,
    feedback_received: Any = _UNSET,
    actor: Any = None,
    expected_revision: str | None = None,
    closing_reply: Any = None,
) -> MatterEngagement:
    """`Lõpeta kaasamine` — a person says this consultation round is finished.

    The act the waiting state exists to be ended by. Until it happens the round
    is an open `WorkItem` on the responsible lawyer's desk, before its deadline
    and after it; afterwards it is chronology (docs/adr/0086 §6).

    **Nothing has to have come back.** ``feedback_received`` is optional and an
    empty one is a real answer — «keegi ei vastanud» is a result, and a
    completion that demanded prose would make the commonest disappointing
    outcome the one thing a lawyer could not record. Files are attached by the
    caller through the ordinary evidence path
    (`app.documents.services.capture_supporting_evidence`), so nothing here
    knows about uploads.

    ``_UNSET`` leaves the stored text exactly as it is, which is what a caller
    that is not editing the words means. An explicit ``""`` clears them, which
    is how a wrongly-pasted answer is removed rather than only overwritten — the
    sentinel discipline :func:`update_engagement` already keeps.

    **A closed Matter refuses it**, like every other interactive write on this
    record. Completing a round is a decision somebody makes about live work, and
    a finished file is reopened for it, which leaves a name on both decisions
    (docs/adr/0075 §12, docs/adr/0076 §2). The lock is
    `lock_open_matter_for_business_write`, taken on the way in and held for the
    whole transaction, so the refusal cannot be raced by a closure committing
    beside it.

    **Optimistic concurrency, and no partial write.** ``expected_revision`` is
    the version the form was rendered from; a save whose token is not the stored
    one raises :class:`EngagementEditConflict` and writes *nothing* — not the
    feedback text, not the timestamp. The token is read from the row **after**
    it is locked, so the version compared against is the committed one. ``None``
    means «no opinion» and is what a shell or a test passes.

    The two refusals below are the state machine, and both are asked of the
    locked row rather than of the instance the caller arrived with:

    * a round filed as history has no lifecycle to finish —
      :data:`ENGAGEMENT_FEEDBACK_NOT_AWAITED`. A round with no
      `Tagasisidet ootame kuni` is **not** refused: it is open, and the
      deadline was never what made it so (docs/adr/0132);
    * a wait somebody already finished is not finished twice —
      :data:`ENGAGEMENT_FEEDBACK_ALREADY_CLOSED`. A second press writes no
      second audit row and does not move the timestamp, so «who ended this round
      and when» keeps one answer.

    ``closing_reply`` is set only by `engagement_replies.finish_wait_on_reply`:
    the answer whose recording finished the wait, recorded on the closure's
    audit row (`_close_one_feedback_wait`).
    """
    locked_matter = lock_open_matter_for_business_write(engagement.matter_id)
    try:
        # Re-read **through the locked Matter**, so the row about to be written
        # provably belongs to the file whose state the lock just answered for.
        # `no_key=True` for the reason `app/matters/locks.py` gives:
        # `SearchDocument` carries an `engagement` foreign key and its targeted
        # refresh runs from `post_save` inside this transaction.
        current = MatterEngagement.objects.select_for_update(no_key=True).get(
            pk=engagement.pk, matter=locked_matter
        )
    except MatterEngagement.DoesNotExist:
        raise DomainError("Seda kaasamist ei ole sellel teemal.") from None

    if expected_revision is not None and engagement_revision_token(current) != expected_revision:
        raise EngagementEditConflict(current)
    if not current.lifecycle_tracked:
        raise DomainError(ENGAGEMENT_FEEDBACK_NOT_AWAITED)
    if current.feedback_closed_at is not None:
        raise DomainError(ENGAGEMENT_FEEDBACK_ALREADY_CLOSED)

    closed = _close_one_feedback_wait(
        current,
        matter=locked_matter,
        actor=actor,
        reason=FEEDBACK_CLOSED_BY_PERSON,
        feedback_received=feedback_received,
        closing_reply=closing_reply,
    )
    # The caller's own instance, kept in step with the row — the discipline
    # :func:`update_engagement` keeps, and for the same reason: a view that goes
    # on rendering the object it passed must not render a wait that is open.
    engagement.feedback_received = closed.feedback_received
    engagement.feedback_closed_at = closed.feedback_closed_at
    engagement.feedback_closed_by = closed.feedback_closed_by
    return closed


#: Refused when somebody opens a round that is already open or completed.
ENGAGEMENT_FEEDBACK_ALREADY_AWAITED = "Sellel kaasamisel on tagasiside ootus juba olemas."


@transaction.atomic
def open_engagement_feedback_wait(
    *,
    engagement: MatterEngagement,
    deadline: Any,
    actor: Any = None,
    expected_revision: str | None = None,
) -> MatterEngagement:
    """`Ootan tagasisidet` — start the lifecycle of a round filed as history.

    **Since docs/adr/0132 every round is open from the moment it is recorded**,
    so this act has one remaining job: a consultation the register importer
    filed as history (`MatterEngagement.lifecycle_tracked` `False`) is neither
    open nor completed, and a lawyer who decides that the file is in fact
    waiting on it says so here. Afterwards it is an ordinary open round —
    on the work surfaces, completed by `Lõpeta kaasamine`, ended with the Matter.

    **``deadline`` is optional**, like everywhere else it is asked
    (docs/adr/0132, reversing docs/adr/0091 §2's «required here»). ``None`` opens
    the round with no due date, which is a first-class state: open, never
    overdue, until somebody finishes it. Moving the deadline of a round that is
    already open is a correction and lives on `Muuda`.

    **Two refusals, both read from the locked row.** A round that already has a
    lifecycle — open or completed — is not started again: that would silently
    move a deadline somebody else set or reopen a round somebody finished. And a
    closed Matter refuses the act entirely, under
    `lock_open_matter_for_business_write`, because a page is not a boundary
    (R2-02).

    **Optimistic concurrency, and no partial write.** ``expected_revision`` is
    the version the form was rendered from, compared against the row *after* it
    is locked; a stale save raises :class:`EngagementEditConflict` and writes
    nothing. The contract `complete_engagement_feedback` keeps, for the same
    reason and in the same shape.

    Writes `ENGAGEMENT_CHANGED`, not an event of its own. The round is one
    record and this moves its columns; a second event type for «the round
    opened» would be a second history of the same fact, and the payload already
    names what moved.
    """
    locked_matter = lock_open_matter_for_business_write(engagement.matter_id)
    try:
        current = MatterEngagement.objects.select_for_update(no_key=True).get(
            pk=engagement.pk, matter=locked_matter
        )
    except MatterEngagement.DoesNotExist:
        raise DomainError("Seda kaasamist ei ole sellel teemal.") from None

    if expected_revision is not None and engagement_revision_token(current) != expected_revision:
        raise EngagementEditConflict(current)
    if current.lifecycle_tracked:
        raise DomainError(ENGAGEMENT_FEEDBACK_ALREADY_AWAITED)

    # The one relationship between the two dates, and the same rule every other
    # writer of them keeps: a reply-by day before the round's whole period began
    # is refused (:func:`feedback_deadline_precedes_engagement`, ENG-043). It was
    # a copy here comparing the stored number, which refused a deadline inside a
    # month whose value had not been normalised to the month's first day.
    _refuse_deadline_before_engagement(current.occurred_on, current.occurred_on_precision, deadline)

    current.lifecycle_tracked = True
    current.feedback_deadline = deadline
    current.save(update_fields=["lifecycle_tracked", "feedback_deadline", "updated_at"])
    engagement.lifecycle_tracked = True
    engagement.feedback_deadline = deadline

    record_change_event(
        event_type=ChangeEventType.ENGAGEMENT_CHANGED,
        matter=locked_matter,
        actor=actor,
        obj=current,
        summary=current.title[:200],
        payload={
            "fields": ["feedback_deadline", "lifecycle_tracked"]
            if deadline is not None
            else ["lifecycle_tracked"],
            "feedback_deadline_from": None,
            "feedback_deadline_to": deadline.isoformat() if deadline is not None else None,
            # Named so a reader of the history can tell this act apart from a
            # correction that happened to move the same column.
            "wait_opened": True,
        },
    )
    return current


def close_open_feedback_waits_for_closure(
    *,
    matter: Matter,
    actor: Any = None,
    provenance: dict[str, Any] | None = None,
) -> list[MatterEngagement]:
    """Every round this Matter was still waiting on, ended with the file.

    Called from inside `close_matter`, in its transaction and under its lock, so
    a closure either shuts the Matter *and* ends its waits or does neither. This
    is the rule `end_open_action_for_closure` and
    `cancel_planned_website_overviews_for_closure` already keep, arriving at the
    third thing a closed file could otherwise keep owing: an open wait draws a
    work item, every route that could finish one refuses a closed Matter, and
    the item would therefore sit on somebody's desk permanently unfinishable
    (docs/adr/0086 §7).

    **Closure is never blocked by them.** There is no precondition here and no
    refusal: the waits are ended, each with its own auditable event naming the
    Matter closure as the reason, and closing a file with three of them is the
    same gesture as closing one with none.

    **No feedback text is written.** A file being shut says nothing about what
    members answered, and inventing «nobody replied» for them would be a result
    nobody recorded. The rounds keep whatever was already written down.

    **Reopening does not reopen them**, exactly as it does not revive a
    cancelled `NextAction` or an abandoned website plan. A reopened file that is
    genuinely still consulting records a new round, which is a statement with a
    name on it.

    **Every open round, with a deadline or without** (docs/adr/0132): an open
    round with no due date is as unfinishable on a closed file as one with.
    """
    waiting = (
        MatterEngagement.objects.select_for_update(no_key=True)
        # A round removed with «Kustuta» is on no surface and waits on nobody:
        # closure neither counts nor closes it (QA-WORKFLOW-01).
        .live()
        .open_waits()
        .filter(matter=matter)
        .order_by("created_at", "id")
    )
    return [
        _close_one_feedback_wait(
            engagement,
            matter=matter,
            actor=actor,
            reason=FEEDBACK_CLOSED_BY_MATTER_CLOSURE,
            provenance=provenance,
        )
        for engagement in waiting
    ]
