"""The host monitor says when the reader behind «Uus teema» has stood still.

Its container keeps running when that happens, and Docker's own probe asks only every six
hours. The real script under bash, with the stub programs of tests/test_secres_monitor.py.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from django.conf import settings

from tests.test_secres_monitor import MONITOR, _run, _sent, world  # noqa: F401 (the fixture)

NOW = 1_798_000_000


def _reader_answers(mon: dict, answer: str) -> None:
    """The reader's container prints `answer` when it is asked for the mark's time."""
    stub = Path(mon["env"]["PATH"].split(os.pathsep)[0]) / "docker"
    first, rest = stub.read_text(encoding="utf-8").split("\n", 1)
    rest = rest.split("# end of the reader\n")[-1]
    case = f'case "$*" in *intake-reader*heartbeat*) printf "{answer}"; exit 0 ;; esac'
    stub.write_text(f"{first}\n{case}\n# end of the reader\n{rest}", encoding="utf-8", newline="\n")


def _about_the_reader(mon: dict) -> list[str]:
    return [line for line in _sent(mon) if "intake_reader" in line]


def test_a_reader_that_stands_still_is_told_once_and_its_recovery_once(world):  # noqa: F811
    _reader_answers(world, f"{NOW - 5}\\n{NOW}\\n")
    assert _run(world, "--tier", "fast").returncode == 0
    assert _about_the_reader(world) == []

    _reader_answers(world, f"{NOW - 1800}\\n{NOW}\\n")
    assert _run(world, "--tier", "fast").returncode == 0
    assert _run(world, "--tier", "fast").returncode == 0
    (told,) = _about_the_reader(world)
    assert "WARN intake_reader" in told
    assert "30 minutes" in told

    _reader_answers(world, f"{NOW}\\n{NOW}\\n")
    assert _run(world, "--tier", "fast").returncode == 0
    assert "recovered intake_reader" in _about_the_reader(world)[-1]


@pytest.mark.parametrize("answer", ["", "stat: no such file\\n", f"{NOW}\\n"])
def test_no_mark_is_not_an_alarm(world, answer: str):  # noqa: F811
    """A container that has just started has left none yet."""
    _reader_answers(world, answer)
    result = _run(world, "--tier", "fast")
    assert result.returncode == 0, result.stderr
    assert _about_the_reader(world) == []


def test_the_monitor_reads_the_mark_the_reader_leaves():
    """The path is in the script by name; the setting's default is where the reader writes."""
    path = re.search(r"^INTAKE_MARK=(.+)$", MONITOR.read_text(encoding="utf-8"), re.M)
    assert path is not None
    assert Path(path.group(1)).name == "juristid-intake-reader.heartbeat"
    source = (Path(settings.BASE_DIR) / "config" / "settings.py").read_text(encoding="utf-8")
    assert 'tempfile.gettempdir()) / "juristid-intake-reader.heartbeat"' in source
    # The container's own temporary directory; no compose file points TMPDIR elsewhere.
    assert Path(path.group(1)).parts[1:-1] == ("tmp",)
    compose = Path(settings.BASE_DIR) / "deploy" / "unraid-main" / "compose.yml"
    assert "TMPDIR" not in compose.read_text(encoding="utf-8")
    limit = re.search(r"^INTAKE_MARK_MAX_SECONDS=(\d+)$", MONITOR.read_text(encoding="utf-8"), re.M)
    assert limit is not None
    # Longer than the reader's own limit for one file, so a slow file is no alarm.
    assert int(limit.group(1)) >= 2 * 60 * settings.INTAKE_READER_STALE_CLAIM_MINUTES
