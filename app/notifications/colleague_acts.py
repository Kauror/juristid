"""What a colleague did on your Teema: «Arvamus registreeritud», «Teema suletud».

Owner, 22.12.2026: the owner of a Teema is told when somebody else registers an
opinion on it or closes it. Not for comments, documents or stage changes, which
would be too many.

A `PersonalReminder` row for the owner, due today, with ``event`` and the
colleague in ``requested_by`` — so it is in every list a reminder is in, and
read like one. It stays with the person who owned the Teema when it happened:
a hand-over does not move it, unlike a «Vaata üle» request.

Silent when nobody did it (the Lovable synchronisation, an importer), when the
owner did it themselves, and when the Teema has no owner who can still work.
Deleting the opinion deletes its notice (owner, the same day: a deleted opinion
leaves no trace).
"""

from __future__ import annotations

from typing import Any

from django.utils import timezone

from app.notifications.enums import ColleagueAct
from app.notifications.models import PersonalReminder


def tell_owner(*, matter: Any, actor: Any, act: ColleagueAct, source_id: Any = None) -> None:
    """One notice for the Teema's present owner about ``actor``'s act."""
    from app.accounts.selectors import is_assignable_business_user

    if getattr(actor, "pk", None) is None or matter.owner_id in (None, actor.pk):
        return
    if not is_assignable_business_user(matter.owner):
        return
    PersonalReminder.objects.create(
        recipient_id=matter.owner_id,
        matter=matter,
        remind_on=timezone.localdate(),
        requested_by=actor,
        event=act,
        source_id=source_id,
    )


def forget_opinion(submission_id: Any) -> None:
    """The opinion was deleted: nothing was registered, so nobody is told it was."""
    PersonalReminder.objects.filter(event=ColleagueAct.OPINION, source_id=submission_id).delete()
