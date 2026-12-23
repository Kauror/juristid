"""`Juristid.xlsx`: the export's lists in one Excel file, with links that work beside it.

Every link is relative to the workbook, so it holds wherever the folder is put.
A link is written the way Excel writes its own: letters as they are, and only
what an address cannot hold escaped.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.core.xlsx_safety import Column, Link, SheetWriter, new_workbook

WORKBOOK = "Juristid.xlsx"

_ESCAPED = str.maketrans({"%": "%25", "#": "%23", "?": "%3F", " ": "%20"})

Row = dict[str, Any]

TEEMAD = "Teemad"
FAILID = "Failid"
KIRJAD = "Teemata kirjad"
LEHED = "Teemata OneNote"
ARHIIV = "Teemata failid"
PUUDU = "Puudu"

SHEETS: dict[str, tuple[Column, ...]] = {
    TEEMAD: (
        Column("Viide", 12),
        Column("Pealkiri", 70),
        Column("Vastutaja", 22),
        Column("Hetkeseis", 26),
        Column("Avatud", 9),
        Column("Valdkond", 28),
        Column("Saatja", 30),
        Column("Saabus", 12),
        Column("Arvamuse tähtaeg", 17),
        Column("Suletud", 12),
        Column("Arvamusi", 10),
        Column("Faile", 8),
    ),
    FAILID: (
        Column("Teema", 12),
        Column("Fail", 60),
        Column("Liik", 18),
        Column("Eemaldatud", 12),
        Column("Suurus (baiti)", 15),
        Column("Asukoht", 90),
    ),
    KIRJAD: (Column("Kuupäev", 12), Column("Pealkiri", 70), Column("Saaja", 40)),
    LEHED: (Column("Sektsioon", 30), Column("Pealkiri", 70)),
    ARHIIV: (Column("Fail", 90),),
    PUUDU: (Column("Teema", 12), Column("Fail", 60), Column("Liik", 18), Column("Põhjus", 60)),
}


def linked(path: str, label: Any) -> Link | str:
    """`label`, opening `path` (from the workbook's folder) when there is one."""
    text = str(label or path)
    return Link(path.translate(_ESCAPED), text) if path else text


class Overview:
    """The workbook while the export runs. Rows go to disk as they come."""

    def __init__(self) -> None:
        self._workbook = new_workbook()
        self._sheets = {
            title: SheetWriter(self._workbook, title, columns) for title, columns in SHEETS.items()
        }

    def add(self, sheet: str, values: Sequence[Any]) -> None:
        self._sheets[sheet].append(values)

    def teema(self, row: Row) -> None:
        page = f"{row['kaust']}/teema.html"
        self.add(
            TEEMAD,
            (
                linked(page, row["viide"]),
                linked(page, row["pealkiri"]),
                *(row[name] for name in ("vastutaja", "hetkeseis", "avatud", "valdkond", "saatja")),
                row["saabus"],
                row["arvamuse_tahtaeg"],
                row["suletud"],
                row["arvamusi"],
                row["faile"],
            ),
        )

    def file(self, entry: Row) -> None:
        self.add(
            FAILID,
            (
                entry["teema"],
                linked(entry["tee"], entry["nimi"]),
                entry["liik"],
                entry["eemaldatud"],
                entry["suurus"],
                entry["tee"],
            ),
        )

    def missing(self, entry: Row) -> None:
        self.add(PUUDU, (entry["teema"], entry["nimi"], entry["liik"], entry["markus"]))

    def save(self, folder: Path) -> None:
        for sheet in self._sheets.values():
            sheet.finish()
        self._workbook.save(folder / WORKBOOK)
