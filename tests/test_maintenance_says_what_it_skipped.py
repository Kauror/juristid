"""The nightly maintenance says when there was no Lovable reading to compare."""

from __future__ import annotations

import datetime as dt
import io
import json

import pytest
from django.core.management import call_command

from app.core import nightly_outcome
from app.core.management.commands import nightly_maintenance

pytestmark = pytest.mark.django_db

NOW = dt.datetime(2026, 12, 20, 3, tzinfo=dt.UTC)


def _night() -> tuple[str, nightly_outcome.StepOutcome]:
    out = io.StringIO()
    call_command("nightly_maintenance", "--outcome-json", stdout=out)
    line = out.getvalue().splitlines()[-1].removeprefix(nightly_maintenance.OUTCOME_PREFIX)
    verdict = nightly_outcome.classify("maintenance", since=NOW, rc=0, reported=json.loads(line))
    return out.getvalue(), verdict


def test_a_night_with_no_reading_says_the_comparison_was_skipped():
    printed, verdict = _night()

    assert "Skipped, nothing to work on: lovable_parity" in printed
    assert "lovable_parity" in verdict.reason
    # An installation that reads no Lovable is not a problem, and nothing else is hidden.
    assert verdict.outcome == nightly_outcome.SUCCEEDED_NO_NEW
    assert verdict.counts["lovable_parity_recorded"] == 0


def test_a_night_that_compared_says_nothing_of_it(monkeypatch):
    monkeypatch.setattr(
        "app.legacy_import.management.commands.lovable_parity.snapshot_report", lambda **_: None
    )
    printed, verdict = _night()

    assert "Skipped" not in printed and "lovable_parity" not in verdict.reason
    assert verdict.counts["lovable_parity_recorded"] == 1
