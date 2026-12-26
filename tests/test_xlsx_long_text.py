"""A text longer than one Excel cell is cut where the reader can see it."""

from __future__ import annotations

import io

import openpyxl

from app.core.xlsx_safety import CELL_LIMIT, Column, SheetWriter, new_workbook, workbook_bytes


def _written(text: str) -> str:
    workbook = new_workbook()
    writer = SheetWriter(workbook, "Leht", [Column("A")])
    writer.append([text])
    writer.finish()
    sheet = openpyxl.load_workbook(io.BytesIO(workbook_bytes(workbook)))["Leht"]
    return str(sheet["A2"].value)


def test_a_cut_text_ends_with_a_mark_and_a_whole_one_does_not() -> None:
    cut = _written("a" * (CELL_LIMIT + 5))
    assert len(cut) == CELL_LIMIT
    assert cut == "a" * (CELL_LIMIT - 1) + "…"
    assert _written("a" * CELL_LIMIT) == "a" * CELL_LIMIT
