"""Minu jõustumised asks who owns a commencement once for the list, not per row (TQ-C-01).

`my_dates.effective_rows` drew `Muuda` per row only when Lovable does not own the
record: `ownership(matter).locks("commencement")` and `is_lovable_commencement`,
one to three statements per row. At production shape that was most of the page
(every live Teema is synchronised). The batched readers must give every row the
same answer the per-record functions give, in a number of statements that does
not grow with the rows.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app.intelligence.models import MatterEffectiveDate
from app.intelligence.services import add_effective_date
from app.legacy_import.lovable_pilot import REGISTER_COHORT, T_EFFECTIVE_DATE
from app.legacy_import.lovable_sync import LOVABLE_COMMENCEMENT_MARK, UNRESOLVED_OWNER
from app.legacy_import.lovable_sync_models import (
    LovableSyncCohort,
    LovableSyncControl,
    LovableSyncDecision,
    LovableSyncRun,
    LovableSyncState,
    SyncMode,
    SyncOutcome,
)
from app.legacy_import.models import EvidencePilotRecord
from app.matters import my_dates
from app.matters.source_ownership import is_lovable_commencement, ownership
from tests import factories

pytestmark = pytest.mark.django_db

EFFECTIVE = reverse("matters:my_effective_dates")


def _sync(matter: Any, cohort: str = REGISTER_COHORT) -> LovableSyncState:
    return LovableSyncState.objects.create(
        matter=matter,
        source_id=uuid.uuid4(),
        reference=f"2099_{uuid.uuid4().int % 10**6}",
        cohort=cohort,
    )


def _date(matter: Any, days: int, *, lovable: bool = False) -> MatterEffectiveDate:
    day = timezone.localdate() + dt.timedelta(days=days)
    record = add_effective_date(
        matter=matter, date_value=day, period_end=day, description=f"J {days}", actor=None
    )
    if lovable:
        MatterEffectiveDate.objects.filter(pk=record.pk).update(
            source_text=LOVABLE_COMMENCEMENT_MARK
        )
        record.refresh_from_db()
    return record


def _imported(record: MatterEffectiveDate, matter: Any) -> None:
    EvidencePilotRecord.objects.create(
        pilot=REGISTER_COHORT,
        pilot_version="1",
        package_sha256="c" * 64,
        record_key=f"k-{record.pk}",
        record_kind=T_EFFECTIVE_DATE,
        matter=matter,
        target_model="intelligence.MatterEffectiveDate",
        target_id=record.pk,
    )


def _hold_commencements(matter: Any) -> None:
    state = LovableSyncState.objects.get(matter=matter)
    run = LovableSyncRun.objects.create(
        run_key=f"t-{uuid.uuid4().hex[:12]}",
        trigger="MANUAL",
        mode=SyncMode.APPLY,
        started_at=timezone.now(),
        mapping_version="test",
    )
    LovableSyncDecision.objects.create(
        run=run,
        state=state,
        field="commencements",
        outcome=SyncOutcome.REVIEW_REQUIRED,
        reason=UNRESOLVED_OWNER,
    )
    LovableSyncState.objects.filter(pk=state.pk).update(observed_run=run)


@pytest.fixture
def world(specialist):
    LovableSyncControl.objects.update_or_create(pk=1, defaults={"mode": SyncMode.APPLY})
    synced, imported, held, native, retired = (
        factories.MatterFactory(owner=specialist, title=t)
        for t in ("Sünkroonitud", "Imporditud", "Ootel", "Oma", "Lõpetatud kohort")
    )
    for m in (synced, imported, held):
        _sync(m)
    LovableSyncCohort.objects.create(
        key="perf-retired",
        pilot="x",
        package_sha256="e" * 64,
        expected=1,
        enrolled_at=timezone.now(),
        reason="test",
        retired_at=timezone.now(),
    )
    _sync(retired, cohort="perf-retired")
    expected_owned = {
        _date(synced, 10, lovable=True).pk,  # Lovable's mark on a synchronised Teema
    }
    _date(synced, 11)  # a person's own date on the same Teema stays theirs
    from_import = _date(imported, 12)
    _imported(from_import, imported)
    expected_owned.add(from_import.pk)
    # The import record names this record under another Teema: no match.
    elsewhere = _date(imported, 13)
    EvidencePilotRecord.objects.create(
        pilot=REGISTER_COHORT,
        pilot_version="1",
        package_sha256="d" * 64,
        record_key="elsewhere",
        record_kind=T_EFFECTIVE_DATE,
        matter=synced,
        target_model="intelligence.MatterEffectiveDate",
        target_id=elsewhere.pk,
    )
    _date(held, 14, lovable=True)  # an open technical hold frees the field
    _hold_commencements(held)
    _date(native, 15, lovable=True)  # not synchronised: nothing is owned
    _date(retired, 16, lovable=True)  # a retired cohort is not followed
    return expected_owned


def test_each_row_is_owned_exactly_when_the_per_record_rule_says_so(specialist, world):
    rows = my_dates.effective_rows(specialist, timezone.localdate())
    assert len(rows) == 7
    for row in rows:
        rule = ownership(row.record.matter).locks("commencement") and is_lovable_commencement(
            row.record
        )
        assert row.source_owned is rule, row.record.description
        assert (row.edit_url == "") is rule
    assert {row.record.pk for row in rows if row.source_owned} == world


def test_the_page_asks_the_same_number_of_statements_for_more_rows(client, specialist, world):
    client.force_login(specialist)
    with CaptureQueriesContext(connection) as small:
        assert client.get(EFFECTIVE).status_code == 200
    for index in range(12):
        matter = factories.MatterFactory(owner=specialist, title=f"Lisa {index}")
        _sync(matter)
        _date(matter, 30 + index, lovable=index % 2 == 0)
    with CaptureQueriesContext(connection) as large:
        response = client.get(EFFECTIVE)
    assert response.status_code == 200
    assert len(large.captured_queries) == len(small.captured_queries)


def test_the_sync_paused_owns_nothing(specialist, world):
    LovableSyncControl.objects.filter(pk=1).update(mode=SyncMode.OFF)
    rows = my_dates.effective_rows(specialist, timezone.localdate())
    assert not any(row.source_owned for row in rows)
