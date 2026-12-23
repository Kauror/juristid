"""The host's scripts read the instance role too (docs/adr/0271, `lib.sh instance_role`).

In a test instance the nightly cycle, the Lovable runner, the monitor and the nightly
backup do nothing and end well: no container is started, nobody is alerted, nothing is
sent. With no role, or `live`, they do what they always did. With a role that is a mistake
the first two refuse, the last two work, and all of them say so. Run for real under bash
against the fake `docker`, `curl` and `notify` of the suites that own each script.
"""

from __future__ import annotations

import os
import re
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

TEST = ["test", "TEST", '"test"']
UNREADABLE = "(the file cannot be read)"
#: `docker run --env-file` keeps a trailing comment, so it is part of the value.
MISTAKES = ["tset", "live,test", "live # the real one", "test # a copy", UNREADABLE]


def _role_file(directory: Path, value: str | None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "juristid.env"
    if value == UNREADABLE:  # `cat` fails on a directory for root too, unlike on mode 000
        path.mkdir()
        return path
    line = "" if value is None else f"JURISTID_INSTANCE_ROLE={value}\n"
    path.write_text(f"DEBUG=0\n{line}", encoding="utf-8", newline="\n")
    return path


def _reads(path: Path) -> tuple[str, str]:
    script = (
        f'. "{LIB.as_posix()}"; f="{path.as_posix()}"; instance_role "$f"; '
        'echo "|$(instance_kind "$f")"'
    )
    done = subprocess.run(  # noqa: S603
        [BASH, "-c", script], capture_output=True, text=True, timeout=60, check=True
    )
    role, kind = done.stdout.split("|")
    return role.strip(), kind.strip()


@pytest.mark.parametrize(
    ("text", "role", "kind"),
    [
        ("", "", "live"),
        ("JURISTID_INSTANCE_ROLE=\n", "", "live"),
        ("JURISTID_INSTANCE_ROLE=live\n", "live", "live"),
        ("JURISTID_INSTANCE_ROLE= Live \r\n", "live", "live"),
        ("JURISTID_INSTANCE_ROLE='test'\n", "test", "test"),
        ("#JURISTID_INSTANCE_ROLE=test\n", "", "live"),
        ("JURISTID_INSTANCE_ROLE=live\nJURISTID_INSTANCE_ROLE=test\n", "test", "test"),
        ("JURISTID_INSTANCE_ROLE=tset\n", "tset", "unknown"),
        ("JURISTID_INSTANCE_ROLE_OLD=test\n", "", "live"),
        ("JURISTID_INSTANCE_ROLE=live # the real one\n", "live#therealone", "unknown"),
        ("JURISTID_INSTANCE_ROLE=test # a copy\n", "test#acopy", "unknown"),
    ],
)
def test_the_scripts_read_the_role_as_the_application_does(tmp_path, text, role, kind):
    path = tmp_path / "juristid.env"
    path.write_bytes(text.encode())
    assert _reads(path) == (role, kind)
    assert _reads(tmp_path / "no-such-file") == ("", "live")
    assert _reads(_role_file(tmp_path / "config", UNREADABLE)) == ("unreadable", "unknown")


# -- the nightly cycle ---------------------------------------------------------------


@pytest.mark.parametrize("arguments", [(), ("--manual",)])
@pytest.mark.parametrize("value", TEST)
def test_a_test_instance_has_no_nights(host, value, arguments):  # noqa: F811
    _role_file(host["appdata"] / "config", value)
    result = cycle.run(host, *arguments)
    assert result.returncode == 0, result.stderr
    assert cycle.calls(host) == []
    done = list(host["state"].glob("*.completed"))
    assert len(done) == 1 and done[0].read_text().startswith("not-live ")
    assert not list(host["state"].glob("*.started"))


@pytest.mark.parametrize("value", MISTAKES)
def test_a_mistaken_role_is_a_refused_night_and_not_a_finished_one(host, value):  # noqa: F811
    _role_file(host["appdata"] / "config", value)
    result = cycle.run(host)
    assert result.returncode == 1
    assert cycle.calls(host) == []
    refused = list(host["state"].glob("*.refused"))
    assert len(refused) == 1 and " role: " in refused[0].read_text()
    assert not list(host["state"].glob("*.completed"))
    assert "REFUSED" in cycle.run(host, "--plan").stdout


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
@pytest.mark.parametrize("value", TEST)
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


@pytest.mark.parametrize("value", MISTAKES)
def test_a_mistaken_role_is_reported_and_everything_is_still_checked(
    world,  # noqa: F811
    tmp_path,
    value,
):
    _role_file(tmp_path / "appdata" / "config", value)
    monitor._run(world, "--tier", "fast", STUB_DOWN="web")
    sent = monitor._sent(world)
    assert any("CRIT instance_role" in line for line in sent)
    assert any("CRIT containers" in line for line in sent)
    assert not any("tset" in line or "real one" in line for line in sent)


def test_the_monitor_names_a_night_refused_for_its_role(tmp_path):
    """The two scripts agree on the line the refused night leaves."""
    cycle_text = (LIB.parent / "juristid-nightly-cycle.sh").read_text(encoding="utf-8")
    monitor_text = (LIB.parent / "juristid-monitor.sh").read_text(encoding="utf-8")
    assert "printf 'refused %s role: " in cycle_text
    pattern = "^refused [^ ]* role: "
    assert f"grep -q '{pattern}'" in monitor_text
    assert re.match(pattern, "refused 2026-12-23T22:00:00Z role: JURISTID_INSTANCE_ROLE")
    assert not re.match(pattern, "refused 2026-12-23T22:00:00Z held by: owner=release")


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


@pytest.mark.parametrize("value", MISTAKES)
def test_a_mistaken_role_stops_the_sync_as_a_failure(tmp_path, no_docker, value):
    _role_file(tmp_path / "appdata" / "config", value)
    for arguments in ((), ("--on-demand",)):
        done = subprocess.run(  # noqa: S603
            [BASH, str(SYNC), *arguments],
            capture_output=True,
            text=True,
            timeout=60,
            env=no_docker,
            check=False,
        )
        assert done.returncode == 1
    assert not (tmp_path / "docker-calls").exists()
    logs = list((tmp_path / "appdata" / "l100" / "sync" / "logs").glob("*.log"))
    assert [log.name.rsplit("-", 1)[1] for log in logs] == ["scheduled.log"]
    assert " FAIL " in logs[0].read_text(encoding="utf-8")  # what the monitor looks for


@pytest.mark.parametrize(
    ("value", "runs", "told"),
    [
        *((value, False, False) for value in TEST),
        ("live", True, False),
        (None, True, False),
        *((value, True, True) for value in MISTAKES),
    ],
)
def test_the_nightly_backup_rests_only_in_a_test_instance(tmp_path, no_docker, value, runs, told):
    notify = tmp_path / "bin" / "notify"
    notify.write_text(
        f'#!/usr/bin/env bash\necho "$*" >> "{(tmp_path / "told").as_posix()}"\n',
        encoding="utf-8",
        newline="\n",
    )
    notify.chmod(0o755)
    no_docker["JURISTID_NOTIFY"] = notify.as_posix()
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
    assert (tmp_path / "ran").exists() is runs
    assert ("not the live instance" in done.stdout) is not runs
    assert (tmp_path / "told").exists() is told
    if told:
        assert "instance role is wrong" in (tmp_path / "told").read_text(encoding="utf-8")
