"""Who holds a Teema: `assign_matter`, and the notice its new owner gets.

The rules for all services are at the top of `app/matters/service_support.py`.
"""

from __future__ import annotations

from typing import Any

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.services import record_change_event
from app.core.errors import DomainError
from app.matters.enums import RecordMode
from app.matters.models import (
    Matter,
    MatterAssignmentNotice,
)
from app.matters.source_ownership import refuse_source_owned_change
from app.workflow.enums import ActionStatus
from app.workflow.models import NextAction

# ---------------------------------------------------------------------------
# Ownership, stage and the operational fields
# ---------------------------------------------------------------------------


def _is_human_actor(actor: Any) -> bool:
    """Whether a real, persisted person is performing this operation.

    Not a caller-name heuristic and deliberately not one: ``AnonymousUser``
    answers ``False`` to ``is_authenticated``, an unsaved instance has no ``pk``,
    and a management command that passes no actor at all has nothing here.
    Every other way of asking — inspecting the stack, checking the module the
    call came from — would be a guess that a refactor silently changes.
    """
    return (
        actor is not None
        and getattr(actor, "pk", None) is not None
        and bool(getattr(actor, "is_authenticated", False))
    )


def _deactivate_assignment_notices(*, matter: Matter, at: Any) -> int:
    """Retire every still-active notice about this Matter.

    Called before ownership moves, and it is what stops a stale one being
    offered. Sandra was handed a file at 09:00 and has not looked at it; at
    09:05 it goes to Ireen. Sandra's ``Uus asi`` must not still open a Matter
    that is no longer hers — and the same is true when the owner is cleared and
    the file is on nobody's desk (docs/adr/0051).

    The row is stamped, never deleted: what landed on somebody's desk is a fact
    about that day, and the receipt is the only place it is recorded.
    """
    return MatterAssignmentNotice.objects.filter(
        matter=matter, viewed_at__isnull=True, superseded_at__isnull=True
    ).update(superseded_at=at, updated_at=at)


def _raise_assignment_notice(*, matter: Matter, owner: Any, actor: Any) -> None:
    """Tell the new owner, when a colleague is what put the file there.

    Three conditions, and each excludes a different thing that is not somebody
    handing over work:

    * an owner — an unassigned Matter has nobody to tell;
    * a human actor — the owner backfill, an import and a seeding command all
      materialise ownership without a colleague deciding anything;
    * ``provenance`` absent at the call site, which is how a system operation
      that *does* run under an operator's account says so (``assign_matter``).

    **A fourth condition since QA-022: ``actor is owner`` is excluded.**

    It used not to be, on the argument that «a person returning to Minu asjad
    sees what has arrived, and something they filed themselves an hour ago is
    exactly that». A working session showed what that argument misses: filing
    your own Teema is the ordinary way work starts here, so `UUS ASI` filled up
    with five files the reader had created themselves that morning — and a
    block whose whole job is «look at this, it is new to you» is worth nothing
    once most of it is not.

    `Uus asi` means somebody handed you work. Handing it to yourself is not an
    arrival; you were there when it happened.

    **What still raises one is unchanged**: a colleague assigning the file to
    you, a transfer of ownership to you by somebody else, any assignment whose
    actor is another person. The test is on this single act, not on whether the
    recipient has touched the Matter before — a lawyer who filed a Teema in
    March and is handed it back in September is being handed work, and hears
    about it.
    """
    if owner is None or not _is_human_actor(actor):
        return
    if actor is not None and getattr(actor, "pk", None) == getattr(owner, "pk", None):
        return
    MatterAssignmentNotice.objects.create(matter=matter, recipient=owner, assigned_by=actor)


def _settle_assignment_notice_at_reopening(matter: Matter, *, closed_at: Any) -> int:
    """«Ava uuesti»: a hand-over made while it was closed reads as arriving now (FUNA-07).

    **One from before the closure does not come back** (owner, 22.12.2026): the
    owner had the Teema on their desk until it was closed, so reopening it is no
    new hand-over. It is retired here, unread, where it used to be refreshed.

    A hand-over of a closed Teema raises its notice as ever (docs/adr/0051), and
    the selector keeps it off the desk while the Teema is closed. Reopening puts
    the file back on the desk, so the owner's unread, not superseded notice on
    it is dated at the reopening (owner decision J-14 (d) of 30.11.2026, ADR 0051
    amendment): **refreshed in place, never a second row** — one unread notice per
    Teema and person, as `raise_lovable_handover_notice` keeps it. A reopened
    Teema with no unread notice raises none: who reopens is not handing it over.
    Returns how many rows were refreshed (0 or 1 in practice).
    """
    now = timezone.now()
    if closed_at is not None:
        MatterAssignmentNotice.objects.filter(
            matter=matter,
            created_at__lte=closed_at,
            viewed_at__isnull=True,
            superseded_at__isnull=True,
        ).update(superseded_at=now, updated_at=now)
    owner_id = getattr(matter, "owner_id", None)
    if owner_id is None:
        return 0
    return MatterAssignmentNotice.objects.filter(
        matter=matter,
        recipient_id=owner_id,
        viewed_at__isnull=True,
        superseded_at__isnull=True,
    ).update(created_at=now, updated_at=now)


#: `lovable_sync.PROVENANCE_SOURCE`, named here so the Matter services do not
#: import the synchronisation.
LOVABLE_SYNC_PROVENANCE = "LOVABLE_SYNC"


def raise_lovable_handover_notice(*, matter: Matter, owner: Any, first_owner: bool = False) -> None:
    """«Uus asi» for a hand-over that arrived from Lovable (docs/adr/0051, amendment of 2026-11-19).

    Since r55 a synchronised Teema's owner changes only in Lovable, so the sync
    is how a colleague hands such a Teema over — and the new owner heard nothing
    (QA26-LS-03; owner, 19.11.2026: notify). The same row a colleague's hand-over
    raises, with no person as its sender. A Teema the sync creates for a lawyer
    is a hand-over too. Every other system assignment stays silent.

    ``first_owner``: the Teema had nobody. On a closed archive record that is the
    register's own history being filled in after its import, not a hand-over
    (docs/adr/0051, amendment of 2026-12-31).
    """
    if owner is None or not getattr(owner, "is_active", False):
        return
    if first_owner and not matter.is_open and matter.record_mode == RecordMode.ARCHIVE:
        return
    # One unread notice per Teema and person: the night that creates a Teema
    # also converges it, and that write names the same owner again.
    if MatterAssignmentNotice.objects.filter(
        matter=matter, recipient=owner, viewed_at__isnull=True, superseded_at__isnull=True
    ).exists():
        return
    MatterAssignmentNotice.objects.create(matter=matter, recipient=owner, assigned_by=None)


@transaction.atomic
def acknowledge_assignment_notice(*, notice: MatterAssignmentNotice, actor: Any) -> bool:
    """Mark one notice read, because its recipient opened it from the block.

    Deliberately not reachable from an ordinary Matter GET. "Viewed" here means
    *this person acted on this notice*, and it has to, because self-assignment
    is a supported case: creating a Matter and naming yourself the owner
    redirects you straight into it, and if merely rendering that page counted as
    acknowledgement the block would clear itself before it was ever seen
    (docs/adr/0051).

    One conditional UPDATE, so a double submit is idempotent rather than a
    second stamp, and returns whether this call was the one that set it.

    ``superseded_at`` is in that condition as well as in the route's own lookup,
    and not as a duplicate of it. The route refuses a stale form; this refuses
    to stamp a retired row at all, whoever asks. A notice that stopped being
    active because the file changed hands has already reached its terminal
    state, and recording that somebody *viewed* it afterwards would conflate the
    two reasons a receipt closes — which is the one thing the two columns exist
    to keep apart (docs/adr/0051).
    """
    if notice.recipient_id != getattr(actor, "pk", None):
        raise DomainError("Teavitus kuulub teisele inimesele.")
    now = timezone.now()
    updated = MatterAssignmentNotice.objects.filter(
        pk=notice.pk,
        recipient=actor,
        viewed_at__isnull=True,
        superseded_at__isnull=True,
    ).update(viewed_at=now, updated_at=now)
    return bool(updated)


#: What an owner change that arrived after the Matter was deleted is told.
ASSIGNMENT_ON_DELETED_MATTER = "Teemat ei ole enam olemas, seega ei saa sellele vastutajat määrata."
#: A person without `work.assign` asking to change a Teema's Vastutaja
#: (docs/adr/0145 §3).
ASSIGNMENT_NOT_PERMITTED = "Sul ei ole õigust teema vastutajat määrata ega muuta."
#: A person handing a Teema to somebody current work may not be given to — a
#: switched-off account, an administrator, a reader (docs/adr/0145 §3,
#: `accounts.selectors.is_assignable_business_user`).
ASSIGNMENT_RECIPIENT_NOT_ASSIGNABLE = (
    "Valitud inimene ei ole osakonna aktiivne töötaja, seega ei saa talle teemat anda."
)


@transaction.atomic
def assign_matter(
    *, matter: Matter, owner: Any, actor: Any = None, provenance: dict[str, Any] | None = None
) -> Matter:
    """Give the Matter an owner, or hand it to someone else.

    ``provenance`` is for the assignments no colleague made: the owner backfill
    derives ownership from imported register cells, and the event has to say so
    — which era, which row, and by which resolution rule — or a reader months
    later cannot tell an attested mapping from an inference. It is merged into
    the change-event payload rather than kept in a second table, because this
    *is* the assignment event and one record is easier to trust than two
    (Stage-2F brief 9).

    It is also the one boundary «Uus asi» reads. An assignment carrying
    ``provenance`` was made by an operation and not by a colleague, so it
    retires the previous owner's notice without raising a new one; an assignment
    a person performed does both. The early return below is what makes a no-op
    POST — the same owner submitted again — produce no second notice, because
    nothing was assigned (docs/adr/0051).

    **The Matter is locked first, and everything is read from the locked row**
    (ENG-075). This was the one Matter write that did not start with the Matter
    lock: it retired notices and then saved, while `delete_matter` locks the
    Matter and then deletes the notices — the opposite order, so the two could
    deadlock, or a stale assignment committed after the deletion and left an
    owner, a live notice and a MATTER_ASSIGNED event on a tombstone. Now the
    Matter row is taken at `FOR NO KEY UPDATE` before anything else, a deleted
    one is refused, and the audit's `from` is the owner the row holds under the
    lock rather than the one the request started with.

    **A closed Matter may still change hands.** That has always been allowed —
    correcting who owned a finished file is ordinary — so this refuses only a
    deleted Matter, never a closed one.
    """
    locked = Matter.all_objects.select_for_update(no_key=True).get(pk=matter.pk)
    if locked.deleted_at is not None:
        raise DomainError(ASSIGNMENT_ON_DELETED_MATTER)
    previous = locked.owner
    # The caller's instance learns the current owner either way, so a no-op
    # answer does not leave it believing in an owner the row no longer has.
    matter.owner = previous
    if previous == owner:
        return matter
    # Lovable's on a synchronised Teema (audit 2026-11-11 TL-01).
    refuse_source_owned_change(matter, "owner", actor=actor)
    # A colleague changing who answers for a file needs `work.assign` — both
    # lawyer roles by default, withdrawable per person (docs/adr/0145 §3). Asked
    # here as well as at every route, so no view can be the one that forgot.
    # An operation's assignment carries `provenance` and no person's authority,
    # and the owner backfill is the one caller that sends it.
    if provenance is None and getattr(actor, "pk", None) is not None:
        from app.core.authorization import may_assign_work

        if not may_assign_work(actor):
            raise DomainError(ASSIGNMENT_NOT_PERMITTED)
        # **And to somebody work may be given to.** Every person-facing route
        # already narrows its choices (`assignable_including` in the forms,
        # `_is_assignable` in the MCP operation), so this refuses nothing those
        # offer; it is the same rule asked once more where the write happens, so
        # a future caller cannot be the one that forgot. Clearing the owner stays
        # allowed, and the current owner never reaches here (the no-op return
        # above). An operation's assignment — the Lovable sync, the pilot, the
        # owner backfill, each sending `provenance` — keeps its own rules: the
        # sync resolves names to assignable people itself (`OwnerResolver`,
        # `NOT_ASSIGNABLE`), and an import may record a historical owner.
        if owner is not None:
            from app.accounts.selectors import is_assignable_business_user

            if not is_assignable_business_user(owner):
                raise DomainError(ASSIGNMENT_RECIPIENT_NOT_ASSIGNABLE)

    # Before the column moves, and inside this transaction: whatever the
    # previous owner was still holding unread is about a state that is ending.
    _deactivate_assignment_notices(matter=matter, at=timezone.now())

    matter.owner = owner
    matter.save(update_fields=["owner", "updated_at"])

    # A still-unread «Vaata üle» is addressed to whoever owns the Teema: it
    # goes to the new owner, or is removed where nobody could take it (code QA
    # W1-02). Under the Matter lock taken above, like `request_review`.
    from app.notifications.review_requests import follow_owner

    follow_owner(matter=matter, owner=owner)

    # The open next step follows the file, when it was following the file.
    #
    # `set_next_action` defaults `responsible` to the Matter's owner, so an
    # action nobody named a person for is the *owner's* action. Handing the
    # Matter over used to leave that action pointing at the previous owner: the
    # new owner opened `Minu töö` and their own file's next step was not there,
    # while somebody who no longer owns it still had it in their queue. That is
    # the "TEEN with a future date does not show up" report.
    #
    # Only when the responsible person *is* the previous owner. Somebody
    # deliberately made responsible for one step on a colleague's file stays
    # responsible — reassigning that would be the system overruling a decision
    # a person made (Teema QA §4).
    #
    # And on the **first** assignment, the step nobody holds. A step written on
    # an unowned Matter is stored with no responsible person — there is no owner
    # for `set_next_action` to fall back to, and `responsible_for_new_work`
    # deliberately stores nobody rather than inventing somebody (docs/adr/0036
    # §5). The Uus teema «Koostan arvamuse» step is the common case. It is the
    # same default arriving late: had the owner existed when the step was
    # written, the step would have been theirs. Left behind, it sat on nobody's
    # Minu asjad while Osakond counted it against the new owner (ENG-023).
    #
    # Nothing here takes a step a person holds: a named colleague keeps it on
    # the first assignment exactly as on every later one. A step nobody holds on
    # a file that *already had* an owner is not adopted — no write path produces
    # that shape any more, and whether a later hand-over should repair one left
    # from before this rule is not decided here.
    #
    # Read under the Matter lock taken above. Every NextAction writer takes the
    # Matter first (`set_next_action`, `_lock_for_transition`), so the step
    # cannot be replaced or finished between this read and the save below.
    follows_the_file = (
        Q(responsible=previous) if previous is not None else Q(responsible__isnull=True)
    )
    # The current step and every planned one that follows the file move
    # together: a planned step is the owner's default too (docs/adr/0143).
    moved = None
    for following in NextAction.objects.filter(
        follows_the_file,
        matter=matter,
        status__in=(ActionStatus.OPEN, ActionStatus.PLANNED),
    ).order_by("pk"):
        following.responsible = owner
        following.save(update_fields=["responsible", "updated_at"])
        if following.status == ActionStatus.OPEN:
            moved = following

    record_change_event(
        event_type=ChangeEventType.MATTER_ASSIGNED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary=getattr(owner, "display_name", "") or "",
        payload={
            "from_name": getattr(previous, "display_name", None),
            "to_name": getattr(owner, "display_name", None),
            # Stable ids beside the readable names (docs/adr/0223 §6): a name
            # changes with a rename; the id does not. ``None`` is nobody.
            "previous_owner_id": str(previous.pk) if previous is not None else None,
            "new_owner_id": str(owner.pk) if owner is not None else None,
            # Named in the payload rather than raised as a second event: one
            # thing happened — the file changed hands — and the step going with
            # it is part of that, not a separate decision somebody made.
            "next_action_moved": str(moved.pk) if moved is not None else None,
            **(provenance or {}),
        },
    )

    # Only a colleague's decision reaches somebody's desk. `provenance` is
    # present exactly when no colleague made this one — the owner backfill
    # derives ownership from imported register cells — and a queue of «uus asi»
    # rows for work materialised by a batch is noise rather than news.
    if provenance is None:
        _raise_assignment_notice(matter=matter, owner=owner, actor=actor)
    elif provenance.get("provenance_source") == LOVABLE_SYNC_PROVENANCE:
        raise_lovable_handover_notice(matter=matter, owner=owner, first_owner=previous is None)
    return matter
