"""Turning an email's attachments into evidence of their own.

An attachment is a file somebody sent. It belongs in the Matter as a Document,
findable and downloadable on its own terms — a lawyer looking for the annex
should not have to know it arrived stapled to a covering message.

What makes that safe is the link back. Every attachment Document records, in a
row rather than a sentence, exactly which message DocumentVersion it came out
of. "Which original email did this PDF come from" has to be answerable years
later, when the parser that knew has been replaced twice and the provenance note
says *saabus e-kirjaga* (Stage-2B brief 25).

Things this module refuses to do:

* **Trust a name.** What a file is called decides nothing on its own: its bytes
  must be that format, and a program, macros or a ZIP holding either is left out
  (`app.documents.file_door`, docs/adr/0269). A file left out never stops the
  message or the files beside it; it is named on the message's page
  (:func:`left_out_parts`), and it stays in the original.
* **Guess the business meaning.** An attachment gets `EMAIL_ATTACHMENT` and
  nothing more specific. Mail arrives from ministries, members, associations and
  colleagues alike, and calling every attachment an incoming official document
  would file half of them wrongly (Stage-2B brief 26).
* **Promote inline resources.** A signature logo is recorded in the message's
  metadata derivative and does not become a Document. Nine of them per forwarded
  thread would bury the two annexes that matter (Stage-2B brief 27).
* **Store an attachment twice.** Re-running extraction on the same message must
  not double the Matter's document count, so an attachment already linked to
  this exact parent version at this exact ordinal is left alone.
* **Store the same bytes on one Teema twice** (owner 18.12.2026). Every reply
  in a forwarded thread carries the earlier messages' attachments again, and a
  signed container of a sent opinion holds the very `.docx` the opinion was
  already filed with. One Teema held the same opinion twelve times. A part
  whose exact bytes (SHA-256) are the current version of a live document on
  the Teema, under the same visibility, is not stored again
  (`_current_copy_on_matter`): the message is linked to that copy instead, so
  `EmailAttachmentLink` still says which e-mails carried it. Outlook-named
  signature pictures (`image001.png` under the signature size cap) are not
  stored at all.
* **Follow a message inside a message forever.** A nested `.eml` is preserved
  whole as its own evidence rather than expanded, which is right — but the
  Document it becomes is itself a message, so the worker extracts *it* next and
  finds the message inside that one. The parser's own depth limit cannot see
  this, because each of those passes is a fresh parse that starts at depth zero;
  the nesting only exists in the chain of `EmailAttachmentLink` rows, and that
  is where it has to be counted (`_nesting_depth`).
"""

from __future__ import annotations

import hashlib
import logging
import posixpath
import uuid
from dataclasses import dataclass, replace
from typing import Any

from django.conf import settings
from django.db import connection
from django.db.models import F, Q

from app.audit.operations import separate_operation
from app.documents.containers import SIGNED_CONTAINER_MIME_TYPE, is_signed_container_version
from app.documents.derivatives import (
    AttachmentDisposition,
    DocumentDerivative,
    EmailAttachmentLink,
)
from app.documents.enums import DerivativeKind, DerivativeStatus, DocumentRole
from app.documents.extraction.base import DerivativePayload, ParsedAttachment
from app.documents.file_door import RefusalReason, look_inside, true_type
from app.documents.filenames import canonical_filename
from app.documents.models import Document, DocumentVersion
from app.documents.services import add_evidence_version, create_document
from app.documents.signature_images import (
    MAX_REPEATED_SIGNATURE_IMAGE_BYTES,
    is_image,
    is_repeated_signature_image,
    is_signature_image,
)
from app.documents.signature_scan import came_in_on_an_earlier_email, parent_html
from app.documents.upload_body import BytesBody
from app.documents.uploads import EXTENSION_MIME_TYPES

logger = logging.getLogger(__name__)

#: Attachment types that are themselves messages, and therefore the ones whose
#: chain has to be bounded. A PDF is a leaf: it becomes one Document and stops.
#: A message becomes a Document the worker will open, find another message in,
#: and repeat — so a 100 MB file of nothing but envelopes could otherwise
#: manufacture hundreds of thousands of Documents and evidence blobs, one worker
#: pass at a time, with every individual pass looking entirely reasonable.
NESTED_MESSAGE_MIME_TYPES: frozenset[str] = frozenset(
    {"message/rfc822", "application/vnd.ms-outlook"}
)

#: The most files one incoming file may bring to its Teema, those inside the
#: messages and containers it carries included. The per-message limit alone
#: multiplies with every level. A message whose files are all its own never
#: reaches this; past it a file is left out and named, like any other.
MAX_FILES_PER_INCOMING_FILE = 200

#: The namespace an e-mail's intake operation is derived in. **Never change it**:
#: the identifier of every e-mail already read is computed from it, and a new
#: value would make an attachment registered after the change a row apart from
#: its siblings registered before it.
EMAIL_INTAKE_OPERATION_NAMESPACE = uuid.UUID("9b1f4c2e-6d0a-5e37-8c41-2f7a90e3d5b6")


def email_intake_operation_id(parent_version: DocumentVersion) -> uuid.UUID:
    """The one operation every attachment of this e-mail is added under.

    **Derived from the message, not drawn at random** (docs/adr/0122 §1). The
    message's own `DocumentVersion` is the stable identity of one received
    e-mail — the same row `EmailAttachmentLink.parent_version` already names — so
    two e-mails can never share an identifier however close together they are
    read, and a later pass over the same message (a forced re-read that finds
    one attachment the last pass skipped) adds to the same `Teema käik` row
    rather than opening a second one for one e-mail.
    """
    return uuid.uuid5(EMAIL_INTAKE_OPERATION_NAMESPACE, str(parent_version.pk))


@dataclass(frozen=True)
class AttachmentDecision:
    """What intake makes of one attachment: the type to store, or why it is left out."""

    mime_type: str = ""
    left_out: RefusalReason | None = None


def decide_attachments(
    *, parent_version: DocumentVersion, attachments: tuple[ParsedAttachment, ...]
) -> dict[int, AttachmentDecision]:
    """Each non-inline attachment's decision, by ordinal. Reads bytes; writes nothing.

    Asked before the publish transaction opens, because looking into a ZIP takes
    time that must not be spent holding the message's row.
    """
    chain_ends: frozenset[str] = frozenset()
    if _nesting_depth(parent_version) >= settings.EXTRACTION_MAX_EMAIL_DEPTH:
        chain_ends = NESTED_MESSAGE_MIME_TYPES
        if is_signed_container_version(parent_version):
            # A container in the innermost message is still opened: it holds the
            # signed letter. A container in a container there is not.
            chain_ends |= {SIGNED_CONTAINER_MIME_TYPE}
    decisions = {
        ordinal: _decide(attachment, chain_ends=chain_ends)
        for ordinal, attachment in enumerate(attachments, start=1)
        if not attachment.inline
    }

    registered = _registered_ordinals(parent_version)
    new = [
        ordinal
        for ordinal, decision in decisions.items()
        if decision.left_out is None and ordinal not in registered
    ]
    if new:
        limit = max(MAX_FILES_PER_INCOMING_FILE, settings.EXTRACTION_MAX_EMAIL_ATTACHMENTS)
        room = max(0, limit - _files_brought_in_with(parent_version, limit=limit))
        for ordinal in new[room:]:
            decisions[ordinal] = AttachmentDecision(left_out=RefusalReason.NESTED_MESSAGE)
    return decisions


def _decide(attachment: ParsedAttachment, *, chain_ends: frozenset[str]) -> AttachmentDecision:
    named = _storable_mime_type(attachment)
    if named is None:
        return AttachmentDecision(left_out=RefusalReason.TYPE)
    if not attachment.content:
        return AttachmentDecision(left_out=RefusalReason.EMPTY)
    if len(attachment.content) > settings.MAX_EVIDENCE_UPLOAD_BYTES:
        return AttachmentDecision(left_out=RefusalReason.TOO_LARGE)
    try:
        mime_type = true_type(named, attachment.content)
        if mime_type is None:
            return AttachmentDecision(left_out=RefusalReason.MISMATCH)
        refusal = look_inside(mime_type, BytesBody(attachment.content))
    except Exception:
        # A file the check itself trips over is one nobody has looked at: left
        # out and named, and the message and its other files go on.
        logger.exception("attachment check failed")
        return AttachmentDecision(left_out=RefusalReason.MISMATCH)
    if refusal is not None:
        return AttachmentDecision(left_out=refusal.reason)
    if mime_type in chain_ends:
        # The chain stops here. Only what can hold more files is refused: a PDF
        # three envelopes deep is still somebody's annex and still worth having,
        # and it cannot extend the chain because nothing opens it looking
        # for more messages.
        return AttachmentDecision(left_out=RefusalReason.NESTED_MESSAGE)
    return AttachmentDecision(mime_type=mime_type)


def _registered_ordinals(parent_version: DocumentVersion) -> set[int]:
    """The parts of this message that already have their row, from this reading or an earlier."""
    return set(
        EmailAttachmentLink.objects.filter(parent_version=parent_version).values_list(
            "ordinal", flat=True
        )
    )


#: Where the message's derivative keeps the files left out (`with_left_out`).
LEFT_OUT_KEY = "left_out"


def with_left_out(
    derivatives: tuple[DerivativePayload, ...],
    *,
    parent_version: DocumentVersion,
    attachments: tuple[ParsedAttachment, ...],
    decisions: dict[int, AttachmentDecision],
) -> tuple[DerivativePayload, ...]:
    """The parse's derivatives, the text one also naming the files left out.

    A file an earlier reading already added is on the Teema whatever today's
    rules say of it, so it is never named.
    """
    registered = _registered_ordinals(parent_version)
    left_out = [
        {
            "filename": canonical_filename(attachments[ordinal - 1].filename),
            "reason": decision.left_out.value,
        }
        for ordinal, decision in decisions.items()
        if decision.left_out is not None and ordinal not in registered
    ]
    if not left_out:
        return derivatives
    return tuple(
        replace(payload, metadata={**payload.metadata, LEFT_OUT_KEY: left_out})
        if payload.kind == DerivativeKind.EXTRACTED_TEXT
        else payload
        for payload in derivatives
    )


def with_left_out_kept(
    derivatives: tuple[DerivativePayload, ...], *, parent_version: DocumentVersion
) -> tuple[DerivativePayload, ...]:
    """The parse's derivatives, naming the same files left out as the live text does.

    For a reading that adds no files (`app.documents.rereading`): what the message's page
    says of its files stays as it is.
    """
    held = _live_text_metadata(parent_version)
    if LEFT_OUT_KEY not in held:
        return derivatives
    return tuple(
        replace(payload, metadata={**payload.metadata, LEFT_OUT_KEY: held[LEFT_OUT_KEY]})
        if payload.kind == DerivativeKind.EXTRACTED_TEXT
        else payload
        for payload in derivatives
    )


def files_without_a_row(
    *,
    parent_version: DocumentVersion,
    attachments: tuple[ParsedAttachment, ...],
    decisions: dict[int, AttachmentDecision],
) -> tuple[int, int]:
    """How many files, and how many pictures, of this message are not on the Teema and
    not refused. Pictures are apart because most are signatures, which are never added."""
    registered = _registered_ordinals(parent_version)
    pictures = [
        is_image(filename=attachments[ordinal - 1].filename, mime_type=decision.mime_type)
        for ordinal, decision in decisions.items()
        if decision.left_out is None and ordinal not in registered
    ]
    return pictures.count(False), pictures.count(True)


@dataclass(frozen=True)
class LeftOutPart:
    filename: str
    reason: str


def _live_text_metadata(version: DocumentVersion) -> dict[str, Any]:
    return (
        DocumentDerivative.objects.filter(
            version=version,
            kind=DerivativeKind.EXTRACTED_TEXT,
            status=DerivativeStatus.ACTIVE,
        )
        .values_list("metadata", flat=True)
        .first()
    ) or {}


def left_out_parts(version: DocumentVersion) -> list[LeftOutPart]:
    """The files of this message or container that were not added, for its page."""
    rows = _live_text_metadata(version).get(LEFT_OUT_KEY) or []
    return [
        LeftOutPart(filename=row["filename"], reason=RefusalReason(row["reason"]).label)
        for row in rows
        if row.get("reason") in RefusalReason.values
    ]


def pictures_drawn_by(
    *,
    parent_version: DocumentVersion,
    attachments: tuple[ParsedAttachment, ...],
    decisions: dict[int, AttachmentDecision],
) -> str:
    """What the message's body draws, read only when a new picture could be one of them.

    The same rule `remove_signature_images` scans stored copies by — drawn by
    `cid:` — so intake and the scan agree on what a signature is (owner
    18.12.2026). A picture with no Content-ID cannot be drawn that way, and one
    over the size both rules stop at is kept whatever draws it.
    """
    registered = _registered_ordinals(parent_version)
    for ordinal, decision in decisions.items():
        attachment = attachments[ordinal - 1]
        if (
            decision.left_out is None
            and ordinal not in registered
            and attachment.content_id
            and len(attachment.content) <= MAX_REPEATED_SIGNATURE_IMAGE_BYTES
            and is_image(filename=attachment.filename, mime_type=decision.mime_type)
        ):
            return parent_html(parent_version)
    return ""


def register_email_attachments(
    *,
    parent_version: DocumentVersion,
    attachments: tuple[ParsedAttachment, ...],
    decisions: dict[int, AttachmentDecision] | None = None,
    drawn: str | None = None,
) -> int:
    """Create a Document per real attachment. Returns how many were new.

    Runs inside the orchestrator's publish transaction, so a failure part way
    leaves neither half-created documents nor a message marked extracted.

    **One e-mail, one addition.** Every attachment is written inside the
    message's own operation (:func:`email_intake_operation_id`), so `Teema käik`
    reads «lisas 8 dokumenti» once for an e-mail carrying eight rather than
    «lisas dokumendi» eight times — the rule an upload of several files follows
    (docs/adr/0121 §6, docs/adr/0122 §1). Each attachment still gets its own
    `Document`, `DocumentVersion`, `EmailAttachmentLink` and its own
    `DOCUMENT_CREATED` / `EVIDENCE_VERSION_ADDED`; the grouping is the
    chronology's reading of them. What is skipped below writes nothing, so the
    count on the row is the attachments that were actually added.
    """
    if decisions is None:
        decisions = decide_attachments(parent_version=parent_version, attachments=attachments)
    existing = _registered_ordinals(parent_version)
    matter = parent_version.document.matter

    if drawn is None:
        drawn = pictures_drawn_by(
            parent_version=parent_version, attachments=attachments, decisions=decisions
        )

    # A signed container's files are what the container *is* — the signed
    # letter and its annexes — not something that arrived with a message, so
    # they are not called e-mail attachments (KO 9.12.2026). Their business
    # role is as unknowable from the wrapper as an attachment's is, so `OTHER`.
    from_container = is_signed_container_version(parent_version)
    visibility = parent_version.document.visibility_override
    seen_here: dict[str, DocumentVersion] = {}
    created = 0

    # Every lock this message needs, in one order whatever order it lists its
    # files in: two messages with the same files read at once then wait for each
    # other in turn, never both at once.
    digests = {
        ordinal: hashlib.sha256(attachments[ordinal - 1].content).hexdigest()
        for ordinal, decision in decisions.items()
        if decision.left_out is None and ordinal not in existing
    }
    for sha256 in sorted(set(digests.values())):
        _serialise_same_bytes(matter_id=matter.pk, sha256=sha256)

    with separate_operation(email_intake_operation_id(parent_version)):
        for ordinal, attachment in enumerate(attachments, start=1):
            if ordinal in existing:
                continue
            if attachment.inline:
                # Counted on the message's EMAIL_METADATA derivative and otherwise
                # left alone. It is part of how the message draws itself, not
                # something anybody sent, and it gets no Document and no link row.
                continue

            decision = decisions[ordinal]
            if decision.left_out is not None:
                # The message is still evidence and still read; one file the store
                # does not take is left out and named on the message's page
                # (`with_left_out`) rather than failing the whole intake (ENG-033).
                logger.info(
                    "attachment skipped version=%s ordinal=%d reason=%s",
                    parent_version.pk,
                    ordinal,
                    decision.left_out.value,
                )
                continue
            mime_type = decision.mime_type

            if is_signature_image(
                filename=attachment.filename,
                mime_type=mime_type,
                size=len(attachment.content),
                content_id=attachment.content_id,
                html=drawn,
            ):
                # Outlook's own name for a picture it put in the body
                # (`image001.png`) and small enough to be a logo or a banner: a
                # signature, which every reply in a thread carries again. The same
                # rule `remove_signature_images` found the stored ones by (KO
                # 9.12.2026), now asked before storing (owner 18.12.2026). It stays
                # in the original message and its metadata lists it.
                logger.info(
                    "attachment skipped version=%s ordinal=%d reason=signature_image",
                    parent_version.pk,
                    ordinal,
                )
                continue

            digest = digests[ordinal]
            if is_repeated_signature_image(
                filename=attachment.filename,
                mime_type=mime_type,
                size=len(attachment.content),
                content_id=attachment.content_id,
                html=drawn,
                seen_before=digest not in seen_here and came_in_on_an_earlier_email(digest),
            ):
                # A larger banner (100–300 KB) that every message of a sender
                # carries: these exact bytes are already stored from another
                # message, so this copy is the signature again, not an annex
                # (owner 18.12.2026). A picture seen for the first time is kept.
                logger.info(
                    "attachment skipped version=%s ordinal=%d reason=repeated_signature_image",
                    parent_version.pk,
                    ordinal,
                )
                continue
            same = seen_here.get(digest) or _current_copy_on_matter(
                matter=matter, sha256=digest, visibility_override=visibility
            )
            if same is not None:
                # The Teema already holds these exact bytes — from an earlier
                # message of the same thread, an earlier copy of the same signed
                # container, or the opinion's own filing. A second Document would
                # only be a second «lisas dokumendi» row for the same paper, so
                # the message is linked to the copy the Teema has: "which e-mails
                # carried this file" stays a query (owner 18.12.2026).
                EmailAttachmentLink.objects.create(
                    parent_version=parent_version,
                    attachment_version=same,
                    ordinal=ordinal,
                    declared_filename=attachment.filename[:400],
                    content_id=attachment.content_id[:200],
                    disposition=AttachmentDisposition.ATTACHMENT,
                )
                logger.info(
                    "attachment linked to existing version=%s ordinal=%d existing=%s",
                    parent_version.pk,
                    ordinal,
                    same.pk,
                )
                continue

            # NFC, and bounded with the extension kept: `Document.title` and the
            # stored filename are varchar(400), and a longer machine-generated name
            # was a database error that took the whole message down (ENG-033,
            # ENG-088). The declared name is kept as declared on the link row.
            filename = canonical_filename(attachment.filename)
            document = create_document(
                matter=matter,
                title=filename or f"Manus {ordinal}",
                role=DocumentRole.OTHER if from_container else DocumentRole.EMAIL_ATTACHMENT,
                created_by=parent_version.uploaded_by,
                visibility_override=parent_version.document.visibility_override,
                provenance_note=(
                    f"Fail digiallkirjastatud ümbrikust {parent_version.original_filename} "
                    f"(#{ordinal})."
                    if from_container
                    else f"Manus e-kirjast {parent_version.original_filename} (#{ordinal})."
                ),
            )
            version = add_evidence_version(
                document=document,
                content=attachment.content,
                original_filename=filename or f"manus-{ordinal}",
                mime_type=mime_type,
                uploaded_by=parent_version.uploaded_by,
                acquired_at=parent_version.acquired_at,
                source_identifier=str(parent_version.pk),
            )
            EmailAttachmentLink.objects.create(
                parent_version=parent_version,
                attachment_version=version,
                ordinal=ordinal,
                declared_filename=attachment.filename[:400],
                content_id=attachment.content_id[:200],
                disposition=AttachmentDisposition.ATTACHMENT,
            )
            seen_here[digest] = version
            created += 1

    return created


def _serialise_same_bytes(*, matter_id: Any, sha256: str) -> None:
    """Make two workers storing the same bytes on one Teema take turns.

    Two messages of one thread read at the same moment would each find no copy
    and each store one. A transaction-scoped advisory lock on (Teema, digest)
    makes the second wait for the first to commit and then find its copy. Not a
    row lock on the Matter: the orchestrator may already hold the message's
    `Document` row, and `Matter → Document` is the one lock order.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            [f"email-intake:{matter_id}:{sha256}"],
        )


def _current_copy_on_matter(
    *, matter: Any, sha256: str, visibility_override: Any
) -> DocumentVersion | None:
    """The live document on this Teema whose **current** bytes are these, if any.

    Only a live document counts (a removed one was taken out on purpose); only
    its current version (an attachment equal to a superseded v1 of a document
    now at v2 is a different paper today, and is stored); and only one under the
    same visibility — "" and NULL alike — so a copy kept narrower than the
    message that carried it never makes the attachment disappear for a reader
    who may see the message.
    """
    if visibility_override in ("", None):
        same_visibility = Q(document__visibility_override="") | Q(
            document__visibility_override__isnull=True
        )
    else:
        same_visibility = Q(document__visibility_override=visibility_override)
    return (
        DocumentVersion.objects.filter(
            same_visibility,
            document__matter=matter,
            document__removed_at__isnull=True,
            document__current_version=F("pk"),
            sha256=sha256,
        )
        .order_by("created_at")
        .first()
    )


def _nesting_depth(version: DocumentVersion) -> int:
    """How many messages this binary already arrived inside.

    Walks the `EmailAttachmentLink` chain upward. Bounded by the limit itself
    plus one — the walk stops as soon as it has counted enough to refuse, so a
    corpus that somehow already contains a deep chain cannot make this query
    expensive.

    Zero for a message somebody uploaded directly, which is the ordinary case
    and costs one indexed lookup that misses.
    """
    limit = settings.EXTRACTION_MAX_EMAIL_DEPTH
    depth = 0
    current = version.pk
    while depth <= limit:
        parent = (
            EmailAttachmentLink.objects.filter(attachment_version_id=current)
            .values_list("parent_version_id", flat=True)
            .first()
        )
        if parent is None:
            return depth
        depth += 1
        current = parent
    return depth


def _files_brought_in_with(version: DocumentVersion, *, limit: int) -> int:
    """How many files the file ``version`` arrived in has brought so far, ``limit`` at most.

    Up the `EmailAttachmentLink` chain to the file somebody actually added, then
    down through everything read out of it. Bounded by ``limit`` on the way down;
    on the way up a file is never visited twice.
    """
    top = version.pk
    above = {top}
    while True:
        parent = (
            EmailAttachmentLink.objects.filter(attachment_version_id=top)
            .order_by("created_at", "pk")
            .values_list("parent_version_id", flat=True)
            .first()
        )
        if parent is None or parent in above:
            break
        above.add(parent)
        top = parent

    found: set[Any] = set()
    level: set[Any] = {top}
    while level and len(found) < limit:
        level = (
            set(
                EmailAttachmentLink.objects.filter(parent_version_id__in=level).values_list(
                    "attachment_version_id", flat=True
                )
            )
            - found
            - {top}
        )
        found |= level
    return min(len(found), limit)


def _storable_mime_type(attachment: ParsedAttachment) -> str | None:
    """What the evidence store should record for this attachment.

    The message's own claim about an attachment's type is not trusted: it is
    attacker-controlled in exactly the same way a browser's Content-Type is, and
    the upload path already refuses to believe that one. The extension decides,
    against the same allowlist, and a type outside it means the attachment is
    not stored at all.
    """
    extension = posixpath.splitext(attachment.filename.lower())[1]
    declared = EXTENSION_MIME_TYPES.get(extension)
    if declared is not None:
        return declared
    return None


def parent_email_of(version: DocumentVersion, *, viewer: Any) -> EmailAttachmentLink | None:
    """The message this exact binary arrived in, if it arrived in one.

    Only one this reader may open, through `Document.visible_to` — the same
    rule as the page it links to. That excludes one taken off its Matter
    (docs/adr/0120), and one whose own visibility is stricter than the
    attachment's: intake copies the message's restriction onto each
    attachment, but a stored copy is not the rule (`app.core.authorization`).
    """
    return (
        EmailAttachmentLink.objects.filter(
            attachment_version=version,
            parent_version__document__in=Document.objects.visible_to(viewer),
        )
        .select_related("parent_version", "parent_version__document")
        .first()
    )


def attachments_of(version: DocumentVersion, *, viewer: Any) -> Any:
    return (
        EmailAttachmentLink.objects.filter(
            parent_version=version,
            disposition=AttachmentDisposition.ATTACHMENT,
            # Only attachments this reader may open: not one removed as a
            # mistaken file (docs/adr/0120), and not one whose own visibility
            # is stricter than the message's. Its filename and size are what
            # this list shows, and a filename is restricted content.
            attachment_version__document__in=Document.objects.visible_to(viewer),
        )
        .select_related("attachment_version", "attachment_version__document")
        .order_by("ordinal")
    )
