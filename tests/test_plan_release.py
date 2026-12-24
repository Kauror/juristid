"""What a new release may say (scripts/ci/plan_release.py, docs/adr/0276)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from scripts.ci import plan_release
from scripts.ci.plan_release import PlanError, next_sequence, plan, proven

NEW, OLD, OLDER = "a" * 40, "b" * 40, "c" * 40
HAS = {
    NEW: {"core.0001_a", "core.0002_b", "core.0003_c"},
    OLD: {"core.0001_a", "core.0002_b"},
    OLDER: {"core.0001_a"},
}


def run(previous: str = OLD, **change: Any) -> dict[str, Any]:
    return {
        "display_title": f"Previous {previous} on the new database",
        "path": plan_release.PROOF,
        "event": "workflow_dispatch",
        "head_branch": "main",
        "head_sha": NEW,
        "conclusion": "success",
        **change,
    }


def document(revision: str = OLD, sequence: int = 4, **change: Any) -> dict[str, Any]:
    return {
        "revision": revision,
        "sequence": sequence,
        "is_return": False,
        "migrations": [],
        "data_steps": [],
        "version": "r1",
        **change,
    }


def planned(**change: Any) -> dict[str, Any]:
    given: dict[str, Any] = {
        "target": NEW,
        "version": "r10",
        "follows": [OLD],
        "has": HAS,
        "documents": [document()],
        "tags": ["test-4"],
        "proofs": [run()],
        **change,
    }
    return plan(**given)


def test_a_release_takes_the_next_even_number_and_leaves_the_odd_one_for_its_way_back():
    assert next_sequence([]) == 2
    assert next_sequence(["test-2", "live-2", "baseline/x", "test-02", "live-x"]) == 4
    assert next_sequence(["test-2", "test-3"]) == 4
    assert next_sequence(["test-9", "test-10"]) == 12


def test_everything_that_can_be_known_is_not_asked():
    assert planned() == {
        "sequence": 6,
        "follows": [OLD],
        "migrations": ["core.0003_c"],
        "previous_works_on_schema": True,
        "unproven": [],
        "previous_sequence": 4,
        "previous_revision": OLD,
    }


def test_a_server_that_skipped_a_version_needs_its_migrations_and_its_own_proof():
    found = planned(follows=[OLD, OLDER])
    assert found["migrations"] == ["core.0002_b", "core.0003_c"]
    assert found["previous_works_on_schema"] is False and found["unproven"] == [OLDER]
    assert planned(follows=[OLD, OLDER], proofs=[run(), run(OLDER)])["previous_works_on_schema"]


def test_without_a_migration_there_is_nothing_to_prove():
    found = planned(has={NEW: HAS[OLD], OLD: HAS[OLD]}, proofs=[])
    assert found["migrations"] == [] and found["previous_works_on_schema"] is True


@pytest.mark.parametrize(
    "change",
    [
        {"head_sha": OLD},
        {"head_branch": "feat/x"},
        {"event": "pull_request"},
        {"conclusion": "failure"},
        {"conclusion": None},
        {"path": ".github/workflows/ci.yml"},
        {"display_title": f"{OLD} on the new database"},
    ],
)
def test_another_run_proves_nothing(change):
    assert proven([run(**change)], NEW) == set()
    assert planned(proofs=[run(**change)])["previous_works_on_schema"] is False


def test_a_repair_cut_from_an_older_version_is_refused():
    """After a way back the database still has the newer version's migrations."""
    with pytest.raises(PlanError, match=r"leaves out .*core\.0004_d"):
        planned(documents=[document(migrations=["core.0004_d"])])
    with pytest.raises(PlanError, match=r"leaves out .*core\.0002_b"):
        planned(has={**HAS, NEW: {"core.0001_a", "core.0003_c"}})


def test_a_server_may_not_skip_a_data_step():
    steps = document(sequence=4, version="r9", data_steps=[["data_step_fill"]])
    assert planned(documents=[steps])["follows"] == [OLD]
    with pytest.raises(PlanError, match=r"c{12} would skip the data steps of r9"):
        planned(documents=[document(OLDER, 2), steps], follows=[OLD, OLDER])


def test_a_return_is_not_the_version_before_and_a_version_is_released_once():
    back = document(OLDER, 5, is_return=True)
    assert planned(documents=[document(), back])["previous_sequence"] == 4
    with pytest.raises(PlanError, match="released already"):
        planned(documents=[document(NEW)])
    with pytest.raises(PlanError, match="r10 is the name of an earlier release"):
        planned(documents=[document(version="r10")])


def test_the_first_release_is_compared_with_what_was_installed_by_hand():
    found = planned(documents=[], tags=[])
    assert (found["sequence"], found["previous_sequence"]) == (2, None)
    assert found["previous_revision"] == OLD


@pytest.mark.parametrize("follows", [[], [OLD, OLD], [NEW]])
def test_the_versions_it_follows_are_named_once(follows):
    with pytest.raises(PlanError, match="each once"):
        planned(follows=follows)


def test_the_command_reads_files_and_refuses_what_it_cannot_read(tmp_path, capsys):
    for name in ("migrations", "documents"):
        (tmp_path / name).mkdir()
    for version, names in HAS.items():
        (tmp_path / "migrations" / f"{version}.txt").write_text("\n".join(names))
    (tmp_path / "documents" / "4.json").write_text(json.dumps(document()))
    (tmp_path / "taken").write_text("test-4\n")
    (tmp_path / "proofs").write_text(json.dumps([run()]))
    args = [
        "--target",
        NEW,
        "--version",
        "r10",
        "--follows",
        OLD,
        "--out",
        str(tmp_path / "plan.json"),
    ]
    for name in ("migrations", "documents", "taken", "proofs"):
        args += [f"--{name}", str(tmp_path / name)]
    assert plan_release.main(args) == 0
    assert json.loads((tmp_path / "plan.json").read_text())["sequence"] == 6

    (tmp_path / "migrations" / f"{OLD}.txt").write_text("")
    assert plan_release.main(args) == 1
    assert "not read" in capsys.readouterr().err
    assert plan_release.main([*args, "--follows", "main"]) == 1
