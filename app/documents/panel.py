"""The document panel: one file's details and corrections, beside the list.

Opened from a row of the Teema's Dokumendid (`⋯` → «Muuda dokumenti» or
«Dokumendi andmed», and the ⓘ after the title) instead of a page of its own
(owner, 2026-12-30). Two ways in, one content:

* `documents:document_panel` answers the fragment static/js/document-panel.js
  puts into the drawer, on demand;
* the list itself draws the drawer already open for
  `?dokument=<id>&paneel=<part>` (`render_panel`), which is where every link
  goes without script, and where a refused correction comes back with its reason.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from django.contrib.messages import get_messages
from django.http import HttpRequest
from django.template.loader import render_to_string
from django.urls import reverse

from app.core.authorization import may_write_business_content
from app.core.decorators import viewer_for
from app.documents import file_scan, inline
from app.documents.containers import is_signed_container_version
from app.documents.email_intake import attachments_of, left_out_parts, parent_email_of
from app.documents.preview import build_preview
from app.documents.services import (
    new_version_refusal,
    offered_document_roles,
    opinion_evidence_statuses,
    removal_refusal,
    role_change_refusal,
)

#: `?paneel=` — which part of the panel stands open. Fixed values; anything else
#: opens no panel on the list, and the details in the fragment.
PANEL_PARAM = "paneel"
PART_EDIT = "muuda"
PART_DATA = "andmed"
#: The edit part with «Kustuta dokument» open inside it: a refused removal.
PART_REMOVE = "eemalda"
PARTS = (PART_EDIT, PART_DATA, PART_REMOVE)

PANEL_TEMPLATE = "documents/partials/document_panel.html"


def list_path(document: Any, *, part: str = "") -> str:
    """Dokumendid with this file's row drawn, and its panel open on ``part``.

    Without a part there is no `#fragment`: the message that says what was saved
    stands at the top of the page, and going to the row would scroll it away.
    """
    page = reverse("matters:matter_documents", kwargs={"pk": document.matter_id})
    if not part:
        return f"{page}?dokument={document.pk}"
    return f"{page}?dokument={document.pk}&{PANEL_PARAM}={part}#dokument-{document.pk}"


def panel_context(request: HttpRequest, document: Any, *, part: str) -> dict[str, Any]:
    """Everything the panel prints about one document the reader may open.

    What may be corrected, and what refuses it, is asked of the services
    (docs/adr/0120, UQ-12): only for a writer on an open Matter, with each
    refusal in the service's own sentence.
    """
    viewer = viewer_for(request)
    version = document.current_version
    can_correct = may_write_business_content(request.user) and document.matter.is_open
    statuses = opinion_evidence_statuses(document) if can_correct else set()
    parent_email = parent_email_of(version, viewer=viewer) if version is not None else None
    editing = part in (PART_EDIT, PART_REMOVE) or version is None
    return {
        "matter": document.matter,
        "document": document,
        "version": version,
        "versions": list(document.versions.order_by("-version_number")),
        "can_correct": can_correct,
        "edit_open": can_correct and editing,
        "remove_open": can_correct and part == PART_REMOVE,
        "data_open": not (can_correct and editing),
        "role_choices": offered_document_roles(document.role) if can_correct else [],
        "role_refusal": role_change_refusal(document, statuses) if can_correct else "",
        # «Lisa uus versioon» saves once per drawn form (`spend_document_form`).
        "version_once_token": uuid.uuid4() if can_correct else "",
        "version_refusal": new_version_refusal(document, statuses) if can_correct else "",
        "removal_refusal": removal_refusal(document, statuses) if can_correct else "",
        "file_kind": (
            inline.extension_of(version.original_filename).lstrip(".").upper()
            if version is not None
            else ""
        ),
        "preview": build_preview(version) if version is not None else None,
        # Provenance in both directions: what this file arrived inside, and what
        # arrived inside it.
        "parent_email": parent_email,
        "parent_is_container": (
            parent_email is not None and is_signed_container_version(parent_email.parent_version)
        ),
        "attachments": attachments_of(version, viewer=viewer) if version is not None else [],
        "left_out": left_out_parts(version) if version is not None else [],
        # The virus check holds this file back until an administrator decides (ADR 0270).
        "locked_note": (
            file_scan.LOCKED_FILE if version is not None and file_scan.is_locked(version) else ""
        ),
        "is_signed_container": version is not None and is_signed_container_version(version),
        "onenote_addition": onenote_addition_of(version) if version is not None else None,
    }


def render_panel(request: HttpRequest, document: Any, *, part: str) -> str:
    """The panel for the list to draw open, with any message that is waiting.

    The drawer covers the top of the page, where messages stand, so the reason a
    correction was refused is printed in the panel, beside the form it is about.
    """
    context = panel_context(request, document, part=part)
    context["panel_messages"] = list(get_messages(request))
    return render_to_string(PANEL_TEMPLATE, context, request=request)


@dataclass(frozen=True)
class OneNoteAddition:
    """An imported file's OneNote addition time, or the honest absence of one."""

    #: `30.8.2021 11:48` in Tallinn time, or empty when the source has none.
    display: str
    #: The source field it was read from, or empty.
    basis: str
    #: Whether that time is older than the page the file is on now — content
    #: moved or copied in (`app.matters.timeline.ONENOTE_PREDATES_PAGE`).
    predates_page: bool = False


def onenote_addition_of(version: Any) -> OneNoteAddition | None:
    """When the source says this version's file was added to OneNote.

    Read off the import's own row (`LegacySourceResourceImport`) and the source
    resource it copied; ``None`` when no import brought this version — a
    person's upload has no OneNote time to state.
    """
    from django.utils import timezone

    from app.legacy_import.source_pages import LegacySourceResourceImport

    row = (
        LegacySourceResourceImport.objects.filter(document_version=version)
        .select_related("resource", "resource__source_page")
        .first()
    )
    if row is None:
        return None
    added = row.resource.source_added_at
    if added is None:
        return OneNoteAddition(display="", basis="")
    local = timezone.localtime(added)
    page_created = row.resource.source_page.source_created_at
    return OneNoteAddition(
        display=f"{local.day}.{local.month}.{local.year} {local:%H:%M}",
        basis=row.resource.source_added_basis,
        predates_page=bool(page_created and added < page_created),
    )
