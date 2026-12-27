# ruff: noqa: F811 - the fixtures imported from fixtures.py are used as arguments
"""Haldus's Lovable panel and the operator's check read one rule: whatever makes
the check fail is a warning on the panel."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import AnonymousUser

from app.legacy_import import lovable_closure_hold, lovable_sync
from app.legacy_import import lovable_observability as obs
from app.legacy_import.lovable_sync_models import LovableSyncRun, SyncRunStatus, SyncTrigger
from tests.lovable_contract.fixtures import pilot_on, world  # noqa: F401 - fixtures

pytestmark = pytest.mark.django_db

HOUR = dt.timedelta(hours=1)


def _both(moment):
    return (
        lovable_sync.sync_health(now=moment),
        obs.status(AnonymousUser(), now=moment).warnings,
    )


@pytest.fixture
def night(world):
    run = world.run(trigger=SyncTrigger.SCHEDULED)
    assert lovable_sync.sync_health(now=run.started_at + HOUR).ok
    return run


def test_an_earlier_run_left_running_is_on_both(night):
    LovableSyncRun.objects.create(
        run_key="2026-10-01",
        trigger=SyncTrigger.SCHEDULED,
        mode="APPLY",
        started_at=night.started_at - dt.timedelta(days=40),
        mapping_version="lovable-sync/1",
        status=SyncRunStatus.RUNNING,
    )
    health, warnings = _both(night.started_at + HOUR)
    assert not health.ok
    assert "Varasem käivitus jäi pooleli." in warnings


@pytest.mark.parametrize(
    ("number", "words"),
    [(1, "Otsing on uuendamata: 1 teema."), (3, "Otsing on uuendamata: 3 teemat.")],
)
def test_teemad_not_yet_findable_are_on_both(night, number, words):
    night.counts = {**night.counts, "search_refresh_pending": number}
    night.save(update_fields=["counts"])
    health, warnings = _both(night.started_at + HOUR)
    assert not health.ok
    assert words in warnings


def test_a_closure_held_too_long_is_on_both(night, monkeypatch):
    held = SimpleNamespace(age_days=lambda today: lovable_sync.MAX_CLOSURE_HOLD_AGE_DAYS + 1)
    monkeypatch.setattr(lovable_closure_hold, "standing_holds", lambda *a: [held])
    monkeypatch.setattr(lovable_closure_hold, "any_standing", lambda: True)
    health, warnings = _both(night.started_at + HOUR)
    assert not health.ok
    assert "Sulgemine ootel üle 21 päeva: 1 teema." in warnings


def test_a_healthy_night_adds_none_of_them(night):
    health, warnings = _both(night.started_at + HOUR)
    assert health.ok
    assert not [w for w in warnings if w.startswith(("Varasem", "Otsing on", "Sulgemine"))]
