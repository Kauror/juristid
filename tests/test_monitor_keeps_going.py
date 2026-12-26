"""The host monitor finishes its run and says what it could not say yesterday.

Driven like tests/test_secres_monitor.py: the real script under bash with stub
programs on PATH. Nothing reaches a host, Docker or the network.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from tests.test_secres_monitor import (  # noqa: F401 (the fixture)
    _fresh_set,
    _run,
    _sent,
    _stamp,
    world,
)


def _daily(mon: dict, **overrides: str):
    _fresh_set(mon, _stamp(1))
    return _run(mon, "--tier", "daily", **overrides)


def _docker_first(mon: dict, case: str) -> None:
    """Put one more answer in front of the shared docker stub's own."""
    stub = Path(mon["env"]["PATH"].split(os.pathsep)[0]) / "docker"
    text = stub.read_text(encoding="utf-8")
    first, rest = text.split("\n", 1)
    stub.write_text(f"{first}\n{case}\n{rest}", encoding="utf-8", newline="\n")


def test_no_answer_about_updates_still_ends_in_the_advisory_warning(world, tmp_path):  # noqa: F811
    keys = tmp_path / "ai.env"
    keys.write_text("X=1\n", encoding="utf-8")
    with world["env_file"].open("a", encoding="utf-8", newline="\n") as env:
        env.write(
            f"MONITOR_UPDATE_WATCH_URL=https://api.example.test/i\nMONITOR_AI_ENV_FILE={keys}\n"
        )
    today = time.strftime("%Y-%m-%d", time.gmtime())
    body = json.dumps([{"title": f"Update watch: 2 security, 3 updates ({today})"}], indent=1)
    result = _daily(world, STUB_CURL_BODY=body, STUB_ASSESSMENT="")
    assert result.returncode == 0, result.stderr
    assert any("WARN updates" in line for line in _sent(world)), _sent(world)


def _refusals(mon: dict) -> list[Path]:
    return sorted(mon["state"].glob("refused-*"))


def _an_hour_later(mon: dict) -> None:
    for refusal in _refusals(mon):
        then = time.time() - 61 * 60
        os.utime(refusal, (then, then))


def _said(mon: dict, what: str) -> int:
    return len([line for line in _sent(mon) if what in line])


def test_an_alert_the_notifier_refused_is_sent_again_an_hour_later(world):  # noqa: F811
    for _turn in range(3):
        run = _run(world, "--tier", "fast", STUB_DOWN="web", STUB_NOTIFY_RC="1")
        assert run.returncode == 0, run.stderr
    assert _said(world, "CRIT containers") == 1
    _an_hour_later(world)
    _run(world, "--tier", "fast", STUB_DOWN="web")
    assert _said(world, "CRIT containers") == 2 and not _refusals(world)
    _run(world, "--tier", "fast", STUB_DOWN="web")
    assert _said(world, "CRIT containers") == 2


def test_another_severity_goes_at_once_after_a_refusal(world):  # noqa: F811
    _run(world, "--tier", "fast", STUB_DOWN="web")
    for _turn in range(3):
        _run(world, "--tier", "fast", STUB_NOTIFY_RC="1")
    assert _said(world, "recovered containers") == 1
    (world["state"] / "containers").write_text("WARN\n", encoding="utf-8")
    _run(world, "--tier", "fast", STUB_DOWN="web")
    assert _said(world, "CRIT containers") == 2


def test_a_refused_daily_repeat_waits_an_hour_too(world):  # noqa: F811
    _run(world, "--tier", "fast", STUB_DOWN="web")
    yesterday = time.time() - 24 * 3600
    os.utime(world["state"] / "containers", (yesterday, yesterday))
    for _turn in range(3):
        _run(world, "--tier", "fast", STUB_DOWN="web", STUB_NOTIFY_RC="1")
    assert _said(world, "CRIT containers") == 2


@pytest.mark.parametrize(("size", "warned"), [(20, True), (4096, False)])
def test_a_nearly_empty_database_dump_is_said(world, size, warned):  # noqa: F811
    dump = world["dumps"] / f"juristid-main-db-juristid-{_stamp(2)}.sql.gz"
    dump.write_bytes(b"x" * size)
    # The small file beside it is small every night and says nothing.
    (world["dumps"] / f"juristid-main-db-globals-{_stamp(2)}.sql.gz").write_bytes(b"x" * 20)
    _daily(world)
    said = [line for line in _sent(world) if "WARN dump_age" in line]
    assert bool(said) is warned, said


def test_every_kept_log_is_counted(world):  # noqa: F811
    result = _daily(world)
    [line] = [line for line in result.stdout.splitlines() if "errors: log error lines" in line]
    for service in ("web", "mcp", "mcp-writer", "intake-parser", "batch-parser", "file-scanner"):
        assert f" {service}=" in line


@pytest.mark.parametrize(("setting", "warned"), [("0", True), ("1", False)])
def test_a_virus_check_nobody_watches_is_said(world, setting, warned):  # noqa: F811
    _docker_first(
        world,
        'case "$*" in "inspect -f {{.State.Status}} "*) echo running; exit 0 ;; esac',
    )
    with world["env_file"].open("a", encoding="utf-8", newline="\n") as env:
        env.write(f"MONITOR_SCANNER_PROFILE_ON={setting}\n")
    _daily(world)
    said = [line for line in _sent(world) if "WARN scanner_watch" in line]
    assert bool(said) is warned, said
