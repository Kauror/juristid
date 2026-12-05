"""The retention dry run reads a backup root and only prints (TQ-D2, r108 review).

No retention policy is decided (docs/open-decisions.md). The calculator exists
so the owner can decide with numbers, which makes two things load-bearing:

* it changes nothing — not a set, a pool object, a mode or a timestamp, and it
  leaves no file behind;
* its arithmetic about the shared pools is right: deleting a set frees its
  dump, and a pool object becomes reclaimable only when *no* kept set names it.
  A calculator that counted pool objects per set would promise space that
  deleting sets never frees.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
SCRIPT = ROOT / "scripts" / "deploy" / "juristid-retention-dryrun.sh"
BASH = shutil.which("bash") or "bash"

# CI installs gawk with the OCR packages and refuses unlisted skips, so in CI a missing
# gawk fails loudly (the script dies); only a developer machine without it skips.
pytestmark = pytest.mark.skipif(
    shutil.which("gawk") is None and not os.environ.get("GITHUB_ACTIONS"), reason="needs gawk"
)


def _set(root: Path, stamp: str, revision: str, evidence: list[str], dump: bytes) -> None:
    set_dir = root / "sets" / stamp
    set_dir.mkdir(parents=True)
    (set_dir / "database.dump").write_bytes(dump)
    (set_dir / "manifest.json").write_text(
        "{\n"
        '  "manifest_version": 3,\n'
        f'  "created_at": "{stamp}",\n'
        '  "project": "juristid-main",\n'
        f'  "application_revision": "{revision}",\n'
        '  "postgresql_server_version_num": "180007",\n'
        "}\n",
        encoding="utf-8",
    )
    (set_dir / "evidence.files0").write_bytes(b"".join(p.encode() + b"\0" for p in evidence))
    (set_dir / "legacy-source.files0").write_bytes(b"")


def _pool(root: Path, path: str, size: int) -> None:
    target = root / "evidence" / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"x" * size)


def _snapshot(root: Path) -> dict[str, tuple[int, int, int]]:
    return {
        str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mode, p.stat().st_mtime_ns)
        for p in root.rglob("*")
    }


def _run(root: Path, *extra: str) -> str:
    result = subprocess.run(  # noqa: S603 - a fixed interpreter and a repository script
        [BASH, str(SCRIPT), "--backup-root", str(root), *extra],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env={**os.environ, "LC_ALL": "C"},
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.fixture
def backup_root(tmp_path: Path) -> Path:
    root = tmp_path / "backups"
    (root / "legacy-source").mkdir(parents=True)
    # Pool: 'old' is named only by the oldest set, 'shared' by every set,
    # 'never' by none (history from before membership existed).
    _pool(root, "aa/old", 1000)
    _pool(root, "aa/shared", 300)
    _pool(root, "aa/never", 5000)
    # Sixty daily sets, one revision change in the middle.
    for day in range(60):
        month, mday = (10, day + 1) if day < 31 else (11, day - 30)
        stamp = f"2026{month:02d}{mday:02d}T204500Z"
        revision = "a" * 40 if day < 30 else "b" * 40
        members = ["aa/old", "aa/shared"] if day == 0 else ["aa/shared"]
        _set(root, stamp, revision, members, b"d" * 100)
    return root


def test_it_changes_nothing_and_leaves_nothing_behind(backup_root: Path) -> None:
    before = _snapshot(backup_root)
    _run(backup_root, "--list", "30d")
    assert _snapshot(backup_root) == before


def test_keep_all_frees_nothing_and_reports_history_no_set_names(backup_root: Path) -> None:
    out = _run(backup_root)
    block = out.split("== keep-all")[1].split("== ")[0]
    assert "sets kept            60 of 60" in block
    assert "dropped 0" in block
    # 'never' is named by no set even when every set is kept: 1 object.
    assert "pool objects named   1 (" in block.split("by NO kept set")[0].splitlines()[-1]
    assert "of which 0 (" in block


def test_dropping_the_only_set_naming_an_object_orphans_it_and_frees_only_dumps(
    backup_root: Path,
) -> None:
    out = _run(backup_root, "--list", "30d+releases")
    block = out.split("== 30d+releases")[1].split("== ")[0]
    # 30 days back from the newest set, plus the four release sets
    # (first and last of each revision): the oldest set is a release set, so
    # its object stays named.
    assert "aa/" not in out  # never a path
    lines = [line for line in block.splitlines() if line.strip().startswith("2026")]
    kept = [line.split()[0] for line in lines if " keep " in f" {line} "]
    assert "20261001T204500Z" in kept  # the first set of revision a
    assert "20261030T204500Z" in kept  # the last set of revision a (rollback point)
    assert "20261002T204500Z" not in kept
    assert "of which 0 (" in block


def test_a_policy_that_drops_the_naming_set_reports_the_object_as_newly_unnamed(
    tmp_path: Path,
) -> None:
    root = tmp_path / "backups"
    (root / "legacy-source").mkdir(parents=True)
    _pool(root, "aa/old", 1000)
    _pool(root, "aa/shared", 300)
    # One revision throughout: the set of 2 October is neither a release set
    # nor inside the 30-day window, and it alone names 'old'.
    for day in range(1, 41):
        stamp = f"202610{day:02d}T204500Z" if day <= 31 else f"202611{day - 31:02d}T204500Z"
        members = ["aa/old", "aa/shared"] if day == 2 else ["aa/shared"]
        _set(root, stamp, "c" * 40, members, b"d" * 100)
    out = _run(root)
    plain = out.split("== 30d\n")[1].split("== ")[0]
    assert "of which 1 (" in plain
    assert "dropped 9, freeing" in plain
    with_releases = out.split("== 30d+releases")[1].split("== ")[0]
    assert "of which 1 (" in with_releases
    assert "dropped 8, freeing" in with_releases
