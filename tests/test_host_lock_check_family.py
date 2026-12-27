"""`ops/kit/host-lock-check.sh` knows every host script that takes the host lock.

It calls a lock left behind removable only when none of them runs, so a script it does not
know could still be at work. The script that asks is not counted: d1 runs the check itself.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
CHECK = ROOT / "ops" / "kit" / "host-lock-check.sh"
BASH = shutil.which("bash") or "bash"


def _lock_takers() -> list[str]:
    """Every script that claims the lock, by lib.sh's function or by hand."""
    scripts = [
        *(ROOT / "scripts").glob("deploy/*.sh"),
        *(ROOT / "scripts").glob("maintenance/*.sh"),
    ]
    claims = re.compile(r"^\s*(?:if ! )?take_host_lock ", re.M)
    return sorted(
        path.name
        for path in scripts
        if path.name != "lib.sh" and claims.search(path.read_text(encoding="utf-8"))
    )


def _check(tmp_path: Path, processes: str) -> subprocess.CompletedProcess[str]:
    """The report on a lock whose owner has gone, with these processes on the host.

    ME in the table is the check's own process id."""
    fakes = tmp_path / "bin"
    fakes.mkdir()
    (tmp_path / "table").write_text(processes, encoding="utf-8", newline="\n")
    (tmp_path / "lock").write_text(
        "owner=root@host kit=r1 token=r96 d1 pid=99999999 2026-12-04T05:14:02Z\n",
        encoding="utf-8",
        newline="\n",
    )
    stub = fakes / "ps"
    stub.write_text(
        '#!/usr/bin/env bash\nsed "s/ME/$CHECK_PID/g" "$TABLE"\n', encoding="utf-8", newline="\n"
    )
    stub.chmod(0o755)
    return subprocess.run(  # noqa: S603 - a fixed interpreter and a repository script
        [BASH, "-c", 'export CHECK_PID=$$; exec bash "$1"', "sh", CHECK.as_posix()],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
        env={
            **os.environ,
            "PATH": f"{fakes}{os.pathsep}{os.environ['PATH']}",
            "TABLE": (tmp_path / "table").as_posix(),
            "HOST_LOCK": (tmp_path / "lock").as_posix(),
            "CYCLE_LOCK": (tmp_path / "no-cycle").as_posix(),
        },
    )


def _process(pid: str, parent: str, command: str) -> str:
    return f"{pid} {parent} Sun Dec 27 04:00:00 2026 {command}\n"


def test_the_scripts_that_take_the_lock_are_found() -> None:
    assert {"juristid-backup.sh", "juristid-restore.sh", "juristid-update.sh"} <= set(
        _lock_takers()
    )


@pytest.mark.parametrize("script", [*_lock_takers(), "d1-gates.sh", "d2-migrate.sh"])
def test_a_lock_is_not_called_stale_while_a_script_that_takes_it_runs(
    tmp_path: Path, script: str
) -> None:
    done = _check(tmp_path, _process("70001", "1", f"bash /srv/release/{script} --x"))
    assert done.returncode == 5, done.stdout + done.stderr
    assert script in done.stdout


def test_the_script_that_asks_and_its_subshells_are_not_another_run(tmp_path: Path) -> None:
    done = _check(
        tmp_path,
        _process("70000", "1", "-bash")
        + _process("70001", "70000", "bash /srv/release/d1-gates.sh")
        + _process("70002", "70001", "bash /srv/release/d1-gates.sh")
        + _process("ME", "70001", "bash /srv/release/host-lock-check.sh")
        + _process("70003", "1", "sleep 60"),
    )
    assert done.returncode == 4, done.stdout + done.stderr


def test_a_script_started_from_the_same_shell_is_another_run(tmp_path: Path) -> None:
    done = _check(
        tmp_path,
        _process("70000", "1", "-bash")
        + _process("70001", "70000", "bash /srv/juristid-restore.sh")
        + _process("ME", "70000", "bash /srv/release/host-lock-check.sh"),
    )
    assert done.returncode == 5, done.stdout + done.stderr
