"""Judge the previous version's tests on the new version's database.

    previous_on_new_schema.py ARTIFACTS ALLOWED

Reads the junit files the run left. Every failure must be one ``ALLOWED`` names, with a reason. A
run that left no result, or lost a shard, proved nothing and fails.
"""

from __future__ import annotations

import fnmatch
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def allowed_failures(text: str) -> list[str]:
    patterns = []
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        pattern, separator, reason = line.partition("  # ")
        if not separator or not reason.strip():
            raise ValueError(f"no reason: {line}")
        patterns.append(pattern.strip())
    return patterns


def outcome(files: list[Path]) -> tuple[int, list[str]]:
    """How many tests ran, and which of them did not pass."""
    ran, bad = 0, []
    for file in files:
        for case in ET.parse(file).getroot().iter("testcase"):  # noqa: S314 - pytest wrote it here
            ran += 1
            if case.find("failure") is not None or case.find("error") is not None:
                bad.append(f"{case.get('classname')}::{case.get('name')}")
    return ran, bad


def main(argv: list[str]) -> int:
    artifacts, allowed = Path(argv[0]), allowed_failures(Path(argv[1]).read_text(encoding="utf-8"))
    files = sorted(artifacts.glob("junit-tests-*.xml"))
    ran, bad = outcome(files)
    print(f"{len(files)} shards, {ran} tests, {len(bad)} failed")
    left = [t for t in bad if not any(fnmatch.fnmatchcase(t, p) for p in allowed)]
    for name in bad:
        print(("NOT ALLOWED " if name in left else "allowed     ") + name)
    if len(files) != 2 or ran < 100:
        print("a shard is missing: this proved nothing")
        return 1
    return 1 if left else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
