"""The sync suites' backup-proof stub ends with the test that had it (FULL 46363261490).

`tests/conftest.py` stubs `lovable_sync.backup_proof_problem` for the modules that
drive a sync run (`lovable_backup_proof_accepted`). On 30.11 the stub outlived
`tests/test_sync_robustness.py` and four tests of `tests/test_backup_confidentiality.py`,
later in the same shard, read "" from it instead of the real check: a sync test that
puts the real check back with its own ``monkeypatch`` recorded the stub as the value
to restore, and — because pytest-django's autouse fixtures set ``monkeypatch`` up
before the conftest's — restored it after the stub's own context had exited.

The two modules run here in a pytest of their own, in that order, every time: the
shard layout of the day decides nothing (`tests/isolation_cases/`).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from django.conf import settings

ROOT = Path(settings.BASE_DIR)
CASES = ROOT / "tests" / "isolation_cases"


def test_a_sync_test_that_puts_the_real_proof_check_back_leaves_it_for_the_next_module():
    """Regression: FULL 46363261490 — after a sync test re-sets the real check with
    its own ``monkeypatch``, the next (non-sync) module reads the real check."""
    environment = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    run = subprocess.run(  # noqa: S603 - a fixed interpreter and repository paths
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-o",
            "python_files=*_case.py",
            "-q",
            str(CASES / "sync_repatch_case.py"),
            str(CASES / "plain_probe_case.py"),
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    report = run.stdout + run.stderr
    assert run.returncode == 0, report
    assert "2 passed" in report, report
