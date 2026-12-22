"""The checks worth three minutes before a push, in one command.

    uv run python scripts/check_before_push.py

Between 14 and 22 December 2026 the FULL tier failed 94 times. 54 of those
rounds belonged to pull requests that were never drafts, so nothing cheap had
looked at them first: 11 failed on formatting, lint or types alone and 15 on a
database-free guard test that takes seconds. This says the same on a laptop,
before the push (docs/ci-architecture.md, "Before a push").

What it runs, stopping at the first failure:

1. `ruff format --check`, `ruff check` and `mypy` — the preflight's three;
2. the database-free guard tests (`ci_guard_tests.py`), and the CI tests when
   the change touches CI. No PostgreSQL is needed for either.

`--with-database` adds the changed test files the FAST tier would run
(`ci_focused_selection.select`); they need the local PostgreSQL.

It is a convenience, never evidence: the FAST tier still runs on the draft and
only a green FULL run merges anything (AGENTS.md, "CI tiers"). What it cannot
do is render a page. When the change can move a picture it says so, because
baselines come only from the draft's `Visual regression` job.
"""

from __future__ import annotations

import argparse
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ci_focused_selection  # noqa: E402  (the repository root has to be importable first)

#: What a branch is compared with when nothing else is named.
DEFAULT_BASE = "origin/main"


def _git(*arguments: str) -> list[str]:
    # A fixed command line built here; `git` is the developer's own.
    completed = subprocess.run(  # noqa: S603
        ["git", *arguments],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return [line for line in completed.stdout.splitlines() if line.strip()]


def changed_paths(base: str) -> list[str]:
    """Every path this branch changes: committed since `base`, staged, unstaged and new."""
    merge_base = _git("merge-base", base, "HEAD")[0]
    paths = {
        *_git("diff", "--name-only", merge_base, "HEAD"),
        *_git("diff", "--name-only", "HEAD"),
        *_git("ls-files", "--others", "--exclude-standard"),
    }
    return sorted(paths)


def plan(changed: list[str], *, with_database: bool) -> list[tuple[str, list[str]]]:
    """The named commands to run, in order. Pure, so a test can hold the rule."""
    ci_tests = [
        path.relative_to(ROOT).as_posix()
        for path in sorted(ROOT.glob(ci_focused_selection.CI_TESTS_GLOB))
    ]
    selection = ci_focused_selection.select(changed, ci_tests=ci_tests)
    tests = list(selection.run if with_database else selection.fixed)
    steps = [
        ("Formatting", ["uv", "run", "ruff", "format", "--check", "."]),
        ("Lint", ["uv", "run", "ruff", "check", "."]),
        ("Static types", ["uv", "run", "mypy"]),
    ]
    if tests:
        label = "Guard tests and changed tests" if with_database else "Guard tests"
        steps.append((label, ["uv", "run", "pytest", "-q", "-p", "no:cacheprovider", *tests]))
    return steps


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--base", default=DEFAULT_BASE, help="The branch this one will merge into.")
    parser.add_argument(
        "--with-database",
        action="store_true",
        help="Also run the changed test files (needs the local PostgreSQL).",
    )
    args = parser.parse_args(argv)

    changed = changed_paths(args.base)
    print(f"{len(changed)} changed path(s) against {args.base}", flush=True)
    for name, command in plan(changed, with_database=args.with_database):
        started = time.monotonic()
        shown = " ".join(command[:6]) + (" ..." if len(command) > 6 else "")
        print(f"\n== {name}: {shown}", flush=True)
        # The commands are the fixed ones `plan` builds; `uv` is the developer's own.
        result = subprocess.run(command, cwd=ROOT, check=False)  # noqa: S603
        elapsed = time.monotonic() - started
        if result.returncode != 0:
            print(f"\nFAILED at {name} after {elapsed:.0f}s. Fix this before pushing.")
            return result.returncode
        print(f"ok ({elapsed:.0f}s)", flush=True)

    print("\nAll local checks passed.")
    if ci_focused_selection.touches_ui(changed):
        print(
            "This change can move a picture. Open the pull request as a draft and take the"
            " baselines from its Visual regression job before marking it ready."
        )
    print("Open the pull request as a draft (`gh pr create --draft`); mark it ready once.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
