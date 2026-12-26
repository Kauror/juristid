"""The words of a DOCX part, wherever the markup puts them.

python-docx's ``Paragraph.text`` joins the runs and hyperlinks that are *direct*
children of a paragraph, and ``document.paragraphs`` / ``document.tables`` list
only direct children of the body. Word puts a good deal of what a reader sees
one level further in: text added with tracked changes (``w:ins``), content
controls (``w:sdt``), simple fields (``w:fldSimple``), smart tags, text boxes,
and footnotes, which are in a part of their own. This walks the tree python-docx
has already parsed and reads all of them, in document order:

* text deleted or moved away with tracked changes (``w:del``, ``w:moveFrom``,
  deleted rows and cells) is left out; inserted and moved-in text is read;
* ``mc:AlternateContent`` holds the same thing twice, for new and old versions
  of Word. One of the two is read;
* a text box follows the paragraph it is anchored in, and a footnote or endnote
  follows the paragraph (or the table) that refers to it, each note once;
* a table inside a cell is read as part of that cell.

Nothing here builds a python-docx proxy, and every element is visited a bounded
number of times. Rows and cells are charged to the caller's `TableBudget` before
they are expanded, and text to the character budget before it is joined.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml.ns import qn
from docx.oxml.parser import parse_xml

from app.documents.extraction.base import normalise
from app.documents.extraction.limits import (
    Limits,
    TableBudget,
    guard_character_budget,
    unless_damaged,
)

_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_ALTERNATE, _CHOICE, _FALLBACK = f"{_MC}AlternateContent", f"{_MC}Choice", f"{_MC}Fallback"

P, TBL, TR, TC = qn("w:p"), qn("w:tbl"), qn("w:tr"), qn("w:tc")
_TEXT_BOX = qn("w:txbxContent")
_NOTE_REFERENCES = {
    qn("w:footnoteReference"): "footnote",
    qn("w:endnoteReference"): "endnote",
}
#: Run content whose text python-docx knows, by ``str()`` of the element.
_WORDS = frozenset(qn(tag) for tag in ("w:t", "w:tab", "w:ptab", "w:br", "w:cr", "w:noBreakHyphen"))
#: Never entered: what is no longer in the document, and formatting.
_SKIPPED = frozenset(
    qn(tag)
    for tag in (
        "w:del",
        "w:moveFrom",
        "w:pPr",
        "w:rPr",
        "w:sdtPr",
        "w:sdtEndPr",
        "w:tblPr",
        "w:tblGrid",
        "w:trPr",
        "w:tcPr",
        "w:sectPr",
    )
)


def _children(element: Any) -> Iterator[Any]:
    """The children to read: of `mc:AlternateContent`, one alternative's only."""
    if element.tag != _ALTERNATE:
        return iter(element)
    choices = element.findall(_CHOICE)
    for choice in choices:
        if next(choice.iter(qn("w:t")), None) is not None:
            return iter(choice)
    fallback = element.find(_FALLBACK)
    if fallback is not None:
        return iter(fallback)
    return iter(choices[0]) if choices else iter(())


def _walk(element: Any, stop: frozenset[str]) -> Iterator[Any]:
    """Descendants in document order, without recursion; ``stop`` tags are not entered."""
    stack = [_children(element)]
    while stack:
        child = next(stack[-1], None)
        if child is None:
            stack.pop()
            continue
        if not isinstance(child.tag, str) or child.tag in _SKIPPED:
            continue
        yield child
        if child.tag not in stop:
            stack.append(_children(child))


_BLOCKS = frozenset({P, TBL})


def blocks(container: Any) -> Iterator[Any]:
    """The paragraphs and tables of a body, cell, note or text box, in order."""
    return (child for child in _walk(container, _BLOCKS) if child.tag in _BLOCKS)


def _is_on(element: Any) -> bool:
    return element is not None and element.get(qn("w:val"), "true") not in ("0", "false", "off")


class NoteTexts:
    """The document's footnotes and endnotes, each handed out once.

    A notes part that is damaged gives no notes, and is named in ``unread``: the
    body is read without it.
    """

    def __init__(self, document: Any, unread: list[str]) -> None:
        self._notes: dict[tuple[str, str], Any] = {}
        for kind, relationship in (("footnote", RT.FOOTNOTES), ("endnote", RT.ENDNOTES)):
            for related in document.part.rels.values():
                if related.reltype != relationship or related.is_external:
                    continue
                try:
                    self._add(kind, related.target_part)
                except MemoryError:
                    raise
                except Exception:
                    unread.append(f"{kind}s")

    def _add(self, kind: str, part: Any) -> None:
        # A part not declared XML was not charged to the XML budget
        # (`office.guard_office_xml_parts`), so it is not parsed.
        if not str(part.content_type).lower().split(";")[0].strip().endswith("xml"):
            return
        root = getattr(part, "element", None)
        if root is None:
            root = parse_xml(part.blob)
        for note in root.iterchildren(qn(f"w:{kind}")):
            if note.get(qn("w:type"), "normal") == "normal":
                self._notes.setdefault((kind, note.get(qn("w:id"), "")), note)

    def take(self, kind: str, number: str) -> Any:
        return self._notes.pop((kind, number), None)


class DocxText:
    """Reads blocks of one document within one set of budgets.

    Damage in a note, a text box or a table inside another part leaves that part
    out and names it in ``unread``; the rest of the document is still read.
    """

    def __init__(
        self, notes: NoteTexts | None, budget: TableBudget, limits: Limits, unread: list[str]
    ) -> None:
        self._notes = notes
        self._budget = budget
        self._limits = limits
        self._unread = unread

    def part(self, name: str, read: Callable[..., str], *args: Any) -> str:
        return unless_damaged(self._unread, name, read, *args)

    def paragraph(self, element: Any, total: int) -> str:
        """A paragraph, then its text boxes, then the notes it refers to."""
        return self._with_notes(lambda notes: self._paragraph(element, total, notes), total)

    def table(self, element: Any, total: int, where: str) -> str:
        """A table, then the notes its cells refer to."""
        return self._with_notes(lambda notes: self._table(element, total, where, notes), total)

    def container(self, element: Any, total: int, where: str) -> str:
        """Every block of a header, footer, cell, note or text box."""
        return self._with_notes(lambda notes: self._container(element, total, where, notes), total)

    def _with_notes(self, read: Any, total: int) -> str:
        pending: list[Any] = []
        lines = [read(pending)]
        used = len(lines[0])
        # A note cannot refer to a note in Word; one that does is still read once.
        for note in pending:
            text = self.part("note", self._container, note, total + used, "DOCX-i tabel", pending)
            if text:
                used += len(text) + 1
                guard_character_budget(total + used, self._limits)
                lines.append(text)
        return "\n".join(line for line in lines if line)

    def _paragraph(self, element: Any, total: int, notes: list[Any]) -> str:
        words: list[str] = []
        boxes: list[Any] = []
        for child in _walk(element, _WORDS | {_TEXT_BOX}):
            if child.tag in _WORDS:
                words.append(str(child))
            elif child.tag == _TEXT_BOX:
                boxes.append(child)
            elif child.tag in _NOTE_REFERENCES and self._notes is not None:
                note = self._notes.take(_NOTE_REFERENCES[child.tag], child.get(qn("w:id"), ""))
                if note is not None:
                    notes.append(note)
        lines = [normalise("".join(words))]
        used = len(lines[0])
        for box in boxes:
            inside = self.part(
                "text box", self._container, box, total + used, "DOCX-i tabel", notes
            )
            if inside:
                lines.append(inside)
                used += len(inside) + 1
                guard_character_budget(total + used, self._limits)
        return "\n".join(line for line in lines if line)

    def _container(self, element: Any, total: int, where: str, notes: list[Any]) -> str:
        lines: list[str] = []
        used = 0
        for block in blocks(element):
            if block.tag == P:
                line = self._paragraph(block, total + used, notes)
            else:
                line = self.part("table", self._table, block, total + used, where, notes)
            lines.append(line)
            used += len(line) + 1
            if line:
                guard_character_budget(total + used - 1, self._limits)
        return normalise("\n".join(lines))

    def _table(self, table: Any, total: int, where: str, notes: list[Any]) -> str:
        """One table's text: each row's non-empty cells joined with " | ".

        The cells of a row are what python-docx's ``_Row.cells`` gives — one per
        layout-grid column, a horizontally spanned cell repeated across its span,
        a vertically merged continuation standing for the cell it continues — but
        worked out from the XML here, a row at a time, and charged to the table
        budget *before* the row is expanded. ``_Row.cells`` builds the whole
        expansion first and resolves each vertical merge by walking up the table
        again, so a row of cells each declaring a span of a million columns, or a
        column merged down ten thousand rows, cost all of that before any limit
        applied. A merged cell's text is read once.
        """
        # Keyed by the element itself, which keeps its proxy alive: an id() of an
        # lxml proxy is reused once the proxy is freed.
        texts: dict[Any, str] = {}
        rows: list[str] = []
        characters = 0
        above: dict[int, Any] | None = None
        table_rows = (row for row in _walk(table, frozenset({TR})) if row.tag == TR)
        for row_number, tr in enumerate(table_rows, start=1):
            offset = max(0, tr.grid_before)
            roots: dict[int, Any] = {}
            expanded: list[Any] = []
            width = 0
            for tc in (cell for cell in _walk(tr, frozenset({TC})) if cell.tag == TC):
                span = _span(tc)
                root = tc
                if tc.vMerge == "continue" and above is not None:
                    # With no cell starting at this column in the row above there
                    # is nothing to continue: an ordinary cell, not a failed file.
                    root = above.get(offset, tc)
                roots.setdefault(offset, root)
                root_span = _span(root)
                width += root_span
                expanded.append((root, root_span))
                offset += span
            above = roots
            # The row's width in grid cells, charged before a single cell is listed.
            self._budget.visit(row_number, width, where)
            if _marked(tr, "w:trPr", "w:del"):
                continue

            cells: list[str] = []
            line_length = 0
            for root, root_span in expanded:
                text = texts.get(root)
                if text is None:
                    text = (
                        ""
                        if _marked(root, "w:tcPr", "w:cellDel")
                        else self._container(root, total + characters + line_length, where, notes)
                    )
                    texts[root] = text
                if not text:
                    continue
                for _ in range(root_span):
                    line_length += len(text) + (3 if cells else 0)
                    guard_character_budget(total + characters + line_length, self._limits)
                    cells.append(text)
            if cells:
                line = " | ".join(cells)
                characters += len(line) + (1 if rows else 0)
                rows.append(line)
        return "\n".join(rows)


def _marked(element: Any, properties: str, mark: str) -> bool:
    found = element.find(qn(properties))
    return found is not None and found.find(qn(mark)) is not None


def _span(tc: Any) -> int:
    """A cell's width in grid columns; a declared span below one is one, as Word reads it.

    python-docx would list such a cell zero times and leave the next cell at
    the same column; Word draws it one column wide, and so does this, rather
    than failing the whole document over one malformed attribute.
    """
    return max(1, int(tc.grid_span))


class HeaderFooterTexts:
    """Which headers and footers each section shows, as Word decides it.

    A section without its own header (or footer) of a kind shows the one of the
    section before it — python-docx's ``preceding::w:sectPr[1]`` — and so on
    back; with none anywhere, none. python-docx walks that chain by recursion,
    once per section, and on reaching the first section with none *adds* a
    header part to the document. This walks it iteratively over one
    document-order list of every ``w:sectPr``, remembers each answer, adds
    nothing, and reads each definition's text once.

    A section has up to three of each: for its first page (shown when the
    section asks for one, ``w:titlePg``), for even pages (shown when the
    document asks for them, ``w:evenAndOddHeaders``) and for the rest. The ones
    a reader sees are all read; two that say the same are said once.
    """

    def __init__(self, document: Any, reader: DocxText) -> None:
        from docx.enum.section import WD_HEADER_FOOTER

        self._document = document
        self._reader = reader
        self._order = list(document.element.iter(qn("w:sectPr")))
        self._position = {element: index for index, element in enumerate(self._order)}
        self._owner: dict[tuple[Any, bool, Any], Any] = {}
        self._texts: dict[tuple[str, bool], str] = {}
        try:
            even = document.settings.element.find(qn("w:evenAndOddHeaders"))
        except Exception:
            # Damaged settings: only the ordinary headers, as without the setting.
            even = None
        self._even = _is_on(even)
        self._kinds = WD_HEADER_FOOTER

    def _preceding(self, sectPr: Any) -> Any:
        index = self._position.get(sectPr)
        if index is None:  # pragma: no cover - every sectPr is in the list
            return sectPr.preceding_sectPr
        ancestors = set(sectPr.iterancestors())
        for earlier in range(index - 1, -1, -1):
            candidate = self._order[earlier]
            if candidate not in ancestors:
                return candidate
        return None

    def _reference(self, sectPr: Any, header: bool, kind: Any) -> Any:
        return sectPr.get_headerReference(kind) if header else sectPr.get_footerReference(kind)

    def _owner_of(self, sectPr: Any, header: bool, kind: Any) -> Any:
        chain: list[Any] = []
        current = sectPr
        owner = None
        while current is not None:
            known = (current, header, kind)
            if known in self._owner:
                owner = self._owner[known]
                break
            chain.append(current)
            if self._reference(current, header, kind) is not None:
                owner = current
                break
            current = self._preceding(current)
        for element in chain:
            self._owner[(element, header, kind)] = owner
        return owner

    def text(self, sectPr: Any, *, header: bool, total: int) -> str:
        kinds = []
        if _is_on(sectPr.find(qn("w:titlePg"))):
            kinds.append(self._kinds.FIRST_PAGE)
        kinds.append(self._kinds.PRIMARY)
        if self._even:
            kinds.append(self._kinds.EVEN_PAGE)
        found: list[str] = []
        for kind in kinds:
            owner = self._owner_of(sectPr, header, kind)
            if owner is None:
                # python-docx would add an empty definition here; its text is "".
                continue
            where = (self._reference(owner, header, kind), header, total)
            if kind == self._kinds.PRIMARY:
                text = self._definition(*where)
            else:
                # The ordinary one is the document's own; the others are extra.
                text = self._reader.part("header or footer", self._definition, *where)
            if text and text not in found:
                found.append(text)
        return "\n".join(found)

    def _definition(self, reference: Any, header: bool, total: int) -> str:
        relationship = reference.rId
        key = (relationship, header)
        if key not in self._texts:
            part = self._document.part
            definition = (
                part.header_part(relationship) if header else part.footer_part(relationship)
            )
            self._texts[key] = self._reader.container(definition.element, total, "DOCX-i tabel")
        return self._texts[key]
