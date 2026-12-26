"""Which stored binaries are signed ASiC-E containers (`.asice`, `.bdoc`).

One answer for the three places that ask: the reader (which parser opens it),
attachment intake (what its files are called) and the document page (what the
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
functions ask the bytes (`app.documents.file_door.type_from_bytes`).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.documents.upload_body import UploadBody

SIGNED_CONTAINER_MIME_TYPE = "application/vnd.etsi.asic-e+zip"
SIGNED_CONTAINER_EXTENSIONS = (".asice", ".bdoc")
#: The older DigiDoc XML container (`app.documents.extraction.ddoc`), read since 21.12.2026.
DDOC_MIME_TYPE = "application/x-ddoc"
UNTYPED_MIME_TYPE = "application/octet-stream"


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


def _stored_type(version: Any) -> str | None:
    """What a stored file's own bytes say it is; ``None`` also when they are gone."""
    from app.documents.file_door import type_from_bytes
    from app.documents.services import evidence_storage
    from app.documents.upload_body import BytesBody

    try:
        with evidence_storage().open(version.storage_key, "rb") as handle:
            content = handle.read()
    except FileNotFoundError:
        return None
    return type_from_bytes(BytesBody(content))


def _named_type(filename: str) -> str | None:
    # Imported here: `uploads` imports `services`, which imports this module.
    from app.documents.uploads import EXTENSION_MIME_TYPES

    return EXTENSION_MIME_TYPES.get(Path(str(filename or "")).suffix.lower())
