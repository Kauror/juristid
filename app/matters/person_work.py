"""The person workspace, and the one private thing on it.

`/inimesed/<id>/asjad/` is the same page as Minu asjad, read about somebody
else. It exists because clicking a colleague on the department page used to open the
register filtered by owner, and a register row answers "what is this Matter",
not "what is on this person's desk" (design handoff, Minu asjad §A).

Two rules this module exists to hold, and neither is a matter of taste.

**The gate is the one that already exists.** Self, or the department head, and
otherwise **404** rather than 403 — the convention `department_views` and
`get_visible_matter` already follow, because a 403 confirms the page is there
and that somebody else may read it. No new entitlement is created: a department
head can already see this work on Osakond and in the register.

**The scratchpad is not part of the workspace at all.** It is fetched by the
*self* view only, written only through an endpoint that reads `request.user`,
and there is no parameter anywhere in this module that can name whose notes to
load. The manager's response does not hide the block — it does not contain it
(01-EHITUSJUHIS §3.5, §8; 03-BACKEND §2).

`Uus asi` is the second thing that rule now covers. A person's queue of
newly-assigned Matters is personal workflow state in exactly the sense the desk
pad is: it says what somebody has not got round to looking at yet. It is read
here by the same self-only signature, and it is absent from a department head's
view of a colleague's page rather than hidden in it (docs/adr/0051).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.db.models import QuerySet

from app.accounts.models import User
from app.accounts.selectors import department_workers
from app.core.authorization import may_view_department_management
from app.core.errors import DomainError
from app.matters.models import Matter, MatterAssignmentNotice, PersonalScratchpad

#: How much a person may keep on the desk pad. Generous, and a bound: an
#: unbounded text field behind an autosave is a way to fill a table by holding
#: a key down.
SCRATCHPAD_MAX_LENGTH = 20_000


def may_open_person_work(user: Any, subject: Any) -> bool:
    """Self, or whoever holds the department management view — by default the
    department head, and nobody else (docs/adr/0145 §3).

    `is_staff` is deliberately absent: technical administration is not business
    access, and this page is a colleague's whole queue (AGENTS.md).
    """
    if user is None or getattr(user, "pk", None) is None:
        return False
    if getattr(subject, "pk", None) == user.pk:
        return True
    # The `department.view_management` capability: the department head by
    # default, and whoever an administrator lends the view to (docs/adr/0145).
    return may_view_department_management(user)


def resolve_subject(raw_id: Any) -> User | None:
    """Whose desk this is, by id and never by name.

    Former colleagues resolve. A person who has left but still owns open work
    is exactly who a department head needs to look at, and taking their page
    away would take that work off every screen (design handoff, Minu asjad §I).
    """
    return User.objects.filter(pk=raw_id).first()


def switcher_people() -> QuerySet[User]:
    """Who the ‹ ▾ › control walks through.

    `department_workers()` — active caseworkers, ordered by display name, which
    is the order the Osakond team table is in. Walking the two lists must
    feel like walking one list, so they are one query rather than two orderings
    that agree today (docs/adr/0036; `01-EHITUSJUHIS` §9.1 leaves the choice
    open and this is the prototype's answer).

    A former colleague is deliberately not in it: their page still opens by URL,
    but a switcher that offers people who have left is a switcher that grows
    forever.
    """
    return department_workers()


@dataclass(frozen=True)
class Switcher:
    """The person control: who is shown, who is either side, and who is who."""

    current: User
    people: list[User]
    previous: User | None
    following: User | None


def build_switcher(subject: User) -> Switcher:
    people = list(switcher_people())
    ids = [person.pk for person in people]
    if subject.pk in ids:
        index = ids.index(subject.pk)
        previous = people[index - 1] if index > 0 else people[-1] if len(people) > 1 else None
        following = people[(index + 1) % len(people)] if len(people) > 1 else None
    else:
        # A former colleague, reached by URL. The list still walks the active
        # people; there is simply no position to step from.
        previous = following = None
    return Switcher(current=subject, people=people, previous=previous, following=following)


# ---------------------------------------------------------------------------
# Märkmed
# ---------------------------------------------------------------------------


#: What the reader is told when their autosave was refused. The same sentence
#: shape the per-Matter note uses, about the surface they are on.
SCRATCHPAD_CONFLICT = "Märkmeid on muudetud teises aknas. Sinu muudatust ei salvestatud."


def scratchpad_for(user: Any) -> PersonalScratchpad | None:
    """This person's own notepad, or nothing if they have never written one.

    Takes a user, not an id, and is called with `request.user` in exactly one
    place. There is no lookup here that a URL could reach.
    """
    if user is None or getattr(user, "pk", None) is None:
        return None
    return PersonalScratchpad.objects.filter(user=user).first()


class ScratchpadConflict(DomainError):
    """The desk pad changed elsewhere between rendering this box and saving it.

    The sibling of :class:`app.matters.matter_edit_services.PersonalNoteConflict`, for the
    same reason and with the same rule: the same person in two tabs, and an
    autosave that must not overwrite a version it never saw. Carries the row as
    it now stands, because a conflict a person cannot see the other side of is a
    conflict they cannot resolve.
    """

    def __init__(self, current: PersonalScratchpad | None) -> None:
        super().__init__(SCRATCHPAD_CONFLICT)
        self.current = current


def scratchpad_revision(row: PersonalScratchpad | None) -> str:
    """Which version of the desk pad a rendered box was filled from.

    `updated_at`, for the reasons `personal_note_revision` gives: `auto_now` sets
    it on every write, PostgreSQL keeps it to the microsecond, and it needs no
    column of its own. A pad that has never been written has no version.
    """
    return row.updated_at.isoformat() if row is not None else ""


def save_scratchpad(
    user: Any, body: str, *, expected_revision: str | None = None
) -> PersonalScratchpad:
    """Write the signed-in person's own notepad. There is no other signature.

    Deliberately not `save_scratchpad(subject, body)`. A subject parameter is
    all it would take to turn an autosave endpoint into a way to write into
    somebody else's private notes, so the parameter does not exist — the
    refusal is structural rather than a check that could be edited out
    (03-BACKEND §2).

    **Optimistic concurrency**, exactly as the per-Matter note has it: a save
    whose ``expected_revision`` is not the stored one writes nothing and raises
    :class:`ScratchpadConflict`. Minu asjad is the page most likely to be open in
    a second tab all day, which makes this pad the most exposed of the two, and
    it files no history either — so a silent overwrite left nothing anywhere to
    recover from (adversarial QA 2026-09-12, QA-09).
    """
    text = (body or "")[:SCRATCHPAD_MAX_LENGTH]
    with transaction.atomic():
        # `no_key=True`, as everywhere in this codebase: a plain `FOR UPDATE` on
        # a row other transactions reference by foreign key is how both of its
        # deadlock cycles were built (app/matters/locks.py).
        locked = PersonalScratchpad.objects.select_for_update(no_key=True).filter(user=user).first()
        if expected_revision is not None and scratchpad_revision(locked) != expected_revision:
            raise ScratchpadConflict(locked)
        if locked is None:
            return PersonalScratchpad.objects.create(user=user, body=text)
        locked.body = text
        locked.save(update_fields=["body", "updated_at"])
        return locked


# ---------------------------------------------------------------------------
# Uus asi
# ---------------------------------------------------------------------------


def unread_assignment_notices(user: Any) -> list[MatterAssignmentNotice]:
    """This person's still-unread hand-overs, newest first.

    Takes a user, not an id, and is called with `request.user` in exactly one
    place — the same shape `scratchpad_for` has, and for the same reason: there
    is no signature here that a URL could use to ask for somebody else's queue.

    Five conditions, and none of them is redundant:

    * ``recipient=user`` — the receipt is personal;
    * not viewed — acknowledged from the block itself, and nowhere else;
    * not superseded — the file was handed on, or taken off every desk, while
      this notice sat unread (``app/matters/assignment_services.py``);
    * ``visible_to(user)`` — **ownership is not authorization**. A Matter
      restricted after it was assigned must not have its title printed here,
      and asking the Matter's own gate is the only way to know that;
    * still owned by this person and still open — a notice is an answer to
      "what landed on my desk", and neither a file somebody else now holds nor
      a closed one is on it.

    One query. `matter` is joined rather than followed per row, because the
    template prints its title and a rail block is not a place to spend twenty
    queries (docs/adr/0051).
    """
    return list(unread_assignment_notice_queryset(user))


def unread_assignment_notice_queryset(user: Any) -> QuerySet[MatterAssignmentNotice]:
    """:func:`unread_assignment_notices` as a queryset, so the bell can count it.

    The one statement of the five conditions above; the unified inbox
    (`app.notifications.inbox`, docs/adr/0198) lists and counts it from here.
    """
    if user is None or getattr(user, "pk", None) is None:
        return MatterAssignmentNotice.objects.none()
    visible = Matter.objects.visible_to(user).filter(owner=user, is_open=True)
    return (
        MatterAssignmentNotice.objects.filter(
            recipient=user,
            viewed_at__isnull=True,
            superseded_at__isnull=True,
            matter__in=visible,
        )
        .select_related("matter")
        .order_by("-created_at")
    )
