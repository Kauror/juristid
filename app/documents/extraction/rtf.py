"""Rich Text Format, for a file that says `.doc` and is RTF: its shown text, nothing else.

Older mail programs and registers sent RTF under a `.doc` name, and Word opens
it without remark. RTF is plain bytes: groups in braces, control words after a
backslash, and text between them in the code page of the current font. This
reads it in one pass. Font and style tables, pictures, embedded objects, field
instructions and every group a reader may skip (``\\*``) are left out, and so is
text deleted with tracked changes; the text of a text box is kept.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from app.documents.extraction.errors import ExtractionFailed
from app.documents.extraction.limits import Limits, guard_character_budget

RTF_MAGIC = b"{\\rtf"

_TOKEN = re.compile(
    rb"\\(?P<word>[A-Za-z]{1,32})(?P<number>-?\d{1,10})? ?"
    rb"|\\'(?P<hex>[0-9A-Fa-f]{2})"
    rb"|\\(?P<symbol>.)"
    rb"|(?P<brace>[{}])"
    rb"|(?P<text>[^\\{}\r\n]+)"
    rb"|[\r\n]+|\\",
    re.DOTALL,
)
_HIDDEN = frozenset(
    b"fonttbl colortbl stylesheet info pict objdata objclass objname fldinst filetbl "
    b"listtable listoverridetable revtbl rsidtbl themedata colorschememapping datastore "
    b"latentstyles xmlnstbl generator template bkmkstart bkmkend nonshppict".split()
)
_CHARACTERS = {
    b"par": "\n", b"line": "\n", b"sect": "\n", b"page": "\n", b"row": "\n", b"cell": "\n",
    b"nestcell": "\n", b"nestrow": "\n", b"tab": "\t", b"emdash": "—", b"endash": "–",
    b"lquote": "‘", b"rquote": "’", b"ldblquote": "“", b"rdblquote": "”", b"bullet": "•",
    b"emspace": " ", b"enspace": " ",
}  # fmt: skip
_SYMBOLS = {b"~": " ", b"_": "-", b"\\": "\\", b"{": "{", b"}": "}", b"\n": "\n", b"\r": "\n"}
#: `\fcharsetN` to the code page it names.
_CHARSETS = {
    0: "cp1252", 77: "mac_roman", 128: "cp932", 129: "cp949", 134: "cp936", 136: "cp950",
    161: "cp1253", 162: "cp1254", 177: "cp1255", 178: "cp1256", 186: "cp1257", 204: "cp1251",
    238: "cp1250",
}  # fmt: skip


@dataclass(frozen=True)
class _State:
    hidden: bool = False
    deleted: bool = False
    font: int = -1
    fallback: int = 1  # characters after `\uN` for readers that do not know it


def rtf_text(content: bytes, limits: Limits) -> str:
    out: list[str] = []
    produced = 0
    pending = bytearray()
    fonts: dict[int, str] = {}
    default = "cp1252"
    state = _State()
    stack: list[_State] = []
    in_fonts = 0  # the depth at which the font table began
    skip = 0
    position = 0

    def put(text: str) -> None:
        nonlocal produced
        produced += len(text)
        guard_character_budget(produced, limits)
        out.append(text)

    def flush() -> None:
        if pending:
            try:
                put(pending.decode(fonts.get(state.font, default)))
            except UnicodeDecodeError as error:
                raise ExtractionFailed(
                    "undecodable_text", "Wordi dokumendi teksti ei õnnestunud dekodeerida."
                ) from error
            pending.clear()

    while (token := _TOKEN.match(content, position)) is not None:
        position = token.end()
        shown = not (state.hidden or state.deleted)
        if (text := token["text"]) is not None:
            dropped = min(skip, len(text))
            skip -= dropped
            if shown:
                pending += text[dropped:]
            continue
        if (code := token["hex"]) is not None:
            if skip:
                skip -= 1
            elif shown:
                pending.append(int(code, 16))
            continue
        if (word := token["word"]) is None and token["brace"] is None and token["symbol"] is None:
            continue  # a line end in the file is not one in the text
        flush()
        skip = 0
        if (brace := token["brace"]) is not None:
            if brace == b"{":
                stack.append(state)
            elif stack:
                state = stack.pop()
                if len(stack) < in_fonts:
                    in_fonts = 0
            continue
        if word is None:
            symbol = token["symbol"]
            if symbol == b"*":
                state = replace(state, hidden=True)
            elif shown and symbol in _SYMBOLS:
                put(_SYMBOLS[symbol])
            continue
        number = int(token["number"]) if token["number"] is not None else None
        if word == b"bin":
            position += max(0, number or 0)
        elif word == b"fonttbl":
            in_fonts = len(stack)
            state = replace(state, hidden=True)
        elif word in _HIDDEN:
            state = replace(state, hidden=True)
        elif word == b"shptxt":
            state = replace(state, hidden=False)
        elif word == b"f" and number is not None:
            state = replace(state, font=number)
        elif word == b"fcharset" and in_fonts:
            if number in _CHARSETS:
                fonts[state.font] = _CHARSETS[number]
        elif word == b"ansicpg" and number:
            try:
                b"".decode(f"cp{number}")
                default = f"cp{number}"
            except LookupError:
                pass
        elif word == b"uc" and number is not None:
            state = replace(state, fallback=max(0, number))
        elif word == b"deleted":
            state = replace(state, deleted=number != 0)
        elif word == b"plain":
            state = replace(state, deleted=False)
        elif word == b"u" and number is not None:
            skip = state.fallback
            if shown:
                put(chr(number & 0xFFFF))
        elif shown and word in _CHARACTERS:
            put(_CHARACTERS[word])
    flush()
    # Characters beyond the first plane are written as two halves.
    return "".join(out).encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
