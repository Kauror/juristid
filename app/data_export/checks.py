"""Is it all there? Asked of the finished folder and of the database, separately.

Nothing here trusts what the exporter believes it wrote: lines are counted in the
files, Teemad in the folders, and every copied file is read again from the disk
and hashed. The other side of each comparison is a `COUNT(*)` in the database.
"""

from __future__ import annotations

import csv
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.apps import apps
from openpyxl import load_workbook

from app.data_export import catalogue
from app.data_export.files import LOCKED, sha256_of
from app.data_export.workbook import FAILID, WORKBOOK
from app.documents.file_scan import locked_contents

#: The files that must each be accounted for, by the model that holds them.
HELD_FILES = (
    ("Dokumentide failid", "documents.DocumentVersion"),
    ("Arhiivikirjade failid", "legacy_import.OpinionArchiveBinary"),
    ("Failid teemata", "documents.LooseFile"),
    ("OneNote'i lehtede failid", "legacy_import.LegacySourceResource"),
)
#: Listed from the pages, not held by Juristid as its own: a few were never taken
#: over. One that is absent is a line in `puudu.csv`, not a failed export.
LISTED_ONLY = "legacy_import.LegacySourceResource"

ONENOTE_XML_HOLDERS = ("legacy_import.LegacySourcePage", "legacy_import.OneNotePageRevision")


@dataclass
class Report:
    comparisons: list[tuple[str, int, int, bool]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def compare(self, what: str, in_database: int, in_export: int, *, main: bool = False) -> None:
        self.comparisons.append((what, in_database, in_export, main))
        if in_database != in_export:
            self.problems.append(f"{what}: andmebaasis {in_database}, ekspordis {in_export}")

    @property
    def complete(self) -> bool:
        return not self.problems

    def as_rows(self) -> list[dict[str, Any]]:
        return [
            {"mis": what, "andmebaasis": there, "ekspordis": here, "pohiline": main}
            for what, there, here, main in self.comparisons
        ]


def _rows_of(label: str) -> Any:
    return apps.get_model(label)._base_manager.all()


def check_folder(root: Path) -> Report:
    report = Report()
    _teemad(root, report)
    _files(root, report)
    for model in catalogue.exported_models():
        path = root / "andmed" / f"{model._meta.label}.jsonl"
        with path.open("rb") as handle:
            lines = sum(1 for _ in handle)
        report.compare(f"tabel {model._meta.label}", model._base_manager.count(), lines)
    for label in catalogue.undecided_models():
        report.problems.append(f"tabel {label}: otsustamata, kas see läheb eksporti")
    return report


def _teemad(root: Path, report: Report) -> None:
    """Every Teema once, and every record of every kind in some Teema's file."""
    seen: set[str] = set()
    records: Counter[str] = Counter()
    letters = notes = 0
    for path in root.glob("teemad/*/*/teema.json"):
        with path.open(encoding="utf-8") as handle:
            bundle = json.load(handle)
        seen.add(bundle["teema"]["id"])
        for key, found in bundle["kirjed"].items():
            records[key] += len(found)
        letters += len(bundle["kirjad"])
        notes += len(bundle["onenote"])
        if not path.with_name("teema.html").is_file():
            report.problems.append(f"teema.html puudub: {path.parent.name}")

    # Not the permanently deleted ones: of those only rows in the tables are left.
    live = _rows_of("matters.Matter").filter(deleted_at__isnull=True)
    ids = {str(pk) for pk in live.values_list("pk", flat=True)}
    report.compare("Teemad", len(ids), len(seen), main=True)
    if seen != ids:
        report.problems.append("Teemad ekspordis ei ole samad, mis andmebaasis")
    for group in catalogue.TEEMA_GROUPS:
        expected = sum(
            _rows_of(group.model_label).filter(**{f"{path}__in": live}).count()
            for path in group.paths
        )
        report.compare(f"teemade kirjed: {group.key}", expected, records[group.key])

    letters += sum(1 for _ in root.glob("teemata/kirjad/*/*/kiri.json"))
    report.compare(
        "Postipoisi kirjad",
        _rows_of("legacy_import.PostipoissLetter").count(),
        letters,
        main=True,
    )
    # A page two Teemad share is in both, so what is counted is the links.
    links = _rows_of("legacy_import.MatterSourcePage").count()
    pages = _rows_of("legacy_import.LegacySourcePage")
    alone = pages.filter(matter_links__isnull=True).count()
    notes += sum(1 for _ in root.glob("teemata/onenote/*/leht.json"))
    report.compare("OneNote'i lehed teemade juures ja teemata", links + alone, notes)


def _files(root: Path, report: Report) -> None:
    """Every held file has a line, every line's file is on the disk and is that file."""
    told: dict[str, set[str]] = {}
    present: dict[str, set[str]] = {}
    #: Left out because the virus check holds them, by the database's word as well.
    held_back: dict[str, set[str]] = {}
    locked = locked_contents()
    expected: dict[str, str] = {}
    rows_told = 0
    with (root / "failid.csv").open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle, delimiter=";"):
            rows_told += 1
            told.setdefault(row["kirje"], set()).add(row["kirje_id"])
            if not row["markus"]:
                present.setdefault(row["kirje"], set()).add(row["kirje_id"])
                expected[row["tee"]] = row["sha256"]
            elif row["markus"] == LOCKED and row["sha256"] in locked:
                held_back.setdefault(row["kirje"], set()).add(row["kirje_id"])

    for name, label in HELD_FILES:
        ids = {str(pk) for pk in _rows_of(label).values_list("pk", flat=True)}
        untold = len(ids - told.get(label, set()))
        if untold:
            report.problems.append(f"{name}: {untold} faili kohta ei ole rida failis failid.csv")
        here = len(ids & present.get(label, set()))
        if label == LISTED_ONLY:
            report.comparisons.append((name, len(ids), here, True))
        else:
            left_out = len(ids & held_back.get(label, set()))
            report.compare(name, len(ids) - left_out, here, main=True)
            if left_out:
                what = f"{name}, lukus viirusekontrolli järel"
                report.comparisons.append((what, left_out, 0, True))
    for label in ONENOTE_XML_HOLDERS:
        held = _rows_of(label).exclude(source_xml_storage_key="").count()
        report.compare(f"OneNote'i algkujud: {label}", held, len(present.get(label, set())))

    listed = load_workbook(root / WORKBOOK, read_only=True)
    lines = sum(1 for _ in listed[FAILID].rows) - 1
    listed.close()
    report.compare("Exceli failid ja failid.csv", rows_told, lines)

    for path, sha256 in expected.items():
        target = root / path
        if not target.is_file():
            report.problems.append(f"fail puudub kettalt: {path}")
        elif sha256 and sha256_of(target) != sha256:
            report.problems.append(f"faili sisu on vale: {path}")
