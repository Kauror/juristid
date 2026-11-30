"""A sync-suite module (it holds ``lovable_sync``, one of `_SYNC_RUNNERS` in
`tests/conftest.py`), so the conftest stubs the backup-proof check here; the test
puts the real check back with its own ``monkeypatch``, as
`tests/test_sync_robustness.py` does for DR-05."""

from __future__ import annotations

from app.legacy_import import lovable_sync
from app.legacy_import.lovable_sync import backup_proof_problem as REAL_BACKUP_PROOF


def test_a_sync_test_puts_the_real_proof_check_back_with_its_own_monkeypatch(monkeypatch):
    assert lovable_sync.backup_proof_problem is not REAL_BACKUP_PROOF  # the stub is in force
    monkeypatch.setattr(lovable_sync, "backup_proof_problem", REAL_BACKUP_PROOF)
    assert lovable_sync.backup_proof_problem is REAL_BACKUP_PROOF
