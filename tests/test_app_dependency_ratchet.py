"""The tangle between the apps may shrink and may not grow.

Measured on 22.12.2026: 26 of the 27 packages under `app/` are one dependency
cycle (only `stats_chat` stands outside it, docs/adr/0260), 56 pairs of apps
import each other, and `app.core`, the package everything stands on, imports
18 of the others. Untangling that is days of work nobody has asked for. This
file is the cheaper half: it records the two lists as they are and fails when
either grows.

* **A new mutual pair** means a change made app A import app B although B
  already imported A. Put the shared piece where both can reach it without a
  circle, or pass it in, before reaching for an import inside a function.
* **`app.core` importing one more app** means the foundation learned about
  something built on it.

Both lists are ratchets. When a change removes a pair, or the last import of
an app from `app.core`, this fails until the entry is deleted here, so the
record never flatters the code. An entry is added only on purpose, in the
change that needs it, where a reviewer sees it.

Every import counts, wherever it stands: at the top of a module, inside a
function, under `TYPE_CHECKING`, absolute or relative (`from ..matters import
x`). An import moved into a function still ties
the two apps together; it only hides the circle from the interpreter.
Migrations are left out, since their dependencies are Django's to order.

No database: it reads source files (ci_guard_tests.py).
"""

from __future__ import annotations

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
APP = ROOT / "app"

#: Pairs of apps that import each other, as of 22.12.2026. May only shrink.
MUTUAL_PAIRS: frozenset[tuple[str, str]] = frozenset(
    {
        ("accounts", "audit"),
        ("accounts", "core"),
        ("accounts", "haldus"),
        ("accounts", "matters"),
        ("accounts", "reporting"),
        ("ai_helpers", "matters"),
        ("ai_helpers", "register_watch"),
        ("ai_helpers", "submissions"),
        ("ai_usage", "register_watch"),
        ("audit", "core"),
        ("audit", "documents"),
        ("audit", "intelligence"),
        ("audit", "matters"),
        ("audit", "mcp_writes"),
        ("audit", "submissions"),
        ("audit", "workflow"),
        # `production_status` asks every part how it is; the export's row is there so that
        # files past their days are noticed (docs/adr/0268 §10).
        ("core", "data_export"),
        ("core", "documents"),
        ("core", "haldus"),
        ("core", "intelligence"),
        ("core", "legacy_import"),
        ("core", "matters"),
        ("core", "mcp_server"),
        ("core", "mcp_writes"),
        ("core", "organisations"),
        ("core", "register_watch"),
        ("core", "related_materials"),
        ("core", "riigikogu"),
        ("core", "search"),
        ("core", "submissions"),
        ("core", "taxonomy"),
        ("core", "workflow"),
        ("documents", "legacy_import"),
        ("documents", "matters"),
        ("documents", "search"),
        ("documents", "submissions"),
        ("haldus", "reference_data"),
        ("haldus", "search"),
        ("intelligence", "matters"),
        ("legacy_import", "matters"),
        ("legacy_import", "notifications"),
        ("legacy_import", "related_materials"),
        ("legacy_import", "search"),
        ("legacy_import", "submissions"),
        ("matters", "notifications"),
        # The Teemad page's second tab says how many «Muud tööd» there are, and a Teema's
        # address leads to a page of that kind (docs/adr/0290).
        ("matters", "other_work"),
        ("matters", "register_watch"),
        ("matters", "related_materials"),
        ("matters", "reporting"),
        ("matters", "riigikogu"),
        ("matters", "search"),
        ("matters", "submissions"),
        ("matters", "workflow"),
        ("mcp_server", "mcp_writes"),
        ("register_watch", "riigikogu"),
        ("register_watch", "search"),
        ("search", "submissions"),
        ("submissions", "workflow"),
    }
)

#: The apps `app.core` imports, as of 22.12.2026. May only shrink.
CORE_IMPORTS: frozenset[str] = frozenset(
    {
        "accounts",
        "ai_usage",
        "audit",
        "data_export",
        "documents",
        "haldus",
        "intelligence",
        "legacy_import",
        "matters",
        "mcp_server",
        "mcp_writes",
        "organisations",
        "register_watch",
        "related_materials",
        "riigikogu",
        "search",
        "submissions",
        "taxonomy",
        "workflow",
    }
)


def _apps() -> list[str]:
    return sorted(path.name for path in APP.iterdir() if (path / "__init__.py").is_file())


def _imported_modules(tree: ast.AST, package: tuple[str, ...]) -> list[str]:
    """Dotted names the module imports; `package` is the package the module is in.

    A relative import is resolved against `package`, so `from ..two import x`
    in `app/one/a.py` reads as `app.two` and counts like the absolute spelling.
    """
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = ".".join(package[: len(package) - node.level + 1]) if node.level else ""
            module = ".".join(part for part in (base, node.module) if part)
            if node.level and not base:
                continue
            modules.append(module)
            # `from app import one`, `from .. import two`: the names may be apps.
            modules += [f"{module}.{alias.name}" for alias in node.names]
    return modules


def edges(root: pathlib.Path = APP) -> dict[tuple[str, str], str]:
    """Every (importing app, imported app), with one file that holds such an import."""
    apps = {path.name for path in root.iterdir() if (path / "__init__.py").is_file()}
    found: dict[tuple[str, str], str] = {}
    for app in sorted(apps):
        for path in sorted((root / app).rglob("*.py")):
            if "migrations" in path.relative_to(root).parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            package = (root.name, *path.relative_to(root).parts[:-1])
            for module in _imported_modules(tree, package):
                parts = module.split(".")
                if parts[0] == "app" and len(parts) > 1 and parts[1] in apps and parts[1] != app:
                    found.setdefault((app, parts[1]), path.relative_to(root.parent).as_posix())
    return found


def mutual_pairs(found: dict[tuple[str, str], str]) -> set[tuple[str, str]]:
    return {(a, b) for (a, b) in found if a < b and (b, a) in found}


def test_no_new_pair_of_apps_imports_each_other() -> None:
    found = edges()
    new = sorted(mutual_pairs(found) - MUTUAL_PAIRS)
    lines = [
        f"{a} <-> {b}: {found[(a, b)]} imports app.{b}, and {found[(b, a)]} imports app.{a}"
        for a, b in new
    ]
    assert not new, (
        "apps that now import each other and did not before (see this file's docstring):\n"
        + "\n".join(lines)
    )


def test_a_pair_that_was_untangled_is_taken_off_the_list() -> None:
    gone = sorted(MUTUAL_PAIRS - mutual_pairs(edges()))
    assert not gone, f"no longer mutual, so take off MUTUAL_PAIRS: {gone}"


def test_the_foundation_learns_about_no_new_app() -> None:
    found = edges()
    imported = {b for (a, b) in found if a == "core"}
    new = sorted(imported - CORE_IMPORTS)
    lines = [f"app.{b}, in {found[('core', b)]}" for b in new]
    assert not new, "app.core now imports:\n" + "\n".join(lines)
    gone = sorted(CORE_IMPORTS - imported)
    assert not gone, f"app.core no longer imports these, so take off CORE_IMPORTS: {gone}"


def test_the_lists_name_only_apps_that_exist() -> None:
    apps = set(_apps())
    named = {app for pair in MUTUAL_PAIRS for app in pair} | CORE_IMPORTS
    assert named <= apps, sorted(named - apps)
    assert all(a < b for a, b in MUTUAL_PAIRS)


def test_the_reader_sees_an_import_wherever_it_stands(tmp_path: pathlib.Path) -> None:
    """Top of the module, in a function, under TYPE_CHECKING, `from app import x`, relative."""
    root = tmp_path / "app"
    sources = {
        "one/__init__.py": "",
        "one/a.py": "def f():\n    from app.two import thing\n    return thing\n",
        "one/migrations/0001_x.py": "from app.four import y\n",
        "two/__init__.py": "",
        "two/b.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import app.one.a\n",
        "three/__init__.py": "",
        "three/c.py": "from app import one\nfrom . import d\nimport json\n",
        "four/__init__.py": "",
        "four/e.py": "from ..three import c\nfrom . import f\n",
        "four/deep/__init__.py": "",
        "four/deep/g.py": "from ... import two\nfrom ..e import h\n",
    }
    for name, source in sources.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    found = edges(root)
    assert set(found) == {
        ("one", "two"),
        ("two", "one"),
        ("three", "one"),
        ("four", "three"),
        ("four", "two"),
    }
    assert mutual_pairs(found) == {("one", "two")}
    assert found[("one", "two")] == "app/one/a.py"
