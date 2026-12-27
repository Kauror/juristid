"""Who owns a field is read from the run each Teema was last observed in, and only that one.

Every night keeps its decisions, so the rows of earlier nights only grow. The
list reader asks the database for the observed runs instead of reading every
night's rows and dropping them afterwards.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from app.legacy_import.lovable_pilot import REGISTER_COHORT
from app.legacy_import.lovable_sync import UNRESOLVED_OWNER
from app.legacy_import.lovable_sync_models import (
    LovableSyncControl,
    LovableSyncDecision,
    LovableSyncRun,
    LovableSyncState,
    SyncMode,
    SyncOutcome,
)
from app.matters.source_ownership import ownership, ownership_by_matter
from tests import factories

pytestmark = pytest.mark.django_db


def _run() -> LovableSyncRun:
    return LovableSyncRun.objects.create(
        run_key=f"t-{uuid.uuid4().hex[:12]}",
        trigger="MANUAL",
        mode=SyncMode.APPLY,
        started_at=timezone.now(),
        mapping_version="test",
    )


def _hold(run: LovableSyncRun, state: LovableSyncState) -> None:
    LovableSyncDecision.objects.create(
        run=run,
        state=state,
        field="commencements",
        outcome=SyncOutcome.REVIEW_REQUIRED,
        reason=UNRESOLVED_OWNER,
    )


def _synced(run: LovableSyncRun) -> tuple[Any, LovableSyncState]:
    matter = factories.MatterFactory()
    state = LovableSyncState.objects.create(
        matter=matter,
        source_id=uuid.uuid4(),
        reference=f"2099_{uuid.uuid4().int % 10**6}",
        cohort=REGISTER_COHORT,
        observed_run=run,
    )
    return matter, state


def test_only_the_observed_run_is_read_and_the_answer_is_the_single_one():
    LovableSyncControl.objects.update_or_create(pk=1, defaults={"mode": SyncMode.APPLY})
    earlier, latest = _run(), _run()
    held, held_state = _synced(latest)
    settled, settled_state = _synced(latest)
    _hold(latest, held_state)
    _hold(earlier, settled_state)

    with CaptureQueriesContext(
        connection,
    ) as queries:
        owned = ownership_by_matter([held, settled])

    assert owned == {held.pk: ownership(held), settled.pk: ownership(settled)}
    assert not owned[held.pk].locks("commencement")
    assert owned[settled.pk].locks("commencement")
    decisions = [
        q["sql"] for q in queries if f'FROM "{LovableSyncDecision._meta.db_table}"' in q["sql"]
    ]
    assert len(decisions) == 1
    assert '"run_id" IN' in decisions[0]
