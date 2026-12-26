# ruff: noqa: F811 - pytest fixtures imported from the sync suites are used as arguments
"""Lovable's «välja» as a day, and what stands when it is not one.

Everything is invented; nothing leaves the process.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from app.legacy_import import lovable_sync
from app.legacy_import.lovable_sync_models import (
    LovableSyncDecision,
    SyncOutcome,
    SyncRunStatus,
)
from app.legacy_import.parity import oracle
from tests.test_lovable_pilot import pilot_on, world  # noqa: F401
from tests.test_lovable_sync import _matter, _run, cohort  # noqa: F401

TODAY = dt.date(2026, 11, 30)


def _read(valja: str, day: str | None = None) -> tuple[Any, str]:
    return lovable_sync.desired_outcome(
        {"sent": valja, "sent_date": day, "addressee": ""}, today=TODAY
    )


@pytest.mark.parametrize("valja", ["2026-02-30", "2026-13-01", "2026-10-01 osaliselt"])
def test_a_sent_value_that_is_no_plain_day_is_held(valja):
    assert _read(valja) == (None, lovable_sync.SENT_UNREADABLE)
    assert oracle.sent_statement(valja, None, today=TODAY) == ("HELD", None)


@pytest.mark.parametrize(
    "valja", ["2026-10-01", "2026-10-01T09:30:00+00:00", "2026-10-01 09:30", "1.10.2026."]
)
def test_a_plain_day_is_still_the_sent_day(valja):
    desired, hold = _read(valja)
    assert (desired["date"], hold) == ("2026-10-01", "")
    assert oracle.sent_statement(valja, None, today=TODAY) == ("SENT", "2026-10-01")


def test_words_after_the_day_still_agree_or_disagree_with_the_sent_date():
    assert _read("2026-10-01 osaliselt", "2026-10-01")[0]["date"] == "2026-10-01"
    assert _read("2026-10-01 osaliselt", "2026-10-05") == (None, lovable_sync.SENT_CONTRADICTORY)


@pytest.mark.django_db
def test_an_impossible_sent_day_holds_its_own_teema_and_the_others_are_updated(cohort):
    cohort["source"].edit("2026_501", valja="2026-02-30")
    cohort["source"].edit("2026_505", teema="Näidisteema 505 parandatud")
    run = _run(cohort)
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    assert _matter("2026_505").title == "Näidisteema 505 parandatud"
    held = LovableSyncDecision.objects.get(run=run, state__reference="2026_501", field="sent")
    assert (held.outcome, held.reason) == (
        SyncOutcome.REVIEW_REQUIRED,
        lovable_sync.SENT_UNREADABLE,
    )
