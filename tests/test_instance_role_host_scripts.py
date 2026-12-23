"""The host's scripts read the instance role too (docs/adr/0271, `lib.sh instance_role`).

In a test instance the nightly cycle, the Lovable runner, the monitor and the nightly
backup do nothing and end well: no container is started, nobody is alerted, nothing is
sent. With no role, or `live`, they do what they always did. Run for real under bash
against the fake `docker`, `curl` and `notify` of the suites that own each script.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from django.conf import settings

from tests import test_nightly_cycle_script as cycle
from tests import test_secres_monitor as monitor
from tests.test_nightly_cycle_script import host  # noqa: F401 - a fixture
from tests.test_secres_monitor import world  # noqa: F401 - a fixture

ROOT = Path(settings.BASE_DIR)
LIB = ROOT / "scripts" / "deploy" / "lib.sh"
SYNC = ROOT / "scripts" / "deploy" / "juristid-lovable-sync.sh"
NIGHTLY_BACKUP = ROOT / "deploy" / "unraid-main" / "cron" / "juristid-backup-nightly.sh"
BASH = shutil.which("bash") or "bash"

CLOSED = ["test", "TEST", '"test"', "tset", "live,test"]


def _role_file(directory: Path, value: str | None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "juristid.env"
    line = "" if value is None else f"JURISTID_INSTANCE_ROLE={value}\n"
    path.write_text(f"DEBUG=0\n{line}", encoding="utf-8", newline="\n")
    return path


def _reads(path: Path) -> tuple[str, bool]:
    script = (
        f'. "{LIB.as_posix()}"; f="{path.as_posix()}"; instance_role "$f"; '
        'if instance_is_closed "$f"; then echo "|closed"; else echo "|open"; fi'
    )
    done = subprocess.run(  # noqa: S603
        [BASH, "-c", script], capture_output=True, text=True, timeout=60, check=True
    )
    role, state = done.stdout.strip().split("|")
    return role, state == "closed"


@pytest.mark.parametrize(
    ("text", "role", "closed"),
    [
        ("", "", False),
        ("JURISTID_INSTANCE_ROLE=\n", "", False),
        ("JURISTID_INSTANCE_ROLE=live\n", "live", False),
        ("JURISTID_INSTANCE_ROLE= Live \r\n", "live", False),
        ("JURISTID_INSTANCE_ROLE='test'\n", "test", True),
        ("#JURISTID_INSTANCE_ROLE=test\n", "", False),
        ("JURISTID_INSTANCE_ROLE=live\nJURISTID_INSTANCE_ROLE=test\n", "test", True),
        ("JURISTID_INSTANCE_ROLE=tset\n", "tset", True),
        ("JURISTID_INSTANCE_ROLE_OLD=test\n", "", False),
    ],
)
def test_the_scripts_read_the_role_as_the_application_does(tmp_path, text, role, closed):
    path = tmp_path / "juristid.env"
    path.write_bytes(text.encode())
    assert _reads(path) == (role, closed)
    assert _reads(tmp_path / "no-such-file") == ("", False)


# -- the nightly cycle ---------------------------------------------------------------


@pytest.mark.parametrize("arguments", [(), ("--manual",)])
@pytest.mark.parametrize("value", CLOSED)
def test_a_test_instance_has_no_nights(host, value, arguments):  # noqa: F811
    _role_file(host["appdata"] / "config", value)
    result = cycle.run(host, *arguments)
    assert result.returncode == 0, result.stderr
    assert cycle.calls(host) == []
    done = list(host["state"].glob("*.completed"))
    assert len(done) == 1 and done[0].read_text().startswith("not-live ")
    assert not list(host["state"].glob("*.started"))


def test_the_plan_says_a_test_instance_runs_nothing(host):  # noqa: F811
    _role_file(host["appdata"] / "config", "test")
    assert "TEST INSTANCE" in cycle.run(host, "--plan").stdout
    _role_file(host["appdata"] / "config", "live")
    assert "TEST INSTANCE" not in cycle.run(host, "--plan").stdout


@pytest.mark.parametrize("value", [None, "live"])
def test_the_live_instances_night_is_as_before(host, value):  # noqa: F811
    _role_file(host["appdata"] / "config", value)
    result = cycle.run(host, JURISTID_NIGHTLY_LANES_AFTER="0")
    assert result.returncode == 0, result.stderr
    assert "start lovable " in cycle.calls(host)


# -- the monitor ---------------------------------------------------------------------


@pytest.mark.parametrize("tier", ["fast", "daily", "weekly"])
@pytest.mark.parametrize("value", ["test", "tset"])
def test_a_test_instance_alerts_nobody(world, tmp_path, tier, value):  # noqa: F811
    """`web` is down and there is no backup: the live instance would send several alerts."""
    _role_file(tmp_path / "appdata" / "config", value)
    result = monitor._run(world, "--tier", tier, STUB_DOWN="web")
    assert result.returncode == 0, result.stderr
    assert "not the live instance" in result.stdout
    assert monitor._sent(world) == []
    assert not (world["state"] / "sent.log").exists()


def test_the_live_instances_monitor_still_alerts(world, tmp_path):  # noqa: F811
    _role_file(tmp_path / "appdata" / "config", "live")
    monitor._run(world, "--tier", "fast", STUB_DOWN="web")
    assert any("web" in line for line in monitor._sent(world))


def test_a_release_can_still_copy_the_logs_aside(world, tmp_path):  # noqa: F811
    _role_file(tmp_path / "appdata" / "config", "test")
    result = monitor._run(world, "--tier", "logs", STUB_LOG_LINES="hello")
    assert result.returncode == 0, result.stderr
    assert list((tmp_path / "appdata" / "app-logs").glob("*.log"))


# -- the Lovable runner and the nightly backup -----------------------------------------


@pytest.fixture
def no_docker(tmp_path: Path) -> dict[str, str]:
    """A `docker` that only notes it was called."""
    stub = tmp_path / "bin" / "docker"
    stub.parent.mkdir()
    stub.write_text(
        '#!/usr/bin/env bash\necho "$*" >> "$DOCKER_CALLS"\nexit 1\n',
        encoding="utf-8",
        newline="\n",
    )
    stub.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{stub.parent}{os.pathsep}{os.environ['PATH']}",
        "DOCKER_CALLS": (tmp_path / "docker-calls").as_posix(),
        "JURISTID_SYNC_APPDATA": (tmp_path / "appdata").as_posix(),
        "JURISTID_SYNC_LOCK": (tmp_path / "sync.lock").as_posix(),
        "JURISTID_HOST_LOCK": (tmp_path / "host-lock").as_posix(),
        "JURISTID_NOTIFY": (tmp_path / "no-notify").as_posix(),
    }


@pytest.mark.parametrize("arguments", [(), ("--manual",), ("--on-demand",)])
def test_a_test_instance_never_reads_the_older_register(tmp_path, no_docker, arguments):
    _role_file(tmp_path / "appdata" / "config", "test")
    done = subprocess.run(  # noqa: S603
        [BASH, str(SYNC), *arguments],
        capture_output=True,
        text=True,
        timeout=60,
        env=no_docker,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert not (tmp_path / "docker-calls").exists()
    assert not (tmp_path / "host-lock").exists()
    logs = list((tmp_path / "appdata" / "l100" / "sync" / "logs").glob("*.log"))
    if arguments == ("--on-demand",):
        assert logs == []  # it fires every few minutes; an idle firing keeps no log
    else:
        assert "not the live instance" in logs[0].read_text(encoding="utf-8")


@pytest.mark.parametrize(("value", "skips"), [("test", True), ("live", False), (None, False)])
def test_the_nightly_backup_is_the_live_instances(tmp_path, no_docker, value, skips):
    _role_file(tmp_path / "appdata" / "config", value)
    repo = tmp_path / "repo" / "scripts" / "deploy"
    repo.mkdir(parents=True)
    for name in ("juristid-backup.sh", "juristid-check-backup-age.sh", "juristid-retention.sh"):
        (repo / name).write_text(
            f'echo {name} >> "{(tmp_path / "ran").as_posix()}"\n', encoding="utf-8", newline="\n"
        )
    (tmp_path / "backups" / "sets").mkdir(parents=True)
    done = subprocess.run(  # noqa: S603
        [
            BASH,
            str(NIGHTLY_BACKUP),
            *("--repo", (tmp_path / "repo").as_posix()),
            *("--data-root", (tmp_path / "appdata").as_posix()),
            *("--backup-root", (tmp_path / "backups").as_posix()),
            *("--log-dir", (tmp_path / "logs").as_posix()),
            *("--rpo-hours", "24"),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        env=no_docker,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "ran").exists() is not skips
    assert ("not the live instance" in done.stdout) is skips
