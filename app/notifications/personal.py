"""«Lisa meeldetuletus» — a person's own reminder on a Teema (owner, 2026-11-16).

`PersonalReminder` is presentation state of the signed-in account, like a read
receipt (`app.notifications.acknowledgement`): set, read, unread and removed
by its own person only, through CSRF POSTs that name a row and take the person
from the session. No business service is called and no `ChangeEvent` written.

* **Upcoming** — set for a later day: listed on `/teavitused/`, where it can be
  removed.
* **Unread** — its day has come and the person has not read it: in the inbox
  (the bell's number, the panel, the Minu asjad block, the row's «!»).
* **Read** — the history, findable like every other notice
  (`app.notifications.feed`).

A colleague's «Vaata üle» is a row of the same kind, set for the owner with
``requested_by`` (`app.notifications.review_requests`, owner 17.12.2026); from
then on it is the owner's, read and removed like their own. So is what a
colleague did on the owner's Teema (``event``, `app.notifications.colleague_acts`).

Every list starts from the person's own rows on Teemad they may still see, so
a Teema deleted or otherwise gone from view takes its reminders out of every list.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from django.db.models import Q, QuerySet
from django.utils import timezone

from app.core.authorization import may_read_business_content
from app.core.errors import DomainError
from app.notifications.models import PersonalReminder

#: Longest note, the model's own limit.
NOTE_MAX = 200


def _reader(user: Any) -> bool:
    return (
        bool(getattr(user, "is_authenticated", False))
        and getattr(user, "pk", None) is not None
        and may_read_business_content(user)
    )


def _visible_matters(user: Any) -> QuerySet[Any]:
    from app.matters.models import Matter

    return Matter.objects.visible_to(user)


def own(user: Any) -> QuerySet[PersonalReminder]:
    """The person's own reminders on Teemad they may still see."""
    if not _reader(user):
        return PersonalReminder.objects.none()
    return PersonalReminder.objects.filter(
        recipient=user, matter__in=_visible_matters(user)
    ).select_related("requested_by")


def due_unread(user: Any, today: date) -> QuerySet[PersonalReminder]:
    """Awaiting the person now: the day has come and they have not read it.

    Only on a Teema still open: closing it ended the work the reminder was
    about (live user test L-276). The row stays, in the history once read. What a
    colleague did is news on a closed Teema too: closing it is one of the acts.
    """
    return own(user).filter(
        Q(matter__is_open=True) | ~Q(event=""), remind_on__lte=today, read_at__isnull=True
    )


def upcoming(user: Any, today: date) -> QuerySet[PersonalReminder]:
    """Set for a later day, soonest first; on open Teemad only (L-276)."""
    return own(user).filter(remind_on__gt=today, matter__is_open=True).order_by("remind_on", "id")


def history(user: Any, unread: set[Any]) -> QuerySet[PersonalReminder]:
    """Read ones, for the panel's and the page's history."""
    return own(user).filter(read_at__isnull=False).exclude(pk__in=unread)


def own_row(user: Any, pk: Any) -> PersonalReminder | None:
    """The person's own reminder ``pk`` on a Teema they may see, or ``None`` (a 404)."""
    return own(user).filter(pk=pk).select_related("matter").first()


def arrived_at(row: PersonalReminder) -> datetime:
    """When it last became unread: its day's Tallinn midnight, or a later write."""
    midnight = timezone.make_aware(datetime.combine(row.remind_on, datetime.min.time()))
    return max(midnight, row.updated_at)


def create(*, user: Any, matter: Any, remind_on: date, note: str, today: date) -> PersonalReminder:
    """Set a reminder for ``user`` on ``matter``.

    Refused for a past day, a Teema the person may not see, or a closed one:
    no list shows a waiting reminder there (`upcoming`, `due_unread`).
    """
    from app.matters.locks import CLOSED_MATTER_REFUSAL

    if not _reader(user) or not _visible_matters(user).filter(pk=matter.pk).exists():
        raise DomainError("Teemat ei leitud.")
    if not matter.is_open:
        raise DomainError(CLOSED_MATTER_REFUSAL)
    if remind_on < today:
        raise DomainError("Meeldetuletuse kuupäev ei saa olla minevikus.")
    return PersonalReminder.objects.create(
        recipient=user, matter=matter, remind_on=remind_on, note=note.strip()[:NOTE_MAX]
    )


def is_own(row: PersonalReminder) -> bool:
    """The person's own «Lisa meeldetuletus»: theirs to change, not a colleague's news."""
    return row.requested_by_id is None and not row.event


def change(row: PersonalReminder, *, remind_on: date, note: str, today: date) -> None:
    """«Muuda» on the person's own reminder: another day, another note.

    A new day is a new occasion, so a read one is awaiting them again from it;
    a corrected note alone leaves the read state. A past day is refused unless
    it is the day the reminder already had, and so is any new day on a closed
    Teema, where it would wait unseen.
    """
    from app.matters.locks import CLOSED_MATTER_REFUSAL

    if not is_own(row):
        raise DomainError("Seda teavitust ei saa muuta.")
    if remind_on != row.remind_on and not row.matter.is_open:
        raise DomainError(CLOSED_MATTER_REFUSAL)
    if remind_on < today and remind_on != row.remind_on:
        raise DomainError("Meeldetuletuse kuupäev ei saa olla minevikus.")
    values: dict[str, Any] = {"note": note.strip()[:NOTE_MAX], "updated_at": timezone.now()}
    if remind_on != row.remind_on:
        values |= {"remind_on": remind_on, "read_at": None}
    PersonalReminder.objects.filter(pk=row.pk).update(**values)


def mark_read(row: PersonalReminder) -> bool:
    """«Märgi loetuks». A repeat is a no-op."""
    if row.read_at is not None:
        return False
    now = timezone.now()
    return bool(
        PersonalReminder.objects.filter(pk=row.pk, read_at__isnull=True).update(
            read_at=now, updated_at=now
        )
    )


def mark_unread(row: PersonalReminder) -> bool:
    """«Märgi lugemata»: back in the inbox. Only a read one whose day has come."""
    if row.read_at is None or row.remind_on > timezone.localdate():
        return False
    now = timezone.now()
    return bool(
        PersonalReminder.objects.filter(pk=row.pk, read_at__isnull=False).update(
            read_at=None, updated_at=now
        )
    )


def remove(row: PersonalReminder) -> None:
    """«Kustuta» on a reminder, whatever its day or state: the person's own row, gone."""
    PersonalReminder.objects.filter(pk=row.pk).delete()
