"""QA-04 §7: which later run makes an older parity finding history.

Three moments are kept apart: the newest source reading (any synchronisation's), the newest
eligible comparison baseline (`BASELINE_STATUSES`) and the latest successfully applied state (an
APPLY that SUCCEEDED with its read-back verified). Only the last moves a finding into history; a
failed, held, compare-only or unfinished run read Lovable but brought nothing in line, so after
it agreement is *unverified* — never resolved.
"""

from __future__ import annotations

import pytest

from app.legacy_import import lovable_diagnostics as diagnostics
from app.legacy_import import parity_fresh
from app.legacy_import.lovable_sync_models import (
    LovableParityReport,
    SyncMode,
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

PROBLEM = "problem"


def _prior_mismatch():
    old = _run("2026-11-29", hours=60)
    _report(
        old.snapshot_taken_at,
        counts={**COUNTS_CLEAN, "MISMATCH": 2},
        mismatches=[["2025_205", "commencements"], ["2026_105", "commencements"]],
    )
    return old


@pytest.mark.parametrize(
    ("status", "mode", "trigger"),
    [
        pytest.param(SyncRunStatus.FAILED, SyncMode.APPLY, SyncTrigger.MANUAL, id="manual-failed"),
        pytest.param(SyncRunStatus.RUNNING, SyncMode.APPLY, SyncTrigger.MANUAL, id="unfinished"),
        pytest.param(
            SyncRunStatus.REVIEW_ONLY, SyncMode.APPLY, SyncTrigger.SCHEDULED, id="review-only"
        ),
        pytest.param(
            SyncRunStatus.SUCCEEDED, SyncMode.COMPARE, SyncTrigger.SCHEDULED, id="compare-only"
        ),
        pytest.param(
            SyncRunStatus.FAILED, SyncMode.APPLY, SyncTrigger.SCHEDULED, id="scheduled-failed"
        ),
    ],
)
def test_a_newer_reading_that_brought_nothing_in_line_never_resolves_a_mismatch(
    status, mode, trigger
):
    _prior_mismatch()
    _run("2026-12-01T120105", trigger=trigger, status=status, mode=mode, hours=1, verified=False)
    (view,) = diagnostics.collect(NOW).parity
    assert view.status == diagnostics.MISMATCH, "a failed/held/unfinished run resolved nothing"
    assert not view.superseded
    assert view.agreement_unverified
    assert view.currency == diagnostics.OUTDATED
    assert any("pole kontrollitud" in reason for reason in view.reasons)
    assert {d.reference for d in view.discrepancies} == {"2025_205", "2026_105"}
    assert _overview_signal().state == PROBLEM


def test_a_succeeded_apply_whose_read_back_was_not_verified_resolves_nothing():
    _prior_mismatch()
    _run("2026-12-01T120105-manual", trigger=SyncTrigger.MANUAL, hours=1, verified=False)
    (view,) = diagnostics.collect(NOW).parity
    assert view.status == diagnostics.MISMATCH and view.agreement_unverified


@pytest.mark.parametrize("trigger", [SyncTrigger.MANUAL, SyncTrigger.SCHEDULED])
def test_a_verified_apply_after_the_reading_makes_the_finding_history(trigger):
    _prior_mismatch()
    _run("2026-12-01T120105", trigger=trigger, hours=1)
    (view,) = diagnostics.collect(NOW).parity
    assert view.superseded and not view.agreement_unverified
    assert view.status == diagnostics.HISTORICAL
    assert _overview_signal().state != PROBLEM


def test_a_failed_run_after_a_verified_apply_keeps_the_history_and_says_nothing_new():
    """The order matters: the verified apply moved past the finding; a later failure does not
    bring it back, and does not claim anything about agreement since."""
    _prior_mismatch()
    _run("2026-11-30", hours=30)
    _run("2026-12-01-manual", trigger=SyncTrigger.MANUAL, status=SyncRunStatus.FAILED, hours=1)
    (view,) = diagnostics.collect(NOW).parity
    assert view.status == diagnostics.HISTORICAL and view.superseded


def test_a_clean_report_followed_by_a_failed_run_is_not_called_current():
    run = _run("2026-12-01", hours=3)
    _report(run.snapshot_taken_at)
    _run("2026-12-01-manual", trigger=SyncTrigger.MANUAL, status=SyncRunStatus.FAILED, hours=1)
    (view,) = diagnostics.collect(NOW).parity
    assert view.currency == diagnostics.OUTDATED and view.agreement_unverified
    assert view.status == diagnostics.STALE_CLEAN


def test_the_comparison_baseline_skips_a_failed_or_unfinished_runs_reading():
    good = _run("2026-11-30", hours=30)
    _snapshot(good)
    failed = _run(
        "2026-12-01-manual", trigger=SyncTrigger.MANUAL, status=SyncRunStatus.FAILED, hours=2
    )
    _snapshot(failed)
    running = _run(
        "2026-12-01-b", trigger=SyncTrigger.MANUAL, status=SyncRunStatus.RUNNING, hours=1
    )
    _snapshot(running)
    run, _view = parity_fresh.stored_reading()
    assert run == good


def test_a_review_only_reading_is_an_eligible_baseline_as_the_engine_treats_it():
    good = _run("2026-11-30", hours=30)
    _snapshot(good)
    held = _run("2026-12-01", status=SyncRunStatus.REVIEW_ONLY, hours=2)
    _snapshot(held)
    run, _view = parity_fresh.stored_reading()
    assert run == held
    assert LovableParityReport.objects.count() == 0
