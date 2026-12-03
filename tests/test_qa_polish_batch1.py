"""QA polishing batch 1 (owner, 1.12.2026): what the manual Lovable sync of 1.12 showed.

QA-01 parity and source freshness read the newest synchronisation, nightly or «Sünkrooni nüüd»;
      the nightly cycle keeps its own watch.
QA-02 a comparison a later synchronisation has superseded is history, not a current problem;
      its rows stay as evidence.
QA-03 an optional part switched off by decision is said as switched off, not as a failure.
QA-04 Osakond names a colleague one way on the whole page.

Synthetic records only.
"""

from __future__ import annotations

import datetime as dt
from datetime import date

import pytest
from django.http import QueryDict
from django.test import RequestFactory
from django.utils import timezone

from app.core import integration_status
from app.haldus import overview
from app.legacy_import import lovable_diagnostics as diagnostics
from app.legacy_import import lovable_observability as obs
from app.legacy_import import parity_fresh, sync_admin
from app.legacy_import.lovable_observation_models import AuditAccess
from app.legacy_import.lovable_sync_models import (
    SYNC_TRIGGERS,
    LovableParityReport,
    LovableSyncControl,
    LovableSyncRun,
    LovableSyncSnapshot,
    SyncMode,
    SyncRunStatus,
    SyncTrigger,
)
from app.matters import calendar as cal
from app.matters.department_dashboard import department_colleague_names
from app.workflow.enums import ActionKind, DatePrecision, DateSemantics
from tests import factories
from tests.lovable_observability_support import observation_run

pytestmark = pytest.mark.django_db
NOW = timezone.now()


def _run(key, *, trigger=SyncTrigger.SCHEDULED, status=SyncRunStatus.SUCCEEDED, hours=2.0, **kw):
    started = NOW - dt.timedelta(hours=hours)
    values = {
        "run_key": key,
        "trigger": trigger,
        "mode": SyncMode.APPLY,
        "status": status,
        "started_at": started,
        "finished_at": started + dt.timedelta(minutes=2),
        "snapshot_taken_at": started,
        "mapping_version": "x",
        "backup_set": "sets/20261201T095708Z",
        "verified": True,
        "counts": {},
    }
    values.update(kw)
    return LovableSyncRun.objects.create(**values)


def _snapshot(run):
    return LovableSyncSnapshot.objects.create(
        run=run, taken_at=run.snapshot_taken_at, sha256=run.run_key[:1] * 64, document={}
    )


COUNTS_CLEAN = {"MATCH": 100, "EXPLAINED_DIFFERENCE": 5, "HELD": 0, "MISMATCH": 0, "UNVERIFIED": 0}


def _report(taken, **kw):
    values = {
        "at": taken + dt.timedelta(minutes=30),
        "mode": "full",
        "source": "snapshot",
        "snapshot_taken_at": taken,
        "snapshot_sha256": "a" * 64,
        "run_key": "k",
        "teemad": 30,
        "eligible": 30,
        "counts": dict(COUNTS_CLEAN),
    }
    values.update(kw)
    return LovableParityReport.objects.create(**values)


def _source(key):
    return next(s for s in integration_status.sources(NOW) if s.key == key)


# -- QA-01 --------------------------------------------------------------------------------


def test_a_synchronisation_is_the_nightly_run_or_sunkrooni_nuud_never_a_check():
    assert set(SYNC_TRIGGERS) == {SyncTrigger.SCHEDULED, SyncTrigger.MANUAL}


def test_the_stored_parity_reading_is_the_newest_synchronisation_manual_included():
    night = _run("2026-11-30", hours=36)
    _snapshot(night)
    manual = _run("2026-12-01T120105-manual", trigger=SyncTrigger.MANUAL, hours=1)
    _snapshot(manual)
    check = _run("2026-12-01T130000-check", trigger=SyncTrigger.CHECK, hours=0.5)
    _snapshot(check)
    run, _view = parity_fresh.stored_reading()
    assert run == manual


def test_freshness_counts_a_successful_manual_sync_and_its_backup():
    _run("2026-11-30", hours=36)
    manual = _run("2026-12-01T120105-manual", trigger=SyncTrigger.MANUAL, hours=1)
    lovable = _source("lovable")
    assert lovable.last_success == manual.started_at
    assert lovable.state == integration_status.OK, lovable.line
    backup = _source("backup")
    assert backup.last_success == manual.started_at
    assert backup.state == integration_status.OK, backup.line


def test_a_failed_night_still_needs_attention_after_a_manual_sync():
    """The nightly cycle keeps its own watch: a manual success does not hide a failed night."""
    _run("2026-12-01", status=SyncRunStatus.FAILED, hours=10, snapshot_taken_at=None)
    _run("2026-12-01T120105-manual", trigger=SyncTrigger.MANUAL, hours=1)
    lovable = _source("lovable")
    assert lovable.state == integration_status.ATTENTION
    assert "öine" in lovable.line


def test_a_check_never_makes_the_source_fresh():
    _run("2026-11-29", hours=50)
    _run("2026-12-01T130000-check", trigger=SyncTrigger.CHECK, hours=1)
    assert _source("lovable").state == integration_status.ATTENTION


# -- QA-02 --------------------------------------------------------------------------------


def _overview_signal():
    return overview._parity(RequestFactory().get("/haldus/"))


def test_a_mismatch_a_later_sync_superseded_is_history_not_a_current_problem():
    old = _run("2026-11-29", hours=60)
    _report(
        old.snapshot_taken_at,
        counts={**COUNTS_CLEAN, "MISMATCH": 2},
        mismatches=[["2025_205", "commencements"], ["2026_105", "commencements"]],
    )
    _run("2026-12-01T120105-manual", trigger=SyncTrigger.MANUAL, hours=1)
    (view,) = diagnostics.collect(NOW).parity
    assert view.superseded and view.currency == diagnostics.OUTDATED
    assert view.status == diagnostics.HISTORICAL
    assert view.headline.startswith("Varasem võrdlus (") and "praegust seisu" in view.headline
    # The evidence is kept: the rows are still listed, and the report row is untouched.
    assert {d.reference for d in view.discrepancies} == {"2025_205", "2026_105"}
    assert LovableParityReport.objects.get().mismatches
    signal = _overview_signal()
    assert signal.state != overview.PROBLEM
    assert "varasem" in signal.text and "Ajakohast võrdlust" in signal.text


def test_a_mismatch_on_the_newest_reading_stays_a_problem():
    run = _run("2026-12-01", hours=2)
    _report(
        run.snapshot_taken_at,
        counts={**COUNTS_CLEAN, "MISMATCH": 1},
        mismatches=[["2099_3", "owner"]],
    )
    (view,) = diagnostics.collect(NOW).parity
    assert view.status == diagnostics.MISMATCH and view.currency == diagnostics.CURRENT
    assert _overview_signal().state == overview.PROBLEM


def test_an_aged_mismatch_with_no_newer_reading_is_not_called_history():
    """Nights that stopped do not turn a finding into history: nothing has moved past it."""
    run = _run("2026-11-29", hours=60)
    _report(
        run.snapshot_taken_at,
        counts={**COUNTS_CLEAN, "MISMATCH": 1},
        mismatches=[["2099_3", "owner"]],
    )
    (view,) = diagnostics.collect(NOW).parity
    assert view.status == diagnostics.MISMATCH and view.currency == diagnostics.OUTDATED
    assert not view.superseded
    assert _overview_signal().state == overview.PROBLEM


# -- QA-03 --------------------------------------------------------------------------------


def _control(observe):
    LovableSyncControl.objects.update_or_create(
        pk=1, defaults={"mode": SyncMode.APPLY, "observe": observe}
    )


@pytest.fixture
def reader():
    return factories.UserFactory(display_name="Lugeja Näidis")


def test_observation_switched_off_is_said_as_switched_off_not_as_a_warning(reader):
    _control(observe=False)
    _run("2026-12-01", hours=2)
    status = obs.status(reader, now=NOW)
    assert "Laiem vaatlus (kõik Lovable'i teemad) on välja lülitatud." in status.disabled
    assert not any("Laiem vaatlus" in line for line in status.warnings)
    panel = sync_admin.lovable_panel(reader, now=NOW)
    assert panel.disabled == status.disabled


def test_a_change_history_never_authorised_is_disabled_one_that_fails_is_a_warning(reader):
    _control(observe=True)
    _run("2026-12-01", hours=2)
    observation_run(NOW - dt.timedelta(hours=1), audit=AuditAccess.DISABLED)
    status = obs.status(reader, now=NOW)
    assert any("muutmisajalugu" in line for line in status.disabled)
    assert not any("muutmisajalugu" in line for line in status.warnings)

    observation_run(
        NOW - dt.timedelta(minutes=10), audit=AuditAccess.UNAVAILABLE, audit_error="HTTP_401"
    )
    status = obs.status(reader, now=NOW)
    assert any("muutmisajalugu" in line for line in status.warnings)


# -- QA-04 --------------------------------------------------------------------------------


def test_osakond_names_a_colleague_by_first_name_and_lengthens_only_a_shared_one():
    marko = factories.DepartmentHeadFactory(display_name="Marko Udras")
    ireen = factories.UserFactory(display_name="Ireen")
    sandra_t = factories.UserFactory(display_name="Sandra Tamm")
    sandra_k = factories.UserFactory(display_name="Sandra Kask")
    names = department_colleague_names()
    assert names[marko.pk] == "Marko"
    assert names[ireen.pk] == "Ireen"
    assert {names[sandra_t.pk], names[sandra_k.pk]} == {"Sandra Tamm", "Sandra Kask"}


def test_the_department_calendar_uses_the_tables_names(monkeypatch):
    today = date(2026, 10, 26)
    monkeypatch.setattr(timezone, "localdate", lambda *a, **k: today)
    marko = factories.DepartmentHeadFactory(display_name="Marko Udras")
    matter = factories.MatterFactory(owner=marko)
    factories.NextActionFactory(
        matter=matter,
        text="Koostan arvamust",
        kind=ActionKind.DO,
        date_semantics=DateSemantics.DEADLINE,
        target_date=date(2026, 10, 28),
        date_precision=DatePrecision.EXACT,
        responsible=marko,
    )
    calendar = cal.build_calendar(
        marko,
        None,
        params=QueryDict(),
        today=today,
        query_for=lambda changes: "?",
    )
    assert [p.name for p in calendar.people] == ["Marko"]
    (event,) = [e for e in calendar.events if e.is_work]
    assert event.person_label == "Marko"
    # A desk calendar is unchanged: it keeps the display name.
    desk = cal.build_calendar(
        marko, marko, params=QueryDict(), today=today, query_for=lambda changes: "?"
    )
    (own,) = [e for e in desk.events if e.is_work]
    assert own.person_label == "Marko Udras"
