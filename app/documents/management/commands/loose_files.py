"""Bring many files with no Teema into «Failid teemata», and take them out again (docs/adr/0289).

    manage.py loose_files FOLDER --batch NAME [--list LIST.csv] [--report OUT.csv] [--apply]
    manage.py loose_files --batch NAME --undo [--apply]
    manage.py loose_files --read [--limit N] [--again]
    manage.py loose_files

Without ``--apply`` nothing is written: the import says what it would do with every file.
Without a folder, ``--undo`` or ``--read`` it prints how many files each batch has.

**LIST.csv** (UTF-8, a header row, comma or semicolon) says what the disk cannot:

* ``path``: the file, relative to FOLDER. Required.
* ``folder``: where it came from, as people should read it. Empty: its folder under FOLDER.
* ``date``: its own date, ``2019-03-14`` or ``14.03.2019``. Empty: the page says the date is
  not known. A disk's date is never used, because a copy gets the day it was copied.
* ``name``: its name, where the copy was renamed. Empty: the name on disk.

With a list, only the files in it are brought in, and a listed file that is not in FOLDER stops
the run before anything is written. Without one, every file under FOLDER is.

**Every file is accounted for.** One that stays out is counted under its reason, and ``--report``
lists each file with what became of it. A file stays out when Juristid already holds the same
bytes: on a Teema, in «Arhiivikirjad» or in «Failid teemata».

**It can be run again.** Files are stored one by one, so a run that stopped half-way is started
again with the same command and goes on where it stopped.

**--undo** takes a batch out for good, bytes and rows. A file somebody has tied to a Teema
meanwhile stays, and is counted.
"""

from __future__ import annotations

import csv
import datetime as dt
import stat
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from django.conf import settings
from django.core.files import File
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count

from app.core.csv_safety import csv_safe_row
from app.documents import loose_files
from app.documents.enums import ExtractionState
from app.documents.loose_models import LooseFile

#: What a computer leaves in a folder by itself.
LEFTOVERS = frozenset({"thumbs.db", "desktop.ini", ".ds_store"})
#: Files a computer runs. Their first bytes do not give these away.
RUNNABLE = frozenset(
    ".bat .cmd .com .exe .hta .jar .js .jse .lnk .msi .ps1 .scr .vbe .vbs .wsf .url .reg".split()
)

ADDED = "added"
NEXT_BATCH = 200


@dataclass
class Listed:
    """One file to bring in."""

    path: Path
    shown: str
    name: str
    folder: str
    date: dt.date | None


class Command(BaseCommand):
    help = "Import, undo and read the files that belong to no Teema («Failid teemata»)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("folder", nargs="?", help="The folder the files are in.")
        parser.add_argument("--batch", default="", help="A name for this import, for --undo.")
        parser.add_argument("--list", dest="listing", help="CSV: path, folder, date, name.")
        parser.add_argument("--report", help="Write a CSV of every file and what became of it.")
        parser.add_argument("--undo", action="store_true", help="Take the batch out again.")
        parser.add_argument("--read", action="store_true", help="Read the waiting files' text.")
        parser.add_argument("--again", action="store_true", help="With --read: failed ones too.")
        parser.add_argument("--limit", type=int, default=0, help="With --read: at most this many.")
        parser.add_argument("--apply", action="store_true", help="Write. Without it, only say.")

    def handle(self, *args: Any, **options: Any) -> None:
        batch = options["batch"].strip()
        if options["read"]:
            self._read(limit=options["limit"], again=options["again"])
        elif options["undo"]:
            self._undo(self._named(batch), apply=options["apply"])
        elif options["folder"]:
            self._import(
                Path(options["folder"]),
                batch=self._named(batch),
                listing=options["listing"],
                report=options["report"],
                apply=options["apply"],
            )
        else:
            self._status()

    def _named(self, batch: str) -> str:
        if not batch or len(batch) > 80:
            raise CommandError("Give the import a name of up to 80 characters with --batch.")
        return batch

    # -- import ------------------------------------------------------------------------

    def _import(
        self, folder: Path, *, batch: str, listing: str | None, report: str | None, apply: bool
    ) -> None:
        if not folder.is_dir():
            raise CommandError(f"Not a folder: {folder}")
        root = folder.resolve()
        files = list(_from_list(root, Path(listing)) if listing else _from_folder(root))
        held = _held_contents()
        outcomes: Counter[str] = Counter()
        rows = []
        for file in files:
            outcome, sha256 = _bring_in(file, batch=batch, held=held, apply=apply)
            outcomes[outcome] += 1
            rows.append([file.shown, file.folder, file.name, sha256, outcome])
        if report:
            with open(report, "w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["path", "folder", "name", "sha256", "result"])
                writer.writerows(csv_safe_row(row) for row in rows)
        self.stdout.write(f"{len(files)} file(s) in the import «{batch}»:")
        for outcome, count in outcomes.most_common():
            said = "would be added" if outcome == ADDED and not apply else outcome
            self.stdout.write(f"  {count:>6}  {said}")
        if not apply:
            self.stdout.write("Nothing was written. Run again with --apply.")

    # -- undo --------------------------------------------------------------------------

    def _undo(self, batch: str, *, apply: bool) -> None:
        mine = LooseFile.objects.filter(batch=batch)
        if not mine.exists():
            raise CommandError(f"No import named «{batch}».")
        tied = mine.on_a_teema().count()
        loose = mine.without_teema()
        if apply:
            gone = 0
            while some := list(loose.defer("body").order_by("pk")[:NEXT_BATCH]):
                forgotten = loose_files.forget(some)
                if not forgotten:
                    break
                gone += forgotten
            self.stdout.write(f"{gone} file(s) taken out of «{batch}».")
        else:
            self.stdout.write(f"{loose.count()} file(s) would be taken out of «{batch}».")
        if tied:
            self.stdout.write(f"{tied} file(s) stay: somebody has tied them to a Teema.")
        if not apply:
            self.stdout.write("Nothing was written. Run again with --apply.")

    # -- reading and status --------------------------------------------------------------

    def _read(self, *, limit: int, again: bool) -> None:
        from app.documents.extraction.isolation import ParserUnavailable

        if again:
            LooseFile.objects.without_teema().filter(
                extraction_state=ExtractionState.FAILED
            ).update(extraction_state=ExtractionState.PENDING)
        states: Counter[str] = Counter()
        while not limit or states.total() < limit:
            file = loose_files.waiting_to_be_read().defer("body").first()
            if file is None:
                break
            try:
                states[loose_files.read_file(file)] += 1
            except ParserUnavailable as error:
                raise CommandError(
                    "The file reader cannot be reached; nothing was lost."
                ) from error
            except loose_files.StoreUnavailable as error:
                raise CommandError(
                    "The evidence store cannot be read; nothing was lost."
                ) from error
        for state, count in states.most_common():
            self.stdout.write(f"  {count:>6}  {state}")
        self.stdout.write(f"{loose_files.waiting_to_be_read().count()} file(s) left to read.")

    def _status(self) -> None:
        rows = LooseFile.objects.order_by("batch").values("batch").annotate(files=Count("pk"))
        for row in rows:
            tied = LooseFile.objects.on_a_teema().filter(batch=row["batch"]).count()
            self.stdout.write(f"{row['batch']}: {row['files']} file(s), {tied} on a Teema")
        self.stdout.write(f"{loose_files.waiting_to_be_read().count()} file(s) left to read.")


# ---------------------------------------------------------------------------
# What is in the folder
# ---------------------------------------------------------------------------


def _from_folder(root: Path) -> Iterator[Listed]:
    for path in sorted(root.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        inside = path.relative_to(root)
        yield Listed(path, inside.as_posix(), path.name, _folder_of(inside.as_posix()), None)


def _from_list(root: Path, listing: Path) -> list[Listed]:
    """The list's files, refused as a whole when any line of it cannot be right."""
    try:
        text = listing.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise CommandError(f"The list cannot be read as UTF-8: {listing}") from error
    first = text.partition("\n")[0]
    reader = csv.DictReader(
        text.splitlines(keepends=True),
        delimiter=";" if first.count(";") > first.count(",") else ",",
    )
    if "path" not in (reader.fieldnames or []):
        raise CommandError("The list needs a header row with the column «path».")
    files, wrong = [], []
    for row in reader:
        shown = (row["path"] or "").strip().replace("\\", "/")
        path = root / PurePosixPath(shown)
        try:
            date = _date(row.get("date"))
        except ValueError:
            wrong.append(f"line {reader.line_num}: not a date: {row.get('date')}")
            continue
        # A symlink on the way would lead out of the folder as surely as «..» does.
        if not shown or not path.is_file() or not path.resolve().is_relative_to(root):
            wrong.append(f"line {reader.line_num}: not in the folder: {shown or '(empty)'}")
            continue
        name = (row.get("name") or "").strip() or path.name
        folder = (row.get("folder") or "").strip() or _folder_of(shown)
        files.append(Listed(path, shown, name, folder, date))
    if wrong:
        more = f"\n… and {len(wrong) - 20} more" if len(wrong) > 20 else ""
        raise CommandError(
            "The list has errors, nothing was written:\n" + "\n".join(wrong[:20]) + more
        )
    return files


def _folder_of(shown: str) -> str:
    parent = PurePosixPath(shown).parent.as_posix()
    return "" if parent == "." else parent


def _date(value: str | None) -> dt.date | None:
    value = (value or "").strip()
    if not value:
        return None
    if "." in value:
        return dt.datetime.strptime(value, "%d.%m.%Y").date()
    return dt.date.fromisoformat(value[:10])


# ---------------------------------------------------------------------------
# One file
# ---------------------------------------------------------------------------


def _held_contents() -> dict[str, str]:
    """Every content Juristid already has, with where. A file taken off a Teema does not count."""
    from app.documents.models import DocumentVersion
    from app.legacy_import.opinion_binary import OpinionArchiveBinary

    held = dict.fromkeys(
        OpinionArchiveBinary.objects.values_list("sha256", flat=True), "already in «Arhiivikirjad»"
    )
    held.update(
        dict.fromkeys(
            DocumentVersion.objects.filter(document__removed_at=None).values_list(
                "sha256", flat=True
            ),
            "already on a Teema",
        )
    )
    held.update(
        dict.fromkeys(
            LooseFile.objects.values_list("sha256", flat=True), "already in «Failid teemata»"
        )
    )
    return held


def _bring_in(file: Listed, *, batch: str, held: dict[str, str], apply: bool) -> tuple[str, str]:
    """What becomes of one file, and its SHA-256 where it was read."""
    from app.documents.file_door import look_inside
    from app.documents.filenames import canonical_filename
    from app.documents.upload_body import UploadedFileBody
    from app.documents.uploads import inside_refusal_text

    suffix = PurePosixPath(file.name.lower()).suffix
    if file.name.lower() in LEFTOVERS or file.name.startswith(("~$", "._")):
        return "left out: a file the computer made, not a document", ""
    if file.path.is_symlink() or not stat.S_ISREG(file.path.lstat().st_mode):
        return "left out: a link, not a file", ""
    size = file.path.stat().st_size
    if size == 0:
        return "left out: empty", ""
    if size > settings.MAX_EVIDENCE_UPLOAD_BYTES:
        return f"left out: over {settings.MAX_EVIDENCE_UPLOAD_BYTES // (1024 * 1024)} MB", ""
    if suffix in RUNNABLE:
        return "left out: a program or a link", ""
    with open(file.path, "rb") as handle:
        body = UploadedFileBody(File(handle, name=file.name))
        sha256 = body.sha256()
        if sha256 in held:
            return held[sha256], sha256
        mime_type = _type_of(file.name, body)
        refusal = look_inside(mime_type, body)
        if refusal is not None:
            return f"left out: {inside_refusal_text(refusal)}", sha256
        if apply:
            loose_files.store(
                body=body,
                filename=canonical_filename(file.name),
                mime_type=mime_type,
                folder=file.folder,
                batch=batch,
                document_date=file.date,
            )
    held[sha256] = "the same file twice in this import"
    return ADDED, sha256


def _type_of(name: str, body: Any) -> str:
    """What the name says where the bytes agree, else what the bytes say, else «a file»."""
    from app.documents.file_door import type_from_bytes
    from app.documents.uploads import content_matches_type
    from app.legacy_import.historical_materials import FALLBACK_MIME_TYPE, mime_type_for

    named = mime_type_for(name)
    if named != FALLBACK_MIME_TYPE and content_matches_type(named, body):
        return named
    return type_from_bytes(body) or FALLBACK_MIME_TYPE
