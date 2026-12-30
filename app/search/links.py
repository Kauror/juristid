"""Where a search result opens — one rule, read by every surface that links one.

Moved here from `app.search.views` (it was `_target_url`) when a second reader
arrived: the MCP server's `search` and `search_records` tools return the same
destination as an absolute URL (docs/adr/0185 §2). Two copies of this decision
would be two opinions about where an opinion lives, and the day one of them
learnt a new kind the other would quietly keep sending people to the Matter.

Relative paths only, built with `reverse()` from the typed identities the
authorized projection row carried — never from anything a caller typed. Making
them absolute is the caller's business (`app.mcp_server.links`), because the
page links relatively and must go on doing so.
"""

from __future__ import annotations

from typing import Any

from django.urls import reverse

from app.search.models import SearchSourceKind
from app.submissions.opinions import opinion_card_url


def matter_path(matter_id: Any) -> str:
    """The Teema page."""
    return reverse("matters:matter_detail", kwargs={"pk": matter_id})


def entry_path(matter_id: Any, entry_id: Any) -> str:
    """The Teema page, at the entry's own anchor in `Teema käik`."""
    return f"{matter_path(matter_id)}#sissekanne-{entry_id}"


def document_path(matter_id: Any, document_id: Any) -> str:
    """The Teema's Dokumendid, at this document's own row (owner, 2026-12-30).

    ``dokument`` makes the list include the row when it is past the first page
    of files (`matter_documents`); the fragment scrolls to it and marks it.
    """
    page = reverse("matters:matter_documents", kwargs={"pk": matter_id})
    return f"{page}?dokument={document_id}#dokument-{document_id}"


def source_page_path(link_id: Any) -> str:
    """One historical OneNote page, by its Matter↔page link (`MatterSourcePage`)."""
    return reverse("legacy_import:source_page", kwargs={"pk": link_id})


def target_path(result: Any) -> str:
    """Where clicking this result goes — as close to the source as practical.

    Server-rendered URLs and anchors, not a client-side router: the timeline is
    already one page with one anchor per entry, and Dokumendid has one per
    file. Building a navigation layer to get a few hundred pixels closer
    would be a large amount of machinery for a scroll position
    (Stage-2B brief 77).
    """
    kind = result.source_kind
    matter_url = matter_path(result.matter.pk)

    if (
        kind in (SearchSourceKind.DOCUMENT_FRAGMENT, SearchSourceKind.DOCUMENT)
        and result.document_id
    ):
        return document_path(result.matter.pk, result.document_id)
    if kind == SearchSourceKind.ENTRY and result.entry_id:
        return f"{matter_url}#sissekanne-{result.entry_id}"
    if kind == SearchSourceKind.LEGACY_SOURCE_PAGE and result.source_page_id:
        return source_page_path(result.source_page_id)
    if kind == SearchSourceKind.SUBMISSION and result.submission_id:
        # The Teema's «Koja arvamus» card, which lists every opinion of the
        # Matter with its day, its addressee and its file (owner, 2026-12-30;
        # docs/adr/0061, amendment of that day).
        #
        # The card rather than an anchor on the opinion file itself. The
        # projection carries `submission_id` and no document identity, and
        # resolving one per result would be a query per row *and* an
        # authorization decision per row: a Submission a reader may find can
        # point at a Document restricted below it, so an anchor built from the
        # submission alone would name a file the page then refuses to render.
        # The card answers the same question and cannot leak — every line on it
        # went through `Document.objects.visible_to` (AUTH-003 §21).
        return opinion_card_url(result.matter)
    return matter_url
