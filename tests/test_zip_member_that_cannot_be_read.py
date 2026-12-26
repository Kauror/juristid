"""A ZIP with a folder is taken; one with a member nobody can read is refused, never an error."""

from __future__ import annotations

import io
import zipfile

import pytest

from app.documents.file_door import RefusalReason
from tests.test_file_door import PDF, PROGRAM, package, reason

#: One member the door asks by its type, and two it asks by their own first bytes.
NAMES = ("kiri.pdf", "Thumbs.db", "__MACOSX/._kiri.pdf")
METHODS = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA)


def _one(name: str, method: int) -> tuple[bytearray, int]:
    """A ZIP of one member, and where that member's packed bytes begin."""
    raw = bytearray(package({name: PDF * 20}, method=method))
    return raw, 30 + int.from_bytes(raw[26:28], "little") + int.from_bytes(raw[28:30], "little")


def _with_method(raw: bytearray, method: int) -> bytes:
    raw[8:10] = method.to_bytes(2, "little")
    at = raw.index(b"PK\x01\x02")
    raw[at + 10 : at + 12] = method.to_bytes(2, "little")
    return bytes(raw)


def test_folders_in_a_zip_are_no_members():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for folder in ("kaust/", "kaust/alam/", "__MACOSX/", "__MACOSX/._x/"):
            archive.mkdir(folder)
        archive.writestr("kaust/alam/kiri.pdf", PDF)
    assert reason("p.zip", buffer.getvalue()) is None


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("method", METHODS)
def test_a_damaged_member_is_the_ordinary_refusal(name, method):
    raw, start = _one(name, method)
    whole = reason("p.zip", bytes(raw))
    if method in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        assert whole in (None, RefusalReason.ZIP_MEMBER)
    else:  # Not one the door unpacks a piece at a time, so not opened at all.
        assert whole == RefusalReason.ZIP_UNREADABLE
    # The packed bytes; for LZMA after its own nine bytes of settings.
    first = start + (9 if method == zipfile.ZIP_LZMA else 0)
    raw[first : first + 12] = b"\xff" * 12
    assert reason("p.zip", bytes(raw)) == RefusalReason.ZIP_UNREADABLE


@pytest.mark.parametrize("name", NAMES)
def test_a_damaged_header_or_settings_are_the_ordinary_refusal(name):
    raw, _start = _one(name, zipfile.ZIP_DEFLATED)
    raw[0:4] = b"XXXX"
    assert reason("p.zip", b"PK\x03\x04" + bytes(raw)) == RefusalReason.ZIP_UNREADABLE
    raw, start = _one(name, zipfile.ZIP_LZMA)
    raw[start : start + 9] = b"\xff" * 9
    assert reason("p.zip", bytes(raw)) == RefusalReason.ZIP_UNREADABLE


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("method", [9, 97, 99])
def test_a_packing_method_nobody_reads_is_the_ordinary_refusal(name, method):
    raw, _start = _one(name, zipfile.ZIP_STORED)
    assert reason("p.zip", _with_method(raw, method)) == RefusalReason.ZIP_UNREADABLE


def test_a_type_not_taken_is_said_before_its_bytes_are_read():
    raw = bytearray(package({"setup.exe": PROGRAM}, method=zipfile.ZIP_STORED))
    assert reason("p.zip", _with_method(raw, 9)) == RefusalReason.ZIP_MEMBER
