# ruff: noqa: F811 - pytest fixtures imported from the sync suites are used as arguments
"""A permanent deletion that meets the nightly update while it records its run.

Two real transactions. The deletion holds the Teema and waits for its Lovable state;
the update holds the states and finishes without waiting for the Teema. Everything is
invented; nothing leaves the process.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest
from django.db import connection, transaction

from app.legacy_import import lovable_sync
from app.legacy_import.lovable_sync_models import (
    LovableSyncDecision,
    LovableSyncNewTopic,
    LovableSyncState,
    NewTopicStatus,
    SyncRunStatus,
)
from app.matters.deletion import delete_matter
from app.matters.models import Matter
from tests.test_concurrency import run_in_thread, wait_for_a_blocked_backend
from tests.test_lovable_pilot import pilot_on, world  # noqa: F401
from tests.test_lovable_sync import _matter, _run
from tests.test_ls_b_engine import _at, _id, _row, register  # noqa: F401


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.parametrize("reference", ["2026_238", "2026_254"], ids=["known", "created tonight"])
def test_a_deletion_waits_for_the_record_and_both_finish(register, monkeypatch, reference):
    # 2026_238 gets a held value, so the record step writes a row on its state; 2026_254 is
    # created by this run, so the record step also names its Teema in the new-topic list.
    register["source"].edit("2026_238", valja="saadetud")
    register["source"].put(_id("2026_254"), _row("2026_254"), version=1)
    failures: list[BaseException] = []
    threads: list[Any] = []
    waited: list[bool] = []
    real = lovable_sync._open_after_run

    def delete() -> None:
        try:
            delete_matter(matter=_matter(reference), actor=None)
        except BaseException as error:
            failures.append(error)

    def recording(plans: Any) -> None:
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '10s'")
        threads.append(run_in_thread(delete))
        waited.append(wait_for_a_blocked_backend())
        real(plans)

    monkeypatch.setattr(lovable_sync, "_open_after_run", recording)
    run = _run(register, at=_at(0))
    for thread in threads:
        thread.join(timeout=40)

    assert (waited, failures) == ([True], [])
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    assert LovableSyncNewTopic.objects.get(reference="2026_254").status == NewTopicStatus.CREATED
    assert _matter(reference).deleted_at is not None
    assert not LovableSyncState.objects.filter(reference=reference).exists()
    assert not LovableSyncDecision.objects.filter(state__reference=reference).exists()


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_decision_takes_the_teema_before_its_state(register):
    register["source"].edit("2026_238", valja="saadetud")
    run = _run(register, at=_at(0))
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    failures: list[BaseException] = []
    held = threading.Event()

    def decide() -> None:
        try:
            held.wait(timeout=15)
            lovable_sync.resolve_field(reference="2026_238", field_name="sent", note="Näidis")
        except BaseException as error:
            failures.append(error)

    thread = run_in_thread(decide)
    with transaction.atomic():
        # As a deletion and the nightly update do: the Teema first, then its state.
        matter = Matter.all_objects.select_for_update(no_key=True).get(pk=_matter("2026_238").pk)
        held.set()
        assert wait_for_a_blocked_backend()
        state = LovableSyncState.objects.select_for_update().get(matter=matter)
    thread.join(timeout=40)
    assert failures == []
    state.refresh_from_db()
    assert state.applied["sent"]["source"] == "saadetud"
