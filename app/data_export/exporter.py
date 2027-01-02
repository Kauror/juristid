"""Write everything to one folder, then prove it against the database (docs/adr/0268).

Three properties the code below is arranged around:

* **One moment.** Every query runs in one read-only snapshot, so a Teema saved
  while the export runs is wholly in it or wholly out, and the counts at the end
  are counts of the same thing.
* **Nothing whole in memory.** Tables are read in pieces, Teemad a few at a
  time, files a megabyte at a time.
* **Unfinished looks unfinished.** The folder is called `….pooleli` until the
  last check has passed over it.
"""

from __future__ import annotations

import csv
import os
import shutil
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.storage import storages
from django.db import connection, transaction
from django.db.models import Sum
from django.utils import timezone

from app.core.csv_safety import csv_safe_row
from app.data_export import catalogue, pages, parts, rows, texts
from app.data_export.checks import Report, check_folder
from app.data_export.files import (
    FOLDER_TITLE_LIMIT,
    LOCKED,
    LOOSE_NAME_LIMIT,
    Folder,
    copy_proved,
    open_stored,
    safe_name,
)
from app.data_export.schema import FORMAT_VERSION, applied_migrations
from app.data_export.workbook import ARHIIV, KIRJAD, LEHED, Overview, linked
from app.documents.file_scan import locked_contents
from app.documents.loose_models import LooseFile
from app.documents.models import DocumentVersion
from app.legacy_import.onenote_coverage_models import OneNotePageRevision
from app.legacy_import.opinion_archive import OpinionArchiveItem
from app.legacy_import.opinion_binary import OpinionArchiveBinary, OpinionArchiveMatterLink
from app.legacy_import.postipoiss_models import PostipoissLetter, PostipoissLetterFile
from app.legacy_import.source_originals import OriginalUnavailable, open_original
from app.legacy_import.source_pages import (
    LegacySourcePage,
    LegacySourceResource,
    LegacySourceResourceImport,
)
from app.matters.models import Matter
from app.related_materials.models import MatterBackgroundMaterial

UNFINISHED = ".pooleli"
GIB = 1 << 30

#: Teemad handled together: one query per kind of record for this many of them.
BATCH = 25

#: Room for the tables and pages beside the copied files. On 23.12.2026 every exported
#: row together was about 0.6 GB as text, two thirds of it the words read out of files,
#: which are written once; what is written twice (table and Teema) is the smaller part.
TABLES_ALLOWANCE = 2 * GIB

FILE_COLUMNS = (
    "tee",
    "teema",
    "nimi",
    "liik",
    "eemaldatud",
    "sama_sisu",
    "suurus",
    "sha256",
    "kirje",
    "kirje_id",
    "markus",
)
MISSING_COLUMNS = ("teema", "nimi", "liik", "markus", "juristidi_oma", "kirje", "kirje_id")
TEEMA_COLUMNS = (
    "viide",
    "pealkiri",
    "vastutaja",
    "hetkeseis",
    "avatud",
    "valdkond",
    "saatja",
    "saabus",
    "arvamuse_tahtaeg",
    "suletud",
    "arvamusi",
    "faile",
    "kaust",
    "id",
)

DOCUMENT = "dokument"
ARCHIVE = "arhiivikiri"
LOOSE = "fail teemata"
ONENOTE = "OneNote'i fail"
ONENOTE_XML = "OneNote'i lehe algkuju"

FILES = "failid"
REMOVED = "failid/eemaldatud"
EARLIER = "failid/varasemad versioonid"
FROM_ONENOTE = "failid/onenote"

Row = dict[str, Any]
Opener = Callable[[], BinaryIO | None]


class NotEnoughSpace(Exception):
    pass


@contextmanager
def one_moment() -> Iterator[None]:
    """One read-only snapshot for every query inside.

    Inside somebody else's transaction (a test's) that transaction is the
    snapshot; PostgreSQL would refuse to change it half way.
    """
    if connection.in_atomic_block:
        yield
        return
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            # Hashing gigabytes at the end is minutes without a query.
            cursor.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
        yield


def _batches(items: Sequence[Any], size: int) -> Iterator[Sequence[Any]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


class _Table:
    """A semicolon CSV with a byte-order mark: it opens in Estonian Excel."""

    def __init__(self, path: Path, columns: Sequence[str]) -> None:
        self._columns = columns
        self._handle = path.open("w", encoding="utf-8-sig", newline="")
        self._writer = csv.writer(self._handle, delimiter=";")
        self._writer.writerow(columns)
        self.count = 0

    def add(self, row: Row) -> None:
        cells = [row.get(name) for name in self._columns]
        cells = [("jah" if cell else "ei") if isinstance(cell, bool) else cell for cell in cells]
        self._writer.writerow(csv_safe_row(["" if cell is None else str(cell) for cell in cells]))
        self.count += 1

    def close(self) -> None:
        self._handle.close()


class Export:
    """One export. `run` once; the lists and counts stay for the command to report."""

    files: _Table
    missing: _Table

    def __init__(
        self,
        parent: Path,
        *,
        reserve_bytes: int,
        say: Callable[[str], Any] = lambda line: None,
        now: datetime | None = None,
        zip_bytes: int = 0,
    ) -> None:
        self.now = now or timezone.now()
        name = f"juristid-eksport-{timezone.localtime(self.now):%Y-%m-%d-%H%M}"
        self.parent = parent
        self.final = parent / name
        self.root = parent / f"{name}{UNFINISHED}"
        self.packed = parent / f"{name}-zip{UNFINISHED}"
        self.reserve_bytes = reserve_bytes
        self.say = say
        #: Hand over parts of about this size instead of the folder; 0 is the folder.
        self.zip_bytes = zip_bytes
        self.evidence = storages[settings.EVIDENCE_STORAGE_ALIAS]
        self.source_xml = storages[settings.LEGACY_SOURCE_STORAGE_ALIAS]
        self.teemad: list[Row] = []
        self.loose: list[tuple[str, str, int]] = []
        self.overview = Overview()
        self.placed_binaries: set[Any] = set()

    # -- the whole ---------------------------------------------------------

    def run(self) -> Report:
        if self.root.exists() or self.final.exists() or self.packed.exists():
            raise FileExistsError(self.final)
        with one_moment():
            self._check_space(self._bytes_needed() * (2 if self.zip_bytes else 1))
            self.locked = locked_contents()
            self.root.mkdir()
            self.missing = _Table(self.root / "puudu.csv", MISSING_COLUMNS)
            self.files = _Table(self.root / "failid.csv", FILE_COLUMNS)
            try:
                self._references()
                self._tables()
                self._source_pages()
                self._each_teema()
                self._letters_without_teema()
                self._pages_without_teema()
                self._other_archive_files()
                self._loose_files()
            finally:
                self.missing.close()
                self.files.close()
            self._listing()
            self.say("Checking the folder against the database")
            report = check_folder(self.root)
            self._write("kontroll.json", rows.to_json(self._outcome(report), indent=2))
        self._write("LOEMIND.txt", self._read_me(report))
        self._write("VORMING.txt", texts.FORMAT)
        # Last, over everything else: whoever unpacks the export can tell it is whole.
        sums = parts.checksums(self.root)
        self._write(parts.CHECKSUMS, parts.as_lines(sums))
        if self.zip_bytes:
            self._into_parts()
        else:
            os.replace(self.root, self.final)
        return report

    def leftovers(self) -> list[Path]:
        """What a stopped export left on the disk: as confidential as a finished one."""
        return [folder for folder in (self.root, self.packed) if folder.exists()]

    def _into_parts(self) -> None:
        """The folder as downloads. It goes only once every file in it is proved to be in one."""
        self.say("Packing")
        self.packed.mkdir()
        day = timezone.localtime(self.now)
        parts.write_parts(
            self.root,
            self.packed,
            stem=f"juristid-{day:%Y-%m-%d}",
            limit=self.zip_bytes,
            how_to=texts.HOW_TO,
            before=self._check_space,
        )
        shutil.rmtree(self.root)
        os.replace(self.packed, self.final)

    def _bytes_needed(self) -> int:
        """The most this can take. Content that is already in a folder is not written
        there twice, so the real figure is lower."""

        def total(queryset: Any, field: str = "size_bytes") -> int:
            return int(queryset.aggregate(total=Sum(field))["total"] or 0)

        resources = LegacySourceResource.objects
        return (
            total(DocumentVersion.objects)
            + total(LooseFile.objects)
            # An archive file once by itself, and once for every letter and Teema that has it.
            + total(OpinionArchiveBinary.objects)
            + total(PostipoissLetterFile.objects, "binary__size_bytes")
            + total(OpinionArchiveMatterLink.objects, "binary__size_bytes")
            + total(MatterBackgroundMaterial.objects, "archive_binary__size_bytes")
            # A page's files once for every Teema that has the page, or once for none.
            + total(resources.filter(source_page__matter_links__isnull=False))
            + total(resources.filter(source_page__matter_links__isnull=True))
            + self._source_xml_bytes()
            + TABLES_ALLOWANCE
        )

    def _source_xml_bytes(self) -> int:
        """No table holds these sizes, so the store is asked."""
        found = 0
        for source in (LegacySourcePage, OneNotePageRevision):
            held = source._base_manager.exclude(source_xml_storage_key="")
            for key in held.values_list("source_xml_storage_key", flat=True).iterator():
                try:
                    found += self.source_xml.size(key)
                except (OSError, SuspiciousFileOperation):
                    # `_file` finds the same and lists it as missing.
                    continue
        return found

    def _check_space(self, needed: int = 0) -> None:
        """Before the first byte with all that is needed, then before every file and page."""
        free = shutil.disk_usage(self.parent).free
        if free < needed + self.reserve_bytes:
            raise NotEnoughSpace(
                f"{free / GIB:.1f} GiB free, up to {needed / GIB:.1f} GiB needed and "
                f"{self.reserve_bytes / GIB:.1f} GiB to stay free"
            )

    def _write(self, relative: str, content: str) -> None:
        self._check_space()
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")

    # -- the tables --------------------------------------------------------

    def _references(self) -> None:
        self.references: dict[Any, str] = {}
        self.folders: dict[Any, str] = {}
        for matter in Matter._base_manager.only(
            "title",
            "reference_year",
            "reference_number",
            "native_reference_year",
            "native_reference_number",
            "deleted_at",
        ).order_by("reference_year", "reference_number", "native_reference_number", "pk"):
            reference = matter.display_reference or f"viiteta-{matter.pk}"
            year = matter.reference_year or matter.native_reference_year or "aastata"
            name = safe_name(
                f"{reference} {matter.title}", limit=len(reference) + 1 + FOLDER_TITLE_LIMIT
            )
            self.references[matter.pk] = reference
            if matter.deleted_at is not None:
                continue  # Deleted for good: a number other rows may name, and no more.
            self.folders[matter.pk] = f"teemad/{year}/{name}"
        self.names = rows.Names(self.references)

    def _tables(self) -> None:
        self.say("Writing the tables")
        (self.root / "andmed").mkdir()
        models = catalogue.exported_models()
        for model in models:
            self._check_space()
            path = self.root / "andmed" / f"{model._meta.label}.jsonl"
            with path.open("w", encoding="utf-8", newline="\n") as out:
                for row in rows.table_rows(model):
                    out.write(rows.to_json(row) + "\n")
        self._write("andmed/kirjeldus.json", rows.to_json(rows.described(models), indent=2))
        shape = {
            "vorming": FORMAT_VERSION,
            "juristid": settings.APPLICATION_REVISION,
            "migratsioonid": applied_migrations(),
        }
        self._write("andmed/versioon.json", rows.to_json(shape, indent=2))

    def _source_pages(self) -> None:
        """The XML OneNote gave, which the pages' text was read from."""
        folder = Folder(self.root, "andmed/onenote-xml")
        for source in (LegacySourcePage, OneNotePageRevision):
            found = source._base_manager.exclude(source_xml_storage_key="").order_by("pk")
            for pk, title, key, sha in found.values_list(
                "pk", "title", "source_xml_storage_key", "source_xml_sha256"
            ):
                self._file(
                    folder,
                    name=f"{pk}.xml",
                    shown=title,
                    sha256=sha,
                    size=None,
                    kind=ONENOTE_XML,
                    record=source._meta.label,
                    record_id=pk,
                    opener=self._stored(self.source_xml, key),
                    own_copy=True,
                )

    # -- one file ----------------------------------------------------------

    @staticmethod
    def _stored(storage: Any, key: str) -> Opener:
        return lambda: open_stored(storage, key)

    def _file(
        self,
        folder: Folder,
        *,
        name: str,
        sha256: str,
        size: int | None,
        kind: str,
        record: str,
        record_id: Any,
        opener: Opener,
        shown: str = "",
        teema: str = "",
        within: str = "",
        removed: bool = False,
        own_copy: bool = False,
        juristids: bool = True,
        **more: Any,
    ) -> Row:
        """Put one file in `folder` and write down where it went, or why it did not.

        Content already in the folder is pointed at rather than written twice,
        unless `own_copy`: a file on the Teema's own list is always there under
        its own name.
        """
        problem = LOCKED if sha256 in self.locked else ""
        path = "" if own_copy or problem else folder.by_content.get(sha256, "")
        same = bool(path)
        if not path and not problem:
            self._check_space()
            source = opener()
            if source is None:
                problem = "faili ei leitud hoidlast"
            else:
                path = folder.reserve(name, within=within)
                with source:
                    problem = copy_proved(source, self.root / path, sha256=sha256, size=size)
                if not problem:
                    folder.by_content.setdefault(sha256, path)
        entry: Row = {
            "tee": path,
            "teema": teema,
            "nimi": shown or name,
            "liik": kind,
            "eemaldatud": removed,
            "sama_sisu": same,
            "suurus": size,
            "sha256": sha256,
            "kirje": record,
            "kirje_id": record_id,
            "markus": problem,
        }
        self.files.add(entry)
        self.overview.file(entry)
        if problem:
            self.overview.missing(entry)
            self.missing.add({**entry, "juristidi_oma": juristids})
        # In the folder's own page and JSON the path is from that folder.
        return {**entry, "tee": path.removeprefix(f"{folder.relative}/"), **more}

    # -- Teemad ------------------------------------------------------------

    def _each_teema(self) -> None:
        ids = list(self.folders)
        columns = [field.attname for field in catalogue.exported_fields(Matter)]
        for number, batch in enumerate(_batches(ids, BATCH)):
            if number % 10 == 0:
                self.say(f"Teemad: {number * BATCH} / {len(ids)}")
            records = self._records(batch)
            matters = {
                row["id"]: self.names.spelled_out(Matter, row)
                for row in Matter._base_manager.filter(pk__in=batch).values(*columns)
            }
            for pk in batch:
                self._one_teema(matters[pk], records[pk])

    def _records(self, batch: Sequence[Any]) -> dict[Any, dict[str, list[Row]]]:
        """Every kind of record of these Teemad, by Teema and kind."""
        found: dict[Any, dict[str, list[Row]]] = {
            pk: {group.key: [] for group in catalogue.TEEMA_GROUPS} for pk in batch
        }
        for group in catalogue.TEEMA_GROUPS:
            model = group.model
            names = [field.attname for field in catalogue.exported_fields(model)]
            for path in group.paths:
                queryset = model._base_manager.filter(**{f"{path}__in": batch}).order_by("pk")
                for owner, *values in queryset.values_list(path, *names).iterator(
                    chunk_size=rows.CHUNK
                ):
                    row = dict(zip(names, values, strict=True))
                    found[owner][group.key].append(self.names.spelled_out(model, row))
        return found

    def _one_teema(self, teema: Row, records: dict[str, list[Row]]) -> None:
        pk = teema["id"]
        reference = self.references[pk]
        folder = Folder(self.root, self.folders[pk], kept={REMOVED, EARLIER, FROM_ONENOTE})
        (self.root / folder.relative).mkdir(parents=True)

        files = self._documents(folder, reference, records)
        letter_ids = [row["letter_id"] for row in records["postipoisi_sidumised"]]
        letters = [
            self._letter(folder, letter, reference)
            for letter in PostipoissLetter.objects.filter(pk__in=letter_ids).order_by(
                "letter_date", "pk"
            )
        ]
        for letter in letters:
            files += letter["failid"]
        told = {item["kirje_id"] for item in files if item["liik"] == ARCHIVE}
        wanted = [row["binary_id"] for row in records["arhiivikirjade_seosed"]]
        wanted += [row["archive_binary_id"] for row in records["taustmaterjalid"]]
        files += self._archive_files(folder, [b for b in wanted if b and b not in told], reference)
        page_ids = [row["source_page_id"] for row in records["onenote_seosed"]]
        notes = [
            self._note(folder, source, reference, within=FROM_ONENOTE)
            for source in LegacySourcePage.objects.filter(pk__in=page_ids).order_by(
                "source_section", "page_order", "pk"
            )
        ]
        for note in notes:
            files += note["failid"]

        bundle = {
            "vorming": FORMAT_VERSION,
            "viide": reference,
            "teema": teema,
            "kirjed": records,
            "kirjad": letters,
            "onenote": notes,
            "failid": files,
        }
        self._write(f"{folder.relative}/teema.json", rows.to_json(bundle, indent=1))
        self._write(f"{folder.relative}/teema.html", pages.teema_page(bundle))
        self.teemad.append(
            {
                "viide": reference,
                "pealkiri": teema["title"],
                "vastutaja": teema.get("owner_nimi") or teema["former_owner_name"],
                "hetkeseis": teema.get("stage_nimi", ""),
                "avatud": teema["is_open"],
                "valdkond": pages.names(records["valdkonnad"], "policyarea_nimi"),
                "saatja": pages.names(records["saatjad"], "organisation_nimi"),
                "saabus": teema["received_date"],
                "arvamuse_tahtaeg": teema["response_deadline"],
                "suletud": timezone.localtime(teema["closed_at"]).date()
                if teema["closed_at"]
                else None,
                "arvamusi": len(records["arvamused"]),
                "faile": len({item["tee"] for item in files if item["tee"]}),
                "kaust": folder.relative,
                "id": pk,
            }
        )

    def _documents(
        self, folder: Folder, reference: str, records: dict[str, list[Row]]
    ) -> list[Row]:
        """The Teema's own files: those on its list first, then those taken off it."""
        documents = {row["id"]: row for row in records["dokumendid"]}

        def is_removed(version: Row) -> bool:
            return documents[version["document_id"]]["removed_at"] is not None

        result = []
        for row in sorted(records["dokumentide_versioonid"], key=is_removed):
            document = documents[row["document_id"]]
            removed = is_removed(row)
            earlier = document["current_version_id"] not in (None, row["id"])
            result.append(
                self._file(
                    folder,
                    name=row["original_filename"],
                    sha256=row["sha256"],
                    size=row["size_bytes"],
                    kind=DOCUMENT,
                    record="documents.DocumentVersion",
                    record_id=row["id"],
                    opener=self._stored(self.evidence, row["storage_key"]),
                    teema=reference,
                    within=REMOVED if removed else EARLIER if earlier else FILES,
                    removed=removed,
                    own_copy=not removed,
                    dokument_id=row["document_id"],
                    roll=document.get("role_nimi", ""),
                    saadud=row["acquired_at"],
                )
            )
        return result

    # -- archive letters ---------------------------------------------------

    def _archive_files(
        self,
        folder: Folder,
        binaries: Iterable[Any],
        reference: str = "",
        *,
        names: dict[Any, str] | None = None,
        within: str = FILES,
    ) -> list[Row]:
        ids = list(dict.fromkeys(binaries))
        if not ids:
            return []
        # Newest first, so the oldest name is the one that stays in the mapping.
        known = dict(
            OpinionArchiveItem.objects.filter(binary__in=ids)
            .order_by("-pk")
            .values_list("binary_id", "original_filename")
        )
        known.update(names or {})
        result = []
        for binary in OpinionArchiveBinary.objects.filter(pk__in=ids).order_by("pk"):
            self.placed_binaries.add(binary.pk)
            result.append(
                self._file(
                    folder,
                    name=known.get(binary.pk) or binary.sha256[:12],
                    sha256=binary.sha256,
                    size=binary.size_bytes,
                    kind=ARCHIVE,
                    record="legacy_import.OpinionArchiveBinary",
                    record_id=binary.pk,
                    opener=self._stored(self.evidence, binary.storage_key),
                    teema=reference,
                    within=within,
                )
            )
        return result

    def _letter(self, folder: Folder, letter: Any, reference: str = "") -> dict[str, Any]:
        attached = PostipoissLetterFile.objects.filter(letter=letter).order_by("ordinal", "pk")
        names = dict(attached.values_list("binary_id", "filename"))
        return {
            "kiri": self._row_of(letter),
            "failid": self._archive_files(folder, names, reference, names=names),
        }

    def _row_of(self, instance: Any) -> Row:
        model = type(instance)
        fields = catalogue.exported_fields(model)
        row = {field.attname: getattr(instance, field.attname) for field in fields}
        return self.names.spelled_out(model, row)

    # -- OneNote -----------------------------------------------------------

    def _note(
        self, folder: Folder, source: Any, reference: str = "", *, within: str = FILES
    ) -> dict[str, Any]:
        """One page and every file that stood on it.

        Most of them are already here as the Teema's documents. A file Juristid
        held back (a page several Teemad share) is copied too: from the evidence
        store when the same content is there for another Teema, otherwise from the
        sealed OneNote capture.
        """
        result = []
        for resource in LegacySourceResource.objects.filter(source_page=source).order_by(
            "source_block_ordinal", "pk"
        ):
            result.append(
                self._file(
                    folder,
                    name=resource.original_filename or f"fail-{resource.source_block_ordinal}",
                    sha256=resource.sha256,
                    size=resource.size_bytes,
                    kind=ONENOTE,
                    record="legacy_import.LegacySourceResource",
                    record_id=resource.pk,
                    opener=self._original(resource),
                    teema=reference,
                    within=within,
                    juristids=False,
                )
            )
        return {"leht": self._row_of(source), "failid": result}

    def _original(self, resource: Any) -> Opener:
        def opened() -> BinaryIO | None:
            keys = DocumentVersion.objects.filter(sha256=resource.sha256).order_by("pk")
            for key in keys.values_list("storage_key", flat=True)[:3]:
                stored = open_stored(self.evidence, key)
                if stored is not None:
                    return stored
            held = LegacySourceResourceImport.objects.filter(resource=resource)
            for row in held.select_related("import_batch", "resource__source_page"):
                try:
                    return open_original(resource, row)
                except OriginalUnavailable:
                    continue
            return None

        return opened

    # -- what belongs to no Teema ------------------------------------------

    def _loose_folder(self, parent: Folder, name: str) -> Folder:
        folder = Folder(self.root, parent.reserve(safe_name(name, limit=LOOSE_NAME_LIMIT)))
        (self.root / folder.relative).mkdir(parents=True)
        return folder

    def _letters_without_teema(self) -> None:
        self.say("Letters, pages and files that belong to no Teema")
        found = PostipoissLetter.objects.filter(pairing__matter__isnull=True)
        years: dict[int, Folder] = {}
        listed = []
        for letter in found.order_by("year", "letter_date", "pk").iterator(chunk_size=BATCH):
            year = years.setdefault(letter.year, Folder(self.root, f"teemata/kirjad/{letter.year}"))
            title = safe_name(letter.title, limit=FOLDER_TITLE_LIMIT, fallback="")
            folder = self._loose_folder(year, f"{letter.kirja_id} {title}")
            bundle = self._letter(folder, letter)
            self._write(f"{folder.relative}/kiri.json", rows.to_json(bundle, indent=1))
            self._write(
                f"{folder.relative}/kiri.html",
                pages.page(letter.title, (pages.letter_body(bundle),)),
            )
            self.overview.add(
                KIRJAD,
                (
                    letter.letter_date,
                    linked(f"{folder.relative}/kiri.html", letter.title or letter.kirja_id),
                    letter.recipient,
                ),
            )
            here = folder.relative.removeprefix("teemata/")
            listed.append(
                (
                    pages.day(letter.letter_date),
                    pages.file_link(f"{here}/kiri.html", letter.title or letter.kirja_id),
                    pages.text(letter.recipient),
                )
            )
        self._loose_list("Postipoisi kirjad", "kirjad", ("Kuupäev", "Pealkiri", "Saaja"), listed)

    def _pages_without_teema(self) -> None:
        parent = Folder(self.root, "teemata/onenote")
        listed = []
        for source in LegacySourcePage.objects.filter(matter_links__isnull=True).order_by("pk"):
            title = safe_name(source.title, limit=FOLDER_TITLE_LIMIT, fallback="leht")
            folder = self._loose_folder(parent, title)
            bundle = self._note(folder, source)
            self._write(f"{folder.relative}/leht.json", rows.to_json(bundle, indent=1))
            self._write(
                f"{folder.relative}/leht.html",
                pages.page(source.title, (pages.note_body(bundle),)),
            )
            self.overview.add(
                LEHED,
                (
                    source.source_section,
                    linked(f"{folder.relative}/leht.html", source.title or title),
                ),
            )
            here = folder.relative.removeprefix("teemata/")
            listed.append(
                (
                    pages.text(source.source_section),
                    pages.file_link(f"{here}/leht.html", source.title or title),
                )
            )
        self._loose_list("OneNote'i lehed", "onenote", ("Sektsioon", "Pealkiri"), listed)

    def _other_archive_files(self) -> None:
        folder = Folder(self.root, "teemata/arhiivifailid")
        every = OpinionArchiveBinary.objects.order_by("pk").values_list("pk", flat=True)
        rest = [pk for pk in every if pk not in self.placed_binaries]
        listed = []
        for batch in _batches(rest, rows.CHUNK):
            for item in self._archive_files(folder, batch, within=""):
                if item["tee"]:
                    path = f"arhiivifailid/{item['tee']}"
                    listed.append((pages.file_link(path, item["nimi"]),))
                    self.overview.add(ARHIIV, (linked(f"teemata/{path}", item["nimi"]),))
        self._loose_list("Arhiivifailid", "arhiivifailid", ("Fail",), listed)

    def _loose_files(self) -> None:
        """«Failid teemata» (docs/adr/0289): the originals of those tied to a Teema too."""
        folder = Folder(self.root, "teemata/failid-teemata")
        listed = []
        for file in LooseFile.objects.defer("body").order_by("pk").iterator(chunk_size=BATCH):
            item = self._file(
                folder,
                name=file.original_filename,
                sha256=file.sha256,
                size=file.size_bytes,
                kind=LOOSE,
                record="documents.LooseFile",
                record_id=file.pk,
                opener=self._stored(self.evidence, file.storage_key),
                within="",
            )
            if item["tee"]:
                path = f"failid-teemata/{item['tee']}"
                listed.append(
                    (
                        pages.day(file.document_date),
                        pages.file_link(path, item["nimi"]),
                        pages.text(file.source_folder),
                    )
                )
                self.overview.add(ARHIIV, (linked(f"teemata/{path}", item["nimi"]),))
        self._loose_list("Failid teemata", "failid-teemata", ("Kuupäev", "Fail", "Kaust"), listed)

    def _loose_list(
        self, name: str, slug: str, headings: Sequence[str], listed: Sequence[Sequence[str]]
    ) -> None:
        path = f"teemata/{slug}.html"
        heading = f"<h1>{pages.text(name)}</h1>"
        self._write(path, pages.page(name, (heading, pages.table(headings, listed))))
        self.loose.append((path, name, len(listed)))

    # -- the lists and the report ------------------------------------------

    def _listing(self) -> None:
        listing = _Table(self.root / "teemad.csv", TEEMA_COLUMNS)
        for row in self.teemad:
            listing.add(row)
        listing.close()
        for row in sorted(self.teemad, key=lambda row: row["kaust"]):
            self.overview.teema(row)
        self.overview.save(self.root)
        # Newest first on the page, as the register reads.
        newest = list(reversed(self.teemad))
        self._write("index.html", pages.index_page(newest, when=self.now, loose=self.loose))

    def _outcome(self, report: Report) -> dict[str, Any]:
        return {
            "vorming": FORMAT_VERSION,
            "koostatud": self.now,
            "terviklik": report.complete,
            "vordlused": report.as_rows(),
            "probleemid": report.problems,
            "puuduvaid_faile": self.missing.count,
            "teadlikult_valja_jaetud": {
                model._meta.label: {
                    "pohjus": catalogue.LEFT_OUT[model._meta.label],
                    "ridu": model._base_manager.count(),
                }
                for model in catalogue.all_models()
                if model._meta.label in catalogue.LEFT_OUT
            },
        }

    def _read_me(self, report: Report) -> str:
        counts = "\n".join(
            f"  {item['mis']}: andmebaasis {item['andmebaasis']}, ekspordis {item['ekspordis']}"
            for item in report.as_rows()
            if item["pohiline"]
        )
        left_out = "\n".join(f"  - {why}" for why in dict.fromkeys(catalogue.LEFT_OUT.values()))
        state = "kõik on olemas" if report.complete else "MIDAGI ON PUUDU, vaata kontroll.json"
        return f"""Juristidi eksport, {pages.day(self.now)}

Kaustas on Juristidi teemad, kirjad ja failid. Lugemiseks ei ole Juristidi vaja.
Siin on ka piiratud ja konfidentsiaalne sisu: hoia kausta nii, nagu hoiad Juristidi.

Kust alustada
  Juristid.xlsx   Exceli ülevaade: teemad, failid ja see, mis ei kuulu ühegi teema juurde;
                  lingid avavad lehe või faili
  index.html      kõigi teemade loend; ava brauseris
  teemad.csv      sama loend Excelile
  teemad/         iga teema oma kaustas: teema.html (loetav), teema.json (sama masinale),
                  failid/ (failid oma nimedega)
  teemata/        kirjad, OneNote'i lehed ja failid, mis ei kuulu ühegi teema juurde
  failid.csv      iga fail: kus see on, mis teema juures, suurus ja kontrollsumma
  puudu.csv       failid, mida ei saanud kaasa panna, ja põhjus
  andmed/         kõik andmetabelid ridadena (JSON Lines); väljad seletab kirjeldus.json
  kontroll.json   ekspordi võrdlus andmebaasiga
  VORMING.txt     kuidas andmed on üles ehitatud, kui need tahetakse mujale laadida
  {parts.CHECKSUMS}  iga faili kontrollsumma (SHA-256)

{texts.DELETED_TEEMAD}

Teema juurest eemaldatud failid on kaustas failid/eemaldatud. Eemaldatud kirjed on
failis teema.json, väljaga removed_at.

Kontroll: {state}
{counts}
  Faile, mida ei saanud kaasa panna: {self.missing.count}

Teadlikult välja jäetud
{left_out}
"""
