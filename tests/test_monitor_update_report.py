"""The monitor's share of the update watch and the weekly report (docs/adr/0242).

The daily tier reads the update watch's verdict (the title of the open
`update-watch` issue) and warns on an advisory, a stale watch or an unreadable
one; the weekly digest says in one message how the week's nights went, how old
the newest backup is, which checks are still failing, what the update watch
found and which host versions run.
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from pathlib import Path

import pytest

from tests.test_secres_monitor import (  # noqa: F401 (the fixture)
    _fresh_set,
    _run,
    _sent,
    _stamp,
    world,
)

NOW = dt.datetime(2026, 12, 8, 4, 5, tzinfo=dt.UTC)
URL = (
    "https://api.github.com/repos/example/juristid/issues?labels=update-watch&state=open&per_page=1"
)


def _issue_list(title: str) -> str:
    return json.dumps(
        [
            {
                "number": 7,
                "title": title,
                "user": {"login": "github-actions[bot]"},
                "milestone": None,
            }
        ],
        indent=2,
    )


@pytest.fixture
def watched(world: dict) -> dict:  # noqa: F811
    with world["env_file"].open("a", encoding="utf-8", newline="\n") as env:
        env.write(f"MONITOR_UPDATE_WATCH_URL={URL}\n")
    _fresh_set(world, _stamp(1))
    return world


def _daily(mon: dict, title: str | None, code: str = "200") -> subprocess.CompletedProcess[str]:
    overrides = {"JURISTID_MONITOR_NOW": str(int(NOW.timestamp())), "STUB_HTTP_CODE": code}
    if title is not None:
        overrides["STUB_CURL_BODY"] = _issue_list(title)
    return _run(mon, "--tier", "daily", **overrides)


def _updates(mon: dict) -> list[str]:
    return [line for line in _sent(mon) if " updates | " in line]


def test_without_a_url_nothing_is_read(world: dict) -> None:  # noqa: F811
    _fresh_set(world, _stamp(1))
    result = _run(world, "--tier", "daily")
    assert result.returncode == 0, result.stderr
    assert "updates" not in result.stdout


def test_plain_updates_are_not_a_warning(watched: dict) -> None:
    result = _daily(watched, "Update watch: 0 security, 12 updates (2026-12-07)")
    assert result.returncode == 0, result.stderr
    assert (
        "ok updates: update watch 2026-12-07: no advisory, 12 updates available." in result.stdout
    )
    assert not _updates(watched)


def test_an_advisory_is_a_warning_once_and_its_end_a_recovery(watched: dict) -> None:
    _daily(watched, "Update watch: 2 security, 5 updates (2026-12-07)")
    _daily(watched, "Update watch: 2 security, 5 updates (2026-12-07)")
    _daily(watched, "Update watch: 0 security, 5 updates (2026-12-07)")
    sent = _updates(watched)
    assert len(sent) == 2, sent
    assert sent[0].startswith("warning | WARN updates | ") and "2 security advisories" in sent[0]
    assert sent[1].startswith("normal | recovered updates | ")


def test_a_watch_that_stopped_running_is_a_warning(watched: dict) -> None:
    _daily(watched, "Update watch: 0 security, 1 update (2026-11-23)")
    (line,) = _updates(watched)
    assert "last ran 2026-11-23 (15 days ago)" in line


@pytest.mark.parametrize(
    ("title", "code"),
    [
        (None, "000"),  # GitHub unreachable
        ("Update watch: 0 security, 1 update (2026-12-07)", "404"),
        ("Something else entirely", "200"),  # not the watch's own title
    ],
)
def test_an_unreadable_watch_is_a_warning(watched: dict, title: str | None, code: str) -> None:
    _daily(watched, title, code)
    (line,) = _updates(watched)
    assert "could not be read" in line


def test_the_weekly_digest_says_the_week_in_one_message(watched: dict, tmp_path: Path) -> None:
    nightly = tmp_path / "nightly"
    (nightly / "state").mkdir(parents=True)
    with watched["env_file"].open("a", encoding="utf-8", newline="\n") as env:
        env.write(f"MONITOR_NIGHTLY_DIR={nightly}\n")
    good = "lovable            SUCCEEDED_NO_NEW    rc=0 300s -\nverdict ok\n"
    for day in range(2, 9):
        (nightly / "state" / f"2026-12-0{day}.completed").write_text(good, encoding="utf-8")
    (nightly / "state" / "2026-12-05.completed").write_text(
        "lovable            PARTIAL             rc=1 300s -\nverdict x\n", encoding="utf-8"
    )
    (nightly / "state" / "2026-12-03.completed").unlink()
    watched["state"].mkdir(parents=True, exist_ok=True)
    (watched["state"] / "errors").write_text("WARN\n", encoding="utf-8")
    (watched["state"] / "db").write_text("ok\n", encoding="utf-8")

    result = _run(
        watched,
        "--tier",
        "weekly",
        JURISTID_MONITOR_NOW=str(int(NOW.timestamp())),
        STUB_CURL_BODY=_issue_list("Update watch: 0 security, 4 updates (2026-12-07)"),
    )
    assert result.returncode == 0, result.stderr
    (digest,) = [line for line in _sent(watched) if " INFO digest | " in line]
    assert "nights 5/7 clean, 12-05 problem, 12-03 never started" in digest
    assert "newest backup set 1h old, 1 backup sets" in digest
    assert "still failing: errors WARN, verify_newest WARN;" in digest  # a fake set fails level 2
    assert "updates: 0 security, 4 available (2026-12-07)" in digest
    assert "host Unraid ?, Docker ?" in digest


def test_the_digest_says_when_the_watch_is_not_configured(world: dict) -> None:  # noqa: F811
    _fresh_set(world, _stamp(1))
    result = _run(world, "--tier", "weekly")
    assert result.returncode == 0, result.stderr
    (digest,) = [line for line in _sent(world) if " INFO digest | " in line]
    assert "updates: not configured" in digest
    assert "still failing: verify_newest WARN;" in digest  # the weekly check just before it
