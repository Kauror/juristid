"""«Vaata üle» — ask the owners of ticked Teemad to look at them (owner, 17.12.2026).

KO: the head of the lawyers ticks Teemad in the register, presses «Vaata üle»,
and each Teema's owner is told and has it on their desk, so the list does not
have to be gone through face to face.

**A reminder the colleague sets for the owner.** Each request is a
`PersonalReminder` for the Teema's owner, due today, with ``requested_by`` set.
So it is in the owner's inbox exactly where their own reminders are: the bell's
number, its panel, `/teavitused/`, the Minu asjad block and the row's «!»
marker, until the owner marks it read (`app.notifications.personal`). Nothing
about the work changes: no `ChangeEvent`, the Teema, its steps and dates are
untouched.

Skipped, and said so: a Teema with no owner, a closed one, one the sender owns
(they need no notice from themselves), and one whose owner already has an
unread «Vaata üle» on it (asking twice adds nothing). **An owner who can no
longer do the work** — an inactive account, or one whose role is no longer
department work (`is_assignable_business_user`) — counts as no owner, the way
the inbox already routes such a Teema's checks to management
(`selectors._unowned`): a request written to an account nobody signs in as
reaches nobody, and the head must not be told it was sent (code QA W1-01).

**The request follows the Teema** (code QA W1-02). It is addressed to whoever
owns the Teema, so a hand-over (`matters.assignment_services.assign_matter`: the header's
Vastutaja and «Anna üle») moves a still-unread request to the new owner
(`follow_owner`). Where the new owner could not be sent one — nobody, an
account that cannot work, the sender themselves, or an owner who already has
one waiting — the stale request is removed instead.

**One unread request per Teema and owner, under the Teema's lock.** Both this
module and `assign_matter` take the Matter row at ``FOR NO KEY UPDATE`` first,
so a double press cannot file two, and a request cannot land on the previous
owner while a hand-over of the same Teema is committing.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from django.db import transaction
from django.utils import timezone

from app.notifications.models import PersonalReminder


@dataclass
class ReviewResult:
    sent: list[Any] = field(default_factory=list)
    already: list[Any] = field(default_factory=list)
    no_owner: list[Any] = field(default_factory=list)
    closed: list[Any] = field(default_factory=list)
    own: list[Any] = field(default_factory=list)

    @property
    def owners(self) -> int:
        return len({matter.owner_id for matter in self.sent})


def _unread_requests(matter: Any) -> Any:
    return PersonalReminder.objects.filter(
        matter=matter, requested_by__isnull=False, event="", read_at__isnull=True
    )


def pending(matter: Any, recipient: Any) -> bool:
    """The owner already has an unread «Vaata üle» on this Teema."""
    return _unread_requests(matter).filter(recipient=recipient).exists()


def _may_receive(owner: Any) -> bool:
    """The owner can still do the work: the same rule as handing work to them."""
    from app.accounts.selectors import is_assignable_business_user

    return is_assignable_business_user(owner)


def _locked(matters: Iterable[Any]) -> list[Any]:
    """The ticked Teemad re-read under their row locks, in the caller's order.

    Locked in primary-key order, so two heads sending overlapping selections
    wait for each other instead of deadlocking. A Teema deleted meanwhile is
    gone from the answer.
    """
    from app.matters.models import Matter

    order = [matter.pk for matter in matters]
    rows = {
        row.pk: row
        for row in Matter.objects.select_for_update(no_key=True, of=("self",))
        .select_related("owner")
        .filter(pk__in=order)
        .order_by("pk")
    }
    return [rows[pk] for pk in order if pk in rows]


@transaction.atomic
def request_review(matters: Iterable[Any], *, actor: Any) -> ReviewResult:
    """One «Vaata üle» per Teema to its owner. The caller has checked the sender's right
    and resolved ``matters`` through the sender's own `visible_to`."""
    today = timezone.localdate()
    result = ReviewResult()
    for matter in _locked(matters):
        if not matter.is_open:
            result.closed.append(matter)
        elif matter.owner_id is None or not _may_receive(matter.owner):
            result.no_owner.append(matter)
        elif matter.owner_id == actor.pk:
            result.own.append(matter)
        elif pending(matter, matter.owner):
            result.already.append(matter)
        else:
            PersonalReminder.objects.create(
                recipient_id=matter.owner_id,
                matter=matter,
                remind_on=today,
                requested_by=actor,
            )
            result.sent.append(matter)
    return result


def follow_owner(*, matter: Any, owner: Any) -> int:
    """Move the Teema's unread «Vaata üle» to its new owner, or remove it.

    Called by `assign_matter` under the Matter lock, after the owner changed.
    Returns how many requests were moved (0 or 1). The newest unread request
    moves; any other unread one is a duplicate of it and goes. Removed rather
    than marked read: nobody read it, and a read row in the previous owner's
    history would say they had.
    """
    stale = _unread_requests(matter).exclude(recipient=owner) if owner else _unread_requests(matter)
    rows = list(stale.order_by("-created_at", "-pk"))
    if not rows:
        return 0
    moving = rows[0]
    if (
        owner is None
        or not _may_receive(owner)
        or moving.requested_by_id == owner.pk
        or pending(matter, owner)
    ):
        PersonalReminder.objects.filter(pk__in=[row.pk for row in rows]).delete()
        return 0
    PersonalReminder.objects.filter(pk__in=[row.pk for row in rows[1:]]).delete()
    PersonalReminder.objects.filter(pk=moving.pk).update(recipient=owner, updated_at=timezone.now())
    return 1
