"""«Majanduspoliitika ülevaade»: a `VÄLJA` date a few days from an opinion known without
a document stays beside it and carries the preview's warning."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest

from app.legacy_import.lovable_sync_models import (
    LovableOpinionOutcome,
    LovableSyncRun,
    OpinionOutcome,
    SyncMode,
    SyncTrigger,
)
from app.reporting.report_builder import sources
from app.reporting.report_builder.sources import EventType
from tests import factories
from tests.report_builder_support import OCTOBER, at, register, sent

pytestmark = pytest.mark.django_db

VALJA = date(2026, 10, 16)
NOW = at(date(2026, 11, 2), 9)


def _imported(matter, day: date) -> None:
    run = LovableSyncRun.objects.create(
        run_key="lahedased-kuupaevad",
        trigger=SyncTrigger.SCHEDULED,
        mode=SyncMode.APPLY,
        started_at=NOW,
        mapping_version="lovable-sync/test",
    )
    LovableOpinionOutcome.objects.create(
        matter=matter,
        source_id=uuid.uuid4(),
        outcome=OpinionOutcome.SENT,
        sent_on=day,
        run=run,
        source_snapshot_sha256="0" * 64,
        recorded_at=NOW,
    )


def _events(user, matter):
    found = sources.collect(user, *OCTOBER, now=NOW)[matter.pk].events
    return {event.ref.type: event for event in found}


@pytest.mark.parametrize("days", [-7, -1, 1, 7])
def test_a_register_date_within_seven_days_is_flagged(specialist, days):
    matter = factories.MatterFactory()
    register(matter, day=VALJA)
    other = VALJA + timedelta(days=days)
    _imported(matter, other)

    events = _events(specialist, matter)

    assert set(events) == {EventType.REGISTER, EventType.IMPORTED}
    label = f"{other.day}.10.2026"
    assert events[EventType.REGISTER].uncertainty == (
        f"Võib korrata arvamust «{sources.IMPORTED_LABEL}» ({label}): "
        "registri kuupäev ja saadetud arvamuse kuupäev erinevad."
    )
    assert events[EventType.REGISTER].uncertainty_note == f"Võimalik kordus: arvamus {label}"
    assert not events[EventType.IMPORTED].uncertainty


def test_a_register_date_further_apart_is_another_opinion(specialist):
    matter = factories.MatterFactory()
    register(matter, day=VALJA)
    _imported(matter, VALJA + timedelta(days=8))

    events = _events(specialist, matter)

    assert set(events) == {EventType.REGISTER, EventType.IMPORTED}
    assert not events[EventType.REGISTER].uncertainty


def test_the_warning_about_a_registered_opinion_is_kept(specialist, capture_evidence):
    matter = factories.MatterFactory()
    register(matter, day=VALJA)
    sent(matter, capture_evidence, day=date(2026, 10, 5), title="Koja arvamus eelnõule")
    _imported(matter, VALJA + timedelta(days=2))

    warning = _events(specialist, matter)[EventType.REGISTER].uncertainty

    assert warning.startswith("Võib korrata arvamust «Koja arvamus eelnõule» (5.10.2026)")
