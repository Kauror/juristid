"""The `Piiratud` label on what the read tools hand out, and the last check on ChatGPT's answers.

`Piiratud` is not an access boundary inside Juristid (docs/adr/0181), so inside the application
(«Küsi», the statistics board) a restricted record comes back labelled (audit A-27). To ChatGPT it
does not come back at all: the owner decided on 26 December 2026 that the server hides it, in
place of the label-only decision of 10 December (docs/adr/0282).

The hiding is not done here. The MCP server reads inside
`app.core.authorization.without_restricted`, so every reader's scope has left restricted records
out before anything is searched or counted. What this module does in such a read is refuse: an
answer that names a restricted record after all is not sent (`RestrictedInAnswer`). Otherwise it
only *labels*; it never filters, and nothing here decides what a caller may read.

**Effective, not inherited from the page that shows it.** A NORMAL Teema may hold a restricted
note or file, so a record is labelled by its own effective sensitivity: the Matter's, raised by
the record's own `visibility_override`, and for the records derived from a `Kaasamine` round
(docs/adr/0162) by the round's. Like `app.core.authorization`, an override that is not one of
the known unrestricted values counts as restricted: a label fails closed.

**Batched.** One statement per record family present, never per row.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from app.mcp_server import ids

RESTRICTED = "RESTRICTED"
NORMAL = "NORMAL"
LABELS = {RESTRICTED: "Piiratud", NORMAL: "Tavaline"}
#: Put in front of a restricted record's title, so the label survives the bare
#: ``{id, title, url}`` shape of `search` (server._project_search keeps nothing else).
TITLE_MARK = "[Piiratud] "
#: Said once per answer that carries labels, so the model can pass the meaning on.
MEANING = (
    "sensitivity RESTRICTED («Piiratud») marks sensitive material: Juristid users with read "
    "access may read it, so treat it with care. It is a label, not a filter: the same records "
    "are returned either way."
)
#: The same line when the read leaves restricted records out. It says what is always true, never
#: whether anything was left out of this answer.
LEFT_OUT = (
    "Records marked «Piiratud» are never in these answers, nor in their counts: they are read in "
    "Juristid itself."
)


class RestrictedInAnswer(RuntimeError):
    """A restricted record in an answer that must hold none. Never shown: the call just fails."""


def _family(prefix: str) -> tuple[Any, str, tuple[str, ...]] | None:
    """The model for an id family, the path from it to the record carrying the override, and any
    further override columns that raise it (the round a derived record answers)."""
    from app.documents.derivatives import DocumentTextFragment
    from app.documents.models import Document
    from app.intelligence.models import MatterEffectiveDate, MatterImportantDate, MatterWorkVictory
    from app.legacy_import.models import MatterSourcePage
    from app.matters.models import (
        Entry,
        Matter,
        MatterEngagement,
        MatterExternalPosition,
        MatterProceduralDevelopment,
        MatterWebsiteOverview,
    )
    from app.submissions.models import Submission

    families: dict[str, tuple[Any, str, tuple[str, ...]]] = {
        ids.MATTER: (Matter, "", ()),
        ids.HISTORICAL_PAGE: (MatterSourcePage, "", ()),
        ids.ENTRY: (Entry, "", ()),
        ids.SUBMISSION: (Submission, "", ()),
        ids.DOCUMENT: (Document, "", ()),
        ids.FRAGMENT: (DocumentTextFragment, "derivative__version__document__", ()),
        ids.DEVELOPMENT: (MatterProceduralDevelopment, "", ()),
        ids.ENGAGEMENT: (MatterEngagement, "", ()),
        ids.EXTERNAL_POSITION: (
            MatterExternalPosition,
            "",
            ("engagement__visibility_override",),
        ),
        ids.WEBSITE_OVERVIEW: (MatterWebsiteOverview, "", ()),
        ids.IMPORTANT_DATE: (MatterImportantDate, "", ()),
        ids.EFFECTIVE_DATE: (MatterEffectiveDate, "", ()),
        ids.WORK_VICTORY: (MatterWorkVictory, "", ()),
    }
    return families.get(prefix)


def _restricted(value: Any) -> bool:
    from app.core.authorization import UNRESTRICTED_OVERRIDE_VALUES

    return (value or "") not in UNRESTRICTED_OVERRIDE_VALUES


def key(source: ids.SourceId | str) -> str:
    """``prefix:pk`` with any continuation ordinal dropped: a continuation is the same record."""
    parsed = source if isinstance(source, ids.SourceId) else ids.parse_source_id(source)
    return f"{parsed.prefix}:{parsed.pk}"


def of_sources(sources: Iterable[ids.SourceId | str]) -> dict[str, str]:
    """``{key(source): RESTRICTED | NORMAL}`` for every source found, one query per family."""
    from app.core.derived_visibility import documents_restricted_by_origin
    from app.core.enums import Visibility
    from app.documents.models import Document

    by_prefix: dict[str, set[Any]] = defaultdict(set)
    for source in sources:
        parsed = source if isinstance(source, ids.SourceId) else ids.parse_source_id(source)
        by_prefix[parsed.prefix].add(parsed.pk)

    out: dict[str, str] = {}
    for prefix, pks in by_prefix.items():
        family = _family(prefix)
        if family is None:  # a file with no Teema: nothing it could be restricted by
            out.update((f"{prefix}:{pk}", NORMAL) for pk in pks)
            continue
        model, path, raisers = family
        if prefix == ids.MATTER:
            columns: tuple[str, ...] = ("visibility",)
        else:
            columns = (f"{path}matter__visibility",)
            if prefix != ids.HISTORICAL_PAGE:
                columns += (f"{path}visibility_override",)
            columns += raisers
        document_column = (
            ("pk",) if prefix == ids.DOCUMENT else (f"{path}pk",) if prefix == ids.FRAGMENT else ()
        )
        rows = list(
            model._base_manager.filter(pk__in=pks).values_list("pk", *columns, *document_column)
        )
        derived: set[Any] = set()
        if document_column:
            documents = {row[-1] for row in rows}
            derived = set(
                Document._base_manager.filter(pk__in=documents)
                .filter(pk__in=documents_restricted_by_origin())
                .values_list("pk", flat=True)
            )
        for row in rows:
            pk, values = row[0], row[1 : 1 + len(columns)]
            parent, *overrides = values
            restricted = parent == Visibility.RESTRICTED or any(
                _restricted(value) for value in overrides[:1]
            )
            # A round's override raises only when it is set (a reply to no round passes).
            restricted = restricted or any(value and _restricted(value) for value in overrides[1:])
            if document_column and row[-1] in derived:
                restricted = True
            out[f"{prefix}:{pk}"] = RESTRICTED if restricted else NORMAL
    return out


def child_families() -> tuple[Any, ...]:
    """The record families a Teema holds that carry a `visibility_override` of their own."""
    from app.documents.models import Document
    from app.intelligence.models import MatterEffectiveDate, MatterImportantDate, MatterWorkVictory
    from app.matters.models import (
        Entry,
        MatterEngagement,
        MatterExternalPosition,
        MatterProceduralDevelopment,
        MatterWebsiteOverview,
    )
    from app.submissions.models import Submission

    return (
        Entry,
        Submission,
        Document,
        MatterProceduralDevelopment,
        MatterEngagement,
        MatterExternalPosition,
        MatterWebsiteOverview,
        MatterImportantDate,
        MatterEffectiveDate,
        MatterWorkVictory,
    )


def restricted_children(model: Any) -> Any:
    """The family's rows restricted by their own override."""
    from app.core.authorization import UNRESTRICTED_OVERRIDE_VALUES

    return model._base_manager.exclude(visibility_override__in=UNRESTRICTED_OVERRIDE_VALUES)


def matters_holding_restricted(matter_ids: Iterable[Any]) -> set[Any]:
    """The Matters among ``matter_ids`` with at least one restricted record of their own.

    For a NORMAL Teema's snapshot or row: the Teema reads as ordinary, and the label says a
    part of what it holds is not. One statement per child family, never per Matter.
    """
    wanted = set(matter_ids)
    if not wanted:
        return set()
    found: set[Any] = set()
    for model in child_families():
        found |= set(
            restricted_children(model)
            .filter(matter_id__in=wanted - found)
            .values_list("matter_id", flat=True)
            .distinct()
        )
        if found == wanted:
            break
    return found


def fields(value: str) -> dict[str, str]:
    """The structured pair a rich answer row carries."""
    return {"sensitivity": value, "sensitivity_label": LABELS[value]}


def mark(title: str, value: str | None) -> str:
    """The title with the restricted mark in front, once."""
    if value != RESTRICTED or title.startswith(TITLE_MARK):
        return title
    return TITLE_MARK + title


def _walk(value: Any, found: list[dict[str, Any]]) -> None:
    if isinstance(value, dict):
        if isinstance(value.get("id"), str) and ":" in value["id"]:
            found.append(value)
        for child in value.values():
            _walk(child, found)
    elif isinstance(value, list):
        for child in value:
            _walk(child, found)


def label_answer(answer: Any) -> Any:
    """Label every record a reader's answer names, in place, and return it.

    Every dict carrying a source ``id`` (``matter:…``, ``sub:…``, ``doc:…`` …) gets
    ``sensitivity`` and ``sensitivity_label``; a record with a ``metadata`` dict (a `fetch`
    answer, whose projection keeps only id/title/text/url/metadata) gets them in its metadata.
    A restricted record's title starts with :data:`TITLE_MARK`, which is what survives the bare
    `search` shape. A Matter also says whether it ``holds_restricted_records``: a NORMAL Teema
    may hold a restricted note or file. Rows of other kinds (an archive letter, a candidate)
    carry no source id and are left as they are. Nothing is added, dropped or reordered.

    In a read that leaves restricted records out, a restricted one here raises
    `RestrictedInAnswer`, and nothing says that a Matter holds any.
    """
    from app.core.authorization import restricted_is_left_out

    left_out = restricted_is_left_out()
    if not isinstance(answer, dict):
        return answer
    rows: list[dict[str, Any]] = []
    _walk(answer, rows)
    keyed: list[tuple[dict[str, Any], str]] = []
    for row in rows:
        try:
            keyed.append((row, key(row["id"])))
        except ids.MalformedSourceId:
            continue
    if not keyed:
        return answer
    values = of_sources(k for _, k in keyed)
    if left_out and RESTRICTED in values.values():
        raise RestrictedInAnswer("a restricted record reached an answer that leaves them out")
    matters = {
        ids.parse_source_id(k).pk
        for _, k in keyed
        if k.startswith(f"{ids.MATTER}:") and values.get(k) == NORMAL
    }
    holding = set() if left_out else matters_holding_restricted(matters)
    for row, k in keyed:
        value = values.get(k)
        if value is None:
            continue
        target = row["metadata"] if isinstance(row.get("metadata"), dict) else row
        target.update(fields(value))
        if k.startswith(f"{ids.MATTER}:") and not left_out:
            target["holds_restricted_records"] = (
                value == RESTRICTED or ids.parse_source_id(k).pk in holding
            )
        if isinstance(row.get("title"), str):
            row["title"] = mark(row["title"], value)
    answer.setdefault("sensitivity_note", LEFT_OUT if left_out else MEANING)
    return answer
