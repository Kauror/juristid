"""The weekly full run (coordinator QA 2026-11-20): it only starts `ci.yml` on
main and waits for it — no job of its own to drift from ci.yml, no checkout, no
write beyond starting a workflow."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WEEKLY = ROOT / ".github" / "workflows" / "weekly-full.yml"


def _workflow() -> dict:
    return yaml.safe_load(WEEKLY.read_text(encoding="utf-8"))


def test_it_runs_weekly_and_on_demand_only():
    on = _workflow().get(True) or _workflow().get("on")
    assert set(on) == {"schedule", "workflow_dispatch"}
    assert on["schedule"] == [{"cron": "0 3 * * 1"}]


def test_it_may_only_start_workflows():
    workflow = _workflow()
    assert workflow["permissions"] == {"actions": "write"}
    (job,) = workflow["jobs"].values()
    assert "permissions" not in job
    assert not any("uses" in step for step in job["steps"])


def _run(tmp_path: Path, conclusion: str, *, starts: bool = True) -> subprocess.CompletedProcess:
    """The step under bash. `gh` is a stand-in: the run it is asked to start appears in the
    list, is under way once, and ends in `conclusion`."""
    (job,) = _workflow()["jobs"].values()
    (step,) = job["steps"]
    assert "${{" not in step["run"]
    stubs = {
        "sleep": "exit 0\n",
        "gh": f"""echo "$*" >> "$FAKE/calls"
case "$1 $2" in
  "workflow run") [ {int(starts)} = 0 ] || touch "$FAKE/started" ;;
  *runs[?]*) [ -e "$FAKE/started" ] && echo 200 || echo 100 ;;
  *runs/200)
    if [ -e "$FAKE/asked" ]; then echo "completed {conclusion}"
    else touch "$FAKE/asked"; echo "in_progress "; fi ;;
  *) exit 9 ;;
esac
""",
    }
    for name, body in stubs.items():
        path = tmp_path / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/usr/bin/env bash\n{body}", encoding="utf-8", newline="\n")
        path.chmod(0o755)
    return subprocess.run(  # noqa: S603 - a fixed interpreter and the workflow's own step
        [shutil.which("bash") or "bash", "-e", "-c", step["run"]],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
        env={
            **os.environ,
            "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "FAKE": tmp_path.as_posix(),
            "REPOSITORY": "owner/name",
            "GITHUB_STEP_SUMMARY": (tmp_path / "summary").as_posix(),
        },
    )


def test_it_starts_the_whole_of_ci_on_main_and_nothing_else(tmp_path: Path):
    done = _run(tmp_path, "success")
    assert done.returncode == 0, done.stdout + done.stderr
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    asked = [call for call in calls if not call.startswith("api repos/owner/name/actions/")]
    assert asked == [
        "workflow run ci.yml --repo owner/name --ref main -f historical_migrations=true"
    ]
    assert not any(option in " ".join(calls) for option in ("--method", "-X "))


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out"])
def test_it_ends_as_the_run_it_started(tmp_path: Path, conclusion: str):
    """GitHub mails a scheduled run's failure, and nobody for a run a workflow started."""
    done = _run(tmp_path, conclusion)
    assert done.returncode != 0
    assert "actions/runs/200" in (tmp_path / "summary").read_text(encoding="utf-8")


def test_a_run_that_never_starts_is_a_failure(tmp_path: Path):
    done = _run(tmp_path, "success", starts=False)
    assert done.returncode != 0
    assert "did not start" in done.stdout


def test_the_run_it_waits_for_has_the_name_and_a_group_of_its_own():
    """Another run on main (a merge that needs its own proof) must not cancel it."""
    ci = yaml.safe_load((WEEKLY.parent / "ci.yml").read_text(encoding="utf-8"))
    assert ci["run-name"] == "${{ inputs.historical_migrations && 'Weekly full run' || '' }}"
    assert ci["concurrency"]["group"].endswith(
        "${{ inputs.historical_migrations && '-weekly' || '' }}"
    )
    (job,) = _workflow()["jobs"].values()
    assert '.display_title == "Weekly full run"' in job["steps"][0]["run"]
