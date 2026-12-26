"""Register reading switched off on purpose is «off» for each step that depends on it."""

from __future__ import annotations

import datetime as dt

import pytest

from app.core import integration_status, nightly_outcome

pytestmark = pytest.mark.django_db

NOW = dt.datetime(2026, 12, 20, 8, tzinfo=dt.UTC)


@pytest.mark.parametrize("source", [integration_status._sweep, integration_status._agenda])
def test_the_steps_the_night_skips_are_shown_as_off(settings, source) -> None:
    settings.REGISTER_SWEEP = True
    settings.REGISTER_WATCH_FETCH = False
    assert source(NOW).state == integration_status.DISABLED

    settings.REGISTER_WATCH_FETCH = True
    assert source(NOW).state != integration_status.DISABLED


@pytest.mark.parametrize("made", [0, 1])
def test_the_nightly_record_keeps_whether_the_comparison_was_made(made) -> None:
    reported = {
        "status": "ok",
        "failed": [],
        "mcp_calls_deleted": 0,
        "sessions_deleted": 0,
        "failures_deleted": 0,
        "lovable_parity_recorded": made,
    }

    verdict = nightly_outcome.classify("maintenance", since=NOW, rc=0, reported=reported)

    assert verdict.counts["lovable_parity_recorded"] == made
    assert verdict.outcome == nightly_outcome.SUCCEEDED_NO_NEW
