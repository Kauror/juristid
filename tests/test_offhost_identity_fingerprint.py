"""The off-host identity record names the fingerprint taken at its set (TQ-D2-01).

`deploy/unraid-main/offhost-backup.sh` writes a recovery-identity record beside
each copy, and a restorer compares the restored stack against the fingerprint
it names (OFFHOST-BACKUP.md §7 step 7). The draft picked
`fp-before-release-<the set's application_revision>.json`. The release kit
names a fingerprint after the release it is about to deploy and takes it while
the previous revision still runs, so every such file is older than every set
of its revision and describes the database before that release's migrations
(read on the host 4.12.2026: 122 files, none taken at a set of its own
revision). A restore compared against it fails on migration leaves and counts,
in the middle of a disaster, for a reason that is not the restore's.

Now: an explicit `--fingerprint` from whoever took it, else exactly one
`fp-at-set-<set id>-*.json`, else none — and the record says so.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from django.conf import settings

ROOT = Path(settings.BASE_DIR)
LIB = ROOT / "scripts" / "deploy" / "lib.sh"
WRAPPER = ROOT / "deploy" / "unraid-main" / "offhost-backup.sh"
BASH = shutil.which("bash") or "bash"
SET_ID = "20261203T204501Z"


def _name(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - a fixed interpreter and a repository path
        [
            BASH,
            "-c",
            f'set -euo pipefail; . "{LIB.as_posix()}"; set_fingerprint_name "$1" "$2"',
            "_",
            root.as_posix(),
            SET_ID,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def _fingerprints(tmp_path: Path, *names: str) -> Path:
    directory = tmp_path / "fingerprints"
    directory.mkdir(parents=True)
    for name in names:
        (directory / name).write_text("{}", encoding="utf-8")
    return tmp_path


def test_the_fingerprint_taken_at_the_set_is_the_one_named(tmp_path: Path) -> None:
    root = _fingerprints(
        tmp_path,
        f"fp-at-set-{SET_ID}-release-c4beea3a3c23.json",
        "fp-before-release-c4beea3a3c23.json",
        "fp-at-set-20261202T204501Z-release-680251c18502.json",
    )
    result = _name(root)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"fp-at-set-{SET_ID}-release-c4beea3a3c23.json"


def test_a_release_fingerprint_for_the_sets_own_revision_is_never_chosen(tmp_path: Path) -> None:
    root = _fingerprints(tmp_path, "fp-before-release-c4beea3a3c23.json")
    result = _name(root)
    assert result.returncode == 1
    assert result.stdout == ""


def test_two_candidates_are_no_answer_rather_than_a_guess(tmp_path: Path) -> None:
    root = _fingerprints(
        tmp_path,
        f"fp-at-set-{SET_ID}-release-aaaaaaaaaaaa.json",
        f"fp-at-set-{SET_ID}-release-bbbbbbbbbbbb.json",
    )
    assert _name(root).returncode == 1


def test_no_fingerprints_directory_is_no_answer(tmp_path: Path) -> None:
    assert _name(tmp_path).returncode == 1


def test_the_wrapper_no_longer_derives_the_fingerprint_from_the_revision() -> None:
    text = WRAPPER.read_text(encoding="utf-8")
    assert "fp-before-release-${REVISION" not in text
    assert 'set_fingerprint_name "$BACKUP_ROOT" "$SET_ID"' in text
    assert "--fingerprint) FINGERPRINT=" in text
