"""What a file really is decides whether it is taken (docs/adr/0269)."""

from __future__ import annotations

import io
import zipfile

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from app.documents import uploads
from app.documents.file_door import RefusalReason, look_inside, true_type
from app.documents.upload_body import BytesBody
from app.documents.uploads import EXTENSION_MIME_TYPES, UploadRejected, read_upload

PDF = b"%PDF-1.7 synthetic"
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600
PROGRAM = b"MZ\x90\x00\x03\x00\x00\x00" + b"\x00" * 200


def package(members: dict[str, bytes], *, method: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", method) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def word(*, macros: bool = False) -> bytes:
    members = {"[Content_Types].xml": b"<Types/>", "word/document.xml": b"<w:document/>"}
    if macros:
        members["word/vbaProject.bin"] = OLE
    return package(members)


def old_word(*, macros: bool = False) -> bytes:
    return OLE + ("_VBA_PROJECT".encode("utf-16-le") if macros else b"") + b"\x00" * 600


def locked(content: bytes) -> bytes:
    """The same ZIP with every member's «encrypted» bit set, in both headers."""
    raw = bytearray(content)
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        at = raw.find(signature)
        while at != -1:
            raw[at + offset] |= 1
            at = raw.find(signature, at + 4)
    return bytes(raw)


def reason(name: str, content: bytes) -> RefusalReason | None:
    mime_type = EXTENSION_MIME_TYPES["." + name.rsplit(".", 1)[1]]
    refusal = look_inside(mime_type, BytesBody(content))
    return refusal.reason if refusal else None


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        ("kiri.pdf", PDF, None),
        ("tekst.txt", b"MZ on lause algus, mitte programm.", None),
        ("tekst.txt", PROGRAM, RefusalReason.PROGRAM),
        ("tabel.csv", b"\x7fELF\x02\x01", RefusalReason.PROGRAM),
        ("kiri.docx", word(), None),
        ("kiri.docx", word(macros=True), RefusalReason.MACROS),
        ("vana.doc", old_word(), None),
        ("vana.doc", old_word(macros=True), RefusalReason.MACROS),
        ("register.xls", b"<html><body>\x00", None),
        ("vana.doc", b"{\\rtf1 tekst}", None),
        ("vana.doc", b"MIME-Version: 1.0\n\nQWN0aXZlTWltZQAA", RefusalReason.MACROS),
        ("vana.doc", b'<?xml version="1.0"?><w macrosPresent="yes"/>', RefusalReason.MACROS),
        # A damaged Word file is still what was sent; the reader says it is damaged.
        ("katki.docx", b"PK\x03\x04 synthetic", None),
        # A message is never refused for what is in it: its files are asked one by one.
        ("kiri.msg", old_word(macros=True), None),
        (
            "p.zip",
            package({"a/kiri.pdf": PDF, "tabel.xlsx": word(), "märkus.rtf": b"{\\rtf1"}),
            None,
        ),
        ("p.zip", package({"kiri.doc": word()}), None),
        ("p.zip", package({"__MACOSX/._x": b"x", "Thumbs.db": b"x", "a.pdf": PDF}), None),
        ("p.zip", package({"tühi.txt": b""}), None),
        ("p.zip", package({"setup.exe": PROGRAM}), RefusalReason.ZIP_MEMBER),
        ("p.zip", package({"arve.pdf": PROGRAM}), RefusalReason.ZIP_MEMBER),
        ("p.zip", package({"pilt.gif": PROGRAM}), RefusalReason.ZIP_MEMBER),
        ("p.zip", package({"kiri.docx": word(macros=True)}), RefusalReason.ZIP_MEMBER),
        ("p.zip", package({"kiri.doc": old_word(macros=True)}), RefusalReason.ZIP_MEMBER),
        ("p.zip", locked(package({"kiri.pdf": PDF})), RefusalReason.ZIP_LOCKED),
        ("p.zip", b"PK\x03\x04 ei ole zip", RefusalReason.ZIP_UNREADABLE),
        ("p.zip", package({"pomm.txt": b"0" * 5_000_000}), RefusalReason.ZIP_UNREADABLE),
        ("p.zip", package({"sees.zip": package({"kiri.pdf": PDF})}), None),
        ("p.zip", package({"sees.zip": package({"x.exe": PROGRAM})}), RefusalReason.ZIP_MEMBER),
        (
            "p.zip",
            package({"1.zip": package({"2.zip": package({"kiri.pdf": PDF})})}),
            RefusalReason.ZIP_UNREADABLE,
        ),
    ],
)
def test_what_is_inside_decides(name: str, content: bytes, expected: RefusalReason | None) -> None:
    assert reason(name, content) == expected


def test_a_split_marker_is_still_found() -> None:
    from app.documents.upload_body import CHUNK_SIZE

    marker = "_VBA_PROJECT".encode("utf-16-le")
    content = OLE + b"\x00" * (CHUNK_SIZE - len(OLE) - 7) + marker + b"\x00" * 50
    assert reason("vana.doc", content) == RefusalReason.MACROS


def test_nested_zips_share_one_member_limit(settings) -> None:
    settings.EXTRACTION_MAX_ARCHIVE_MEMBERS = 5
    inner = package({f"{n}.pdf": PDF for n in range(4)})
    assert reason("p.zip", package({"a.zip": inner})) is None
    assert reason("p.zip", package({"a.zip": inner, "b.zip": inner})) == (
        RefusalReason.ZIP_UNREADABLE
    )


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        (".jpg", b"\x89PNG\r\n\x1a\nxx", "image/png"),
        (".doc", word(), EXTENSION_MIME_TYPES[".docx"]),
        (".docx", PDF, "application/pdf"),
        (".pdf", PDF, "application/pdf"),
        # What registers and older systems send as «.doc» and «.xls».
        (".doc", b"{\\rtf1 tekst}", EXTENSION_MIME_TYPES[".doc"]),
        (".xls", b"\xef\xbb\xbf<HTML><table>", EXTENSION_MIME_TYPES[".xls"]),
        (".xls", b"\r\n<?xml version='1.0'?><Workbook/>", EXTENSION_MIME_TYPES[".xls"]),
        (".doc", PROGRAM, None),
        (".pdf", PROGRAM, None),
        (".pdf", b"<html>", None),
        (".asice", package({"kiri.pdf": PDF}), None),
    ],
)
def test_a_wrong_name_is_recorded_as_what_the_file_is(
    name: str, content: bytes, expected: str | None
) -> None:
    assert true_type(EXTENSION_MIME_TYPES[name], content) == expected


@pytest.mark.parametrize(
    ("name", "content", "sentence"),
    [
        ("tekst.txt", PROGRAM, uploads.PROGRAM_REFUSED),
        ("kiri.docx", word(macros=True), uploads.MACROS_REFUSED),
        (
            "p.zip",
            package({"a/setup.exe": PROGRAM}),
            "ZIP-failis on fail, mida ei saa lisada: setup.exe.",
        ),
        ("p.zip", locked(package({"kiri.pdf": PDF})), uploads.ZIP_LOCKED_REFUSED),
        ("p.zip", b"PK\x03\x04 ei ole zip", uploads.ZIP_UNREADABLE_REFUSED),
    ],
)
def test_the_upload_door_says_why(name: str, content: bytes, sentence: str) -> None:
    with pytest.raises(UploadRejected) as refused:
        read_upload(SimpleUploadedFile(name, content))
    assert str(refused.value) == sentence
