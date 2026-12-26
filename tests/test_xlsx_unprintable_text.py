"""Text an Excel file cannot hold never stops the file from being written."""

from __future__ import annotations

import io

import openpyxl
import pytest
from django.urls import reverse

from app.core.xlsx_safety import Column, SheetWriter, new_workbook, workbook_bytes
from tests import factories


@pytest.mark.parametrize("character", ["\ufffe", "\uffff", "\x0b", "\ud800"])
def test_a_character_outside_xml_becomes_a_space(character) -> None:
    workbook = new_workbook()
    writer = SheetWriter(workbook, "Leht", [Column("A")])
    writer.append([f"Pakendi{character}seadus"])
    writer.finish()

    sheet = openpyxl.load_workbook(io.BytesIO(workbook_bytes(workbook)))["Leht"]

    assert sheet["A2"].value == "Pakendi seadus"


@pytest.mark.django_db
def test_the_register_download_survives_such_a_title(client, specialist) -> None:
    factories.MatterFactory(title="Pakendi\uffffseadus")
    client.force_login(specialist)

    response = client.get(reverse("matters:export_table"))

    assert response.status_code == 200
    sheet = openpyxl.load_workbook(io.BytesIO(response.content))["Teemad"]
    assert "Pakendi seadus" in [row[0].value for row in sheet.iter_rows(min_row=2)]
