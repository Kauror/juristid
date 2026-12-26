"""The Teemad download names the status it was narrowed to, chosen or default."""

from __future__ import annotations

import io

import openpyxl
import pytest
from django.urls import reverse

from tests import factories

pytestmark = pytest.mark.django_db

TABLE = reverse("matters:export_table")


def _conditions(response) -> str:
    book = openpyxl.load_workbook(io.BytesIO(response.content))
    lines = [str(row[0].value) for row in book["Teave"].iter_rows()]
    return next(line for line in lines if line.startswith("Tingimused: "))


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ({}, "Tingimused: Olek: Avatud"),
        ({"olek": "avatud"}, "Tingimused: Olek: Avatud"),
        ({"olek": "suletud"}, "Tingimused: Olek: Suletud"),
        ({"olek": "koik"}, "Tingimused: filtreid ei ole."),
        ({"q": "seadus"}, "Tingimused: Olek: Avatud; Otsing: seadus"),
    ],
)
def test_the_file_says_which_status_it_holds(client, specialist, address, expected) -> None:
    factories.MatterFactory(title="Pakendiseadus")
    client.force_login(specialist)

    assert _conditions(client.get(TABLE, address)) == expected


def test_the_ticked_rows_download_says_it_too(client, specialist) -> None:
    matter = factories.MatterFactory(title="Pakendiseadus")
    client.force_login(specialist)

    response = client.post(TABLE, {"paring": "olek=avatud", "teemad": [str(matter.pk)]})

    assert _conditions(response) == "Tingimused: Olek: Avatud"
