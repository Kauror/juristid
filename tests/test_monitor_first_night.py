"""The daily monitor names why a night went wrong, and tells once how a release's first
night went (ADR 0229, amendment 31.12.2026). Stub `docker` and `notify`, synthetic state."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.test_nightly_cycle_monitor import (  # noqa: F401
    GOOD,
    NIGHT,
    _daily,
    _nightly_lines,
    _state,
    nightly,
)
from tests.test_secres_monitor import DOCKER_STUB, _run, _sent, _stamp, world  # noqa: F401

SHA = "0123456789abcdef0123456789abcdef01234567"
BEFORE, AFTER = "2026-01-14T18:03:39.605295327Z", "2026-01-15T03:00:00.1Z"

WEB_STUB = r"""#!/usr/bin/env bash
case "$*" in
  *"cat /app/GIT_SHA"*) printf '%s\n' "${STUB_SHA:-}"; exit 0 ;;
  *"{{.Created}}"*) printf '%s\n' "${STUB_CREATED:-}"; exit 0 ;;
  *"manage.py shell"*)
    printf '%s\n' "$*" >> "$STUB_CHECK_ARGS"; cat >> "$STUB_CHECK_ARGS"
    printf 'PASS a thing\n%s\n' "${STUB_CHECK:-}"; exit 0 ;;
esac
"""


@pytest.fixture
def release(nightly: dict, tmp_path: Path) -> dict:  # noqa: F811
    (tmp_path / "bin" / "docker").write_text(
        WEB_STUB + DOCKER_STUB.split("\n", 1)[1], encoding="utf-8", newline="\n"
    )
    folder = nightly["data"] / "releases" / SHA[:12]
    folder.mkdir(parents=True)
    asked = tmp_path / "check-args"
    nightly["env"] |= {"STUB_SHA": SHA, "STUB_CREATED": BEFORE, "STUB_CHECK_ARGS": str(asked)}
    _state(nightly, f"{NIGHT}.started", "started=2026-01-14T22:00:01Z pid=1\n")
    _state(nightly, f"{NIGHT}.completed", GOOD)
    return {**nightly, "folder": folder, "asked": asked}


def _first(mon: dict) -> list[str]:
    return [line for line in _sent(mon) if " first_night | " in line]


def _leave_check(mon: dict, mode: int = 0o600) -> None:
    script = mon["folder"] / "first-night-check.py"
    script.write_text("print('read only')\n", encoding="utf-8", newline="\n")
    script.chmod(mode)


@pytest.mark.parametrize(
    ("line", "said"),
    [
        (
            "ai-helpers         PARTIAL             rc=0 1163s 1 of 8 not answered; waiting: X 26",
            "ai-helpers PARTIAL: 1 of 8 not answered; waiting: X 26. Read",
        ),
        (
            "register-watch     FAILED              rc=124 4080s TIMEOUT: stopped at its budget",
            "register-watch FAILED (TIMEOUT): stopped at its budget. Read",
        ),
        ("register-sweep     FAILED              rc=1 5s -", "register-sweep FAILED. Read"),
        ("lovable            FAILED              rc=1 5s the server said", "lovable FAILED. Read"),
    ],
)
def test_a_bad_night_says_why(nightly: dict, line: str, said: str) -> None:  # noqa: F811
    _state(nightly, f"{NIGHT}.completed", GOOD.replace("verdict ok", line + "\nverdict x"))
    _daily(nightly)
    [sent] = _nightly_lines(nightly)
    assert said in sent


def test_a_long_reason_is_cut_at_a_word(nightly: dict) -> None:  # noqa: F811
    line = "ai-helpers PARTIAL rc=0 5s " + "sõna " * 200
    _state(nightly, f"{NIGHT}.completed", GOOD.replace("verdict ok", line + "\nverdict x"))
    _daily(nightly)
    [sent] = _nightly_lines(nightly)
    assert "sõna …. Read" in sent and len(sent) < 500


def test_a_releases_first_good_night_is_told_once(release: dict) -> None:
    (release["backups"] / "sets" / _stamp(1) / "VERIFIED-L2").touch()
    _daily(release)
    [sent] = _first(release)
    assert sent.startswith("normal | INFO first_night | ")
    assert f"release {SHA[:12]}, first night {NIGHT}: every step fine; newest backup" in sent
    assert " verified; " in sent and "own check" not in sent
    _daily(release)
    assert len(_first(release)) == 1


def test_a_release_after_the_night_began_waits_for_its_own(release: dict) -> None:
    release["env"]["STUB_CREATED"] = AFTER
    result = _daily(release)
    assert "its first night is still to come" in result.stdout
    assert _first(release) == []


@pytest.mark.parametrize("verdict", ["paused 2026-01-14T22:00:01Z\n", None])
def test_no_night_is_no_first_night(release: dict, verdict: str | None) -> None:
    if verdict is None:
        (release["nightly"] / "state" / f"{NIGHT}.completed").unlink()
    else:
        _state(release, f"{NIGHT}.completed", verdict)
    _daily(release)
    assert _first(release) == []


def test_a_refused_message_is_sent_the_next_day(release: dict) -> None:
    release["env"]["STUB_NOTIFY_RC"] = "1"
    _daily(release)
    release["env"]["STUB_NOTIFY_RC"] = "0"
    _daily(release)
    assert len(_first(release)) == 2
    _daily(release)
    assert len(_first(release)) == 2


@pytest.mark.parametrize(
    ("answer", "level", "said"),
    [
        ("CHECKS 12 of 12 passed", "normal | INFO", "its own check: 12 of 12 passed."),
        ("CHECKS 11 of 12 passed", "warning | WARN", "11 of 12 passed, read "),
        ("CHECKS 0 of 0 passed", "warning | WARN", "0 of 0 passed, read "),
        ("Traceback: something", "warning | WARN", "did not finish, read "),
    ],
)
def test_the_releases_own_check_runs_read_only(release: dict, answer, level, said) -> None:
    _leave_check(release)
    release["env"]["STUB_CHECK"] = answer
    _daily(release)
    [sent] = _first(release)
    assert sent.startswith(level) and said in sent and "Traceback" not in sent
    asked = release["asked"].read_text(encoding="utf-8")
    assert "PGOPTIONS=-c default_transaction_read_only=on" in asked and "read only" in asked
    assert "PASS a thing" in (release["folder"] / "first-night-check.txt").read_text()


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps no such file modes")
def test_a_check_others_may_write_is_not_run(release: dict) -> None:
    _leave_check(release, 0o666)
    _daily(release)
    [sent] = _first(release)
    assert sent.startswith("warning | WARN") and "was not run" in sent
    assert not release["asked"].exists()


def test_a_dry_run_runs_no_check_and_keeps_nothing(release: dict) -> None:
    _leave_check(release)
    result = _run(release, "--tier", "daily", "--dry-run", JURISTID_MONITOR_NOW="1768449900")
    assert "INFO first_night" in result.stdout
    assert not release["asked"].exists() and _first(release) == []
    assert not (release["state"] / "first-night-reported").exists()
