"""Answers to a `Kaasamine`: the first finishes the wait, later ones still belong to it.

docs/adr/0167 §2 (owner decision D8, 2026-10-14). A consultation round is
answered by people, and people do not all answer on the same day. Until this
record the first `Lisa tagasiside` closed the round *and* took it out of the
form's list, so the second member's answer could only be filed as a loose
`Meile saadetud tagasiside` with no tie to the consultation that produced it.

What this module states, and nothing else:

* :func:`answerable_rounds` — the rounds `Lisa tagasiside` may name: this
  Matter's tracked rounds as this reader may see them, **open or already
  finished**. The open ones are still the waits (`open_feedback_waits`);
  the finished ones are offered so a later answer can be tied to them.
* :func:`finish_wait_on_reply` — the save contract. A reply to a round that is
  still open finishes its wait through the canonical
  `complete_engagement_feedback`, exactly as since 2026-10-07; a reply to a
  round already finished records the answer and leaves the round's closure —
  who, when, its audit row — as it was. Never reopened, never re-closed.
* :func:`refuse_repeated_reply` — a reply identical to one already on the
  round (same words, address, day and files) is a repeated submit, not a
  second answer, and is refused before anything is written.

Every reply is its own `MatterExternalPosition` row. Nothing here updates or
merges an earlier one, so every answer, its date, its files and its audit
events stay as they were recorded.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from typing import Any

from django.db import transaction
from django.db.models import QuerySet

from app.core.errors import DomainError
from app.matters.locks import lock_open_matter_for_business_write
from app.matters.models import (
    EXTERNAL_POSITION_SUMMARY_MAX_LENGTH,
    Matter,
    MatterEngagement,
    MatterExternalPosition,
)

#: Refused when the same reply is submitted to the same round twice.
REPLY_ALREADY_RECORDED = (
    "See tagasiside on sellele kaasamisele juba lisatud (sama tekst, kuupäev ja failid)."
)


def answerable_rounds(viewer: Any, matter: Matter) -> QuerySet[MatterEngagement]:
    """The rounds a reply on this Matter may name, as this reader may see them.

    Tracked rounds (`lifecycle_tracked`) on a `FULL` Matter — the same
    population `work_items.open_feedback_waits` draws its waits from, with the
    finished ones kept. **Not filtered on `is_open`**: whether the Matter takes
    a reply at all is the service's question, asked under the Matter's lock, and
    a stale tab posting a round on a file somebody has since closed must read the
    closed-Teema sentence (`CLOSED_MATTER_REFUSAL`) rather than a generic
    «Valige korrektne väärtus» against a round that vanished from the list
    (JQA-009). A closed Matter renders no form to offer the rounds in.

    A round the register importer filed as history has no lifecycle and is not
    offered: it is started through `Ootan tagasisidet` first. Scoped through the
    round's **own** `visible_to`, so a restricted round is neither offered nor
    accepted for a reader who may not open it (AUTH-003); removed rounds are
    dropped by the same chokepoint.
    """
    return MatterEngagement.objects.visible_to(viewer).answerable().filter(matter=matter)


def finish_wait_on_reply(
    *, engagement: MatterEngagement, actor: Any = None, reply: Any = None
) -> bool:
    """Finish the round's wait if this reply is its first answer; say whether it did.

    **The contract `Lisa tagasiside` — and `Ootame tagasisidet → Tehtud`,
    which opens the same form — relies on** (docs/adr/0167 §2):

    * the round is re-read under the Matter's lock, inside the caller's
      transaction, so the state decided on is the committed one;
    * an **open** round (`lifecycle_tracked`, no `feedback_closed_at`) is
      finished through `complete_engagement_feedback` — one
      `ENGAGEMENT_FEEDBACK_CLOSED` event, the actor and the time — and
      ``True`` is returned. The waiting line under `PRAEGUNE TEGEVUS` and
      every work list drop it in the same transaction;
    * a round **already finished** — by an earlier reply, by
      `Lõpeta kaasamine`, or by a Matter closure before a reopening — is left
      exactly as it is and ``False`` is returned. A later answer neither
      moves the closure nor writes a second closing event.

    The feedback text the round itself holds (`feedback_received`) is never
    touched here: the reply's words are on the reply.

    ``reply`` is the answer just recorded. The closure's audit row names it
    (`closing_reply`), so that removing this answer as a mistake can reopen the
    wait it finished (:func:`reopen_wait_after_reply_removed`).
    """
    from app.matters.engagement_services import complete_engagement_feedback

    locked_matter = lock_open_matter_for_business_write(engagement.matter_id)
    current = MatterEngagement.objects.select_for_update(no_key=True).get(
        pk=engagement.pk, matter=locked_matter
    )
    if not current.has_open_feedback_wait:
        return False
    complete_engagement_feedback(engagement=current, actor=actor, closing_reply=reply)
    engagement.feedback_closed_at = current.feedback_closed_at
    engagement.feedback_closed_by = current.feedback_closed_by
    return True


#: Why a wait was reopened, in the `ENGAGEMENT_CHANGED` payload.
WAIT_REOPENED_REPLY_REMOVED = "reply_removed"
WAIT_REOPENED_REPLY_MOVED = "reply_moved"


@transaction.atomic
def reopen_wait_after_reply_removed(*, position: Any, matter: Matter, actor: Any = None) -> bool:
    """Reopen the wait an answer finished, when that answer is removed as a mistake.

    docs/adr/0102 §1: a removed record «never belonged on this file», so what
    its recording did is undone where it can be said exactly. The first answer
    to an open round finished its wait in the same transaction
    (:func:`finish_wait_on_reply`); with that answer gone and no other live
    answer on the round, nothing came back, and the round is open again — on
    `PRAEGUNE TEGEVUS` and every work list as «Ootame tagasisidet» — instead of
    finished with nothing to show and unrestartable (`Ootan tagasisidet`
    refuses a tracked round). The rules are :func:`_reopen_wait_left_unanswered`'s.
    """
    return _reopen_wait_left_unanswered(
        engagement_id=getattr(position, "engagement_id", None),
        position=position,
        matter=matter,
        actor=actor,
        reason=WAIT_REOPENED_REPLY_REMOVED,
    )


@transaction.atomic
def reopen_wait_after_reply_moved(
    *, position: Any, from_engagement_id: Any, matter: Matter, actor: Any = None
) -> bool:
    """Reopen the wait an answer finished, when `Muuda` ties it to another round or none.

    The same act as removing it, seen from the round it left (bug-bounty
    R2-02): the answer that came back to round E now answers round F, or no
    round, so E has nothing to show for its finish. Called by
    `correct_external_position` after the correction is saved, under the
    Matter's lock it holds, with the round the answer was on before.
    """
    return _reopen_wait_left_unanswered(
        engagement_id=from_engagement_id,
        position=position,
        matter=matter,
        actor=actor,
        reason=WAIT_REOPENED_REPLY_MOVED,
    )


def _reopen_wait_left_unanswered(
    *, engagement_id: Any, position: Any, matter: Matter, actor: Any, reason: str
) -> bool:
    """Reopen round ``engagement_id`` if the answer that finished it is no longer on it.

    **Only a closure an answer caused, and only once that answer has left the
    round.** The round's latest `ENGAGEMENT_FEEDBACK_CLOSED` row must name its
    ``closing_reply``, and that answer must no longer be a live answer on this
    round — removed, or moved by `Muuda` to another round or to none; this one,
    or one that left earlier while a later answer still stood. A round a person
    finished (`Lõpeta kaasamine`), one the Matter's closure ended and one
    closed before closures named their answer are all left as they are.
    **Not while another live answer remains**: the round then still has what
    came back. Runs under the Matter's lock the caller holds; the round row is
    locked too (Matter, then answer, then round — the removal's order and the
    correction's). Writes `ENGAGEMENT_CHANGED` naming the reopening, so the
    history says why the round is open again. Returns whether it reopened.
    """
    from app.audit.enums import ChangeEventType
    from app.audit.models import ChangeEvent
    from app.audit.services import record_change_event

    if engagement_id is None:
        return False
    current = (
        MatterEngagement.objects.select_for_update(no_key=True)
        .filter(pk=engagement_id, matter=matter)
        .first()
    )
    if current is None or not current.lifecycle_tracked or current.feedback_closed_at is None:
        return False
    if (
        MatterExternalPosition.objects.filter(engagement=current, removed_at__isnull=True)
        .exclude(pk=position.pk)
        .exists()
    ):
        return False
    meta = MatterEngagement._meta
    closure = (
        ChangeEvent.objects.filter(
            matter=matter,
            event_type=ChangeEventType.ENGAGEMENT_FEEDBACK_CLOSED,
            object_type=f"{meta.app_label}.{meta.object_name}",
            object_id=current.pk,
        )
        .order_by("-occurred_at", "-created_at")
        .first()
    )
    closing_reply = (closure.payload or {}).get("closing_reply") if closure is not None else None
    # The answer that finished it must itself have left the round — removed or
    # moved, this one or one that left earlier while another answer still stood.
    if (
        not closing_reply
        or MatterExternalPosition.objects.filter(
            pk=closing_reply, engagement=current, removed_at__isnull=True
        ).exists()
    ):
        return False

    current.feedback_closed_at = None
    current.feedback_closed_by = None
    current.save(update_fields=["feedback_closed_at", "feedback_closed_by", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.ENGAGEMENT_CHANGED,
        matter=matter,
        actor=actor,
        obj=current,
        summary=current.title[:200],
        payload={
            "fields": ["feedback_closed_at"],
            "wait_reopened": True,
            "reason": reason,
            "reply": str(position.pk),
        },
    )
    return True


def _upload_digests(uploads: Iterable[Any]) -> list[str]:
    """SHA-256 of each file about to be captured, leaving every file rewound."""
    digests = []
    for upload in uploads:
        if not upload:
            continue
        digest = hashlib.sha256()
        if hasattr(upload, "chunks"):
            for chunk in upload.chunks():
                digest.update(chunk)
            upload.seek(0)
        else:
            digest.update(getattr(upload, "content", b"") or b"")
        digests.append(digest.hexdigest())
    return sorted(digests)


def refuse_repeated_reply(
    *,
    matter: Matter,
    engagement: MatterEngagement | None,
    summary: str,
    url: str,
    stated_on: Any,
    uploads: Iterable[Any] = (),
    organisation: Any = None,
    source_is_member: bool = False,
) -> None:
    """Refuse a reply identical to one already recorded against the same round.

    Since a finished round accepts later answers, a second press of `Salvesta`
    — a double click, a browser resubmitting the form — would otherwise file
    the same answer twice (owner decision D3: an accidental duplicate is
    prevented, a deliberate one is not). «Identical» is every source the reply
    carries: the same words, the same address, the same day **and** the same
    set of files by checksum, **from the same author** — the same organisation
    (or none) and the same `Liige` mark. A second member's answer with the same
    text on another day, the same text with another file, or the same words from
    another organisation is a different answer and is recorded (docs/adr/0170 §4:
    `Lisa tagasiside` names the author, which the round-only form did not).

    Asked under the Matter's lock, so two concurrent presses are serialised
    and the second one sees the first.
    """
    if engagement is None:
        return
    from app.matters.service_support import normalize_external_position_url

    lock_open_matter_for_business_write(matter.pk)
    clean_summary = (summary or "").strip()[:EXTERNAL_POSITION_SUMMARY_MAX_LENGTH]
    clean_url = normalize_external_position_url(url)
    candidates = MatterExternalPosition.objects.live().filter(
        matter=matter,
        engagement=engagement,
        summary=clean_summary,
        url=clean_url,
        stated_on=stated_on,
        organisation=organisation,
        source_is_member=bool(source_is_member),
    )
    if not candidates.exists():
        return
    digests = _upload_digests(uploads)
    for position in candidates:
        recorded = sorted(
            position.document_links.filter(
                document__removed_at__isnull=True,
                document__current_version__isnull=False,
            ).values_list("document__current_version__sha256", flat=True)
        )
        if recorded == digests:
            raise DomainError(REPLY_ALREADY_RECORDED)
