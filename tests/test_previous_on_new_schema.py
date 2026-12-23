"""`scripts/ci/previous_on_new_schema.py`: which failures of the previous version count."""

from __future__ import annotations

import pytest

from scripts.ci import previous_on_new_schema as judge


def _run(tmp_path, *, bad: str = "", shards: int = 2, allowed: str = "") -> int:
    for shard in range(shards):
        cases = "".join(f'<testcase classname="tests.t" name="n{i}"/>' for i in range(60))
        if bad and shard == 0:
            cases += f'<testcase classname="tests.t" name="{bad}"><failure message="x"/></testcase>'
        (tmp_path / f"junit-tests-{shard}.xml").write_text(f"<testsuite>{cases}</testsuite>")
    (tmp_path / "allowed.txt").write_text(allowed)
    return judge.main([str(tmp_path), str(tmp_path / "allowed.txt")])


def test_a_clean_run_passes(tmp_path) -> None:
    assert _run(tmp_path) == 0


def test_a_failure_counts_unless_it_was_looked_at(tmp_path) -> None:
    assert _run(tmp_path, bad="broken") == 1
    assert _run(tmp_path, bad="broken", allowed="tests.t::broken  # compares the schema\n") == 0
    assert _run(tmp_path, bad="broken", allowed="# a remark\ntests.t::other  # why\n") == 1


def test_a_lost_shard_proves_nothing(tmp_path) -> None:
    assert _run(tmp_path, shards=1) == 1


def test_an_exception_needs_its_reason() -> None:
    with pytest.raises(ValueError, match="no reason"):
        judge.allowed_failures("tests.t::broken\n")
