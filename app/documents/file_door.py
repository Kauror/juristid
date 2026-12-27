"""What a file really is, asked of its bytes: programs, macros and ZIPs.

`app.documents.uploads` decides by extension and leading bytes. This is the next
question, asked by the same door and by `app.documents.email_intake` for the
files inside an e-mail or a signed container (docs/adr/0269):

* a **program** is refused whatever its name says;
* an Office file with **macros** is refused;
* a **ZIP** is looked into: every member must itself be a file the Chamber
  exchanges, none may be locked with a password, and the whole stays inside
  limits on size, count, compression and depth.

An answer is a :class:`Refusal` or nothing. It never raises for a file it does
not like, so one bad attachment cannot take the message it came with down.

**Standard library only, and nothing is written to disk.** The format parsers
run in the sealed parser service (docs/adr/0230); this module reads a ZIP's
directory and inflates members within the limits `extraction.limits` sets, and
searches bytes. It opens no document.
"""

from __future__ import annotations

import io
import lzma
import posixpath
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from typing import IO

from django.conf import settings
from django.db import models

from app.documents.extraction.errors import ExtractionFailed
from app.documents.extraction.limits import current_limits, guard_office_container
from app.documents.upload_body import BytesBody, UploadBody


class RefusalReason(models.TextChoices):
    """Why a file was not taken: the few words a person reads beside its name."""

    TYPE = "type", "failitüüp ei ole lubatud"
    EMPTY = "empty", "tühi fail"
    TOO_LARGE = "too_large", "liiga suur fail"
    MISMATCH = "mismatch", "sisu ei vasta faililaiendile"
    PROGRAM = "program", "programm"
    MACROS = "macros", "makrodega fail"
    ZIP_MEMBER = "zip_member", "ZIP-failis on lubamatu fail"
    ZIP_LOCKED = "zip_locked", "parooliga kaitstud ZIP-fail"
    ZIP_UNREADABLE = "zip_unreadable", "ZIP-faili ei saa kontrollida"
    NESTED_MESSAGE = "nested_message", "liiga palju kirju üksteise sees"


@dataclass(frozen=True)
class Refusal:
    reason: RefusalReason
    #: The ZIP member the answer is about, or "".
    member: str = ""


ZIP_MIME_TYPE = "application/zip"
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
OOXML_MIME_TYPES = frozenset({_DOCX, _XLSX, _PPTX})
OLE_OFFICE_MIME_TYPES = frozenset({"application/msword", "application/vnd.ms-excel"})

#: Formats a ZIP may also carry, beside everything the upload door takes. The
#: door itself does not take them one by one; inside a package somebody was sent
#: they are ordinary office files, and refusing the package would lose the rest.
ZIP_EXTRA_EXTENSIONS = frozenset(
    {
        ".bmp",
        ".ddoc",
        ".dotx",
        ".gif",
        ".ics",
        ".odp",
        ".ods",
        ".odt",
        ".p7s",
        ".ppt",
        ".rtf",
        ".tif",
        ".tiff",
        ".webp",
        ".xltx",
        ".xml",
    }
)
#: What an operating system leaves in a ZIP by itself.
_ZIP_LITTER = frozenset({".ds_store", "thumbs.db", "desktop.ini"})

_APPLE_DOUBLE = b"\x00\x05\x16\x07"

#: A ZIP in a ZIP is looked into; one more level is refused.
MAX_ZIP_DEPTH = 2

#: How much of a member is unpacked at a time (`_read_member`).
_PIECE = 64 * 1024
#: The packing methods `zipfile` can unpack a piece at a time. The others it
#: unpacks a whole block of packed data at once, however much that grows to.
_PIECEWISE_METHODS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})

_ZIP = b"PK\x03\x04"
#: The storage every legacy Office file with macros has, as its directory spells it.
_VBA_STORAGE = "_VBA_PROJECT".encode("utf-16-le")
#: The part every OOXML file with macros has, whatever folder it is in.
_VBA_PART = "vbaproject.bin"
#: How RTF, HTML, XML and MHTML begin. Registers and older systems save these as
#: `.doc` and `.xls`, and Word and Excel open them.
_TEXT_OFFICE_STARTS = (b"{\\rtf", b"<html", b"<!doctype html", b"<?xml", b"mime-version:")
#: What such a file with macros holds: the embedded project, as itself or in base64, or the
#: attribute Word 2003 XML marks it with.
_TEXT_MACRO_MARKS = (b"ActiveMime", b"QWN0aXZlTWltZ", b'macrosPresent="yes"')


def is_program(head: bytes) -> bool:
    """Windows, Linux and macOS programs and Windows shortcuts, by their first bytes."""
    if head.startswith(
        (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"L\x00\x00\x00\x01")
    ):
        return True
    # «MZ» alone could open a text; a program's header has NUL bytes right after.
    return head.startswith(b"MZ") and b"\x00" in head[:64]


def _contains(chunks: Iterator[bytes], needle: bytes) -> bool:
    tail = b""
    for chunk in chunks:
        if needle in tail + chunk:
            return True
        tail = chunk[-(len(needle) - 1) :]
    return False


def _named_as_litter(name: str, path: str) -> bool:
    """Whether a member is named as what a computer adds by itself."""
    # macOS keeps a file's own attributes in a twin named «._…».
    return name.lower() in _ZIP_LITTER or (path.startswith("__MACOSX/") and name.startswith("._"))


def _is_litter(name: str, head: bytes) -> bool:
    """Whether a member named as litter is it, by its first bytes."""
    if name.lower() in _ZIP_LITTER:
        return not is_program(head)
    return len(head) < 4 or head.startswith(_APPLE_DOUBLE)


def is_text_office(head: bytes) -> bool:
    """Whether a file named `.doc` or `.xls` is the RTF, HTML or XML such names also carry."""
    return head.lstrip(b"\xef\xbb\xbf \t\r\n").lower().startswith(_TEXT_OFFICE_STARTS)


def _legacy_office_has_macros(body: UploadBody) -> bool:
    marks = _TEXT_MACRO_MARKS if is_text_office(body.head(256)) else (_VBA_STORAGE,)
    return any(_contains(body.chunks(), mark) for mark in marks)


def _ooxml_has_macros(handle: IO[bytes]) -> bool:
    guard_office_container(handle, current_limits())
    with zipfile.ZipFile(handle) as archive:
        return any(posixpath.basename(name.lower()) == _VBA_PART for name in archive.namelist())


class UnpackingBudget:
    """How much the ZIPs of one save may unpack to, together.

    Each ZIP has its own limit (`extraction.limits`); this is the one the files of a
    save share, so what a save costs does not grow with how many ZIPs it holds. Twice
    what one request may carry: files that hardly shrink when packed, such as photos
    and PDFs, always fit.
    """

    def __init__(self, limit: int | None = None) -> None:
        self.left = 2 * settings.UPLOAD_MAX_REQUEST_BYTES if limit is None else limit

    def take(self, size: int) -> bool:
        """Whether ``size`` more bytes fit. What does not fit is not counted."""
        if size > self.left:
            return False
        self.left -= size
        return True


def look_inside(
    mime_type: str, body: UploadBody, budget: UnpackingBudget | None = None
) -> Refusal | None:
    """The refusal for a file whose type and leading bytes already agree, or ``None``.

    An Office package this cannot read is let through: whether a `.docx` is
    whole is the parser's answer, and a damaged one is still what was sent.
    """
    if is_program(body.head(64)):
        return Refusal(RefusalReason.PROGRAM)
    if mime_type in OLE_OFFICE_MIME_TYPES:
        return Refusal(RefusalReason.MACROS) if _legacy_office_has_macros(body) else None
    if mime_type in OOXML_MIME_TYPES:
        try:
            with body.open() as handle:
                return Refusal(RefusalReason.MACROS) if _ooxml_has_macros(handle) else None
        except (ExtractionFailed, zipfile.BadZipFile, OSError, ValueError):
            # Not read as a package, so its parts' names are looked for as they stand in it.
            named = (chunk.lower() for chunk in body.chunks())
            marked = _contains(named, _VBA_PART.encode())
            return Refusal(RefusalReason.MACROS) if marked else None
    if mime_type == ZIP_MIME_TYPE:
        with body.open() as handle:
            return _ZipCheck(budget).check(handle, depth=1)
    return None


class _ZipCheck:
    """One ZIP and the ZIPs in it, under one running total."""

    def __init__(self, budget: UnpackingBudget | None = None) -> None:
        self.budget = budget
        self.limits = current_limits()
        self.members = 0
        self.inflated = 0

    def check(self, handle: IO[bytes], *, depth: int) -> Refusal | None:
        unreadable = Refusal(RefusalReason.ZIP_UNREADABLE)
        if depth > MAX_ZIP_DEPTH:
            return unreadable
        try:
            infos = [i for i in guard_office_container(handle, self.limits) if not i.is_dir()]
            self.members += len(infos)
            size = sum(info.file_size for info in infos)
            self.inflated += size
            if (
                self.members > self.limits.max_archive_members
                or self.inflated > self.limits.max_uncompressed_bytes
            ):
                return unreadable
            if self.budget is not None and not self.budget.take(size):
                return unreadable
            with zipfile.ZipFile(handle) as archive:
                for info in infos:
                    refusal = self._member(archive, info, depth=depth)
                    if refusal is not None:
                        return refusal
        except (
            ExtractionFailed,
            zipfile.BadZipFile,
            zlib.error,
            lzma.LZMAError,
            NotImplementedError,
            RuntimeError,
            EOFError,
            OSError,
            ValueError,
        ):
            return unreadable
        return None

    def _member(
        self, archive: zipfile.ZipFile, info: zipfile.ZipInfo, *, depth: int
    ) -> Refusal | None:
        # Imported here: `uploads` imports this module.
        from app.documents.uploads import EXTENSION_MIME_TYPES

        name = posixpath.basename(info.filename.replace("\\", "/"))
        if info.flag_bits & 0x1:
            return Refusal(RefusalReason.ZIP_LOCKED)
        if _named_as_litter(name, info.filename):
            if info.compress_type not in _PIECEWISE_METHODS:
                return Refusal(RefusalReason.ZIP_UNREADABLE)
            with archive.open(info) as member:
                if _is_litter(name, member.read(64)):
                    return None
        refused = Refusal(RefusalReason.ZIP_MEMBER, member=name)
        extension = posixpath.splitext(name.lower())[1]
        mime_type = EXTENSION_MIME_TYPES.get(extension)
        if mime_type is None and extension not in ZIP_EXTRA_EXTENSIONS:
            return refused
        if (
            info.file_size > settings.MAX_EVIDENCE_UPLOAD_BYTES
            or info.compress_type not in _PIECEWISE_METHODS
        ):
            return Refusal(RefusalReason.ZIP_UNREADABLE)
        if info.file_size == 0:
            return None
        if mime_type is None:
            with archive.open(info) as member:
                return refused if is_program(member.read(64)) else None
        content = _read_member(archive, info)
        if mime_type == ZIP_MIME_TYPE:
            return self.check(io.BytesIO(content), depth=depth + 1)
        found = true_type(mime_type, content)
        if found is None or look_inside(found, BytesBody(content)) is not None:
            return refused
        return None


def _read_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """The member's bytes, unpacked a piece at a time.

    The size a header states is only a claim, and one ``read()`` of the whole
    member unpacks everything there is before `zipfile` cuts it to that size. In
    pieces, memory stays with what the header stated.
    """
    with archive.open(info) as member:
        return b"".join(iter(lambda: member.read(_PIECE), b""))


def true_type(mime_type: str, content: bytes) -> str | None:
    """The type to record for an attachment named as ``mime_type``; ``None`` for a mismatch.

    A name and its bytes disagree honestly now and then: a PNG saved as `.jpg`, a
    `.docx` renamed `.doc`. Where the leading bytes settle another format the door
    takes, that is what is recorded, so the file is kept and read as what it is.
    RTF, HTML or XML named `.doc` or `.xls` keeps its name's type, as Word and
    Excel take it. Anything else is a mismatch.
    """
    from app.documents.uploads import content_matches_type

    if content_matches_type(mime_type, BytesBody(content)):
        return mime_type
    if mime_type in OLE_OFFICE_MIME_TYPES and is_text_office(content[:256]):
        return mime_type
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(_ZIP):
        return _ooxml_type(io.BytesIO(content))
    return None


def type_from_bytes(body: UploadBody) -> str | None:
    """What a file is when its name says nothing; ``None`` when its bytes don't settle it.

    A PDF, a signed container, or a Word, Excel or PowerPoint file of today's
    format. The OLE header older Office files share is no answer: `.doc`, `.xls`,
    `.ppt` and `.msg` all begin with it.
    """
    from app.documents.uploads import (
        SIGNATURE_HEAD_BYTES,
        SIGNED_CONTAINER_MIME_TYPE,
        starts_like_signed_container,
    )

    head = body.head(SIGNATURE_HEAD_BYTES)
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if starts_like_signed_container(head):
        return SIGNED_CONTAINER_MIME_TYPE
    if head.startswith(_ZIP):
        with body.open() as handle:
            return _ooxml_type(handle)
    return None


def _ooxml_type(handle: IO[bytes]) -> str | None:
    try:
        guard_office_container(handle, current_limits())
        with zipfile.ZipFile(handle) as archive:
            names = set(archive.namelist())
    except (ExtractionFailed, zipfile.BadZipFile, OSError, ValueError):
        return None
    for part, mime_type in (
        ("word/document.xml", _DOCX),
        ("xl/workbook.xml", _XLSX),
        ("ppt/presentation.xml", _PPTX),
    ):
        if part in names:
            return mime_type
    return None
