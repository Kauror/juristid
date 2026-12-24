"""Decide what a new release says; a person names only the versions it may follow.

    plan_release.py --target SHA --version NAME --follows SHA [--follows SHA] --migrations DIR \
        --documents DIR --taken TAGS --proofs RUNS --out plan.json

`--migrations` holds `<sha>.txt` for the target and every version it may follow: every migration
that version has, one a line. `--documents` holds the signed `release.json` of the earlier
releases, `--taken` every release tag there has been, `--proofs` the runs of
`previous-on-new-schema.yml` as GitHub lists them. Used by `.github/workflows/sign-release.yml`
(docs/adr/0276). Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

SHA = re.compile(r"[0-9a-f]{40}")
TAG = re.compile(r"(?:test|live)-([1-9][0-9]{0,8})")
PROOF = ".github/workflows/previous-on-new-schema.yml"


class PlanError(Exception):
    """The release could never install, or would promise something nobody proved."""


def next_sequence(tags: Iterable[str]) -> int:
    """Even numbers for releases; the odd one after each is kept for the way back from it."""
    taken = [int(found[1]) for tag in tags if (found := TAG.fullmatch(tag))]
    return (max(taken, default=0) // 2 + 1) * 2


def proven(runs: Iterable[Mapping[str, Any]], target: str) -> set[str]:
    """The versions whose own tests passed on the target's database, by main's own workflow."""
    return {
        run["display_title"].removeprefix("Previous ").split(" ")[0]
        for run in runs
        if run["path"].split("@")[0] == PROOF
        and run["event"] == "workflow_dispatch"
        and run["head_branch"] == "main"
        and run["head_sha"] == target
        and run["conclusion"] == "success"
        and run["display_title"].startswith("Previous ")
    }


def plan(
    target: str,
    version: str,
    follows: list[str],
    has: Mapping[str, set[str]],
    documents: list[Mapping[str, Any]],
    tags: Iterable[str],
    proofs: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    if not follows or len(set(follows)) != len(follows) or target in follows:
        raise PlanError("name the versions it may follow, each once, and not itself")
    # A database that met a migration keeps it, after a way back too. A version without it, such
    # as a repair cut from an older one, would find a database it does not know.
    met = {name for doc in documents for name in doc["migrations"]}
    for old in follows:
        met |= has[old]
    if lost := sorted(met - has[target]):
        raise PlanError(f"it leaves out migrations a server may already have: {', '.join(lost)}")
    earlier = [doc for doc in documents if not doc["is_return"]]
    if any(doc["revision"] == target for doc in earlier):
        raise PlanError("this version has been released already")
    if any(doc["version"] == version for doc in earlier):
        raise PlanError(f"{version} is the name of an earlier release: change deploy/release.toml")
    # A data step runs once, on the server's way to this version. One that skips the version with
    # the step would never run it.
    for old in follows:
        at = max((doc["sequence"] for doc in earlier if doc["revision"] == old), default=0)
        if skipped := [doc for doc in earlier if doc["data_steps"] and doc["sequence"] > at]:
            raise PlanError(f"{old[:12]} would skip the data steps of {skipped[0]['version']}")
    passed = proven(proofs, target)
    unproven = [v for v in follows if has[v] != has[target] and v not in passed]
    previous = max(earlier, key=lambda doc: int(doc["sequence"]), default=None)
    return {
        "sequence": next_sequence(tags),
        "follows": follows,
        "migrations": sorted(has[target] - set[str].intersection(*(has[v] for v in follows))),
        "previous_works_on_schema": not unproven,
        "unproven": unproven,
        # Whose «Uuendused» this version's are compared with, and whose changes stand behind them.
        "previous_sequence": previous["sequence"] if previous else None,
        "previous_revision": previous["revision"] if previous else follows[0],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Plan a release.")
    parser.add_argument("--target", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--follows", action="append", required=True)
    parser.add_argument("--migrations", type=Path, required=True)
    parser.add_argument("--documents", type=Path, required=True)
    parser.add_argument("--taken", type=Path, required=True)
    parser.add_argument("--proofs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    o = parser.parse_args(argv)
    try:
        if not all(SHA.fullmatch(version) for version in (o.target, *o.follows)):
            raise PlanError("a version is a full 40-character commit")
        has = {
            version: set((o.migrations / f"{version}.txt").read_text(encoding="ascii").split())
            for version in (o.target, *o.follows)
        }
        if not all(has.values()):
            raise PlanError("a version without any migration was not read")
        found = plan(
            o.target,
            o.version,
            o.follows,
            has,
            [json.loads(p.read_text(encoding="ascii")) for p in o.documents.glob("*.json")],
            o.taken.read_text(encoding="ascii").split(),
            json.loads(o.proofs.read_text(encoding="utf-8")),
        )
    except (PlanError, OSError, ValueError, KeyError) as error:
        print(f"REFUSED {error}", file=sys.stderr)
        return 1
    o.out.write_text(json.dumps(found, indent=2) + "\n", encoding="ascii")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
