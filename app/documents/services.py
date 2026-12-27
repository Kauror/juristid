"""Evidence capture.

The only supported way to create evidence is ``add_evidence_version``. It
allocates the version number under a row lock on the logical Document, writes
the bytes to a key that cannot collide, and removes the stored object again if
the surrounding database work does not survive.

Ordering matters: the bytes are written **before** the row that describes them.
The alternative — row first, bytes on commit — can leave a DocumentVersion
claiming evidence that does not exist, which is an integrity hole. An orphaned
blob is recoverable and detectable; a row pointing at nothing is neither.
"""

from __future__ import annotations

import hashlib
import logging
import posixpath
import uuid
from collections.abc import Iterable, Sequence
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.core.files.storage import storages
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.services import record_change_event
from app.core.enums import Visibility, validate_visibility_override
from app.core.errors import DomainError
from app.core.ids import uuid7
from app.core.web_addresses import normalize_web_address
from app.documents.containers import is_signed_container_version, recorded_mime_type
from app.documents.enums import DocumentRole, ExtractionState
from app.documents.file_door import UnpackingBudget
from app.documents.filenames import canonical_filename
from app.documents.limits import WORKING_DOCUMENT_URL_MAX_LENGTH
from app.documents.models import Document, DocumentVersion
from app.documents.upload_body import BytesBody, UploadBody, store_body
from app.matters.locks import lock_open_matter_for_business_write
from app.matters.models import Matter

logger = logging.getLogger(__name__)

#: What an evidence write takes: bytes a caller holds, or an upload body that is
#: streamed from where it already is (docs/adr/0182).
EvidenceContent = bytes | UploadBody

#: Refused when the bytes written are not the ones recorded earlier (a staged
#: file's checksum). The same words staging promotion has always used.
EVIDENCE_CHANGED = "Faili „{name}” sisu on muutunud. Vali see uuesti."

#: The column's own bound, read off the model so the two cannot drift.
_EXTRACTION_NOTE_LENGTH: int = DocumentVersion._meta.get_field("extraction_note").max_length or 300

#: Roles `↑ Lae dokument` refuses outright, not merely leaves off its menu.
#:
#: `KODA_SUBMISSION_FINAL` — «Arvamus». A file uploaded under it was an opinion
#: nobody had said was sent, and the one control that could say so was the
#: `Dokumendid` block this set of roles was narrowed alongside. The role itself
#: is untouched: stored rows keep it, the `Roll` filter still finds them, and
#: `Koja arvamus` and the archive apply still write it — each together with the
#: send it is the evidence of (docs/adr/0061, amendment of 2026-09-27).
UPLOAD_REFUSED_ROLES: frozenset[str] = frozenset({DocumentRole.KODA_SUBMISSION_FINAL})

OPINION_UPLOAD_REFUSAL = (
    "Koja arvamus lisatakse teema lehel: Lisa teemale → Koja arvamus. "
    "Seal salvestatakse fail koos saatmise kuupäeva ja adressaatidega."
)

#: Roles a person may not file a *new* upload as, however many the model holds.
#:
#: `OUTCOME_EVIDENCE` — «Tulemuse tõend» — is a claim about what happened to a
#: proposal after Koda wrote about it, and a file is almost never that at the
#: moment somebody is uploading it. On the menu it read as a plausible tenth
#: option beside nine descriptions of what a file *is*, and picking it filed a
#: document under an assertion nobody had made.
#:
#: An exclusion from a menu and nothing else. The value stays in
#: :class:`~app.documents.enums.DocumentRole`, documents already carrying it
#: stay valid and render their stored label everywhere they always did, the
#: `Roll` filter still offers it so those documents remain findable, and no
#: migration is involved. Here rather than in the Dokumendid view since
#: docs/adr/0120, because `Muuda liiki` offers the same vocabulary the upload
#: does and one set is what keeps the two from drifting.
UPLOAD_ROLES_NOT_OFFERED: frozenset[str] = frozenset({DocumentRole.OUTCOME_EVIDENCE})

# -- Correcting a document (docs/adr/0120, UQ-12) ----------------------------
#
# What a person may do about a file once it is on the Matter, and — stated once,
# for the page that offers the act and for the service that performs it — what
# refuses each act. The evidence architecture is not touched by any of them: no
# byte is rewritten, no `DocumentVersion` is removed, and a letter that went out
# stays exactly the letter that went out.

#: A sent opinion's letter. The standing opinion is what Koda said; its file is
#: the proof of the exact words, and the way to undo a mistaken one is the
#: row's × («Kustuta», since 2026-12-16),
#: which is named so the reader knows what to do.
SENT_OPINION_EVIDENCE = (
    "See fail on saadetud Koja arvamuse tõend: just see fail läks välja ja jääb "
    "arvamuse juurde. Kui arvamus või selle fail on vale, kustuta "
    "arvamus kõigepealt (Tegevused → arvamuse rida → ×); õige arvamus "
    "registreeritakse uuena."
)
#: A superseded opinion's letter, or the chosen text of one still being prepared.
KEPT_OPINION_EVIDENCE = (
    "See fail on Koja arvamuse tõend (asendatud või koostamisel arvamus) ja jääb "
    "selle arvamuse juurde."
)
#: A withdrawn opinion's letter may leave the list, but it is not revised or
#: reclassified: it is still the record of what went out before the withdrawal.
WITHDRAWN_OPINION_EVIDENCE = (
    "See fail on tagasi võetud Koja arvamuse tõend. Saadetud faili ei parandata ega "
    "liigitata ümber; õige arvamus registreeritakse uuena."
)
DOCUMENT_UNDER_LEGAL_HOLD = "Dokumendile on seatud säilitamiskohustus, seega ei saa seda eemaldada."
#: The file is the only source a recorded feedback or position still has
#: (docs/adr/0084 §3, docs/adr/0167 §1). Names the way out: give the record
#: its words or its address first, then the file may go.
DOCUMENT_IS_LAST_POSITION_SOURCE = (
    "See fail on tagasiside või seisukoha ainus allikas: kirjel ei ole teksti ega "
    "linki. Kirjuta kirjele enne seisukoht või lisa link (Tegevused → kirje → "
    "Muuda); siis saab faili eemaldada."
)
DOCUMENT_ROLE_NOT_OFFERED = "Seda liiki ei saa dokumendile valida."
#: The confirmation a removal answers with, for the view's message.
DOCUMENT_REMOVED_MESSAGE = "Dokument on teema dokumentide hulgast eemaldatud."


def offered_document_roles(current: str = "") -> list[tuple[str, str]]:
    """The roles a person may file a document as — on upload, or by correcting it.

    `Muuda liiki` and `↑ Lae dokument` offer one vocabulary, so a role a person
    could upload under is a role they can correct to and nothing else is. The
    document's own stored role is kept in the list even when it is no longer
    offered (`Tulemuse tõend`, `Arvamus`), so the select can say what the file
    is now rather than silently showing something else.
    """
    return [
        (value, label)
        for value, label in DocumentRole.choices
        if value == current
        or (value not in UPLOAD_ROLES_NOT_OFFERED and value not in UPLOAD_REFUSED_ROLES)
    ]


def opinion_evidence_statuses(document: Document) -> set[str]:
    """The statuses of every opinion standing on one of this document's versions.

    `Submission.final_version` — the exact bytes a send stands on — is the one
    tie between a file and a letter the evidence architecture keeps (ADR 0040,
    DATA-001), and a send's further files are the same tie for a letter that
    went out as several files (docs/adr/0144 §5). Read from the plain manager
    and unscoped: this decides whether an act on the file may happen at all,
    never what a reader is shown.
    """
    from django.db.models import Q

    from app.submissions.models import Submission

    return set(
        Submission.objects.filter(
            Q(final_version__document=document) | Q(sent_file_rows__version__document=document)
        ).values_list("status", flat=True)
    )


def _opinion_refusal(statuses: set[str], *, withdrawn_blocks: bool) -> str:
    from app.submissions.enums import SubmissionStatus

    if SubmissionStatus.SENT in statuses:
        return SENT_OPINION_EVIDENCE
    if statuses & {SubmissionStatus.SUPERSEDED, SubmissionStatus.DRAFT}:
        return KEPT_OPINION_EVIDENCE
    if withdrawn_blocks and SubmissionStatus.WITHDRAWN in statuses:
        return WITHDRAWN_OPINION_EVIDENCE
    return ""


def new_version_refusal(document: Document, statuses: set[str] | None = None) -> str:
    """Why `Lisa uus versioon` may not add a version to this file, or "".

    A sent letter is not revised after the fact: a second version would become
    the file's *current* bytes, so the Dokumendid row badged `Arvamus` would
    open a text that never went out while the opinion itself still stands on
    the first. The opinion's own record never moves — `final_version` pins the
    exact version — but the page would contradict it.

    ``statuses`` lets the page that asks all three questions read the opinions
    once (`opinion_evidence_statuses`).
    """
    if statuses is None:
        statuses = opinion_evidence_statuses(document)
    return _opinion_refusal(statuses, withdrawn_blocks=True)


def role_change_refusal(document: Document, statuses: set[str] | None = None) -> str:
    """Why `Muuda liiki` may not reclassify this file, or ""."""
    if statuses is None:
        statuses = opinion_evidence_statuses(document)
    return _opinion_refusal(statuses, withdrawn_blocks=True)


def removal_refusal(document: Document, statuses: set[str] | None = None) -> str:
    """Why `Eemalda` may not take this file off the Matter, or "".

    **A standing opinion's letter stays** — sent, superseded, or the chosen text
    of one being prepared. A sent one names the way out: withdraw the opinion,
    after which its letter may leave the list like any mistaken upload, the
    withdrawn `Submission` keeping its `final_version` pointer and the bytes
    staying in the evidence store (`PROTECT`). **A legal hold** outlives a
    person's decision that a file does not belong, the rule deleting a Matter
    applies to its documents (`app.matters.deletion`).

    **The last source of a recorded position stays** (QA-SUBDOCS-02,
    docs/adr/0167 §1). A `Meile saadetud tagasiside` or `Teiste arvamus` whose
    only source is this file — no written `Seisukoht`, no address, no other
    live file — would be left holding none of the three docs/adr/0084 §3
    requires. Refused rather than repaired: the person adds the words or the
    link through `Muuda` first, and then the file may go.
    """
    if statuses is None:
        statuses = opinion_evidence_statuses(document)
    refusal = _opinion_refusal(statuses, withdrawn_blocks=False)
    if refusal:
        return refusal
    if document.legal_hold:
        return DOCUMENT_UNDER_LEGAL_HOLD
    from app.matters.position_sources import positions_resting_only_on

    if positions_resting_only_on(document):
        return DOCUMENT_IS_LAST_POSITION_SOURCE
    return ""


def _locked_document(document: Document) -> Document:
    """The document's own row, re-read under a lock after the Matter's.

    `Matter → Document` is the one lock order (`app/matters/locks.py`); the
    refusals above are then asked of the row as it is now rather than as the
    page that posted saw it.
    """
    return Document._base_manager.select_for_update(no_key=True).get(pk=document.pk)


# Business formats the department actually exchanges. Anything else is refused
# rather than stored and hoped about (master specification 15.6).
#
# Two lists guard two different doors, and conflating them would be a mistake in
# one direction or the other. `app/documents/uploads.py` decides what a *browser*
# may push at us and stays narrow. This one decides what the evidence store will
# hold, and the historical corpus adds formats to it — Office templates, legacy
# word processing, the old DigiDoc envelope — that arrived from an archive whose
# every byte was hashed before this code ran. Storing them is not the same as
# accepting them from a stranger (docs/adr/0015).
ALLOWED_EVIDENCE_MIME_TYPES: frozenset[str] = frozenset(
    {
        "application/pdf",
        "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-outlook",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "message/rfc822",
        "text/plain",
        "text/csv",
        "image/png",
        "image/jpeg",
        "application/zip",
        # ASiC-E, as `.asice` and as `.bdoc`: through both doors since
        # docs/adr/0125, because the Chamber sends and receives its letters in
        # them. Preserved exactly and parsed by nothing: unpacking a signed
        # container to index the document inside it would mean presenting the
        # extract as the evidence, which inverts the one relationship this
        # system is built on (Stage-2D brief 24).
        "application/vnd.etsi.asic-e+zip",
        # -- the historical corpus ----------------------------------------
        # Preserved exactly; DigiDoc's files are read since 21.12.2026
        # (`app.documents.extraction.ddoc`), the container stays the evidence.
        "application/x-ddoc",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.template",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.template",
        "application/rtf",
        "text/html",
        "application/xml",
        "application/vnd.oasis.opendocument.text",
        "application/vnd.oasis.opendocument.spreadsheet",
        "image/gif",
        "image/tiff",
        "image/bmp",
        "image/webp",
        "video/mp4",
        "application/x-mspublisher",
        "application/vnd.visio",
        "application/onenote",
        "application/octet-stream",
    }
)


def evidence_storage() -> Any:
    return storages[settings.EVIDENCE_STORAGE_ALIAS]


def evidence_prefix(document: Document) -> str:
    return posixpath.join(str(document.matter_id), str(document.id))


def _storage_key(document: Document, version_number: int, version_id: uuid.UUID) -> str:
    """A key that two concurrent writers cannot produce twice.

    The version number comes from a locked allocation and the version id is a
    fresh UUIDv7, so the key is unique even if a retry re-uses a number.
    """
    return posixpath.join(evidence_prefix(document), f"{version_number:04d}-{version_id}")


@transaction.atomic
def create_document(
    *,
    matter: Matter,
    title: str,
    role: str = DocumentRole.OTHER,
    created_by: Any = None,
    visibility_override: str = "",
    **extra: Any,
) -> Document:
    if not title.strip():
        raise DomainError("Dokument vajab pealkirja.")
    if role not in DocumentRole.values:
        raise DomainError(f"Tundmatu dokumendi roll {role!r}.")
    try:
        validate_visibility_override(visibility_override)
    except ValueError as error:
        raise DomainError(str(error)) from error

    document = Document(
        matter=matter,
        title=title.strip(),
        role=role,
        created_by=created_by,
        visibility_override=visibility_override,
        **extra,
    )
    document.save()

    record_change_event(
        event_type=ChangeEventType.DOCUMENT_CREATED,
        matter=matter,
        actor=created_by,
        obj=document,
        summary=document.title[:200],
        payload={"role": document.role},
    )
    return document


#: What a second save of the same drawn Dokumendid form is told. Not a
#: failure: the document the first save added is on the page it lands on.
DOCUMENT_FORM_ALREADY_SAVED = "See vorm on juba salvestatud — teist dokumenti ei lisatud."


class DocumentFormAlreadySaved(DomainError):
    """The drawn form's `salvestus` token was spent by an earlier save of it."""


def spend_document_form(matter: Matter, token: Any, purpose: str) -> None:
    """Spend a drawn Dokumendid form's one-time token, or refuse its second save.

    The mechanism every compact door uses (`MatterSaveOnce`, docs/adr/0135,
    docs/adr/0167 amendment of 2026-10-17): the token is inserted inside the
    save's transaction before anything else is written, so a double click, a
    retried request or a resubmit of `↑ Lae dokument` / `SharePointi viide`
    finds it spent and writes no second Document. The primary key serialises
    two concurrent presses even where no Matter lock is taken (a SharePoint
    reference is outside the closed-Matter boundary). A refused save rolls the
    token back with everything else. ``None`` — a POST with no token, which no
    drawn form sends — is not guarded.
    """
    if token is None:
        return
    from django.db import IntegrityError

    from app.matters.models import MatterSaveOnce

    try:
        with transaction.atomic():
            MatterSaveOnce.objects.create(token=token, matter=matter, purpose=purpose)
    except IntegrityError as error:
        raise DocumentFormAlreadySaved(DOCUMENT_FORM_ALREADY_SAVED) from error


@transaction.atomic
def link_working_document(
    *,
    matter: Matter,
    title: str,
    web_url: str,
    created_by: Any = None,
    item_id: str = "",
    site_path: str = "",
    once_token: Any = None,
) -> Document:
    """Point at a living working file, without pretending it is evidence.

    A `Document` with `role=WORKING_DOCUMENT` and a SharePoint URL, which is
    exactly what the model has always been able to hold — the only thing that
    was missing was a way for a person to create one. Nothing about it is
    evidence: no bytes are captured, no checksum exists, `current_version` stays
    null, and `has_working_document` is what the Dokumendid tab reads to render
    it dashed and marked as living rather than solid and authoritative
    (master specification 8.6, 15.3; Teema redesign §23.3).

    `item_id` is the SharePoint item identifier when somebody has it. It is
    optional because the ordinary way a lawyer gets one of these links is by
    copying it out of the browser, and demanding an internal identifier they
    would have to go and look up is how a control stops being used. What it is
    *not* is decoration: `has_working_document` reads `sharepoint_item_id`, so a
    row created without one is stamped with a deterministic placeholder derived
    from the URL rather than left to read as an evidence document with no file.
    """
    clean_title = (title or "").strip()
    if not clean_title:
        raise DomainError("Töödokument vajab nime.")
    if len(clean_title) > DOCUMENT_TITLE_MAX:
        raise DomainError(DOCUMENT_TITLE_TOO_LONG)

    # The product's one web-address rule (docs/adr/0121 §5): `https://` is
    # added to an address pasted without one, a scheme somebody typed is kept,
    # and anything that is not an http(s) host is refused in this box's words.
    # The length is this column's own check below, worded with the measured
    # length, so the shared rule is asked for none. Userinfo is refused: the
    # address is pasted now, from a SharePoint page somebody has open, and there
    # is no correction path that could need to keep an older one (owner decision
    # D10, docs/adr/0085 §2 amendment of 2026-10-17).
    url = normalize_web_address(
        web_url,
        max_length=None,
        reject_credentials=True,
        not_a_url="Viide peab sisaldama veebiaadressi.",
        not_web_scheme="Viide peab algama http:// või https:// aadressiga.",
    )
    if not url:
        raise DomainError("Viide peab sisaldama veebiaadressi.")
    # Refuse, never shorten. This used to be `url[:1000]` on the way into the
    # column, which stored a broken link under a success message and threw away
    # the only copy of the part it cut (app/documents/limits.py).
    if len(url) > WORKING_DOCUMENT_URL_MAX_LENGTH:
        raise DomainError(
            f"Viide on liiga pikk: {len(url)} märki, lubatud on {WORKING_DOCUMENT_URL_MAX_LENGTH}."
        )

    identifier = (item_id or "").strip() or f"url:{hashlib.sha256(url.encode()).hexdigest()[:32]}"

    # The drawn form, once (`spend_document_form`): after the refusals above,
    # so a refused save spends nothing, and before the row.
    spend_document_form(matter, once_token, "toodokument")
    return create_document(
        matter=matter,
        title=clean_title,
        role=DocumentRole.WORKING_DOCUMENT,
        created_by=created_by,
        sharepoint_web_url=url,
        sharepoint_item_id=identifier[:200],
        sharepoint_site_id=(site_path or "").strip()[:200],
        sharepoint_observed_at=timezone.now(),
    )


@transaction.atomic
def add_evidence_version(
    *,
    document: Document,
    content: EvidenceContent,
    original_filename: str,
    mime_type: str,
    uploaded_by: Any = None,
    expected_sha256: str = "",
    acquired_at: Any = None,
    source_path: str = "",
    source_url: str = "",
    source_identifier: str = "",
    sharepoint_item_version: str = "",
    extraction_state: str = ExtractionState.PENDING,
    extraction_note: str = "",
    make_current: bool = True,
) -> DocumentVersion:
    """Store one immutable binary as the next version of ``document``.

    ``extraction_state`` is the caller's when the caller already knows. Every
    ordinary upload leaves it ``PENDING`` — nothing has read the bytes — but a
    file promoted out of `Uus teema` while the form offered its reading was read
    for that form, and saying so is what keeps a corpus run from reading it a
    second time (``INTAKE_READ``; app/matters/intake_staging.py, docs/adr/0072).
    ``extraction_note`` goes with it: a version that arrives already FAILED
    must say why, or nobody can (DX-4). Truncated to the column, as every
    other writer of that note does.

    There is no ``malware_scan_state`` parameter. The column still exists on
    the model and still defaults to ``PENDING``, and nothing anywhere reads it
    (app/documents/enums.py, docs/adr/0072).

    ``content`` is bytes or an upload body (`app.documents.upload_body`). Either
    way it is **streamed** into the store and hashed on the way through, so the
    checksum on the row is of exactly the bytes written and an upload door
    never holds a whole file in memory (csf_35546c06657fae7b9935969d,
    docs/adr/0182). ``expected_sha256`` is a checksum recorded earlier for the
    same bytes — a staged file's — and a write that does not match it is
    discarded and refused.
    """
    body = content if isinstance(content, UploadBody) else BytesBody(content)
    if mime_type not in ALLOWED_EVIDENCE_MIME_TYPES:
        raise DomainError(f"MIME type {mime_type!r} is not an accepted evidence format.")
    if body.size == 0:
        raise DomainError("Refusing to store an empty evidence file.")
    if body.size > settings.MAX_EVIDENCE_UPLOAD_BYTES:
        raise DomainError(
            f"Evidence file exceeds the {settings.MAX_EVIDENCE_UPLOAD_BYTES} byte limit."
        )
    # An importer that could not name the type must not leave a PDF, Word or Excel
    # file unreadable for good: the column cannot be corrected later (DA-15).
    mime_type = recorded_mime_type(filename=original_filename, mime_type=mime_type, body=body)

    # Serialise version allocation for this logical document. Concurrent
    # callers queue here rather than racing to the same version number.
    #
    # `FOR NO KEY UPDATE` (ENG-027), which still makes two uploads take turns.
    # Saving the new current version fires the document's search refresh, and
    # when an earlier version has ACTIVE extracted text that refresh takes the
    # rebuild gate's shared side. A rebuild holds the gate exclusively and needs
    # `FOR KEY SHARE` on this row at COMMIT for the fragments it re-inserted;
    # plain `FOR UPDATE` blocked it and the two deadlocked (app/matters/locks.py).
    locked = Document.objects.select_for_update(no_key=True).get(pk=document.pk)

    next_number = (locked.versions.aggregate(highest=Max("version_number"))["highest"] or 0) + 1
    version_id = uuid7()
    key = _storage_key(locked, next_number, version_id)

    storage = evidence_storage()
    if storage.exists(key):
        raise DomainError(f"Refusing to overwrite an existing stored object at {key!r}.")

    # Streamed and hashed in one pass; a partial or short write leaves nothing.
    stored_key, digest = store_body(storage, key, body)

    try:
        if expected_sha256 and digest != expected_sha256:
            raise DomainError(EVIDENCE_CHANGED.format(name=original_filename))
        version = DocumentVersion.objects.create(
            id=version_id,
            document=locked,
            version_number=next_number,
            storage_key=stored_key,
            original_filename=canonical_filename(original_filename),
            mime_type=mime_type,
            size_bytes=body.size,
            sha256=digest,
            uploaded_by=uploaded_by,
            acquired_at=acquired_at or timezone.now(),
            source_path=source_path,
            source_url=source_url,
            source_identifier=source_identifier,
            sharepoint_item_version=sharepoint_item_version,
            extraction_state=extraction_state,
            extraction_note=extraction_note[:_EXTRACTION_NOTE_LENGTH],
        )

        if make_current:
            locked.current_version = version
            locked.save(update_fields=["current_version", "updated_at"])

        record_change_event(
            event_type=ChangeEventType.EVIDENCE_VERSION_ADDED,
            matter=locked.matter,
            actor=uploaded_by,
            obj=version,
            summary=original_filename[:200],
            payload={
                "document": str(locked.id),
                "version": next_number,
                "sha256": digest,
                "size_bytes": body.size,
            },
        )
    except BaseException:
        # The bytes were written but the record describing them will not
        # survive, so the object must not survive either.
        _discard_stored_object(storage, stored_key)
        raise

    # Residual case: a caller that wraps this call in a larger transaction and
    # rolls back *after* it returns leaves the stored object behind. Django has
    # no rollback hook to catch that, and deferring the write to commit would
    # trade an orphaned object for a version row pointing at missing bytes,
    # which is worse. `manage.py prune_orphaned_evidence` finds and removes it.

    # Keep the in-memory object the caller passed in consistent with the row.
    if make_current:
        document.current_version = version
    return version


def _discard_stored_object(storage: Any, key: str) -> None:
    """Best-effort removal of a stored object whose record did not survive.

    A failure to delete is logged and leaves an orphan, rather than raising an
    exception that would mask the original error. `prune_orphaned_evidence`
    finds those.
    """
    try:
        storage.delete(key)
    except Exception:
        logger.exception("Could not remove orphaned evidence object %s", key)


@transaction.atomic
def set_legal_hold(
    *, document: Document, on: bool, reason: str = "", actor: Any = None
) -> Document:
    if on and not reason.strip():
        raise DomainError("A legal hold requires a written reason.")

    document.legal_hold = on
    document.legal_hold_reason = reason.strip() if on else ""
    document.legal_hold_set_at = timezone.now() if on else None
    document.legal_hold_set_by = actor if on else None
    document.save(
        update_fields=[
            "legal_hold",
            "legal_hold_reason",
            "legal_hold_set_at",
            "legal_hold_set_by",
            "updated_at",
        ]
    )
    return document


# ---------------------------------------------------------------------------
# Evidence for one exact record
# ---------------------------------------------------------------------------

#: The keyword each linkable record is named by, keyed on its model label. One
#: mapping so a caller may hand this layer a record and nothing else: the
#: alternative is every caller knowing which column its own fact lives in, which
#: is how one of them eventually files an engagement under `entry`
#: (app/documents/links.py, docs/adr/0075 §6).
LINK_FIELD_BY_MODEL: dict[str, str] = {
    "matters.Entry": "entry",
    "matters.MatterEngagement": "engagement",
    "intelligence.MatterImportantDate": "important_date",
    "intelligence.MatterEffectiveDate": "effective_date",
    "intelligence.MatterWorkVictory": "work_victory",
    "matters.MatterExternalPosition": "external_position",
    "matters.MatterProceduralDevelopment": "procedural_development",
    "submissions.Submission": "submission",
}

#: What a working document is filed as on a `Koja arvamus` (docs/adr/0129 §2).
#:
#: Not inferred: the person put the file in the opinion's `Töödokumendid` box,
#: which says exactly this, so the role is the input's meaning rather than a
#: guess about the bytes. `KODA_SUBMISSION_FINAL` is the letter that went out
#: and is never this.
OPINION_WORKING_DOCUMENT_ROLE = DocumentRole.WORKING_DOCUMENT

#: Why an opinion's own letter may not also be filed as its working document.
OPINION_EVIDENCE_IS_NOT_A_WORKING_DOCUMENT = (
    "See fail on arvamuse saadetud fail, mitte töödokument. Saadetud fail jääb "
    "arvamuse juurde tõendina; töödokumendiks lisa muudetav fail eraldi."
)


def is_opinion_evidence(document: Document) -> bool:
    """Whether ``document`` is, or is filed as, the Chamber's sent letter.

    Either the role says so or some Submission stands on one of its versions —
    as its `final_version` or as one of its further sent files (docs/adr/0144
    §5). Asked of the plain manager and unscoped: it decides whether a link may
    be written at all, never what a reader is shown.
    """
    from app.submissions.models import Submission, SubmissionSentFile

    if document.role == DocumentRole.KODA_SUBMISSION_FINAL:
        return True
    if Submission.objects.filter(final_version__document_id=document.pk).exists():
        return True
    return SubmissionSentFile.objects.filter(version__document_id=document.pk).exists()


@transaction.atomic
def link_document_to_record(*, document: Document, record: Any, actor: Any = None) -> Any:
    """State that ``document`` supports ``record``. The one way a link is made.

    **The cross-Matter refusal lives here**, because it is the one place that
    can see both ends. A ``CHECK`` constraint sees a single row and cannot
    follow a foreign key, so the database can guarantee that a link names
    exactly one record and cannot guarantee that the record and the document
    belong to the same file. Refused rather than repaired: a link written to
    the wrong Matter is a disclosure, and quietly moving one end to match the
    other would be the application deciding which of the two the person meant
    (docs/adr/0075 §6).

    Idempotent on purpose. A retried save that reaches here twice with the same
    pair gets one row, because the uniqueness constraint says one document
    supports one record once.
    """
    from app.documents.links import DocumentLink

    label = type(record)._meta.label
    field = LINK_FIELD_BY_MODEL.get(label)
    if field is None:
        raise DomainError(f"Dokumenti ei saa siduda kirjega {label!r}.")

    record_matter = getattr(record, "matter_id", None)
    if record_matter is None or record_matter != document.matter_id:
        raise DomainError("Dokumendi ja kirje teema peavad olema samad.")
    # **A working document is never the letter that went out** (docs/adr/0129
    # §5). An opinion's evidence stays where the send pins it, and filing the
    # same bytes as its working copy would let one file read as both «what we
    # sent» and «what we edit» — the confusion the two concepts exist to avoid.
    if field == "submission" and is_opinion_evidence(document):
        raise DomainError(OPINION_EVIDENCE_IS_NOT_A_WORKING_DOCUMENT)

    link, _created = DocumentLink.objects.get_or_create(
        document=document,
        defaults={"created_by": actor},
        **{field: record},
    )
    return link


def read_uploads(uploads: Sequence[Any], budget: UnpackingBudget | None = None) -> list[Any]:
    """Validate every uploaded file before any of them is stored — or refuse all.

    The first half of :func:`capture_supporting_evidence`, public for the one
    caller that has to ask it *before* writing something else: `Koja arvamus`
    stores its sent letter and its working documents in one press, and a
    refused working document must refuse the whole save before the letter's
    bytes reach the evidence store, not after (docs/adr/0129 §6, ENG-086).

    Returns the accepted files (`app.documents.uploads.AcceptedUpload`) in the
    order they came. The refusal names every unusable file at once, each by
    name when there is more than one to tell apart. Their ZIPs share one
    ``budget``, the caller's when the save has read other files already.
    """
    # Imported here rather than at module scope: `app.documents.uploads` reads
    # `ALLOWED_EVIDENCE_MIME_TYPES` from this module, so the two may not import
    # each other on the way in.
    from app.documents.uploads import UploadRejected, check_upload_batch, read_upload

    # The aggregate policy first, from the sizes the upload handler counted:
    # nothing is opened for a batch that could never be filed (docs/adr/0182).
    check_upload_batch([int(getattr(upload, "size", 0) or 0) for upload in uploads])
    budget = budget or UnpackingBudget()
    accepted_files = []
    refusals: list[str] = []
    for upload in uploads:
        try:
            accepted_files.append(read_upload(upload, budget))
        except UploadRejected as error:
            # Named only when there is more than one file to tell apart.
            name = getattr(upload, "name", "") if len(uploads) > 1 else ""
            refusals.append(f"{name} — {error}" if name else str(error))
    if refusals:
        raise UploadRejected(" ".join(refusals))
    return accepted_files


def evidence_visibility_override(record: Any) -> str:
    """The ``visibility_override`` a new file captured for ``record`` is created with.

    The record's own restriction, when it has one. A record whose override is
    empty or `NORMAL` passes nothing on, so the file is created empty — the
    Matter's visibility, exactly as every panel wrote it before. A record
    restricted below its Matter passes `RESTRICTED` on, so the file is scoped
    exactly like the record: neither listed on Dokumendid, counted, nor found in
    search by a reader who may not see it (docs/adr/0137).

    Only the *new* document's own column, at creation. The record's override is
    copied rather than joined, as `Document.visible_to` has always read the
    document's own column — so lifting the record's restriction later leaves its
    files restricted until somebody lifts theirs, which fails closed. Records
    with no override at all (no ``visibility_override`` attribute) add nothing.
    """
    inherited = getattr(record, "visibility_override", "") or ""
    return "" if inherited == Visibility.NORMAL else inherited


@transaction.atomic
def capture_accepted_evidence(
    *,
    matter: Matter,
    record: Any,
    accepted: Sequence[Any],
    actor: Any = None,
    role: str = DocumentRole.OTHER,
) -> list[Document]:
    """The second half: store files :func:`read_uploads` accepted, each tied to ``record``.

    **A file is never less restricted than the record it is evidence for**
    (docs/adr/0137, extending docs/adr/0129 §4). Every document created here
    carries ``record``'s own restriction (:func:`evidence_visibility_override`).
    The rule is decided once, here, and not by each caller remembering to pass
    it: the Teema panels did not, so a file on a restricted `Kaasamine` or
    `Menetluse areng` was listed, counted and found in search by readers who
    could not see the record it belonged to. There is deliberately no parameter
    to say otherwise — a caller cannot create a file looser than its record.
    """
    from app.documents.uploads import document_title_for

    override = evidence_visibility_override(record)
    captured: list[Document] = []
    for file in accepted:
        document = create_document(
            matter=matter,
            title=document_title_for(file),
            role=role,
            created_by=actor,
            visibility_override=override,
        )
        add_evidence_version(
            document=document,
            content=file.body,
            original_filename=file.filename,
            mime_type=file.mime_type,
            uploaded_by=actor,
        )
        link_document_to_record(document=document, record=record, actor=actor)
        captured.append(document)
    return captured


@transaction.atomic
def capture_supporting_evidence(
    *,
    matter: Matter,
    record: Any,
    uploads: Sequence[Any],
    actor: Any = None,
    role: str = DocumentRole.OTHER,
) -> list[Document]:
    """Capture every uploaded file as evidence and tie each to ``record``.

    Three canonical acts per file and one explicit relationship, in one
    transaction with whatever wrote ``record``: the ``Document``, its immutable
    ``DocumentVersion``, and the ``DocumentLink`` that says which fact these
    bytes are the evidence for.

    **All or none — for the bytes as well as the rows.** The second of three
    files being refused must not leave a fact standing that claims evidence and
    holds one file, so nothing here is caught: ``UploadRejected`` and
    ``DomainError`` unwind the caller's transaction along with the record it was
    writing (docs/adr/0075 §8). And every file is validated *before the first
    one is written*. Validating inside the writing loop rolled the rows back but
    left the earlier files' bytes in the evidence store with no row naming them
    — an orphan per refused mixed selection, which `check_evidence_integrity`
    reports as damage (ENG-086). The refusal names every unusable file at once,
    the way `Uus teema` does, rather than one per attempt.

    ``role`` stays ``OTHER`` for every caller on the Teema workspace. The button
    a file arrived through is not a business role — a PDF attached to a work
    victory is not a new kind of document — and inventing one to record where it
    came from is what the link exists to avoid (brief §23). The one exception is
    an opinion's `Töödokumendid` box, whose input itself names the role
    (`OPINION_WORKING_DOCUMENT_ROLE`, docs/adr/0129 §2).

    **Restricted with its record.** Each file is created with ``record``'s own
    restriction when it has one (:func:`evidence_visibility_override`,
    docs/adr/0137), so no caller passes it and none can forget to.

    Two halves, :func:`read_uploads` and :func:`capture_accepted_evidence`, so a
    caller that writes other bytes in the same press can validate these first.
    """
    return capture_accepted_evidence(
        matter=matter,
        record=record,
        accepted=read_uploads(uploads),
        actor=actor,
        role=role,
    )


#: Refused when closure files are stored outside the closing act that owns them.
CLOSURE_EVIDENCE_NEEDS_ITS_CLOSURE = "Lõpetamise failid salvestatakse ainult koos lõpetamisega."


@transaction.atomic
def capture_closure_evidence(
    *,
    matter: Matter,
    accepted: Sequence[Any],
    actor: Any = None,
) -> list[Document]:
    """Store files :func:`read_uploads` accepted as the evidence of a `Lõpeta teema`.

    The same two primitives every capture uses — a ``Document`` and its
    immutable ``DocumentVersion``, each writing its own change event — and
    **no `DocumentLink`**, because a closure is not a record a link can name:
    it is a state of the Matter and the `MATTER_CLOSED` event that recorded it
    (docs/adr/0131, closure files amendment). What ties these bytes to that
    closing is the `operation_id` the caller's `composer_operation` stamps on
    both the closure's event and each file's `EVIDENCE_VERSION_ADDED`, in one
    transaction — an explicit identifier, never a time, a name or an order.

    Called only from `workspace.close_matter_from_workspace`, after
    `close_matter` succeeded under the Matter's lock, so a refused closure
    stores nothing. The Matter is closed by then, which these primitives allow
    on purpose (see the interactive boundary below). The files take the
    Matter's visibility, as every unrestricted record's files do
    (:func:`evidence_visibility_override`): a closure carries no restriction
    of its own.
    """
    from app.audit.operations import current_operation_id
    from app.documents.uploads import document_title_for

    if accepted and current_operation_id() is None:
        # Without an operation nothing would say which closing these belong to.
        raise DomainError(CLOSURE_EVIDENCE_NEEDS_ITS_CLOSURE)
    captured: list[Document] = []
    for file in accepted:
        document = create_document(
            matter=matter,
            title=document_title_for(file),
            role=DocumentRole.OTHER,
            created_by=actor,
        )
        add_evidence_version(
            document=document,
            content=file.body,
            original_filename=file.filename,
            mime_type=file.mime_type,
            uploaded_by=actor,
        )
        captured.append(document)
    return captured


# ---------------------------------------------------------------------------
# The interactive boundary
# ---------------------------------------------------------------------------
#
# Everything above this line is a *primitive*: the supported way to bring bytes
# into the evidence store, whoever is bringing them and whatever state the
# Matter is in. That generality is load-bearing. `app.legacy_import.opinion_apply`
# files real historical letters onto archive Matters, `historical_apply` puts
# OneNote material there, `email_intake` lands what arrived in the mailbox, and
# the intake staging commits what somebody dropped on a Matter weeks ago. Most
# of those Matters are closed — the register is full of finished work — and a
# leaf that refused a closed Matter would break the import rather than protect
# anything (R2-02, and the same reasoning `record_engagement` states for
# `add_engagement`).
#
# The two functions below are what a *person* posts to. They are the same acts
# with one question asked first, and the question is asked under the Matter's
# row lock rather than off the instance the view arrived with, because a page
# is not a boundary: a browser that had Dokumendid open before somebody else
# closed the Matter still has the upload panel on it, and its POST reaches a
# server with no memory of which page it came from.


@transaction.atomic
def capture_evidence_on_open_matter(
    *,
    matter: Matter,
    title: str,
    role: str,
    content: EvidenceContent,
    original_filename: str,
    mime_type: str,
    actor: Any = None,
    once_token: Any = None,
) -> Document:
    """`↑ Lae dokument` — a new file on a Matter that is still open.

    One transaction over the two primitives, so a refusal leaves neither a
    ``Document`` without its bytes nor a stored object without its row. The
    lock is taken before either of them runs, which is what makes «a refusal
    leaves nothing behind» true rather than probable.

    `Matter → Document` is a prefix of the one lock order
    (`app/matters/locks.py`): this takes the Matter's row and
    ``add_evidence_version`` takes the Document's, in that order and never the
    other way round.

    **Not the Chamber's opinion.** A file filed here as `Arvamus` said Koda held
    it and nothing about a send, and the only thing that could finish it was
    `Registreeri saatmine` on `Dokumendid` — which is retired as a way in. So the
    role is refused before anything is locked or written, and the refusal names
    the door that records an opinion properly: `Lisa teemale → Koja arvamus`,
    which stores the bytes and the canonical send in one transaction. Refused
    here rather than only left off the menu, because a browser holding the old
    page still posts the old value (docs/adr/0061, amendment of 2026-09-27).
    """
    if role in UPLOAD_REFUSED_ROLES:
        raise DomainError(OPINION_UPLOAD_REFUSAL)
    locked = lock_open_matter_for_business_write(matter.pk)
    # The drawn form, once (`spend_document_form`), before any row or byte.
    spend_document_form(locked, once_token, "dokument")
    document = create_document(
        matter=locked,
        title=title,
        role=role,
        created_by=actor,
    )
    add_evidence_version(
        document=document,
        content=content,
        original_filename=original_filename,
        mime_type=mime_type,
        uploaded_by=actor,
    )
    document.refresh_from_db()
    return document


@transaction.atomic
def add_version_on_open_matter(
    *,
    document: Document,
    content: EvidenceContent,
    original_filename: str,
    mime_type: str,
    uploaded_by: Any = None,
    once_token: Any = None,
) -> DocumentVersion:
    """A further version of an existing document, filed by a person.

    A new version is new evidence — new bytes, a new checksum, a new row that
    the Matter's file list will show — so it is the same act as an upload as
    far as closure is concerned, and it is guarded the same way. The importer's
    own re-versioning keeps ``add_evidence_version``.

    The Matter is read from the document rather than taken as an argument: the
    caller resolved the document through the reader's visibility scope, and a
    Matter passed alongside it would be a second answer to the question of
    which file this belongs to.

    **`Lisa uus versioon` on Dokumendid** (docs/adr/0120, UQ-12). The corrected
    file becomes the document's current version and every earlier one stays,
    immutable, in its version history — one document, not a second row with
    the same name. Refused for an opinion's letter (`new_version_refusal`) and
    for a file taken off the Matter, both under the locks.
    """
    lock_open_matter_for_business_write(document.matter_id)
    locked = _locked_document(document)
    if locked.is_removed:
        raise DomainError(DOCUMENT_ALREADY_REMOVED)
    refusal = new_version_refusal(locked)
    if refusal:
        raise DomainError(refusal)
    # The drawn form, once: a second press of the same form adds no second version.
    spend_document_form(locked.matter, once_token, "versioon")
    if _same_file_as_current(locked, content):
        raise DomainError(SAME_FILE_AS_CURRENT_VERSION)
    return add_evidence_version(
        document=document,
        content=content,
        original_filename=original_filename,
        mime_type=mime_type,
        uploaded_by=uploaded_by,
    )


SAME_FILE_AS_CURRENT_VERSION = "See fail on sama mis kehtiv versioon. Uut versiooni ei lisatud."


def _same_file_as_current(document: Document, content: EvidenceContent) -> bool:
    """Whether these are the current version's bytes. Hashed only when the sizes agree."""
    current = document.current_version
    body = content if isinstance(content, UploadBody) else BytesBody(content)
    if current is None or current.size_bytes != body.size:
        return False
    return body.sha256() == current.sha256


DOCUMENT_ALREADY_REMOVED = "See dokument on teemalt juba eemaldatud."


@transaction.atomic
def change_document_role(*, document: Document, role: str, actor: Any = None) -> Document:
    """`Muuda liiki` — what the file *is*, corrected (docs/adr/0120, UQ-12).

    Metadata only: `Document.role` changes and nothing about a version does —
    the bytes, the checksum and the version history are exactly what they were.
    The vocabulary is the upload's (`offered_document_roles`), so `Arvamus`
    stays reachable only through `Koja arvamus`, which records the send with
    it; an opinion's own letter is not reclassified (`role_change_refusal`).

    Audited as `DOCUMENT_ROLE_CHANGED`, old and new value in the payload. The
    same role again writes nothing and returns the row unchanged, so a double
    submit is not a second event. The search row follows on the save
    (`app.search.signals.refresh_on_document_change`).
    """
    matter = lock_open_matter_for_business_write(document.matter_id)
    locked = _locked_document(document)
    if locked.is_removed:
        raise DomainError(DOCUMENT_ALREADY_REMOVED)
    if role not in {value for value, _label in offered_document_roles(locked.role)}:
        if role in UPLOAD_REFUSED_ROLES:
            raise DomainError(OPINION_UPLOAD_REFUSAL)
        raise DomainError(DOCUMENT_ROLE_NOT_OFFERED)
    if role == locked.role:
        return locked
    refusal = role_change_refusal(locked)
    if refusal:
        raise DomainError(refusal)
    previous = locked.role
    locked.role = role
    locked.save(update_fields=["role", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.DOCUMENT_ROLE_CHANGED,
        matter=matter,
        actor=actor,
        obj=locked,
        summary=locked.title[:200],
        payload={"from": previous, "to": role},
    )
    return locked


#: Refused when the new title is empty once trimmed.
DOCUMENT_TITLE_REQUIRED = "Kirjuta dokumendi pealkiri."
#: Refused when the new title does not fit `Document.title`.
DOCUMENT_TITLE_TOO_LONG = "Dokumendi pealkiri on liiga pikk (kuni 400 märki)."
DOCUMENT_TITLE_MAX = 400


@transaction.atomic
def rename_document(*, document: Document, title: str, actor: Any = None) -> Document:
    """`Muuda` on a Dokumendid row — the title people read, and nothing else.

    `Document.title` is the display name. The original uploaded filename lives
    on each `DocumentVersion` and is evidence metadata, so it is not touched;
    neither are the bytes, the checksum, the MIME type, the stored object or
    the version history. No version is created.

    Whitespace is collapsed and an empty title is refused. Audited as
    `DOCUMENT_TITLE_CHANGED` with the old and new title in the payload; the
    same title again writes nothing, so a double submit is not a second event.
    The search rows follow on the save (`app.search.signals.refresh_on_document_change`),
    for this one document only.

    Under the Matter's and then the document's lock, like `change_document_role`:
    a closed Matter refuses, and so does a removed document.
    """
    cleaned = " ".join((title or "").split())
    if not cleaned:
        raise DomainError(DOCUMENT_TITLE_REQUIRED)
    if len(cleaned) > DOCUMENT_TITLE_MAX:
        raise DomainError(DOCUMENT_TITLE_TOO_LONG)
    matter = lock_open_matter_for_business_write(document.matter_id)
    locked = _locked_document(document)
    if locked.is_removed:
        raise DomainError(DOCUMENT_ALREADY_REMOVED)
    if cleaned == locked.title:
        return locked
    previous = locked.title
    locked.title = cleaned
    locked.save(update_fields=["title", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.DOCUMENT_TITLE_CHANGED,
        matter=matter,
        actor=actor,
        obj=locked,
        summary=cleaned[:200],
        payload={"from": previous, "to": cleaned},
    )
    return locked


NOT_A_SIGNATURE_IMAGE = "See fail ei ole e-kirja allkirjapilt; kustuta see «Kustuta» kaudu."


@transaction.atomic
def remove_signature_image(*, document: Document, actor: Any = None) -> Document:
    """Take an e-mail signature picture off its Matter — open or closed (KO 9.12.2026).

    The same removal as `remove_document` — `removed_at`, `removed_by`, a
    `DOCUMENT_REMOVED` event, nothing destroyed, the bytes and the message they
    came from kept — for one kind of file only: an `EMAIL_ATTACHMENT` image that
    `is_signature_image` calls a picture the message draws. Such a file was
    never content somebody sent, so taking it off a closed Teema does not change
    what the closed file says; that is why this path takes the integrity lock
    instead of the open-Matter lock, and why it refuses every other file.
    `removal_refusal` still applies (an opinion standing on it, a legal hold).
    """
    from app.documents.signature_images import is_signature_image
    from app.matters.locks import lock_matter_for_evidence_integrity

    matter = lock_matter_for_evidence_integrity(document.matter_id)
    locked = _locked_document(document)
    if locked.is_removed:
        return locked
    version = locked.current_version
    named = version is not None and is_signature_image(
        filename=version.original_filename,
        mime_type=version.mime_type,
        size=version.size_bytes,
    )
    if locked.role != DocumentRole.EMAIL_ATTACHMENT or version is None:
        raise DomainError(NOT_A_SIGNATURE_IMAGE)
    if not named and not _drawn_by_its_message(version):
        raise DomainError(NOT_A_SIGNATURE_IMAGE)
    refusal = removal_refusal(locked)
    if refusal:
        raise DomainError(refusal)
    locked.removed_at = timezone.now()
    locked.removed_by = actor if getattr(actor, "pk", None) is not None else None
    locked.save(update_fields=["removed_at", "removed_by", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.DOCUMENT_REMOVED,
        matter=matter,
        actor=actor,
        obj=locked,
        summary=locked.title[:200],
        payload={
            "role": locked.role,
            "reason": "signature_image",
            "versions": locked.versions.count(),
            "current_sha256": version.sha256,
        },
    )
    return locked


NOT_A_DUPLICATE_COPY = "Samas teemas pole sama sisuga teist faili; kustuta see «Kustuta» kaudu."
DUPLICATE_COPY_IS_LINKED = "Fail on seotud teema käigu või arvamusega; kustuta see käsitsi."


@transaction.atomic
def remove_duplicate_copy(*, document: Document, actor: Any = None) -> Document:
    """Take a second copy of a file off its Matter — open or closed (KO 10.12.2026).

    The same soft removal as `remove_document` (`removed_at`, `removed_by`, a
    `DOCUMENT_REMOVED` event, versions and bytes kept) for one kind of file
    only: a loose `LEGACY_MATERIAL` copy, one version, whose bytes another live
    document on the same Matter holds byte for byte (same SHA-256) — the
    e-mail attachment the 9.12 reading split out, the sent opinion, or the
    earlier of two identical OneNote files. Nothing the Matter says changes,
    which is why it takes the integrity lock rather than the open-Matter lock,
    like `remove_signature_image`. A copy any `DocumentLink` points at is
    refused: the link would stop reading.
    """
    from app.documents.links import DocumentLink
    from app.matters.locks import lock_matter_for_evidence_integrity

    matter = lock_matter_for_evidence_integrity(document.matter_id)
    locked = _locked_document(document)
    if locked.is_removed:
        return locked
    version = locked.current_version
    if locked.role != DocumentRole.LEGACY_MATERIAL or version is None:
        raise DomainError(NOT_A_DUPLICATE_COPY)
    if locked.versions.count() != 1:
        raise DomainError(NOT_A_DUPLICATE_COPY)
    twin = (
        Document.objects.filter(
            matter_id=locked.matter_id,
            removed_at__isnull=True,
            current_version__sha256=version.sha256,
        )
        .exclude(pk=locked.pk)
        .first()
    )
    if twin is None:
        raise DomainError(NOT_A_DUPLICATE_COPY)
    if DocumentLink.objects.filter(document=locked).exists():
        raise DomainError(DUPLICATE_COPY_IS_LINKED)
    refusal = removal_refusal(locked)
    if refusal:
        raise DomainError(refusal)
    locked.removed_at = timezone.now()
    locked.removed_by = actor if getattr(actor, "pk", None) is not None else None
    locked.save(update_fields=["removed_at", "removed_by", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.DOCUMENT_REMOVED,
        matter=matter,
        actor=actor,
        obj=locked,
        summary=locked.title[:200],
        payload={
            "role": locked.role,
            "reason": "duplicate_copy",
            "kept_document": str(twin.pk),
            "versions": 1,
            "current_sha256": version.sha256,
        },
    )
    return locked


MISFILED_HAS_ATTACHMENTS = (
    "Faili sees olevad failid on teemal eraldi dokumentidena; eemalda enne need: {names}."
)


@transaction.atomic
def remove_misfiled_document(
    *, document: Document, reason: str, moved_to: str = "", actor: Any = None
) -> Document:
    """Take a file that is about another subject off its Matter — open or closed.

    For the data audit's reviewed list only (KO 22.12.2026,
    `app.legacy_import.audit_corrections`), never a page's button: a person on a
    closed Teema still has no way to take a file off it (docs/adr/0076). The same
    soft removal as `remove_document`, with the written ``reason`` and the Teema
    the file went to on the event. Refused where `removal_refusal` refuses, and
    while files read out of this one (an e-mail's or an envelope's attachments)
    still stand on the Matter: they are about the other subject too, and would
    be left with no visible origin.
    """
    from app.documents.derivatives import EmailAttachmentLink
    from app.matters.locks import lock_matter_for_evidence_integrity

    if not reason.strip():
        raise DomainError("Põhjus puudub.")
    matter = lock_matter_for_evidence_integrity(document.matter_id)
    locked = _locked_document(document)
    if locked.is_removed:
        raise DomainError("Fail on teemalt juba eemaldatud.")
    refusal = removal_refusal(locked)
    if refusal:
        raise DomainError(refusal)
    inside = sorted(
        EmailAttachmentLink.objects.filter(
            parent_version__document=locked,
            attachment_version__document__matter=matter,
            attachment_version__document__removed_at__isnull=True,
        )
        .exclude(attachment_version__document=locked)
        .values_list("attachment_version__document__title", flat=True)
        .distinct()
    )
    if inside:
        raise DomainError(MISFILED_HAS_ATTACHMENTS.format(names=", ".join(inside)))
    locked.removed_at = timezone.now()
    locked.removed_by = actor if getattr(actor, "pk", None) is not None else None
    locked.save(update_fields=["removed_at", "removed_by", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.DOCUMENT_REMOVED,
        matter=matter,
        actor=actor,
        obj=locked,
        summary=locked.title[:200],
        payload={
            "role": locked.role,
            "reason": "misfiled",
            "note": reason.strip()[:500],
            "moved_to": moved_to,
            "versions": locked.versions.count(),
            "current_sha256": locked.current_version.sha256 if locked.current_version else "",
        },
    )
    return locked


def _drawn_by_its_message(version: DocumentVersion) -> bool:
    """Whether the scan's rule calls this image a picture of its message.

    A small image its message draws by Content-ID, or a larger banner that
    came in on an earlier e-mail too (`is_repeated_signature_image`).
    """
    from app.documents.derivatives import EmailAttachmentLink
    from app.documents.signature_images import is_repeated_signature_image, is_signature_image
    from app.documents.signature_scan import came_in_on_an_earlier_email, parent_html

    link = (
        EmailAttachmentLink.objects.select_related("parent_version")
        .filter(attachment_version=version)
        .first()
    )
    content_id = link.content_id if link is not None else ""
    html = parent_html(link.parent_version) if link is not None and content_id else ""
    if content_id and is_signature_image(
        filename=version.original_filename,
        mime_type=version.mime_type,
        size=version.size_bytes,
        content_id=content_id,
        html=html,
    ):
        return True
    # A 100-300 KB banner that came in before, byte for byte: the same rule the
    # scan (`signature_images`) lists it by, so `--apply` removes exactly the
    # list the dry run showed (owner 18.12.2026). The first copy is never one.
    return is_repeated_signature_image(
        filename=version.original_filename,
        mime_type=version.mime_type,
        size=version.size_bytes,
        content_id=content_id,
        html=html,
        seen_before=came_in_on_an_earlier_email(version.sha256, than=version),
    )


@transaction.atomic
def remove_document(*, document: Document, actor: Any = None) -> Document:
    """`Eemalda dokument` — a mistaken upload comes off the Matter (docs/adr/0120).

    ADR 0102's removal, extended to the file itself: `removed_at` and
    `removed_by` are set and nothing is destroyed. Every `DocumentVersion`
    stays, and so do its bytes in the immutable store; `DocumentLink` rows stay
    and stop reading (`DocumentLink.visible_to`); the `ChangeEvent`s that said
    the file arrived stay in `Kõik muudatused`, and `DOCUMENT_REMOVED` joins
    them. What changes is every business read: `Document.objects.visible_to`
    drops the row, so the Dokumendid list, the count on its tab, the files under
    `Teema käik` rows, downloads through the product and search all stop
    offering it — the search rows are withdrawn by the save's own signal.

    Refused, under the Matter's and then the document's lock, for the reasons
    `removal_refusal` states — above all while an opinion stands on it. On a
    closed Matter the lock itself refuses, as it does every change to the file
    (docs/adr/0076). Removing a removed document is not an error and writes
    nothing.
    """
    matter = lock_open_matter_for_business_write(document.matter_id)
    locked = _locked_document(document)
    if locked.is_removed:
        return locked
    refusal = removal_refusal(locked)
    if refusal:
        raise DomainError(refusal)
    return _take_off(locked, matter=matter, actor=actor)


def remove_files_of_deleted_opinion(*, submission: Any, matter: Any, actor: Any) -> list[Document]:
    """The files added with a deleted opinion leave the Matter with it.

    Owner's choice of 22.12.2026: only a file that came in **in the same save**
    as the opinion (its `DOCUMENT_CREATED` and the opinion's `SUBMISSION_SENT`
    share an operation) and that nothing else uses, and (26.12.2026) what was
    taken out of a signed container that leaves this way. So a file already on the
    Teema when it was registered as sent stays under Dokumendid, as do a file
    filed with the Teema itself, an imported one, one linked to another record,
    one an e-mail still on the Teema carried too, one another opinion stands on,
    and one `removal_refusal` protects.

    The removal is `remove_document`'s: the row leaves every list, the versions,
    the bytes and the events stay. Called by `void_mistaken_registration` under
    the Matter's and the submission's locks, on a closed Matter too, where
    deleting the opinion is itself allowed.
    """
    from app.audit.models import ChangeEvent

    sends = ChangeEvent.objects.filter(
        matter=matter,
        event_type=ChangeEventType.SUBMISSION_SENT,
        object_id=submission.pk,
        operation_id__isnull=False,
    ).values_list("operation_id", flat=True)
    saves = set(sends) - _saves_that_filed_the_matter(matter)
    if not saves:
        return []
    added = set(
        ChangeEvent.objects.filter(
            matter=matter, event_type=ChangeEventType.DOCUMENT_CREATED, operation_id__in=saves
        ).values_list("object_id", flat=True)
    )
    candidates = (
        Document.objects.filter(
            matter=matter, pk__in=[pk for pk in added if pk], removed_at__isnull=True
        )
        .filter(
            Q(versions__in=[submission.final_version_id])
            | Q(versions__in=submission.sent_file_rows.values("version_id"))
            | Q(links__submission=submission)
        )
        .distinct()
        .order_by("pk")
    )
    return _take_off_what_nothing_else_uses(
        candidates, submission=submission, matter=matter, actor=actor
    )


def remove_files_of_letter_taken_back(
    *, submission: Any, matter: Any, sha256s: set[str], imported_as: str, actor: Any
) -> list[Document]:
    """The files the import of an old letter put on a Matter leave with the letter.

    Owner's choice of 26.12.2026: its opinion is deleted already, and the letter
    itself is now taken back. Only a file the import stored (its version's source
    starts with ``imported_as``), and only while nothing else there uses it, by the
    same tests as `remove_files_of_deleted_opinion`. Called under the Matter's lock,
    on a closed Matter too: old letters mostly stand on closed ones.
    """
    candidates = (
        Document.objects.filter(
            matter=matter,
            removed_at__isnull=True,
            versions__in=DocumentVersion.objects.filter(
                sha256__in=sha256s, source_identifier__startswith=imported_as
            ),
        )
        .distinct()
        .order_by("pk")
    )
    return _take_off_what_nothing_else_uses(
        candidates, submission=submission, matter=matter, actor=actor
    )


def _take_off_what_nothing_else_uses(
    candidates: Iterable[Document], *, submission: Any, matter: Any, actor: Any
) -> list[Document]:
    """Remove those of ``candidates`` that only the deleted ``submission`` used."""
    from app.documents.links import DocumentLink

    leaving: list[Document] = []
    waiting = list(candidates)
    seen = {document.pk for document in waiting}
    while waiting:
        locked = _locked_document(waiting.pop(0))
        if locked.is_removed or removal_refusal(locked):
            continue
        if DocumentLink.objects.filter(document=locked).exclude(submission=submission).exists():
            continue
        if _another_opinion_uses(locked, submission):
            continue
        # The save stored one version. A newer one is somebody's later work on
        # the file, which was not added with the opinion.
        if locked.versions.count() > 1:
            continue
        leaving.append(locked)
        for document in _taken_out_of(locked):
            if document.pk not in seen:
                seen.add(document.pk)
                waiting.append(document)
    leaving = _without_files_a_message_carried(leaving)
    return [_take_off(locked, matter=matter, actor=actor) for locked in leaving]


#: For a «Teema loodud» that does not name the operation of its files, how soon
#: after it they were recorded: at once. Nobody opens the new Teema and files an
#: opinion on it this fast.
_FILED_WITH_THE_MATTER = timedelta(seconds=5)


def _saves_that_filed_the_matter(matter: Any) -> set[Any]:
    """The operation that filed the files of `Uus teema`, if there was one.

    «Teema loodud» stands outside that operation, so that `Teema käik` tells the
    two apart (`app.matters.intake`), and names it. One recorded before
    26.12.2026 names none, and there what ties them is the moment.
    """
    from app.audit.models import ChangeEvent
    from app.audit.operations import FILES_OPERATION

    first = (
        ChangeEvent.objects.filter(matter=matter, event_type=ChangeEventType.MATTER_CREATED)
        .order_by("occurred_at")
        .values_list("occurred_at", "payload")
        .first()
    )
    if first is None:
        return set()
    created, payload = first
    named = (payload or {}).get(FILES_OPERATION)
    if named:
        return {uuid.UUID(named)}
    return set(
        ChangeEvent.objects.filter(
            matter=matter,
            event_type=ChangeEventType.DOCUMENT_CREATED,
            operation_id__isnull=False,
            occurred_at__range=(created, created + _FILED_WITH_THE_MATTER),
        ).values_list("operation_id", flat=True)
    )


def _taken_out_of(document: Document) -> list[Document]:
    """The files that are on the Matter only because reading this container put them there.

    The letter inside the signed container the opinion was filed as (owner,
    26.12.2026). A file somebody added on its own, whose bytes the container
    happens to hold too, is not one: nothing it arrived in is its source.
    """
    from app.documents.derivatives import EmailAttachmentLink

    version = document.current_version
    if version is None or not is_signed_container_version(version):
        return []
    links = EmailAttachmentLink.objects.filter(
        attachment_version__document__in=EmailAttachmentLink.objects.filter(
            parent_version=version
        ).values("attachment_version__document"),
        attachment_version__document__removed_at__isnull=True,
    ).select_related("attachment_version__document")
    found = {
        link.attachment_version.document_id: link.attachment_version.document
        for link in links
        if link.attachment_version.source_identifier == str(link.parent_version_id)
    }
    return [found[pk] for pk in sorted(found)]


def _without_files_a_message_carried(leaving: list[Document]) -> list[Document]:
    """``leaving`` less the files an e-mail or container that stays also carried.

    The same bytes are stored on a Teema once, so a message that carried the
    opinion's file points at the opinion's copy (`email_intake`): taking it off
    would take it out of the message too. A signed container sent with the
    opinion leaves with it, and then holds nothing back.
    """
    from app.documents.derivatives import EmailAttachmentLink

    while True:
        carried = set(
            EmailAttachmentLink.objects.filter(
                attachment_version__document__in=leaving,
                parent_version__document__removed_at__isnull=True,
            )
            .exclude(parent_version__document__in=leaving)
            .values_list("attachment_version__document_id", flat=True)
        )
        if not carried:
            return leaving
        leaving = [document for document in leaving if document.pk not in carried]


def _another_opinion_uses(document: Document, submission: Any) -> bool:
    """Whether any opinion but this one, deleted ones aside, stands on the file."""
    from app.submissions.enums import SubmissionStatus
    from app.submissions.models import Submission

    return (
        Submission.objects.filter(
            Q(final_version__document=document) | Q(sent_file_rows__version__document=document)
        )
        .exclude(pk=submission.pk)
        .exclude(status=SubmissionStatus.REGISTERED_IN_ERROR)
        .exists()
    )


def _take_off(locked: Document, *, matter: Any, actor: Any) -> Document:
    """Mark a locked document removed and record it. The caller has decided it may go."""
    locked.removed_at = timezone.now()
    locked.removed_by = actor if getattr(actor, "pk", None) is not None else None
    locked.save(update_fields=["removed_at", "removed_by", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.DOCUMENT_REMOVED,
        matter=matter,
        actor=actor,
        obj=locked,
        summary=locked.title[:200],
        payload={
            "role": locked.role,
            "versions": locked.versions.count(),
            "current_sha256": locked.current_version.sha256 if locked.current_version else "",
        },
    )
    return locked
