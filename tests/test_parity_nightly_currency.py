"""Owner 13.12.2026: «Lovable'i võrdlus» is yellow only when the comparison is older than one night
or found something — and the nightly cycle records one every night.

Held here: a clean full comparison stays current for one night even after the next successful
synchronisation; it becomes outdated by age (26 h, the nightly job's own staleness); a run that
brought nothing in line still leaves agreement unknown; an older clean comparison of the other
kind no longer turns the line yellow; and the ``maintenance`` step records the comparison.
Synthetic records only.
"""

from __future__ import annotations

import datetime as dt

import pytest

from app.core.management.commands import nightly_maintenance
from app.legacy_import import lovable_diagnostics as diagnostics
from app.legacy_import.lovable_sync_models import (
    LovableParityReport,
    SyncRunStatus,
    SyncTrigger,
)
from tests.test_qa_polish_batch1 import (
    COUNTS_CLEAN,
    NOW,
    _overview_signal,
    _report,
    _run,
    _snapshot,
)

pytestmark = pytest.mark.django_db


def test_a_clean_comparison_stays_current_after_the_next_successful_sync():
    night = _run("2026-12-12", hours=20)
    _report(night.snapshot_taken_at)
    _run("2026-12-13-manual", trigger=SyncTrigger.MANUAL, hours=1)
    (view,) = diagnostics.collect(NOW).parity
    assert view.currency == diagnostics.CURRENT
    assert view.status == diagnostics.VERIFIED
    signal = _overview_signal()
    assert signal.state == "ok", signal.text
    assert "Ajakohast võrdlust pole" not in signal.text
    assert "varasem" not in signal.text


def test_a_clean_comparison_older_than_one_night_is_yellow():
    night = _run("2026-12-11", hours=27)
    _report(night.snapshot_taken_at)
    (view,) = diagnostics.collect(NOW).parity
    assert view.currency == diagnostics.OUTDATED
    assert view.status == diagnostics.STALE_CLEAN
    signal = _overview_signal()
    assert signal.state != "ok"
    assert "Ajakohast võrdlust pole" in signal.text


def test_a_later_run_that_brought_nothing_in_line_still_leaves_agreement_unknown():
    night = _run("2026-12-12", hours=5)
    _report(night.snapshot_taken_at)
    _run("2026-12-13-manual", trigger=SyncTrigger.MANUAL, status=SyncRunStatus.FAILED, hours=1)
    (view,) = diagnostics.collect(NOW).parity
    assert view.currency == diagnostics.OUTDATED and view.agreement_unverified


def test_an_old_clean_fresh_reading_does_not_turn_a_current_clean_line_yellow():
    night = _run("2026-12-12", hours=5)
    _report(night.snapshot_taken_at)
    _report(
        NOW - dt.timedelta(days=13),
        source="fresh",
        snapshot_taken_at=NOW - dt.timedelta(days=13),
    )
    assert _overview_signal().state == "ok"


def test_a_mismatch_on_the_current_comparison_is_still_a_problem():
    night = _run("2026-12-12", hours=5)
    _report(
        night.snapshot_taken_at,
        counts={**COUNTS_CLEAN, "MISMATCH": 1},
        mismatches=[["2099_3", "owner"]],
    )
    assert _overview_signal().state == "problem"


def test_the_maintenance_step_records_one_comparison_of_the_newest_reading(monkeypatch):
    calls: list[dict] = []

    def fake(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(
        "app.legacy_import.management.commands.lovable_parity.snapshot_report", fake
    )
    counts = nightly_maintenance.run()
    assert counts["lovable_parity_recorded"] == 1
    assert calls and calls[0]["record"] is True
    assert counts["status"] == nightly_maintenance.OK

    dry = nightly_maintenance.run(dry_run=True)
    assert dry["lovable_parity_recorded"] == 0
    assert calls[-1]["record"] is False


def test_the_maintenance_step_without_a_stored_reading_records_nothing_and_does_not_fail():
    assert LovableParityReport.objects.count() == 0
    counts = nightly_maintenance.run()
    assert counts["lovable_parity_recorded"] == 0
    assert "lovable_parity" not in counts["failed"]
    assert LovableParityReport.objects.count() == 0


def test_the_maintenance_step_records_a_real_report_from_a_stored_reading():
    night = _run("2026-12-12", hours=5)
    _snapshot(night)
    counts = nightly_maintenance.run()
    assert "lovable_parity" not in counts["failed"], counts
    assert counts["lovable_parity_recorded"] == 1
    report = LovableParityReport.objects.get()
    assert report.source == "snapshot" and report.mode == "full"
    assert report.run_key == "2026-12-12"


def test_a_finding_a_later_sync_resolved_does_not_outweigh_a_newer_clean_comparison():
    """Lovable edited after a sync (CHANGED) and the next night brought them in: the fresh
    report's finding is history, and the night's clean comparison is the state now."""
    earlier = _run("2026-12-13", hours=25)
    _report(
        NOW - dt.timedelta(hours=18),
        source="fresh",
        snapshot_taken_at=NOW - dt.timedelta(hours=18),
        changed_since_sync=[["2026_272", "step"]],
    )
    assert earlier
    night = _run("2026-12-14", hours=2)
    _report(night.snapshot_taken_at)
    assert _overview_signal().state == "ok"


def test_a_finding_newer_than_the_clean_comparison_still_shows():
    night = _run("2026-12-14", hours=5)
    _report(night.snapshot_taken_at)
    _report(
        NOW - dt.timedelta(hours=1),
        source="fresh",
        snapshot_taken_at=NOW - dt.timedelta(hours=1),
        changed_since_sync=[["2026_272", "step"]],
    )
    assert _overview_signal().state != "ok"


def test_the_nightly_comparison_runs_after_the_lovable_sync_never_beside_it():
    """The maintenance step records tonight's reading only if it starts once the sync
    has ended (coordinator review, 14.12.2026): `lovable` is the cycle's first step
    and every lane, maintenance included, is ordered after it."""
    from pathlib import Path

    script = Path("scripts/deploy/juristid-nightly-cycle.sh").read_text(encoding="utf-8")
    steps = {
        fields[0]: fields
        for line in script.splitlines()
        if line.strip().startswith('"') and line.count("|") >= 4
        for fields in [line.strip().strip('"').split("|")]
    }
    assert steps["lovable"][1] == "first"
    assert steps["maintenance"][3] == "after lovable"
