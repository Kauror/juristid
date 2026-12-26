"""Looking into a ZIP costs what its members state, not what they unpack to."""

from __future__ import annotations

import hashlib
import struct
import tracemalloc
import zipfile

import pytest

from app.documents.file_door import RefusalReason
from tests.test_file_door import PDF, package, reason

UNPACKED = 40 * 1024 * 1024
STATED = 1000


def _stating(content: bytes, size: int) -> bytes:
    """The same one-member ZIP, its two headers stating ``size`` as the unpacked size."""
    raw = bytearray(content)
    struct.pack_into("<I", raw, raw.find(b"PK\x03\x04") + 22, size)
    struct.pack_into("<I", raw, raw.find(b"PK\x01\x02") + 24, size)
    return bytes(raw)


@pytest.mark.parametrize("method", [zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_a_member_larger_than_it_states_is_not_unpacked_whole(method) -> None:
    content = _stating(package({"tekst.txt": b" " * UNPACKED}, method=method), STATED)

    tracemalloc.start()
    try:
        answer = reason("p.zip", content)
        _now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert answer == RefusalReason.ZIP_UNREADABLE
    assert peak < UNPACKED / 8


@pytest.mark.parametrize("method", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_an_ordinary_member_of_several_pieces_is_taken(method) -> None:
    large = PDF + b"".join(hashlib.sha256(bytes([n % 256, n // 256])).digest() for n in range(9000))

    assert reason("p.zip", package({"kiri.pdf": large}, method=method)) is None
