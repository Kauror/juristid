"""VÄLJA in the old Excel layout, for an opinion only the imported statement records."""

from __future__ import annotations

import datetime as dt
import io
import uuid

import openpyxl
import pytest

from app.core.authorization import Scope
from app.core.enums import Visibility
from app.core.xlsx_safety import workbook_bytes
from app.legacy_import.lovable_sync_models import (
    LovableOpinionOutcome,
    LovableSyncRun,
    OpinionOutcome,
    SyncMode,
    SyncTrigger,
)
from app.reporting.legacy_workbook import legacy_register_workbook
from app.submissions.enums import SubmissionStatus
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


def _valja(user) -> dict:
    book = openpyxl.load_workbook(io.BytesIO(workbook_bytes(legacy_register_workbook(user))))
    return {row[1].value: row[5].value for row in book["2026"].iter_rows(min_row=2)}


def test_valja_reads_the_imported_statement_as_text(department_head):
    sent, not_sent, cleared, _silent = (
        factories.MatterFactory(title=title, reporting_year=2026, reference_year=2026)
        for title in ("Saadetud", "Saatmata", "Tühistatud", "Teadmata")
    )
    _statement(sent, OpinionOutcome.SENT, dt.date(2026, 3, 9))
    _statement(not_sent, OpinionOutcome.NOT_SENT)
    _statement(cleared, OpinionOutcome.SENT, dt.date(2026, 4, 1))
    _statement(cleared, OpinionOutcome.CLEARED, minutes=5)

    assert _valja(department_head) == {
        "Saadetud": "09.03.2026",
        "Saatmata": "ei saatnud",
        "Tühistatud": None,
        "Teadmata": None,
    }


@pytest.mark.parametrize(
    "status", [SubmissionStatus.SENT, SubmissionStatus.WITHDRAWN, SubmissionStatus.SUPERSEDED]
)
def test_the_statement_follows_what_the_reader_may_see(
    department_head, other_specialist, capture_evidence, monkeypatch, status
):
    """The child scope is narrowed by hand, as in `test_legacy_register_export`."""
    limited, plain = (
        factories.MatterFactory(title=title, reporting_year=2026, reference_year=2026)
        for title in ("Piiratud arvamusega", "Ilma arvamuseta")
    )
    day = dt.datetime(2026, 6, 1, 9, tzinfo=dt.UTC)
    factories.SubmissionFactory(
        matter=limited,
        status=status,
        sent_at=day,
        final_version=capture_evidence(
            limited,
            b"%PDF-1.4 arvamus",
            "arvamus.pdf",
            "application/pdf",
            visibility_override=Visibility.RESTRICTED,
        ),
        visibility_override=Visibility.RESTRICTED,
    )
    for matter in (limited, plain):
        _statement(matter, OpinionOutcome.SENT, dt.date(2026, 6, 1))

    assert _valja(department_head)["Piiratud arvamusega"].date() == dt.date(2026, 6, 1)
    narrow = Scope(
        user=other_specialist,
        is_authenticated=True,
        sees_restricted_by_role=False,
        break_glass_grant_id=None,
    )
    monkeypatch.setattr("app.submissions.models.scope_for_user", lambda user: narrow)
    assert _valja(other_specialist) == {
        "Piiratud arvamusega": None,
        "Ilma arvamuseta": "01.06.2026",
    }
