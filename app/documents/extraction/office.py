"""DOCX, XLSX and PPTX: read as data, never opened as programs.

All three are ZIP containers full of XML, and all three are read here with
libraries that parse that XML directly. Nothing invokes Word, Excel,
PowerPoint or LibreOffice; nothing evaluates a formula; nothing resolves an
embedded object or a linked image. A document that wants to run something on
open gets exactly the same treatment as one that does not, which is the only
version of this that is defensible (Stage-2B brief 15).

Locators differ per format because the formats genuinely know different things:

* PPTX knows its slide numbers, so a match reports `slaid 12`.
* XLSX knows its sheet names and cell references, so a match reports the sheet
  and the range.
* DOCX knows **neither**. Word paginates at render time against a specific
  printer and font set; the file does not contain page boundaries. So a DOCX
  match reports a section, a paragraph range or a table, and never a page. An
  invented `lk 4` sends a lawyer to the wrong place in a 90-page draft, and one
  such experience costs more trust than the locator ever earns
  (Stage-2B brief 16).
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from typing import IO, Any

from app.documents.enums import LocatorKind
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
    TableBudget,
    current_limits,
    guard_character_budget,
    guard_office_container,
    unless_damaged,
)

#: How many paragraphs share one DOCX fragment. Small enough that a locator is
#: specific, large enough that a 400-paragraph draft is not 400 index rows.
DOCX_PARAGRAPHS_PER_FRAGMENT = 40


class DocxParser:
    name = "docx"
    # 2: tracked insertions, content controls, text boxes, notes, nested tables
    # and first-page and even-page headers are read.
    version = "2"
    mime_types = frozenset(
        {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
    )

    def parse(self, source: SourceFile) -> ParseResult:
        """Read a DOCX within budgets charged before python-docx builds anything big.

        python-docx parses every XML part it loads into a tree at open, and
        then builds one Python object per paragraph, row and cell it is asked
        about — so a package whose central directory was within the
        decompression limits could still ask for gigabytes of tree, and a
        table whose cells declare enormous spans for millions of cell objects
        (csf_eb1ed7815b093aba8872620b, docs/adr/0182). Now, in order:

        1. the package's directory is preflighted and its members bounded
           (`guard_office_container`, as before);
        2. every part python-docx would parse as XML is charged, by its
           uncompressed size, against a per-part and a whole-package budget
           *before* python-docx opens the package (:func:`guard_office_xml_parts`);
        3. body paragraphs are counted on the parsed tree before one paragraph
           object exists, and read in a stream;
        4. table rows and the grid cells each row expands to (spans and
           vertical merges included) are charged to the walk budget before the
           row's cells are listed, and a merged cell's text is read once;
        5. headers and footers are resolved without python-docx's recursive
           inheritance walk, which could exhaust the stack and also *wrote* a
           new header part into the document it was reading.

        Which words are read — tracked insertions, content controls, text
        boxes, footnotes and every header a reader sees — is decided in
        `docx_text`.

        Every refusal is an `ExtractionFailed` with its own code; nothing is
        truncated.
        """
        import docx

        limits = current_limits()
        handle = io.BytesIO(source.content)
        guard_office_xml_parts(handle, guard_office_container(handle, limits), limits)

        try:
            document = docx.Document(handle)
        except Exception as error:
            raise ExtractionFailed(
                "unreadable_docx", "DOCX-i ei õnnestunud avada; fail võib olla rikutud."
            ) from error

        # Imported here like python-docx itself: only a DOCX needs either.
        from app.documents.extraction.docx_text import (
            TBL,
            DocxText,
            HeaderFooterTexts,
            NoteTexts,
            P,
            blocks,
        )

        fragments: list[Fragment] = []
        total = 0
        ordinal = 0

        body_element = document.element.body
        paragraph_count = sum(1 for block in blocks(body_element) if block.tag == P)
        if paragraph_count > limits.max_docx_paragraphs:
            raise ExtractionFailed(
                "docx_paragraph_limit",
                f"DOCX-is on {paragraph_count} lõiku, lubatud on {limits.max_docx_paragraphs}. "
                "Originaal on alles.",
            )

        budget = TableBudget(limits)
        unread: list[str] = []
        reader = DocxText(NoteTexts(document, unread), budget, limits, unread)
        first_index = 1
        buffer: list[str] = []
        buffered = 0
        paragraphs = (block for block in blocks(body_element) if block.tag == P)
        for index, element in enumerate(paragraphs, start=1):
            text = reader.paragraph(element, total + buffered)
            if text:
                buffer.append(text)
                buffered += len(text)
                # The joined block is at least this long: refused before it is built.
                guard_character_budget(total + buffered, limits)
            if len(buffer) >= DOCX_PARAGRAPHS_PER_FRAGMENT or index == paragraph_count:
                if buffer:
                    body = "\n".join(buffer)
                    total += len(body)
                    guard_character_budget(total, limits)
                    ordinal += 1
                    fragments.append(
                        Fragment(
                            text=body,
                            locator_kind=LocatorKind.SECTION,
                            locator={"paragraph_from": first_index, "paragraph_to": index},
                            locator_label=f"lõigud {first_index}–{index}",
                        )
                    )
                    buffer = []
                    buffered = 0
                first_index = index + 1

        tables = [block for block in blocks(body_element) if block.tag == TBL]
        for number, table in enumerate(tables, start=1):
            label = f"DOCX-i tabel {number}"
            if table.getparent() is body_element:
                body = reader.table(table, total, label)
            else:
                body = reader.part("table", reader.table, table, total, label)
            if not body:
                continue
            total += len(body)
            guard_character_budget(total, limits)
            fragments.append(
                Fragment(
                    text=body,
                    locator_kind=LocatorKind.SECTION,
                    locator={"table": number},
                    locator_label=f"tabel {number}",
                )
            )

        # Headers and footers carry the file reference and the ministry's own
        # registration number more often than they carry anything else, and
        # those are exactly what somebody searches for.
        sections = document.element.sectPr_lst
        shown = HeaderFooterTexts(document, reader)
        for number, sectPr in enumerate(sections, start=1):
            for label, header in (("päis", True), ("jalus", False)):
                body = shown.text(sectPr, header=header, total=total)
                if not body:
                    continue
                total += len(body)
                guard_character_budget(total, limits)
                fragments.append(
                    Fragment(
                        text=body,
                        locator_kind=LocatorKind.SECTION,
                        locator={"section": number, "part": label},
                        locator_label=f"{label} (osa {number})",
                    )
                )

        if not fragments:
            raise ExtractionFailed("no_text", "DOCX-ist ei leitud teksti.")

        return ParseResult(
            derivatives=(
                DerivativePayload(
                    fragments=tuple(fragments),
                    metadata={
                        "paragraph_count": paragraph_count,
                        "table_count": len(tables),
                        "section_count": len(sections),
                        # Said explicitly so nobody later reads the absence of a
                        # page locator as a parser that forgot.
                        "pagination": "not-available-in-format",
                        **({"unread_parts": unread} if unread else {}),
                    },
                ),
            )
        )


#: Members every Office library parses as XML by their name alone: the package
#: index and every relationship part (python-docx, python-pptx and openpyxl all
#: read ``*.rels`` without consulting a content type), plus anything named XML.
_XML_NAME_SUFFIXES = (".xml", ".rels", ".vml")
_CONTENT_TYPES_MEMBER = "[Content_Types].xml"


def _is_xml_content_type(content_type: str) -> bool:
    lowered = content_type.lower().split(";")[0].strip()
    return lowered.endswith("xml")


def guard_office_xml_parts(handle: IO[bytes], members: list[Any], limits: Limits) -> None:
    """Charge every member an Office library may parse as XML, before any is parsed.

    python-docx, python-pptx and openpyxl build an XML tree (or, for openpyxl's
    shared strings and styles, a whole in-memory structure) from every such
    part they load, and a tree is several times its XML in memory
    (csf_eb1ed7815b093aba8872620b, docs/adr/0182). Each one is charged by its
    uncompressed size against ``max_office_xml_part_bytes``, and all of them
    together against ``max_office_xml_bytes``.

    **Which members.** Everything named ``*.xml``, ``*.rels`` or ``*.vml`` —
    relationship parts are parsed by name, whatever ``[Content_Types].xml``
    says, and ``/_rels/.rels`` has no extension for a content-type lookup to
    find. Every other member is charged too unless the package *declares* it a
    non-XML type (an image, a font, an embedded binary): a part renamed
    ``.png`` but declared XML is charged, and a member nobody declared is
    charged rather than guessed at.

    **Which sizes.** The central directory's uncompressed sizes, which the
    preflight has already bounded and which `zipfile` enforces while inflating
    (a member that inflates past its declared size fails its CRC rather than
    growing), so the budget bounds what a parser can be handed rather than
    trusting a claim. The one member read here, the content-type index, is
    read through a bounded read as well.
    """
    import zipfile

    from docx.opc.packuri import PackURI
    from docx.opc.pkgreader import _ContentTypeMap

    sizes = {info.filename: info.file_size for info in members if not info.is_dir()}
    content_types = None
    declared = sizes.get(_CONTENT_TYPES_MEMBER)
    if declared is not None:
        _charge_xml_part(declared, limits)
        try:
            with zipfile.ZipFile(handle) as archive, archive.open(_CONTENT_TYPES_MEMBER) as part:
                index = part.read(limits.max_office_xml_part_bytes + 1)
            _charge_xml_part(len(index), limits)
            content_types = _ContentTypeMap.from_xml(index)
        except ExtractionFailed:
            raise
        except Exception:
            # An index the libraries cannot read either: every member is
            # charged, and the library reports the broken package itself.
            content_types = None
        finally:
            handle.seek(0)

    total = 0
    for name, size in sizes.items():
        if not name.lower().endswith(_XML_NAME_SUFFIXES) and content_types is not None:
            try:
                content_type = str(content_types[PackURI(f"/{name}")])
            except (KeyError, ValueError):
                content_type = ""
            if content_type and not _is_xml_content_type(content_type):
                continue
        _charge_xml_part(size, limits)
        total += size
        if total > limits.max_office_xml_bytes:
            raise ExtractionFailed(
                "xml_total_limit",
                f"Office-paketi XML-osad on kokku üle {limits.max_office_xml_bytes} baiti. "
                "Originaal on alles.",
            )


def _charge_xml_part(size: int, limits: Limits) -> None:
    if size > limits.max_office_xml_part_bytes:
        raise ExtractionFailed(
            "xml_part_limit",
            f"Office-paketi XML-osa on {size} baiti, lubatud on "
            f"{limits.max_office_xml_part_bytes}. Originaal on alles.",
        )


class XlsxParser:
    name = "xlsx"
    # 2: a sheet is read to its end, whatever its size record says.
    version = "2"
    mime_types = frozenset({"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"})

    def parse(self, source: SourceFile) -> ParseResult:
        import openpyxl

        limits = current_limits()
        handle = io.BytesIO(source.content)
        # Worksheets, shared strings, styles and relationships: every XML part
        # is budgeted before openpyxl loads any (docs/adr/0182).
        guard_office_xml_parts(handle, guard_office_container(handle, limits), limits)

        try:
            # data_only=True asks for the values Excel last cached, which is a
            # read of stored data. It is emphatically not evaluation: openpyxl
            # has no formula engine, and a cell whose cached value is absent
            # simply has none (Stage-2B brief 17).
            workbook = openpyxl.load_workbook(handle, data_only=True, read_only=True)
        except Exception as error:
            raise ExtractionFailed(
                "unreadable_xlsx", "XLSX-i ei õnnestunud avada; fail võib olla rikutud."
            ) from error

        by_record = False
        try:
            try:
                fragments = self._read_sheets(workbook, limits, past_record=True)
            except Exception:
                # What lies past a sheet's size record is extra: a stray cell a
                # million rows down, or damage there, must not cost the text the
                # record does cover. Whatever is wrong with that is raised here.
                by_record = True
                fragments = self._read_sheets(workbook, limits, past_record=False)
        finally:
            workbook.close()

        if not fragments:
            raise ExtractionFailed("no_text", "Töövihikust ei leitud sisu.")

        return ParseResult(
            derivatives=(
                DerivativePayload(
                    fragments=tuple(fragments),
                    metadata={
                        "sheet_count": len(workbook.sheetnames),
                        "sheets": list(workbook.sheetnames),
                        "formula_values": "cached-only",
                        **({"read_to": "recorded-size"} if by_record else {}),
                    },
                ),
            )
        )

    def _read_sheets(self, workbook: Any, limits: Limits, *, past_record: bool) -> list[Fragment]:
        fragments: list[Fragment] = []
        total = 0
        # One walk budget for the whole workbook: a thousand sheets of ten
        # thousand blank cells cost the same as one sheet of ten million.
        budget = TableBudget(limits)
        past = _PastRecord()
        for sheet in workbook.worksheets:
            total = self._read_sheet(
                sheet, fragments, total, limits, budget, past if past_record else None
            )
        return fragments

    def _read_sheet(
        self,
        sheet: object,
        fragments: list[Fragment],
        total: int,
        limits: Limits,
        budget: TableBudget,
        past: _PastRecord | None,
    ) -> int:
        """One sheet, grouped into bounded row blocks.

        A worksheet whose used range is a million mostly-empty rows — somebody
        once pressed Ctrl+Down — would be a million fragments if blank rows
        produced any, so they do not: blank cells contribute nothing, and a
        block that produced no text produces no fragment.

        They are not free, though. openpyxl walks the *declared* used range and
        pads every row to its width, so the walk is charged to ``budget``
        whether a cell holds anything or not, and a declared range the budget
        could never afford is refused before the first row is read
        (csf_a74bfe6e, docs/adr/0176).

        openpyxl stops at the recorded size, so a record that is too small hides
        the rest of the sheet. With ``past`` every stored row is read, and what
        lies past the record is charged to that smaller budget as well.
        """
        where = f'Tööleht "{sheet.title}"'  # type: ignore[attr-defined]
        # After a read-only load these are the worksheet's own dimension
        # record: a claim rather than a count, and absent on some generators'
        # files — which is why every row is charged again as it is read.
        budget.declared(sheet.max_row, sheet.max_column, where)  # type: ignore[attr-defined]
        recorded: tuple[int | None, int | None] = (sheet.max_row, sheet.max_column)  # type: ignore[attr-defined]
        rows, columns = recorded
        if past is not None:
            sheet.reset_dimensions()  # type: ignore[attr-defined]
        try:
            return self._read_rows(sheet, fragments, total, limits, budget, past, rows, columns)
        finally:
            sheet._max_row, sheet._max_column = recorded  # type: ignore[attr-defined]

    def _read_rows(
        self,
        sheet: object,
        fragments: list[Fragment],
        total: int,
        limits: Limits,
        budget: TableBudget,
        past: _PastRecord | None,
        rows: int | None,
        columns: int | None,
    ) -> int:
        where = f'Tööleht "{sheet.title}"'  # type: ignore[attr-defined]

        rows_per_block = 50
        block: list[str] = []
        first_row = 1
        produced = 0
        row_number = 0

        for row_number, row in enumerate(sheet.iter_rows(values_only=True), start=1):  # type: ignore[attr-defined]
            if past is None or rows is None or row_number <= rows:
                # Up to the record a row costs its recorded width at least.
                budget.visit(row_number, max(len(row), columns or 0), where)
            if past is not None and rows is not None:
                past.visit(row_number > rows, len(row) - (columns or 0))
            line = " | ".join(
                budget.cell(text, where)
                for text in (_cell_text(value) for value in row if value is not None)
                if text
            )
            if line:
                block.append(f"{row_number}: {line}")
            if row_number - first_row + 1 >= rows_per_block:
                total, produced = self._flush(
                    sheet, block, first_row, row_number, fragments, total, limits, produced
                )
                block = []
                first_row = row_number + 1
            if produced >= limits.max_xlsx_fragments_per_sheet:
                raise ExtractionFailed(
                    "sheet_fragment_limit",
                    f'Tööleht "{sheet.title}" ületab lubatud osade arvu.',  # type: ignore[attr-defined]
                )

        if block:
            total, produced = self._flush(
                sheet, block, first_row, row_number, fragments, total, limits, produced
            )
        return total

    def _flush(
        self,
        sheet: object,
        block: list[str],
        first_row: int,
        last_row: int,
        fragments: list[Fragment],
        total: int,
        limits: Limits,
        produced: int,
    ) -> tuple[int, int]:
        if not block:
            return total, produced
        body = "\n".join(block)
        total += len(body)
        guard_character_budget(total, limits)
        name = sheet.title  # type: ignore[attr-defined]
        fragments.append(
            Fragment(
                text=body,
                locator_kind=LocatorKind.SHEET,
                locator={"sheet": name, "row_from": first_row, "row_to": last_row},
                locator_label=f'leht "{name}", read {first_row}–{last_row}',
            )
        )
        return total, produced + 1


class _PastRecord:
    """What a workbook may cost past its sheets' recorded sizes: a few seconds' work.

    Only ends the attempt to read there; the text the records cover is then read
    without it, so nothing is refused by this.
    """

    LIMIT = 10_000_000

    def __init__(self) -> None:
        self.cells = 0

    def visit(self, below: bool, wider_by: int) -> None:
        self.cells += max(wider_by, 0) + int(below)
        if self.cells > self.LIMIT:
            raise _PastRecordTooLarge


class _PastRecordTooLarge(Exception):
    pass


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "jah" if value else "ei"
    return normalise(str(value))


class PptxParser:
    name = "pptx"
    # 2: tables and grouped shapes are read.
    version = "2"
    mime_types = frozenset(
        {"application/vnd.openxmlformats-officedocument.presentationml.presentation"}
    )

    def parse(self, source: SourceFile) -> ParseResult:
        import pptx

        limits = current_limits()
        handle = io.BytesIO(source.content)
        # Slides, layouts, masters, notes and relationships: every XML part is
        # budgeted before python-pptx parses any (docs/adr/0182).
        guard_office_xml_parts(handle, guard_office_container(handle, limits), limits)

        try:
            presentation = pptx.Presentation(handle)
        except Exception as error:
            raise ExtractionFailed(
                "unreadable_pptx", "PPTX-i ei õnnestunud avada; fail võib olla rikutud."
            ) from error

        fragments: list[Fragment] = []
        total = 0
        notes_found = 0
        budget = TableBudget(limits)
        unread: list[str] = []

        for number, slide in enumerate(presentation.slides, start=1):
            texts = _shape_texts(slide.shapes, budget, f"slaid {number}", unread)
            visible = normalise("\n".join(texts))
            if visible:
                total += len(visible)
                guard_character_budget(total, limits)
                fragments.append(
                    Fragment(
                        text=visible,
                        locator_kind=LocatorKind.SLIDE,
                        locator={"slide": number},
                        locator_label=f"slaid {number}",
                    )
                )

            # Speaker notes are indexed, and labelled. They are frequently where
            # the actual position is written down — and they are also what the
            # presenter never intended the audience to read, so a result that
            # quotes them has to say where it got them.
            notes = _slide_notes(slide)
            if notes:
                notes_found += 1
                total += len(notes)
                guard_character_budget(total, limits)
                fragments.append(
                    Fragment(
                        text=notes,
                        locator_kind=LocatorKind.SLIDE,
                        locator={"slide": number, "part": "notes"},
                        locator_label=f"slaid {number}, esineja märkmed",
                    )
                )

        if not fragments:
            raise ExtractionFailed("no_text", "Esitlusest ei leitud teksti.")

        return ParseResult(
            derivatives=(
                DerivativePayload(
                    fragments=tuple(fragments),
                    metadata={
                        "slide_count": len(presentation.slides._sldIdLst),
                        "slides_with_notes": notes_found,
                        **({"unread_parts": unread} if unread else {}),
                    },
                ),
            )
        )


def _shape_texts(shapes: Any, budget: TableBudget, where: str, unread: list[str]) -> Iterator[str]:
    """The text of every shape in order: text boxes, tables, and what groups hold.

    A damaged table is left out and named in ``unread``; the slide is still read.
    """
    stack = [iter(shapes)]
    while stack:
        shape = next(stack[-1], None)
        if shape is None:
            stack.pop()
        elif getattr(shape, "has_text_frame", False):
            yield shape.text_frame.text
        elif getattr(shape, "has_table", False):
            yield unless_damaged(unread, "table", _slide_table, shape, budget, where)
        elif hasattr(shape, "shapes"):  # a group
            stack.append(iter(shape.shapes))


def _slide_table(shape: Any, budget: TableBudget, where: str) -> str:
    lines: list[str] = []
    for row_number, row in enumerate(shape.table.rows, start=1):
        cells = list(row.cells)
        budget.visit(row_number, len(cells), where)
        texts = (normalise(cell.text_frame.text) for cell in cells)
        lines.append(" | ".join(text for text in texts if text))
    return "\n".join(lines)


def _slide_notes(slide: object) -> str:
    if not getattr(slide, "has_notes_slide", False):
        return ""
    try:
        return normalise(slide.notes_slide.notes_text_frame.text)  # type: ignore[attr-defined]
    except Exception:
        return ""


registry.register(DocxParser())
registry.register(XlsxParser())
registry.register(PptxParser())
