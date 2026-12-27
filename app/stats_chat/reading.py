"""Reading a record or a file for an answer, and what is never read (docs/adr/0260, 27.12.2026).

The readers are the MCP server's own (`fetch`, `get_matter`, `get_matter_documents`) and
decide first what the person asking may open. A file's text goes to the model provider with
the question, so this module narrows further:

* a «Piiratud» record is not read by these tools, whoever asks;
* a file locked by the virus check is not read (ADR 0270 leaves its text alone; this is
  «Küsi»'s own rule);
* a file that may hold survey answers, and with them people's personal data, is not read: any
  spreadsheet, and any file that stands on a Kaasamine or on an answer to one, in whichever
  copy or as an attachment of such an e-mail. A file nobody linked to its Kaasamine and which
  is no spreadsheet cannot be told from another one.

`search_everything` returns short extracts of files, so its extracts follow the last two rules.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterable, Mapping
from typing import Any

from django.db.models import Q

from app.mcp_server import ids

FETCH = "fetch"
DOCUMENTS = "get_matter_documents"
SEARCH = "search_everything"
#: The tools this module added: each leaves «Piiratud» records out.
TOOLS = (FETCH, "get_matter", DOCUMENTS)

#: What all the texts read for one question may take together, in characters, and what one
#: reading takes at most (`MCP_FETCH_MAX_CHARS`): none starts that could pass the first.
TOTAL_CHARS = 120_000
PART_CHARS = 20_000

CLOSED = (
    "Files of this kind are not read here (survey answers, spreadsheets and files held by the "
    "virus check). Say that the file has to be opened in Juristid, and use other sources."
)
FULL = (
    "Reading limit reached for this question: answer with what you have read, and say that "
    "not everything was read."
)
CHANGED = "The file changed while it was read. Fetch it again."

_SPREADSHEET_ENDINGS = (
    ".xls",
    ".xlsx",
    ".xlsm",
    ".xlsb",
    ".xlt",
    ".xltx",
    ".xltm",
    ".ods",
    ".csv",
    ".tsv",
)
_SPREADSHEET_TYPES = ("spreadsheet", "ms-excel", "csv", "tab-separated")
_ON_A_CONSULTATION = ("engagement__isnull", "external_position__engagement__isnull")


class ClosedFile(Exception):
    """The person may open this file; its text is not sent to the model."""


class ChangedFile(Exception):
    """A newer version came between the reading and the check."""


def scope(tool: str) -> contextlib.AbstractContextManager[None]:
    """What the tool's reader runs in."""
    from app.core.authorization import without_restricted

    return without_restricted() if tool in TOOLS else contextlib.nullcontext()


def _is_spreadsheet(version: Any) -> bool:
    from app.documents.containers import parsing_mime_type

    if str(version.original_filename).lower().endswith(_SPREADSHEET_ENDINGS):
        return True
    kind = parsing_mime_type(version).lower()
    return any(part in kind for part in _SPREADSHEET_TYPES)


def _consultation_contents(contents: Iterable[str]) -> set[str]:
    """Those of the contents (SHA-256) that stand on a Kaasamine in any copy, or came
    attached to an e-mail that does."""
    from app.documents.derivatives import EmailAttachmentLink
    from app.documents.links import DocumentLink
    from app.documents.models import DocumentVersion

    linked = Q()
    for path in _ON_A_CONSULTATION:
        linked |= Q(**{path: False})
    documents = DocumentLink.objects.filter(linked).values("document_id")
    contents = list(contents)
    found = set(
        DocumentVersion.objects.filter(sha256__in=contents, document_id__in=documents).values_list(
            "sha256", flat=True
        )
    )
    found.update(
        EmailAttachmentLink.objects.filter(
            attachment_version__sha256__in=contents, parent_version__document_id__in=documents
        ).values_list("attachment_version__sha256", flat=True)
    )
    return found


def closed_versions(version_ids: Iterable[Any]) -> set[Any]:
    """Those of the file versions whose text is not sent to the model."""
    from app.documents.file_scan import locked_contents
    from app.documents.models import DocumentVersion

    versions = list(DocumentVersion.objects.filter(pk__in=set(version_ids)))
    if not versions:
        return set()
    barred = locked_contents() | _consultation_contents({v.sha256 for v in versions})
    return {v.pk for v in versions if v.sha256 in barred or _is_spreadsheet(v)}


def _versions(source_ids: Iterable[Any]) -> dict[str, Any]:
    """The file version behind each `doc:` and `frag:` id; the other ids are not files."""
    from app.documents.derivatives import DocumentTextFragment
    from app.documents.models import Document

    documents: dict[Any, list[str]] = {}
    fragments: dict[Any, list[str]] = {}
    for value in source_ids:
        try:
            source = ids.parse_source_id(value)
        except ids.MalformedSourceId:
            continue
        if source.prefix == ids.DOCUMENT:
            documents.setdefault(source.pk, []).append(value)
        elif source.prefix == ids.FRAGMENT:
            fragments.setdefault(source.pk, []).append(value)
    found: dict[str, Any] = {}
    for wanted, rows in (
        (
            documents,
            Document.objects.filter(pk__in=documents).values_list("pk", "current_version_id"),
        ),
        (
            fragments,
            DocumentTextFragment.objects.filter(pk__in=fragments).values_list(
                "pk", "derivative__version_id"
            ),
        ),
    ):
        if not wanted:
            continue
        for pk, version_id in rows:
            for value in wanted[pk]:
                found[value] = version_id
    return found


def narrowed(tool: str, answer: Any) -> Any:
    """The reader's answer without what is not sent to the model.

    After the reader, so somebody who may not open a file learns nothing from the refusal.
    """
    if not isinstance(answer, Mapping):
        return answer
    if tool == FETCH:
        return _narrowed_fetch(dict(answer))
    if tool == DOCUMENTS:
        return _narrowed_documents(dict(answer))
    if tool == SEARCH:
        return _narrowed_search(dict(answer))
    return answer


def _narrowed_fetch(answer: dict[str, Any]) -> dict[str, Any]:
    from app.documents.models import DocumentVersion

    version_id = _versions([answer.get("id")]).get(str(answer.get("id")))
    if version_id is None:
        return answer
    if closed_versions([version_id]):
        raise ClosedFile
    metadata = dict(answer.get("metadata") or {})
    # A page of an earlier version keeps that version; the reader names the current one's number.
    if metadata.get("is_current_version", True):
        number = DocumentVersion.objects.values_list("version_number", flat=True).get(pk=version_id)
        if number != metadata.get("version_number"):
            raise ChangedFile
    # The exact version read: what an answer's quote is checked against, then and later.
    metadata["version_id"] = str(version_id)
    return {**answer, "metadata": metadata}


def _narrowed_documents(answer: dict[str, Any]) -> dict[str, Any]:
    rows = [dict(row) for row in answer.get("documents") or []]
    versions = _versions(row.get("id") for row in rows)
    closed = closed_versions(versions.values())
    for row in rows:
        if versions.get(str(row.get("id"))) in closed:
            row["fetch_id"] = None
            row["not_read_here"] = CLOSED
    return {**answer, "documents": rows}


def _narrowed_search(answer: dict[str, Any]) -> dict[str, Any]:
    rows = [dict(row) for row in answer.get("results") or []]
    versions = _versions(row.get("id") for row in rows)
    closed = closed_versions(versions.values())
    for row in rows:
        if versions.get(str(row.get("id"))) in closed:
            row["snippet"] = ""
    return {**answer, "results": rows}


def characters(result: Any) -> int:
    """How much of the question's reading limit a tool's result took."""
    text = result.get("text") if isinstance(result, Mapping) else None
    return len(text) if isinstance(text, str) else 0


def kept(result: dict[str, Any]) -> dict[str, Any]:
    """A fetched source as the question keeps it: what was read, never the text itself."""
    return {
        **{key: value for key, value in result.items() if key != "text"},
        "text_chars": characters(result),
    }
