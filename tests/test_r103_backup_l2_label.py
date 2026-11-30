"""r103: the backup set's level-2 label comes from the set the run kept, not from `verified`.

A sync run keeps its `backup_set` only after `lovable_sync.backup_set_problem` proved the set
VERIFIED-L2 with its dump's SHA-256; a refused set is saved as "" with the error
`NO_VERIFIED_BACKUP[: <code>]`. `LovableSyncRun.verified` is the sync's own read-back of the
Teemad it applied. Before r103 Haldus → Lovable and the integration status's backup row read
`verified` as the backup's level, so a night whose read-back failed said its proven set was
«ei ole 2. tasemel kinnitatud». Synthetic records only."""

from __future__ import annotations

import datetime as dt

import pytest
from django.utils import timezone

from app.core import integration_status
from app.legacy_import import lovable_diagnostics as diagnostics
from app.legacy_import.lovable_sync import NO_BACKUP
from app.legacy_import.lovable_sync_models import (
    LovableSyncRun,
    SyncMode,
    SyncRunStatus,
    SyncTrigger,
)

pytestmark = pytest.mark.django_db
NOW = timezone.now()
SET = "sets/20261130T000000Z"
VERIFY_ERROR = (
    "VERIFY: an applied Teema does not read back as written; the run stopped writing"
    " (3 Teema(d) not written after it)."
)


def _run(key: str, *, hours: float = 2, **fields) -> LovableSyncRun:
    started = NOW - dt.timedelta(hours=hours)
    values = {
        "run_key": key,
        "trigger": SyncTrigger.SCHEDULED,
        "mode": SyncMode.APPLY,
        "status": SyncRunStatus.SUCCEEDED,
        "started_at": started,
        "finished_at": started + dt.timedelta(minutes=5),
        "snapshot_taken_at": started,
        "mapping_version": "x",
        "verified": True,
        "counts": {},
    }
    values.update(fields)
    return LovableSyncRun.objects.create(**values)


def _readback_failed() -> LovableSyncRun:
    return _run(
        "readback-failed",
        status=SyncRunStatus.FAILED,
        backup_set=SET,
        verified=False,
        error=VERIFY_ERROR,
        counts={"verify_failed": 1, "not_executed": 3},
    )


def _refused(code: str) -> LovableSyncRun:
    return _run(
        "refused",
        status=SyncRunStatus.REVIEW_ONLY,
        backup_set="",
        verified=True,
        error=code,
    )


def _source(key: str) -> integration_status.Source:
    return next(s for s in integration_status.sources(NOW) if s.key == key)


# -- Haldus → Lovable diagnostics -------------------------------------------------------------


def test_a_proven_set_is_level_2_confirmed_even_when_the_read_back_failed() -> None:
    _readback_failed()
    found = diagnostics.collect(NOW)
    assert found.backup == (SET, "ok", "Komplekt on 2. tasemel kinnitatud.")
    # The read-back failure is still told, as itself: the run's error and its count.
    assert found.attempt is not None and found.attempt.error.startswith("VERIFY:")
    assert ("Tagasilugemise ebaõnnestumised", 1) in found.problems


@pytest.mark.parametrize("code", [NO_BACKUP, f"{NO_BACKUP}: PROOF_DUMP"])
def test_a_refused_set_is_not_confirmed_and_names_its_refusal(code: str) -> None:
    _refused(code)
    name, state, line = diagnostics.collect(NOW).backup
    assert (name, state) == ("—", "problem")
    assert "ei ole 2. tasemel kinnitatud" in line and code in line


def test_a_run_without_a_set_and_without_a_refusal_stays_unknown() -> None:
    _run("compare", backup_set="", error="")
    assert diagnostics.collect(NOW).backup[1] == "unknown"


# -- integration status: backup row and Lovable row --------------------------------------------


def test_the_backup_row_counts_a_proven_set_whatever_the_read_back_said() -> None:
    run = _readback_failed()
    backup = _source("backup")
    assert backup.state == integration_status.OK
    assert backup.last_success == run.started_at
    assert "2. tasemel" not in backup.line
    # The read-back failure is the Lovable row's, and it is reported there.
    lovable = _source("lovable")
    assert lovable.state == integration_status.ATTENTION
    assert SyncRunStatus.FAILED.label in lovable.line


def test_the_backup_row_reports_a_refused_set_with_its_code() -> None:
    proven = _run("earlier", hours=26, backup_set=SET)
    refused = _refused(f"{NO_BACKUP}: PROOF_LEVEL")
    backup = _source("backup")
    assert backup.state == integration_status.ATTENTION
    assert "ei ole 2. tasemel kinnitatud" in backup.line and "PROOF_LEVEL" in backup.line
    assert backup.last_attempt == refused.started_at
    assert backup.last_success == proven.started_at


def test_the_backup_row_with_only_a_refused_set_has_no_success() -> None:
    _refused(NO_BACKUP)
    backup = _source("backup")
    assert backup.state == integration_status.ATTENTION
    assert backup.last_success is None and NO_BACKUP in backup.line
