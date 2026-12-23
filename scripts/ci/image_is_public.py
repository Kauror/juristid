"""Is everything of ours in an image already public? (docs/adr/0272)

    image_is_public.py IMAGE.tar[.gz] --revision SHA [--git-dir DIR]

A signed release puts the image archive where anybody can download it. This reads the archive
`docker save` wrote, every layer of it, because a file a later layer deletes is still in there:

* a file under /app is byte for byte the file at SHA, except the two stamps the build writes and
  what `collectstatic` made of static files that are in the repository or in a package;
* nothing of ours lies anywhere else: outside the system's and the packages' own folders there is
  no file at all;
* no name that a key, a password file, a dump or an environment file goes by, in any layer above
  the base image;
* the image's own settings and its history name no variable with a secret's name.

Two limits. Compiled files (.pyc) and what `collectstatic` wrote are matched by name, not by
content. Files in the system's and the packages' folders are looked at by name only.

Prints what it found and exits 1; 0 and one line when there is nothing. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tarfile
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import IO, Any

BUILD_STAMP = re.compile(rb"20\d\d-\d\d-\d\dT\d\d:\d\d:\d\dZ\n")
STATIC = "app/staticfiles/"
#: Folders that Debian, Python and the packages fill. Anything else is ours, or nobody's.
SYSTEM = ("bin/", "boot/", "etc/", "lib/", "lib64/", "opt/venv/", "sbin/", "usr/", "var/")
#: `useradd --create-home` copies these three from Debian's /etc/skel.
SKELETON = {f"home/juristid/{name}" for name in (".bash_logout", ".bashrc", ".profile")}
SECRET_NAME = re.compile(
    r"(^|/)(\.env(\..*)?|[^/]*\.env|id_(rsa|ed25519|ecdsa)[^/]*|[^/]*\.(p12|pfx|dump|sqlite3|kdbx)"
    r"|credentials[^/]*\.json|\.netrc|\.pgpass|\.git-credentials|\.npmrc|\.pypirc)$"
)
SECRET_VARIABLE = re.compile(
    r"\b(\w*(?:SECRET|PASSWORD|TOKEN|API_KEY|PRIVATE_KEY)\w*)=(?!\s|$)", re.IGNORECASE
)
PRIVATE_KEY = re.compile(rb"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")


def blob_id(content: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()


def public_blobs(git_dir: Path, revision: str) -> dict[str, str]:
    """Path to blob id, of every file at ``revision``."""
    listing = subprocess.run(  # noqa: S603
        ["git", "-C", str(git_dir), "ls-tree", "-r", "-z", revision],  # noqa: S607
        check=True,
        capture_output=True,
    ).stdout.decode()
    found = {}
    for entry in filter(None, listing.split("\0")):
        about, path = entry.split("\t", 1)
        found[path] = about.split()[2]
    return found


def plain_static_name(path: str) -> str:
    """`css/app.0123456789ab.css` was `css/app.css`, and so was its `.gz`."""
    path = re.sub(r"\.(gz|br)$", "", path)
    return re.sub(r"\.[0-9a-f]{12}(?=\.[^./]+$|$)", "", path)


def compiled_from(path: str) -> str:
    """`app/x/__pycache__/y.cpython-313.pyc` came from `x/y.py`; anything else from nothing."""
    made = re.fullmatch(r"app/(.*/|)__pycache__/([^/.]+)\.cpython-\d+\.pyc", path)
    return f"{made[1]}{made[2]}.py" if made else ""


def problems_in_layer(
    files: Iterator[tuple[str, bytes]], blobs: dict[str, str], revision: str, statics: set[str]
) -> list[str]:
    """``files`` are the regular files one layer above the base image writes."""
    found = []
    for path, content in files:
        name = path.rsplit("/", 1)[-1]
        if name.startswith(".wh."):
            continue  # a deletion
        if path == "app/BUILD_STAMP":
            if not BUILD_STAMP.fullmatch(content):
                found.append(f"{path}: not what the build writes")
        elif path == "app/GIT_SHA":
            if content not in (b"", revision.encode()):  # empty in a build nobody releases
                found.append(f"{path}: another revision")
        elif path.startswith(STATIC):
            plain = plain_static_name(path.removeprefix(STATIC))
            if plain != "staticfiles.json" and plain not in statics:
                found.append(f"{path}: made of no static file we know")
        elif path.startswith("app/") and compiled_from(path) in blobs:
            pass  # compiled while the image was built, from a file that is public
        elif path.startswith("app/"):
            if blobs.get(path.removeprefix("app/")) != blob_id(content):
                found.append(f"{path}: not in the repository, or different there")
        elif not path.startswith(SYSTEM) and path not in SKELETON:
            found.append(f"{path}: outside the system's folders")
        ours = path.startswith("app/") or not path.startswith(SYSTEM)
        if SECRET_NAME.search(path) and path.removeprefix("app/") not in blobs:
            found.append(f"{path}: the name of a secret or of data")
        if ours and path.removeprefix("app/") not in blobs and PRIVATE_KEY.search(content):
            found.append(f"{path}: holds a private key")
    return found


def problems_in_config(config: dict[str, Any]) -> list[str]:
    said = list(config.get("config", {}).get("Env") or [])
    said += [step.get("created_by", "") for step in config.get("history", [])]
    names = {name for line in said for name in SECRET_VARIABLE.findall(line)}
    return [f"the image's settings or history give {name} a value" for name in sorted(names)]


def layer_files(stream: IO[bytes]) -> Iterator[tuple[str, bytes]]:
    with tarfile.open(fileobj=stream, mode="r:*") as layer:
        for member in layer:
            if member.isfile():
                content = layer.extractfile(member)
                yield member.name.removeprefix("./"), content.read() if content else b""


def static_names(paths: Iterable[str]) -> set[str]:
    """What `collectstatic` may start from: `…/static/X` gives `X`."""
    return {path.split("/static/", 1)[1] for path in paths if "/static/" in path}


def judge(archive: Path, blobs: dict[str, str], revision: str) -> list[str]:
    with tarfile.open(archive) as image:

        def read(name: str) -> IO[bytes]:
            stream = image.extractfile(name)
            if stream is None:
                raise ValueError(f"{name} is not in the archive")
            return stream

        (manifest,) = json.load(read("manifest.json"))
        config = json.load(read(manifest["Config"]))
        ours = manifest["Layers"][base_count(config) :]
        found = problems_in_config(config)
        sources = [f"/{path}" for path in blobs]
        for name in ours:
            with tarfile.open(fileobj=read(name), mode="r:*") as layer:
                sources += [f"/{m.name}" for m in layer if m.name.startswith("opt/venv/")]
        statics = static_names(sources)
        seen_app = False

        def files(name: str) -> Iterator[tuple[str, bytes]]:
            nonlocal seen_app
            for path, content in layer_files(read(name)):
                seen_app = seen_app or path == "app/manage.py"
                yield path, content

        for name in ours:
            found += problems_in_layer(files(name), blobs, revision, statics)
        if not seen_app:
            found.append("no app/manage.py in any layer: nothing was compared")
    return found


def base_count(config: dict[str, Any]) -> int:
    """How many layers the base image has: those before our first `ENV PYTHONUNBUFFERED`."""
    count = 0
    for step in config["history"]:
        if "PYTHONUNBUFFERED" in step.get("created_by", ""):
            return count
        count += 0 if step.get("empty_layer") else 1
    raise ValueError("the history does not show where our Dockerfile begins")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Is everything of ours in this image public?")
    parser.add_argument("archive", type=Path)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--git-dir", type=Path, default=Path())
    o = parser.parse_args(argv)
    found = judge(o.archive, public_blobs(o.git_dir, o.revision), o.revision)
    for line in found[:200]:
        print(f"NOT PUBLIC {line}", file=sys.stderr)
    if not found:
        print(f"everything of ours in {o.archive.name} is in the repository at {o.revision[:12]}")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
