"""An `Entry` on a Teema: adding one and correcting it.

The rules for all services are at the top of `app/matters/service_support.py`.
"""

from __future__ import annotations

import datetime
from typing import Any

from django.db import transaction
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.services import record_change_event
from app.core.enums import validate_visibility_override
from app.core.errors import DomainError
from app.core.richtext import excerpt, is_empty, sanitize_entry_html
from app.matters.entry_enums import EntryKind
from app.matters.models import (
    Entry,
    EntryRevision,
    Matter,
)
from app.matters.service_support import (
    ENTRY_URL_ONLY_FOR_OTHER,
    normalize_entry_url,
)

# ---------------------------------------------------------------------------
# Entries and the unified composer
# ---------------------------------------------------------------------------


@transaction.atomic
def add_entry(
    *,
    matter: Matter,
    body: str,
    author: Any = None,
    kind: str = EntryKind.NOTE,
    occurred_at: Any = None,
    organisation: Any = None,
    visibility_override: str = "",
    url: str = "",
) -> Entry:
    """Record one piece of professional chronology.

    The body is sanitised here rather than in the view, so there is no caller
    that can store authored markup which has not been through the allowlist.
    ``url`` is the optional link a `+ Lisa · Muu` entry points at, normalised
    by the shared web-address rule (`normalize_entry_url`); every other caller
    leaves it empty.
    """
    if kind not in EntryKind.values:
        raise DomainError(f"Tundmatu sissekande liik {kind!r}.")
    try:
        validate_visibility_override(visibility_override)
    except ValueError as error:
        raise DomainError(str(error)) from error

    clean_body = sanitize_entry_html(body)
    if is_empty(clean_body):
        raise DomainError("Sissekanne vajab sisu.")

    clean_url = normalize_entry_url(url)
    if clean_url and kind != EntryKind.OTHER:
        raise DomainError(ENTRY_URL_ONLY_FOR_OTHER)

    entry = Entry.objects.create(
        matter=matter,
        author=author,
        kind=kind,
        occurred_at=occurred_at or timezone.now(),
        body=clean_body,
        organisation=organisation,
        visibility_override=visibility_override,
        url=clean_url,
    )

    record_change_event(
        event_type=ChangeEventType.ENTRY_ADDED,
        matter=matter,
        actor=author,
        obj=entry,
        summary=excerpt(clean_body, 200),
        payload={"kind": kind},
    )
    return entry


#: What a stale correction is told, in one place because a view, a template and
#: a test all have to agree about it.
ENTRY_EDIT_CONFLICT = "Sissekannet on vahepeal mujal muudetud."
#: QA-04 (R4-01): what a date correction answers.
ENTRY_DATE_NOT_CORRECTABLE = "Selle sissekande kuupäeva ei saa muuta."
ENTRY_DATE_AHEAD = "Toimumise kuupäev ei saa olla tulevikus."


class EntryEditConflict(DomainError):
    """The entry changed elsewhere between rendering this form and saving it.

    Carries the row as it now stands, because a conflict a person cannot see
    the other side of is a conflict they cannot resolve — the same reasoning,
    and deliberately the same shape, as :class:`PersonalNoteConflict`.
    """

    def __init__(self, current: Entry) -> None:
        super().__init__(ENTRY_EDIT_CONFLICT)
        self.current = current


def entry_revision_token(entry: Entry) -> str:
    """Which version of an entry a rendered edit form was filled from.

    ``updated_at``, rather than a column of its own — the token
    `personal_note_revision` uses, for the same reasons. It is set by
    `auto_now` on every write, PostgreSQL stores it to the microsecond so two
    saves cannot share one, and having it costs no migration.

    ``edit_count`` would not do. A correction reverted and re-applied would
    return it to a value a stale form is still holding, and the form would then
    be accepted as current when it is two writes behind.
    """
    return entry.updated_at.isoformat()


@transaction.atomic
def edit_entry(
    *,
    entry: Entry,
    body: str,
    actor: Any = None,
    expected_revision: str | None = None,
    url: str | None = None,
    occurred_on: datetime.date | None = None,
) -> Entry:
    """Change an entry's text, keeping what it said before.

    **QA-04 (R4-01): and the business date of a `Kohtumine` or a `Muu`.**
    ``occurred_on`` is the day it happened, for the two kinds dated by the day a
    person stated (`DAY_DATED_ENTRY_KINDS`); ``None`` says nothing about it. A
    changed day is kept like a changed word: the revision holds the earlier
    `occurred_at`, the change event names both days, and the recording moment
    (`created_at`), the author and the entry's documents are untouched. It is
    only a correction — it completes nothing, plans nothing, moves no stage and
    reschedules no planned activity. The day may not be after today, as when it
    was entered. **On a closed Teema too** (owner decision, QA-04 review B1):
    correcting the day a meeting happened is correcting history, not resuming
    work. It does not reopen the Teema, touch its closure reason or date, plan
    or complete anything, move a stage or notify anybody; date-based reporting
    simply reads the corrected day. Only these two kinds — every other dated
    correction on a closed file keeps its own rule
    (`correct_procedural_development`).

    Correcting a typo should not require a correction note, but the earlier
    wording is preserved so an edit cannot silently rewrite the record.

    **A correction, not a new fact.** Without ``occurred_on``, ``occurred_at`` is
    untouched, so the line stays exactly where it is in the chronology; no
    `Entry` is created, none is
    removed, and nothing here asks whether the Matter is open. That last part is
    deliberate: a closed Matter accepts no new business work — the gate for
    that is `lock_open_matter_for_business_write`, which this function does not
    take and must not — but its history stays correctable, because the
    alternative is a record everybody knows is wrong and nobody may fix.

    **Optimistic concurrency.** The row lock below protects the revision chain;
    it does not tell a second editor that their browser was stale. A caller
    that knows which version its form was filled from says so in
    ``expected_revision``, and a save whose token is not the stored one raises
    :class:`EntryEditConflict` and **writes nothing**. ``None`` means «no
    opinion», and is for the caller with no earlier version to be holding — a
    data fix, a migration, a test.

    The token is compared *before* the no-op check rather than after. A stale
    form that happens to carry the same words the other writer saved has still
    been overtaken, and answering it with a silent success would teach the
    person that their copy was current when it was not.
    """
    clean_body = sanitize_entry_html(body)
    if is_empty(clean_body):
        raise DomainError("Sissekanne vajab sisu.")
    # ``None`` leaves the link as it is — every correction form but `Muu`'s,
    # which has no link box, says nothing about it. A value is normalised by the
    # same rule the entry was created with.
    clean_url = None if url is None else normalize_entry_url(url)

    # Lock the row and re-read it before deciding anything. Two people editing
    # the same entry at once would otherwise both compute the same revision
    # number from a stale copy: one revision would collide, and one version of
    # the wording would be lost. The second writer waits, then edits whatever is
    # current by then.
    #
    # `no_key=True`, like every other lock in this module. `SearchDocument`
    # carries an `entry` foreign key, and its targeted refresh runs from
    # `post_save` inside the writing transaction while a full rebuild holds the
    # indexing gate and inserts `SearchDocument` rows referencing entries. A
    # plain `FOR UPDATE` here conflicts with the `FOR KEY SHARE` those inserts
    # take — the second deadlock cycle `app/matters/locks.py` describes, with
    # `Entry` where it names `Submission`. `FOR NO KEY UPDATE` still serialises
    # two editors against each other, which is the whole job of this lock.
    locked = Entry.objects.select_for_update(no_key=True).get(pk=entry.pk)
    if expected_revision is not None and entry_revision_token(locked) != expected_revision:
        # Read *after* the lock, so the version compared against is the one that
        # is committed rather than the one that was on screen.
        raise EntryEditConflict(locked)
    new_url = locked.url if clean_url is None else clean_url
    if new_url and locked.kind != EntryKind.OTHER:
        # Read off the locked row, so the kind compared is the stored one.
        raise DomainError(ENTRY_URL_ONLY_FOR_OTHER)
    new_occurred_at = locked.occurred_at
    if occurred_on is not None:
        new_occurred_at = _corrected_entry_day(locked, occurred_on)
    date_changed = new_occurred_at != locked.occurred_at
    if clean_body == locked.body and new_url == locked.url and not date_changed:
        return locked

    # The revision keeps every half as it was, so a corrected link or day is
    # preserved exactly as a corrected wording is.
    EntryRevision.objects.create(
        entry=locked,
        revision_number=locked.edit_count + 1,
        body=locked.body,
        url=locked.url,
        occurred_at=locked.occurred_at if date_changed else None,
        edited_by=actor,
    )

    previous_occurred_at = locked.occurred_at
    locked.body = clean_body
    locked.url = new_url
    locked.occurred_at = new_occurred_at
    locked.edit_count += 1
    locked.edited_at = timezone.now()
    locked.save(
        update_fields=["body", "url", "occurred_at", "edit_count", "edited_at", "updated_at"]
    )

    payload: dict[str, Any] = {"revision": locked.edit_count}
    if date_changed:
        payload["occurred_on_from"] = timezone.localdate(previous_occurred_at).isoformat()
        payload["occurred_on_to"] = timezone.localdate(new_occurred_at).isoformat()
    record_change_event(
        event_type=ChangeEventType.ENTRY_EDITED,
        matter=locked.matter,
        actor=actor,
        obj=locked,
        summary=excerpt(clean_body, 200),
        payload=payload,
    )

    # Keep the caller's instance consistent with what was written.
    entry.body = locked.body
    entry.url = locked.url
    entry.occurred_at = locked.occurred_at
    entry.edit_count = locked.edit_count
    entry.edited_at = locked.edited_at
    return locked


def _corrected_entry_day(entry: Entry, occurred_on: datetime.date) -> datetime.datetime:
    """The `occurred_at` a date correction asks for, or a refusal (QA-04, R4-01).

    Stored as the start of the stated Tallinn day, as `_add_dated_entry_with_files`
    stores it; an unchanged day returns the stored moment exactly, so a form that
    re-posts the day it showed changes nothing.
    """
    from app.core.dates import start_of_local_day
    from app.matters.timeline import DAY_DATED_ENTRY_KINDS
    from app.workflow.dates import DAY_OUT_OF_RANGE, is_supported_day

    if occurred_on == timezone.localdate(entry.occurred_at):
        return entry.occurred_at
    if entry.kind not in DAY_DATED_ENTRY_KINDS:
        raise DomainError(ENTRY_DATE_NOT_CORRECTABLE)
    if not is_supported_day(occurred_on):
        raise DomainError(DAY_OUT_OF_RANGE)
    if occurred_on > timezone.localdate():
        raise DomainError(ENTRY_DATE_AHEAD)
    return start_of_local_day(occurred_on)
