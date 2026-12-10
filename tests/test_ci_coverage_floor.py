"""The coverage floor on the combined report (audit A-30, docs/ci-architecture.md).

The floor lives on one step of the `PostgreSQL 18 test suite` gate, after the
step that proves every shard reported. These tests run the gate's own shell
steps, taken from `ci.yml`, on tiny coverage fragments in a temporary folder: an
aggregate under the floor is refused, one at the floor passes, and a missing
shard is refused before anything is combined. Only `uv run` is replaced by this
interpreter, which has coverage installed.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys
import tomllib

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
BASH = shutil.which("bash")

needs_bash = pytest.mark.skipif(BASH is None, reason="the gate's steps are bash")


def _gate_steps() -> dict[str, dict]:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return {step.get("name", ""): step for step in workflow["jobs"]["tests-gate"]["steps"]}


def _floor_step() -> dict:
    return _gate_steps()["Coverage across the whole suite"]


def _completeness_step() -> dict:
    return _gate_steps()["Every shard reported, and nothing else did"]


def _clean_environment() -> dict[str, str]:
    """This process's environment without the measuring of the suite that runs these tests
    (pytest-cov's `COV_CORE_*`, coverage's own variables), so each child measures only itself."""
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COV_CORE_", "COVERAGE_"))
    }


def _run(step: dict, cwd: pathlib.Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    script = step["run"].replace(
        "uv run coverage", f'"{pathlib.Path(sys.executable).as_posix()}" -m coverage'
    )
    environment = {
        **_clean_environment(),
        **{k: str(v) for k, v in step.get("env", {}).items()},
        **env,
    }
    return subprocess.run(  # noqa: S603 - a fixed bash and the workflow's own step
        [BASH or "bash", "-euo", "pipefail", "-c", script],
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


# -- where the floor is, and where it is not -----------------------------------


def test_the_floor_is_on_the_combined_report_only() -> None:
    step = _floor_step()
    floor = float(step["env"]["COVERAGE_FLOOR"])
    assert floor >= 93, "the floor was justified at 93 from a 94.2 % baseline; do not lower it"
    assert '--fail-under="$COVERAGE_FLOOR"' in step["run"]
    assert "--precision=2" in step["run"], "rounded to whole percent, 92.5 % would pass 93"
    assert step["run"].index("coverage combine") < step["run"].index("--fail-under")
    names = list(_gate_steps())
    assert names.index("Every shard reported, and nothing else did") < names.index(
        "Coverage across the whole suite"
    )
    text = WORKFLOW.read_text(encoding="utf-8")
    assert text.count("--fail-under") == 1, "a shard or FAST run must not hold the whole floor"


def test_pyproject_keeps_shards_and_focused_runs_free_of_the_floor() -> None:
    coverage = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"][
        "coverage"
    ]
    assert "fail_under" not in coverage.get("report", {})
    assert coverage["run"].get("branch", False) is False, "branch coverage is a separate trial"


# -- the floor refuses a drop --------------------------------------------------


def _fragment(folder: pathlib.Path, shard: int, calls: str) -> None:
    """One shard's fragment: `calls` decides how much of `lib.py` this shard runs."""
    (folder / f"run{shard}.py").write_text(f"import lib\n{calls}\n", encoding="utf-8")
    subprocess.run(  # noqa: S603
        [sys.executable, "-m", "coverage", "run", "--include=lib.py", f"run{shard}.py"],
        cwd=folder,
        env={**_clean_environment(), "COVERAGE_FILE": f".coverage.shard-{shard}"},
        check=True,
        capture_output=True,
    )
    target = folder / "fragments" / f"runner-{shard}"
    target.mkdir(parents=True, exist_ok=True)
    shutil.move(folder / f".coverage.shard-{shard}", target / f".coverage.shard-{shard}")


def _library(folder: pathlib.Path, functions: int = 25) -> None:
    # 1 + 25 + 25 = 51 statements: the import runs 1 + 25 (each def line), the
    # bodies are the rest.
    body = "".join(f"def f{i}():\n    return {i}\n" for i in range(functions))
    (folder / "lib.py").write_text("X = 1\n" + body, encoding="utf-8")


@needs_bash
def test_an_aggregate_under_the_floor_fails(tmp_path: pathlib.Path) -> None:
    _library(tmp_path)
    _fragment(tmp_path, 1, "lib.f0()")
    _fragment(tmp_path, 2, "lib.f1()")
    result = _run(_floor_step(), tmp_path, {})
    assert result.returncode != 0, result.stdout + result.stderr
    assert "less than fail-under" in result.stdout + result.stderr


@needs_bash
def test_an_aggregate_at_the_floor_passes_and_is_combined_across_shards(
    tmp_path: pathlib.Path,
) -> None:
    _library(tmp_path)
    # Neither shard reaches the floor alone; together they cover every line.
    _fragment(tmp_path, 1, "\n".join(f"lib.f{i}()" for i in range(13)))
    _fragment(tmp_path, 2, "\n".join(f"lib.f{i}()" for i in range(13, 25)))
    result = _run(_floor_step(), tmp_path, {})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "100.00%" in result.stdout


# -- a missing shard still fails -----------------------------------------------


def _reports(folder: pathlib.Path, shards: list[int]) -> None:
    for shard in shards:
        target = folder / "fragments" / f"test-report-tests-runner-{shard}"
        target.mkdir(parents=True, exist_ok=True)
        (target / f"junit-tests-{shard}.xml").write_text("<testsuites/>", encoding="utf-8")
        (target / f".coverage.shard-{shard}").write_bytes(b"")


@needs_bash
def test_a_missing_shard_fails_before_anything_is_combined(tmp_path: pathlib.Path) -> None:
    step = _completeness_step()
    count = int(step["env"]["SHARD_COUNT"])
    _reports(tmp_path, [s for s in range(1, count + 1) if s != 7])
    result = _run(step, tmp_path, {})
    assert result.returncode == 1
    assert "no report from: junit-tests-7.xml .coverage.shard-7" in result.stdout


@needs_bash
def test_every_shard_present_passes_the_completeness_step(tmp_path: pathlib.Path) -> None:
    step = _completeness_step()
    _reports(tmp_path, list(range(1, int(step["env"]["SHARD_COUNT"]) + 1)))
    result = _run(step, tmp_path, {})
    assert result.returncode == 0, result.stdout + result.stderr


@needs_bash
def test_a_total_that_rounds_up_to_the_floor_still_fails(tmp_path: pathlib.Path) -> None:
    """186 of 201 statements is 92.54 %: whole-percent rounding would call it 93 and pass."""
    _library(tmp_path, functions=100)
    _fragment(tmp_path, 1, "\n".join(f"lib.f{i}()" for i in range(85)))
    result = _run(_floor_step(), tmp_path, {})
    assert result.returncode != 0, result.stdout + result.stderr
    assert "92.54" in result.stdout + result.stderr
