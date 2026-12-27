"""A sheet stops adding links at Excel's limit; every row is still written."""

from __future__ import annotations

import io

from openpyxl import load_workbook

from app.core import xlsx_safety
from app.core.xlsx_safety import Column, Link, SheetWriter, new_workbook, workbook_bytes


def test_a_row_past_the_limit_keeps_its_text_without_a_link(monkeypatch):
    assert xlsx_safety.LINK_LIMIT == 65_530
    monkeypatch.setattr(xlsx_safety, "LINK_LIMIT", 3)
    workbook = new_workbook()
    first = SheetWriter(workbook, "Failid", [Column("Fail"), Column("Teema")])
    for n in range(3):
        first.append([Link(f"f{n}.pdf", f"fail {n}"), Link(f"t{n}.html", f"=teema {n}")])
    other = SheetWriter(workbook, "Teemad", [Column("Teema")])
    other.append([Link("t.html", "teema")])

    book = load_workbook(io.BytesIO(workbook_bytes(workbook)))

    rows = list(book["Failid"].iter_rows(min_row=2))
    assert [[c.value for c in row] for row in rows] == [
        [f"fail {n}", f"=teema {n}"] for n in range(3)
    ]
    linked = [c.hyperlink.target if c.hyperlink else None for row in rows for c in row]
    assert linked == ["f0.pdf", "t0.html", "f1.pdf", None, None, None]
    assert all(c.data_type == "s" for row in rows for c in row)
    # The limit is each sheet's own.
    assert book["Teemad"]["A2"].hyperlink.target == "t.html"
