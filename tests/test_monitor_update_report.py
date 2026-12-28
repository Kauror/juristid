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


def _issue_list(title: str, body: str = "") -> str:
    return json.dumps(
        [
            {
                "number": 7,
                "title": title,
                "body": body,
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


def _daily(
    mon: dict, title: str | None, code: str = "200", body: str = ""
) -> subprocess.CompletedProcess[str]:
    overrides = {"JURISTID_MONITOR_NOW": str(int(NOW.timestamp())), "STUB_HTTP_CODE": code}
    if title is not None:
        overrides["STUB_CURL_BODY"] = _issue_list(title, body)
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
        "lovable            PARTIAL             rc=1 300s -\n"
        "riigikogu          SUCCEEDED           rc=0 41s -\n"
        "government-agenda  FAILED              rc=1 9s -\nverdict x\n",
        encoding="utf-8",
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
        STUB_CURL_BODY=_issue_list(
            "Update watch: 0 security, 4 updates (2026-12-07)", _body("ab12", SUMMARY)
        ),
    )
    assert result.returncode == 0, result.stderr
    (digest,) = [line for line in _sent(watched) if " INFO digest | " in line]
    assert (
        "nightly jobs (not the backup) 5/7 nights clean, "
        "12-05 problem (lovable + government-agenda), 12-03 never started;"
    ) in digest
    assert "newest backup set 1h old, 1 backup sets" in digest
    assert "still failing: errors WARN, verify_newest WARN;" in digest  # a fake set fails level 2
    assert "updates: 0 security, 4 available (2026-12-07): django 5.2.19->5.2.20;" in digest
    assert "host Unraid ?, Docker ?" in digest


def test_the_digest_says_when_the_watch_is_not_configured(world: dict) -> None:  # noqa: F811
    _fresh_set(world, _stamp(1))
    result = _run(world, "--tier", "weekly")
    assert result.returncode == 0, result.stderr
    (digest,) = [line for line in _sent(world) if " INFO digest | " in line]
    assert "updates: not configured" in digest
    assert "still failing: verify_newest WARN;" in digest  # the weekly check just before it


# -- what is new, by name (12.12.2026) -----------------------------------------

SUMMARY = "django 5.2.19->5.2.20; pypdf 7.2.0->7.3.1; image postgres:18 rebuilt"


def _body(fingerprint: str, summary: str) -> str:
    return (
        "# Update watch\n\n| django | 5.2.19 | 5.2.20 | patch |\n\n"
        f"<!-- update-watch-fingerprint: {fingerprint} -->\n"
        f"<!-- update-watch-summary: {summary} -->\n"
        '<!-- update-watch-data: {"date":"2026-12-07"} -->\n'
    )


def _news(mon: dict) -> list[str]:
    return [line for line in _sent(mon) if " INFO update_watch_new | " in line]


def test_new_findings_are_named_once_per_change(watched: dict) -> None:
    title = "Update watch: 0 security, 3 updates (2026-12-07)"
    _daily(watched, title, body=_body("ab12", SUMMARY))
    _daily(watched, title, body=_body("ab12", SUMMARY))
    (first,) = _news(watched)
    assert first.startswith("normal | INFO update_watch_new | ")
    assert "0 security, 3 updates: " + SUMMARY in first
    assert "Nothing is updated by itself." in first
    _daily(watched, title, body=_body("cd34", "pypdf 7.2.0->7.3.1"))
    assert len(_news(watched)) == 2
    assert not _updates(watched)  # plain updates are still not a warning


def test_nothing_to_update_is_not_news(watched: dict) -> None:
    _daily(watched, "Update watch: 0 security, 0 updates (2026-12-07)", body=_body("", ""))
    assert not _news(watched)


def test_an_issue_without_a_summary_still_announces_its_counts(watched: dict) -> None:
    body = "<!-- update-watch-fingerprint: ab12 -->"
    _daily(watched, "Update watch: 1 security, 2 updates (2026-12-07)", body=body)
    (line,) = _news(watched)
    assert "1 security, 2 updates: see the issue" in line


def test_a_dry_run_announces_without_remembering(watched: dict) -> None:
    title = "Update watch: 0 security, 3 updates (2026-12-07)"
    overrides = {
        "JURISTID_MONITOR_NOW": str(int(NOW.timestamp())),
        "STUB_CURL_BODY": _issue_list(title, _body("ab12", SUMMARY)),
    }
    result = _run(watched, "--tier", "daily", "--dry-run", **overrides)
    assert "DRY-RUN notify [INFO] update_watch_new" in result.stdout
    assert not (watched["state"] / "update-watch-announced").exists()


# -- the hand-over to Haldus → Tarkvara versioonid (docs/adr/0256) -------------


def test_the_issue_is_handed_to_the_web_container(watched: dict, tmp_path: Path) -> None:
    body_file, args_file = tmp_path / "handover-body", tmp_path / "handover-args"
    title = "Update watch: 0 security, 3 updates (2026-12-07)"
    overrides = {
        "JURISTID_MONITOR_NOW": str(int(NOW.timestamp())),
        "STUB_CURL_BODY": _issue_list(title, _body("ab12", SUMMARY)),
        "STUB_HANDOVER_BODY": str(body_file),
        "STUB_HANDOVER_ARGS": str(args_file),
    }
    assert _run(watched, "--tier", "daily", **overrides).returncode == 0
    assert json.loads(body_file.read_text(encoding="utf-8"))[0]["title"] == title
    (args,) = args_file.read_text(encoding="utf-8").splitlines()
    assert "exec -i juristid-main-web python manage.py record_update_watch" in args
    assert "--unraid" in args and "--docker" in args


def test_an_unanswered_watch_is_handed_over_empty(watched: dict, tmp_path: Path) -> None:
    body_file = tmp_path / "handover-body"
    _run(
        watched,
        "--tier",
        "daily",
        JURISTID_MONITOR_NOW=str(int(NOW.timestamp())),
        STUB_HTTP_CODE="000",
        STUB_HANDOVER_BODY=str(body_file),
    )
    assert body_file.read_bytes() == b""


def test_a_failed_hand_over_is_noted_not_alerted(watched: dict) -> None:
    result = _daily(watched, "Update watch: 0 security, 0 updates (2026-12-07)")
    assert "could not be handed" not in result.stdout
    result = _run(
        watched,
        "--tier",
        "daily",
        JURISTID_MONITOR_NOW=str(int(NOW.timestamp())),
        STUB_CURL_BODY=_issue_list("Update watch: 0 security, 0 updates (2026-12-07)"),
        STUB_HANDOVER_RC="1",
    )
    assert "WARNING: the update watch could not be handed to juristid-main-web" in result.stdout
    assert not [line for line in _sent(watched) if "handed" in line or "update_watch" in line]


# -- the optional model assessment (docs/adr/0256 amendment) --------------------


def _assess(mon: dict, line: str, tmp_path: Path, env_file: bool = True) -> list[str]:
    if env_file:
        with mon["env_file"].open("a", encoding="utf-8", newline="\n") as env:
            env.write(f"MONITOR_AI_ENV_FILE={tmp_path / 'register-watch.env'}\n")
    _run(
        mon,
        "--tier",
        "daily",
        JURISTID_MONITOR_NOW=str(int(NOW.timestamp())),
        STUB_CURL_BODY=_issue_list("Update watch: 0 security, 3 updates (2026-12-07)"),
        STUB_ASSESSMENT=line,
        STUB_ASSESSMENT_ARGS=str(tmp_path / "assess-args"),
    )
    return [entry for entry in _sent(mon) if " update_assessment | " in entry]


def test_a_new_assessment_is_sent(watched: dict, tmp_path: Path) -> None:
    (line,) = _assess(watched, "ASSESSMENT: done: now: django; next release: pypdf", tmp_path)
    assert line.startswith("normal | INFO update_assessment | ")
    assert "now: django; next release: pypdf. Advice only;" in line
    args = (tmp_path / "assess-args").read_text(encoding="utf-8")
    assert f"--env-file {tmp_path / 'register-watch.env'}" in args


@pytest.mark.parametrize(
    "answer", ["ASSESSMENT: off: switched off", "ASSESSMENT: nothing: nothing new", ""]
)
def test_no_assessment_no_message(watched: dict, tmp_path: Path, answer: str) -> None:
    assert _assess(watched, answer, tmp_path) == []


def test_without_the_env_file_the_model_is_never_asked(watched: dict, tmp_path: Path) -> None:
    assert _assess(watched, "ASSESSMENT: done: now: x", tmp_path, env_file=False) == []
    assert not (tmp_path / "assess-args").exists()
