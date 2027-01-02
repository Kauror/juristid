"""Reading the historical corpus, and reconciling what the audit could not.

Two surfaces, deliberately far apart.

The **source page** is a lawyer's surface. It renders a OneNote page as the case
file it was: narrative and files interleaved in the order somebody wrote them,
so that "Ettepaneku eestikeelne variant" still sits directly above the PDF it
introduces. Reducing that to an alphabetical attachment list at the bottom would
throw away the only thing OneNote was ever good at (Stage-2D brief 31).

The **review queue** is an operator's surface, under Admin, because 535 pending
decisions in the middle of a lawyer's navigation is not a feature.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, HttpResponseBase
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe

from app.accounts import shared_gate
from app.audit.enums import SecurityEventType
from app.audit.services import record_security_event
from app.core.authorization import (
    QUEUE_NEEDS_A_READER,
    matter_visibility_q,
    may_read_business_content,
    may_review_historical_matches,
    scope_for_user,
)
from app.core.authorization import apply as apply_scope
from app.core.client_ip import client_ip
from app.core.http import content_disposition, head_response, is_head
from app.documents.inline import may_open_inline
from app.documents.models import Document
from app.legacy_import import historical_reading as reading
from app.legacy_import import source_page_versions as versions
from app.legacy_import.historical_apply import is_empty_at_source
from app.legacy_import.shared_dossiers import shared_dossier
from app.legacy_import.source_pages import (
    CandidateClass,
    CandidateState,
    HistoricalMatchCandidate,
    LegacySourcePage,
    LegacySourceResource,
    LegacySourceResourceImport,
    MatterSourcePage,
    ResourceImportState,
    SourceMatchClass,
    SourceMatchMethod,
    SourceRelationshipKind,
)
from app.matters.enums import DataQualityTier, MatterOrigin, RecordMode
from app.matters.models import Matter

logger = logging.getLogger(__name__)


def visible_links(user: Any) -> Any:
    """Matter↔page relationships this user may read.

    Scoped through the Matter, exactly like every other read in the system. A
    historical page is not less confidential for being old: the 2019 file on a
    member's insolvency is the same kind of material as this year's
    (Stage-2D brief 60).
    """
    scope = scope_for_user(user)
    # A deleted Teema's link is not a way in (docs/adr/0102, 0096): its pages and
    # their held originals are read through a live Teema or not at all.
    return apply_scope(
        MatterSourcePage.objects.select_related("matter", "source_page").filter(
            matter__deleted_at__isnull=True
        ),
        matter_visibility_q(scope, prefix="matter__"),
    )


@require_safe
@login_required
def source_page(request: HttpRequest, pk: Any) -> HttpResponse:
    """One historical page, as the case file it was — at its latest captured version.

    A later capture's reading of the page (`OneNotePageRevision`) is shown by
    default; the first record and every earlier reading stay one `?hoive=` away
    (`app.legacy_import.source_page_versions`). A value naming no reading of
    this page is a 404, after the same door as the page itself.
    """
    from app.legacy_import.onenote_coverage_models import OneNoteResourceRevision

    link = get_object_or_404(visible_links(request.user), pk=pk)
    page = link.source_page
    readings = versions.page_readings(page)
    shown = versions.select_reading(readings, request.GET.get(versions.QUERY_PARAM))

    documents = {
        record.resource.resource_key: record
        for record in link.resource_imports.select_related(
            "resource", "document", "document_version"
        )
    }
    resources = {resource.resource_key: resource for resource in page.resources.all()}
    # A file revision continues an import row of this link, so a page with
    # neither a later reading nor an import row costs no query for them.
    file_revisions = (
        list(
            OneNoteResourceRevision.objects.filter(matter_source_page=link)
            .select_related("resource", "document_version")
            .prefetch_related(versions.accepted_decisions())
            .order_by("created_at", "pk")
        )
        if len(readings) > 1 or documents
        else []
    )
    files = versions.reading_files(shown, resources, file_revisions)
    changes = None
    if not shown.is_original:
        changes = versions.block_changes(readings[shown.number - 2].blocks, shown.blocks)
    # The page is readable; each attachment is a `Document` with its own
    # visibility, which may be stricter. Read once, by id (ENG-047).
    readable = set(
        Document.objects.visible_to(request.user)
        .filter(pk__in=[record.document_id for record in documents.values() if record.document_id])
        .values_list("pk", flat=True)
    )
    blocks = _rendered_blocks(
        shown,
        resources,
        documents,
        readable=readable,
        removed=_taken_off(documents, request.user),
        servable=_servable_originals(page, request.user),
        files=files,
        changes=changes,
    )
    # The page's Teemad and how they relate, for this reader (docs/adr/0208).
    dossier = shared_dossier(page, request.user)
    _quiet_common_state(blocks, shared=dossier.shared)
    status = import_statuses([link])[link.pk]

    return render(
        request,
        "legacy_import/source_page.html",
        {
            "matter": link.matter,
            "link": link,
            "page": page,
            "reading": shown,
            "readings": readings if len(readings) > 1 else [],
            "latest_reading": readings[-1],
            "version_summary": _version_summary(shown, changes, files, blocks),
            "removed_blocks": changes.removed if changes is not None else (),
            "sections": reading.sections(reading.reading_entries(blocks)),
            "contents": reading.contents(blocks),
            "file_summary": file_summary(status),
            "unplaced_files": any(block["kind"] == "notice" for block in blocks),
            "page_links": page_links(shown.links),
            "other_matters": (
                visible_links(request.user)
                .filter(source_page=page)
                .exclude(pk=link.pk)
                .select_related("matter")
            ),
            "dossier": dossier,
            # A page stored as text only has no file waiting for a Teema.
            "dossier_files_wait": status.files_known,
            "dossier_rows": [
                {"teema": item, "relation": dossier.relation_of(item)} for item in dossier.teemad
            ]
            if dossier.ambiguous
            else [],
            "dossier_files": [block for block in blocks if block["kind"] == "file"]
            if dossier.ambiguous
            else [],
            "nav_active": "teemad",
        },
    )


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _version_summary(
    shown: versions.PageReading,
    changes: versions.BlockChanges | None,
    files: versions.ReadingFiles,
    blocks: list[dict],
) -> list[str]:
    """What this reading changed against the one before, in short sentences.

    Only what the records establish: blocks by object ID (`block_changes`), a
    file catalogued or versioned within this reading's window, a later file
    reading held for a person. The first record compares with nothing.
    """
    if shown.is_original:
        return []
    out: list[str] = []
    if changes is None:
        out.append(
            "Lehe tekst muutus. Plokkide kaupa muudatusi ei saa näidata: "
            "hõivete plokke ei saa kindlalt kokku viia."
        )
    elif changes.empty:
        out.append("Lehe tekst ei muutunud.")
    else:
        parts = []
        if changes.added:
            parts.append(_count(len(changes.added), "plokk lisandus", "plokki lisandus"))
        if changes.changed:
            parts.append(_count(len(changes.changed), "plokk muutus", "plokki muutus"))
        if changes.removed:
            parts.append(_count(len(changes.removed), "plokk eemaldati", "plokki eemaldati"))
        out.append("Võrreldes eelmise versiooniga: " + ", ".join(parts) + ".")
    if shown.location_changed:
        out.append("Lehe pealkiri või asukoht OneNote'is muutus.")
    shown_files = [block for block in blocks if block["kind"] == "file"]
    new_files = sum(1 for block in shown_files if block.get("change") == "added")
    new_versions = sum(1 for block in shown_files if block.get("change") == "versioned")
    if new_files:
        out.append(_count(new_files, "uus fail.", "uut faili."))
    if new_versions:
        out.append(_count(new_versions, "faili uus versioon.", "faili uut versiooni."))
    if files.held:
        out.append(
            _count(files.held, "faili hilisem lugemine", "faili hilisemat lugemist")
            + " ootab ülevaatust."
        )
    return out


def file_summary(status: ImportStatus) -> str:
    """«Lehel on 11 faili; ükski neist ei ole selle teema dokument.» (UI-12)

    Source files and this Teema's Documents, counted apart, from the same
    import rows as the Teema page's «Ajalooline OneNote» chip (`import_statuses`):
    a shared page's files are on the page and are no Teema's Documents.
    """
    if not status.files:
        return "Lehel ei ole faile." if status.files_known else ""
    imported = status.counts.get("imported", 0)
    if imported == status.files:
        own = "kõik on selle teema dokumendid" if imported > 1 else "see on selle teema dokument"
    elif imported == 0:
        own = "ükski neist ei ole selle teema dokument"
    elif imported == 1:
        own = "1 neist on selle teema dokument"
    else:
        own = f"{imported} neist on selle teema dokumendid"
    return f"Lehel on {_files(status.files)}; {own}."


def _quiet_common_state(blocks: list[dict], *, shared: bool) -> None:
    """Say a shared dossier's held state once, not beside every file (UI-12).

    On a page linked to several Teemad every file is held for a person's
    decision (`held_shared`), and the dossier note says so once, above the
    page. Each such file stops repeating the chip and the ownership sentence;
    a file in any *other* state — empty in OneNote, waiting for review, too
    large — still says its own state, because that is an exception worth
    reading. Presentation only: the import rows, and so every count and the
    unresolved association itself, are unchanged.
    """
    for block in blocks:
        if block["kind"] == "file":
            block["quiet"] = shared and block["state"] == "held_shared"


def _servable_originals(page: LegacySourcePage, user: Any) -> set[Any]:
    """Resources of `page` whose held original this reader may be offered.

    A resource some Teema holds as a `Document` this reader may not read is left
    out: the original is never a way round a stricter document (ENG-047). The
    download route checks the same again on its own (`source_originals`).
    """
    made = dict(
        LegacySourceResourceImport.objects.filter(
            resource__source_page=page, document__isnull=False
        ).values_list("document_id", "resource_id")
    )
    readable = set(
        Document.objects.visible_to(user).filter(pk__in=made).values_list("pk", flat=True)
    )
    stricter = {resource for document, resource in made.items() if document not in readable}
    return set(page.resources.exclude(pk__in=stricter).values_list("pk", flat=True))


def page_links(stored: Any) -> list[dict[str, str]]:
    """A page's own hyperlinks as ``{"url", "text"}``, in the order captured.

    The desktop archive has written them in two shapes, and
    `LegacySourcePage.links` keeps each page's exactly as captured: ``url`` /
    ``displayText`` in the 2026-08 corpus, ``href`` / ``text`` (with the
    ``blockOrdinal`` they sat in) in the evidence-pilot capture. Both are read
    here, nothing stored is rewritten, and an entry with no address is not a
    link to show. A template that named one shape's key failed the whole page on
    the other's (production, 20.10.2026).
    """
    links = []
    for item in stored or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or item.get("href") or "").strip()
        if not url:
            continue
        text = str(item.get("displayText") or item.get("text") or "").strip()
        links.append({"url": url, "text": text})
    return links


def _taken_off(documents: dict, user: Any) -> set[Any]:
    """The page's files this reader could open until they were taken off their Teema."""
    wanted = [record.document_id for record in documents.values() if record.document_id]
    return set(
        Document.objects.removed_for(user).filter(pk__in=wanted).values_list("pk", flat=True)
    )


def _rendered_blocks(
    page: Any,
    resources: dict,
    documents: dict,
    *,
    readable: set[Any],
    removed: set[Any] | None = None,
    servable: set[Any] | None = None,
    files: versions.ReadingFiles | None = None,
    changes: versions.BlockChanges | None = None,
) -> list[dict]:
    """Narrative and files in one sequence, ready for the template.

    The template makes no decisions. Everything about what a block is, whether
    its file was materialised, and what may be done with it is settled here, so
    that changing the rendering cannot accidentally change what is shown.

    **A page row is one capture's record** (docs/adr/0205 §3 and its amendment of
    2026-11-05). A later capture adds its files to the page's catalogue but keeps
    the row's text and blocks, so a file the stored blocks do not reach (a later
    capture's, or one that never had a block) is shown after the narrative,
    under a line saying so (a `notice`; the capture the narrative is from is
    named in the page's technical details, UI-12). None was shown before, and
    the page read as the latest while it was an earlier one. A row recorded as
    continuing an earlier block (a moved page) is that same file, already shown
    in its place, so it is not repeated.

    **For reading (UI-12).** Each text block also carries the text a reader
    sees (decoded once where the capture proves it encoded), its web addresses
    (`parts`), its indentation, whether it is a source heading or the start of
    a dated note, and its stable anchor (`plokk-<ordinal>`), all from
    `app.legacy_import.historical_reading`. A file carries its type and the
    same anchor. A file after the narrative has no anchor: its place is not a
    stored block's.

    **One captured version (live-sync round 2).** ``page`` is the reading shown
    — the page row or a later `OneNotePageRevision` (`source_page_versions`):
    its blocks, links and modification time. With ``files``, only the files the
    page had by the end of that reading are listed, a later capture's version
    opens instead of the first, and a file or version that reading brought says
    so (``change``); with ``changes``, a text block the reading added or changed
    says so too. Without them the page row reads exactly as before.
    """

    stored = [block for block in page.blocks or [] if isinstance(block, dict)]
    anchored = reading.anchored_ordinals(stored)
    dated = reading.dated_starts(
        stored, page.links, page_modified=getattr(page, "source_modified_at", None)
    )
    heads = reading.headings(stored, dated=dated)

    def anchor_of(ordinal: Any, *, source: bool = True) -> str:
        return reading.anchor(ordinal) if source and ordinal in anchored else ""

    def file_block(key: str, ordinal: Any, *, source: bool = True, depth: int = 0) -> dict:
        resource = resources.get(key)
        record = documents.get(key)
        if record is not None and record.document_id and record.document_id not in readable:
            # A file this reader may not read: its place in the page is kept
            # and nothing about it is — no name, no size, no id to follow
            # (ENG-047). Hiding the block altogether would make the page
            # look as though it had less material than it does.
            return {
                "kind": "file",
                "ordinal": ordinal,
                "filename": "",
                "size_bytes": 0,
                "document": None,
                "version": None,
                "opens_inline": False,
                # Taken off the Teema's documents, or not for this reader.
                "state": "removed" if record.document_id in (removed or set()) else "withheld",
                "original_pk": None,
                "added_at": None,
                "added_known": False,
                "anchor": anchor_of(ordinal, source=source),
                "depth": depth,
                "depth_class": reading.depth_class(depth),
                "type": "",
                "quiet": False,
                "later": None,
                "change": "",
            }
        state = _file_state(resource, record)
        later = files.versions.get(key) if files is not None else None
        version = (
            later.version if later is not None else (record.document_version if record else None)
        )
        if later is not None and state != "imported":
            later = None  # a version continues an imported Document only
            version = record.document_version if record else None
        change = ""
        if files is not None and key in files.added:
            change = "added"
        elif later is not None and later.in_window:
            change = "versioned"
        return {
            "kind": "file",
            "ordinal": ordinal,
            "filename": resource.original_filename if resource else key,
            "size_bytes": resource.size_bytes if resource else 0,
            "document": record.document if record else None,
            "version": version,
            # What clicking the filename should do. Decided here, from
            # the stored bytes' own extension and MIME type, so the
            # template cannot accidentally make something openable by
            # rendering it differently (app/documents/inline.py).
            "opens_inline": bool(
                version
                and may_open_inline(
                    filename=version.original_filename,
                    mime_type=version.mime_type,
                )
            ),
            # A file the importer has not reached yet is shown as
            # itself, waiting. Hiding it would make the page look like
            # it had fewer materials than it does.
            "state": state,
            # A held shared-page file's sealed original, read-only
            # (docs/adr/0208): the resource id the download route takes.
            "original_pk": (
                resource.pk
                if state in SERVED_STATES
                and resource is not None
                and resource.size_bytes > 0
                and resource.pk in (servable or set())
                else None
            ),
            # The OneNote day the file was added, when the source has
            # one (docs/adr/0206); never the capture or import time.
            "added_at": resource.source_added_at if resource else None,
            "added_known": bool(resource and resource.source_added_at),
            "anchor": anchor_of(ordinal, source=source),
            "depth": depth,
            "depth_class": reading.depth_class(depth),
            "type": reading.file_type(resource.original_filename if resource else key),
            # Set by the view once it knows whether the page is a shared
            # dossier (`_quiet_common_state`).
            "quiet": False,
            # A later capture's version this reading opens: its number and its
            # OneNote modification day when plausible (never the import day).
            "later": (
                {"number": later.version.version_number, "modified_at": later.modified_at}
                if later is not None
                else None
            ),
            # «uus» / «uus versioon» when this reading brought it.
            "change": change,
        }

    out: list[dict] = []
    placed: set[str] = set()
    last = 0
    for block in stored:
        kind = block.get("kind", "TEXT")
        last = max(last, int(block.get("ordinal") or 0))
        if kind == "TITLE":
            # The page's own title is already the heading. Repeating it as the
            # first line of the narrative reads like a mistake.
            continue
        if kind in {"FILE_ATTACHMENT", "IMAGE"}:
            key = block.get("resource_key", "")
            placed.add(key)
            out.append(file_block(key, block.get("ordinal", 0), depth=reading.depth_of(block)))
        else:
            # Decoded once where the capture proves it encoded (UI-12,
            # `historical_reading.display_text`); escaped by the template.
            text = reading.display_text(block).strip()
            if text:
                ordinal = block.get("ordinal", 0)
                change = ""
                if changes is not None and ordinal in changes.added:
                    change = "added"
                elif changes is not None and ordinal in changes.changed:
                    change = "changed"
                out.append(
                    {
                        "kind": "text",
                        "ordinal": ordinal,
                        "text": text,
                        "parts": reading.text_parts(text),
                        "depth": reading.depth_of(block),
                        "depth_class": reading.depth_class(reading.depth_of(block)),
                        "list_item": kind == "LIST_ITEM",
                        "anchor": anchor_of(ordinal),
                        "heading": ordinal in heads,
                        "dated": dated.get(ordinal) if ordinal in anchored else None,
                        "change": change,
                    }
                )
    unplaced = [
        key
        for key in resources
        if key not in placed
        and (files is None or key in files.known)
        and getattr(documents.get(key), "error_code", "") != "CONTINUES_EARLIER_BLOCK"
    ]
    if unplaced:
        # Which capture the text is from, and when, is provenance: it is in
        # the page's technical details, not in the reading flow (UI-12).
        out.append(
            {
                "kind": "notice",
                "ordinal": last + 1,
                "text": (
                    "Järgmised failid on samal OneNote'i lehel, kuid lehe salvestatud "
                    "tekstis pole neil kohta (hilisem hõive või plokita fail)."
                ),
            }
        )
        for offset, key in enumerate(unplaced, start=2):
            out.append(file_block(key, last + offset, source=False))
    return out


#: A deliberate «not now» recorded by an importer (`SKIPPED`), by its code, and
#: the state the page shows for it. None of these is a failure: the original is
#: kept in the source corpus and nothing was lost (docs/adr/0205 §4, docs/adr/0206).
HELD_STATES = {
    # A page linked to several Teemad: which Teema a file belongs to is a
    # person's decision, never the importer's (owner decision D4).
    "SHARED_PAGE_AWAITING_REVIEW": "held_shared",
    "LARGER_THAN_EVIDENCE_LIMIT": "held_too_large",
    # A row of an earlier capture of the same page, superseded by a later one.
    "EARLIER_CAPTURE_NOT_IMPORTED": "superseded",
    # The evidence pilot's review outcomes (app/legacy_import/evidence_pilot.py).
    "RECORD_HELD_FOR_REVIEW": "held_review",
    # A later capture of an imported page (docs/adr/0205, amendment of
    # 2026-11-05). A moved file proven to be the earlier block is that same file,
    # already shown in its place; every other later-capture doubt waits for a
    # person rather than becoming a second Document.
    "CONTINUES_EARLIER_BLOCK": "superseded",
    "MOVED_BLOCK_BYTES_CHANGED": "held_review",
    "AMBIGUOUS_EARLIER_BLOCK": "held_review",
    "RESEMBLES_EARLIER_FILE_UNPROVEN": "held_review",
    "SAME_FILE_ON_ANOTHER_PAGE_OF_TEEMA": "held_review",
    "BYTES_CHANGED_UNDER_SAME_BLOCK": "held_review",
    "BLOCK_TIME_CHANGED_UNDER_SAME_BLOCK": "held_review",
    "COMMENT_CHANGED_SINCE_IMPORT": "held_review",
}

#: The file states whose sealed original the page offers (docs/adr/0208). The
#: download route keeps its own list of the hold codes it serves.
SERVED_STATES = frozenset({"held_shared"})


def _file_state(resource: Any, record: Any) -> str:
    """What actually happened to one attachment, said in one word.

    The first real import found this: six attachments in the corpus are zero
    bytes in OneNote itself, `add_evidence_version` refuses to store an empty
    evidence file — correctly, an empty file is not evidence — and the page then
    showed them as "Kopeerimisel" for ever. A file that will never arrive must
    not read as one that is on its way.

    `empty` and `unavailable` are separated because they are different facts
    about the source. An empty attachment is exactly what the lawyer's OneNote
    page contained; an unavailable one means the copy failed and is worth an
    operator's attention.

    **A file held on purpose is neither** (ONENOTE-UI-003, 2026-11-05). The
    capture import records every file of a page shared by several Teemad as
    `SKIPPED · SHARED_PAGE_AWAITING_REVIEW`, and this function used to call
    every recorded, non-imported, non-empty file `unavailable` — so 5,539 held
    decisions read «Kopeerimine ebaõnnestus», which a lawyer reads as evidence
    lost. Only a `FAILED` row is a failure now; a `SKIPPED` row says what it was
    held for (`HELD_STATES`), and one whose code this view does not know reads
    as «not imported», never as an error.
    """
    if record is None:
        return "pending"
    if record.document_id is not None:
        return "imported"
    if is_empty_at_source(resource) or record.error_code == "EMPTY_FILE":
        return "empty"
    if record.state == ResourceImportState.SKIPPED:
        return HELD_STATES.get(record.error_code, "not_imported")
    return "unavailable"


# GET and HEAD only, like the held originals (source_originals.py): OPTIONS, which
# CSRF does not guard, served and audited the page XML like a GET.
@require_safe
@login_required
def source_xml(request: HttpRequest, pk: Any) -> HttpResponseBase:
    """The page's own XML, for somebody who needs the evidence itself.

    Always an attachment. This is OneNote's markup, it is untrusted like any
    stored file, and it is never rendered — the readable version is the page
    above (Stage-2D brief 11).

    The whole page's business content leaves the system here, so it is audited
    as every other served file is (`DOCUMENT_DOWNLOADED`, through the shared-gate
    helper); a stored key whose object is gone is a 404 and a failed audit row,
    never a 500, and neither the key nor the page title is in the answer.

    A HEAD is not a download (QA-07): the same door and GET's headers, the
    length from the stored file's directory entry, the XML never opened and no
    audit row written.
    """
    from app.legacy_import.historical_apply import legacy_source_storage

    link = get_object_or_404(visible_links(request.user), pk=pk)
    page = link.source_page
    # A later captured version's own XML (`?hoive=`, live-sync round 2): the
    # same door, the same audit, that reading's stored key and hash.
    token = request.GET.get(versions.QUERY_PARAM)
    storage_key, sha256, filename = page.source_xml_storage_key, page.source_xml_sha256, ""
    if token is not None:
        shown = versions.select_reading(versions.page_readings(page), token)
        if not shown.is_original:
            storage_key = shown.revision.source_xml_storage_key
            sha256 = shown.revision.source_xml_sha256
            filename = f"{page.page_key}-v{shown.number}.xml"
    if not storage_key:
        return HttpResponse(status=404)

    if is_head(request):
        try:
            size = legacy_source_storage().size(storage_key)
        except FileNotFoundError:
            logger.error(
                "historical source XML missing page=%s storage_key=%s method=HEAD",
                page.pk,
                storage_key,
            )
            raise Http404("Lehe lähte-XML-i ei leitud hoidlast.") from None
        head = head_response(content_type="application/xml", content_length=size)
        return _source_xml_headers(head, page, filename)

    def audit(*, succeeded: bool, outcome: str = "") -> None:
        detail = {
            "source": "onenote_source_xml",
            "matter": str(link.matter_id),
            "sha256": sha256,
            "disposition": "attachment",
        }
        if outcome:
            detail["outcome"] = outcome
        record_security_event(
            event_type=SecurityEventType.DOCUMENT_DOWNLOADED,
            actor=request.user if request.user.is_authenticated else None,
            subject=page,
            ip_address=client_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", ""),
            succeeded=succeeded,
            detail=shared_gate.audit_detail(request, **detail),
        )

    try:
        handle = legacy_source_storage().open(storage_key, "rb")
    except FileNotFoundError:
        logger.error(
            "historical source XML missing page=%s storage_key=%s",
            page.pk,
            storage_key,
        )
        audit(succeeded=False, outcome="source_object_missing")
        raise Http404("Lehe lähte-XML-i ei leitud hoidlast.") from None
    audit(succeeded=True)
    response = FileResponse(handle, content_type="application/xml", as_attachment=True)
    return _source_xml_headers(response, page, filename)


def _source_xml_headers(
    response: HttpResponseBase, page: Any, filename: str = ""
) -> HttpResponseBase:
    """The page XML's headers, for its GET and its HEAD alike."""
    response["Content-Disposition"] = content_disposition(
        "attachment", filename or f"{page.page_key}.xml"
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _require_administrator(request: HttpRequest) -> None:
    """The reconciliation queue is migration work, not legal work.

    Gated on the URL rather than only hidden from the navigation: a route that
    is merely unlinked is still a route, and this one can create Matters
    (Stage-2D brief 39).
    """
    if not may_review_historical_matches(request.user):
        raise Http404
    # The queue is the administrator's; its rows — OneNote page titles, sizes,
    # the Excel title, the proposed Matter — are business content, which the
    # administrator reads only through a break-glass grant (docs/adr/0181). A
    # 403 rather than the 404 above: the route is theirs, its content is not
    # yet, and saying so is what sends them to ask for a grant.
    if not may_read_business_content(request.user):
        raise PermissionDenied(QUEUE_NEEDS_A_READER)


#: The one answer for a Matter this reviewer cannot link to: absent, deleted, malformed, or
#: restricted beyond what they may read. One sentence for all of them, so the queue is not a
#: way to learn which (ENG-067).
MATTER_NOT_FOUND = "Valitud teemat ei leitud."


@dataclass(frozen=True)
class QueueRow:
    """One candidate, and the Matter it proposes as this reviewer may see it.

    ``matter`` is ``None`` both where no Matter is proposed and where the one
    proposed is not readable by this reviewer; ``hidden`` tells the two apart
    without naming anything. Technical administration is not business access
    (docs/adr/0005): a queue row pointing at a RESTRICTED Matter used to print its
    title and link its id (ENG-067). The same shape `archive_detail` uses
    (`MatterView`), so the template is never trusted to check a flag beside a
    live object.
    """

    candidate: Any
    matter: Any
    hidden: bool


def queue_rows(candidates: list[Any], user: Any) -> list[QueueRow]:
    """Wrap each candidate with its Matter as ``user`` may see it. One query."""
    from app.legacy_import.archive_views import _visible_matter_ids

    visible = _visible_matter_ids(user, [candidate.matter_id for candidate in candidates])
    return [
        QueueRow(
            candidate=candidate,
            matter=candidate.matter if candidate.matter_id in visible else None,
            hidden=candidate.matter_id is not None and candidate.matter_id not in visible,
        )
        for candidate in candidates
    ]


def _reviewer(request: HttpRequest) -> Any:
    """The signed-in person, as the model wants them.

    Every view here is `@login_required`, so `request.user` is a real User —
    but the type checker sees the `AnonymousUser` union that decorator cannot
    narrow, and three casts at three call sites is worse than one helper that
    says why.
    """
    return request.user


# -- reconciliation review -------------------------------------------------


@require_safe
@login_required
def review_queue(request: HttpRequest) -> HttpResponse:
    """What the audit could not settle, in one list with the evidence beside it."""
    _require_administrator(request)
    state = request.GET.get("olek") or CandidateState.PENDING
    candidate_class = request.GET.get("klass") or ""

    candidates = HistoricalMatchCandidate.objects.select_related(
        # `decided_by` too: it is
        # rendered on every decided row, and without it each one costs a query.
        "source_page",
        "matter",
        "decided_by",
    ).order_by("candidate_class", "-score")
    if state:
        candidates = candidates.filter(state=state)
    if candidate_class:
        candidates = candidates.filter(candidate_class=candidate_class)

    counts = _pending_counts_by_class()

    return render(
        request,
        "legacy_import/review_queue.html",
        {
            "rows": queue_rows(list(candidates[:200]), request.user),
            "total": candidates.count(),
            "counts": counts,
            "state": state,
            "candidate_class": candidate_class,
            "classes": CandidateClass.choices,
            "states": CandidateState.choices,
            "nav_active": "haldus",
        },
    )


def _pending_counts_by_class() -> dict[str, int]:
    """Unreviewed work per class, in one query rather than one query per class.

    Every class appears whether or not it has rows: the filter strip reads
    this, and a class missing from it reads as "no such class" rather than
    "nothing left to do".
    """
    tally: dict[str, int] = dict.fromkeys(CandidateClass.values, 0)
    rows = (
        HistoricalMatchCandidate.objects.filter(state=CandidateState.PENDING)
        .order_by()
        .values("candidate_class")
        .annotate(total=Count("id"))
    )
    for row in rows:
        if row["candidate_class"] in tally:
            tally[row["candidate_class"]] = row["total"]
    return tally


@login_required
@require_http_methods(["POST"])
def review_decide(request: HttpRequest, pk: Any) -> HttpResponse:
    """Record one decision, and do what it implies. Idempotently.

    A reviewer who clicks twice, or whose browser retries, must not get two
    Matters or two links. Every branch below is a get-or-create or a state
    change that is already true the second time (Stage-2D brief 41).
    """
    _require_administrator(request)
    get_object_or_404(HistoricalMatchCandidate, pk=pk)
    decision = request.POST.get("decision", "")

    handlers = {
        "link": _link_to_matter,
        "create": _create_matter_from_page,
        "background": lambda c, r: _mark(c, r, CandidateState.BACKGROUND),
        "container": lambda c, r: _mark(c, r, CandidateState.CONTAINER),
        "reject": lambda c, r: _mark(c, r, CandidateState.REJECTED),
    }
    handler = handlers.get(decision)
    if handler is None:
        messages.error(request, "Tundmatu otsus.")
        return redirect("legacy_import:review_queue")

    try:
        # Locked for the whole decision, so a second press waits and then finds
        # what the first one did.
        with transaction.atomic():
            candidate = get_object_or_404(
                HistoricalMatchCandidate.objects.select_for_update(), pk=pk
            )
            message = handler(candidate, request)
    except ValueError as error:
        messages.error(request, str(error))
        return redirect("legacy_import:review_queue")

    messages.success(request, message)
    return redirect("legacy_import:review_queue")


def _link_to_matter(candidate: HistoricalMatchCandidate, request: HttpRequest) -> str:
    reviewer = _reviewer(request)
    if candidate.matter is None or candidate.source_page is None:
        raise ValueError("Kandidaadil puudub teema või lähteleht.")
    if not Matter.objects.visible_to(request.user).filter(pk=candidate.matter_id).exists():
        # A proposal pointing at a Matter this reviewer may not read is not one
        # they may act on: linking would write onto it and the answer would name
        # it (ENG-067). The same sentence as for a Matter that is not there.
        raise ValueError(MATTER_NOT_FOUND)
    MatterSourcePage.objects.get_or_create(
        matter=candidate.matter,
        source_page=candidate.source_page,
        defaults={
            "relationship_kind": SourceRelationshipKind.RELATED,
            "match_method": SourceMatchMethod.REVIEWED_MATCH,
            "match_class": SourceMatchClass.REVIEWED,
            "source_audit_reference": f"review:{candidate.pk}",
            "reviewed_by": reviewer,
            "reviewed_at": timezone.now(),
        },
    )
    _mark(candidate, request, CandidateState.LINKED, matter=candidate.matter)
    return (
        f"Leht seoti teemaga {candidate.matter.display_reference or candidate.matter.title[:40]}."
    )


def _create_matter_from_page(candidate: HistoricalMatchCandidate, request: HttpRequest) -> str:
    reviewer = _reviewer(request)
    if candidate.source_page is None:
        raise ValueError("Kandidaadil puudub lähteleht.")
    # Two proposals may name one page: the page is locked too.
    page = LegacySourcePage.objects.select_for_update().get(pk=candidate.source_page.pk)
    existing = MatterSourcePage.objects.filter(
        source_page=page, match_method=SourceMatchMethod.ONENOTE_ONLY_MATTER
    ).first()
    if existing is not None:
        _mark(candidate, request, CandidateState.MATTER_CREATED, matter=existing.matter)
        return "Sellest lehest on teema juba loodud."

    matter = Matter.objects.create(
        title=(page.title or "Ajalooline teema")[:2000],
        reference_year=None,
        reference_number=None,
        record_mode=RecordMode.ARCHIVE,
        origin=MatterOrigin.LEGACY_ONENOTE,
        data_quality_tier=DataQualityTier.TIER_3_REGISTER_ARCHIVE,
        reporting_year=page.source_created_at.year if page.source_created_at else None,
        is_open=False,
    )
    MatterSourcePage.objects.create(
        matter=matter,
        source_page=page,
        relationship_kind=SourceRelationshipKind.PRIMARY,
        match_method=SourceMatchMethod.ONENOTE_ONLY_MATTER,
        match_class=SourceMatchClass.REVIEWED,
        source_audit_reference=f"review:{candidate.pk}",
        reviewed_by=reviewer,
        reviewed_at=timezone.now(),
    )
    _mark(candidate, request, CandidateState.MATTER_CREATED, matter=matter)
    return f"Loodi ajalooline teema „{matter.title[:50]}“."


def _mark(
    candidate: HistoricalMatchCandidate,
    request: HttpRequest,
    state: str,
    *,
    matter: Matter | None = None,
) -> str:
    candidate.state = state
    candidate.decided_by = _reviewer(request)
    candidate.decided_at = timezone.now()
    candidate.decision_note = (request.POST.get("note") or "")[:2000]
    if matter is not None:
        candidate.resulting_matter = matter
    candidate.save(
        update_fields=[
            "state",
            "decided_by",
            "decided_at",
            "decision_note",
            "resulting_matter",
            "updated_at",
        ]
    )
    return f"Märgitud: {candidate.get_state_display()}."


def historical_summary(matter: Matter, user: Any) -> dict[str, Any]:
    """The compact fact for a Matter's overview.

    Counts and one section name. The whole page belongs on the page, not on a
    dashboard that a lawyer reads in three seconds (Stage-2D brief 34).
    """
    links = list(visible_links(user).filter(matter=matter))
    earlier = predecessor_pages(matter, user, own=links)
    if not links:
        return {"links": [], "predecessor_pages": earlier} if earlier else {}
    sections = list(dict.fromkeys(link.source_page.source_section for link in links))
    statuses = import_statuses(links)
    for link in links:
        # Read by the page's row in «Ajalooline OneNote».
        link.import_status = statuses[link.pk]
    return {
        "links": links,
        "page_count": len(links),
        # The files the pages show now, every capture's (the same count as their
        # status chips), not the first capture's `file_count` (QA-E, 2026-11-05).
        "file_count": sum(status.files for status in statuses.values()),
        "files_known": any(status.files_known for status in statuses.values()),
        "sections": sections,
        "first": links[0],
        "status": teema_import_status(list(statuses.values())),
        "predecessor_pages": earlier,
    }


def predecessor_pages(matter: Matter, user: Any, *, own: list[Any]) -> list[dict[str, Any]]:
    """The earlier stages' own OneNote pages, for «Eelnevate etappide ajalooline materjal».

    A Teema that continues another (`Matter.superseded_by`, docs/adr/0207) often
    started its dossier under the earlier reference. Those pages are listed
    here, each through the *predecessor's* link — so the page view a reader
    lands on is the predecessor's, governed by the predecessor's scope — and
    each page once, by its own identity. A page this Teema links itself is not
    repeated; its own row in «Ajalooline OneNote» says it is in an earlier
    stage's dossier too (`shared_with_earlier`, set on `own`). Nothing is
    counted into this Teema's files: these are not its Documents (docs/adr/0208).

    **Every readable earlier stage, through every branch** — the same graph
    «Varasemad etapid» lists (`historical_predecessors`, docs/adr/0209), so the
    two surfaces cannot disagree about which stages there are. It used to be the
    linear part of the chain plus the direct predecessors, which left out a
    converging grand-predecessor's pages (QA-11, 2026-11-05). Earliest stage
    first; a page several stages hold is listed once, through the earliest
    stage's link, and names every stage holding it.

    Only readable predecessors are walked (`historical_predecessors` re-reads
    every level through `visible_to` and does not pass through a stage the
    reader may not open, nor through a deleted one), and a predecessor's page
    link is read through `visible_links`. No read is granted by the edge itself.
    """
    from app.matters.continuations import historical_predecessors

    stages = [stage.matter for stage in historical_predecessors(matter, user).stages]
    for link in own:
        link.shared_with_earlier = []
    if not stages:
        return []
    own_by_page = {link.source_page_id: link for link in own}
    order = {stage.pk: index for index, stage in enumerate(stages)}
    theirs = sorted(
        visible_links(user).filter(matter__in=[stage.pk for stage in stages]),
        key=lambda link: (order[link.matter_id], link.source_page.title or "", str(link.pk)),
    )
    pages: dict[Any, dict[str, Any]] = {}
    for link in theirs:
        mine = own_by_page.get(link.source_page_id)
        if mine is not None:
            if link.matter not in mine.shared_with_earlier:
                mine.shared_with_earlier.append(link.matter)
            continue
        entry = pages.setdefault(link.source_page_id, {"link": link, "stages": []})
        if link.matter not in entry["stages"]:
            entry["stages"].append(link.matter)
    rows = list(pages.values())
    statuses = import_statuses([row["link"] for row in rows])
    for row in rows:
        row["page"] = row["link"].source_page
        row["import_status"] = statuses[row["link"].pk]
    return rows


# -- what the import records say -------------------------------------------

#: The order a page's file counts are said in, and the words. Imported first,
#: then what is held on purpose, then what is wrong. `superseded` is absent: an
#: earlier capture's row is not a file on the page as it is now.
_STATUS_PARTS = (
    ("imported", "imporditud", ""),
    ("held_shared", "ootab teemaga seostamist", "waiting"),
    ("held_review", "ootab ülevaatust", "waiting"),
    ("held_too_large", "ületab tõendi ülempiiri", "waiting"),
    ("empty", "oli OneNote'is tühi", ""),
    ("not_imported", "jäeti importimata", ""),
    ("pending", "on veel importimata", "waiting"),
    ("unavailable", "kopeerimine ebaõnnestus", "problem"),
)


def _files(n: int) -> str:
    return "1 fail" if n == 1 else f"{n} faili"


@dataclass(frozen=True)
class ImportStatus:
    """One page's files as the import rows record them (ONENOTE-UI-002).

    Counted from `LegacySourceResourceImport`, one state per file block of the
    page as it is now (`_file_state`, the same answer the page view prints) —
    never inferred from the page row existing, which says only that the page's
    text is here.
    """

    counts: dict[str, int]
    files: int
    #: False for a page stored as text only whose files stood on it in OneNote
    #: (`onenote_page_texts`): their number here says nothing about the page, so
    #: nothing is said about files at all.
    files_known: bool = True

    @property
    def label(self) -> str:
        """The page row's chip: «Kõik 27 faili imporditud», «145 faili ootab teemaga seostamist»."""
        if not self.files:
            return "Lehel ei ole faile" if self.files_known else ""
        imported = self.counts.get("imported", 0)
        empty = self.counts.get("empty", 0)
        if imported and imported + empty == self.files:
            text = f"Kõik {imported} faili imporditud" if imported > 1 else "Fail imporditud"
            return text + (f" · {_files(empty)} oli OneNote'is tühi" if empty else "")
        return " · ".join(
            f"{_files(self.counts[state])} {words}"
            for state, words, _tone in _STATUS_PARTS
            if self.counts.get(state)
        )

    @property
    def tone(self) -> str:
        """`problem` when any copy failed, `waiting` when anything is held or pending."""
        tones = {tone for state, _w, tone in _STATUS_PARTS if self.counts.get(state)}
        return "problem" if "problem" in tones else "waiting" if "waiting" in tones else ""


def import_statuses(links: list[Any]) -> dict[Any, ImportStatus]:
    """Every link's `ImportStatus`, from one query over the links' import rows."""
    records: dict[Any, dict[str, Any]] = {link.pk: {} for link in links}
    for record in LegacySourceResourceImport.objects.filter(
        matter_source_page__in=[link.pk for link in links]
    ).select_related("resource"):
        records[record.matter_source_page_id][record.resource.resource_key] = record
    # The page view also lists every catalogued file no stored block reaches (a
    # later capture's, or a capture's files on a reused pilot page), after the
    # narrative (`_rendered_blocks`). Counted here the same way, so the chip and
    # «Allikas» never say less than the page shows (one query for all pages).
    catalogue: dict[Any, list[Any]] = {}
    for resource in LegacySourceResource.objects.filter(
        source_page__in={link.source_page_id for link in links}
    ).only("pk", "source_page_id", "resource_key", "size_bytes"):
        catalogue.setdefault(resource.source_page_id, []).append(resource)
    out = {}
    for link in links:
        mine = records[link.pk]
        states = []
        placed = set()
        for block in link.source_page.blocks or []:
            if block.get("kind") not in {"FILE_ATTACHMENT", "IMAGE"}:
                continue
            placed.add(block.get("resource_key", ""))
            found = mine.get(block.get("resource_key", ""))
            states.append(_file_state(found.resource if found else None, found))
        for resource in catalogue.get(link.source_page_id, []):
            found = mine.get(resource.resource_key)
            if resource.resource_key in placed or (
                found is not None and found.error_code == "CONTINUES_EARLIER_BLOCK"
            ):
                continue
            states.append(_file_state(resource, found))
        counts = {state: states.count(state) for state in set(states) if state != "superseded"}
        files = sum(counts.values())
        out[link.pk] = ImportStatus(
            counts=counts,
            files=files,
            files_known=bool(files)
            or not any(
                block.get("kind") == "FILE_NOT_CAPTURED" for block in link.source_page.blocks or []
            ),
        )
    return out


def teema_import_status(statuses: list[ImportStatus]) -> dict[str, Any]:
    """The Teema's sentence under «Allikas», from its pages' import records.

    It replaced a fixed «Lehe sisu ja manuseid ei ole Juristidesse imporditud»,
    which stayed on every Teema after its OneNote files had been imported
    (ONENOTE-UI-002, 2026-11-05).

    A page whose files are all here says nothing: the owner removed the
    «Lehe sisu ja kõik N faili on Juristidesse imporditud …» confirmation in
    every count (UX-005, 2026-11-26), and the page's own chip in «Ajalooline
    OneNote» still carries the counts. Only what is still outstanding — files
    not imported, or a page shared between Teemad — is said here.
    """
    total = ImportStatus(
        counts={
            state: sum(s.counts.get(state, 0) for s in statuses) for state, _w, _t in _STATUS_PARTS
        },
        files=sum(s.files for s in statuses),
    )
    lines = []
    if total.files:
        imported = total.counts["imported"]
        empty = total.counts["empty"]
        if not (imported and imported + empty == total.files):
            lines.append(f"Lehe sisu on Juristides. Failid: {total.label}.")
        if total.counts["held_shared"]:
            lines.append(
                "Leht on seotud mitme teemaga: faili kuuluvuse otsustab inimene; "
                "originaalid on lähtekorpuses alles."
            )
    return {"lines": lines, "tone": total.tone, "counts": total.counts, "files": total.files}
