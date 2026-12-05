"""Who can read and write what in a backup root: a POSIX DAC model.

SYNTHETIC REHEARSAL TOOLING (confidentiality-plan.sh). The KOCORP Compute job
runs as one uid and cannot chown, so the kernel cannot be asked how uid 10001
or an operator account would fare. This answers it from the REAL modes on disk
and the ownership production has (read on the host 4.12.2026):

    backup root, sets/, each set and its files, fingerprints/   root:root
    a set the Lovable lane shared (dir 0750, files 0640)         root:10001
    evidence/, legacy-source/ and every pool object              10001:10001

Subjects: root (DAC bypass), the application on the host (10001:10001), the
application inside the Lovable one-off container, whose view starts at the
bind-mounted set directory (/backup-set) and so never traverses its parents,
an operator account (1000, group users) and «other» (65534). No ACLs (none on
the host; the backup script reports any).

Usage: posix-access.py BACKUP_ROOT SET_DIR
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

ROOT_UID = 0
APP = 10001
SUBJECTS = {
    "root": (0, {0}),
    "app (host path)": (APP, {APP}),
    "app (container, set mounted at /backup-set)": (APP, {APP}),
    "operator (1000, users)": (1000, {100}),
    "other (65534)": (65534, {65534}),
}


def owner_of(path: Path, backup_root: Path) -> tuple[int, int]:
    relative = path.relative_to(backup_root).parts
    if relative and relative[0] in ("evidence", "legacy-source"):
        return APP, APP
    mode = stat.S_IMODE(path.stat().st_mode)
    if len(relative) >= 2 and relative[0] == "sets":
        set_dir = backup_root / "sets" / relative[1]
        if stat.S_IMODE(set_dir.stat().st_mode) == 0o750 and (len(relative) == 2 or mode == 0o640):
            return ROOT_UID, APP
    return ROOT_UID, ROOT_UID


def bits(path: Path, backup_root: Path, uid: int, gids: set[int]) -> int:
    if uid == 0:
        return 7
    mode = stat.S_IMODE(path.stat().st_mode)
    owner, group = owner_of(path, backup_root)
    if uid == owner:
        return (mode >> 6) & 7
    if group in gids:
        return (mode >> 3) & 7
    return mode & 7


def can(subject: str, target: Path, want: str, backup_root: Path, mount: Path) -> bool:
    uid, gids = SUBJECTS[subject]
    start = mount if "container" in subject else backup_root
    if "container" in subject and mount not in (target, *target.parents):
        return False  # not in the container at all
    directory = target if want == "create" else target.parent
    chain = [directory, *[p for p in directory.parents if start in (p, *p.parents)]]
    if not all(bits(p, backup_root, uid, gids) & 1 for p in chain):
        return False
    if want == "read":
        return bool(bits(target, backup_root, uid, gids) & 4)
    return (bits(target, backup_root, uid, gids) & 3) == 3  # create = w+x on the dir


def first_file(tree: Path) -> Path | None:
    for directory, _, files in sorted(os.walk(tree)):
        if files:
            return Path(directory) / sorted(files)[0]
    return None


def main(backup_root: Path, set_dir: Path) -> None:
    objects: list[tuple[str, Path, str]] = [
        (f"read {name}", set_dir / name, "read")
        for name in (
            "database.dump",
            "manifest.json",
            "SHA256SUMS",
            "VERIFIED-L2",
            "evidence.files0",
        )
        if (set_dir / name).exists()
    ]
    for label, tree in (("an evidence object", "evidence"), ("a page-XML object", "legacy-source")):
        found = first_file(backup_root / tree)
        if found is not None:
            objects.append((f"read {label}", found, "read"))
    fingerprint = first_file(backup_root / "fingerprints")
    if fingerprint is not None:
        objects.append(("read a fingerprint", fingerprint, "read"))
    objects.append(("add a file to the evidence pool", backup_root / "evidence", "create"))
    objects.append(("add a set under sets/", backup_root / "sets", "create"))

    width = max(len(label) for label, _, _ in objects)
    print(
        f"set {set_dir.name}: dir {stat.S_IMODE(set_dir.stat().st_mode):o}; "
        f"root {stat.S_IMODE(backup_root.stat().st_mode):o}, "
        f"sets/ {stat.S_IMODE((backup_root / 'sets').stat().st_mode):o}, "
        f"evidence/ {stat.S_IMODE((backup_root / 'evidence').stat().st_mode):o}"
    )
    print(
        " " * (width + 2)
        + " | ".join(
            name.split(" ")[0] + ("(c)" if "container" in name else "") for name in SUBJECTS
        )
    )
    for label, target, want in objects:
        row = []
        for subject in SUBJECTS:
            row.append(
                ("yes" if can(subject, target, want, backup_root, set_dir) else "no").ljust(
                    len(subject.split(" ")[0]) + (3 if "container" in subject else 0)
                )
            )
        print(f"{label.ljust(width)}  " + " | ".join(row))


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
