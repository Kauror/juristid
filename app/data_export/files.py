"""Names and copies of files inside the export folder (docs/adr/0268 §4)."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable
from pathlib import Path
from typing import Any, BinaryIO

from django.core.exceptions import SuspiciousFileOperation

from app.documents.filenames import canonical_filename

#: Long enough to recognise a file by, short enough for Windows, whose own
#: unpacking stops at 260 characters: the longest path of an export is
#: `PATH_LIMIT`, which leaves 80 for the folder it is unpacked into.
FILE_NAME_LIMIT = 80
FOLDER_TITLE_LIMIT = 40
LOOSE_NAME_LIMIT = 60
PATH_LIMIT = 180
CHUNK = 1 << 20

#: Why a file held back by the virus check is not in the export. An administrator can
#: open it later, so it is explained and not lost.
LOCKED = "lukus viirusekontrolli järel"

_FORBIDDEN = re.compile(r'[<>:"/\\|?*]')
_SPACES = re.compile(r"\s+")
_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\.|$)", re.IGNORECASE)


def safe_name(name: str, *, limit: int = FILE_NAME_LIMIT, fallback: str = "fail") -> str:
    """`name` as a file name Windows, macOS and Linux all accept.

    Letters stay as they were written. Only what a file system refuses, or what
    would make the name point somewhere else, is replaced.
    """
    text = "".join(
        " " if unicodedata.category(char) in {"Cc", "Cf", "Cs", "Co", "Cn"} else char
        for char in unicodedata.normalize("NFC", name or "")
    )
    text = _SPACES.sub(" ", _FORBIDDEN.sub("_", text)).strip(" .")
    text = canonical_filename(text, limit=limit).strip(" .") or fallback
    return f"_{text}" if _RESERVED.match(text) else text


class Folder:
    """One folder being filled: which names are taken and where each content already is.

    `kept` are the subfolders it may get, so a file called «onenote» cannot take
    the name the folder needs.
    """

    def __init__(self, root: Path, relative: str, *, kept: Iterable[str] = ()) -> None:
        self.root = root
        #: From the export's root, with forward slashes.
        self.relative = relative
        self._names = {name.casefold() for name in kept}
        #: SHA-256 → path from the export's root, for content already in this folder.
        self.by_content: dict[str, str] = {}

    def reserve(self, name: str, *, within: str = "") -> str:
        """A path from the export's root that nothing else here uses, case ignored."""
        chosen = safe_name(name)
        stem, dot, extension = chosen.rpartition(".")
        if not stem:
            stem, dot, extension = chosen, "", ""
        prefix = f"{within}/" if within else ""
        number = 1
        while f"{prefix}{chosen}".casefold() in self._names:
            number += 1
            chosen = f"{stem} ({number}){dot}{extension}"
        self._names.add(f"{prefix}{chosen}".casefold())
        return f"{self.relative}/{prefix}{chosen}"


def copy_proved(source: BinaryIO, target: Path, *, sha256: str, size: int | None) -> str:
    """Copy in pieces while hashing. Returns what is wrong with the copy, or nothing.

    A mismatching file is kept: what is there may be all there is, and the
    report names it.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    written = 0
    unreadable = False
    with target.open("xb") as out:
        while True:
            try:
                chunk = source.read(CHUNK)
            except OSError:
                # This file only; a disk that cannot be written to still stops the export.
                unreadable = True
                break
            if not chunk:
                break
            digest.update(chunk)
            written += len(chunk)
            out.write(chunk)
    wrong = (sha256 and digest.hexdigest() != sha256) or (size is not None and written != size)
    if unreadable or wrong:
        return "faili sisu ei vasta andmebaasis kirjas olevale"
    return ""


def open_stored(storage: Any, key: str) -> BinaryIO | None:
    try:
        return storage.open(key, "rb")
    except (OSError, SuspiciousFileOperation):
        return None


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()
