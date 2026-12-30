"""The `worker` container: three helpers, each on its own (docs/adr/0284)."""

from __future__ import annotations

import io
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command

from app.core import worker_processes
from app.core.management.commands import check_worker

ROOT = Path(__file__).resolve().parents[1]


class _Process:
    """A helper that ends when the test says so."""

    def __init__(self) -> None:
        self.code: int | None = None

    def poll(self) -> int | None:
        return self.code


@pytest.fixture
def started(monkeypatch) -> list[_Process]:
    processes: list[_Process] = []

    def popen(command):
        processes.append(_Process())
        return processes[-1]

    monkeypatch.setattr(worker_processes.subprocess, "Popen", popen)
    return processes


def test_the_helpers_are_the_three_former_containers_with_their_commands() -> None:
    assert {name: helper.run for name, helper in worker_processes.HELPERS.items()} == {
        "searchindex": ("run_search_refresh_worker",),
        "intake-sweeper": ("prune_intake_staging", "--loop"),
        "notifications": ("generate_commencement_reminders", "--loop"),
    }


def test_a_helper_that_ends_is_started_again_and_the_pause_grows(started, tmp_path) -> None:
    child = worker_processes._Child("one", ["x"], tmp_path)
    child.turn(100.0)
    assert (tmp_path / "one").read_text() == "starting 0\n"

    started[0].code = 1
    child.turn(101.0)
    assert (tmp_path / "one").read_text() == "waiting 1\n"
    child.turn(101.5)
    assert len(started) == 1  # one second first
    child.turn(102.0)
    assert len(started) == 2

    started[1].code = 1
    child.turn(103.0)
    child.turn(104.5)
    assert len(started) == 2  # now two
    child.turn(105.0)
    assert len(started) == 3


def test_a_loop_that_ends_without_an_error_is_started_again_too(started, tmp_path) -> None:
    child = worker_processes._Child("one", ["x"], tmp_path)
    child.turn(0.0)
    started[0].code = 0
    child.turn(500.0)
    child.turn(501.0)
    assert len(started) == 2


def test_staying_up_for_a_minute_forgets_the_failures(started, tmp_path) -> None:
    child = worker_processes._Child("one", ["x"], tmp_path)
    child.failures = 5
    child.turn(0.0)
    child.turn(59.0)
    assert (tmp_path / "one").read_text() == "starting 5\n"
    child.turn(60.0)
    assert (tmp_path / "one").read_text() == "running 0\n"


def test_a_command_that_cannot_be_started_does_not_end_the_parent(monkeypatch, tmp_path) -> None:
    def popen(command):
        raise OSError("no such file")

    monkeypatch.setattr(worker_processes.subprocess, "Popen", popen)
    child = worker_processes._Child("one", ["x"], tmp_path)
    child.turn(0.0)
    assert child.failures == 1


def test_three_failed_starts_in_a_row_are_a_fault(tmp_path) -> None:
    (tmp_path / "one").write_text("waiting 2\n")
    assert worker_processes.failing("one", state_dir=tmp_path) == ""
    (tmp_path / "one").write_text("starting 3\n")
    assert "3 failed starts" in worker_processes.failing("one", state_dir=tmp_path)
    assert worker_processes.failing("another", state_dir=tmp_path)


def test_the_monitor_reads_where_the_parent_writes() -> None:
    monitor = (ROOT / "scripts/deploy/juristid-monitor.sh").read_text(encoding="utf-8")
    assert f"\nWORKER_STATE=/tmp/{worker_processes.STATE_DIR.name}\n" in monitor
    assert f"\nWORKER_FAILING_AFTER={worker_processes.FAILING_AFTER}\n" in monitor


def test_the_parent_never_loads_django() -> None:
    code = "import sys, app.core.worker_processes; sys.exit('django' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=False).returncode == 0  # noqa: S603


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_one_that_dies_leaves_the_other_running_and_a_stop_reaches_all(tmp_path) -> None:
    """The real thing: two processes, one killed, then SIGTERM to the parent."""
    loop = (
        "import pathlib, signal, sys, time\n"
        "out = pathlib.Path(sys.argv[1])\n"
        "def stop(*_):\n"
        "    out.with_suffix('.ended').write_text('x')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, stop)\n"
        "with out.open('a') as f:\n"
        "    f.write(str(__import__('os').getpid()) + '\\n')\n"
        "time.sleep(60)\n"
    )
    commands = {n: [sys.executable, "-c", loop, str(tmp_path / n)] for n in ("one", "two")}
    parent = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-c",
            "import pathlib, sys; from app.core.worker_processes import supervise; "
            f"supervise({commands!r}, state_dir=pathlib.Path(sys.argv[1]), poll_seconds=0.05)",
            str(tmp_path / "state"),
        ],
        cwd=ROOT,
    )

    def pids(name: str) -> list[int]:
        path = tmp_path / name
        return [int(line) for line in path.read_text().split()] if path.exists() else []

    def until(condition) -> None:
        deadline = time.monotonic() + 30
        while not condition():
            assert time.monotonic() < deadline
            time.sleep(0.05)

    try:
        until(lambda: pids("one") and pids("two"))
        os.kill(pids("one")[0], signal.SIGKILL)
        until(lambda: len(pids("one")) == 2)
        assert len(pids("two")) == 1
        parent.terminate()
        assert parent.wait(timeout=30) == 0
        assert (tmp_path / "one.ended").exists() and (tmp_path / "two.ended").exists()
    finally:
        parent.kill()
        parent.wait()


# -- check_worker ----------------------------------------------------------------------


@pytest.fixture
def questions(monkeypatch) -> dict:
    """What each helper's own check answers; None is «well»."""
    answers: dict = {}
    asked: list[str] = []

    def ask(question, *arguments, **_):
        asked.append(question)
        if (answer := answers.get(question)) is not None:
            raise answer

    monkeypatch.setattr(check_worker, "call_command", ask)
    monkeypatch.setattr(worker_processes, "failing", lambda name: answers.get(name, ""))
    answers["asked"] = asked
    return answers


def _check(*arguments: str) -> tuple[str, str]:
    """The refusal, or nothing, and what was said beside it."""
    said = io.StringIO()
    try:
        call_command("check_worker", *arguments, stdout=io.StringIO(), stderr=said)
    except CommandError as refused:
        return str(refused), said.getvalue()
    return "", said.getvalue()


def test_all_three_are_asked_and_every_red_one_is_named(questions) -> None:
    assert _check()[0] == ""
    questions["check_search_freshness"] = SystemExit(1)
    questions["generate_commencement_reminders"] = CommandError("tegemata")
    questions["asked"].clear()
    assert _check()[0] == "Not well: searchindex, notifications."
    assert len(questions["asked"]) == 3


def test_a_helper_that_does_not_stay_up_is_red_whatever_its_question_says(questions) -> None:
    questions["intake-sweeper"] = "it does not stay up"
    refused, said = _check()
    assert refused == "Not well: intake-sweeper."
    assert "it does not stay up" in said


def test_one_helper_can_be_asked_by_name(questions) -> None:
    questions["check_search_freshness"] = SystemExit(1)
    assert _check("intake-sweeper")[0] == ""
    assert _check("searchindex")[0] == "Not well: searchindex."
    assert "Unknown helper" in _check("extractor")[0]


@pytest.mark.django_db
def test_the_real_questions_can_be_asked(monkeypatch) -> None:
    """No stub: each name in HELPERS is a command, with arguments it takes."""
    monkeypatch.setattr(worker_processes, "failing", lambda name: "")
    assert _check()[0] == ""
