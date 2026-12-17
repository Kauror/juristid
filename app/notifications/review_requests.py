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
unread «Vaata üle» on it (asking twice adds nothing).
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


def pending(matter: Any, recipient: Any) -> bool:
    """The owner already has an unread «Vaata üle» on this Teema."""
    return PersonalReminder.objects.filter(
        matter=matter,
        recipient=recipient,
        requested_by__isnull=False,
        read_at__isnull=True,
    ).exists()


@transaction.atomic
def request_review(matters: Iterable[Any], *, actor: Any) -> ReviewResult:
    """One «Vaata üle» per Teema to its owner. The caller has checked the sender's right
    and resolved ``matters`` through the sender's own `visible_to`."""
    today = timezone.localdate()
    result = ReviewResult()
    for matter in matters:
        if not matter.is_open:
            result.closed.append(matter)
        elif matter.owner_id is None:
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
