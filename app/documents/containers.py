"""Which stored binaries are signed ASiC-E containers (`.asice`, `.bdoc`).

One answer for the three places that ask: the reader (which parser opens it),
attachment intake (what its files are called) and the document's panel (what the
list is headed). The media type decides, with one exception: eight of the
Chamber's own sent opinions were filed before docs/adr/0125 as
`application/octet-stream` — the bytes are a container, the column cannot
change (evidence immutability), so the extension speaks for them. The parser
still checks the container's own `mimetype` entry before it opens anything.

The same exception covers the other formats the upload door knows by name: eight
sent opinions (Word and Excel) were stored as `application/octet-stream` by an
import whose host did not know the extensions (data audit DA-15, 18.12.2026).
:func:`parsing_mime_type` reads those by their name, and
:func:`recorded_mime_type` keeps new ones from being stored untyped.

A name can also say nothing: a package of old letters had cut its file names at
120 characters, extension included, and 17 sent opinions were stored untyped and
unread (26.12.2026). For a name with no extension the upload door knows, both
functions ask the bytes (`app.documents.file_door.type_from_bytes`), and
:func:`served_file` gives such a file its extension back on the way out.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

from app.documents.upload_body import UploadBody

SIGNED_CONTAINER_MIME_TYPE = "application/vnd.etsi.asic-e+zip"
SIGNED_CONTAINER_EXTENSIONS = (".asice", ".bdoc")
#: The older DigiDoc XML container (`app.documents.extraction.ddoc`), read since 21.12.2026.
DDOC_MIME_TYPE = "application/x-ddoc"
UNTYPED_MIME_TYPE = "application/octet-stream"
#: What a file told by its bytes is called when it leaves without an extension.
_EXTENSION_TOLD_BY_BYTES = {
    "application/pdf": ".pdf",
    SIGNED_CONTAINER_MIME_TYPE: ".asice",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
}
#: An ending that is an extension, known to the upload door or not (`.ppt`, `.xltm`).
#: «…_0_0.p», «…nr 4.2» and «…2027. aastal» have none.
_EXTENSION = re.compile(r"\.[a-z][a-z0-9]{1,4}", re.IGNORECASE)


def is_signed_container_version(version: Any) -> bool:
    if version is None:
        return False
    if version.mime_type in (SIGNED_CONTAINER_MIME_TYPE, DDOC_MIME_TYPE):
        return True
    return version.mime_type == UNTYPED_MIME_TYPE and str(
        version.original_filename
    ).lower().endswith(SIGNED_CONTAINER_EXTENSIONS)


def parsing_mime_type(version: Any) -> str:
    """The media type the reader dispatches on."""
    if version.mime_type == DDOC_MIME_TYPE:
        return DDOC_MIME_TYPE
    if is_signed_container_version(version):
        return SIGNED_CONTAINER_MIME_TYPE
    if version.mime_type == UNTYPED_MIME_TYPE:
        return _named_type(version.original_filename) or _stored_type(version) or UNTYPED_MIME_TYPE
    return str(version.mime_type)


def recorded_mime_type(*, filename: str, mime_type: str, body: UploadBody) -> str:
    """The type to store: the caller's, or for an untyped file the one its name states.

    Only where the bytes agree, by the upload door's own signature check
    (`app.documents.uploads.content_matches_type`): a `.docx` that is not a ZIP
    stays untyped, as before. Where the name states none, the bytes alone
    answer. A caller that did state a type is never corrected.
    """
    if mime_type != UNTYPED_MIME_TYPE:
        return mime_type
    from app.documents.file_door import type_from_bytes
    from app.documents.uploads import content_matches_type

    named = _named_type(filename)
    if named is None:
        return type_from_bytes(body) or mime_type
    return named if content_matches_type(named, body) else mime_type


def served_file(version: Any) -> tuple[str, str]:
    """The name and type a stored file goes out under: its own, or with its extension back.

    A name cut short has no extension, so Windows cannot open the download and a
    PDF does not open in the browser. The file's own bytes say which extension it
    lost, never the stored type alone, and a stored type they contradict changes
    nothing. What is stored never changes, and a name that ends in any extension
    is left alone. Only a file without one is opened, and only its head and a
    ZIP's directory are read, so a page may ask this for every file it lists.
    """
    filename, mime_type = str(version.original_filename or ""), str(version.mime_type or "")
    if not version.storage_key or _EXTENSION.fullmatch(Path(filename).suffix):
        return filename, mime_type
    try:
        found = _type_in_store(version.storage_key)
    except OSError:
        # A page that lists the file must still open.
        return filename, mime_type
    if found is None or mime_type not in (UNTYPED_MIME_TYPE, found):
        return filename, mime_type
    return filename + _EXTENSION_TOLD_BY_BYTES[found], found


class _EvidenceBody(UploadBody):
    """A stored evidence object, read in place."""

    def __init__(self, storage_key: str) -> None:
        self._key = storage_key

    @contextmanager
    def open(self) -> Iterator[IO[bytes]]:
        from app.documents.services import evidence_storage

        with evidence_storage().open(self._key, "rb") as handle:
            yield handle


def _type_in_store(storage_key: str) -> str | None:
    """What a stored file's own bytes say it is: its head, and a ZIP's directory."""
    from app.documents.file_door import type_from_bytes

    return type_from_bytes(_EvidenceBody(storage_key))


def _stored_type(version: Any) -> str | None:
    """The same for the reader; ``None`` also when the bytes are gone."""
    try:
        return _type_in_store(version.storage_key)
    except FileNotFoundError:
        return None


def _named_type(filename: str) -> str | None:
    # Imported here: `uploads` imports `services`, which imports this module.
    from app.documents.uploads import EXTENSION_MIME_TYPES

    return EXTENSION_MIME_TYPES.get(Path(str(filename or "")).suffix.lower())
