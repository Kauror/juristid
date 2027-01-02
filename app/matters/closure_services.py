"""Closing a Teema, reopening it, and the continuation from one Teema to the next;
and `change_stage` and `stage_transition`, because a `Hetkeseis` may close the
Teema it is set on.

The move itself is in `app/matters/stage_services.py`. The rules for all
services are at the top of `app/matters/service_support.py`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from django.db import OperationalError, transaction
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.services import record_change_event
from app.core.errors import DomainError
from app.matters.assignment_services import (
    _settle_assignment_notice_at_reopening,
)
from app.matters.continuations import forget_continuation_history
from app.matters.engagement_services import (
    close_open_feedback_waits_for_closure,
)
from app.matters.enums import (
    RecordMode,
    StageEpisodeOrigin,
)
from app.matters.locks import (
    lock_matter_for_write,
    lock_matters_in_order,
)
from app.matters.models import (
    Matter,
    MatterStageEpisode,
)
from app.matters.source_ownership import refuse_source_owned_change
from app.matters.stage_services import (
    StageMove,
    _move_locked_stage,
    _move_stage,
    current_stage_episode,
    ensure_current_stage_episode,
)
from app.matters.website_overview_services import (
    cancel_planned_website_overviews_for_closure,
)
from app.workflow.enums import Disposition
from app.workflow.services import (
    end_open_action_for_closure,
)
from app.workflow.stage_flow import TERMINAL_DISPOSITIONS
from app.workflow.stage_flow import is_terminal as is_terminal_stage


def close_matter_for_terminal_stage(
    *, matter: Matter, actor: Any = None, follow_ups_confirmed: bool | str = False
) -> bool:
    """Close an open Matter whose `Hetkeseis` ends it. Returns whether it closed.

    «Jõustunud» closes with `COMPLETED` and «Rohkem ei tegele» with
    `MONITORING_STOPPED` (`app.workflow.stage_flow.TERMINAL_DISPOSITIONS`),
    through `close_matter` and nothing beside it: the open step is cancelled,
    planned write-ups and feedback waits end, and `MATTER_CLOSED` is written —
    in the period that stage began, so `Teema käik` reads the closure under
    «Jõustunud» rather than under the stage before it (docs/adr/0131 §10).
    """
    key = getattr(matter.stage, "key", None)
    if key is None or not is_terminal_stage(key) or not matter.is_open:
        return False
    closed = close_matter(
        matter=matter,
        disposition=TERMINAL_DISPOSITIONS[key],
        actor=actor,
        stage_episode=current_stage_episode(matter),
        follow_ups_confirmed=follow_ups_confirmed,
    )
    for name in ("is_open", "disposition", "disposition_reason", "closed_at", "closed_by"):
        setattr(matter, name, getattr(closed, name))
    return True


@contextmanager
def stage_transition(
    *,
    matter: Matter,
    stage: Any,
    actor: Any = None,
    origin: str = StageEpisodeOrigin.RECORDED,
    follow_ups_confirmed: bool | str = False,
    provenance: dict[str, Any] | None = None,
) -> Iterator[StageMove]:
    """Move `Hetkeseis`, let the caller record the act, then close if the stage ends the Matter.

    **The one way `Matter.stage` changes** (docs/adr/0131 §6). The period ends
    and begins and the event is written on entry; whatever the caller writes
    inside the block belongs to the period that was current before the move,
    because that is the period the work was done in; and a stage that ends the
    Matter closes it on the way out, in the same transaction, so a closure never
    precedes the act it was recorded with — the order the superseded composer's
    closure kept too. A refusal anywhere inside rolls back all of it.

    Only on an open Matter, unless the stage is the one it already holds
    (`_move_stage`, RULE-03): a closed file's stage moves through
    `reopen_matter_into_stage`.

    ``follow_ups_confirmed`` is the person's answer to «this file still has a
    Koja arvamuse järelkontroll — close anyway?», passed on to `close_matter`,
    which asks it under the Matter's lock (docs/adr/0146 §8).
    """
    with transaction.atomic():
        move = _move_stage(
            matter=matter, stage=stage, actor=actor, origin=origin, provenance=provenance
        )
        yield move
        if move.closes:
            close_matter_for_terminal_stage(
                matter=matter, actor=actor, follow_ups_confirmed=follow_ups_confirmed
            )


@transaction.atomic
def change_stage(
    *,
    matter: Matter,
    stage: Any,
    actor: Any = None,
    origin: str = StageEpisodeOrigin.RECORDED,
    follow_ups_confirmed: bool | str = False,
    provenance: dict[str, Any] | None = None,
) -> Matter:
    """Record where the external process now stands, as a new `Hetkeseis` period.

    `stage_transition` with nothing recorded inside it — the shape every
    surface that only moves the stage uses: `Muuda teemat` and the header's own
    control.

    **Superseded in part on 2026-10-02 by docs/adr/0131 §10.** This used to
    say that a stage change says nothing about whether Koda is finished, and
    that `jõustunud` never closes the file. Two stages now do: «Jõustunud» and
    «Rohkem ei tegele» close an open Matter in the same transaction, and
    «Jõustumise ootel» still does not. Every other stage is exactly what it
    was — where the external process stands.

    A closed Matter refuses a move here with `CLOSED_MATTER_STAGE_REFUSAL`;
    its stage is chosen again in `Ava uuesti` (RULE-03).

    ``provenance`` is for a move no colleague made — the Lovable
    synchronisation's — and rides on `MATTER_STAGE_CHANGED` (docs/adr/0213
    §10.9). A person's move passes none.
    """
    with stage_transition(
        matter=matter,
        stage=stage,
        actor=actor,
        origin=origin,
        follow_ups_confirmed=follow_ups_confirmed,
        provenance=provenance,
    ):
        pass
    return matter


def end_live_work_for_closure(
    *,
    matter: Matter,
    actor: Any = None,
    provenance: dict[str, Any] | None = None,
) -> None:
    """End what a Matter owes only while it is active work. Every closure owes it (ENG-006).

    Three obligations exist because a Matter is current work, and none of them
    survives it stopping being current:

    * **the open `Järgmiseks` step**, cancelled — a closed Matter must not keep
      sitting in somebody's work list (`end_open_action_for_closure`);
    * **every planned `Kodulehe ülevaade / uudis`**, cancelled — a file does not
      go on owing the website a summary nobody may publish any more
      (docs/adr/0081 §5);
    * **every open `Kaasamine` feedback wait**, closed — nobody can record the
      answers any more (docs/adr/0086 §7).

    None of them *blocks* the closure; each is ended in the caller's transaction
    and under its lock, so the file either stops being current with all three
    ended or does not stop at all.

    **One place, and every path that makes a Matter inactive calls it.** It used
    to be three calls inside `close_matter` alone, so the register's retirement
    and the historical default — which change the same lifecycle without a
    person closing anything — left the step, the planned write-up and the wait
    owed on a closed file: shown there, cancellable nowhere (both cancel paths
    refuse a closed Matter), and back in somebody's queue the day the register
    re-activated it.

    **It writes no lifecycle event.** Each obligation records the event its own
    operation records — `NEXT_ACTION_CANCELLED`, `WEBSITE_OVERVIEW_CANCELLED`,
    `ENGAGEMENT_FEEDBACK_CLOSED` — and the *cause* is the caller's to record:
    `MATTER_CLOSED` for a person closing it, `MATTER_REGISTER_CUTOVER_RETIRED`
    for the final register, `MATTER_HISTORICAL_CUTOVER_CLOSED` for the historical
    default. Nothing here invents a disposition, a closing person or a time.

    **Repeatable.** Each helper selects only what is still live, under its own
    row locks, so a second call — a re-run cutover, a repeated refresh — finds
    nothing and writes nothing. The caller holds the Matter's row lock, taken
    first, which is the order `close_matter` has always used.

    ``provenance`` — a closure no person made, the Lovable synchronisation's
    (docs/adr/0213 §10.9) — rides nested on each of the three events, so the
    cancelled step, overview and wait each name the run that ended them.
    """
    end_open_action_for_closure(matter=matter, actor=actor, provenance=provenance)
    cancel_planned_website_overviews_for_closure(matter=matter, actor=actor, provenance=provenance)
    close_open_feedback_waits_for_closure(matter=matter, actor=actor, provenance=provenance)


@transaction.atomic
def close_matter(
    *,
    matter: Matter,
    disposition: str,
    actor: Any = None,
    reason: str = "",
    successor: Matter | None = None,
    stage_episode: MatterStageEpisode | None = None,
    follow_ups_confirmed: bool | str = False,
    provenance: dict[str, Any] | None = None,
) -> Matter:
    """Stop active work on the Matter, for a stated reason (`_close_matter`)."""
    return _close_matter(
        matter=matter,
        disposition=disposition,
        actor=actor,
        reason=reason,
        successor=successor,
        stage_episode=stage_episode,
        follow_ups_confirmed=follow_ups_confirmed,
        provenance=provenance,
        successor_from_source=False,
        released=False,
    )


def _close_matter(
    *,
    matter: Matter,
    disposition: str,
    actor: Any,
    reason: str,
    successor: Matter | None,
    stage_episode: MatterStageEpisode | None,
    follow_ups_confirmed: bool | str,
    provenance: dict[str, Any] | None,
    successor_from_source: bool,
    released: bool = False,
) -> Matter:
    """Stop active work on the Matter, for a stated reason.

    ``successor_from_source`` is internal: only `close_matter_from_source`
    passes it, for a successor the source states (a release's actor asserts
    no relationship of their own, so the anti-oracle read is not theirs to
    pass). `close_matter` — every person-facing caller — never sets it.

    **The ordinary way here is a `Hetkeseis` that ends the Matter**
    (`close_matter_for_terminal_stage`, docs/adr/0131 §10–§11), which passes
    ``stage_episode`` — the period that stage began — so `MATTER_CLOSED` reads
    under it. Every other caller leaves it alone and the closure is written in
    whatever period is current, like any other write.

    Closure answers "why is Koda no longer working on this", which is a
    different question from where the external process stands. An act can enter
    into force with the file still open, and a file can close while the
    procedure continues elsewhere.

    ``successor`` is the `Järglane`: the Matter this one's work continues under.
    Accepted only with ``Disposition.SUPERSEDED``, because that is the one
    closure reason that asserts a continuation — attaching a successor to
    "Algataja loobus" would record a claim nobody made. It is a real
    relationship rather than a sentence in ``reason``, so "what became of this
    file" is a question a query can answer (Teema redesign §16).

    **And required with it** (ENG-065, HAF-04). «Work continues under another
    Matter» naming none is the claim the composer refuses to make by leaving the
    choice out (`CLOSURE_CHOICES`); stating the rule only there left every other
    caller able to make it. The successor must be another Matter, not deleted,
    and one the person closing can read — a closure may not assert a
    relationship with a file its author cannot see, and the refusal names it no
    more than a missing one. `DUPLICATE` asks for nothing: no decision ties a
    duplicate to a successor, and this does not invent one.

    **A planned or current `Koja arvamuse järelkontroll` needs confirming**
    (docs/adr/0146 §8). Closure is never forbidden, but it ends the checks —
    each cancelled with «Teema suleti» and kept with its opinion — so a Matter
    that has one closes only with ``follow_ups_confirmed``. Asked here, under
    the lock, against what the database holds now: a form drawn before a check
    existed cannot close past it.
    """
    if disposition not in Disposition.values:
        raise DomainError(f"Tundmatu lõpetamise põhjus {disposition!r}.")
    if disposition == Disposition.SUPERSEDED and successor is None:
        raise DomainError(SUPERSEDED_NEEDS_A_SUCCESSOR)
    if successor is not None:
        if disposition != Disposition.SUPERSEDED:
            raise DomainError("Järglase saab määrata ainult siis, kui töö jätkub teise teema all.")
        if successor.pk == matter.pk:
            raise DomainError("Teema ei saa jätkuda iseenda all.")
    # Whether a synchronised Teema is open, and what it continues under, is
    # Lovable's (audit 2026-11-11 TL-01): «Lõpeta teema» would be undone at
    # night and its `Järglane` dropped.
    #
    # `refuse_source_owned_change(matter, "close", actor=actor)`, spelled out so
    # the one ownership read also says whether a closing hold freed it (TL-02,
    # rehearsal 2 D1): a Teema the sync does not own pays nothing more.
    from app.matters import source_ownership
    from app.matters.source_ownership import NOT_OWNED, SourceOwnedRefusal, ownership

    # The guard's own person test, read through the module so a test that lifts
    # it (`divergence_from_before_the_lock`) lifts this check too.
    own = ownership(matter) if source_ownership._is_person(actor) else NOT_OWNED
    if own.locks("close"):
        raise SourceOwnedRefusal("close")

    # The same row set_next_action locks, in the same order. Whichever
    # transaction reaches the Matter row first wins: a closure that lands first
    # makes the other call refuse, and a next action that lands first is
    # cancelled by the closure. Neither ordering can leave a closed Matter
    # carrying an open instruction (docs/adr/0011).
    #
    # **`FOR NO KEY UPDATE`, not `FOR UPDATE`** (ENG-027). The save below fires
    # the Matter's search refresh, which takes the rebuild gate's shared side;
    # a rebuild holds that gate exclusively and, at its COMMIT, needs
    # `FOR KEY SHARE` on this row for the `SearchDocument` it re-inserted.
    # `FOR UPDATE` blocks that, the closure then waits for the gate, and
    # PostgreSQL kills one of the two. The weaker mode still conflicts with
    # itself and with `FOR UPDATE`, so two closures, a closure and a reopen, and
    # a closure and a business write still take turns (app/matters/locks.py).
    if successor is None:
        locked = lock_matter_for_write(matter.pk)
    else:
        # **Both Matters, in the global order** (ENG-073). A `Järglane` is a
        # live pointer at another Matter, and `delete_matter` refuses to delete
        # a Matter something points at — but it decides that under the lock of
        # the Matter being deleted. Locking only this one let a deletion of the
        # successor and this closure each pass their check and both commit,
        # leaving a closed file whose continuation is a tombstone. With the
        # successor locked too, one of them waits for the other, and the
        # successor is re-read here after any deletion that won.
        #
        # **And the successor's own forward chain** (QA-03). Two closures that
        # would together close a cycle — `a -> b`, `c -> d`, then `b -> c` beside
        # `d -> a` — lock disjoint pairs, so each could walk a chain the other
        # had not committed yet. The chain is read once without locks and taken
        # with the pair in the same global order; the cycle walk below re-reads
        # it on the locked rows, so whichever closure waited sees the other's
        # edge.
        rows = lock_matters_in_order(
            matter.pk, successor.pk, *_forward_chain_ids(successor.pk, stop=matter.pk)
        )
        locked = rows[matter.pk]
        callers_successor = successor
        successor = rows[successor.pk]
        if locked.deleted_at is not None:
            raise Matter.DoesNotExist(matter.pk)
        if successor.deleted_at is not None:
            raise DomainError(SUCCESSOR_DELETED_REFUSAL)
        if (
            actor is not None
            and not successor_from_source
            and not Matter.objects.visible_to(actor).filter(pk=successor.pk).exists()
        ):
            # The same sentence as a deleted one: a refusal that said «you may
            # not see that file» would confirm the file exists (anti-oracle).
            raise DomainError(SUCCESSOR_DELETED_REFUSAL)
    if not locked.is_open:
        raise DomainError("Teema on juba suletud.")
    if successor is not None:
        _refuse_continuation_cycle(locked, successor, rows)
    from app.matters.closure_work import live_work_at_closure
    from app.workflow.follow_ups import refuse_unconfirmed_closure

    # Bound to the work the person was shown: a digest that no longer matches
    # what is live now is refused with the renewed warning (docs/adr/0152 §7).
    refuse_unconfirmed_closure(locked, confirmed=follow_ups_confirmed)
    # Whether this closure is one Lovable itself asked for (TL-02, rehearsal 2
    # D1 and its review): a release (`close_matter_from_source`), or a person
    # closing while the newest reading holds a closure Lovable states — any
    # closing stage hold (`lovable_closure_hold.CLOSING_STAGE_HOLDS`), which is
    # what freed «Lõpeta teema» (E11). Then ending Lovable's current step is
    # part of the closure. Read while the Teema is still open; the hold is the
    # newest reading's decision, which the night records without this lock.
    sanctioned = released
    if not sanctioned and own.active and "close" in own.held:
        from app.legacy_import.lovable_closure_hold import closing_hold_stands

        sanctioned = closing_hold_stands(locked)
    if sanctioned:
        # What the hold kept waiting follows the stored reading before the
        # Teema closes (rehearsal 2 follow-up D2/D3): the opinion request's
        # date, and the stage — moved as an import while still open, since a
        # closed Teema stays in the period it was closed in (ADR 0131).
        from app.legacy_import.lovable_closure_hold import converge_held_fields

        source_stage, held_provenance = converge_held_fields(locked, provenance=provenance)
        if source_stage is not None:
            _move_stage(
                matter=locked,
                stage=source_stage,
                actor=None,
                origin=StageEpisodeOrigin.IMPORTED,
                provenance=held_provenance,
            )
            stage_episode = current_stage_episode(locked)
    # What this closure ends, by id, for its own record below — read under the
    # lock, before anything is ended.
    ending = live_work_at_closure(locked)

    matter = locked
    matter.is_open = False
    matter.disposition = disposition
    matter.disposition_reason = reason
    matter.closed_at = timezone.now()
    matter.closed_by = actor
    matter.superseded_by = successor
    matter.save(
        update_fields=[
            "is_open",
            "disposition",
            "disposition_reason",
            "closed_at",
            "closed_by",
            "superseded_by",
            "updated_at",
        ]
    )
    if successor is not None:
        # The successor's earlier history just gained a stage: a history the
        # caller's instance memoised before this write must not be answered from
        # again in the same request (QA-10 memo; independent review, E).
        forget_continuation_history(successor)
        forget_continuation_history(callers_successor)

    # The step, the planned write-ups and the feedback waits end here, in this
    # transaction and under this lock — the same helper every other path that
    # makes a Matter inactive calls (ENG-006).
    if sanctioned:
        # A closure Lovable asked for and Juristid held (TL-02, rehearsal 2 D1):
        # ending Lovable's current step is part of it, not a person's edit.
        from app.workflow.services import _ending_for_lovable_closure

        with _ending_for_lovable_closure(matter.pk):
            end_live_work_for_closure(matter=matter, actor=actor, provenance=provenance)
    else:
        end_live_work_for_closure(matter=matter, actor=actor, provenance=provenance)

    episode_binding: dict[str, Any] = {}
    if stage_episode is not None:
        episode_binding["stage_episode"] = stage_episode
    record_change_event(
        event_type=ChangeEventType.MATTER_CLOSED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary=reason[:200],
        payload={
            "disposition": disposition,
            # **The whole explanation**, where `summary` keeps 200 characters
            # (docs/adr/0131, amendment of 2026-10-25). `disposition_reason` is
            # cleared by `reopen_matter`, so this is what `Teema käik` reads it
            # back from for as long as the closure is history.
            "reason": reason,
            "successor": str(successor.pk) if successor is not None else None,
            # **What this one closure ended**, by id (QA-WORKFLOW-02, docs/adr/0152
            # §7): each row still writes its own cancellation event, and this is
            # the key that reads them back as one act. Ids only, never words.
            "ended": {
                "actions": list(ending.action_ids),
                "overviews": list(ending.overview_ids),
                "waits": list(ending.wait_ids),
            },
            # Who closed it when no person did: the Lovable synchronisation's
            # run, source reference and version (`close_matter_from_source`).
            # Nested, so it can never shadow a key above.
            **({"provenance": provenance} if provenance else {}),
        },
        **episode_binding,
    )
    if not provenance:
        from app.notifications.colleague_acts import tell_owner
        from app.notifications.enums import ColleagueAct

        tell_owner(matter=matter, actor=actor, act=ColleagueAct.CLOSED)
    return matter


@transaction.atomic
def close_matter_from_source(
    *,
    matter: Matter,
    disposition: str,
    stage: Any = None,
    successor: Matter | None = None,
    reason: str = "",
    provenance: dict[str, Any] | None = None,
    released_by: Any = None,
    confirmed: bool | str = False,
) -> Matter:
    """Close a Matter because its source of record says the work ended (docs/adr/0213 §10).

    The Lovable synchronisation's one closing act: Lovable is authoritative for
    the register (owner brief 2026-11-11), so «jõustunud», «rohkem ei tegele» and
    a structured stage link to a successor close the Teema without a second
    business decision. Nothing here chooses a reason — the caller passes the one
    the source states. What it ends is only what the source owns — the current
    step, cancelled (never completed) with its own event — because any
    Juristid-only work holds it (below); so no person's confirmation is asked
    of it (``follow_ups_confirmed=True``), except on a release.

    ``stage`` — the stage the source names, moved first, as an import
    (`StageEpisodeOrigin.IMPORTED`), **without** the terminal stage's own closure,
    which would pick `TERMINAL_DISPOSITIONS`' reason and could not name a
    successor; then `close_matter` writes `MATTER_CLOSED` in the period that
    stage began, with ``provenance`` on the event. ``None`` keeps the stage.
    One transaction: a refusal anywhere leaves the Matter open and its periods
    as they were.

    **Juristid-only work holds it** (TL-02, owner decision 12.11.2026,
    docs/adr/0213 §10.13). A closure from the source ends only what the source
    owns — the current step. While a planned Tegevus, a «Koja arvamuse
    järelkontroll», a planned «Kodulehe ülevaade» or an open Kaasamine wait is
    live (`closure_work.juristid_only_work`), it is refused under the Matter's
    lock with `SourceClosureHeld`, whatever the caller planned before: nothing
    moves, nothing is ended. The synchronisation reads that as its
    ``LOCAL_WORK_AT_CLOSURE`` hold.

    The one way past it is a **release**: ``released_by`` — the person who
    explicitly releases the hold, checked here as well as by its caller
    (`lovable_closure_hold.refuse_release`: the owner or a verified technical
    administrator, only while the synchronisation writes; review P3-3, no
    caller-passed bypass) — with ``confirmed``, the digest of exactly the work they were shown
    (docs/adr/0152 §7). Work that changed since is refused with the renewed
    counts. A release closes with that person as the actor: `MATTER_CLOSED`
    and every cancellation it causes name them, beside the run's provenance.
    """
    from app.matters.closure_work import SourceClosureHeld, juristid_only_work

    person = None
    if released_by is not None:
        # Only `lovable_closure_hold.release_closure_hold` passes a releaser; it
        # has read the standing hold, and so is this read again below (under
        # the lock), so no caller can release a closure nothing holds.
        from app.legacy_import.lovable_closure_hold import refuse_release

        refuse_release(released_by, matter)
        person = getattr(released_by, "user", released_by)

    # The Matter's lock first, as every closure takes it (`close_matter`), so the
    # stage move and the closure see one committed row (review P3-9).
    locked = lock_matter_for_write(matter.pk)
    if not locked.is_open:
        raise DomainError("Teema on juba suletud.")
    if person is not None:
        from app.legacy_import.lovable_closure_hold import HOLD_CLEARED, hold_of

        if hold_of(locked) is None:
            raise DomainError(HOLD_CLEARED)
    work = juristid_only_work(locked)
    if not work.is_empty:
        if released_by is None or confirmed is True or not confirmed:
            raise SourceClosureHeld(work)
        if str(confirmed).strip() != work.digest:
            raise SourceClosureHeld(work, stale=True)
    if stage is not None:
        _move_stage(
            matter=locked,
            stage=stage,
            actor=None,
            origin=StageEpisodeOrigin.IMPORTED,
            provenance=provenance,
        )
    closed = _close_matter(
        matter=locked,
        disposition=disposition,
        actor=person,
        reason=reason,
        successor=successor,
        stage_episode=current_stage_episode(locked),
        follow_ups_confirmed=True,
        provenance=provenance,
        # The successor is the source's statement, not the releasing person's
        # claim (the anti-oracle refusal is about a person asserting one).
        successor_from_source=True,
        released=person is not None,
    )
    for name in (
        "is_open",
        "disposition",
        "disposition_reason",
        "closed_at",
        "closed_by",
        "superseded_by",
        "stage",
    ):
        setattr(matter, name, getattr(closed, name))
    return closed


@transaction.atomic
def change_closure_from_source(
    *,
    matter: Matter,
    disposition: str,
    successor: Matter | None = None,
    reason: str = "",
    provenance: dict[str, Any] | None = None,
) -> Matter:
    """A closed Matter's closure reason (and successor) set to what its source of
    record states (docs/adr/0213 §10, owner decision 11.11: Lovable wins).

    Not a reopening and a new closure: the closing moment and person stay as
    they were, nothing live exists to end, and one `MATTER_CLOSURE_REASON_CHANGED`
    event records the reason and successor before and after, with the run's
    ``provenance``. The same rules as `close_matter`: a successor only with
    SUPERSEDED and required by it, never the Matter itself, never a deleted one,
    never one whose chain leads back here."""
    if disposition not in Disposition.values:
        raise DomainError(f"Tundmatu lõpetamise põhjus {disposition!r}.")
    if disposition == Disposition.SUPERSEDED and successor is None:
        raise DomainError(SUPERSEDED_NEEDS_A_SUCCESSOR)
    if successor is not None and disposition != Disposition.SUPERSEDED:
        raise DomainError("Järglase saab määrata ainult siis, kui töö jätkub teise teema all.")
    if successor is not None and successor.pk == matter.pk:
        raise DomainError("Teema ei saa jätkuda iseenda all.")
    if successor is None:
        locked = lock_matter_for_write(matter.pk)
    else:
        rows = lock_matters_in_order(
            matter.pk, successor.pk, *_forward_chain_ids(successor.pk, stop=matter.pk)
        )
        locked = rows[matter.pk]
        successor = rows[successor.pk]
        if successor.deleted_at is not None:
            raise DomainError(SUCCESSOR_DELETED_REFUSAL)
        _refuse_continuation_cycle(locked, successor, rows)
    if locked.deleted_at is not None:
        # A tombstone takes no closure, as `close_matter` refuses one.
        raise Matter.DoesNotExist(matter.pk)
    if locked.is_open:
        raise DomainError("Avatud teema lõpetamise põhjust ei muudeta; teema tuleb sulgeda.")
    old_successor = locked.superseded_by
    before = {
        "disposition": locked.disposition,
        "successor": str(locked.superseded_by_id) if locked.superseded_by_id else None,
    }
    locked.disposition = disposition
    locked.disposition_reason = reason
    locked.superseded_by = successor
    locked.save(update_fields=["disposition", "disposition_reason", "superseded_by", "updated_at"])
    # Every Matter whose earlier history this changes forgets what it memoised:
    # the new successor gained a stage, an old one lost it (as `close_matter`
    # and `reopen_matter` do).
    if successor is not None:
        forget_continuation_history(successor)
    if old_successor is not None and (successor is None or old_successor.pk != successor.pk):
        forget_continuation_history(old_successor)
    # The summary names the two reasons and never the successor, and
    # `Kõik muudatused` names a successor only after asking `visible_to`
    # (LK-01). The payload is not so careful: its `reason` keeps the source's
    # words, which may name the successor, and the admin's ChangeEvent page
    # shows payloads raw — as `disposition_reason` and `MATTER_CLOSED` do. That
    # is latent while everybody who reads the predecessor in the application may
    # read every Teema (docs/adr/0181), and listed as such in docs/adr/0213
    # §10.12. The MCP connections, which do leave `Piiratud` out (docs/adr/0282),
    # print neither.
    from app.workflow.enums import closure_reason_label

    record_change_event(
        event_type=ChangeEventType.MATTER_CLOSURE_REASON_CHANGED,
        matter=locked,
        actor=None,
        obj=locked,
        summary=(
            f"{closure_reason_label(before['disposition'] or '') or 'põhjuseta'} → "
            f"{closure_reason_label(disposition) or 'põhjuseta'}"
        )[:200],
        payload={
            "from": before,
            "to": {
                "disposition": disposition,
                "successor": str(successor.pk) if successor else None,
            },
            "reason": reason,
            **({"provenance": provenance} if provenance else {}),
        },
    )
    for name in ("disposition", "disposition_reason", "superseded_by"):
        setattr(matter, name, getattr(locked, name))
    return locked


#: What `Jätkub teise teema all` naming no Matter is told (ENG-065).
SUPERSEDED_NEEDS_A_SUCCESSOR = "Kui töö jätkub teise teema all, vali teema, mille all see jätkub."

#: What a closure is told when its successor already continues — directly or
#: through later stages — as the Matter being closed (QA-03).
CONTINUATION_CYCLE_REFUSAL = (
    "Valitud järglase jätkuahel viib tagasi selle teemani. "
    "Vali teine järglane või sulge teema ilma selleta."
)

#: What a closure is told when the successor's forward chain is longer than the
#: check walks. No real chain comes near it; refusing is the safe answer.
CONTINUATION_CHAIN_TOO_LONG_REFUSAL = (
    "Valitud järglase jätkuahel on kontrollimiseks liiga pikk. "
    "Vali teine järglane või sulge teema ilma selleta."
)

#: What a closure is told when the successor's chain changed between the read
#: that chose which rows to lock and the locks themselves (another closure ran
#: at the same moment). Nothing has been written; trying again reads it afresh.
CONTINUATION_CHAIN_CHANGED_REFUSAL = (
    "Valitud järglase jätkuahel muutus samal ajal. Proovi uuesti või sulge teema ilma järglaseta."
)

#: How many forward steps the cycle check follows from a proposed successor.
#: Real chains are two or three stages; the read-side walks stop at
#: `app.matters.continuations.MAX_HOPS` (12).
CYCLE_CHECK_HOPS = 200


def _forward_chain_ids(start: Any, *, stop: Any) -> list[Any]:
    """The ids after `start` along `superseded_by`, read without locks.

    Only to know which rows `close_matter` must lock with the pair; the answer
    is decided by `_refuse_continuation_cycle` on the locked rows. Stops at
    `stop` (the Matter being closed), at a row met twice and at the bound.
    """
    found: list[Any] = []
    seen = {start}
    current = start
    for _ in range(CYCLE_CHECK_HOPS):
        following = (
            Matter.all_objects.filter(pk=current).values_list("superseded_by", flat=True).first()
        )
        if following is None or following in seen:
            break
        found.append(following)
        if following == stop:
            break
        seen.add(following)
        current = following
    return found


def _lock_now_or_refuse(pk: Any) -> Matter:
    """Lock one more chain step without waiting, or refuse the closure (E-1)."""
    try:
        with (
            transaction.atomic()
        ):  # a savepoint: a refused lock leaves the outer transaction usable
            return Matter.all_objects.select_for_update(no_key=True, nowait=True).get(pk=pk)
    except OperationalError as exc:
        raise DomainError(CONTINUATION_CHAIN_CHANGED_REFUSAL) from exc


def _refuse_continuation_cycle(
    closing: Matter, successor: Matter, locked: dict[Any, Matter]
) -> None:
    """Refuse a `Järglane` whose own forward chain leads back to `closing` (QA-03).

    Walked on the rows `close_matter` holds `FOR NO KEY UPDATE`, every
    direction-relevant column as it is under the lock. A step that was not in
    the chain read before locking — it changed while this closure waited — is
    locked late only with `NOWAIT`: a lock *waited for* outside the global
    ascending order can deadlock a legitimate closure against an ordered writer
    (independent review E-1), while one taken at once cannot. A free row is locked
    and the walk goes on; a row somebody else holds refuses the closure with
    `CONTINUATION_CHAIN_CHANGED_REFUSAL`. Nothing has been written either way,
    and trying again reads the new chain and locks it in order.

    Unscoped on purpose: a cycle through a stage the closing person may not
    read is still a cycle, and the refusal names no stage. A loop elsewhere in
    the data that does not pass through `closing` is not this closure's to
    refuse; the walk stops where it first meets a row twice.
    """
    seen = {successor.pk}
    step = successor
    for _ in range(CYCLE_CHECK_HOPS):
        following = step.superseded_by_id
        if following is None:
            return
        if following == closing.pk:
            raise DomainError(CONTINUATION_CYCLE_REFUSAL)
        if following in seen:
            return
        seen.add(following)
        held = locked.get(uuid.UUID(str(following)))
        step = held if held is not None else _lock_now_or_refuse(following)
    raise DomainError(CONTINUATION_CHAIN_TOO_LONG_REFUSAL)


#: What a closure naming a successor that has since been deleted is told.
SUCCESSOR_DELETED_REFUSAL = (
    "Järglaseks valitud teemat ei ole enam olemas. "
    "Vali järglane uuesti või sulge teema ilma selleta."
)


#: What reopening without a real stage is told (docs/adr/0131 §12).
REOPEN_NEEDS_A_STAGE = "Vali hetkeseis, millega teema uuesti avatakse."

#: What reopening into a stage that would close it again is told.
REOPEN_INTO_TERMINAL_STAGE = (
    "Teemat ei saa avada hetkeseisuga, mis selle kohe uuesti lõpetaks. Vali muu hetkeseis."
)


@transaction.atomic
def reopen_matter_into_stage(
    *,
    matter: Matter,
    stage: Any,
    actor: Any = None,
    keep_response_deadline: bool = False,
    origin: str = StageEpisodeOrigin.RECORDED,
    provenance: dict[str, Any] | None = None,
) -> Matter:
    """«Ava uuesti» — a closed Matter becomes current work again, in a stage the person names.

    **One act, so the file is never open while still reading «Jõustunud».** The
    stage moves first, while the Matter is still closed — the terminal period
    ends and a new one begins — and then the closure is cleared through
    `reopen_matter`, whose `MATTER_REOPENED` is written in the new period. A
    refusal anywhere leaves the Matter closed and its periods as they were
    (docs/adr/0131 §12).

    **The terminal period is history and stays exactly as it was**, ended at
    this moment like any period the next one follows. A reopened file that later
    reaches «Jõustunud» again has two «Jõustunud» periods.

    Refused: no stage (`Määramata` is not a period), and a stage that ends a
    Matter. Reopening into the stage the file already holds — a file closed
    before `Hetkeseis` could close it — continues that stage's period rather
    than splitting it, because nothing moved.

    **When no person reopens it** — the Lovable synchronisation putting back
    what Lovable says (docs/adr/0213 §10.4) — the caller passes ``provenance``,
    which rides on every event this writes (the stage move, an ended deadline,
    `MATTER_REOPENED`), and ``origin=IMPORTED``, the origin of every other stage
    period the synchronisation begins: `RECORDED` is a person's.
    """
    if stage is None:
        raise DomainError(REOPEN_NEEDS_A_STAGE)
    if is_terminal_stage(getattr(stage, "key", None)):
        raise DomainError(REOPEN_INTO_TERMINAL_STAGE)
    locked = lock_matter_for_write(matter.pk)
    if locked.is_open:
        raise DomainError("Teema on juba avatud.")
    # Lovable's lifecycle on a synchronised Teema (audit 2026-11-11 TL-01).
    refuse_source_owned_change(locked, "reopen", actor=actor)
    # A closure-hold release must not leave «Ava uuesti» freed until the next
    # night (TL-02, review P3-2): the hold's E11 freeing ends with the closure.
    from app.legacy_import.lovable_closure_hold import refuse_reopen_after_release

    refuse_reopen_after_release(locked, actor=actor)

    # Directly on the row locked above, past `_move_stage`'s closed-file
    # refusal: this is the one act that moves a closed file's stage, and it
    # reopens the file in the same transaction (RULE-03).
    move = _move_locked_stage(
        locked=locked,
        matter=matter,
        stage=stage,
        actor=actor,
        origin=origin,
        provenance=provenance,
    )
    episode = move.incoming if move.moved else ensure_current_stage_episode(matter=matter)
    if not keep_response_deadline:
        # Closing answered nothing, and reopening does not make the deadline the
        # file closed with current work again unless the person says so: it ends
        # as «lõppes teema sulgemisega» and stays in its history.
        from app.matters.response_deadlines import end_deadline_left_by_closure

        end_deadline_left_by_closure(
            locked=locked, matter=matter, actor=actor, provenance=provenance
        )
    return reopen_matter(matter=matter, actor=actor, stage_episode=episode, provenance=provenance)


@transaction.atomic
def reopen_matter(
    *,
    matter: Matter,
    actor: Any = None,
    reason: str = "",
    stage_episode: MatterStageEpisode | None = None,
    provenance: dict[str, Any] | None = None,
) -> Matter:
    """Make a closed Matter current work again.

    **A person reopens through `reopen_matter_into_stage`**, which names the
    stage the file is reopened in (docs/adr/0131 §12). What calls this directly
    is the register's own reactivation, which moves no stage; a Matter that
    held its stage from before periods existed is given its current period here,
    so an active file holding a stage always has one.

    The row is locked and re-read before the question is answered, exactly as
    `close_matter` does on the way in. Reading ``matter.is_open`` off the
    instance the caller arrived with answers a question about a moment that
    has passed: two tabs both showing the closed banner, both pressing «Ava
    uuesti…», would both find their copy closed and both record that the
    Matter was reopened — one act, two `MATTER_REOPENED` events, and an audit
    trail that cannot say which of them happened. Whichever transaction takes
    the row first reopens; the other is told «Teema on juba avatud.» and
    writes nothing.

    `no_key=True` for the reason `app/matters/locks.py` gives: this transaction
    goes on to insert a `ChangeEvent` that references the Matter, and the mode
    conflicts with itself, so a concurrent `close_matter` — which takes the same
    row at the same strength since ENG-027 — cannot interleave with it.

    ``provenance`` names the run of a reopening no person made (the Lovable
    synchronisation, docs/adr/0213 §10.9); the event carries it nested, and a
    person's reopening carries no payload, as before.
    """
    locked = lock_matter_for_write(matter.pk)
    if locked.is_open:
        raise DomainError("Teema on juba avatud.")
    # Lovable's lifecycle on a synchronised Teema (audit 2026-11-11 TL-01).
    refuse_source_owned_change(locked, "reopen", actor=actor)
    # A closure-hold release must not leave «Ava uuesti» freed until the next
    # night (TL-02, review P3-2): the hold's E11 freeing ends with the closure.
    from app.legacy_import.lovable_closure_hold import refuse_reopen_after_release

    refuse_reopen_after_release(locked, actor=actor)

    # Written through the instance the caller passed, as it always was. The
    # row is this transaction's whichever Python object the UPDATE goes
    # through, and the callers that reopen and then keep reading their own
    # instance — the register cutover reactivating an archive record among
    # them — must see the fields they just changed.
    matter.is_open = True
    matter.disposition = ""
    matter.disposition_reason = ""
    matter.closed_at = None
    matter.closed_by = None
    # The successor goes with the closure that asserted it. A reopened Matter
    # is current work again, and "this continues under 2026_14" is a statement
    # about a file that has stopped — leaving it behind would have the register
    # claiming both at once.
    matter.superseded_by = None
    if matter.is_made_from_onenote_page:
        # A OneNote page's archive Teema is ordinary work from here on, on every
        # list and in every figure, and stays so when closed again (docs/adr/0285).
        matter.record_mode = RecordMode.FULL
    matter.save(
        update_fields=[
            "is_open",
            "record_mode",
            "disposition",
            "disposition_reason",
            "closed_at",
            "closed_by",
            "superseded_by",
            "updated_at",
        ]
    )

    _settle_assignment_notice_at_reopening(matter, closed_at=locked.closed_at)

    if stage_episode is None:
        stage_episode = ensure_current_stage_episode(matter=matter)
    record_change_event(
        event_type=ChangeEventType.MATTER_REOPENED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary=reason[:200],
        stage_episode=stage_episode,
        payload={"provenance": provenance} if provenance else None,
    )
    return matter
