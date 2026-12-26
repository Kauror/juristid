"""Read stored files of chosen kinds again with the newer reader, and change nothing else.

`rebuild_document_derivatives --kind docx --kind pptx`

A reader that learns to find more text (text boxes, notes, tables) helps only the files
read after it. This reads the ones read before it, one file per transaction:

* **What is chosen**: files still on their Teema whose live text was made by an earlier
  version of the same reader (`DocumentDerivative.generator_version`). A file read again
  leaves the choice, so a stopped run continues where it was when it is started again.
* **The old text stays unless the new one is at least as long.** A file the reader fails on,
  finds no text in or finds less text in is rolled back whole: its text, state and note are
  what they were, and no failure is recorded. The same holds for a file an unexpected error
  ended, and for the one a killed run was on. Such files stay among the chosen, so the
  command takes the chosen in random order: they cannot use up every short run.
* **Search follows inside the same transaction** (`refresh_document_version`), so no full
  rebuild of the index is needed afterwards.
* **No AI helper reads an opinion again because of it.** `proposal_listing.changed` sends
  an opinion with no proposal in the ledger once more when its text is no longer the one it
  read; here the listing keeps up with the text instead (`proposal_listing.same_reading`,
  handed over by `app.ai_helpers.apps`, because this app does not import that one). Without
  it nothing is read.

**An Outlook message** (`msg`) is read again for its recipients, so its text may become
shorter in the header lines. What must not become less there is the body, and every stored
sender and recipient must still be found, by address, or by name where no address was
stored. Files found inside are counted, not added to the Teema (`new_files=False`), and the
files its page names as left out stay the ones it names now.

A signed container is not offered (`KINDS`): what it holds is its files.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.db.models import Exists, OuterRef, Q, QuerySet

from app.documents.enums import DerivativeKind, DerivativeStatus, ExtractionState, LocatorKind
from app.documents.models import DocumentDerivative, DocumentTextFragment, DocumentVersion

#: The readers whose files may be chosen, by `Parser.name`.
KINDS = ("docx", "pptx", "msg")

#: Wraps the reading of one version and yields what it moved so as to keep up with the text.
KeepUp = Callable[[DocumentVersion], AbstractContextManager[list[Any]]]
_keep_up: list[KeepUp] = []


def keep_up_with(wrapper: KeepUp) -> None:
    """Called once, as the app that keeps the listings starts."""
    _keep_up[:] = [wrapper]


LONGER = "longer"
SAME = "same length"
#: The new text is shorter: the old one stays, and somebody may look at these.
SHORTER = "shorter, old text kept"
#: A message whose header lines got shorter with nobody missing from them.
TIDIED = "header lines shorter, nobody missing"
#: A stored sender or recipient of a message is not in the new record: the old text stays.
MISSING = "a recipient would go missing, old text kept"
#: The reader failed or found no text: the old text stays.
KEPT = "nothing read, old text kept"
#: Somebody else holds the row, or it is no longer among the chosen.
SKIPPED = "skipped"


@dataclass(frozen=True)
class Reread:
    outcome: str
    #: Listings of opinions that now stand for the new text (`keep_up_with`).
    listings: int = 0
    #: The reader itself was unavailable: not this file's verdict, and the run stops.
    reader_unavailable: bool = False
    #: Found inside a message and not on its Teema: counted, never added.
    files: int = 0
    pictures: int = 0


def _versions_now() -> dict[str, str]:
    from app.documents.extraction.base import registry

    return {parser.name: parser.version for parser in registry.parsers()}


def _live_text() -> QuerySet[DocumentDerivative]:
    return DocumentDerivative.objects.filter(
        kind=DerivativeKind.EXTRACTED_TEXT, status=DerivativeStatus.ACTIVE
    )


def read_by(kinds: Iterable[str], versions: QuerySet[DocumentVersion]) -> QuerySet[DocumentVersion]:
    """Of ``versions``, those on a Teema whose live text one of ``kinds`` made."""
    text = _live_text().filter(version=OuterRef("pk"), generator__in=list(kinds))
    return versions.filter(
        Exists(text),
        document__removed_at__isnull=True,
        extraction_state__in=(ExtractionState.DONE, ExtractionState.FAILED),
    )


def outdated(
    kinds: Iterable[str], versions: QuerySet[DocumentVersion]
) -> QuerySet[DocumentVersion]:
    """Of `read_by`, those whose text an earlier version of its reader made."""
    now = _versions_now()
    current = Q()
    for kind in kinds:
        current |= Q(generator=kind, generator_version=now[kind])
    text = _live_text().filter(current, version=OuterRef("pk"))
    return read_by(kinds, versions).exclude(Exists(text))


def without_a_body(versions: QuerySet[DocumentVersion]) -> int:
    """Messages still to be read again whose text names no body, so none can be compared."""
    body = DocumentTextFragment.objects.filter(
        derivative__in=_live_text(),
        derivative__version=OuterRef("pk"),
        locator_kind=LocatorKind.BODY,
    )
    return outdated(["msg"], versions).exclude(Exists(body)).count()


def _characters(version: DocumentVersion) -> int:
    held = _live_text().filter(version=version).first()
    return held.character_count if held is not None else 0


_ADDRESS = re.compile(r"[^\s<>;,\"'()\[\]]+@[^\s<>;,\"'()\[\]]+")


@dataclass(frozen=True)
class _Message:
    body: int
    addresses: frozenset[str]
    names: tuple[str, ...]
    everything: str


def _plain(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


def _message(version: DocumentVersion) -> _Message:
    """What must not become less when a message is read again."""
    record = (
        DocumentDerivative.objects.filter(
            version=version, kind=DerivativeKind.EMAIL_METADATA, status=DerivativeStatus.ACTIVE
        )
        .values_list("metadata", flat=True)
        .first()
    ) or {}
    entries = [str(record.get(key) or "") for key in ("from_name", "from_email")]
    entries += [str(entry) for key in ("to", "cc", "bcc") for entry in record.get(key) or []]
    body = DocumentTextFragment.objects.filter(
        derivative__in=_live_text().filter(version=version), locator_kind=LocatorKind.BODY
    )
    return _Message(
        body=sum(body.values_list("character_count", flat=True)),
        addresses=frozenset(
            address.casefold().strip(".")
            for entry in entries
            for address in _ADDRESS.findall(entry)
        ),
        names=tuple(
            _plain(part)
            for entry in entries
            for part in entry.split(";")
            if "@" not in part and _plain(part)
        ),
        everything=_plain(" ".join(entries)),
    )


def _verdict(before: _Message, after: _Message) -> str | None:
    if after.body < before.body:
        return SHORTER
    if before.addresses - after.addresses or any(n not in after.everything for n in before.names):
        return MISSING
    return None


def reread(pk: Any, kinds: Iterable[str]) -> Reread:
    """One file, read again and published, or left exactly as it was."""
    from app.documents.extraction.orchestrator import (
        CLAIM_LOST,
        PARSER_UNAVAILABLE,
        claim_version,
        discard_inactive_derivatives,
        extract_document_version,
    )

    (same_reading,) = _keep_up
    with transaction.atomic():
        claimed = claim_version(pk, force=True)
        if claimed is None:
            return Reread(SKIPPED)
        # The claim itself moved the state, so the state is not asked about here.
        before = _live_text().filter(version=claimed, generator__in=list(kinds)).first()
        if before is None or claimed.document.removed_at is not None:
            transaction.set_rollback(True)
            return Reread(SKIPPED)
        message = _message(claimed) if before.generator == "msg" else None
        with same_reading(claimed) as listings:
            report = extract_document_version(claimed, new_files=False)
            done = report.state == ExtractionState.DONE and _characters(claimed) > 0
        if not done:
            transaction.set_rollback(True)
            return Reread(
                SKIPPED if report.state == CLAIM_LOST else KEPT,
                reader_unavailable=report.state == PARSER_UNAVAILABLE,
            )
        after = _characters(claimed)
        if message is not None:
            refused = _verdict(message, _message(claimed))
        else:
            refused = SHORTER if after < before.character_count else None
        if refused is not None:
            transaction.set_rollback(True)
            return Reread(refused)
        discard_inactive_derivatives(claimed)
    held = before.character_count
    return Reread(
        LONGER if after > held else SAME if after == held else TIDIED,
        listings=len(listings),
        files=report.files_not_added,
        pictures=report.pictures_not_added,
    )
