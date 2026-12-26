"""PDF: one fragment per page, and OCR only for the pages that need it.

Pages are kept separate all the way through. Flattening a 200-page draft into
one string before deciding locators would make every match say "somewhere in
this file", and `lk 17` is most of what makes a document search useful to
somebody who has to quote it.

The mixed case is the normal case. A ministry sends a typed covering letter with
a photographed annex stapled behind it, in one PDF. Deciding per file — "this
one is scanned" — gets that wrong in both directions, so the decision is made per
page against the text actually present on it.
"""

from __future__ import annotations

import ctypes
import functools
import io
import itertools
import logging
import re
import unicodedata
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

from django.conf import settings

from app.documents.enums import DerivativeKind, LocatorKind, TextSource
from app.documents.extraction.base import (
    DerivativePayload,
    Fragment,
    ParseResult,
    SourceFile,
    normalise,
    registry,
)
from app.documents.extraction.errors import ExtractionFailed
from app.documents.extraction.limits import (
    Limits,
    bounded_render_scale,
    current_limits,
    guard_character_budget,
)
from app.documents.extraction.ocr import (
    OcrUnavailable,
    ocr_engine_version,
    ocr_is_available,
    recognise_pil_image,
)
from app.documents.extraction.thumbnails import pdf_first_page_thumbnail

if TYPE_CHECKING:
    import pypdfium2

logger = logging.getLogger(__name__)


class PdfParser:
    name = "pdf"
    # 2: native text read by PDFium first, pypdf as the fallback (W4-03).
    # 3: a page the OCR engine fails on no longer refuses the file.
    version = "3"
    mime_types = frozenset({"application/pdf"})

    def parse(self, source: SourceFile) -> ParseResult:
        import pypdf

        limits = current_limits()
        try:
            reader = pypdf.PdfReader(io.BytesIO(source.content))
        except Exception as error:
            raise ExtractionFailed(
                "unreadable_pdf", "PDF-i ei õnnestunud avada; fail võib olla rikutud."
            ) from error

        if reader.is_encrypted:
            # An empty user password is how "restricted printing" PDFs are
            # produced and is not a lock anybody intended. Anything else is a
            # document somebody chose to protect: it is recorded as needing
            # attention, and no password is guessed at (Stage-2B brief 13).
            if not _try_empty_password(reader):
                raise ExtractionFailed(
                    "encrypted_pdf",
                    "PDF on parooliga kaitstud. Sisu ei eraldata; originaal on alles.",
                )

        try:
            page_count = len(reader.pages)
        except Exception as error:
            raise ExtractionFailed("unreadable_pdf", "PDF-i lehekülgi ei õnnestunud lugeda.") from (
                error
            )

        if page_count == 0:
            raise ExtractionFailed("empty_pdf", "PDF ei sisalda ühtegi lehekülge.")
        if page_count > limits.max_pdf_pages:
            raise ExtractionFailed(
                "page_limit",
                f"PDF-is on {page_count} lehekülge, lubatud on {limits.max_pdf_pages}.",
            )

        native = _native_text_per_page(
            source.content,
            reader,
            page_count,
            short_page_characters=settings.EXTRACTION_OCR_MIN_NATIVE_CHARACTERS,
        )
        thin = [
            number
            for number, text in enumerate(native, start=1)
            if len(text) < settings.EXTRACTION_OCR_MIN_NATIVE_CHARACTERS
        ]

        ocr_text: dict[int, str] = {}
        ocr_version = ""
        ocr_note = ""
        reduced_note = ""
        failed: dict[int, ExtractionFailed] = {}
        if thin and ocr_is_available():
            try:
                ocr_version = ocr_engine_version()
                ocr_text, reduced = _ocr_pages(source.content, thin, limits, failed)
                reduced_note = _reduced_resolution_note(reduced)
                # In the refusal's own words, once each.
                ocr_note = " ".join(dict.fromkeys(error.detail for error in failed.values()))
            except OcrUnavailable as error:  # pragma: no cover - probed above
                ocr_note = f"OCR ei olnud kättesaadav: {error}"
        elif thin:
            ocr_note = "OCR ei ole selles keskkonnas sisse lülitatud."

        fragments: list[Fragment] = []
        total = 0
        ocr_pages = 0
        for number in range(1, page_count + 1):
            text = normalise(native[number - 1])
            origin = TextSource.NATIVE
            recognised = normalise(ocr_text.get(number, ""))
            if number in thin and recognised:
                # OCR wins only where the native layer was too thin to be the
                # document's real text. Where both exist, the author's own
                # characters are exact and a recognition engine's are not.
                text = recognised
                origin = TextSource.OCR
                ocr_pages += 1
            if not text:
                continue
            total += len(text)
            guard_character_budget(total, limits)
            fragments.append(
                Fragment(
                    text=text,
                    locator_kind=LocatorKind.PAGE,
                    locator={"page": number},
                    locator_label=f"lk {number}",
                    text_source=origin,
                )
            )

        notes = [
            note for note in (ocr_note, _coverage_note(fragments, page_count), reduced_note) if note
        ]
        # A PDF that yields nothing at all is reported, not quietly stored as an
        # empty success. "Extraction complete, no text" and "extraction never
        # looked" are indistinguishable to everybody downstream.
        if not fragments:
            if failed:
                raise next(iter(failed.values()))
            raise ExtractionFailed(
                "no_text_layer",
                "PDF-ist ei leitud teksti ja OCR ei andnud tulemust. "
                + (ocr_note or "Tegemist võib olla pildifailiga."),
            )

        kind = (
            DerivativeKind.OCR_TEXT
            if ocr_pages == len(fragments)
            else DerivativeKind.EXTRACTED_TEXT
        )
        payloads = [
            DerivativePayload(
                kind=kind,
                fragments=tuple(fragments),
                metadata={
                    "page_count": page_count,
                    "pages_with_text": len(fragments),
                    "pages_from_ocr": ocr_pages,
                    **({"pages_ocr_failed": list(failed)} if failed else {}),
                    "ocr_engine": ocr_version,
                    "ocr_languages": settings.EXTRACTION_OCR_LANGUAGES if ocr_pages else "",
                },
            )
        ]
        # The picture matters most exactly where the text is least trustworthy:
        # on a scanned annex, the extracted text is a recognition guess and the
        # first page is what a lawyer checks it against.
        thumbnail = pdf_first_page_thumbnail(source.content, limits)
        if thumbnail is not None:
            payloads.append(thumbnail)

        return ParseResult(derivatives=tuple(payloads), note=" ".join(notes))


def _try_empty_password(reader: object) -> bool:
    try:
        return bool(reader.decrypt(""))  # type: ignore[attr-defined]
    except Exception:
        return False


def _native_text_per_page(
    content: bytes, reader: object, page_count: int, *, short_page_characters: int
) -> list[str]:
    """Each page's own text layer, with a page that raises treated as empty.

    The text must be the text pypdf gives: search, quotes and the OCR decision
    were all built on it. PDFium reads first because it is compiled and several
    times faster (code QA W4-03), and its text is kept only where nothing says
    it may differ from pypdf's in anything but whitespace. Every other page is
    read by pypdf. The checks look at PDFium's own output and at the page's
    objects and fonts; none of them needs pypdf's text (`_pdfium_doubts`,
    `_page_fonts_doubtful`).

    One malformed page must not cost the other 199. Both libraries raise a wide
    range of exceptions on damaged content streams, and a page that cannot be
    read natively by either is exactly the page OCR exists for.
    """
    texts, doubtful, hyphen_marks = _pdfium_text_per_page(content, page_count)
    font_maps: dict[int, frozenset[int]] = {}
    for index in range(page_count):
        first = texts[index]
        if (
            index not in doubtful
            and not _pdfium_text_is_doubtful(first, short_page_characters)
            and not _page_fonts_doubtful(
                reader, index, hyphen_mark=index in hyphen_marks, font_maps=font_maps
            )
        ):
            continue
        try:
            second = reader.pages[index].extract_text() or ""  # type: ignore[attr-defined]
        except Exception:
            second = ""
        if not first.strip() and not second:
            logger.warning("PDF page %d could not be read natively", index + 1)
        texts[index] = second if second.strip() and not _letter_spaced(second) else first
    return texts


def _pdfium_text_is_doubtful(text: str, short_page_characters: int) -> bool:
    """Checks on PDFium's text alone.

    * no text: pypdf may still find some;
    * short: near the OCR threshold the two readers' whitespace could put the
      page on different sides of it;
    * a combining mark: whether pypdf composed the accent depends on the file;
    * letter-spaced (`_letter_spaced`);
    * a split superscript or footnote number (`SPLIT_NUMBER`).
    """
    if len(text.strip()) < 2 * short_page_characters:
        return True
    if any(unicodedata.combining(character) for character in text):
        return True
    return _letter_spaced(text) or bool(SPLIT_NUMBER.search(" ".join(text.split())))


#: A digit followed by a space and then closing punctuation, or digits split by
#: spaces inside brackets: what a superscript or footnote number looks like
#: after PDFium has put it on its own line: `(4 1 )` where pypdf gives `(41)`.
SPLIT_NUMBER = re.compile(r"\d [).,;:“”]|\(\d+(?: \d+)+ ?\)")

#: Share of one-character words above which a page reads as letter-spaced.
LETTER_SPACED_SHARE = 0.5

#: Characters PDFium drops or rewrites where pypdf keeps them: the private-use
#: space of symbol fonts. (PDFium also drops NUL, which `storable_text` drops
#: from pypdf's text too.)
_DROPPED_BY_PDFIUM = frozenset({0xF020})

#: PDFium's own rewriting of a character, e.g. GREEK ANO TELEIA to MIDDLE DOT.
_REWRITTEN_BY_PDFIUM = frozenset({0x00B7})

#: PDFium splits a ligature glyph (ﬁ, ﬂ, ﬀ) into letters with one origin.
_LIGATURE_FIRST = ord("f")
_LIGATURE_SECOND = frozenset({ord("f"), ord("i"), ord("l")})

#: PDFium's marker for a hyphen at a line end (`_clean_pdfium_text`).
_HYPHEN_MARKS = ("\ufffe", "\x02")


def _letter_spaced(text: str) -> bool:
    """True when most "words" are single characters: `S i n u   n i m i`.

    PDFium splits the glyphs of some generated exports (survey reports, mostly)
    into separate words where pypdf keeps the words whole, and a search for
    `nimi` cannot find `n i m i`. Ordinary prose stays far below half.
    """
    words = text.split()
    if len(words) < 20:
        return False
    return sum(1 for word in words if len(word) == 1) / len(words) > LETTER_SPACED_SHARE


def _pdfium_text_per_page(content: bytes, page_count: int) -> tuple[list[str], set[int], set[int]]:
    """PDFium's text per page, the pages it may have read differently, and the
    pages with a line-end hyphen mark.

    The text is an empty string wherever PDFium could not read the page. The
    page count is pypdf's, which already passed the page limit; PDFium is never
    asked for a page beyond it.
    """
    texts = [""] * page_count
    doubtful: set[int] = set()
    hyphen_marks: set[int] = set()
    try:
        document = _open_pdfium_document(content)
    except Exception:
        logger.warning("PDF could not be opened by PDFium; reading text with pypdf")
        return texts, set(range(page_count)), hyphen_marks
    try:
        for index in range(page_count):
            try:
                page = document[index]
                try:
                    textpage = page.get_textpage()
                    try:
                        text = textpage.get_text_range()
                        if _pdfium_doubts(page, textpage):
                            doubtful.add(index)
                    finally:
                        textpage.close()
                finally:
                    page.close()
            except Exception:
                logger.warning("PDF page %d could not be read by PDFium", index + 1)
                doubtful.add(index)
                continue
            if any(mark in text for mark in _HYPHEN_MARKS):
                hyphen_marks.add(index)
            texts[index] = _clean_pdfium_text(text)
    finally:
        document.close()
    return texts, doubtful, hyphen_marks


def _pdfium_doubts(page: pypdfium2.PdfPage, textpage: pypdfium2.PdfTextPage) -> bool:
    """True when PDFium's characters may differ from pypdf's beyond whitespace.

    pypdf writes text in the order the page's content stream draws it; PDFium
    rebuilds a reading order from positions. Where PDFium's characters do not
    follow the drawing order of their text objects (a margin line number drawn
    after its line, a table, a label over a line), or come from an object nested
    in a form, the two texts differ, so the page is read by pypdf. So it is
    where PDFium dropped a character pypdf keeps, rewrote one, split a ligature
    glyph into letters, or left out a text object drawn twice in one place
    (`_duplicate_dropped`).
    """
    import pypdfium2.raw as pdfium_c

    text_object, page_object, unicode_of = _pdfium_calls()
    page_handle = ctypes.cast(page.raw, ctypes.c_void_p).value
    text_handle = ctypes.cast(textpage.raw, ctypes.c_void_p).value
    order = {
        page_object(page_handle, number): number
        for number in range(pdfium_c.FPDFPage_CountObjects(page.raw))
    }
    count = textpage.count_chars()
    objects = list(map(text_object, itertools.repeat(text_handle, count), range(count)))
    codes = list(map(unicode_of, itertools.repeat(text_handle, count), range(count)))
    last = -1
    for handle in objects:
        if handle is None:  # a space or line end PDFium generated
            continue
        position = order.get(handle)
        if position is None or position < last:
            return True
        last = position
    if _duplicate_dropped(order, set(objects)):
        return True
    for index, code in enumerate(codes):
        if code in _DROPPED_BY_PDFIUM or code in _REWRITTEN_BY_PDFIUM:
            return True
        if (
            code == _LIGATURE_FIRST
            and index + 1 < count
            and codes[index + 1] in _LIGATURE_SECOND
            and _same_origin(textpage, index, index + 1)
        ):
            return True
    return False


def _duplicate_dropped(order: dict[int | None, int], used: set[int | None]) -> bool:
    """True when a text object with no characters sits where another one does.

    PDFium keeps one copy of text drawn twice at (nearly) the same place, the
    way some exporters draw bold; pypdf writes both copies. A text object none
    of PDFium's characters come from, with the same bounds within a point as one
    that is used, is such a copy.
    """
    import pypdfium2.raw as pdfium_c

    unused = [
        handle
        for handle in order
        if handle is not None
        and handle not in used
        and pdfium_c.FPDFPageObj_GetType(ctypes.cast(handle, pdfium_c.FPDF_PAGEOBJECT))
        == pdfium_c.FPDF_PAGEOBJ_TEXT
    ]
    if not unused:
        return False
    drawn = [box for box in map(_bounds, unused) if box[2] - box[0] > 0.5]
    if not drawn:
        return False
    kept = [_bounds(handle) for handle in used if handle is not None]
    return any(
        all(abs(a - b) <= 1.0 for a, b in zip(box, other, strict=True))
        for box in drawn
        for other in kept
    )


def _bounds(handle: int) -> tuple[float, float, float, float]:
    import pypdfium2.raw as pdfium_c

    left, bottom, right, top = (ctypes.c_float() for _ in range(4))
    pdfium_c.FPDFPageObj_GetBounds(
        ctypes.cast(handle, pdfium_c.FPDF_PAGEOBJECT),
        ctypes.byref(left),
        ctypes.byref(bottom),
        ctypes.byref(right),
        ctypes.byref(top),
    )
    return left.value, bottom.value, right.value, top.value


_Call = Callable[..., int | None]


@functools.cache
def _pdfium_calls() -> tuple[_Call, _Call, _Call]:
    """Direct ctypes prototypes for the three per-character PDFium calls.

    The binding's own wrappers convert every returned handle into a pointer
    object; on a 3,000-character page that conversion, not PDFium, is the cost.
    """
    import pypdfium2.raw as pdfium_c

    def bind(function: Any, restype: type) -> _Call:
        prototype = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_int)
        return prototype(int(ctypes.cast(function, ctypes.c_void_p).value or 0))

    return (
        bind(pdfium_c.FPDFText_GetTextObject, ctypes.c_void_p),
        bind(pdfium_c.FPDFPage_GetObject, ctypes.c_void_p),
        bind(pdfium_c.FPDFText_GetUnicode, ctypes.c_uint),
    )


def _same_origin(textpage: pypdfium2.PdfTextPage, first: int, second: int) -> bool:
    import pypdfium2.raw as pdfium_c

    origins = []
    for index in (first, second):
        x, y = ctypes.c_double(), ctypes.c_double()
        pdfium_c.FPDFText_GetCharOrigin(textpage.raw, index, ctypes.byref(x), ctypes.byref(y))
        origins.append((x.value, y.value))
    return origins[0] == origins[1]


#: Characters a font's ToUnicode map can name where PDFium and pypdf part ways:
#: PDFium writes U+F020 (a symbol font's space) as a space and reads a code that
#: maps to U+0000 by the font's own encoding, while pypdf keeps both as named.
_TOUNICODE_DIFFERS = frozenset({0x0000, 0xF020})
_SOFT_HYPHEN = 0x00AD


def _page_fonts_doubtful(
    reader: object, index: int, *, hyphen_mark: bool, font_maps: dict[int, frozenset[int]]
) -> bool:
    """Checks on the page's fonts and bytes, read with pypdf's object model only.

    * a font whose ToUnicode map names a character in `_TOUNICODE_DIFFERS`;
    * a line-end hyphen that may be a soft hyphen: PDFium marks `-` and U+00AD
      alike, and pypdf keeps which one it was. A soft hyphen is drawn either as
      the byte 0xAD with a one-byte encoding or through a ToUnicode map naming
      00AD. Where neither is on the page, the mark was `-`.

    Parsing a font map is cheap next to parsing the content stream, and each
    font is looked at once per file (`font_maps`). Anything unexpected counts
    as doubtful.
    """
    try:
        page = reader.pages[index]  # type: ignore[attr-defined]
        named: set[int] = set()
        resources = page.get("/Resources")
        fonts = resources.get_object().get("/Font") if resources is not None else None
        for font in fonts.get_object().values() if fonts is not None else ():
            font = font.get_object()
            key = id(font)
            if key not in font_maps:
                mapping = font.get("/ToUnicode")
                font_maps[key] = (
                    _tounicode_names(mapping.get_object().get_data())
                    if mapping is not None
                    else frozenset()
                )
            named |= font_maps[key]
        if named & _TOUNICODE_DIFFERS:
            return True
        if hyphen_mark:
            if _SOFT_HYPHEN in named:
                return True
            contents = page.get_contents()
            return contents is None or b"\xad" in contents.get_data()
        return False
    except Exception:
        return True


_CMAP_BEGIN = re.compile(rb"begin(bfchar|bfrange)")
_CMAP_TOKEN = re.compile(rb"<([0-9A-Fa-f\s]*)>|\[|\]")


def _cmap_sections(data: bytes) -> Iterator[tuple[bytes, bytes]]:
    """Each ``begin… end…`` section, in one pass however many are never closed."""
    unclosed: set[bytes] = set()
    begin = _CMAP_BEGIN.search(data)
    while begin is not None:
        kind, at = begin.group(1), begin.end()
        end = -1 if kind in unclosed else data.find(b"end" + kind, at)
        if end < 0:
            unclosed.add(kind)
        else:
            yield kind, data[at:end]
            at = end
        begin = None if len(unclosed) == 2 else _CMAP_BEGIN.search(data, at)


def _tounicode_names(data: bytes) -> frozenset[int]:
    """The characters in `_TOUNICODE_DIFFERS` and U+00AD a ToUnicode map can name.

    U+0000 counts only for a code other than 0: many maps send glyph 0, the
    `.notdef` glyph nothing draws, to U+0000.
    """
    wanted = _TOUNICODE_DIFFERS | {_SOFT_HYPHEN}
    found: set[int] = set()

    def note(source: int, target: list[int]) -> None:
        for unit in target:
            if unit in wanted and (unit or source):
                found.add(unit)

    for kind, body in _cmap_sections(data):
        tokens = [
            token.group(1) if token.group(1) is not None else token.group(0)
            for token in _CMAP_TOKEN.finditer(body)
        ]
        if kind == b"bfchar":
            for source, target in zip(tokens[0::2], tokens[1::2], strict=False):
                note(int(source or b"0", 16), _utf16_units(target))
            continue
        position = 0
        while position + 2 < len(tokens):
            low, high = int(tokens[position] or b"0", 16), int(tokens[position + 1] or b"0", 16)
            if tokens[position + 2] == b"[":
                end = tokens.index(b"]", position + 3)
                for offset, token in enumerate(tokens[position + 3 : end]):
                    note(low + offset, _utf16_units(token))
                position = end + 1
                continue
            start = _utf16_units(tokens[position + 2])
            if start:
                for character in wanted:
                    offset = character - start[-1]
                    if 0 <= offset <= min(high - low, 0xFFFF):
                        note(low + offset, [*start[:-1], character])
                note(low, start[:-1])
            position += 3
    return frozenset(found)


def _utf16_units(token: bytes) -> list[int]:
    digits = b"".join(token.split())
    return [int(digits[at : at + 4], 16) for at in range(0, len(digits) - len(digits) % 4, 4)]


def _open_pdfium_document(content: bytes) -> pypdfium2.PdfDocument:
    import pypdfium2

    return pypdfium2.PdfDocument(io.BytesIO(content))


def _clean_pdfium_text(text: str) -> str:
    """PDFium's text in the shape pypdf gave it.

    PDFium ends lines with CRLF, and where a line ends in a hyphen it drops the
    line break and writes a marker in place of the hyphen (U+FFFE, U+0002 in
    some builds). pypdf kept the hyphen and the line end, so the marker becomes
    exactly that again. The marker is `-` here only on pages where the file
    cannot have drawn a soft hyphen (`_page_fonts_doubtful`).
    """
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    for marker in _HYPHEN_MARKS:
        text = text.replace(marker + "\n", "-\n").replace(marker, "-\n")
    return text


#: Pages of one file that may run into the OCR time limit before the file is refused.
MAX_TIMED_OUT_PAGES = 3


def _ocr_pages(
    content: bytes,
    pages: list[int],
    limits: Limits,
    failed: dict[int, ExtractionFailed] | None = None,
) -> tuple[dict[int, str], list[int]]:
    """Rasterise and recognise only the pages that need it.

    PDFium renders here rather than poppler: it arrives as a self-contained
    wheel, so there is no system package to install on one machine and forget on
    another (docs/adr/0014).

    A page the engine cannot read costs that page, not the text of the others;
    it is put in ``failed`` with its reason. A file on which page after page runs into
    the engine's time limit is still refused, before it uses up the whole file's
    time.

    Returns the recognised text per page and the pages that had to be rendered
    below the configured DPI to stay inside the pixel budget. The page size is
    a claim the file makes, and PDFium allocates whatever it claims before any
    later guard runs (AUD-045); an oversized page is still read, just more
    coarsely, and the result says so rather than looking like a normal OCR.
    """
    import pypdfium2

    wanted = settings.EXTRACTION_OCR_DPI / 72
    results: dict[int, str] = {}
    reduced: list[int] = []
    failed = {} if failed is None else failed
    document = pypdfium2.PdfDocument(io.BytesIO(content))
    try:
        for number in pages:
            try:
                page = document[number - 1]
                width, height = page.get_size()
                scale = bounded_render_scale(width, height, wanted, limits)
                if scale < wanted:
                    reduced.append(number)
                bitmap = page.render(scale=scale)
                image = bitmap.to_pil()
            except Exception:
                logger.warning("PDF page %d could not be rasterised for OCR", number)
                continue
            try:
                results[number] = recognise_pil_image(image)
            except ExtractionFailed as error:
                failed[number] = error
                timed_out = sum(1 for other in failed.values() if other.code == "ocr_timeout")
                if timed_out >= MAX_TIMED_OUT_PAGES:
                    raise
            finally:
                image.close()
    finally:
        document.close()
    return results, reduced


def _reduced_resolution_note(pages: list[int]) -> str:
    if not pages:
        return ""
    listed = ", ".join(str(number) for number in pages[:10])
    if len(pages) > 10:
        listed += ", …"
    return (
        f"{len(pages)} lehekülge (lk {listed}) olid OCR jaoks liiga suured ja loeti "
        "vähendatud eraldusvõimega; tekst võib olla ebatäpsem."
    )


def _coverage_note(fragments: list[Fragment], page_count: int) -> str:
    from_ocr = sum(1 for fragment in fragments if fragment.text_source == TextSource.OCR)
    if not from_ocr:
        return ""
    return f"{from_ocr} lehekülge {page_count}-st loeti OCR-iga."


registry.register(PdfParser())
