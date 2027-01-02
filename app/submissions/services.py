"""Named use cases for outbound written advocacy.

The rule that matters: a Submission becomes SENT only together with the exact
binary that was sent. Both halves happen in one transaction, so there is no
window in which the system claims Koda sent an opinion it cannot produce.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.audit.operations import composer_operation
from app.audit.services import record_change_event
from app.core.enums import Visibility, most_restrictive, validate_visibility_override
from app.core.errors import DomainError
from app.documents.enums import DocumentRole
from app.documents.models import Document, DocumentLink, DocumentVersion
from app.documents.services import (
    EvidenceContent,
    add_evidence_version,
    create_document,
    remove_files_of_deleted_opinion,
)
from app.matters.locks import (
    lock_matter_for_evidence_integrity,
    lock_open_matter_for_business_write,
    lock_submission_for_evidence_integrity,
)
from app.search.indexing import reindex_submission
from app.submissions.enums import (
    RecipientRole,
    SentAtPrecision,
    SubmissionKind,
    SubmissionStatus,
)
from app.submissions.models import (
    CROSS_MATTER_OVERVIEW_LINK,
    Submission,
    SubmissionJointSubmitter,
    SubmissionRecipient,
    SubmissionSentFile,
    SubmissionTagAssignment,
    SubmissionWebsiteOverviewLink,
)
from app.workflow.dates import DAY_OUT_OF_RANGE, is_supported_day


@transaction.atomic
def create_submission(
    *,
    matter: Any,
    title: str,
    kind: str = SubmissionKind.FORMAL_OPINION,
    actor: Any = None,
    recipients: list[Any] | None = None,
    joint_submitters: list[Any] | None = None,
    for_information: list[Any] | None = None,
    channel: str = "",
    reference: str = "",
    notes: str = "",
    summary: str = "",
    visibility_override: str = "",
) -> Submission:
    """Start a submission. It begins as a draft; sending is a separate act."""
    title = title.strip()
    if not title:
        raise DomainError("Arvamus vajab pealkirja.")
    if kind not in SubmissionKind.values:
        raise DomainError(f"Tundmatu arvamuse liik {kind!r}.")
    try:
        validate_visibility_override(visibility_override)
    except ValueError as error:
        raise DomainError(str(error)) from error

    submission = Submission.objects.create(
        matter=matter,
        title=title,
        kind=kind,
        status=SubmissionStatus.DRAFT,
        channel=channel.strip(),
        reference=reference.strip(),
        notes=notes,
        summary=summary.strip(),
        created_by=actor,
        visibility_override=visibility_override,
    )
    set_recipients(
        submission=submission,
        addressees=recipients or [],
        for_information=for_information or [],
        actor=None,
        audit=False,
    )
    for organisation in joint_submitters or []:
        SubmissionJointSubmitter.objects.get_or_create(
            submission=submission, organisation=organisation
        )

    record_change_event(
        event_type=ChangeEventType.SUBMISSION_CREATED,
        matter=matter,
        actor=actor,
        obj=submission,
        summary=title[:200],
        # **That a summary was written, never what it says.** The audit trail
        # records identity and the shape of a change; the substance of an
        # opinion is business content and lives on the record itself, where
        # visibility filtering applies to it. `Juristi märkus` is carried the
        # same way and for the same reason (docs/adr/0091 §4, docs/adr/0095 §2).
        payload={"kind": kind, "summary": bool(summary.strip())},
    )
    return submission


#: A document removed from its Matter is not evidence the Matter's opinion may
#: stand on (docs/adr/0120).
REMOVED_DOCUMENT_IS_NOT_EVIDENCE = "Teemalt eemaldatud dokumenti ei saa arvamuse tõendiks valida."

#: An opinion's working document is never what an opinion was sent as
#: (docs/adr/0129 §5).
WORKING_DOCUMENT_IS_NOT_EVIDENCE = (
    "See fail on Koja arvamuse töödokument. Töödokumenti ei saa arvamuse saadetud "
    "failiks valida; saadetud fail lisatakse eraldi."
)


def check_evidence_is_usable(
    *,
    submission: Submission,
    version: DocumentVersion,
    matter_visibility: str | None = None,
) -> None:
    """The two rules that make a piece of evidence usable as a final text.

    Both are checked wherever evidence is attached, selected or sent, and both
    have a database backstop, because a submission pointing at the wrong file is
    a claim about what Koda argued that cannot be verified.

    1. **Same Matter.** Evidence from another file is not evidence of this one.
    2. **Not less restricted than the submission.** A restricted submission
       whose final text sits on a normal document would be readable, and
       downloadable, by people who cannot see the submission itself — the
       restriction would be cosmetic.

    Rule 1 holds first, so by the time rule 2 is compared both records sit in
    the same Matter and one visibility governs both sides of it. That is the
    value ``matter_visibility`` names, and callers holding the Matter's row lock
    pass the locked row's own column rather than letting this reach through a
    related-object cache that was populated before they waited for that lock
    (app/matters/locks.py). Omitted, it is read from the submission, which is
    what the callers with nothing to serialise against still want.
    """
    document = version.document
    if document.matter_id != submission.matter_id:
        raise DomainError("Tõend peab kuuluma sama teema juurde.")
    # **Not a file taken off the Matter** (docs/adr/0120). Asked of the row as
    # it is now rather than of the instance the caller holds: removal and the
    # binding both take the Matter's row lock, and this is read after it.
    if type(document)._base_manager.filter(pk=document.pk, removed_at__isnull=False).exists():
        raise DomainError(REMOVED_DOCUMENT_IS_NOT_EVIDENCE)
    # **Not an opinion's working document** (docs/adr/0129 §5). The DOCX filed
    # under a `Koja arvamus` as the file it was drafted in is the editable
    # source, and the evidence-before-SENT rule is about the exact bytes that
    # went out. Letting one stand in for the other would make the `SENT` check
    # satisfiable by a file nobody sent. Asked of every binding — attach,
    # select and the send's own re-check — because they all come through here.
    if DocumentLink.objects.filter(document_id=document.pk, submission__isnull=False).exists():
        raise DomainError(WORKING_DOCUMENT_IS_NOT_EVIDENCE)

    if matter_visibility is None:
        matter_visibility = submission.matter.visibility

    evidence_effective = most_restrictive(
        matter_visibility, document.visibility_override or Visibility.NORMAL
    )
    submission_effective = most_restrictive(
        matter_visibility, submission.visibility_override or Visibility.NORMAL
    )
    if most_restrictive(evidence_effective, submission_effective) != evidence_effective:
        raise DomainError(
            "Lõplik tõend ei tohi olla vähem piiratud kui arvamus ise. "
            "Piira dokumenti või loo tõend arvamuse piiranguga."
        )


def _evidence_under_document_lock(version: DocumentVersion) -> DocumentVersion:
    """Re-read an evidence version with its Document row locked.

    Third and last step of the lock order (app/matters/locks.py). It is
    load-bearing rather than defensive: without it a reparent of the Document
    and a bind of one of its versions are two writers touching two different
    rows, so both can pass their own check against a snapshot predating the
    other and both commit — the same write skew one level down from the Matter.
    Holding this row makes the reparent wait, and PostgreSQL re-fires its
    `BEFORE UPDATE` trigger once it wakes, against a database that now contains
    the pointer.
    """
    document = Document.objects.select_for_update(no_key=True).get(pk=version.document_id)
    version = DocumentVersion.objects.get(pk=version.pk)
    version.document = document
    return version


@transaction.atomic
def attach_final_evidence(
    *,
    submission: Submission,
    content: EvidenceContent,
    original_filename: str,
    mime_type: str,
    actor: Any = None,
    document: Document | None = None,
) -> DocumentVersion:
    """Capture the exact binary that is being sent.

    A submission that already has final evidence is not re-pointed at a
    different file: the previously captured version is what was relied upon, and
    quietly replacing it would rewrite history. Withdraw and supersede instead.

    Binding evidence is one of the two operations that can falsify the
    visibility rule, so it serialises on the Matter first and reads every fact
    the rule depends on from under that lock (app/matters/locks.py).
    """
    matter = lock_matter_for_evidence_integrity(submission.matter_id)
    locked = lock_submission_for_evidence_integrity(submission.pk)

    if locked.status != SubmissionStatus.DRAFT:
        raise DomainError("Lõplikku tõendit saab lisada ainult koostatavale arvamusele.")
    if locked.final_version_id is not None:
        raise DomainError("Sellel arvamusel on juba lõplik tõend.")

    if document is None:
        document = create_document(
            matter=matter,
            title=locked.title[:400],
            role=DocumentRole.KODA_SUBMISSION_FINAL,
            created_by=actor,
            # Evidence created for a restricted submission inherits that
            # restriction rather than relying on the caller to remember.
            visibility_override=locked.visibility_override,
        )
    # An existing document keeps the role it already had — the same rule
    # `select_final_evidence` follows, and for the same reason: binding evidence
    # is not a reclassification. Only the branch above, which creates the file
    # for this submission, is entitled to name its role.
    elif document.matter_id != locked.matter_id:
        raise DomainError("Tõend peab kuuluma sama teema juurde.")

    version = add_evidence_version(
        document=document,
        content=content,
        original_filename=original_filename,
        mime_type=mime_type,
        uploaded_by=actor,
    )

    check_evidence_is_usable(
        submission=locked,
        version=_evidence_under_document_lock(version),
        matter_visibility=matter.visibility,
    )

    locked.final_version = version
    locked.save(update_fields=["final_version", "updated_at"])
    submission.refresh_from_db()
    return version


@transaction.atomic
def select_final_evidence(
    *, submission: Submission, version: DocumentVersion, actor: Any = None
) -> Submission:
    """Point a draft at an evidence version that is already in the Matter.

    Same protocol as `attach_final_evidence`: the Matter's row lock first, then
    the submission and the evidence document, and the check against what those
    locks protect rather than against whatever the caller was holding
    (app/matters/locks.py).

    **This does not change `Document.role`, and must not.** The file being
    pointed at already has a classification somebody chose — often
    `INCOMING_AUTHORITY`, because the thing a lawyer relies on is frequently the
    document that arrived — and relying on those bytes does not reclassify them.
    The record that Koda sent something is this `Submission`, not a role on a
    document. Any surface asking "has an opinion gone out on this Matter?" reads
    the Submission (`app/submissions/opinions.py::opinion_documents`); a version of
    that question answered from the role alone denied a sent opinion in the
    Matter rail for exactly this reason (UX-005).
    """
    matter = lock_matter_for_evidence_integrity(submission.matter_id)
    locked = lock_submission_for_evidence_integrity(submission.pk)

    if locked.status != SubmissionStatus.DRAFT:
        raise DomainError("Lõplikku tõendit saab valida ainult koostatavale arvamusele.")
    check_evidence_is_usable(
        submission=locked,
        version=_evidence_under_document_lock(version),
        matter_visibility=matter.visibility,
    )

    locked.final_version = version
    locked.save(update_fields=["final_version", "updated_at"])
    submission.refresh_from_db()
    return submission


#: What a send dated after today is told — the sentence both `Saatmise kuupäev`
#: forms print, and the one the services raise (ENG-043).
SENT_DATE_IN_THE_FUTURE = "Saatmise kuupäev ei saa olla tulevikus."

#: A second send of what has already gone out.
OPINION_ALREADY_SENT = "Arvamus on juba saadetud."


def _refuse_a_future_send(sent_at: date | None) -> None:
    """A send is never in the future. The record says what happened.

    **The Tallinn business day, not the instant.** A send stamped 22:30 UTC on
    the 24th went out at 01:30 on the 25th in Tallinn, and on the 24th that is
    tomorrow; a send later today is today whatever its hour. So the question is
    whether the business date of ``sent_at`` is after
    `timezone.localdate()` — the comparison both forms make on the day box, now
    made where every writer passes (ENG-043).

    ``None`` is «now» to `mark_submission_sent` and is never in the future. A
    naive value is read as already being Tallinn time, which is what
    `timezone.make_aware` would have made of it, and a bare day is already the
    business date.
    """
    if sent_at is None:
        return
    sent_on: date = sent_at
    if isinstance(sent_at, datetime):
        aware = sent_at if timezone.is_aware(sent_at) else timezone.make_aware(sent_at)
        try:
            sent_on = timezone.localdate(aware)
        except OverflowError:
            # A moment at the edge of `datetime`'s range, which no supported
            # day is (JQA-008).
            raise DomainError(DAY_OUT_OF_RANGE) from None
    if sent_on > timezone.localdate():
        raise DomainError(SENT_DATE_IN_THE_FUTURE)
    # **Nor before 1.1.1990** (CORR-02, JQA-008). Year 1 as Tallinn midnight is
    # year 0 in UTC, which PostgreSQL refuses — a 500 rather than a sentence.
    if not is_supported_day(sent_on):
        raise DomainError(DAY_OUT_OF_RANGE)


@transaction.atomic
def mark_submission_sent(
    *,
    submission: Submission,
    actor: Any = None,
    sent_at: datetime | None = None,
    sent_at_precision: str = SentAtPrecision.TIMESTAMP,
    channel: str = "",
    reference: str = "",
) -> Submission:
    """Record that this exact text went out, with its evidence.

    ``sent_at_precision`` says how much of ``sent_at`` the sender actually
    supplied. It defaults to TIMESTAMP because pressing send *is* a moment; a
    caller that only ever had a day — `Saatmise kuupäev` on a send, and the
    register import's date column — passes DATE so the UI
    stops rendering an anchor of midnight as the hour the letter went out
    (app/submissions/enums.py).

    The check-and-write happens under a row lock so two people pressing send at
    once cannot produce two different sent timestamps for one submission.

    Sending re-runs the evidence check, so it is a place the visibility rule is
    established and takes the Matter lock before the submission's — the same
    order as the two binding services, and the reason none of the three can
    deadlock against each other (app/matters/locks.py).

    It takes that submission lock through the same helper the binders use, at
    the same `FOR NO KEY UPDATE` strength, and the strength is the load-bearing
    part. Two senders still take turns: both ask for it, and it conflicts with
    itself and with the plain `UPDATE` a save performs. What it deliberately
    does not conflict with is the `FOR KEY SHARE` an insert of a row
    *referencing* this submission acquires — which is what the search
    projection's own row takes while a rebuild is re-inserting it. Under
    `FOR UPDATE` this line held a lock that the rebuild needed while this
    transaction's own `post_save` refresh waited for the rebuild gate, and
    PostgreSQL resolved the cycle by killing the send (docs/adr/0040).
    """
    matter = lock_matter_for_evidence_integrity(submission.matter_id)
    locked = lock_submission_for_evidence_integrity(submission.pk)

    if locked.status == SubmissionStatus.SENT:
        raise DomainError(OPINION_ALREADY_SENT)
    if locked.status != SubmissionStatus.DRAFT:
        raise DomainError("Ainult koostatava arvamuse saab saadetuks märkida.")
    final_version = locked.final_version
    if final_version is None:
        raise DomainError(
            "Saadetud arvamus vajab täpset lõplikku tõendit. Lisa või vali saadetud fail."
        )
    # Re-checked at the moment of sending: the document could have been
    # re-pointed or relaxed between drafting and this call.
    check_evidence_is_usable(
        submission=locked,
        version=_evidence_under_document_lock(final_version),
        matter_visibility=matter.visibility,
    )
    further = list(
        SubmissionSentFile.objects.filter(submission=locked)
        .select_related("version")
        .order_by("position")
    )
    for row in further:
        check_evidence_is_usable(
            submission=locked,
            version=_evidence_under_document_lock(row.version),
            matter_visibility=matter.visibility,
        )

    if sent_at_precision not in SentAtPrecision.values:
        raise DomainError(f"Tundmatu saatmisaja täpsus {sent_at_precision!r}.")
    _refuse_a_future_send(sent_at)

    locked.status = SubmissionStatus.SENT
    locked.sent_at = sent_at or timezone.now()
    locked.sent_at_precision = sent_at_precision
    locked.sent_by = actor
    if channel.strip():
        locked.channel = channel.strip()
    if reference.strip():
        locked.reference = reference.strip()
    locked.save(
        update_fields=[
            "status",
            "sent_at",
            "sent_at_precision",
            "sent_by",
            "channel",
            "reference",
            "updated_at",
        ]
    )

    payload: dict[str, Any] = {
        "kind": locked.kind,
        "sent_at": locked.sent_at.isoformat(),
        "sent_at_precision": locked.sent_at_precision,
        "final_version": str(locked.final_version_id),
        "addressees": [organisation.name for organisation in addressees_of(locked)],
    }
    # Only when the letter went out as several files, so a one-file send
    # records exactly what it always did (docs/adr/0144 §5).
    if further:
        payload["sent_files"] = [str(row.version_id) for row in further]
    record_change_event(
        event_type=ChangeEventType.SUBMISSION_SENT,
        matter=locked.matter,
        actor=actor,
        obj=locked,
        summary=locked.title[:200],
        payload=payload,
    )

    submission.refresh_from_db()
    return submission


#: What a caller is told when the record it named is not the one it holds.
SENT_OPINION_CONFLICT = "Arvamust on vahepeal mujal muudetud."

#: What a correction of something that never went out is told.
NOT_A_RECORDED_SEND = "Ainult saadetud arvamuse andmeid saab siit parandada."


class SentOpinionConflict(DomainError):
    """The opinion moved between the row being drawn and `Salvesta` being pressed.

    Carries the committed record so a caller can redraw it beside what the
    person typed — the shape `ProceduralDevelopmentConflict` established, and
    the reason a conflict is an exception with a payload rather than a boolean.
    """

    def __init__(self, current: Submission) -> None:
        super().__init__(SENT_OPINION_CONFLICT)
        self.current = current


def sent_opinion_revision(submission: Submission) -> str:
    """Which version of a recorded send a rendered correction form was filled from."""
    return submission.updated_at.isoformat()


@transaction.atomic
def correct_sent_opinion(
    *,
    submission: Submission,
    sent_at: datetime,
    sent_at_precision: str,
    summary: str,
    kind: str,
    addressees: list[Any] | None = None,
    for_information: list[Any] | None = None,
    actor: Any = None,
    expected_revision: str | None = None,
) -> Submission:
    """`Muuda` on a recorded `Koja arvamus` — what the file says about a send.

    `Arvamus välja` was the one row on `Teema käik` with no correction control
    at all, on the record where a wrong date or a wrong recipient matters most:
    a letter registered with the day mistyped reported the wrong send date to
    the outbound register, the process rail and every report that counts
    advocacy, and the only repair was to ask an administrator (QA-023).

    **It corrects what we wrote down, never what happened.** Four things move:
    the business date and its precision, the `Kokkuvõte`, the `Liik`, and who
    the letter was formally addressed to. Nothing else can:

    * **the evidence is untouched.** `final_version` is not an argument here,
      the immutable `DocumentVersion` is not superseded and no bytes are
      rewritten. A letter whose *text* was wrong is a new letter, which is what
      `supersede_submission` is for (docs/adr/0084 §8).
    * **the status is untouched.** A correction cannot un-send, withdraw or
      supersede an opinion: those are acts with their own services, their own
      events and their own meaning, and folding them in here would let a
      spelling fix change what the file claims Koda did.
    * **`sent_by` is untouched.** Who sent the letter is not who corrected the
      record, and the audit trail keeps both.

    **Only a recorded send.** A `DRAFT` has no stated facts to correct — it is
    edited through the routes that build it — and this refuses one rather than
    silently inventing a send date for it.

    **Optimistic concurrency, compared under the row lock**, so what the token
    is compared against is the committed version rather than whatever the
    caller's instance remembers. A stale save writes nothing at all.

    Takes the Matter's lock before the submission's, the order every other
    service here uses and the reason none of them can deadlock against each
    other (app/matters/locks.py). Deliberately **not** the open-Matter lock:
    correcting what a closed file recorded about a letter it sent is the same
    kind of act as correcting an entry's text on one, and `withdraw_submission`
    already works on a closed Matter (docs/adr/0075 §12, docs/adr/0093 §3).
    """
    lock_matter_for_evidence_integrity(submission.matter_id)
    locked = lock_submission_for_evidence_integrity(submission.pk)

    if (
        locked.status in {SubmissionStatus.DRAFT, SubmissionStatus.REGISTERED_IN_ERROR}
        or locked.sent_at is None
    ):
        raise DomainError(NOT_A_RECORDED_SEND)
    if expected_revision is not None and sent_opinion_revision(locked) != expected_revision:
        raise SentOpinionConflict(locked)

    if sent_at is None:
        raise DomainError("Arvamuse saatmise kuupäev on vajalik.")
    if sent_at_precision not in SentAtPrecision.values:
        raise DomainError(f"Tundmatu saatmisaja täpsus {sent_at_precision!r}.")
    if kind not in SubmissionKind.values:
        raise DomainError(f"Tundmatu arvamuse liik {kind!r}.")

    # Compared as values, not as their serialisations. The stored instant is
    # read back in UTC and a posted one arrives in Europe/Tallinn, so the same
    # moment has two ISO spellings — and comparing the strings wrote a
    # correction for every save that changed nothing (ENG-024, docs/adr/0103).
    before = {
        "sent_at": locked.sent_at,
        "sent_at_precision": locked.sent_at_precision,
        "summary": locked.summary,
        "kind": locked.kind,
    }
    after = {
        "sent_at": sent_at,
        "sent_at_precision": sent_at_precision,
        "summary": (summary or "").strip(),
        "kind": kind,
    }
    changed = [field for field in after if before[field] != after[field]]
    # **A correction may not move the send into the future** (ENG-043). Only
    # when it moves the date: an archival row already carrying a future day is
    # reported by `check_domain_invariants` and never rewritten here, and
    # correcting its summary states no new send fact to refuse.
    if "sent_at" in changed:
        _refuse_a_future_send(sent_at)
    if changed:
        for field in changed:
            setattr(locked, field, after[field])
        locked.save(update_fields=[*changed, "updated_at"])
    if "sent_at" in changed:
        # The first `Arvamuse järelkontroll` was computed from the old day. It
        # follows the correction only while it still stands on that automatic
        # day and no check has been done — a day a person chose is never
        # silently overwritten (docs/adr/0146 §6).
        from app.workflow.follow_ups import follow_sent_date_correction

        follow_sent_date_correction(submission=locked, actor=actor)

    if addressees is not None:
        # Through the canonical service, so the addressee/teadmiseks
        # distinction, the overlap refusal, the search reprojection and the
        # `SUBMISSION_RECIPIENTS_CHANGED` event are all the ones that already
        # exist. A second implementation of «who did Koda write to» is exactly
        # what `RecipientRole` was built to prevent.
        set_recipients(
            submission=locked,
            addressees=addressees,
            for_information=(
                for_information if for_information is not None else _for_information_of(locked)
            ),
            actor=actor,
        )
    # A Chamber proposal's check asks what became of it, an opinion's whether
    # the addressees answered: a corrected `Liik` rewords a check still in the
    # system's words. Recipients that moved have already reworded it, under
    # their own event, and then this finds nothing left to do.
    reworded: list[dict[str, str]] = []
    if "kind" in changed:
        from app.workflow.follow_ups import follow_recipient_correction

        reworded = follow_recipient_correction(submission=locked)

    if changed:
        # Only when a value actually moved. An audit row for a save that changed
        # nothing would be a history of somebody pressing a button — and the
        # recipients, when they moved, have already written their own event.
        payload: dict[str, Any] = {
            "from": {field: _audit_value(before[field]) for field in changed},
            "to": {field: _audit_value(after[field]) for field in changed},
        }
        if reworded:
            payload["follow_up_checks"] = reworded
        record_change_event(
            event_type=ChangeEventType.SUBMISSION_CORRECTED,
            matter=locked.matter,
            actor=actor,
            obj=locked,
            summary=locked.title[:200],
            payload=payload,
        )

    submission.refresh_from_db()
    return submission


def _for_information_of(submission: Submission) -> list[Any]:
    """The organisations copied in, which a correction of addressees must keep.

    `set_recipients` replaces the whole set, so a caller answering only the
    addressee question has to hand back the other half unchanged — otherwise
    correcting a date would quietly drop every «teadmiseks» row, which is the
    distinction `RecipientRole` exists to keep.
    """
    return [
        row.organisation
        for row in submission.recipient_rows.filter(
            role=RecipientRole.FOR_INFORMATION
        ).select_related("organisation")
    ]


#: `Võta tagasi` with an empty `Põhjus` (owner decision D7, 2026-10-14).
WITHDRAWAL_NEEDS_A_REASON = "Tagasivõtmiseks kirjuta põhjus."


@transaction.atomic
def withdraw_submission(
    *, submission: Submission, actor: Any = None, reason: str = ""
) -> Submission:
    """Withdraw a sent submission. The evidence of what was sent stays.

    **Decided on the locked row** (docs/adr/0110), in the Matter-then-Submission
    order `correct_sent_opinion` uses. Two presses, or two tabs, each holding a
    SENT copy would otherwise both pass the check and write two
    `SUBMISSION_WITHDRAWN` rows — two withdrawals in `Teema käik` for one act.
    Callers must use the returned instance.

    **A reason is required, on every Matter** (owner decision D7, 2026-10-14).
    A withdrawal takes a sent letter out of the lists of opinions registered in
    Juristid (status no longer SENT); every «saadetud arvamused» count keeps it
    on its day, because it went out (owner, 2026-11-19, docs/adr/0214 §6,
    superseding D7's «out of every count»). So the person says why; the words
    are kept in the `SUBMISSION_WITHDRAWN` row and read back in `Teema käik`.
    Required everywhere rather than only on a closed Matter: the act and its
    consequences are the same on an open one.

    **A closed Matter may be corrected this way** — no open-Matter lock, the
    existing contract (`submissions.views.metadata`). The withdrawal changes the
    opinion's status, cancels only that opinion's own live check
    (docs/adr/0146 §9; a closed Matter has none left) and nothing else: the
    Matter stays closed, its stage, steps and deadlines are untouched, and the
    sent bytes and the send stay as evidence.
    """
    reason = (reason or "").strip()
    if not reason:
        raise DomainError(WITHDRAWAL_NEEDS_A_REASON)
    matter = lock_matter_for_evidence_integrity(submission.matter_id)
    submission = lock_submission_for_evidence_integrity(submission.pk)
    if submission.status != SubmissionStatus.SENT:
        raise DomainError("Tagasi võtta saab ainult saadetud arvamust.")

    submission.status = SubmissionStatus.WITHDRAWN
    submission.save(update_fields=["status", "updated_at"])

    record_change_event(
        event_type=ChangeEventType.SUBMISSION_WITHDRAWN,
        matter=matter,
        actor=actor,
        obj=submission,
        summary=submission.title[:200],
        payload={"reason": reason[:500]},
    )
    # A withdrawn opinion is no longer anything to check on: its planned or
    # current check is cancelled with the reason, kept with its opinion, and
    # completed checks stay as they were (docs/adr/0146 §9).
    from app.workflow.follow_ups import cancel_checks_of_submission
    from app.workflow.step_markers import WITHDRAWN_OPINION

    cancel_checks_of_submission(submission=submission, actor=actor, reason=WITHDRAWN_OPINION)
    return submission


VOID_ONLY_A_RECORDED_SEND = "Kustutada saab ainult saadetud arvamust."


@transaction.atomic
def void_mistaken_registration(
    *,
    submission: Submission,
    actor: Any = None,
    reason: str = "",
    with_files: bool = False,
) -> Submission:
    """«Kustuta» on a sent opinion — an audited correction, never an erasure.

    Owner decision J-05 (30.11.2026): a `Koja arvamus` registered by mistake —
    the letter did not go, or it is a second record of one already registered —
    is corrected by **an explicit correction record**, never by erasing the
    event. Unlike a withdrawal (the letter went, so it stays counted on its
    day, docs/adr/0214 §6), this one leaves every «saadetud arvamused» count and
    every list of registered opinions: the status `REGISTERED_IN_ERROR` is not
    «historically sent» (`SubmissionQuerySet.historically_sent`), and the one
    reader (`reporting.opinions.opinion_facts`) reads only that.

    **What stays:** the `SUBMISSION_SENT` row, the file and its evidence, and
    the new `SUBMISSION_REGISTRATION_VOIDED` row with the actor, the time and
    the reason when one was given — a line in the change log («Muudatused») and,
    like every other deletion, not in `Teema käik` (owner, 2026-12-22).
    The reason is optional since the owner's UI review of 2026-12-16: the
    row's × asks only «Kustuta see arvamus?».

    **What goes with it** (owner, 22.12.2026: a deleted opinion leaves no
    trace): a request the opinion answered is unanswered again
    (`response_deadlines.undo_answer_of_deleted_opinion`), the check it
    scheduled is cancelled and leaves `Teema käik`, and — ``with_files``, the
    person's own «Kustuta» — the files added in the same save that nothing else
    uses (`documents.services.remove_files_of_deleted_opinion`). An operator's
    correction (`legacy_import.audit_corrections`) decides about the letter
    itself and leaves the files.

    **A closed Matter may be corrected this way, as with a withdrawal**: no
    open-Matter lock; the Matter stays closed, its stage and steps
    are untouched (owner decisions r103, FUNA-03 remainder: UI corrections of a
    closed Teema are historical fixes; MCP stays strict).

    Decided on the locked rows in the order `withdraw_submission` takes. From
    `SENT` or `WITHDRAWN` (a withdrawn letter may also turn out never to have
    gone); a draft has no send to correct. Not reversible from the interface:
    a mistaken correction is re-registered, which is a send of its own.
    """
    reason = (reason or "").strip()
    matter = lock_matter_for_evidence_integrity(submission.matter_id)
    submission = lock_submission_for_evidence_integrity(submission.pk)
    if submission.status not in {SubmissionStatus.SENT, SubmissionStatus.WITHDRAWN}:
        raise DomainError(VOID_ONLY_A_RECORDED_SEND)
    previous = submission.status
    submission.status = SubmissionStatus.REGISTERED_IN_ERROR
    submission.save(update_fields=["status", "updated_at"])
    from app.matters.response_deadlines import undo_answer_of_deleted_opinion

    undone = undo_answer_of_deleted_opinion(locked=matter, submission=submission, actor=actor)
    removed = (
        remove_files_of_deleted_opinion(submission=submission, matter=matter, actor=actor)
        if with_files
        else []
    )
    record_change_event(
        event_type=ChangeEventType.SUBMISSION_REGISTRATION_VOIDED,
        matter=matter,
        actor=actor,
        obj=submission,
        summary=submission.title[:200],
        payload={
            "reason": reason[:500],
            "previous_status": previous,
            "sent_on": timezone.localdate(submission.sent_at).isoformat()
            if submission.sent_at
            else None,
            **({"deadlines": undone} if undone else {}),
            **({"files_removed": [str(document.pk) for document in removed]} if removed else {}),
        },
    )
    from app.workflow.follow_ups import cancel_checks_of_submission
    from app.workflow.step_markers import DELETED_OPINION

    cancel_checks_of_submission(submission=submission, actor=actor, reason=DELETED_OPINION)
    from app.notifications.colleague_acts import forget_opinion

    forget_opinion(submission.pk)
    return submission


@transaction.atomic
def supersede_submission(*, submission: Submission, actor: Any = None) -> Submission:
    # The Matter, then the submission, decided on the locked row — the order
    # `withdraw_submission` takes, and the one `cancel_checks_of_submission`
    # below relies on (app/matters/locks.py).
    lock_matter_for_evidence_integrity(submission.matter_id)
    submission = lock_submission_for_evidence_integrity(submission.pk)
    if submission.status not in {SubmissionStatus.SENT, SubmissionStatus.DRAFT}:
        raise DomainError("Seda arvamust ei saa asendatuks märkida.")

    submission.status = SubmissionStatus.SUPERSEDED
    submission.save(update_fields=["status", "updated_at"])

    record_change_event(
        event_type=ChangeEventType.SUBMISSION_SUPERSEDED,
        matter=submission.matter,
        actor=actor,
        obj=submission,
        summary=submission.title[:200],
    )
    # The replacement, once sent, is checked on in its own right; the
    # superseded letter's check ends here (docs/adr/0146 §9).
    from app.workflow.follow_ups import cancel_checks_of_submission
    from app.workflow.step_markers import SUPERSEDED_OPINION

    cancel_checks_of_submission(submission=submission, actor=actor, reason=SUPERSEDED_OPINION)
    return submission


def _audit_value(value: Any) -> Any:
    """A value as an audit payload stores it: JSON, and a datetime as ISO."""
    return value.isoformat() if hasattr(value, "isoformat") else value


# Its own transaction (ENG-130). The decorator sat on `_audit_value` above for a
# while — a helper inserted between it and this function took it — so the
# delete, the bulk create and the audit row here were atomic only when a caller
# happened to be.
@transaction.atomic
def set_recipients(
    *,
    submission: Submission,
    addressees: list[Any],
    for_information: list[Any] | None = None,
    actor: Any = None,
    audit: bool = True,
) -> Submission:
    """Make the recipient set this one, keeping the addressee/teadmiseks distinction.

    Only addressees answer the question a reporting count asks — who Koda
    formally wrote to. Copying a committee in is not the same act.

    **Reconciled, not replaced.** A recipient who stays, in the same role, keeps
    its row — its id, its `created_at` and its `note`, which is where the
    importers keep the register's own KELLELE text. Only rows that leave are
    deleted and only new ones are created, and a set that did not change
    writes nothing and records nothing: every correction used to delete and
    re-create every row, emptying that provenance and logging
    «Arvamuse saajad muudetud» for a save that changed nobody (ENG-024).
    """
    for_information = for_information or []
    overlap = {organisation.pk for organisation in addressees} & {
        organisation.pk for organisation in for_information
    }
    if overlap:
        raise DomainError("Sama organisatsioon ei saa olla korraga adressaat ja teadmiseks saaja.")

    wanted = {
        (organisation.pk, RecipientRole.ADDRESSEE.value): organisation
        for organisation in addressees
    }
    wanted.update(
        {
            (organisation.pk, RecipientRole.FOR_INFORMATION.value): organisation
            for organisation in for_information
        }
    )
    current = {
        (row.organisation_id, row.role): row
        for row in SubmissionRecipient.objects.filter(submission=submission)
    }
    leaving = [row.pk for key, row in current.items() if key not in wanted]
    arriving = [
        SubmissionRecipient(submission=submission, organisation=organisation, role=role)
        for (organisation_pk, role), organisation in wanted.items()
        if (organisation_pk, role) not in current
    ]
    if not leaving and not arriving:
        return submission

    if leaving:
        SubmissionRecipient.objects.filter(pk__in=leaving).delete()
    SubmissionRecipient.objects.bulk_create(arriving)
    # `bulk_create` sends no `post_save`, so the search handler that keeps
    # recipient names in the index never fires for the write that adds them —
    # while the `delete()` above does fire, and reindexes the submission with no
    # recipients at all. Refreshed explicitly here rather than by saving the
    # submission, because recipients are not a field on it and bumping its
    # `updated_at` to reach a signal would be a lie in the audit trail
    # (app/search/indexing.py).
    reindex_submission(submission)
    # A sent letter's live check is worded for its addressees: one, or several
    # (docs/adr/0146 §3). A draft has no check, so this finds nothing for one.
    from app.workflow.follow_ups import follow_recipient_correction

    reworded = follow_recipient_correction(submission=submission)

    if audit:
        payload: dict[str, Any] = {
            "addressees": [organisation.name for organisation in addressees],
            "for_information": [organisation.name for organisation in for_information],
        }
        if reworded:
            payload["follow_up_checks"] = reworded
        record_change_event(
            event_type=ChangeEventType.SUBMISSION_RECIPIENTS_CHANGED,
            matter=submission.matter,
            actor=actor,
            obj=submission,
            summary=submission.title[:200],
            payload=payload,
        )
    return submission


@transaction.atomic
def confirm_joint_submitter(
    *, submission: Submission, organisation: Any, actor: Any = None
) -> SubmissionJointSubmitter:
    """Record that a co-signatory has actually agreed to sign.

    A joint letter is only joint once the other association says so.
    """
    row = SubmissionJointSubmitter.objects.select_for_update().get(
        submission=submission, organisation=organisation
    )
    if row.confirmed:
        return row

    row.confirmed = True
    row.confirmed_at = timezone.now()
    row.save(update_fields=["confirmed", "confirmed_at", "updated_at"])
    return row


def addressees_of(submission: Submission) -> list[Any]:
    """The organisations Koda formally wrote to."""
    return [
        row.organisation
        for row in submission.recipient_rows.filter(role=RecipientRole.ADDRESSEE).select_related(
            "organisation"
        )
    ]


@transaction.atomic
def register_sent_opinion(
    *,
    document: Document,
    version: DocumentVersion,
    title: str,
    kind: str = SubmissionKind.FORMAL_OPINION,
    actor: Any = None,
    recipients: list[Any] | None = None,
    for_information: list[Any] | None = None,
    joint_submitters: list[Any] | None = None,
    channel: str = "",
    reference: str = "",
    summary: str = "",
    sent_at: datetime | None = None,
    sent_at_precision: str = SentAtPrecision.TIMESTAMP,
    further_versions: Sequence[DocumentVersion] = (),
) -> Submission:
    """Record that a file already on the Matter went out, in one act.

    Composition, not a fourth implementation. Every rule this touches is still
    decided where it was: `create_submission` validates the kind and writes the
    creation event, `select_final_evidence` takes the Matter and submission
    locks and runs `check_evidence_is_usable` against what those locks protect,
    and `mark_submission_sent` re-runs the evidence check, stamps the time and
    writes the send event. Copying any of that here would be a second opinion
    about when Koda may claim to have sent something, and the two would drift
    (docs/adr/0061 §17).

    It exists because the Dokumendid surface asks a question the three separate
    services cannot answer on their own: *this file was sent — say so*. Doing
    that through the individual routes means creating an empty draft, finding it
    again, binding it to a file that is already there and then sending it: four
    round trips, three of which describe a state nobody was ever in. One
    transaction, so a failure at any step leaves no half-registered opinion.

    **It asserts nothing on its own.** Uploading a file as `Arvamus` does not
    reach this; a person fills in who it went to and presses the button. That
    separation is the whole reason `Document.role` and `Submission` are two
    different records (§18).

    ``version`` is passed rather than read off ``document.current_version``,
    because the exact bytes that were sent are the point and a document's
    current version moves. The caller resolves it under the reader's own
    visibility scope before it gets here.

    **This route never invents the moment.** ``sent_at`` is required and must be
    a day the person actually supplied, because the act is *record a send that
    already happened* — not *send this now*. Registering an opinion with the
    date left blank used to stamp `timezone.now()` through
    `mark_submission_sent`, so the outbound register and the process timeline
    reported `Arvamus välja <today>` about a letter whose send date nobody had
    stated (R2-01). `mark_submission_sent` keeps its "now" default for the
    separate real-time act — pressing `Märgi saadetuks` on a draft genuinely
    does mean *now* — and this route refuses to use it.

    ``further_versions`` are the letter's other files when it went out as
    several — a signed container and an explanatory annex, say. They are bound
    to this one Submission before the send is stamped, under the same checks as
    ``version``, and the send event names them (docs/adr/0144 §5). One opinion,
    never one per file.
    """
    if version.document_id != document.pk:
        raise DomainError("Tõend peab kuuluma valitud dokumendi juurde.")
    if sent_at is None:
        raise DomainError("Saatmise registreerimiseks on vaja saatmise kuupäeva.")
    # Before anything is created, although `mark_submission_sent` asks again:
    # the refusal is about the fact being registered, not about a draft this
    # function would otherwise write and roll back (ENG-043).
    _refuse_a_future_send(sent_at)
    if sent_at_precision != SentAtPrecision.DATE:
        raise DomainError("Registreeritud saatmise täpsus on kuupäev.")
    if not recipients:
        raise DomainError("Saatmise registreerimiseks on vaja vähemalt üht adressaati.")

    # The read model keeps this file out of the select; this keeps a crafted
    # post from binding it anyway. Unscoped by viewer on purpose: whether these
    # bytes are already a draft's evidence is a fact about the record, not about
    # who is looking, and a check that could not see the draft would answer the
    # question wrongly rather than refuse to answer it.
    #
    # Under the Matter lock, taken here rather than left to
    # `select_final_evidence` further down. It is the first step of the one lock
    # order (`app/matters/locks.py`), so taking it earlier adds no edge to the
    # graph — and a check that read before the lock would be exactly the stale
    # read the lock exists to prevent: a draft binding these same bytes in
    # another transaction would pass both checks and produce the two records
    # this refuses.
    lock_matter_for_evidence_integrity(document.matter_id)
    owning_draft = Submission.objects.filter(
        matter=document.matter,
        status=SubmissionStatus.DRAFT,
        final_version=version,
    ).first()
    if owning_draft is not None:
        raise DomainError(FILE_IS_A_DRAFTS_LETTER)

    submission = create_submission(
        matter=document.matter,
        title=title,
        kind=kind,
        actor=actor,
        recipients=recipients,
        for_information=for_information,
        joint_submitters=joint_submitters,
        channel=channel,
        reference=reference,
        summary=summary,
        # The evidence is a document that already exists and already carries a
        # visibility of its own. `check_evidence_is_usable` refuses evidence
        # less restricted than its submission, so a restriction is inherited
        # from the file rather than guessed at here.
        visibility_override=document.visibility_override,
    )
    select_final_evidence(submission=submission, version=version, actor=actor)
    if further_versions:
        bind_further_sent_files(submission=submission, versions=further_versions)
    return mark_submission_sent(
        submission=submission,
        actor=actor,
        sent_at=sent_at,
        sent_at_precision=sent_at_precision,
        channel=channel,
        reference=reference,
    )


#: A file one draft has already chosen as its letter belongs to that draft.
FILE_IS_A_DRAFTS_LETTER = (
    "See fail on juba koostatava arvamuse lõplik tõend. "
    "Märgi see arvamus saadetuks selle enda juures."
)

#: The same bytes twice on one send — the letter named again as an annex.
SENT_FILE_REPEATED = "Sama faili ei saa arvamusele kaks korda lisada."

#: Further files are bound while the opinion is being recorded, never after.
SENT_FILES_ONLY_BEFORE_SENDING = "Saadetud faile saab arvamusele lisada ainult salvestamisel."


@transaction.atomic
def bind_further_sent_files(
    *, submission: Submission, versions: Sequence[DocumentVersion]
) -> list[SubmissionSentFile]:
    """Bind a draft's second and later sent files, in order (docs/adr/0144 §5).

    The lock order and the checks are `select_final_evidence`'s: the Matter,
    then the submission, then each document; same Matter, not removed, not a
    working document, never less restricted than the submission. A file that
    is already a draft's chosen letter is refused for the same reason the first
    file is — it would put one set of bytes under two records.

    Only on a draft that already has its first file, so a send can never be
    left with further files and no `final_version`, and a sent letter cannot
    grow files after the fact: what went out is fixed when it is recorded. The
    letter's own signed container is the one exception (`add_signed_original`).
    """
    matter = lock_matter_for_evidence_integrity(submission.matter_id)
    locked = lock_submission_for_evidence_integrity(submission.pk)
    if locked.status != SubmissionStatus.DRAFT or locked.final_version_id is None:
        raise DomainError(SENT_FILES_ONLY_BEFORE_SENDING)

    existing = SubmissionSentFile.objects.filter(submission=locked)
    seen = {locked.final_version_id, *existing.values_list("version_id", flat=True)}
    position = existing.order_by("-position").values_list("position", flat=True).first() or 0
    rows = []
    for version in versions:
        if version.pk in seen:
            raise DomainError(SENT_FILE_REPEATED)
        seen.add(version.pk)
        if Submission.objects.filter(status=SubmissionStatus.DRAFT, final_version=version).exists():
            raise DomainError(FILE_IS_A_DRAFTS_LETTER)
        check_evidence_is_usable(
            submission=locked,
            version=_evidence_under_document_lock(version),
            matter_visibility=matter.visibility,
        )
        position += 1
        rows.append(
            SubmissionSentFile.objects.create(submission=locked, version=version, position=position)
        )
    return rows


#: What the signed original of a sent opinion may not be (docs/adr/0286).
SIGNED_ORIGINAL_ONLY_AFTER_SENDING = (
    "Allkirjastatud originaali saab lisada ainult saadetud arvamusele."
)
NOT_A_SIGNED_CONTAINER = "Fail ei ole allkirjastatud ümbrik (.asice, .bdoc või .ddoc)."
SIGNED_CONTAINER_UNREADABLE = "Allkirjastatud ümbrikku ei õnnestunud lugeda."
CONTAINER_HOLDS_ANOTHER_FILE = "Ümbrikus ei ole arvamuse saadetud faili."
ALREADY_A_SENT_FILE = "See fail on juba arvamuse saadetud fail."
NOT_ADDED_AS_SIGNED_ORIGINAL = "Seda faili ei ole lisatud allkirjastatud originaalina."


def _hashes_inside_container(version: DocumentVersion) -> set[str]:
    """SHA-256 of every file in a stored signed container, read from its own bytes.

    The nightly reader's door and limits (`extraction.orchestrator.parse_source`):
    the same parsers, the same ceilings, the same isolation. Nothing is written,
    and no signature is verified. A container that cannot be read whole says
    nothing about what is in it, so it is refused rather than half believed.
    """
    from app.documents.containers import is_signed_container_version, parsing_mime_type
    from app.documents.extraction.isolation import ParserUnavailable
    from app.documents.extraction.orchestrator import parse_source
    from app.documents.services import evidence_storage

    if not is_signed_container_version(version):
        raise DomainError(NOT_A_SIGNED_CONTAINER)

    def stored() -> bytes:
        with evidence_storage().open(version.storage_key, "rb") as handle:
            content: bytes = handle.read()
        if hashlib.sha256(content).hexdigest() != version.sha256:
            raise DomainError(SIGNED_CONTAINER_UNREADABLE)
        return content

    try:
        outcome = parse_source(
            filename=version.original_filename,
            mime_type=parsing_mime_type(version),
            load=stored,
            reference=f"version {version.pk}",
        )
    except (ParserUnavailable, OSError) as error:
        raise DomainError(SIGNED_CONTAINER_UNREADABLE) from error
    if outcome.result is None:
        raise DomainError(SIGNED_CONTAINER_UNREADABLE)
    return {hashlib.sha256(part.content).hexdigest() for part in outcome.result.attachments}


@transaction.atomic
def add_signed_original(
    *, submission: Submission, version: DocumentVersion, actor: Any = None
) -> SubmissionSentFile:
    """Keep the signed container of a letter that is already recorded as sent.

    The one exception to `bind_further_sent_files`, and a narrow one
    (docs/adr/0286). A sent letter still cannot grow files: this takes only a
    signed container holding a file whose bytes **are** the opinion's own
    `final_version`, so it adds the envelope the recorded letter went out in and
    no new content. The proof is read here, from the stored container and
    against the stored hash; a caller's word and a file's name are not asked.

    Nothing else about the opinion moves: its letter, day, status, title and
    addressees are not written, and its row is not saved. A closed Matter is not
    refused, as for the other primitives in this module: these are records of
    finished work.

    The container is read before the locks. Its bytes cannot change
    (`DocumentVersion` is immutable), and reading may take seconds nobody else
    should wait for. Everything that can change is asked under the locks, in
    `bind_further_sent_files`' order.
    """
    inside = _hashes_inside_container(DocumentVersion.objects.get(pk=version.pk))

    matter = lock_matter_for_evidence_integrity(submission.matter_id)
    locked = lock_submission_for_evidence_integrity(submission.pk)
    if locked.status != SubmissionStatus.SENT or locked.final_version is None:
        raise DomainError(SIGNED_ORIGINAL_ONLY_AFTER_SENDING)
    version = _evidence_under_document_lock(version)
    check_evidence_is_usable(
        submission=locked, version=version, matter_visibility=matter.visibility
    )
    letter_of = Submission.objects.filter(final_version=version)
    if letter_of.filter(status=SubmissionStatus.DRAFT).exists():
        raise DomainError(FILE_IS_A_DRAFTS_LETTER)
    if letter_of.exists() or SubmissionSentFile.objects.filter(version=version).exists():
        raise DomainError(ALREADY_A_SENT_FILE)
    if locked.final_version.sha256 not in inside:
        raise DomainError(CONTAINER_HOLDS_ANOTHER_FILE)

    last = (
        SubmissionSentFile.objects.filter(submission=locked)
        .order_by("-position")
        .values_list("position", flat=True)
        .first()
    )
    row = SubmissionSentFile.objects.create(
        submission=locked, version=version, position=(last or 0) + 1
    )
    _record_signed_original(
        ChangeEventType.SUBMISSION_SIGNED_ORIGINAL_ADDED, matter, locked, row, actor
    )
    return row


@transaction.atomic
def remove_signed_original(
    *, submission: Submission, version: DocumentVersion, actor: Any = None
) -> None:
    """Take back what `add_signed_original` did, and nothing else (docs/adr/0286).

    Only a row that service's own event names: a file recorded with the send is
    what went out, and stays. The document is left on the Matter as an ordinary
    file; removing it is `remove_document`'s decision.
    """
    matter = lock_matter_for_evidence_integrity(submission.matter_id)
    locked = lock_submission_for_evidence_integrity(submission.pk)
    row = SubmissionSentFile.objects.filter(submission=locked, version_id=version.pk).first()
    if (
        row is None
        or not ChangeEvent.objects.filter(
            event_type=ChangeEventType.SUBMISSION_SIGNED_ORIGINAL_ADDED,
            object_id=locked.pk,
            payload__sent_file=str(row.pk),
        ).exists()
    ):
        raise DomainError(NOT_ADDED_AS_SIGNED_ORIGINAL)
    _record_signed_original(
        ChangeEventType.SUBMISSION_SIGNED_ORIGINAL_REMOVED, matter, locked, row, actor
    )
    row.delete()


def _record_signed_original(
    event_type: str, matter: Any, submission: Submission, row: SubmissionSentFile, actor: Any
) -> None:
    record_change_event(
        event_type=event_type,
        matter=matter,
        actor=actor,
        obj=submission,
        summary=submission.title[:200],
        payload={
            "sent_file": str(row.pk),
            "version": str(row.version_id),
            "sha256": row.version.sha256,
            "position": row.position,
        },
    )


# ---------------------------------------------------------------------------
# The interactive boundary
# ---------------------------------------------------------------------------
#
# A closed Matter is read-only for normal business work. A lawyer may read it,
# browse its chronology, open its files and inspect its opinions; what they may
# not do is create or advance canonical business content on it. If ordinary
# work has to continue, the Matter is reopened first — «once closed, forever
# immutable» is not the rule and never was (docs/adr/0075 §12, R2-02).
#
# The services above do not carry that rule, deliberately. They are the
# canonical primitives, and an import composes them into records of letters Koda
# really sent about work that finished years ago
# (`app/legacy_import/postipoiss.py`). Stating «the Matter must be open»
# down there would refuse the historical record, which is the one thing this
# boundary must not do.
#
# So it is stated here, in the use cases the Dokumendid surface posts to. Each
# is the same act with the question asked first, under the Matter's own row
# lock and against the locked row's state — never against the instance the view
# arrived with, because between reading that instance and writing the child row
# another transaction may commit the closure (`app/matters/locks.py`).
#
# Every one of them takes the Matter lock as the first step of the one lock
# order, which is exactly where the services below take it anyway, so nothing
# here adds an edge to the lock graph. Re-taking the same row at the same
# strength inside one transaction is free.


@transaction.atomic
def attach_final_evidence_on_open_matter(
    *,
    submission: Submission,
    content: EvidenceContent,
    original_filename: str,
    mime_type: str,
    actor: Any = None,
) -> DocumentVersion:
    """`Lisa fail` on a draft — preparing an opinion is continuing the work.

    Not a correction of a historical fact: this is the ordinary next step of a
    draft somebody is still writing, and it is refused while the Matter is shut
    for the same reason the draft could not have been started. Reopen, attach,
    close again.
    """
    lock_open_matter_for_business_write(submission.matter_id)
    return attach_final_evidence(
        submission=submission,
        content=content,
        original_filename=original_filename,
        mime_type=mime_type,
        actor=actor,
    )


@transaction.atomic
def select_final_evidence_on_open_matter(
    *, submission: Submission, version: DocumentVersion, actor: Any = None
) -> Submission:
    """The other half of `Lisa fail`: a file already on the Matter, chosen.

    Same act, same rule. Which of the two branches the form took is a detail of
    where the bytes came from, and a boundary that guarded one of them would be
    a boundary with a door in it.
    """
    lock_open_matter_for_business_write(submission.matter_id)
    return select_final_evidence(submission=submission, version=version, actor=actor)


#: What `Märgi saadetuks` answers when nobody would be recorded as written to.
SEND_NEEDS_ADDRESSEE = "Saadetuks märkimiseks on vaja vähemalt üht adressaati."


@transaction.atomic
def mark_submission_sent_on_open_matter(
    *,
    submission: Submission,
    actor: Any = None,
    channel: str = "",
    reference: str = "",
    addressees: list[Any] | None = None,
) -> Submission:
    """`Märgi saadetuks` on a draft — the act that means *now*.

    The clearest thing on this surface that a closed Matter cannot accept: it
    stamps the current moment onto a file whose work is over. The date is not
    passed here and must not be — this route means the letter is going out as
    the button is pressed, and `register_sent_opinion` is the separate act for
    one that went out earlier.

    **A new send names who it went to.** A draft may be started with nobody
    addressed — who a letter goes to is still being worked out while it is
    written — but the moment it is recorded as sent it is a statement that Koda
    wrote to somebody, and a SENT opinion with no addressee is not a fact
    anybody can check. `Registreeri saatmine` and `+ Koja arvamus` refused one
    since R2-01; this door did not, so the canonical record could say an opinion
    went to nobody and its correction form then refused every save until an
    addressee was invented (ENG-041, docs/adr/0061's 2026-09-26 amendment).

    ``addressees`` is the send form's answer, and it replaces the draft's
    addressees in the same transaction as the send — `teadmiseks` recipients are
    carried through unchanged, the way a correction carries them. ``None`` keeps
    whatever the draft already names. Either way the rule is asked **here**,
    under the Submission's row lock and against the rows the send will report,
    so a crafted POST cannot bypass it; a refusal leaves the draft exactly as it
    was, with no recipient change and no event.

    **Not retroactive, and not in `mark_submission_sent`.** The archive apply
    writes SENT records whose recipient could not be resolved, and those remain
    legitimate history; the rule is about this interactive act only.

    No separate `SUBMISSION_RECIPIENTS_CHANGED` event: choosing who a letter is
    sent to is part of sending it, and the `SUBMISSION_SENT` event names the
    addressees it went to — the same reason `create_submission` records none
    for the recipients a draft is created with.
    """
    lock_open_matter_for_business_write(submission.matter_id)
    locked = lock_submission_for_evidence_integrity(submission.pk)
    # Only a draft's recipients are the send form's to set. Anything else is
    # refused by `mark_submission_sent` below with its own sentence, and must
    # not have its recorded addressees rewritten on the way there.
    if locked.status == SubmissionStatus.DRAFT:
        if addressees is not None:
            set_recipients(
                submission=locked,
                addressees=addressees,
                for_information=_for_information_of(locked),
                actor=actor,
                audit=False,
            )
        if not SubmissionRecipient.objects.addressees().filter(submission=locked).exists():
            raise DomainError(SEND_NEEDS_ADDRESSEE)
    # One operation: the send and the check it schedules read as one act.
    with composer_operation():
        sent = mark_submission_sent(
            submission=submission,
            actor=actor,
            channel=channel,
            reference=reference,
        )
        schedule_follow_up_of(sent, actor=actor)
        answer_initiative_deadline_of(sent, actor=actor)
    _tell_owner_of(sent, actor=actor)
    return sent


@transaction.atomic
def register_sent_opinion_on_open_matter(
    *,
    document: Document,
    version: DocumentVersion,
    title: str,
    kind: str = SubmissionKind.FORMAL_OPINION,
    actor: Any = None,
    recipients: list[Any] | None = None,
    for_information: list[Any] | None = None,
    joint_submitters: list[Any] | None = None,
    channel: str = "",
    reference: str = "",
    summary: str = "",
    sent_at: datetime | None = None,
    sent_at_precision: str = SentAtPrecision.TIMESTAMP,
    further_versions: Sequence[DocumentVersion] = (),
) -> Submission:
    """`Registreeri saatmine` from Dokumendid, on a Matter that is still open.

    **The one that had to be decided rather than assumed.** Registering a send
    records something that already happened, which sounds like exactly the
    retrospective act a closed file should still accept — and at the service
    below it is, because that is how the register import files two and a half
    thousand finished letters. What arrives *here* is different: a person on
    the Dokumendid page, with the file in front of them, creating a canonical
    Submission, its recipients and its send event on a Matter somebody has
    declared finished. That is ordinary business work with a backdated field,
    not an import, and the import's privilege comes from using the import path
    rather than from being a powerful user of the UI.

    So the surface refuses and `register_sent_opinion` does not. If the send is
    real and the file is shut, the answer is to reopen it, register, and close
    it again — which leaves somebody's name on both decisions.

    Every rule the service owns is untouched: `sent_at` is still required and
    still a day the person supplied, the precision is still DATE, at least one
    addressee is still required, and a draft's own final evidence is still not
    a second registration candidate (R2-01).
    """
    lock_open_matter_for_business_write(document.matter_id)
    # The page offers only files no opinion stands on, but it read them before
    # this lock: a second press of the same form waits here for the first and
    # must then find what the first recorded.
    if (
        Submission.objects.filter(matter_id=document.matter_id, status=SubmissionStatus.SENT)
        .filter(Q(final_version=version) | Q(sent_file_rows__version=version))
        .exists()
    ):
        raise DomainError(OPINION_ALREADY_SENT)
    with composer_operation():
        sent = register_sent_opinion(
            document=document,
            version=version,
            title=title,
            kind=kind,
            actor=actor,
            recipients=recipients,
            for_information=for_information,
            joint_submitters=joint_submitters,
            channel=channel,
            reference=reference,
            summary=summary,
            sent_at=sent_at,
            sent_at_precision=sent_at_precision,
            further_versions=further_versions,
        )
        schedule_follow_up_of(sent, actor=actor)
        answer_initiative_deadline_of(sent, actor=actor)
    _tell_owner_of(sent, actor=actor)
    return sent


def _tell_owner_of(sent: Submission, *, actor: Any) -> None:
    """«Arvamus registreeritud» for the Teema's owner, when a colleague did it."""
    from app.notifications.colleague_acts import tell_owner
    from app.notifications.enums import ColleagueAct

    tell_owner(matter=sent.matter, actor=actor, act=ColleagueAct.OPINION, source_id=sent.pk)


def schedule_follow_up_of(submission: Submission, *, actor: Any = None) -> None:
    """The one place a recorded send schedules its `Arvamuse järelkontroll` (docs/adr/0146 §1).

    Called by the two interactive send wrappers above, after the send is
    stamped and inside its transaction — `Märgi saadetuks`,
    `Registreeri saatmine` and `+ Koja arvamus` all arrive through them, so
    every one of them schedules the same check through the same service and no
    view writes one. `mark_submission_sent` and `register_sent_opinion` below
    the wrappers schedule nothing: the archive apply and the importers file
    historical letters through them, and a letter from 2019 is not a task.
    """
    from app.submissions.enums import NOT_AN_OPINION_KINDS
    from app.workflow.follow_ups import schedule_first_check

    # A «no comments» answer asks nothing of anybody, so there is nothing to
    # check on thirty days later (docs/adr/0174).
    if submission.kind in NOT_AN_OPINION_KINDS:
        return
    schedule_first_check(submission=submission, actor=actor)


def answer_initiative_deadline_of(submission: Submission, *, actor: Any = None) -> None:
    """On a `Koja algatus` Teema the interactive send answers its own deadline.

    Called beside `schedule_follow_up_of`, by the same two interactive wrappers,
    so every door that records a proposal going out — `Uus teema` «Märgi
    saadetud Koja arvamuseks», `+ Koja arvamus`, «Registreeri saatmine»,
    «Märgi saadetuks» — leaves the same state behind (QA-WORKFLOW-04,
    docs/adr/0151 amendment of 2026-10-13). An ordinary Teema is untouched here:
    its deadline is a request, answered only by an opinion a person names.
    """
    from app.matters.response_deadlines import answer_initiative_deadline_by_send

    answer_initiative_deadline_by_send(submission=submission, actor=actor)


# ---------------------------------------------------------------------------
# `Märksõnad` and `Seotud ülevaated / uudised` — docs/adr/0093
# ---------------------------------------------------------------------------

#: What a keyword selection says when the chosen tag is not one that may be used
#: today and is not one this Submission already carries.
INACTIVE_TAG_REFUSED = "Märksõna „{name}“ ei ole enam kasutusel. Vali kehtiv märksõna."


def _lock_for_metadata(submission: Submission) -> None:
    """Two people saving one opinion's metadata take turns, in the one lock order.

    What each writes is the difference from what is stored, so it has to be read
    after the other has finished. A deleted opinion takes no more metadata.
    """
    lock_matter_for_evidence_integrity(submission.matter_id)
    locked = lock_submission_for_evidence_integrity(submission.pk)
    if locked.status == SubmissionStatus.REGISTERED_IN_ERROR:
        raise DomainError(NOT_A_RECORDED_SEND)


@transaction.atomic
def set_submission_tags(
    *,
    submission: Submission,
    tags: Any,
    actor: Any = None,
) -> Submission:
    """Replace this opinion's `Märksõnad` with the chosen set.

    Whole-set replacement rather than a diff supplied by the caller, because that
    is what a checkbox list posts: an unticked box is simply absent. What is
    *written* is the difference, which is a separate thing and is the point of
    the two loops below.

    **Nothing here looks at the Matter.** Not its tags, not its policy areas, not
    its title. An opinion's keywords are the opinion's own and are never inherited,
    proposed or completed from the file it hangs off (docs/adr/0093 §1).

    **Nothing here creates a `Tag`.** The vocabulary is governed elsewhere and a
    metadata form is not where new taxonomy gets invented — the same sentence
    `app.matters.matter_edit_services.set_tags` has always carried.

    **A merged spelling resolves; a retired one is refused; an assignment that is
    already here survives both.** A tag chosen for the first time is followed
    through `Tag.canonical()` so the assignment lands on the row that carries
    assignments today, and is refused if what it resolves to is not active. A tag
    **already assigned to this Submission** passes through untouched however the
    vocabulary has moved since — a historical classification must not disappear
    from a record because somebody deprecated a word, and the form offers it back
    as a ticked chip for exactly that reason.

    **A no-op writes nothing.** Re-saving the same selection deletes no row,
    creates no row and records no event: an audit trail in which "somebody opened
    this" reads the same as "somebody changed this" answers neither question.
    """
    _lock_for_metadata(submission)
    existing = {
        assignment.tag_id: assignment
        for assignment in SubmissionTagAssignment.objects.filter(
            submission=submission
        ).select_related("tag")
    }

    chosen: dict[Any, Any] = {}
    for tag in tags:
        if tag is None:
            continue
        if tag.pk in existing:
            # Already on this record. It stays exactly as it is — same row, same
            # actor, same day — and is deliberately *not* re-resolved through
            # `canonical()`: a merge that happened after the assignment was made
            # must not silently move somebody's stated classification.
            chosen[tag.pk] = tag
            continue
        canonical = tag.canonical()
        if not canonical.is_active:
            raise DomainError(INACTIVE_TAG_REFUSED.format(name=canonical.name_et))
        chosen[canonical.pk] = canonical

    now = timezone.now()

    for tag_id, assignment in existing.items():
        if tag_id in chosen:
            continue
        name = assignment.tag.name_et
        key = assignment.tag.key
        assignment.delete()
        record_change_event(
            event_type=ChangeEventType.SUBMISSION_TAG_REMOVED,
            matter=submission.matter,
            actor=actor,
            obj=submission,
            summary=name[:200],
            # The identity and the key, never the letter's own text. What a later
            # reader needs is which keyword moved and on which opinion, and the
            # opinion is `obj` (docs/adr/0093 §3).
            payload={"tag": str(tag_id), "tag_key": key, "submission": str(submission.pk)},
        )

    for tag_id, tag in chosen.items():
        if tag_id in existing:
            continue
        SubmissionTagAssignment.objects.create(
            submission=submission,
            tag=tag,
            # A real account or nothing. `matters.matter_edit_services.set_tags` asks only
            # `is_authenticated`, which the `DepartmentViewer` sentinel also
            # answers true to while having no primary key at all — and a
            # sentinel reaching a foreign key is a crash in a service rather
            # than a refusal a reader can read (`app.core.authorization`).
            assigned_by=actor if getattr(actor, "pk", None) is not None else None,
            assigned_at=now,
        )
        record_change_event(
            event_type=ChangeEventType.SUBMISSION_TAG_ASSIGNED,
            matter=submission.matter,
            actor=actor,
            obj=submission,
            summary=tag.name_et[:200],
            payload={"tag": str(tag_id), "tag_key": tag.key, "submission": str(submission.pk)},
        )
    return submission


@transaction.atomic
def set_submission_website_overviews(
    *,
    submission: Submission,
    overviews: Any,
    actor: Any = None,
) -> Submission:
    """Replace this opinion's `Seotud ülevaated / uudised` with the chosen set.

    Zero, one or many, in both directions: one write-up may cover two letters and
    one letter may be written up twice. Nothing is unique on either side alone and
    nothing elects a primary (docs/adr/0093 §2).

    **Same Matter, or nothing at all.** Every chosen overview must belong to
    `submission.matter`, and one that does not refuses the whole operation — the
    rollback takes the additions that had already been written with it, so a save
    naming three overviews of which one is foreign leaves the record exactly as it
    was. Checked here, under the transaction, rather than only in a form: a browser
    posts whatever it likes and this is the boundary that decides.

    **Removals are scoped to what the actor can see, and that is a rule.** A
    restricted overview is never offered to a reader who may not see it, so its
    link cannot appear in `overviews` — and diffing against *every* stored link
    would then read its absence as a decision to unlink, destroying a relation
    nobody was shown. So the set this operation may remove from is the links whose
    overview is visible to the actor; everything else is left exactly where it is
    (docs/adr/0093 §4). An unauthenticated actor sees nothing and therefore removes
    nothing, which is the safe direction for the same reason.

    **It changes neither endpoint.** No `Submission` status, `sent_at`, recipient
    or final evidence is touched, and no `MatterWebsiteOverview` is published,
    cancelled, re-addressed or deleted. Unlinking removes the join row and that is
    the whole of it.

    **A no-op writes nothing**, exactly as `set_submission_tags` above.
    """
    from app.matters.models import MatterWebsiteOverview

    _lock_for_metadata(submission)
    chosen: dict[Any, Any] = {}
    for overview in overviews:
        if overview is None:
            continue
        if overview.matter_id != submission.matter_id:
            raise DomainError(CROSS_MATTER_OVERVIEW_LINK)
        chosen[overview.pk] = overview

    existing = {
        link.website_overview_id: link
        for link in SubmissionWebsiteOverviewLink.objects.filter(
            submission=submission
        ).select_related("website_overview")
    }
    # Which of the stored links this actor is in a position to have decided about.
    # Read once, as a set of identities, so the loop below asks no question of the
    # database per row.
    removable = set(
        MatterWebsiteOverview.objects.filter(pk__in=list(existing))
        .visible_to(actor)
        .values_list("pk", flat=True)
    )

    now = timezone.now()

    for overview_id, link in existing.items():
        if overview_id in chosen or overview_id not in removable:
            continue
        status = link.website_overview.status
        link.delete()
        record_change_event(
            event_type=ChangeEventType.SUBMISSION_OVERVIEW_UNLINKED,
            matter=submission.matter,
            actor=actor,
            obj=submission,
            payload={
                "overview": str(overview_id),
                "status": status,
                "submission": str(submission.pk),
            },
        )

    for overview_id, overview in chosen.items():
        if overview_id in existing:
            continue
        SubmissionWebsiteOverviewLink.objects.create(
            submission=submission,
            website_overview=overview,
            linked_by=actor if getattr(actor, "pk", None) is not None else None,
            linked_at=now,
        )
        record_change_event(
            event_type=ChangeEventType.SUBMISSION_OVERVIEW_LINKED,
            matter=submission.matter,
            actor=actor,
            obj=submission,
            payload={
                "overview": str(overview_id),
                "status": overview.status,
                "submission": str(submission.pk),
            },
        )
    return submission
