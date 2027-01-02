"""Filling a «Muud tööd» page from a folder and a list, and taking that back (docs/adr/0290).

The list is a CSV (UTF-8, comma or semicolon) with the headings `aasta`, `kuupäev`,
`tegevus`, `fail` and `link`, one line per file. Lines after each other with the same year,
day and words are one row of the page. An empty `aasta` is «Kõik aastad»; a line without a
file is a row with its words or link only. `fail` is a path inside the folder.

The import is one transaction and refuses the whole list when any line of it is wrong, so a
dry run that reads «OK» on every line is what an applied one does. Every row and year it
writes carries the batch's name in its audit event, and the undo finds them by that name. A
row a person has changed since is theirs, and stays.
"""

from __future__ import annotations

import csv
import hashlib
from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from django.core.files import File
from django.db import transaction

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.core.dates import read_flexible_date
from app.core.errors import DomainError
from app.documents.models import Document
from app.documents.services import read_uploads
from app.matters.models import Matter
from app.matters.service_support import normalize_entry_url
from app.other_work import services
from app.other_work.models import OtherWorkRow, OtherWorkYear

COLUMNS = ("aasta", "kuupäev", "tegevus", "fail", "link")

OK = "OK"
REFUSED = "VIGA"
REMOVED = "EEMALDATUD"
KEPT = "JÄI ALLES"


class ImportRefused(DomainError):
    """Nothing was written; the message says why."""


@dataclass
class Line:
    number: int
    year: str
    day: date | None
    text: str
    file: str
    link: str
    outcome: str = OK
    note: str = ""
    sha256: str = ""
    size: int = 0


@dataclass
class PlannedRow:
    year: str
    day: date | None
    text: str
    lines: list[Line] = field(default_factory=list)

    @property
    def link(self) -> str:
        return next((line.link for line in self.lines if line.link), "")

    @property
    def files(self) -> list[Line]:
        return [line for line in self.lines if line.file]


@dataclass
class ImportPlan:
    title: str
    batch: str
    #: The page the rows go on, or ``None`` when the import makes it.
    work: Matter | None
    lines: list[Line]
    rows: list[PlannedRow]
    #: Files of the folder no line names.
    unlisted: list[str]

    @property
    def refused(self) -> list[Line]:
        return [line for line in self.lines if line.outcome == REFUSED]

    @property
    def new_years(self) -> list[str]:
        known = set()
        if self.work is not None:
            known = set(
                OtherWorkYear.objects.filter(matter=self.work).values_list("label", flat=True)
            )
        return sorted({row.year for row in self.rows if row.year} - known)


# -- reading ---------------------------------------------------------------------------


def read_list(path: Path) -> list[Line]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        heading = handle.readline()
        handle.seek(0)
        reader = csv.DictReader(handle, delimiter=";" if ";" in heading else ",")
        missing = [name for name in COLUMNS if name not in (reader.fieldnames or [])]
        if missing:
            raise ImportRefused(f"The list has no column {', '.join(missing)}.")
        return [_line(number, record) for number, record in enumerate(reader, start=2)]


def _line(number: int, record: dict[str, Any]) -> Line:
    cells = {name: (record.get(name) or "").strip() for name in COLUMNS}
    day = read_flexible_date(cells["kuupäev"])
    line = Line(
        number=number,
        year=" ".join(cells["aasta"].split()),
        day=day.value,
        text=cells["tegevus"],
        file=cells["fail"],
        link=cells["link"],
    )
    if day.invalid:
        _refuse(line, f"not a date: {cells['kuupäev']}")
    elif not (line.text or line.file or line.link):
        _refuse(line, "an empty line")
    return line


def _refuse(line: Line, why: str) -> None:
    line.outcome = REFUSED
    line.note = f"{line.note}; {why}" if line.note else why


def _rows_of(lines: list[Line]) -> list[PlannedRow]:
    rows: list[PlannedRow] = []
    for line in lines:
        last = rows[-1] if rows else None
        if last is None or (last.year, last.day, last.text) != (line.year, line.day, line.text):
            last = PlannedRow(line.year, line.day, line.text)
            rows.append(last)
        elif line.link and last.link and line.link != last.link:
            _refuse(line, "a second link on one row")
        last.lines.append(line)
    return rows


def _inside(folder: Path, name: str) -> Path | None:
    path = (folder / name).resolve()
    return path if path.is_relative_to(folder) and path.is_file() else None


def _opened(stack: ExitStack, folder: Path, row: PlannedRow) -> Iterator[File]:
    for line in row.files:
        path = _inside(folder, line.file)
        if path is None:
            raise ImportRefused(f"Line {line.number}: no such file in the folder: {line.file}")
        yield File(stack.enter_context(path.open("rb")), name=path.name)


def plan_import(*, folder: Path, listing: Path, title: str, batch: str) -> ImportPlan:
    """Read everything and write nothing."""
    folder = folder.resolve()
    title = " ".join(title.split())
    if not title or not batch.strip():
        raise ImportRefused("The page's title and the batch's name are both needed.")
    if _rows_written_by(batch).exists():
        raise ImportRefused(f"The batch «{batch}» is already on a page. Undo it first.")
    found = list(Matter.with_other_work.other_work().filter(title__iexact=title)[:2])
    if len(found) > 1:
        raise ImportRefused(f"There are several pages called «{title}».")
    work = found[0] if found else None
    if work is not None and not work.is_open:
        raise ImportRefused(f"«{title}» has ended. Reopen it first.")

    lines = read_list(listing)
    if not lines:
        raise ImportRefused("The list is empty.")
    rows = _rows_of(lines)
    for row in rows:
        _check_row(folder, row)
    listed = {_inside(folder, line.file) for line in lines if line.file}
    own = listing.resolve()
    unlisted = sorted(
        str(path.relative_to(folder))
        for path in folder.rglob("*")
        if path.is_file() and path.resolve() not in listed and path.resolve() != own
    )
    return ImportPlan(title, batch, work, lines, rows, unlisted)


def _check_row(folder: Path, row: PlannedRow) -> None:
    """The refusals the page itself would give, each on its own line of the report."""
    try:
        services.clean_row(row.text, "")
        if row.year:
            services.clean_label(row.year)
    except DomainError as error:
        _refuse(row.lines[0], str(error))
    seen: dict[str, int] = {}
    for line in row.lines:
        try:
            normalize_entry_url(line.link)
        except DomainError as error:
            _refuse(line, str(error))
        if not line.file:
            continue
        path = _inside(folder, line.file)
        if path is None:
            _refuse(line, "no such file in the folder")
            continue
        line.size = path.stat().st_size
        with path.open("rb") as handle:
            line.sha256 = hashlib.file_digest(handle, "sha256").hexdigest()
            try:
                read_uploads([File(handle, name=path.name)])
            except DomainError as error:
                _refuse(line, str(error))
        if line.sha256 in seen:
            _refuse(line, f"the same file as line {seen[line.sha256]}, on the same row")
        seen[line.sha256] = line.number


# -- writing ---------------------------------------------------------------------------


@transaction.atomic
def apply_import(plan: ImportPlan, *, folder: Path, owner: Any) -> Matter:
    if plan.refused:
        raise ImportRefused(f"{len(plan.refused)} lines are wrong; nothing was written.")
    provenance = {"import_batch": plan.batch}
    work = plan.work or services.create_work(
        title=plan.title, owner=owner, actor=None, provenance=provenance
    )
    years = {year.label: year for year in OtherWorkYear.objects.filter(matter=work)}
    for row in plan.rows:
        if row.year and row.year not in years:
            years[row.year] = services.add_year(
                work=work, label=row.year, actor=None, provenance=provenance
            )
        with ExitStack() as stack:
            services.add_row(
                work=work,
                year=years.get(row.year),
                happened_on=row.day,
                text=row.text,
                url=row.link,
                uploads=list(_opened(stack, folder.resolve(), row)),
                actor=None,
                provenance=provenance,
                source_identifier=plan.batch,
            )
    return work


# -- taking it back --------------------------------------------------------------------


def _written_by(batch: str, event_type: str) -> Any:
    return ChangeEvent.objects.filter(
        event_type=event_type, payload__import_batch=batch, object_id__isnull=False
    ).values("object_id")


def _rows_written_by(batch: str) -> Any:
    return OtherWorkRow.objects.filter(
        pk__in=_written_by(batch, ChangeEventType.OTHER_WORK_ROW_ADDED)
    ).select_related("matter", "year")


@dataclass
class UndoLine:
    row: OtherWorkRow
    files: list[str]
    outcome: str
    note: str = ""


def plan_undo(batch: str) -> list[UndoLine]:
    lines = []
    for row in _rows_written_by(batch).order_by("matter", "happened_on", "created_at"):
        documents = list(
            Document.objects.filter(other_work_file__row=row, removed_at__isnull=True)
            .select_related("current_version")
            .prefetch_related("versions")
        )
        changed = ChangeEvent.objects.filter(
            event_type=ChangeEventType.OTHER_WORK_ROW_CHANGED, object_id=row.pk
        ).exists() or any(len(document.versions.all()) > 1 for document in documents)
        note = "a person has changed it since" if changed else ""
        if not row.matter.is_open:
            note = "the page has ended"
        lines.append(
            UndoLine(
                row,
                [document.title for document in documents],
                KEPT if note else REMOVED,
                note,
            )
        )
    return lines


@transaction.atomic
def undo_import(batch: str) -> list[UndoLine]:
    """Take the batch's untouched rows and files off, then the years it left empty.

    The page stays, also one the import made: deleting a page for good is a person's act.
    """
    lines = plan_undo(batch)
    provenance = {"import_batch_undone": batch}
    for line in lines:
        if line.outcome == REMOVED:
            services.remove_row(row=line.row, actor=None, provenance=provenance)
    for year in OtherWorkYear.objects.filter(
        pk__in=_written_by(batch, ChangeEventType.OTHER_WORK_YEAR_ADDED),
        rows__isnull=True,
        matter__is_open=True,
    ):
        services.remove_year(year=year, actor=None)
    return lines
