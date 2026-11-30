"""A module that drives no sync run (no `_SYNC_RUNNERS` name in it): the real
backup-proof check must be in force here, whatever ran before."""

from __future__ import annotations

from app.legacy_import import lovable_sync as sync_module
from app.legacy_import.lovable_sync import backup_proof_problem as REAL_BACKUP_PROOF


def test_the_next_module_reads_the_real_proof_check():
    assert sync_module.backup_proof_problem is REAL_BACKUP_PROOF
