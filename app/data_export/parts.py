"""The finished folder as ZIP files of a size one can download (docs/adr/0268 §8).

Every part unpacks into the same `juristid/` folder, and only all of them
together are the export. A Teema is never split between two parts, small years
share one, and a large year has several. Each part is read back after it is
written: every file of the export is in exactly one part, with its own content.
"""

from __future__ import annotations

import hashlib
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from app.data_export.files import CHUNK, sha256_of

#: What every part unpacks to. Short, because Windows counts it in every path.
TOP = "juristid"
CHECKSUMS = "kontrollsummad.txt"
HOW_TO = "KUIDAS.txt"

#: Pages and tables shrink to a tenth. Documents are compressed already.
_SHRINKS = frozenset({".html", ".json", ".jsonl", ".csv", ".txt", ".xml"})


class PartsWrong(Exception):
    """A part does not hold what it should. Nothing was handed over."""


@dataclass
class Part:
    name: str
    paths: list[str] = field(default_factory=list)


#: What belongs together, with its size.
Unit = tuple[str, list[str], int]


def _units(root: Path, sizes: dict[str, int]) -> dict[str, dict[str, Unit]]:
    """Files by what must stay together: a Teema's folder, else the file alone."""
    found: dict[str, dict[str, tuple[str, list[str], int]]] = {}
    for path, size in sizes.items():
        pieces = path.split("/")
        if pieces[0] == "teemad":
            group, year, key = "teemad", pieces[1], "/".join(pieces[:3])
        elif pieces[0] == "teemata":
            group, year, key = "teemata", "", path
        else:
            group, year, key = "ulevaade", "", path
        _, paths, total = found.setdefault(group, {}).get(key, (year, [], 0))
        paths.append(path)
        found[group][key] = (year, paths, total + size)
    return found


def _packed(units: Iterable[Unit], limit: int) -> Iterator[list[str]]:
    held: list[str] = []
    weight = 0
    for _, paths, size in units:
        if held and weight + size > limit:
            yield held
            held, weight = [], 0
        held += paths
        weight += size
    if held:
        yield held


def _by_year(units: Iterable[Unit], limit: int) -> Iterator[tuple[str, list[Unit]]]:
    """Whole years together while they fit, named by the first and the last."""
    years: dict[str, list[Unit]] = {}
    for unit in units:
        years.setdefault(unit[0], []).append(unit)
    held: list[Unit] = []
    names: list[str] = []
    weight = 0

    def name() -> str:
        return names[0] if len(names) == 1 else f"{names[0]}-{names[-1]}"

    for year in sorted(years):
        size = sum(unit[2] for unit in years[year])
        if held and weight + size > limit:
            yield name(), held
            held, names, weight = [], [], 0
        held = held + years[year]
        names.append(year)
        weight += size
    if held:
        yield name(), held


def plan(root: Path, limit: int) -> list[Part]:
    sizes = {
        path.relative_to(root).as_posix(): path.stat().st_size
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }
    groups = _units(root, sizes)
    named: list[tuple[str, list[Unit]]] = [("ulevaade", list(groups["ulevaade"].values()))]
    named += [
        (f"teemad-{years}", units)
        for years, units in _by_year(groups.get("teemad", {}).values(), limit)
    ]
    if "teemata" in groups:
        named.append(("teemata", list(groups["teemata"].values())))
    parts = []
    for name, units in named:
        pieces = list(_packed(units, limit))
        for number, paths in enumerate(pieces, start=1):
            parts.append(Part(name if len(pieces) == 1 else f"{name}-osa{number}", paths))
    return parts


def checksums(root: Path, *, skip: Iterable[str] = ()) -> dict[str, str]:
    skipped = set(skip)
    return {
        relative: sha256_of(path)
        for path in sorted(root.rglob("*"))
        if path.is_file() and (relative := path.relative_to(root).as_posix()) not in skipped
    }


def as_lines(sums: dict[str, str]) -> str:
    """The format `sha256sum -c` reads."""
    return "".join(f"{digest}  {path}\n" for path, digest in sums.items())


def read_lines(content: str) -> dict[str, str]:
    sums = {}
    for line in content.splitlines():
        digest, _, path = line.partition("  ")
        sums[path] = digest
    return sums


def _write_part(root: Path, target: Path, part: Part, before: Callable[[], None]) -> None:
    with zipfile.ZipFile(target, "x", allowZip64=True) as archive:
        for path in part.paths:
            before()
            shrinks = Path(path).suffix.lower() in _SHRINKS
            archive.write(
                root / path,
                f"{TOP}/{path}",
                zipfile.ZIP_DEFLATED if shrinks else zipfile.ZIP_STORED,
            )


def _check_part(target: Path, sums: dict[str, str], seen: set[str]) -> None:
    with zipfile.ZipFile(target) as archive:
        for entry in archive.infolist():
            path = entry.filename.removeprefix(f"{TOP}/")
            if path in seen:
                raise PartsWrong(f"{path} is in two parts")
            seen.add(path)
            digest = hashlib.sha256()
            with archive.open(entry) as handle:
                while chunk := handle.read(CHUNK):
                    digest.update(chunk)
            if digest.hexdigest() != sums.get(path):
                raise PartsWrong(f"{target.name}: {path} is not what was exported")


def write_parts(
    root: Path,
    out: Path,
    *,
    stem: str,
    limit: int,
    how_to: str,
    before: Callable[[], None] = lambda: None,
) -> list[Path]:
    """Every file under `root` into ZIPs in `out` (an empty folder), proved."""
    sums = checksums(root)
    seen: set[str] = set()
    written = []
    for part in plan(root, limit):
        target = out / f"{stem}-{part.name}.zip"
        _write_part(root, target, part, before)
        _check_part(target, sums, seen)
        written.append(target)
    if seen != set(sums):
        raise PartsWrong(f"{len(set(sums) - seen)} files are in no part")
    listed = {path.name: sha256_of(path) for path in written}
    (out / CHECKSUMS).write_text(as_lines(listed), encoding="utf-8", newline="\n")
    (out / HOW_TO).write_text(how_to, encoding="utf-8", newline="\r\n")
    return written
