"""«Olek» of an archive record says open or closed, on the page and in Excel."""

from __future__ import annotations

import datetime as dt

import pytest

from app.matters.enums import MatterOrigin, RecordMode
from app.workflow.enums import Disposition
from tests import factories
from tests.test_register_columns_and_exports import REGISTER, TABLE, _book

pytestmark = pytest.mark.django_db

ASKED = {"olek": "koik", "veerud": "olek"}


def _world() -> dict[str, str]:
    archive = {"record_mode": RecordMode.ARCHIVE, "origin": MatterOrigin.LEGACY_IMPORT}
    # 22.30 UTC is already the next day in Tallinn.
    closed = {
        "is_open": False,
        "disposition": Disposition.COMPLETED,
        "closed_at": dt.datetime(2020, 4, 2, 22, 30, tzinfo=dt.UTC),
    }
    factories.MatterFactory(title="Esimene", **archive)
    factories.MatterFactory(title="Teine", **archive, **closed)
    factories.MatterFactory(title="Kolmas", **archive, is_open=False)
    factories.MatterFactory(title="Neljas")
    factories.MatterFactory(title="Viies", **closed)
    return {
        "Esimene": "Arhiiv, avatud",
        "Teine": "Arhiiv, suletud 3.4.2020",
        "Kolmas": "Arhiiv, suletud",
        "Neljas": "Avatud",
        "Viies": "Suletud 3.4.2020",
    }


def test_the_page_and_the_file_say_the_same(signed_in) -> None:
    expected = _world()

    page = signed_in.get(REGISTER, ASKED)
    shown = {row.title: row.register_cells[0]["text"] for row in page.context["page"].object_list}
    sheet = _book(signed_in.get(TABLE, ASKED))["Teemad"]
    rows = [[cell.value for cell in row] for row in sheet.iter_rows()]

    assert shown == expected
    assert "Arhiiv, suletud 3.4.2020" in page.content.decode()
    assert {row[0]: row[1] for row in rows if row[0] in expected} == expected
