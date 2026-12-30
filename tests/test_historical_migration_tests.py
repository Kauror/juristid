"""Which tests run only in the weekly full run, and that the switch is wired (W5-05).

KO, 18.12.2026: «the slow tests should run weekly. We don't need on every
change.» The slow tests were the ones that walk the schema back and forth over
migrations production applied long ago — `MigrationExecutor.migrate` or
`call_command("migrate", ...)` from inside a test — about 750 s of every run.
They carry the `historical_migration` marker; `conftest.py` skips them unless
`JURISTID_HISTORICAL_MIGRATIONS=1`, which only the weekly full run sets.

What this file holds, so the arrangement cannot drift quietly:

* every test that migrates is either marked or on `PER_CHANGE` with its reason —
  a new round trip is a decision, never a silent addition to every run or to
  the weekly one;
* nothing is marked that does not migrate, so the marker cannot hide ordinary
  tests from every change;
* the switch is set only where it should be: the PostgreSQL shards of `ci.yml`
  read the dispatch input, and only `weekly-full.yml` passes it.

The lifecycle of a new migration's own round-trip test: it runs on every change
until the release that carries the migration is in production, and is marked
`historical_migration` after that (docs/ci-architecture.md, «Weekly-only tests»).
"""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

import pytest
import yaml

import ci_skip_policy

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
CI = ROOT / ".github" / "workflows" / "ci.yml"
WEEKLY = ROOT / ".github" / "workflows" / "weekly-full.yml"
MARKER = "historical_migration"

#: Tests that migrate and still run on every change, each with its reason.
PER_CHANGE: dict[str, str] = {
    "tests/test_haldus_waiting.py::test_the_move_is_made_by_the_migration_itself": (
        "ai_helpers 0018 is not in production yet; mark it `historical_migration` once it is."
    ),
    "tests/test_index_operations.py::test_inside_a_transaction_the_indexes_are_built_plainly": (
        "Guards live code: `app.core.index_operations`, which every new index migration "
        "uses. The search migrations are only its vehicle."
    ),
    "tests/test_index_operations.py::test_outside_a_transaction_they_are_built_concurrently": (
        "Guards live code: `app.core.index_operations`, which every new index migration "
        "uses. The search migrations are only its vehicle."
    ),
    "tests/test_index_operations.py::"
    "test_the_generation_uniqueness_is_swapped_concurrently_and_never_absent": (
        "Guards live code: `app.core.index_operations` (the concurrent unique-index swap "
        "order, docs/adr/0118), which new index migrations use."
    ),
    "tests/test_procedural_link_removed_address.py::"
    "test_the_migration_goes_back_and_forward_over_rows": (
        "matters 0058 is not in production yet; mark it `historical_migration` once it is."
    ),
    "tests/test_change_histories_written_once.py::"
    "test_the_rules_can_be_taken_back_and_added_again": (
        "ai_helpers 0013 and legacy_import 0041 are not in production yet; mark it "
        "`historical_migration` once they are."
    ),
    "tests/test_stats_chat_settings_history.py::test_the_rule_can_be_taken_back_and_added_again": (
        "stats_chat 0003 is not in production yet; mark it `historical_migration` once it is."
    ),
    "tests/test_vocabularies_checked_by_the_database.py::"
    "test_the_rules_can_be_taken_back_and_added_again": (
        "submissions 0014, matters 0059 and documents 0019 are not in production yet; mark it "
        "`historical_migration` once they are."
    ),
    "tests/test_emptying_proposals_migration.py::"
    "test_forward_back_and_forward_keep_the_rows_and_the_guards": (
        "mcp_writes 0004 is not in production yet; mark it `historical_migration` once it is."
    ),
}


# ---------------------------------------------------------------------------
# Reading the test tree
# ---------------------------------------------------------------------------


def _is_migrate_call(node: ast.Call) -> bool:
    function = node.func
    if isinstance(function, ast.Attribute) and function.attr == "migrate":
        return True
    return (
        isinstance(function, ast.Name)
        and function.id == "call_command"
        and bool(node.args)
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "migrate"
    )


def _is_marker(decorator: ast.expr) -> bool:
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    return isinstance(target, ast.Attribute) and target.attr == MARKER


class _Module:
    def __init__(self, path: Path) -> None:
        self.relative = path.relative_to(ROOT).as_posix()
        self.name = self.relative.removesuffix(".py").replace("/", ".")
        self.tree = ast.parse(path.read_text(encoding="utf-8"))
        #: Every function and method by its plain name (the first one wins).
        self.functions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
        #: `from tests.x import y as z` anywhere in the module: z -> (tests.x, y).
        self.imports: dict[str, tuple[str, str]] = {}
        #: Test functions with their node ids.
        self.tests: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                self.functions.setdefault(node.name, node)
            elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("tests."):
                for alias in node.names:
                    self.imports[alias.asname or alias.name] = (node.module or "", alias.name)
        for node in self.tree.body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                if node.name.startswith("test_"):
                    self.tests[f"{self.relative}::{node.name}"] = node
            elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                for item in node.body:
                    if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                        if item.name.startswith("test_"):
                            self.tests[f"{self.relative}::{node.name}::{item.name}"] = item


def _modules() -> dict[str, _Module]:
    modules = [_Module(path) for path in sorted(TESTS.rglob("*.py"))]
    return {module.name: module for module in modules}


def _migrating_tests() -> tuple[set[str], set[str]]:
    """(tests that reach a migrate call, tests marked `historical_migration`).

    A test reaches one directly, or through a helper or fixture it names — in
    its own module or imported from another test module.
    """
    modules = _modules()
    memo: dict[tuple[str, str], bool] = {}

    def reaches(module_name: str, function_name: str, seen: frozenset) -> bool:
        key = (module_name, function_name)
        if key in memo:
            return memo[key]
        if key in seen:
            return False
        module = modules[module_name]
        node = module.functions[function_name]
        seen = seen | {key}
        found = any(isinstance(n, ast.Call) and _is_migrate_call(n) for n in ast.walk(node))
        if not found:
            names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            names |= {argument.arg for argument in node.args.args}
            for name in names:
                if name in module.functions and name != function_name:
                    found = reaches(module_name, name, seen)
                elif name in module.imports:
                    other, original = module.imports[name]
                    if other in modules and original in modules[other].functions:
                        found = reaches(other, original, seen)
                if found:
                    break
        memo[key] = found
        return found

    migrating: set[str] = set()
    marked: set[str] = set()
    for module in modules.values():
        for node_id, node in module.tests.items():
            if reaches(module.name, node.name, frozenset()):
                migrating.add(node_id)
            if any(_is_marker(decorator) for decorator in node.decorator_list):
                marked.add(node_id)
    return migrating, marked


@pytest.fixture(scope="module")
def inventory() -> tuple[set[str], set[str]]:
    return _migrating_tests()


# ---------------------------------------------------------------------------
# Which tests are weekly
# ---------------------------------------------------------------------------


def test_the_scan_finds_the_known_round_trips(inventory):
    """A scan that found nothing would pass everything below."""
    migrating, marked = inventory
    assert (
        "tests/test_multiple_senders_migration.py::test_reversing_refuses_once_a_matter_has_two_senders"
        in migrating
    )
    # Through a helper imported from another test module.
    assert (
        "tests/test_ai_helper_addressees.py::"
        "test_the_addressees_migration_reverses_and_reapplies_over_a_fill_and_switched_on_helpers"
    ) in migrating
    assert len(marked) >= 20


def test_every_test_that_migrates_is_weekly_or_named_as_per_change(inventory):
    migrating, marked = inventory
    undecided = sorted(migrating - marked - set(PER_CHANGE))
    assert not undecided, (
        "These tests migrate the schema and are neither marked "
        f"`@pytest.mark.{MARKER}` (production has applied the migration: weekly) nor "
        "named in PER_CHANGE with a reason (it guards something every change can break, or "
        "its migration is not in production yet):\n" + "\n".join(undecided)
    )


def test_nothing_is_both_weekly_and_per_change(inventory):
    _, marked = inventory
    assert not marked & set(PER_CHANGE)


def test_every_per_change_entry_is_a_test_that_migrates(inventory):
    migrating, _ = inventory
    assert set(PER_CHANGE) <= migrating, sorted(set(PER_CHANGE) - migrating)


def test_the_marker_hides_nothing_but_migration_round_trips(inventory):
    migrating, marked = inventory
    assert marked <= migrating, (
        f"`{MARKER}` on a test that does not migrate takes it out of every change: "
        + ", ".join(sorted(marked - migrating))
    )


# ---------------------------------------------------------------------------
# The switch
# ---------------------------------------------------------------------------


def test_the_marker_is_registered_with_a_description():
    configuration = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    markers = configuration["tool"]["pytest"]["ini_options"]["markers"]
    (line,) = [marker for marker in markers if marker.startswith(f"{MARKER}:")]
    assert ci_skip_policy.HISTORICAL_MIGRATIONS_SWITCH in line


@pytest.mark.parametrize(
    ("environ", "enabled"),
    [
        ({}, False),
        ({"JURISTID_HISTORICAL_MIGRATIONS": "0"}, False),
        ({"JURISTID_HISTORICAL_MIGRATIONS": "true"}, False),
        ({"JURISTID_HISTORICAL_MIGRATIONS": "1"}, True),
    ],
)
def test_only_the_switch_set_to_one_runs_them(environ, enabled):
    assert ci_skip_policy.historical_migrations_enabled(environ) is enabled


def test_ci_accepts_the_skip_only_under_its_own_reason():
    reason = ci_skip_policy.HISTORICAL_MIGRATION_SKIP_REASON
    assert ci_skip_policy.is_expected("tests/test_x.py::test_y", reason)
    assert not ci_skip_policy.is_expected("tests/test_x.py::test_y", "historical")
    assert not ci_skip_policy.is_expected("e2e/test_x.py::test_y", reason)


def _ci() -> dict:
    return yaml.safe_load(CI.read_text(encoding="utf-8"))


def test_ci_takes_the_switch_as_a_dispatch_input_that_defaults_off():
    on = _ci().get(True) or _ci().get("on")
    switch = on["workflow_dispatch"]["inputs"]["historical_migrations"]
    assert switch["type"] == "boolean"
    assert switch["default"] is False


def test_only_the_postgresql_shards_read_the_switch():
    """Pull requests carry no inputs, so the expression is '0' for them."""
    expression = "${{ inputs.historical_migrations && '1' || '0' }}"
    readers = []
    for job_id, job in _ci()["jobs"].items():
        for step in job.get("steps", []):
            value = (step.get("env") or {}).get(ci_skip_policy.HISTORICAL_MIGRATIONS_SWITCH)
            if value is not None:
                readers.append((job_id, step.get("name"), value))
        assert ci_skip_policy.HISTORICAL_MIGRATIONS_SWITCH not in (job.get("env") or {})
    assert readers == [("tests", "Test suite", expression)]
    # Beside them only the run's name and its concurrency group ask, and neither runs a test.
    ci = _ci()
    text = CI.read_text(encoding="utf-8")
    assert text.count("inputs.") == 3
    assert "inputs." in ci["run-name"]
    assert "inputs." in ci["concurrency"]["group"]


def test_the_weekly_run_is_what_sets_it():
    text = WEEKLY.read_text(encoding="utf-8")
    assert "-f historical_migrations=true" in text
    others = [
        path.name
        for path in CI.parent.glob("*.yml")
        if path != WEEKLY and "historical_migrations=" in path.read_text(encoding="utf-8")
    ]
    assert not others, others
