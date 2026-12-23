"""`scripts/ci/image_is_public.py`: what a published image archive may hold."""

from __future__ import annotations

import io
import json
import tarfile

import pytest

from scripts.ci import image_is_public as check

REVISION = "a" * 40
SOURCE = b"print(1)\n"
BLOBS = {
    "manage.py": check.blob_id(SOURCE),
    "static/css/app.css": check.blob_id(b"a{}"),
    ".env.example": check.blob_id(b"A="),
}
GOOD = {
    "app/manage.py": SOURCE,
    "app/static/css/app.css": b"a{}",
    "app/.env.example": b"A=",
    "app/BUILD_STAMP": b"2026-12-23T20:00:00Z\n",
    "app/GIT_SHA": REVISION.encode(),
    "app/__pycache__/manage.cpython-313.pyc": b"\0",
    "app/staticfiles/css/app.0123456789ab.css": b"a{}",
    "app/staticfiles/css/app.0123456789ab.css.gz": b"z",
    "app/staticfiles/admin/x.js": b"x",
    "app/staticfiles/staticfiles.json": b"{}",
    "opt/venv/lib/django/static/admin/x.js": b"x",
    "home/juristid/.bashrc": b"",
    "usr/bin/tesseract": b"",
}


def _tar(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as archive:
        for name, content in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return out.getvalue()


def _judge(tmp_path, *layers: dict[str, bytes], env=("PATH=/x",), step="COPY /src /app"):
    history = [
        {"created_by": "base"},
        {"created_by": "ENV PYTHONUNBUFFERED=1", "empty_layer": True},
        *({"created_by": step} for _ in layers),
    ]
    files = {
        "config.json": json.dumps({"config": {"Env": list(env)}, "history": history}).encode(),
        "base.tar": _tar({"root/.bashrc": b"from Debian"}),
        **{f"{i}.tar": _tar(layer) for i, layer in enumerate(layers)},
    }
    names = ["base.tar", *(f"{i}.tar" for i in range(len(layers)))]
    files["manifest.json"] = json.dumps([{"Config": "config.json", "Layers": names}]).encode()
    archive = tmp_path / "image.tar"
    archive.write_bytes(_tar(files))
    return check.judge(archive, BLOBS, REVISION)


def test_what_the_build_makes_of_public_files_is_public(tmp_path) -> None:
    assert _judge(tmp_path, GOOD) == []


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("app/manage.py", b"changed\n"),
        ("app/notes.txt", b"mine"),
        ("app/deploy/juristid.env", b"POSTGRES_PASSWORD=x"),
        ("app/__pycache__/other.cpython-313.pyc", b"\0"),
        ("app/staticfiles/secret.txt", b"x"),
        ("app/BUILD_STAMP", b"on my laptop"),
        ("app/GIT_SHA", b"b" * 40),
        ("root/.netrc", b"x"),
        ("tmp/dump.sql", b"x"),
        ("home/juristid/notes", b"x"),
        ("opt/venv/id_ed25519", b"x"),
        ("etc/app.env", b"x"),
    ],
)
def test_anything_else_is_not(tmp_path, path, content) -> None:
    assert [p for p in _judge(tmp_path, {**GOOD, path: content}) if p.startswith(path)]


def test_a_file_that_a_later_layer_deletes_is_still_in_the_archive(tmp_path) -> None:
    found = _judge(tmp_path, {**GOOD, "app/key.txt": b"x"}, {"app/.wh.key.txt": b""})
    assert found == ["app/key.txt: not in the repository, or different there"]


def test_a_secret_in_the_settings_or_the_history(tmp_path) -> None:
    assert _judge(tmp_path, GOOD, env=("DJANGO_SECRET_KEY=x",)) == [
        "the image's settings or history give DJANGO_SECRET_KEY a value"
    ]
    assert _judge(tmp_path, GOOD, step="RUN API_TOKEN=x ./fetch")


def test_an_image_without_the_application_proves_nothing(tmp_path) -> None:
    assert _judge(tmp_path, {"usr/bin/x": b""}) == [
        "no app/manage.py in any layer: nothing was compared"
    ]
