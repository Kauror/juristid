"""Reading the workbook: structure, cells, dates and hyperlinks.

Every test here runs against a synthetic workbook generated in a temp directory.
No database is touched, which is also the point — the offline inspector has to
work on a machine that has none.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from app.legacy_import.contracts import contract_for_year
from app.legacy_import.dates import (
    RULE_BLANK,
    RULE_NATIVE,
    RULE_SERIAL_STRING,
    RULE_UNPARSED,
    parse_date,
)
from app.legacy_import.parser import RegisterWorkbook, serialize_cell_value
from tests.synthetic_register import (
    ONENOTE_LINK,
    Row,
    Sheet,
    era_corpus,
    write_workbook,
)


@pytest.fixture
def corpus(tmp_path: Path) -> Path:
    return write_workbook(tmp_path / "synthetic.xlsx", era_corpus())


# -- dates -----------------------------------------------------------------


def test_a_real_date_cell_reads_as_itself() -> None:
    parsed = parse_date(dt.datetime(2026, 1, 15))
    assert parsed.value == dt.date(2026, 1, 15)
    assert parsed.rule == RULE_NATIVE


def test_an_excel_serial_typed_as_text_is_still_a_date() -> None:
    """The most common historical anomaly in the pre-2020 sheets."""
    # 40544 is 2011-01-01 on Excel's 1900 system, so 40543 is New Year's Eve.
    parsed = parse_date("40543")
    assert parsed.value == dt.date(2010, 12, 31)
    assert parsed.rule == RULE_SERIAL_STRING
    assert parsed.raw == "40543", "the raw value survives the interpretation"


def test_a_blank_cell_is_blank_and_never_the_epoch() -> None:
    parsed = parse_date(None)
    assert parsed.value is None
    assert parsed.rule == RULE_BLANK
    assert not parsed.failed, "an absent date is not a failed date"


def test_an_unreadable_value_fails_loudly_rather_than_guessing() -> None:
    parsed = parse_date("mitte kuupäev")
    assert parsed.value is None
    assert parsed.rule == RULE_UNPARSED
    assert parsed.failed


def test_an_impossible_calendar_date_is_not_repaired() -> None:
    parsed = parse_date("31.02.2019")
    assert parsed.value is None
    assert parsed.failed


def test_a_bare_number_outside_the_plausible_range_is_not_a_date() -> None:
    assert parse_date("12").failed or parse_date("12").value is None
    assert parse_date(999999).value is None


# -- serialization ---------------------------------------------------------


def test_cell_serialization_is_deterministic_and_does_not_strip() -> None:
    assert serialize_cell_value(None) == ""
    assert serialize_cell_value("  padded  ") == "  padded  "
    assert serialize_cell_value(dt.datetime(2026, 1, 2, 3, 4)) == "2026-01-02 03:04:00"
    assert serialize_cell_value(dt.date(2026, 1, 2)) == "2026-01-02"
    assert serialize_cell_value(7) == "7"
    assert serialize_cell_value(True) == "true"


# -- workbook structure ----------------------------------------------------


def test_inventory_finds_every_year_sheet_and_its_contract(corpus: Path) -> None:
    with RegisterWorkbook(corpus) as workbook:
        inventory = workbook.inventory()
    assert inventory.sha256 and len(inventory.sha256) == 64
    assert not inventory.sheets_without_contract
    years = sorted(sheet.year for sheet in inventory.year_sheets if sheet.year)
    assert years == [2011, 2017, 2018, 2020, 2021, 2022, 2023, 2024, 2025, 2026]


def test_headers_match_every_contract(corpus: Path) -> None:
    with RegisterWorkbook(corpus) as workbook:
        inventory = workbook.inventory()
    for sheet in inventory.year_sheets:
        assert not sheet.header_findings, f"{sheet.name}: {sheet.header_findings}"


def test_a_shifted_header_is_a_finding_not_a_guess(tmp_path: Path) -> None:
    """The contract fails closed. Importing a year one column to the left is
    the failure mode that produces confident, wrong history."""
    path = write_workbook(tmp_path / "shifted.xlsx", [Sheet(2026, [Row(reference="2026_1")])])

    from openpyxl import load_workbook

    workbook = load_workbook(path)
    workbook["2026"].cell(row=1, column=7).value = "KELLELT"  # 2026 must say KELLELE
    workbook.save(path)
    workbook.close()

    with RegisterWorkbook(path) as opened:
        inventory = opened.inventory()
    findings = next(s for s in inventory.year_sheets if s.name == "2026").header_findings
    assert findings
    assert "KELLELE" in findings[0].describe()


def test_a_column_after_the_contracts_last_one_is_not_a_mismatch(tmp_path: Path) -> None:
    """It shifts nothing, so it is a finding to print and not a drifted sheet."""
    path = write_workbook(tmp_path / "wider.xlsx", [Sheet(2026, [Row(reference="2026_1")])])

    from openpyxl import load_workbook

    workbook = load_workbook(path)
    sheet = workbook["2026"]
    sheet.cell(row=1, column=(sheet.max_column or 0) + 1).value = "MÄRKUSED"
    workbook.save(path)
    workbook.close()

    contract = contract_for_year(2026)
    assert contract is not None
    with RegisterWorkbook(path) as opened:
        inventory = opened.inventory()
        assert opened.header_mismatches(contract) == []
    findings = next(s for s in inventory.year_sheets if s.name == "2026").header_findings
    assert any("leping ei kirjelda" in finding.describe() for finding in findings)


def test_the_2021_title_row_does_not_become_a_matter(tmp_path: Path) -> None:
    path = write_workbook(
        tmp_path / "y2021.xlsx",
        [Sheet(2021, [Row(reference="2021_1", title="Sünteetiline teema", owner="Kadri")])],
    )
    contract = contract_for_year(2021)
    assert contract is not None
    with RegisterWorkbook(path) as workbook:
        rows = [row for row in workbook.rows(contract) if not row.is_blank]
    assert [row.text("A") for row in rows] == ["2021_1"]


def test_a_hyperlink_on_the_title_cell_is_preserved_exactly(corpus: Path) -> None:
    contract = contract_for_year(2026)
    assert contract is not None
    with RegisterWorkbook(corpus) as workbook:
        rows = workbook.rows(contract)
    linked = next(row for row in rows if row.text("A") == "2026_1")
    assert list(linked.hyperlinks().values()) == [ONENOTE_LINK]


def test_the_raw_row_is_kept_whole(corpus: Path) -> None:
    contract = contract_for_year(2026)
    assert contract is not None
    with RegisterWorkbook(corpus) as workbook:
        rows = workbook.rows(contract)
    raw = next(row for row in rows if row.text("A") == "2026_1").raw_mapping()
    assert raw["A"] == "2026_1"
    assert raw["C"] == "seadus"
    assert set(raw) >= set("ABCDEFGHIJKL")
