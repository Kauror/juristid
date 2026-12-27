"""`Arvamuse tähtaeg` as a request with a history (historical-regression round).

**One current deadline, owned by `Matter.response_deadline`.** Everything that
stops being current is written once to `MatterResponseDeadline` with what
happened to it, and the current field is cleared or given its successor. The
two never hold the same fact.

What a person can say, and the only places it changes anything:

* **set** a deadline where there is none — a new request, recorded now;
* **move** the current one — the same request with a new date; the old date
  stays readable as moved;
* **replace** it with a new request — the old one ends with an outcome the
  person chose in the same form: answered, declined, or left unanswered
  (superseded). A new request is never an answer to the old one;
* **resolve** it — answered (naming a sent `Koja arvamus`, or explaining in
  words where nothing was sent through Juristid), declined, or withdrawn;
* **clear** it — withdrawn, unless the person says it was answered or declined;
* **reopen a closed file** — the deadline it closed with is carried forward
  only when the person says so; otherwise it ends as `CLOSED`.

**Legacy reading kept.** A deadline set before this module existed, or by an
importer, has no `response_requested_at` and keeps ADR 0059's reading: any sent
opinion or the register's `VÄLJA` discharges it (`work_items._discharge_exists`).
A deadline set through these functions is discharged only by an explicit answer
that names it, so an opinion sent for an earlier request never answers a later
one. Nothing infers a link from dates, filenames or «the latest opinion».

An answer without a sent opinion creates no `Submission`. Since the owner's
decision of 2026-11-16 it is a sent opinion in every «saadetud arvamused»
count (`reporting.opinions` source 2, docs/adr/0214 §2–3). Since the owner's
decision J-05 of 30.11.2026 (audit FUNB-01) the person ending it says **when**
the answer went and **how** (`ResponseAnswerKind`): a written answer is a sent
opinion on that day, an oral one is the request's ending and no opinion. A row
from before the question was asked (both empty) keeps the ending day.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date
from typing import Any

from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.services import record_change_event
from app.core.dates import format_estonian_date
from app.core.errors import DomainError
from app.matters.enums import ResponseAnswerKind, ResponseDeadlineChange, ResponseDeadlineOutcome
from app.matters.locks import CLOSED_MATTER_REFUSAL, lock_matter_for_write
from app.matters.models import Matter, MatterResponseDeadline
from app.matters.source_ownership import refuse_source_owned_change

#: The outcomes a person may give a deadline a new request replaces.
REPLACED_OUTCOMES: tuple[str, ...] = (
    ResponseDeadlineOutcome.ANSWERED,
    ResponseDeadlineOutcome.NOT_ANSWERING,
    ResponseDeadlineOutcome.SUPERSEDED,
)

#: The outcomes `Lõpeta tähtaeg` and an emptied field may record.
RESOLVED_OUTCOMES: tuple[str, ...] = (
    ResponseDeadlineOutcome.ANSWERED,
    ResponseDeadlineOutcome.NOT_ANSWERING,
    ResponseDeadlineOutcome.CANCELLED,
)

#: How a person may still end Lovable's request on a synchronised Teema
#: (audit 2026-11-11 TL-01): answered or declined in Juristid. The night holds
#: that, never undoes it, until Lovable records the sending
#: (`lovable_sync.ANSWERED_IN_JURISTID`); a withdrawal it would undo.
SOURCE_TOLERATED_ENDINGS: tuple[str, ...] = (
    ResponseDeadlineOutcome.ANSWERED,
    ResponseDeadlineOutcome.NOT_ANSWERING,
)

CHANGE_NEEDS_A_MEANING = "Vali, kas sama küsimise tähtaeg muutus või tuli uus arvamuse küsimine."
REPLACED_NEEDS_AN_OUTCOME = (
    "Uus küsimine asendab praeguse. Vali, mis sai praegusest küsimisest "
    "(vastatud, otsustati mitte vastata või jääb vastamata)."
)
ANSWER_NEEDS_A_BASIS = (
    "Vastatud tähtaja juurde vali saadetud Koja arvamus või kirjuta, kuidas ja kus vastati."
)
STALE_DEADLINE_REFUSAL = "Arvamuse tähtaeg on vahepeal muutunud. Laadi leht uuesti ja vaata üle."
NO_CURRENT_DEADLINE = "Teemal ei ole praegust arvamuse tähtaega."
RESOLVE_NEEDS_AN_OUTCOME = (
    "Tähtaja lõpetamiseks vali: vastatud, otsustati mitte vastata või tühistatud."
)
FOREIGN_SUBMISSION = "Valitud arvamus ei kuulu sellele teemale."
UNSENT_SUBMISSION = "Vastuseks saab valida ainult välja saadetud Koja arvamuse."
UNKNOWN_OUTCOME = "Tundmatu tulemus."
#: FUNB-01 (owner decision J-05, r104): a note-only «Vastatud» says how and when.
ANSWER_NEEDS_A_KIND = (
    "Vastatud ilma Koja arvamust valimata: vali, kas vastati kirjalikult või suuliselt."
)
ANSWER_DAY_IN_FUTURE = "Vastuse kuupäev ei saa olla tulevikus."
UNKNOWN_ANSWER_KIND = "Tundmatu vastuse viis."

#: Refusals about «Mis sai tähtajast», not about the date: the header puts their
#: words beside the outcome control rather than beside the date box.
OUTCOME_REFUSALS: frozenset[str] = frozenset(
    {
        REPLACED_NEEDS_AN_OUTCOME,
        RESOLVE_NEEDS_AN_OUTCOME,
        UNKNOWN_OUTCOME,
        ANSWER_NEEDS_A_KIND,
        ANSWER_DAY_IN_FUTURE,
        UNKNOWN_ANSWER_KIND,
    }
)


class StaleDeadline(DomainError):
    """The deadline changed after the form was drawn (`STALE_DEADLINE_REFUSAL`).

    Its own type so the header can tell it from a refusal of what was typed:
    those reopen the editor with the posted choices, and this one must not — a
    reopened editor carries a fresh revision, and one more click would apply
    choices made about the old deadline to a colleague's new one.
    """


def deadline_revision(matter: Matter) -> str:
    """A token for the current deadline as a form saw it.

    The date and the request time together: moving a deadline keeps the request
    time and changes the date, replacing one changes both, so a tab drawn before
    either is refused rather than ending a deadline it never showed.
    """
    raw = f"{matter.response_deadline or ''}|{matter.response_requested_at or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _check_revision(locked: Matter, expected_revision: str | None) -> None:
    # An absent token is not a conflict: a caller that never drew the deadline
    # (an importer, a test) states the change directly, as `set_matter_dates`
    # always allowed.
    if expected_revision and deadline_revision(locked) != expected_revision:
        raise StaleDeadline(STALE_DEADLINE_REFUSAL)


def _checked_submission(locked: Matter, submission: Any) -> Any:
    if submission is None:
        return None
    from app.submissions.enums import SubmissionStatus
    from app.submissions.models import Submission

    if submission.matter_id != locked.pk:
        raise DomainError(FOREIGN_SUBMISSION)
    # Decided on the row as it is under the Matter's lock, not on the copy the
    # form loaded before it: an opinion withdrawn in between answers nothing
    # (AUD-052 WF-2). A withdrawal takes this Matter's lock first, so it cannot
    # land between this read and the write that follows.
    if not Submission.objects.filter(
        pk=submission.pk, matter_id=locked.pk, status=SubmissionStatus.SENT
    ).exists():
        raise DomainError(UNSENT_SUBMISSION)
    return submission


def _end_current(
    *,
    locked: Matter,
    outcome: str,
    actor: Any,
    submission: Any = None,
    note: str = "",
    next_deadline: date | None = None,
    provenance: dict[str, Any] | None = None,
    answered_on: date | None = None,
    answer_kind: str | None = None,
) -> MatterResponseDeadline:
    """Write the current deadline into history. The caller changes the field.

    ``provenance`` — the run of a change no person made (the Lovable
    synchronisation, docs/adr/0213 §10.9) — rides nested on the event.

    ``answer_kind`` / ``answered_on`` — how and when a request answered without
    a named opinion was answered (FUNB-01). ``None`` means the caller never
    asked (an importer, the synchronisation, an older client): the row keeps
    the rule it had. A string means the person was asked, and an answer without
    an opinion is then refused until they say written or oral."""
    if outcome not in ResponseDeadlineOutcome.values:
        raise DomainError(UNKNOWN_OUTCOME)
    note = (note or "").strip()
    if outcome != ResponseDeadlineOutcome.ANSWERED and submission is not None:
        submission = None
    if outcome == ResponseDeadlineOutcome.ANSWERED and submission is None and not note:
        raise DomainError(ANSWER_NEEDS_A_BASIS)
    kind, answered_day = _answer_detail(
        outcome=outcome, submission=submission, answer_kind=answer_kind, answered_on=answered_on
    )
    submission = _checked_submission(locked, submission)
    if locked.response_deadline is None:
        raise DomainError(NO_CURRENT_DEADLINE)
    row = MatterResponseDeadline.objects.create(
        matter=locked,
        deadline=locked.response_deadline,
        requested_at=locked.response_requested_at,
        outcome=outcome,
        submission=submission,
        note=note,
        next_deadline=next_deadline,
        answered_on=answered_day,
        answer_kind=kind,
        ended_at=timezone.now(),
        ended_by=actor if getattr(actor, "pk", None) else None,
    )
    record_change_event(
        event_type=ChangeEventType.RESPONSE_DEADLINE_ENDED,
        matter=locked,
        actor=actor,
        obj=locked,
        summary=f"Arvamuse tähtaeg {format_estonian_date(row.deadline)}: "
        f"{row.get_outcome_display().lower()}",
        # The date and the outcome; never the opinion, whose visibility is its
        # own (`MatterResponseDeadline.submission`).
        payload={
            "deadline": row.deadline.isoformat(),
            "outcome": outcome,
            "next_deadline": next_deadline.isoformat() if next_deadline else None,
            "has_note": bool(note),
            **({"answer_kind": kind} if kind else {}),
            **({"answered_on": answered_day.isoformat()} if answered_day else {}),
            **({"provenance": provenance} if provenance else {}),
        },
    )
    return row


def _answer_detail(
    *, outcome: str, submission: Any, answer_kind: str | None, answered_on: date | None
) -> tuple[str, date | None]:
    """How and when an answer without a named opinion went (FUNB-01).

    Only an `ANSWERED` ending without a submission carries them: an answer that
    names a sent `Koja arvamus` is that opinion, on its own day, and any other
    outcome answered nothing.
    """
    if outcome != ResponseDeadlineOutcome.ANSWERED or submission is not None:
        return "", None
    if answer_kind is None:
        return "", None
    if not answer_kind:
        raise DomainError(ANSWER_NEEDS_A_KIND)
    if answer_kind not in ResponseAnswerKind.values:
        raise DomainError(UNKNOWN_ANSWER_KIND)
    today = timezone.localdate()
    day = answered_on or today
    if day > today:
        raise DomainError(ANSWER_DAY_IN_FUTURE)
    return answer_kind, day


def _write_field(
    *,
    locked: Matter,
    matter: Matter,
    deadline: date | None,
    requested_at: Any,
    actor: Any,
    provenance: dict[str, Any] | None = None,
) -> None:
    before = locked.response_deadline
    locked.response_deadline = deadline
    locked.response_requested_at = requested_at
    locked.save(update_fields=["response_deadline", "response_requested_at", "updated_at"])
    # The caller's instance reads what was written, as `set_matter_dates` did.
    matter.response_deadline = deadline
    matter.response_requested_at = requested_at
    if before != deadline:
        record_change_event(
            event_type=ChangeEventType.MATTER_DATE_CHANGED,
            matter=locked,
            actor=actor,
            obj=locked,
            payload={
                "deadline_from": before.isoformat() if before else None,
                "deadline_to": deadline.isoformat() if deadline else None,
                **({"provenance": provenance} if provenance else {}),
            },
        )


@transaction.atomic
def change_response_deadline(
    *,
    matter: Matter,
    deadline: date | None,
    actor: Any = None,
    change: str = "",
    previous_outcome: str = "",
    previous_submission: Any = None,
    previous_note: str = "",
    expected_revision: str | None = None,
    provenance: dict[str, Any] | None = None,
    previous_answered_on: date | None = None,
    previous_answer_kind: str | None = None,
) -> Matter:
    """Set, move, replace or clear the current `Arvamuse tähtaeg`.

    ``change`` is asked only when a deadline exists and a different date is
    given: `MOVED` keeps the request and records the old date as moved;
    `REPLACED` starts a new request and ends the old one with
    ``previous_outcome``, which the person must choose. Emptying the field ends
    the current deadline as withdrawn, or with the outcome given.

    ``provenance`` is for a change no person made (the Lovable synchronisation,
    docs/adr/0213 §10.9): every event this writes carries it.
    """
    locked = lock_matter_for_write(matter.pk)
    _check_revision(locked, expected_revision)
    current = locked.response_deadline
    if deadline == current and (
        current is None or change != ResponseDeadlineChange.REPLACED or provenance is not None
    ):
        # Nothing changed — unless the person said this is a *new request*, which
        # may well fall due on the same day as the one it replaces.
        return matter
    if deadline is not None and provenance is None and actor is not None and not locked.is_open:
        # **A closed Teema takes no new or moved `Arvamuse tähtaeg` from a
        # person** (audit r99 FUNA-03, HR-07), the answer the MCP write and
        # `request_response_deadline` already give: a request recorded on a
        # shut file was in no work list, raised no notice, and the default
        # `Ava uuesti` then ended it «lõppes teema sulgemisega» although it
        # was made after the closure. Ending the deadline the file closed with
        # stays a correction, and the synchronisation (``provenance``) and the
        # importers (no ``actor``) record what their source says, as before.
        raise DomainError(CLOSED_MATTER_REFUSAL)
    if not (deadline is None and previous_outcome in SOURCE_TOLERATED_ENDINGS):
        # Lovable's `arvamuse_tahtaeg` on a synchronised Teema (audit
        # 2026-11-11 TL-01); ending it as answered or declined is not
        # (`SOURCE_TOLERATED_ENDINGS`).
        refuse_source_owned_change(locked, "opinion_deadline", actor=actor)
    # A Chamber initiative may set, move and clear its own deadline since the
    # owner's decision of 2026-10-13 (docs/adr/0151 amendment); only a *new
    # request* below is refused on one.
    now = timezone.now()

    if current is None:
        _write_field(
            locked=locked,
            matter=matter,
            deadline=deadline,
            requested_at=now,
            actor=actor,
            provenance=provenance,
        )
        return matter

    if deadline is None:
        outcome = previous_outcome or ResponseDeadlineOutcome.CANCELLED
        if outcome not in RESOLVED_OUTCOMES:
            raise DomainError(UNKNOWN_OUTCOME)
        _end_current(
            locked=locked,
            outcome=outcome,
            actor=actor,
            submission=previous_submission,
            note=previous_note,
            provenance=provenance,
            answered_on=previous_answered_on,
            answer_kind=previous_answer_kind,
        )
        _write_field(
            locked=locked,
            matter=matter,
            deadline=None,
            requested_at=None,
            actor=actor,
            provenance=provenance,
        )
        return matter

    if change == ResponseDeadlineChange.MOVED:
        _end_current(
            locked=locked,
            outcome=ResponseDeadlineOutcome.MOVED,
            actor=actor,
            note=previous_note,
            next_deadline=deadline,
            provenance=provenance,
        )
        _write_field(
            locked=locked,
            matter=matter,
            deadline=deadline,
            requested_at=locked.response_requested_at,
            actor=actor,
            provenance=provenance,
        )
        return matter

    if change == ResponseDeadlineChange.REPLACED:
        # A replacement is a new request, which a Chamber initiative does not
        # have; setting, moving or clearing its own deadline stays allowed
        # (docs/adr/0151, amendment of 2026-10-13).
        from app.matters.initiative import INITIATIVE_HAS_NO_NEW_REQUEST, is_koda_initiative

        if is_koda_initiative(locked):
            raise DomainError(INITIATIVE_HAS_NO_NEW_REQUEST)
        if previous_outcome not in REPLACED_OUTCOMES:
            raise DomainError(REPLACED_NEEDS_AN_OUTCOME)
        _end_current(
            locked=locked,
            outcome=previous_outcome,
            actor=actor,
            submission=previous_submission,
            note=previous_note,
            next_deadline=deadline,
            provenance=provenance,
            answered_on=previous_answered_on,
            answer_kind=previous_answer_kind,
        )
        _write_field(
            locked=locked,
            matter=matter,
            deadline=deadline,
            requested_at=now,
            actor=actor,
            provenance=provenance,
        )
        return matter

    raise DomainError(CHANGE_NEEDS_A_MEANING)


#: Refused by `+ Lisa → Arvamuse tähtaeg` while a request is still current.
ACTIVE_DEADLINE_EXISTS = (
    "Teemal on juba praegune arvamuse tähtaeg ({date}). Muuda või lõpeta see teema päises."
)
#: The note a pre-tracking deadline is ended with when a new request follows it.
LEGACY_DISCHARGE_NOTE = "Varasema arvestuse järgi vastatud (saadetud arvamus või registri VÄLJA)."


@transaction.atomic
def request_response_deadline(
    *,
    matter: Matter,
    deadline: date,
    actor: Any = None,
    expected_revision: str | None = None,
    provenance: dict[str, Any] | None = None,
) -> Matter:
    """`+ Lisa → Arvamuse tähtaeg` — a new request for an opinion on this Matter.

    The ordinary case is a Matter whose earlier request was answered (a sent
    `Koja arvamus` ended it into history) and that is now asked again: the date
    becomes the current deadline with a **fresh** `response_requested_at`, so
    the earlier opinion — linked to the earlier request — never answers this
    one, and the next sent opinion may (`answer_current_deadline_with`).

    **A current request is never overwritten here.** Moving it or replacing it
    are two different facts, and the header's editor is where the person says
    which (`change_response_deadline`); this refuses instead of choosing.

    One exception, and it is a reading the record already makes: a deadline from
    before requests were tracked (no `response_requested_at`) that a sent
    opinion or the register's `VÄLJA` has discharged reads «lõpetatud» in the
    header. It is not current work, so it is written to history as answered —
    with a note saying how it was answered, and no inferred link to any opinion
    — and the new request follows it.
    """
    from app.matters.locks import lock_open_matter_for_business_write
    from app.matters.work_items import response_obligation_of

    locked = lock_open_matter_for_business_write(matter.pk)
    _check_revision(locked, expected_revision)
    # A new request is exactly what a Chamber initiative does not have
    # (docs/adr/0151 §2); its own deadline is the header's (amendment of
    # 2026-10-13).
    from app.matters.initiative import INITIATIVE_HAS_NO_NEW_REQUEST, is_koda_initiative

    if is_koda_initiative(locked):
        raise DomainError(INITIATIVE_HAS_NO_NEW_REQUEST)
    # A new request is Lovable's `arvamuse_tahtaeg` on a synchronised Teema
    # (audit 2026-11-11 TL-01).
    refuse_source_owned_change(locked, "opinion_deadline", actor=actor)
    if locked.response_deadline is not None:
        legacy_settled = (
            locked.response_requested_at is None
            and not response_obligation_of(locked, actor).is_outstanding
        )
        if not legacy_settled:
            raise DomainError(
                ACTIVE_DEADLINE_EXISTS.format(date=format_estonian_date(locked.response_deadline))
            )
        _end_current(
            locked=locked,
            outcome=ResponseDeadlineOutcome.ANSWERED,
            actor=actor,
            note=LEGACY_DISCHARGE_NOTE,
            next_deadline=deadline,
            provenance=provenance,
        )
    _write_field(
        locked=locked,
        matter=matter,
        deadline=deadline,
        requested_at=timezone.now(),
        actor=actor,
        provenance=provenance,
    )
    return matter


@transaction.atomic
def resolve_response_deadline(
    *,
    matter: Matter,
    outcome: str,
    actor: Any = None,
    submission: Any = None,
    note: str = "",
    expected_revision: str | None = None,
    provenance: dict[str, Any] | None = None,
    answered_on: date | None = None,
    answer_kind: str | None = None,
) -> MatterResponseDeadline:
    """`Lõpeta tähtaeg` — the current deadline was answered, declined or withdrawn.

    ``provenance``: as on `change_response_deadline`. ``answer_kind`` /
    ``answered_on``: how and when an answer without a named opinion went
    (FUNB-01, `_end_current`)."""
    locked = lock_matter_for_write(matter.pk)
    _check_revision(locked, expected_revision)
    if locked.response_deadline is None:
        raise DomainError(NO_CURRENT_DEADLINE)
    if outcome not in RESOLVED_OUTCOMES:
        raise DomainError(RESOLVE_NEEDS_AN_OUTCOME)
    if outcome not in SOURCE_TOLERATED_ENDINGS:
        # Withdrawing Lovable's request is Lovable's (audit 2026-11-11 TL-01).
        refuse_source_owned_change(locked, "opinion_deadline", actor=actor)
    row = _end_current(
        locked=locked,
        outcome=outcome,
        actor=actor,
        submission=submission,
        note=note,
        provenance=provenance,
        answered_on=answered_on,
        answer_kind=answer_kind,
    )
    _write_field(
        locked=locked,
        matter=matter,
        deadline=None,
        requested_at=None,
        actor=actor,
        provenance=provenance,
    )
    return row


def answer_current_deadline_with(
    *, locked: Matter, matter: Matter, submission: Any, actor: Any, expected_revision: str | None
) -> MatterResponseDeadline:
    """Inside an opinion's own save: the opinion answers the current deadline.

    The caller holds the Matter's lock and the operation; this checks the
    deadline the form named is still the current one and ends it as answered by
    this opinion.
    """
    _check_revision(locked, expected_revision)
    if locked.response_deadline is None:
        raise DomainError(NO_CURRENT_DEADLINE)
    row = _end_current(
        locked=locked,
        outcome=ResponseDeadlineOutcome.ANSWERED,
        actor=actor,
        submission=submission,
    )
    _write_field(locked=locked, matter=matter, deadline=None, requested_at=None, actor=actor)
    return row


def answer_initiative_deadline_by_send(
    *, submission: Any, actor: Any
) -> MatterResponseDeadline | None:
    """A Chamber initiative's own `Arvamuse tähtaeg` is met when its proposal goes out.

    **QA-WORKFLOW-04 (2026-10-14).** On a `Koja algatus` Teema the deadline is
    the day the Chamber's own proposal or appeal is due by — nobody asked Koda
    for anything (docs/adr/0151, amendment of 2026-10-13, §3). So the send of
    that proposal is the answer, whichever door records it: «Märgi saadetud
    Koja arvamuseks» on `Uus teema`, a later `+ Koja arvamus`, Dokumendid
    «Registreeri saatmine» or «Märgi saadetuks». Before this, only the first
    answered it; the others left the deadline outstanding (and later overdue)
    unless the person ticked a box worded for a request the initiative never had.

    Called by the interactive send wrappers in `app.submissions.services`, after
    the send is stamped and inside its transaction — the same place
    `schedule_follow_up_of` is called from, so every interactive send converges
    on one state. The importers and the archive apply call neither: a letter
    from 2019 answers nothing today.

    Nothing is fabricated: no request is created, and an ordinary Teema's
    deadline is still answered only by an opinion a person names for it
    (`answer_current_deadline_with`). With no current deadline, or on a Teema
    that is not an initiative, this does nothing. A second send on the same
    initiative finds the deadline already ended and does nothing either; a
    deadline the lawyer set after the first send is the next proposal's due
    day, and the next send answers it.
    """
    from app.matters.initiative import is_koda_initiative
    from app.submissions.enums import SubmissionStatus

    if getattr(submission, "status", None) != SubmissionStatus.SENT:
        return None
    locked = lock_matter_for_write(submission.matter_id)
    if not is_koda_initiative(locked) or locked.response_deadline is None:
        return None
    row = _end_current(
        locked=locked,
        outcome=ResponseDeadlineOutcome.ANSWERED,
        actor=actor,
        submission=submission,
    )
    _write_field(locked=locked, matter=locked, deadline=None, requested_at=None, actor=actor)
    return row


def undo_answer_of_deleted_opinion(
    *, locked: Matter, submission: Any, actor: Any
) -> list[dict[str, str]]:
    """A deleted opinion answered nothing, so what it answered is undone.

    Owner, 22.12.2026: a deleted opinion leaves no trace on the Teema. Unlike a
    withdrawal — the letter went, and the answer then «vajab ülevaatamist» — a
    deleted registration never was an answer:

    * another opinion that went out on or after the request is its answer: a
      double or wrong registration is deleted because the right one stands, so
      the row names that one (`_standing_answer`) and nothing is owed;
    * the newest request of an open Teema with no current deadline becomes the
      current one again, with its own request time, exactly as it stood — on a
      synchronised Teema as Lovable last stated it (`_as_lovable_states`);
    * one a later request followed reads as replaced by it, and the last one of
      a closed Teema as left by the closure — both unanswered, which is true;
    * an answer the person had recorded without a document before linking this
      opinion to it (`link_answer_to_opinion`) stands again on its own;
    * a row carrying the person's own words keeps them; the reader leaves the
      opinion out (`ended_deadlines`).

    The caller holds the Matter's lock. Returns what was done, for the audit
    row of the deletion; the original answer's own event stays in the log.
    """
    newest = (
        MatterResponseDeadline.objects.filter(matter=locked)
        .order_by("-ended_at", "-created_at")
        .values_list("pk", flat=True)
        .first()
    )
    done: list[dict[str, str]] = []
    rows = (
        MatterResponseDeadline.objects.select_for_update()
        .filter(matter=locked, submission=submission, outcome=ResponseDeadlineOutcome.ANSWERED)
        .order_by("-ended_at", "-created_at")
    )
    for row in rows:
        day = row.deadline.isoformat()
        if row.answer_kind:
            row.submission = None
            row.save(update_fields=["submission", "updated_at"])
            done.append({"deadline": day, "became": "ANSWER_WITHOUT_OPINION"})
            continue
        if row.note:
            continue
        last = row.pk == newest and locked.response_deadline is None and not row.next_deadline
        other = _standing_answer(row, deleted=submission, last=last)
        if other is not None:
            row.submission = other
            row.save(update_fields=["submission", "updated_at"])
            done.append({"deadline": day, "became": "ANSWERED_BY_OTHER", "opinion": str(other.pk)})
            continue
        if last and locked.is_open and _as_lovable_states(locked, row, actor=actor):
            done.append({"deadline": day, "became": str(row.outcome)})
            continue
        if last and locked.is_open:
            deadline, requested_at = row.deadline, row.requested_at
            # The history never holds the current deadline (`MatterResponseDeadline`).
            row.delete()
            _write_field(
                locked=locked,
                matter=locked,
                deadline=deadline,
                requested_at=requested_at,
                actor=actor,
            )
            done.append({"deadline": day, "became": "CURRENT"})
            continue
        row.outcome = ResponseDeadlineOutcome.CLOSED if last else ResponseDeadlineOutcome.SUPERSEDED
        row.submission = None
        row.save(update_fields=["outcome", "submission", "updated_at"])
        done.append({"deadline": day, "became": str(row.outcome)})
    return done


def _standing_answer(row: MatterResponseDeadline, *, deleted: Any, last: bool) -> Any:
    """The sent opinion that answers ``row`` once ``deleted`` is gone, or ``None``.

    Sent on or after the day of the request (any day, where the request's own
    time was never recorded) and not already the answer to another request; for
    a request a later one followed, also sent by the day it ended. Several: the
    first that went out. Naming none would leave «Vastatud» without an opinion,
    which the one reader counts as one more opinion sent (`reporting.opinions`,
    source 2).
    """
    from app.submissions.enums import NOT_AN_OPINION_KINDS, SubmissionStatus
    from app.submissions.models import Submission

    taken = MatterResponseDeadline.objects.filter(
        matter_id=row.matter_id, submission__isnull=False
    ).exclude(pk=row.pk)
    asked = timezone.localdate(row.requested_at) if row.requested_at else None
    ended = timezone.localdate(row.ended_at)
    candidates = (
        Submission.objects.filter(
            matter_id=row.matter_id, status=SubmissionStatus.SENT, sent_at__isnull=False
        )
        .exclude(pk=deleted.pk)
        .exclude(kind__in=NOT_AN_OPINION_KINDS)
        .exclude(pk__in=taken.values("submission_id"))
        .order_by("sent_at", "created_at")
    )
    for opinion in candidates:
        went = timezone.localdate(opinion.sent_at)
        if (asked is None or went >= asked) and (last or went <= ended):
            return opinion
    return None


def _as_lovable_states(locked: Matter, row: MatterResponseDeadline, *, actor: Any) -> bool:
    """End ``row`` as Lovable's last reading does, where it no longer has that day.

    On a synchronised Teema the deadline is Lovable's. Between the answer and
    its deletion the source may have recorded a send, declined, emptied the day
    or moved it; reopening the old day would then show, until the next night, a
    deadline the source does not have. So the row ends in the words the
    synchronisation itself would write (`lovable_sync._apply_request`), with no
    person as its author. ``False``: Lovable still has this day, or does not own
    it (native, paused, held) — the caller reopens it, and the next night finds
    its own request on its own day.
    """
    from app.legacy_import.lovable_sync_models import (
        DOCUMENT_NOT_YET_AVAILABLE,
        LovableSyncState,
        OpinionOutcome,
        current_opinion_outcomes,
    )
    from app.matters.source_ownership import ownership

    if not ownership(locked).locks("opinion_deadline"):
        return False
    state = LovableSyncState.objects.filter(matter_id=locked.pk).first()
    if state is None or "opinion_deadline" not in state.observed:
        return False
    stated = state.observed["opinion_deadline"]
    said = current_opinion_outcomes([locked.pk]).get(locked.pk)
    row.next_deadline = None
    if said is not None and said.outcome == OpinionOutcome.SENT:
        when = format_estonian_date(said.sent_on) if said.sent_on else ""
        row.outcome = ResponseDeadlineOutcome.ANSWERED
        row.note = f"Lovable'i järgi saadetud {when}. {DOCUMENT_NOT_YET_AVAILABLE}"
    elif said is not None:
        row.outcome = ResponseDeadlineOutcome.NOT_ANSWERING
        row.note = "Lovable'i järgi arvamust ei saadetud («ei saatnud»)."
    elif stated is None:
        row.outcome = ResponseDeadlineOutcome.CANCELLED
        row.note = "Lovable'is arvamuse tähtaeg eemaldati."
    elif str(stated).startswith("?") or date.fromisoformat(stated) == row.deadline:
        return False
    else:
        row.outcome = ResponseDeadlineOutcome.MOVED
        row.note = "Lovable'is muutus arvamuse tähtaeg."
        row.next_deadline = date.fromisoformat(stated)
    row.submission = None
    row.ended_by = None
    row.save(
        update_fields=[
            "outcome",
            "note",
            "next_deadline",
            "submission",
            "ended_by",
            "updated_at",
        ]
    )
    if row.next_deadline is not None:
        _write_field(
            locked=locked,
            matter=locked,
            deadline=row.next_deadline,
            requested_at=row.requested_at,
            actor=actor,
        )
    return True


def end_deadline_left_by_closure(
    *,
    locked: Matter,
    matter: Matter,
    actor: Any,
    provenance: dict[str, Any] | None = None,
) -> None:
    """On reopening: the deadline the file closed with is not current work again.

    Called by the reopening act unless the person carried the deadline forward.
    Closing never answered it, so it ends as `CLOSED`, not as answered. A
    reopening no person made passes its ``provenance`` on.
    """
    if locked.response_deadline is None:
        return
    _end_current(
        locked=locked,
        outcome=ResponseDeadlineOutcome.CLOSED,
        actor=actor,
        provenance=provenance,
    )
    _write_field(
        locked=locked,
        matter=matter,
        deadline=None,
        requested_at=None,
        actor=actor,
        provenance=provenance,
    )


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EndedDeadline:
    """One past `Arvamuse tähtaeg`, as a reader may be shown it."""

    deadline: date
    display: str
    outcome: str
    outcome_label: str
    next_display: str
    note: str
    #: The answering opinion, only when this reader may see it.
    submission: Any
    #: Answered by an opinion that has since been withdrawn, with no words of
    #: the person's own to stand on: the answer needs looking at again.
    needs_review: bool
    ended_at: Any
    #: How many days after the deadline the answer went (live user test L-142):
    #: «9 p hiljem» beside «vastatud». 0 when on time, not answered, or when the
    #: answering opinion is not this reader's to see.
    late_by: int = 0
    #: The answering opinion no longer stands (withdrawn or superseded),
    #: whether or not the answer still needs review (L-257).
    answer_withdrawn: bool = False


#: How the history names an answer given without a document (FUNB-01, r104):
#: an oral answer reads as one, so nobody takes it for a written opinion.
_ANSWER_KIND_LABELS = {
    ResponseAnswerKind.WRITTEN.value: "Vastatud kirjalikult",
    ResponseAnswerKind.ORAL.value: "Vastatud suuliselt",
}


def _outcome_label(row: MatterResponseDeadline) -> str:
    if row.outcome == ResponseDeadlineOutcome.ANSWERED and row.submission_id is None:
        label = _ANSWER_KIND_LABELS.get(row.answer_kind)
        if label:
            return label
    return str(row.get_outcome_display())


def answered_again() -> Any:
    """Whether an opinion sent after the ended row's own answer still stands.

    For a query over `MatterResponseDeadline`. A withdrawn answer asks for a look at
    the deadline; once a corrected opinion has gone out there is nothing left to look at
    (owner, 27.12.2026). Sent on the same moment counts as after: a send recorded by its
    day alone has no order within that day. A fact about the obligation, so it is read
    without the reader's scope, as whether the answer itself stands is.
    """
    from app.submissions.enums import SubmissionStatus
    from app.submissions.models import Submission

    return Exists(
        Submission.objects.filter(
            matter=OuterRef("matter"),
            status=SubmissionStatus.SENT,
            sent_at__gte=OuterRef("submission__sent_at"),
        ).exclude(pk=OuterRef("submission"))
    )


def ended_deadlines(matter: Matter, user: Any) -> list[EndedDeadline]:
    """The Matter's past deadlines, newest first, for one reader."""
    from app.legacy_import.lovable_sync_models import DOCUMENT_NOT_YET_AVAILABLE
    from app.submissions.enums import SubmissionStatus
    from app.submissions.models import Submission

    rows = list(
        MatterResponseDeadline.objects.filter(matter=matter)
        .annotate(answered_again=answered_again())
        .order_by("-ended_at", "-created_at")
    )
    linked = {row.submission_id for row in rows if row.submission_id is not None}
    visible = (
        {
            submission.pk: submission
            # A deleted opinion is named nowhere (owner, 22.12.2026).
            for submission in Submission.objects.visible_to(user)
            .filter(pk__in=linked)
            .exclude(status=SubmissionStatus.REGISTERED_IN_ERROR)
        }
        if linked
        else {}
    )
    # Whether a linked opinion still stands is a fact about the obligation, read
    # without the reader's scope; only *which* opinion is withheld from a reader
    # who may not see it.
    standing = (
        set(
            Submission.objects.filter(pk__in=linked, status=SubmissionStatus.SENT).values_list(
                "pk", flat=True
            )
        )
        if linked
        else set()
    )
    # «Arvamuse dokument pole veel saadaval» was true when the sync wrote it;
    # once an opinion file reaches the Teema by any route (`+ Koja arvamus`, an
    # «Arvamus välja» entry, an import) the sentence is dropped from what is
    # shown, so the rail never contradicts `Koja arvamus` above it (KO 17.12).
    if any(DOCUMENT_NOT_YET_AVAILABLE in row.note for row in rows):
        from app.submissions.opinions import opinion_document_ids

        has_opinion_file = bool(opinion_document_ids(matter, viewer=user))
    else:
        has_opinion_file = False
    ended: list[EndedDeadline] = []
    for row in rows:
        note = row.note
        if has_opinion_file and DOCUMENT_NOT_YET_AVAILABLE in note:
            note = " ".join(note.replace(DOCUMENT_NOT_YET_AVAILABLE, "").split())
        withdrawn = row.submission_id is not None and row.submission_id not in standing
        late_by = 0
        if row.outcome == ResponseDeadlineOutcome.ANSWERED and not withdrawn:
            shown = visible.get(row.submission_id) if row.submission_id else None
            answered = row.answered_on or (
                timezone.localdate(shown.sent_at) if shown is not None and shown.sent_at else None
            )
            if answered is not None and answered > row.deadline:
                late_by = (answered - row.deadline).days
        ended.append(
            EndedDeadline(
                deadline=row.deadline,
                display=format_estonian_date(row.deadline),
                outcome=row.outcome,
                outcome_label=_outcome_label(row),
                next_display=format_estonian_date(row.next_deadline) if row.next_deadline else "",
                note=note,
                submission=visible.get(row.submission_id) if row.submission_id else None,
                # Told only to a reader who may see the opinion: to anybody
                # else a withdrawal would disclose that it existed.
                # Not on a closed Teema: closing it ended the work (L-167).
                # Nor once a corrected opinion has been sent (`answered_again`).
                needs_review=withdrawn
                and not row.answered_again
                and not row.note
                and row.submission_id in visible
                and bool(matter.is_open),
                ended_at=row.ended_at,
                late_by=late_by,
                answer_withdrawn=withdrawn and row.submission_id in visible,
            )
        )
    return ended


def answerable_submissions(matter: Matter, user: Any) -> list[Any]:
    """The sent opinions on this Matter a person may name as an answer."""
    from app.submissions.enums import SubmissionStatus
    from app.submissions.models import Submission

    return list(
        Submission.objects.visible_to(user)
        .filter(matter=matter, status=SubmissionStatus.SENT)
        .prefetch_related("recipients")
        .order_by("-sent_at", "-created_at")
    )


# ---------------------------------------------------------------------------
# One answer, one opinion (owner decision J-05 / audit FUNB-03, r104)
# ---------------------------------------------------------------------------

#: How far apart the note-only answer and the registered letter may lie and
#: still be one act — the reader's own same-act window (docs/adr/0216 §5).
ANSWER_LINK_DAYS = 7

ANSWER_LINK_NOT_OFFERED = "Seda tähtaega ei saa selle arvamusega siduda."
ANSWER_LINK_TOO_FAR = (
    "Arvamus ja vastus on rohkem kui {days} päeva lahus — need on kaks eri vastust, neid ei seota."
)


def _answer_day(row: MatterResponseDeadline) -> date:
    return row.answered_on or timezone.localdate(row.ended_at)


def linkable_answers(matter: Matter) -> list[MatterResponseDeadline]:
    """Requests on this Teema ended «Vastatud» without a document that a newly
    registered `Koja arvamus` may be named as (FUNB-03 alternative 3).

    An ending with no opinion named, not an oral answer (that is no written
    opinion, so a later letter is a letter of its own). The synchronisation's
    own ending («Lovable'i järgi saadetud … Arvamuse dokument pole veel
    saadaval») is one too since the document import of 9.12 (owner decision):
    the letter registered later *is* that send, attached to it rather than
    added beside it. Once it names the opinion it is Juristid's ending
    (`lovable_sync.is_sync_ending` reads the submission). Newest first. No
    visibility of their own: read only for a Teema already found visible,
    like every ended deadline.
    """
    rows = MatterResponseDeadline.objects.filter(
        matter=matter, outcome=ResponseDeadlineOutcome.ANSWERED, submission__isnull=True
    ).exclude(answer_kind=ResponseAnswerKind.ORAL)
    return list(rows.order_by("-ended_at", "-created_at"))


def claimable_answer(matter: Matter, submission: Any) -> MatterResponseDeadline | None:
    """The one linkable ending an imported letter is the send of, or ``None``.

    For the document import (Postipoiss, OneNote): a letter whose day lies
    within `ANSWER_LINK_DAYS` of exactly one ending the reader would offer a
    person. The nearest is not guessed between two: two candidates leave the
    letter unlinked, for a person to name in the form.
    """
    from app.submissions.enums import NOT_AN_OPINION_KINDS, SubmissionStatus

    if (
        submission.status != SubmissionStatus.SENT
        or submission.sent_at is None
        or submission.kind in NOT_AN_OPINION_KINDS
    ):
        return None
    sent_on = timezone.localdate(submission.sent_at)
    near = [
        row
        for row in linkable_answers(matter)
        if abs((sent_on - _answer_day(row)).days) <= ANSWER_LINK_DAYS
    ]
    return near[0] if len(near) == 1 else None


@transaction.atomic
def link_answer_to_opinion(
    *, locked: Matter, answer_id: Any, submission: Any, actor: Any
) -> MatterResponseDeadline:
    """«See arvamus oli vastus tähtajale X» — inside the opinion's own save.

    The person names, at registration, the request they had ended «Vastatud»
    without a document; the request then names this opinion
    (`MatterResponseDeadline.submission`), and the one reader counts the pair
    once: the registered opinion on its own day, carrying the request's
    deadline (`reporting.opinions`, source 1; source 2 drops a row that names a
    submission). Nothing is inferred from dates: the window is a refusal, never
    a match. The caller holds the Matter's lock; the link and its audit row are
    still one unit of their own (a savepoint inside the caller's transaction).
    """
    from app.submissions.enums import NOT_AN_OPINION_KINDS, SubmissionStatus

    row = (
        MatterResponseDeadline.objects.select_for_update()
        .filter(pk=answer_id, matter_id=locked.pk)
        .first()
    )
    if row is None or row.pk not in {item.pk for item in linkable_answers(locked)}:
        raise DomainError(ANSWER_LINK_NOT_OFFERED)
    if (
        submission.matter_id != locked.pk
        or submission.status != SubmissionStatus.SENT
        or submission.sent_at is None
        or submission.kind in NOT_AN_OPINION_KINDS
    ):
        raise DomainError(ANSWER_LINK_NOT_OFFERED)
    if abs((timezone.localdate(submission.sent_at) - _answer_day(row)).days) > ANSWER_LINK_DAYS:
        raise DomainError(ANSWER_LINK_TOO_FAR.format(days=ANSWER_LINK_DAYS))
    row.submission = submission
    row.save(update_fields=["submission", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.RESPONSE_DEADLINE_ANSWER_LINKED,
        matter=locked,
        actor=actor,
        obj=locked,
        summary=f"Arvamuse tähtaeg {format_estonian_date(row.deadline)}: vastus registreeriti "
        "Koja arvamusena",
        payload={"deadline": row.deadline.isoformat(), "answer_kind": row.answer_kind},
    )
    return row
