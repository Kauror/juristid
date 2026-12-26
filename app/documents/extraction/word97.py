"""Old Word documents (`.doc`, Word 97–2003): the text, read from the piece table.

82 `.doc` files on production were NOT_APPLICABLE until 9.12.2026 — mostly
OneNote attachments from before 2010. A `.doc` is an OLE compound file; its text
is in the `WordDocument` stream, in pieces the piece table (CLX, in the `0Table`
or `1Table` stream) lists in order: each piece is either 8-bit (Windows-1252) or
UTF-16LE. That is all this reads — no macros, no embedded objects, no fields'
results recomputed, nothing executed — the same «read as data, never opened as a
program» rule as DOCX (`app.documents.extraction.office`).

What it does not know, it does not invent: a `.doc` has no page boundaries in
the file (Word paginates at render time), so fragments are paragraph ranges,
exactly as for DOCX. Field instructions (the hidden text between field begin and
separator, such as `HYPERLINK "…"` or `PAGE`) are dropped and their shown result
kept. A DOCX that only carries a `.doc` name is handed to the DOCX parser, and
RTF or a web page under that name is read as what it is.
Word 6/95 files, encrypted files and anything whose piece table does not
add up are refused in words; the original is always kept.

`olefile` is already a dependency (the `.msg` reader is built on it).
"""

from __future__ import annotations

import io
import re
import struct

from app.documents.enums import LocatorKind
from app.documents.extraction.base import (
    DerivativePayload,
    Fragment,
    ParseResult,
    SourceFile,
    normalise,
    registry,
)
from app.documents.extraction.email_common import guard_body_input, html_body_to_text
from app.documents.extraction.errors import ExtractionFailed
from app.documents.extraction.limits import current_limits, guard_character_budget
from app.documents.extraction.rtf import RTF_MAGIC, rtf_text
from app.documents.extraction.text import decode_text

PARAGRAPHS_PER_FRAGMENT = 40
#: A ZIP's local file header: a DOCX saved under a `.doc` name starts with it.
ZIP_MAGIC = bytes.fromhex("504b0304")

#: Word's own paragraph, cell and row ends, page and section breaks, and line breaks.
_BREAKS = {"\r": "\n", "\x07": "\n", "\x0c": "\n", "\x0b": "\n", "\x0e": "\n"}
_FIELD_BEGIN, _FIELD_SEPARATOR, _FIELD_END = "\x13", "\x14", "\x15"


#: A web page saved or generated under a `.doc` name.
HTML_START = re.compile(
    rb"(?:\xef\xbb\xbf)?\s*(?:<!--.{0,500}?-->\s*)?<(?:!doctype\s+html|html)\b", re.I | re.S
)
_HTML_CHARSET = re.compile(rb"<meta[^>]{0,200}?charset\s*=\s*[\"']?([\w-]{1,40})", re.I)


def _decoded_html(content: bytes) -> str:
    """By the page's own declared character set, else by the rule a `.txt` is read by."""
    declared = _HTML_CHARSET.search(content[:4096])
    if declared:
        try:
            return content.decode(declared.group(1).decode("ascii"))
        except (LookupError, UnicodeDecodeError):
            pass
    return decode_text(content)[0]


def _refuse(code: str, detail: str) -> ExtractionFailed:
    return ExtractionFailed(code, detail)


class Word97Parser:
    name = "word97"
    # 2: RTF and web pages under a `.doc` name are read; a DOCX as its parser reads it now.
    version = "2"
    mime_types = frozenset({"application/msword"})

    def parse(self, source: SourceFile) -> ParseResult:
        if source.content.startswith(ZIP_MAGIC):
            # A DOCX saved under a `.doc` name — five of the 82 on production.
            # The bytes decide: it is read by the DOCX parser, with its limits.
            from app.documents.extraction.office import DocxParser

            result = DocxParser().parse(source)
            return ParseResult(
                derivatives=result.derivatives,
                attachments=result.attachments,
                note=" ".join(filter(None, ["DOCX-fail .doc nimega.", result.note])),
            )
        limits = current_limits()
        # Two more forms Word opens under a `.doc` name; the bytes decide here too.
        if source.content.startswith(RTF_MAGIC):
            written_as = "RTF"
            text = rtf_text(source.content, limits)
        elif HTML_START.match(source.content):
            written_as = "HTML"
            text = html_body_to_text(guard_body_input(_decoded_html(source.content), limits))
        else:
            written_as = "Word 97-2003"
            text = read_word97_text(source.content, max_characters=limits.max_characters)
        paragraphs = [normalise(line) for line in text.split("\n")]
        fragments: list[Fragment] = []
        total = 0
        buffer: list[str] = []
        first = 1
        for index, paragraph in enumerate(paragraphs, start=1):
            if paragraph:
                buffer.append(paragraph)
            if len(buffer) >= PARAGRAPHS_PER_FRAGMENT or (index == len(paragraphs) and buffer):
                body = "\n".join(buffer)
                total += len(body)
                guard_character_budget(total, limits)
                if len(fragments) >= limits.max_fragments:
                    raise _refuse("fragment_limit", "Dokumendis on liiga palju tekstiosi.")
                fragments.append(
                    Fragment(
                        text=body,
                        locator_kind=LocatorKind.SECTION,
                        locator={"paragraph_from": first, "paragraph_to": index},
                        locator_label=f"lõigud {first}–{index}",
                    )
                )
                buffer = []
                first = index + 1
            elif not buffer:
                first = index + 1
        if not fragments:
            raise _refuse("no_text", "Wordi dokumendis ei ole teksti.")
        return ParseResult(
            derivatives=(
                DerivativePayload(
                    fragments=tuple(fragments),
                    metadata={"format": written_as, "paragraphs": len(paragraphs)},
                ),
            )
        )


def read_word97_text(content: bytes, *, max_characters: int) -> str:
    """The main document's text, fields' instructions dropped, breaks as newlines."""
    import olefile

    if not olefile.isOleFile(io.BytesIO(content)):
        raise _refuse("invalid_container", "Fail ei ole Wordi 97–2003 dokument (OLE puudub).")
    try:
        with olefile.OleFileIO(io.BytesIO(content)) as ole:
            if not ole.exists("WordDocument"):
                raise _refuse("not_word97", "Failis ei ole Wordi dokumendi voogu.")
            word = ole.openstream("WordDocument").read()
            if len(word) < 0x01AA:
                raise _refuse("not_word97", "Wordi dokumendi päis on puudulik.")
            ident, nfib = struct.unpack_from("<HH", word, 0)
            flags = struct.unpack_from("<H", word, 0x0A)[0]
            if ident != 0xA5EC or nfib < 0xC1:
                raise _refuse("unsupported_word", "Wordi 6/95 või vanemat vormingut ei loeta.")
            if flags & 0x0100:
                raise _refuse("encrypted", "Dokument on krüpteeritud; sisu ei loeta.")
            table_name = "1Table" if flags & 0x0200 else "0Table"
            if not ole.exists(table_name):
                raise _refuse("not_word97", "Wordi tabelivoog puudub.")
            table = ole.openstream(table_name).read()
            ccp_text = struct.unpack_from("<i", word, 0x004C)[0]
            fc_clx, lcb_clx = struct.unpack_from("<II", word, 0x01A2)
    except ExtractionFailed:
        raise
    except Exception as error:
        raise _refuse("invalid_container", "Wordi dokumenti ei õnnestunud lugeda.") from error

    if ccp_text < 0 or ccp_text > max_characters:
        raise _refuse("character_limit", f"Dokumendi tekst ületab {max_characters} märgi piiri.")
    if lcb_clx == 0 or fc_clx + lcb_clx > len(table):
        raise _refuse("invalid_container", "Wordi tükitabel (CLX) on vigane.")
    clx = table[fc_clx : fc_clx + lcb_clx]
    pieces = _piece_table(clx)

    out: list[str] = []
    produced = 0
    # Strict decoding: a piece that does not decode is refused, never turned
    # into replacement characters that would index and search as if they were
    # the document's words (the same rule as `text.decode_text`).
    for cp_start, cp_end, fc, compressed in pieces:
        if cp_start >= ccp_text:
            break
        count = min(cp_end, ccp_text) - cp_start
        if count <= 0:
            continue
        start, width = (fc // 2, 1) if compressed else (fc, 2)
        raw = word[start : start + width * count]
        if len(raw) != width * count:
            raise _refuse("invalid_container", "Wordi tükitabel viitab faili lõpust kaugemale.")
        try:
            chunk = raw.decode("cp1252" if compressed else "utf-16-le")
        except UnicodeDecodeError as error:
            raise _refuse(
                "undecodable_text", "Wordi dokumendi teksti ei õnnestunud dekodeerida."
            ) from error
        produced += count
        if produced > max_characters:
            raise _refuse(
                "character_limit", f"Dokumendi tekst ületab {max_characters} märgi piiri."
            )
        out.append(chunk)
    return _clean("".join(out))


def _piece_table(clx: bytes) -> list[tuple[int, int, int, bool]]:
    position = 0
    while position < len(clx) and clx[position] == 0x01:  # Prc: property modifiers, skipped
        if position + 3 > len(clx):
            raise _refuse("invalid_container", "Wordi tükitabel (CLX) on vigane.")
        size = struct.unpack_from("<h", clx, position + 1)[0]
        if size < 0:
            raise _refuse("invalid_container", "Wordi tükitabel (CLX) on vigane.")
        position += 3 + size
    if position + 5 > len(clx) or clx[position] != 0x02:
        raise _refuse("invalid_container", "Wordi tükitabel (CLX) on vigane.")
    length = struct.unpack_from("<I", clx, position + 1)[0]
    plc = clx[position + 5 : position + 5 + length]
    if len(plc) != length or (length - 4) % 12:
        raise _refuse("invalid_container", "Wordi tükitabel (CLX) on vigane.")
    count = (length - 4) // 12
    cps = struct.unpack_from(f"<{count + 1}i", plc, 0)
    pieces = []
    for index in range(count):
        fc_raw = struct.unpack_from("<I", plc, 4 * (count + 1) + 8 * index + 2)[0]
        compressed = bool(fc_raw & 0x40000000)
        fc = fc_raw & 0x3FFFFFFF
        if cps[index + 1] < cps[index]:
            raise _refuse("invalid_container", "Wordi tükitabel (CLX) on vigane.")
        pieces.append((cps[index], cps[index + 1], fc, compressed))
    return pieces


def _clean(text: str) -> str:
    """Drop field instructions, keep field results; Word's breaks become newlines."""
    out: list[str] = []
    # Each open field: True while still in its instruction (before the separator).
    stack: list[bool] = []
    # How many of them are: text is dropped while any is.
    in_instruction = 0
    for character in text:
        if character == _FIELD_BEGIN:
            stack.append(True)
            in_instruction += 1
            continue
        if character == _FIELD_SEPARATOR:
            if stack and stack[-1]:
                stack[-1] = False
                in_instruction -= 1
            continue
        if character == _FIELD_END:
            if stack and stack.pop():
                in_instruction -= 1
            continue
        if in_instruction:
            continue
        replacement = _BREAKS.get(character)
        if replacement is not None:
            out.append(replacement)
        elif character in "\t\n" or ord(character) >= 32:
            out.append(character)
        # Other C0 controls (object anchors, footnote marks) carry no words.
    return "".join(out)


registry.register(Word97Parser())
