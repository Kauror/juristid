"""VÄLJA in the old Excel layout, for an opinion only the imported statement records."""

from __future__ import annotations

import datetime as dt
import io
import uuid

import openpyxl
import pytest

from app.core.xlsx_safety import workbook_bytes
from app.legacy_import.lovable_sync_models import (
    LovableOpinionOutcome,
    LovableSyncRun,
    OpinionOutcome,
    SyncMode,
    SyncTrigger,
)
from app.reporting.legacy_workbook import legacy_register_workbook
from tests import factories

pytestmark = pytest.mark.django_db

AT = dt.datetime(2026, 12, 1, 3, 0, tzinfo=dt.UTC)


def _statement(matter, outcome: str, sent_on: dt.date | None = None, minutes: int = 0) -> None:
    run = LovableSyncRun.objects.create(
        run_key=f"valja-{uuid.uuid4().hex[:12]}",
        trigger=SyncTrigger.SCHEDULED,
        mode=SyncMode.APPLY,
        started_at=AT,
        mapping_version="lovable-sync/test",
    )
    LovableOpinionOutcome.objects.create(
        matter=matter,
        source_id=uuid.uuid4(),
        outcome=outcome,
        sent_on=sent_on,
        run=run,
        source_snapshot_sha256="0" * 64,
        recorded_at=AT + dt.timedelta(minutes=minutes),
    )


def test_valja_reads_the_imported_statement_as_text(department_head):
    sent, not_sent, cleared, _silent = (
        factories.MatterFactory(title=title, reporting_year=2026, reference_year=2026)
        for title in ("Saadetud", "Saatmata", "Tühistatud", "Teadmata")
    )
    _statement(sent, OpinionOutcome.SENT, dt.date(2026, 3, 9))
    _statement(not_sent, OpinionOutcome.NOT_SENT)
    _statement(cleared, OpinionOutcome.SENT, dt.date(2026, 4, 1))
    _statement(cleared, OpinionOutcome.CLEARED, minutes=5)

    workbook = legacy_register_workbook(department_head)
    sheet = openpyxl.load_workbook(io.BytesIO(workbook_bytes(workbook)))["2026"]
    valja = {row[1].value: row[5].value for row in sheet.iter_rows(min_row=2)}
    assert valja == {
        "Saadetud": "09.03.2026",
        "Saatmata": "ei saatnud",
        "Tühistatud": None,
        "Teadmata": None,
    }
