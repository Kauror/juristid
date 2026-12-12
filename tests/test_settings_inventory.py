"""The settings inventory stays true (audit A-11, docs/operations/settings-inventory.md).

The inventory is generated from `config/settings.py`, so this is a drift check,
not a wording check: a variable added, removed or given another default fails
here until `uv run python scripts/settings_inventory.py --write` is run.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import settings_inventory as inventory  # noqa: E402

READERS = set(inventory.READERS)


def _read_in_settings() -> set[str]:
    tree = ast.parse((ROOT / "config" / "settings.py").read_text(encoding="utf-8"))
    return {
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in READERS
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    }


def test_the_committed_inventory_is_the_generated_one() -> None:
    committed = inventory.OUTPUT.read_text(encoding="utf-8")
    assert committed == inventory.render(inventory.rows()), (
        "docs/operations/settings-inventory.md is stale: "
        "run `uv run python scripts/settings_inventory.py --write`"
    )


def test_every_variable_settings_reads_is_listed_once() -> None:
    listed = re.findall(
        r"^\| `([A-Z0-9_]+)` \|", inventory.OUTPUT.read_text(encoding="utf-8"), re.M
    )
    assert sorted(listed) == sorted(_read_in_settings())
    assert len(listed) == len(set(listed))


def test_a_secret_is_never_given_a_real_value_in_a_deploy_example() -> None:
    """The host's templates only; the root `.env.example` is the local development twin,
    whose throwaway database password is meant to work as written."""
    for row in inventory.rows():
        if not row.secret:
            continue
        for example in (e for e in row.examples if e.startswith("deploy/")):
            text = (ROOT / example).read_text(encoding="utf-8")
            for value in re.findall(rf"^\s*{row.variable}=(.*)$", text, re.M):
                assert value == "" or "replace-me" in value or value.startswith(("$", "<")), (
                    f"{row.variable} has a value in {example}"
                )


def test_the_mcp_anonymous_settings_are_named_where_an_operator_looks() -> None:
    """The audit's example: every MCP_ANON_* setting appears in the mcp env example."""
    anonymous = [r for r in inventory.rows() if r.variable.startswith("MCP_ANON_")]
    assert anonymous
    for row in anonymous:
        assert "deploy/unraid-main/juristid-mcp.env.example" in row.examples, row.variable
