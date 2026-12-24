"""Write `release.json`, the signed statement a server installs a version from (docs/adr/0272).

The image archive and its manifest are what `release-image.yml` built, scanned and recorded.
This turns that manifest, and the decisions a person made about the release, into one small
JSON document. The document is then signed; a server believes nothing that is not in it.

    release_json.py build --manifest release-manifest-<sha12>.txt --out release.json \
        --key-class live --sequence 12 --said release.toml --host-version 1 \
        --follows <sha> [--follows <sha>] --migrations migrations.txt \
        --notes uuendused.toml --notes-before uuendused-of-the-version-before.toml \
        [--previous release-before.json] [--previous-works-on-schema] [--search-rebuild]
    release_json.py return --of release.json --previous old-release.json --out return.json \
        --sequence 13
    release_json.py check release.json
    release_json.py said release.toml   # the version and the data steps, as JSON

`release.toml` is `deploy/release.toml` of the commit that is released: its name and its data
steps are reviewed with the code, and nobody who starts the signing can type others.

`return` prepares the way back that is offered together with a live release: a release of its
own, with a higher sequence number, naming the previous image. It is refused when
the previous version is not proven to work on the new schema, because it never restores a
backup.

`changes` is what the administrator reads before installing: the lines this version added to
«Uuendused», and after them those of the versions before it, taken over from `--previous` (the
newest release that is not a return). A server that skipped versions shows every entry down to
the version it runs.

`scripts/deploy/juristid-verify-release.sh` holds a document to the same rules on the server,
in bash and jq; `tests/test_release_json.py` runs one set of good and bad documents through
both. Standard library only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

FORMAT = 1
KEY_CLASSES = ("test", "live")
MAX_SEQUENCE = 999_999_999

SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
VERSION = re.compile(r"r[1-9][0-9]{0,4}(-[a-z0-9]{1,16})?")
MIGRATION = re.compile(r"[a-z][a-z0-9_]*\.[0-9]{4}_[a-z0-9_]+")
#: Only a command written to be a data step, never one that is there for something else.
COMMAND = re.compile(r"data_step_[a-z0-9_]{1,60}")
ARGUMENT = re.compile(r"[A-Za-z0-9_.,:=/@-]{1,200}")

KEYS = frozenset(
    {
        "changes",
        "format",
        "key_class",
        "sequence",
        "version",
        "is_return",
        "revision",
        "follows",
        "image",
        "migrations",
        "previous_works_on_schema",
        "data_steps",
        "search_rebuild",
        "host_version",
    }
)
#: The build, the scan, the runtime check and the archive must all name one image.
SAME_IMAGE = ("image_id", "scanned_image_id", "runtime_checked_image_id", "archive_image_id")
IMAGE_KEYS = frozenset({"id", "tag", "archive", "archive_sha256", "archive_bytes"})
CHANGE_KEYS = frozenset({"version", "revision", "lines"})
#: The server reads no larger file.
MAX_BYTES = 65536
MAX_CHANGES = 20
#: Characters nobody sees in a line of text: controls, and those that turn or join it.
UNSEEN = (
    (0x00, 0x1F),
    (0x7F, 0x9F),
    (0x200B, 0x200F),
    (0x2028, 0x202E),
    (0x2060, 0x206F),
    (0xD800, 0xDFFF),
    (0xFEFF, 0xFEFF),
)


class ReleaseError(Exception):
    """The document would not be believed, or must not be written."""


def _whole(value: Any, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _text(value: Any, shape: re.Pattern[str]) -> bool:
    return isinstance(value, str) and shape.fullmatch(value) is not None


def _list(value: Any, shape: re.Pattern[str]) -> bool:
    return (
        isinstance(value, list)
        and all(_text(v, shape) for v in value)
        and len(set(value)) == len(value)
    )


def _line(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 2000
        and not any(low <= ord(char) <= high for char in value for low, high in UNSEEN)
    )


def _changes(value: Any, revision: Any) -> bool:
    return (
        isinstance(value, list)
        and 1 <= len(value) <= MAX_CHANGES
        and all(
            isinstance(entry, dict)
            and set(entry) == CHANGE_KEYS
            and _text(entry["version"], VERSION)
            and _text(entry["revision"], SHA)
            and isinstance(entry["lines"], list)
            and all(_line(line) for line in entry["lines"])
            for entry in value
        )
        and value[0]["revision"] == revision
        and len({entry["revision"] for entry in value}) == len(value)
    )


def problems(doc: Any) -> list[str]:
    """Every reason not to believe ``doc``; an empty list when there is none."""
    if not isinstance(doc, dict):
        return ["not an object"]
    if set(doc) != KEYS:
        return [f"keys differ: {', '.join(sorted(set(doc) ^ KEYS))}"]
    image = doc["image"]
    if not isinstance(image, dict) or set(image) != IMAGE_KEYS:
        return ["image: keys differ"]
    short = doc["revision"][:12] if isinstance(doc["revision"], str) else ""
    rules = {
        "changes": _changes(doc["changes"], doc["revision"]),
        "format": _whole(doc["format"], FORMAT, FORMAT),
        "key_class": doc["key_class"] in KEY_CLASSES,
        "sequence": _whole(doc["sequence"], 1, MAX_SEQUENCE),
        "version": _text(doc["version"], VERSION),
        "is_return": isinstance(doc["is_return"], bool),
        "revision": _text(doc["revision"], SHA),
        "follows": _list(doc["follows"], SHA)
        and len(doc["follows"]) >= 1
        and doc["revision"] not in doc["follows"],
        "image.id": _text(image["id"], IMAGE_ID),
        "image.tag": image["tag"] == f"juristid-main-web:{short}",
        "image.archive": image["archive"] == f"juristid-main-web-{short}.tar.gz",
        "image.archive_sha256": _text(image["archive_sha256"], DIGEST),
        "image.archive_bytes": _whole(image["archive_bytes"], 1, 20_000_000_000),
        "migrations": _list(doc["migrations"], MIGRATION),
        "previous_works_on_schema": isinstance(doc["previous_works_on_schema"], bool),
        "data_steps": _steps(doc["data_steps"]),
        "search_rebuild": isinstance(doc["search_rebuild"], bool),
        "host_version": _whole(doc["host_version"], 1, 9999),
    }
    found = [name for name, holds in rules.items() if not holds]
    if found:
        return found
    if doc["is_return"] and (doc["migrations"] or doc["data_steps"]):
        found.append("a return changes no data")
    return found


def _steps(value: Any) -> bool:
    return isinstance(value, list) and all(
        isinstance(step, list)
        and len(step) >= 1
        and _text(step[0], COMMAND)
        and all(_text(argument, ARGUMENT) for argument in step[1:])
        for step in value
    )


def dump(doc: dict[str, Any]) -> bytes:
    found = problems(doc)
    if found:
        raise ReleaseError("release.json refused: " + "; ".join(found))
    raw = (json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode()
    if len(raw) > MAX_BYTES:
        raise ReleaseError("release.json is larger than a server reads")
    return raw


def _no_twice(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ReleaseError("a key is there twice")
    return found


def load(path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(path.read_bytes().decode("ascii"), object_pairs_hook=_no_twice)
    except ValueError as error:
        raise ReleaseError(f"{path.name} cannot be read as JSON") from error
    found = problems(doc)
    if found:
        raise ReleaseError(f"{path.name}: " + "; ".join(found))
    return dict(doc)


def said(text: str) -> tuple[str, list[list[str]]]:
    """The version's name and its data steps, from `deploy/release.toml`."""
    try:
        found = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ReleaseError(f"release.toml cannot be read: {error}") from error
    if not {"version"} <= set(found) <= {"version", "data_steps"}:
        raise ReleaseError("release.toml: keys differ")
    version, steps = found["version"], found.get("data_steps", {})
    if not _text(version, VERSION):
        raise ReleaseError("release.toml: version")
    # A step under another name is one forgotten there, or a name mistyped.
    if not isinstance(steps, dict) or set(steps) - {version}:
        raise ReleaseError(f"release.toml: data steps of another release than {version}")
    if not _steps(steps.get(version, [])):
        raise ReleaseError("release.toml: data_steps")
    return version, steps.get(version, [])


# -- building ------------------------------------------------------------------------


def manifest_fields(text: str) -> dict[str, str]:
    """`key: value` lines, the first one wins, as the server's artifact check reads them."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        key, colon, value = line.partition(":")
        if colon and key and " " not in key:
            found.setdefault(key, value.strip())
    return found


def new_lines(now: str, before: str) -> list[str]:
    """What `now` tells its readers that `before` did not, newest first (two uuendused.toml).

    A line reworded on a day older than the newest one in `before` is not news.
    """
    days: dict[dt.date, list[str]] = {}
    known: dict[dt.date, set[str]] = {}
    for day in tomllib.loads(now).get("day", []):
        days.setdefault(day["date"], []).extend(day["changes"])
    for day in tomllib.loads(before).get("day", []):
        known.setdefault(day["date"], set()).update(day["changes"])
    newest = max(known, default=dt.date.min)
    return [
        line
        for date in sorted(days, reverse=True)
        if date >= newest
        for line in days[date]
        if line not in known.get(date, set())
    ]


def changes(
    version: str, revision: str, lines: list[str], previous: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """This version's entry, and the earlier ones behind it as far as they fit."""
    earlier = [e for e in previous["changes"] if e["revision"] != revision] if previous else []
    found = [{"version": version, "revision": revision, "lines": lines}, *earlier][:MAX_CHANGES]
    # Half of what the server reads: the rest of the document has to fit too.
    while len(found) > 1 and len(json.dumps(found, indent=2)) > MAX_BYTES // 2:
        found.pop()
    return found


def build(
    manifest: dict[str, str], *, search_rebuild: bool = False, **decided: Any
) -> dict[str, Any]:
    """The document for the image ``manifest`` describes, with what a person decided.

    The manifest compares the index with one earlier version; ``search_rebuild`` is for the others.
    """
    try:
        same = {
            manifest[k]
            for k in (
                "image_id",
                "scanned_image_id",
                "runtime_checked_image_id",
                "archive_image_id",
            )
        }
        if len(same) != 1:
            raise ReleaseError("the manifest names more than one image")
        passed = all(manifest[k].startswith("PASS") for k in ("runtime_check", "image_scan"))
        if not passed or manifest["image_scan_fixable_high_critical"] != "0":
            raise ReleaseError("the manifest does not say the image passed its checks")
        rebuild = {"YES": True, "NO": False}[manifest["search_rebuild_required"]] or search_rebuild
        size = int(manifest["archive_bytes"])
        return {
            "format": FORMAT,
            "is_return": False,
            "revision": manifest["revision"],
            "image": {
                "id": manifest["image_id"],
                "tag": manifest["image_tag"],
                "archive": manifest["archive"],
                "archive_sha256": manifest["archive_sha256"],
                "archive_bytes": size,
            },
            "search_rebuild": rebuild,
            **decided,
        }
    except (KeyError, ValueError) as error:
        raise ReleaseError(f"the manifest is incomplete: {error}") from error


def make_return(new: dict[str, Any], old: dict[str, Any], sequence: int) -> dict[str, Any]:
    """The way back from ``new`` to the image of ``old``."""
    if new["migrations"] and not new["previous_works_on_schema"]:
        raise ReleaseError("the previous version is not proven on the new schema: no way back")
    if new["data_steps"]:
        raise ReleaseError("the release changes data: no way back without a person")
    if old["revision"] not in new["follows"]:
        raise ReleaseError("the previous release is not one the new release follows")
    if new["key_class"] != old["key_class"]:
        raise ReleaseError("the two releases are for different servers")
    if sequence <= max(new["sequence"], old["sequence"]):
        raise ReleaseError("the way back needs a higher sequence number")
    return {
        **old,
        "sequence": sequence,
        "is_return": True,
        "follows": [new["revision"]],
        "migrations": [],
        "data_steps": [],
        "previous_works_on_schema": True,
        # The index was rebuilt for the new version, so the old one needs its own again.
        "search_rebuild": new["search_rebuild"],
        "host_version": new["host_version"],
    }


def _lines(path: Path | None) -> list[str]:
    if path is None:
        return []
    return [line.strip() for line in path.read_text(encoding="ascii").splitlines() if line.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write or check release.json.")
    sub = parser.add_subparsers(dest="action", required=True)
    b = sub.add_parser("build")
    b.add_argument("--manifest", type=Path, required=True)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--key-class", choices=KEY_CLASSES, required=True)
    b.add_argument("--sequence", type=int, required=True)
    b.add_argument("--said", type=Path, required=True)
    b.add_argument("--follows", action="append", required=True)
    b.add_argument("--notes", type=Path, required=True)
    b.add_argument("--notes-before", type=Path, required=True)
    b.add_argument("--previous", type=Path)
    b.add_argument("--migrations", type=Path, required=True)
    b.add_argument("--previous-works-on-schema", action="store_true")
    b.add_argument("--search-rebuild", action="store_true")
    b.add_argument("--host-version", type=int, required=True)
    r = sub.add_parser("return")
    r.add_argument("--of", type=Path, required=True)
    r.add_argument("--previous", type=Path, required=True)
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--sequence", type=int, required=True)
    c = sub.add_parser("check")
    c.add_argument("file", type=Path)
    s = sub.add_parser("said")
    s.add_argument("file", type=Path)
    o = parser.parse_args(argv)
    try:
        if o.action == "check":
            load(o.file)
            return 0
        if o.action == "said":
            version, steps = said(o.file.read_text(encoding="utf-8"))
            print(json.dumps({"version": version, "data_steps": steps}))
            return 0
        if o.action == "return":
            doc = make_return(load(o.of), load(o.previous), o.sequence)
        else:
            version, steps = said(o.said.read_text(encoding="utf-8"))
            manifest = manifest_fields(o.manifest.read_text(encoding="utf-8"))
            lines = new_lines(
                o.notes.read_text(encoding="utf-8"), o.notes_before.read_text(encoding="utf-8")
            )
            doc = build(
                manifest,
                search_rebuild=o.search_rebuild,
                changes=changes(
                    version,
                    manifest.get("revision", ""),
                    lines,
                    load(o.previous) if o.previous else None,
                ),
                key_class=o.key_class,
                sequence=o.sequence,
                version=version,
                follows=o.follows,
                migrations=_lines(o.migrations),
                previous_works_on_schema=o.previous_works_on_schema,
                data_steps=steps,
                host_version=o.host_version,
            )
        o.out.write_bytes(dump(doc))
    except ReleaseError as error:
        print(f"REFUSED {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
