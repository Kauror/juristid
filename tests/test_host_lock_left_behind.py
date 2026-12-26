"""The host lock is never left where nobody may take it over, and the release plan names
every service that runs the release image."""

from __future__ import annotations

from pathlib import Path

import pytest
from django.conf import settings

from tests.test_deployment_mcp_release import COMPOSE, LIB, _bash

ROOT = Path(settings.BASE_DIR)
SCANNER_UP = f"{COMPOSE} up -d --no-build --no-deps file-scanner"


def _lib(tmp_path: Path, script: str) -> str:
    lock = (tmp_path / "lock").as_posix()
    return _bash(f'export JURISTID_HOST_LOCK="{lock}"\n. "{LIB.as_posix()}"\n{script}')


def test_a_lock_that_cannot_be_named_is_given_back(tmp_path):
    out = _lib(
        tmp_path,
        # `mkdir` makes the lock with a directory where the owner's name would go.
        'mkdir() { command mkdir "$@" && command mkdir "$1/owner"; }\n'
        "take_host_lock backup && echo TAKEN || echo REFUSED\n",
    )
    assert "REFUSED" in out
    assert not (tmp_path / "lock").exists()


def test_a_dead_clean_ups_lock_is_taken_over(tmp_path):
    out = _lib(
        tmp_path,
        'mkdir "$JURISTID_HOST_LOCK"\n'
        'echo "owner=juristid-release-artifacts pid=99999999 x" > "$JURISTID_HOST_LOCK/owner"\n'
        'touch -d "2 hours ago" "$JURISTID_HOST_LOCK"\n'
        "take_host_lock backup && host_lock_owner\n",
    )
    assert "owner=backup" in out


def test_the_synchronisation_takes_the_lock_the_shared_way():
    text = (ROOT / "scripts/deploy/juristid-lovable-sync.sh").read_text(encoding="utf-8")
    assert "take_host_lock lovable-sync" in text
    assert 'mkdir "$HOST_LOCK"' not in text


@pytest.mark.parametrize("state", ["running", "stopped", "absent"])
def test_the_plan_moves_a_running_virus_check(tmp_path, state):
    out = _lib(
        tmp_path,
        "deployment_plan juristid-main deploy/unraid-main/compose.yml /srv/repo "
        f"{'b' * 40} running running single {state}\n",
    )
    lines = [line.strip() for line in out.splitlines()]
    assert (SCANNER_UP in lines) is (state == "running")
    assert any("leave it stopped" in line for line in lines if "file-scanner" in line) is (
        state == "stopped"
    )


def test_the_off_host_copy_leaves_out_a_set_being_deleted():
    text = (ROOT / "deploy/unraid-main/offhost-backup.sh").read_text(encoding="utf-8")
    assert "--exclude '*.deleting'" in text
