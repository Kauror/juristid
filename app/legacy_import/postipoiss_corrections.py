"""Postipoiss rows whose own facts are wrong, put right from the letter itself.

Postipoiss is typed in by hand, and a few rows carry another letter's file or
were typed over with another letter's facts (found 20.12.2026: an archive page
whose title was one letter and whose text another). A letter's file prints its
own number and date in its heading («Meie 10.01.2025 nr 4/2»); where that is
another letter's, the row is wrong, not the file.

Two kinds of correction:

* ``renamed`` — a row typed over with another letter's Kirja ID, title,
  recipient and date, whose file still is the letter the row once was. The row
  becomes that letter again, with the facts its file prints.
* ``wrong_files`` — a letter whose file is another letter's, the same bytes
  already filed under that one. The file stays with its own letter and is taken
  off this one, with the text Postipoiss read from it.

**The list is data about real letters, so it is not in the repository** (the
repository is public). It is a JSON file on the host, named by
``POSTIPOISS_CORRECTIONS_FILE`` or passed to the command; `postipoiss.load`
reads the same file, so a later package cannot put a wrong row or file back::

    {"renamed": [{"old_kirja_id": "...", "kirja_id": "...", "letter_date":
      "YYYY-MM-DD", "title": "...", "recipient": "...", "evidence": "..."}],
     "wrong_files": [{"kirja_id": "...", "sha256": "...", "belongs_to": "..."}]}

Applied by `postipoiss_import corrections`, only with the owner's go.
"""

from __future__ import annotations

import datetime
import json
import re
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings

from app.core.errors import DomainError

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class Renamed:
    old_kirja_id: str
    kirja_id: str
    letter_date: datetime.date
    title: str
    recipient: str
    evidence: str


@dataclass(frozen=True)
class WrongFile:
    kirja_id: str
    sha256: str
    belongs_to: str


@dataclass(frozen=True)
class Corrections:
    renamed: tuple[Renamed, ...] = ()
    wrong_files: tuple[WrongFile, ...] = ()
    source: str = ""

    @property
    def renamed_from(self) -> frozenset[str]:
        """Old Kirja IDs a package may still carry; `load` skips them."""
        return frozenset(item.old_kirja_id for item in self.renamed)

    def is_wrong_file(self, kirja_id: str, sha256: str) -> bool:
        return any(
            item.kirja_id == kirja_id and item.sha256 == sha256.lower() for item in self.wrong_files
        )


NONE = Corrections()


def load_corrections(path: str | Path | None = None) -> Corrections:
    """The corrections file, or none where no file is configured.

    A configured file that cannot be read or is malformed is an error, never
    "no corrections": a load that silently forgot them would bring the wrong
    rows back.
    """
    chosen = str(path or getattr(settings, "POSTIPOISS_CORRECTIONS_FILE", "") or "")
    if not chosen:
        return NONE
    try:
        data = json.loads(Path(chosen).read_text(encoding="utf-8"))
        renamed = tuple(
            Renamed(
                old_kirja_id=str(row["old_kirja_id"]).strip(),
                kirja_id=str(row["kirja_id"]).strip(),
                letter_date=datetime.date.fromisoformat(str(row["letter_date"])),
                title=str(row["title"]).strip()[:500],
                recipient=str(row["recipient"]).strip()[:400],
                evidence=str(row.get("evidence") or "").strip(),
            )
            for row in data.get("renamed") or []
        )
        wrong_files = tuple(
            WrongFile(
                kirja_id=str(row["kirja_id"]).strip(),
                sha256=str(row["sha256"]).strip().lower(),
                belongs_to=str(row["belongs_to"]).strip(),
            )
            for row in data.get("wrong_files") or []
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise DomainError(
            f"Postipoisi parandusi ei saa lugeda ({type(error).__name__})."
        ) from error
    if any(not item.kirja_id or not item.title for item in renamed) or any(
        not _SHA256.match(item.sha256) or not item.belongs_to for item in wrong_files
    ):
        raise DomainError("Postipoisi paranduste failis on puudulik rida.")
    return Corrections(renamed=renamed, wrong_files=wrong_files, source=chosen)
