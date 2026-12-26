"""An archive letter's text as paragraphs, for reading on the letter's page.

Postipoiss's own copy of a letter's text (`PostipoissLetter.body`) was read
when the package was built and kept as one run of words: every line break was
dropped, so the addressee, «Teie … nr …» and the salutation
run into each other and a two-page opinion reads as one paragraph (KO
20.12.2026).

The same bytes were very often read again since, as a Teema document, by the
document parser — which keeps the file's own paragraphs (a Word file) or its
lines page by page (a PDF). A reading is a reading of the bytes and not of the
Teema, so where a document version holds the very same SHA-256 its text is the
letter's text, with its structure; nothing about that Teema is shown or implied.
Where there is no such reading, the archive's own extracted text is used, and
then Postipoiss's run of words as one paragraph.

Nothing here writes anything and no file is opened.
"""

from __future__ import annotations

from typing import Any

from app.legacy_import.opinion_text import MAX_BODY_CHARACTERS

#: Characters that end a sentence-like line. A PDF line ending in one of these
#: closes its paragraph; one that does not is a line the page merely wrapped.
_PARAGRAPH_END = '.!?:;»"”)'

#: How the signed-container parser labels its list of the files inside
#: (`app.documents.extraction.asic`): a table of contents, never the letter.
CONTAINER_LISTING_LABEL = "Ümbriku sisu"

#: A PDF line this much shorter than the page's longest line is the last line
#: of its paragraph (or a heading, an address line, a signature).
_SHORT_LINE = 0.6


def letter_paragraphs(*, binary: Any, letters: Any, text: Any) -> list[str]:
    """The letter's paragraphs, from the best reading there is of these bytes."""
    paragraphs = _document_reading(binary.sha256)
    if paragraphs:
        return paragraphs
    if text is not None and text.has_body:
        return _bounded(_pages_as_paragraphs(str(text.body).split("\n\n")))
    for letter in letters:
        body = " ".join(str(letter.body).split())
        if body:
            return [body[:MAX_BODY_CHARACTERS]]
    return []


def _document_reading(sha256: str) -> list[str]:
    """Paragraphs from a document version's text of the same bytes, if one exists.

    One query: every active text fragment of these bytes, the extracted text
    before OCR and the oldest version first; the first derivative is used.
    """
    from django.db.models import Case, IntegerField, Value, When

    from app.documents.derivatives import DocumentTextFragment
    from app.documents.enums import DerivativeKind, DerivativeStatus

    rows = (
        DocumentTextFragment.objects.filter(
            derivative__version__sha256=sha256,
            derivative__status=DerivativeStatus.ACTIVE,
            derivative__kind__in=[DerivativeKind.EXTRACTED_TEXT, DerivativeKind.OCR_TEXT],
        )
        .exclude(locator_label=CONTAINER_LISTING_LABEL)
        .annotate(
            preference=Case(
                When(derivative__kind=DerivativeKind.EXTRACTED_TEXT, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        )
        .order_by("preference", "derivative__version__created_at", "derivative_id", "ordinal")
        .values_list("derivative_id", "text", "locator_kind")
    )
    chosen: Any = None
    fragments: list[tuple[str, str]] = []
    for derivative_id, fragment_text, locator in rows.iterator():
        if chosen is None:
            chosen = derivative_id
        if derivative_id != chosen:
            break
        fragments.append((fragment_text, locator))
    return fragments_as_paragraphs(fragments)


def fragments_as_paragraphs(fragments: list[tuple[str, str]]) -> list[str]:
    """One parse's text fragments, ``(text, locator_kind)``, as paragraphs.

    A PDF's fragments are pages, whose wrapped lines are rejoined; anything else
    (a Word file's paragraphs) keeps every non-empty line as its own paragraph.
    Shared with `letter_reading`, so a letter read today and one read as a Teema
    document come out the same.
    """
    from app.documents.enums import LocatorKind

    if not any(fragment_text.strip() for fragment_text, _ in fragments):
        return []
    if all(locator == LocatorKind.PAGE for _, locator in fragments):
        return _bounded(_pages_as_paragraphs(fragment_text for fragment_text, _ in fragments))
    return _bounded(
        line.strip()
        for fragment_text, _ in fragments
        for line in fragment_text.splitlines()
        if line.strip()
    )


def _pages_as_paragraphs(pages: Any) -> list[str]:
    """Rejoin a PDF's wrapped lines into the paragraphs they were set from."""
    paragraphs: list[str] = []
    for page in pages:
        lines = [line.strip() for line in str(page).splitlines()]
        width = max((len(line) for line in lines), default=0)
        current: list[str] = []
        for line in lines:
            if not line:
                _flush(current, paragraphs)
                continue
            current.append(line)
            if line[-1] in _PARAGRAPH_END or len(line) < width * _SHORT_LINE:
                _flush(current, paragraphs)
        _flush(current, paragraphs)
    return paragraphs


def _flush(current: list[str], paragraphs: list[str]) -> None:
    if not current:
        return
    # A trailing hyphen is left as it is: in Estonian «teadus- ja arendus» a
    # line may well end on one that is not a word broken in two.
    paragraphs.append(" ".join(current))
    current.clear()


def _bounded(paragraphs: Any) -> list[str]:
    kept: list[str] = []
    total = 0
    for paragraph in paragraphs:
        if total + len(paragraph) > MAX_BODY_CHARACTERS:
            break
        kept.append(paragraph)
        total += len(paragraph)
    return kept
