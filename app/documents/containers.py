"""Which stored binaries are signed ASiC-E containers (`.asice`, `.bdoc`).

One answer for the three places that ask: the reader (which parser opens it),
attachment intake (what its files are called) and the document page (what the
list is headed). The media type decides, with one exception: eight of the
Chamber's own sent opinions were filed before docs/adr/0125 as
`application/octet-stream` — the bytes are a container, the column cannot
change (evidence immutability), so the extension speaks for them. The parser
still checks the container's own `mimetype` entry before it opens anything.
"""

from __future__ import annotations

from typing import Any

SIGNED_CONTAINER_MIME_TYPE = "application/vnd.etsi.asic-e+zip"
SIGNED_CONTAINER_EXTENSIONS = (".asice", ".bdoc")
#: The older DigiDoc XML container (`app.documents.extraction.ddoc`), read since 21.12.2026.
DDOC_MIME_TYPE = "application/x-ddoc"
_UNTYPED = "application/octet-stream"


def is_signed_container_version(version: Any) -> bool:
    if version is None:
        return False
    if version.mime_type in (SIGNED_CONTAINER_MIME_TYPE, DDOC_MIME_TYPE):
        return True
    return version.mime_type == _UNTYPED and str(version.original_filename).lower().endswith(
        SIGNED_CONTAINER_EXTENSIONS
    )


def parsing_mime_type(version: Any) -> str:
    """The media type the reader dispatches on."""
    if version.mime_type == DDOC_MIME_TYPE:
        return DDOC_MIME_TYPE
    if is_signed_container_version(version):
        return SIGNED_CONTAINER_MIME_TYPE
    return str(version.mime_type)
