"""`release.json`: written, signed and believed by the same rules (docs/adr/0272).

The builder (`scripts/ci/release_json.py`) runs on GitHub in Python; the check
(`scripts/deploy/juristid-verify-release.sh`) runs on the server in bash and jq. One set of
good and bad documents goes through both, so the two cannot come to disagree. Every key here
is made for the test and thrown away.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
VERIFY = ROOT / "scripts" / "deploy" / "juristid-verify-release.sh"
BUILDER = ROOT / "scripts" / "ci" / "release_json.py"
BASH = shutil.which("bash") or "bash"
KEYGEN = shutil.which("ssh-keygen")

_spec = importlib.util.spec_from_file_location("release_json", BUILDER)
assert _spec and _spec.loader
release_json = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_json)

NEW, OLD, OTHER = "a" * 40, "b" * 40, "c" * 40
ARCHIVE = b"not really an image"

#: On CI's Linux both tools are there and a missing one is a failure, not a skip.
needs_tools = pytest.mark.skipif(
    not (KEYGEN and shutil.which("jq")) and not os.environ.get("CI"),
    reason="needs ssh-keygen and jq",
)


def _doc(**change: Any) -> dict[str, Any]:
    image = "sha256:" + "d" * 64
    manifest = {
        "revision": NEW,
        "image_id": image,
        "scanned_image_id": image,
        "runtime_checked_image_id": image,
        "archive_image_id": image,
        "runtime_check": "PASS x",
        "image_scan": "PASS x",
        "image_scan_fixable_high_critical": "0",
        "image_tag": f"juristid-main-web:{NEW[:12]}",
        "archive": f"juristid-main-web-{NEW[:12]}.tar.gz",
        "archive_bytes": str(len(ARCHIVE)),
        "archive_sha256": hashlib.sha256(ARCHIVE).hexdigest(),
        "search_rebuild_required": "NO",
    }
    doc = release_json.build(
        manifest,
        changes=[
            {"version": "r200", "revision": NEW, "lines": ["Otsing leiab ka lühendi järgi."]},
            {"version": "r199", "revision": OLD, "lines": []},
        ],
        key_class="live",
        sequence=5,
        version="r200",
        follows=[OLD],
        migrations=["core.0005_instance_mark"],
        previous_works_on_schema=True,
        data_steps=[],
        host_version=1,
    )
    if "changes" not in change:
        # The first entry is always the document's own revision.
        own = change.get("revision", NEW)
        earlier = [entry for entry in doc["changes"][1:] if entry["revision"] != own]
        doc["changes"] = [{**doc["changes"][0], "revision": own}, *earlier]
    return {**doc, **change}


def _image(**change: Any) -> dict[str, Any]:
    return {**_doc()["image"], **change}


def _changes(*lines: Any, **change: Any) -> list[dict[str, Any]]:
    return [{"version": "r200", "revision": NEW, "lines": list(lines), **change}]


def publication(raw: bytes, **change: Any) -> bytes:
    """What the test server signs when a person publishes ``raw``."""
    paper = {
        "format": 1,
        "key_class": "live",
        "published_at": "2026-12-24T09:32:00Z",
        "release_sha256": hashlib.sha256(raw).hexdigest(),
        "sequence": 5,
        "urgent": False,
    }
    return _raw({**paper, **change})


def sign(key: Path, namespace: str, path: Path) -> None:
    path.with_name(path.name + ".sig").unlink(missing_ok=True)
    subprocess.run(  # noqa: S603
        [str(KEYGEN), "-q", "-Y", "sign", "-f", str(key), "-n", namespace, str(path)],
        check=True,
        capture_output=True,
    )


GOOD: dict[str, dict[str, Any]] = {
    "ordinary": _doc(),
    "no proven way back": _doc(previous_works_on_schema=False),
    "no migrations": _doc(migrations=[], previous_works_on_schema=False),
    "data steps": _doc(data_steps=[["data_step_x"], ["data_step_apply_list", "--file=x.json"]]),
    "words of all kinds": _doc(changes=_changes('«Õigusakt» → 🎄 & <b>"x"</b> \\', "a" * 2000)),
    "a return": _doc(is_return=True, migrations=[]),
}

BAD: dict[str, dict[str, Any]] = {
    "an extra key": _doc(note="hello"),
    "a missing key": {k: v for k, v in _doc().items() if k != "sequence"},
    "format 2": _doc(format=2),
    "no changes": _doc(changes=[]),
    "changes as text": _doc(changes="new"),
    "another version's changes first": _doc(changes=_changes(revision=OLD)),
    "a version's changes twice": _doc(changes=_changes() * 2),
    "too many versions": _doc(
        changes=_changes() + [_changes(revision=f"{n:040x}")[0] for n in range(20)]
    ),
    "changes with an extra key": _doc(changes=_changes(url="https://example.test")),
    "changes of no version": _doc(changes=_changes(version="new")),
    "an empty line": _doc(changes=_changes("")),
    "a line that is a number": _doc(changes=_changes(7)),
    "a line too long": _doc(changes=_changes("a" * 2001)),
    "a line of two lines": _doc(changes=_changes("a\nb")),
    "a line that turns around": _doc(changes=_changes("a\u202eb")),
    "a line with a delete": _doc(changes=_changes("a\x7fb")),
    "half a character": _doc(changes=_changes("a\ud800b")),
    "a sequence as text": _doc(sequence="6"),
    "sequence true": _doc(sequence=True),
    "sequence 0": _doc(sequence=0),
    "half a sequence": _doc(sequence=5.5),
    "an unknown class": _doc(key_class="prod"),
    "a version with a space": _doc(version="r200 x"),
    "a line end after the version": _doc(version="r200\n"),
    "a short revision": _doc(revision="a" * 12),
    "a revision that is not text": _doc(revision=7),
    "follows nothing": _doc(follows=[]),
    "follows itself": _doc(follows=[NEW]),
    "follows one twice": _doc(follows=[OLD, OLD]),
    "follows as text": _doc(follows=OLD),
    "a time to install at": _doc(not_before="2026-12-28T20:00:00Z"),
    "another image name": _doc(image=_image(tag="evil:latest")),
    "an archive elsewhere": _doc(image=_image(archive="../../etc/passwd")),
    "a short digest": _doc(image=_image(archive_sha256="ab")),
    "an extra image key": _doc(image={**_image(), "url": "https://example.test"}),
    "an image that is not one": _doc(image=[]),
    "a migration with a shell": _doc(migrations=["core.0005_x; rm -rf /"]),
    "a step with a shell": _doc(data_steps=[["data_step_x", "$(reboot)"]]),
    "a step that is empty": _doc(data_steps=[[]]),
    "a command that is not a data step": _doc(data_steps=[["flush", "--no-input"]]),
    "a step that is only the beginning of a name": _doc(data_steps=[["data_step_"]]),
    "a step that is a path": _doc(data_steps=[["../x"]]),
    "a flag as text": _doc(search_rebuild="false"),
    "host version 0": _doc(host_version=0),
    "a return that migrates": _doc(is_return=True),
    "a return with a data step": _doc(
        is_return=True, migrations=[], data_steps=[["data_step_apply_list"]]
    ),
}


def _raw(doc: Any) -> bytes:
    """As `dump` writes it, without `dump`'s own refusal."""
    return (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode()


@pytest.mark.parametrize("name", GOOD)
def test_the_builder_accepts(name):
    assert release_json.problems(GOOD[name]) == []


@pytest.mark.parametrize("name", BAD)
def test_the_builder_refuses(name):
    assert release_json.problems(BAD[name])
    with pytest.raises(release_json.ReleaseError):
        release_json.dump(BAD[name])


@pytest.mark.parametrize(
    "change",
    [
        {"scanned_image_id": "sha256:" + "e" * 64},
        {"image_scan": "FAIL"},
        {"image_scan_fixable_high_critical": "1"},
        {"search_rebuild_required": "perhaps"},
        {"search_rebuild_required": "true"},
    ],
)
def test_an_image_that_did_not_pass_is_not_released(change):
    image = _image()
    manifest = {
        "revision": NEW,
        **dict.fromkeys(
            ("image_id", "scanned_image_id", "runtime_checked_image_id", "archive_image_id"),
            image["id"],
        ),
        "runtime_check": "PASS",
        "image_scan": "PASS",
        "image_scan_fixable_high_critical": "0",
        "image_tag": image["tag"],
        "archive": image["archive"],
        "archive_bytes": "1",
        "archive_sha256": image["archive_sha256"],
        "search_rebuild_required": "NO",
    }
    release_json.build(manifest)
    with pytest.raises(release_json.ReleaseError):
        release_json.build({**manifest, **change})


# -- the way back ----------------------------------------------------------------------


def test_a_return_shows_the_version_it_goes_back_to():
    back = release_json.make_return(_doc(), _older(), 6)
    assert back["changes"][0]["version"] == "r199"


def _older() -> dict[str, Any]:
    image = _image(
        tag=f"juristid-main-web:{OLD[:12]}", archive=f"juristid-main-web-{OLD[:12]}.tar.gz"
    )
    return _doc(
        revision=OLD,
        follows=[OTHER],
        sequence=4,
        version="r199",
        image=image,
        changes=_changes("Vanem.", version="r199", revision=OLD),
    )


# -- what the administrator reads --------------------------------------------------------


def _notes(*days: tuple[str, list[str]]) -> str:
    return "".join(
        f"[[day]]\ndate = {date}\nchanges = {json.dumps(lines, ensure_ascii=False)}\n"
        for date, lines in days
    )


def test_the_new_lines_are_those_the_version_before_did_not_have():
    before = _notes(("2027-01-10", ["Üks."]), ("2027-01-02", ["Vana."]))
    now = _notes(
        ("2027-01-12", ["Kolm."]),
        ("2027-01-10", ["Üks.", "Kaks."]),
        ("2027-01-02", ["Vana, parandatud."]),
    )
    assert release_json.new_lines(now, before) == ["Kolm.", "Kaks."]
    assert release_json.new_lines(now, now) == []
    real = (ROOT / "docs" / "release-notes" / "uuendused.toml").read_text(encoding="utf-8")
    every = release_json.new_lines(real, "")
    assert every and all(release_json._line(line) for line in every)


def test_earlier_versions_stay_behind_the_new_one_and_never_make_it_too_large():
    found = release_json.changes("r200", NEW, ["Uus."], _older())
    assert [entry["version"] for entry in found] == ["r200", "r199"]
    # Built again: its own entry is not there twice.
    assert release_json.changes("r200", NEW, ["Uus."], _doc(changes=found)) == found
    long = [
        _changes(*["õ" * 500] * 5, revision=f"{n:040x}", version=f"r{n + 1}")[0] for n in range(19)
    ]
    found = release_json.changes("r200", NEW, ["Uus."], {"changes": long})
    assert 1 < len(found) < 19
    release_json.dump(_doc(changes=found))
    with pytest.raises(release_json.ReleaseError):
        release_json.dump(_doc(changes=_changes(*["õ" * 500] * 40)))


def test_the_way_back_names_the_old_image_and_changes_no_data():
    back = release_json.make_return(_doc(), _older(), 6)
    assert release_json.problems(back) == []
    assert (back["revision"], back["follows"], back["sequence"]) == (OLD, [NEW], 6)
    assert (back["is_return"], back["migrations"]) == (True, [])


@pytest.mark.parametrize(
    ("new", "sequence"),
    [
        (_doc(previous_works_on_schema=False), 6),
        (_doc(data_steps=[["data_step_apply_list"]]), 6),
        (_doc(follows=[OTHER]), 6),
        (_doc(key_class="test"), 6),
        (_doc(), 5),
    ],
)
def test_there_is_no_way_back_that_would_lose_or_confuse_something(new, sequence):
    with pytest.raises(release_json.ReleaseError):
        release_json.make_return(new, _older(), sequence)


# -- the server's check ----------------------------------------------------------------


@pytest.fixture(scope="module")
def keys(tmp_path_factory) -> dict[str, Path]:
    home = tmp_path_factory.mktemp("keys")
    made = {}
    for name in ("live", "spare", "test", "stranger", "publisher"):
        path = home / name
        subprocess.run(  # noqa: S603
            [str(KEYGEN), "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(path)], check=True
        )
        made[name] = path
    signers = home / "signers"
    signers.write_text(
        "".join(
            f'juristid-{role} namespaces="juristid-{role}" '
            + made[key].with_suffix(".pub").read_text(encoding="utf-8")
            for role, key in (
                ("release-live", "live"),
                ("release-live", "spare"),
                ("release-test", "test"),
                ("publish-live", "publisher"),
            )
        ),
        encoding="utf-8",
        newline="\n",
    )
    return {**made, "signers": signers}


def _verify(
    tmp_path: Path,
    keys: dict[str, Path],
    raw: bytes,
    *extra: str,
    key: str = "live",
    namespace: str = "juristid-release-live",
    after: bytes | None = None,
    paper: bytes | None = None,
    published_too: bool = True,
    publisher: tuple[str, str] = ("publisher", "juristid-publish-live"),
    **options: str,
) -> subprocess.CompletedProcess[str]:
    """Sign ``raw`` and check it; ``after`` replaces the file once it is signed."""
    release = tmp_path / "release.json"
    release.write_bytes(raw)
    signature = tmp_path / "release.json.sig"
    sign(keys[key], namespace, release)
    published = tmp_path / "publication.json"
    published.write_bytes(publication(raw) if paper is None else paper)
    sign(keys[publisher[0]], publisher[1], published)
    if after is not None:
        release.write_bytes(after)
    chosen = {
        "--key-class": "live",
        "--installed-sequence": "4",
        "--running-revision": OLD,
        "--host-version": "1",
        "--publication": published.as_posix(),
        "--publication-signature": f"{published.as_posix()}.sig",
        **{"--" + k.replace("_", "-"): v for k, v in options.items()},
    }
    if chosen["--key-class"] == "test" or not published_too:
        chosen.pop("--publication")
        chosen.pop("--publication-signature")
    return subprocess.run(  # noqa: S603
        [
            BASH,
            str(VERIFY),
            *("--release", release.as_posix()),
            *("--signature", signature.as_posix()),
            *("--signers", keys["signers"].as_posix()),
            *(part for pair in chosen.items() for part in pair),
            *extra,
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@needs_tools
@pytest.mark.parametrize("name", GOOD)
def test_the_server_accepts_what_the_builder_writes(tmp_path, keys, name):
    done = _verify(tmp_path, keys, release_json.dump(GOOD[name]))
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("release r200 sequence 5 ")


@needs_tools
@pytest.mark.parametrize("name", BAD)
def test_the_server_refuses_what_the_builder_refuses_even_when_it_is_signed(tmp_path, keys, name):
    done = _verify(tmp_path, keys, _raw(BAD[name]))
    assert done.returncode == 1, done.stdout + done.stderr
    assert "release refused" in done.stderr
    assert "signature" not in done.stderr


@needs_tools
def test_the_offline_spare_key_is_believed_too(tmp_path, keys):
    assert _verify(tmp_path, keys, _raw(_doc()), key="spare").returncode == 0


@needs_tools
@pytest.mark.parametrize(
    ("key", "namespace"),
    [
        ("stranger", "juristid-release-live"),
        ("test", "juristid-release-live"),
        ("live", "juristid-release-test"),
        ("live", "file"),
    ],
)
def test_only_a_live_key_signing_a_live_release_counts(tmp_path, keys, key, namespace):
    done = _verify(tmp_path, keys, _raw(_doc()), key=key, namespace=namespace)
    assert done.returncode == 1 and "no valid live signature" in done.stderr


@needs_tools
@pytest.mark.parametrize(
    "publisher",
    [
        ("live", "juristid-publish-live"),
        ("live", "juristid-release-live"),
        ("publisher", "juristid-release-live"),
        ("stranger", "juristid-publish-live"),
    ],
)
def test_a_live_server_wants_the_second_signature_by_the_other_key(tmp_path, keys, publisher):
    done = _verify(tmp_path, keys, _raw(_doc()), publisher=publisher)
    assert done.returncode == 1 and "no valid publication signature" in done.stderr
    # And the second key alone is not enough either.
    done = _verify(tmp_path, keys, _raw(_doc()), key="publisher")
    assert done.returncode == 1 and "no valid live signature" in done.stderr


@needs_tools
def test_a_release_that_nobody_published_is_refused(tmp_path, keys):
    for option in ("publication", "publication_signature"):
        gone = {option: (tmp_path / "nowhere").as_posix()}
        done = _verify(tmp_path, keys, _raw(_doc()), **gone)
        assert done.returncode == 1 and "missing file" in done.stderr


@needs_tools
def test_one_key_under_both_names_is_refused(tmp_path, keys):
    listed = keys["signers"].read_text(encoding="utf-8")
    public = keys["live"].with_suffix(".pub").read_text(encoding="utf-8")
    signers = tmp_path / "signers"
    signers.write_text(listed + f"juristid-publish-live {public}", encoding="utf-8", newline="\n")
    done = _verify(tmp_path, {**keys, "signers": signers}, _raw(_doc()))
    assert done.returncode == 1 and "one key is listed for both" in done.stderr


@needs_tools
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"release_sha256": "0" * 64}, "is for another release"),
        ({"sequence": 6}, "is for another release"),
        ({"key_class": "test"}, "has another shape"),
        ({"format": 2}, "has another shape"),
        ({"urgent": "no"}, "has another shape"),
        ({"published_at": "2026-02-31T09:32:00Z"}, "has another shape"),
        ({"published_at": "today"}, "has another shape"),
        ({"note": "x"}, "has another shape"),
    ],
)
def test_the_publication_is_for_exactly_this_release(tmp_path, keys, change, reason):
    raw = _raw(_doc())
    done = _verify(tmp_path, keys, raw, paper=publication(raw, **change))
    assert done.returncode == 1 and reason in done.stderr


@needs_tools
@pytest.mark.parametrize("form", [lambda raw: raw + b"{}\n", lambda raw: b"not json"])
def test_a_publication_in_another_form_is_refused(tmp_path, keys, form):
    raw = _raw(_doc())
    done = _verify(tmp_path, keys, raw, paper=form(publication(raw)))
    assert done.returncode == 1 and "publication.json" in done.stderr


@needs_tools
def test_a_test_release_is_for_the_test_server_only(tmp_path, keys):
    raw = _raw(_doc(key_class="test"))
    signed = {"key": "test", "namespace": "juristid-release-test"}
    assert _verify(tmp_path, keys, raw, **signed, key_class="test").returncode == 0
    assert _verify(tmp_path, keys, raw, **signed).returncode == 1
    # Signed by the live key and still saying `test`: the document's own word counts as well.
    done = _verify(tmp_path, keys, raw)
    assert done.returncode == 1 and "it is for a test server" in done.stderr


@needs_tools
def test_a_server_that_wants_one_signature_takes_one_and_not_a_second(tmp_path, keys):
    one = ("--signatures", "1")
    assert _verify(tmp_path, keys, _raw(_doc()), *one, published_too=False).returncode == 0
    assert _verify(tmp_path, keys, _raw(_doc()), published_too=False).returncode != 0
    # A paper that would not be read is not passed over in silence.
    assert _verify(tmp_path, keys, _raw(_doc()), *one).returncode == 64
    # And it is for live servers: a test server's release is never taken on one signature.
    raw = _raw(_doc(key_class="test"))
    signed = {"key": "test", "namespace": "juristid-release-test", "key_class": "test"}
    assert _verify(tmp_path, keys, raw, *one, **signed).returncode != 0


@needs_tools
def test_a_changed_byte_breaks_it(tmp_path, keys):
    raw = _raw(_doc())
    done = _verify(tmp_path, keys, raw, after=raw.replace(b'"r200"', b'"r201"'))
    assert done.returncode == 1 and "no valid live signature" in done.stderr


@needs_tools
@pytest.mark.parametrize(
    "raw",
    [
        _raw(_doc()).replace(b'  "sequence": 5,', b'  "sequence": 5,\n  "sequence": 5,'),
        _raw(_doc()) + b"{}\n",
        json.dumps(_doc()).encode(),
        b"",
        b"not json",
    ],
)
def test_a_document_in_another_form_is_refused(tmp_path, keys, raw):
    done = _verify(tmp_path, keys, raw)
    assert done.returncode == 1 and "signature" not in done.stderr


@needs_tools
@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({"installed_sequence": "5"}, "not above the installed"),
        ({"installed_sequence": "9"}, "not above the installed"),
        ({"running_revision": OTHER}, "does not follow the running version"),
    ],
)
def test_it_must_be_the_next_step_from_what_runs(tmp_path, keys, options, reason):
    done = _verify(tmp_path, keys, _raw(_doc()), **options)
    assert done.returncode == 1 and reason in done.stderr


@needs_tools
def test_older_host_files_wait_for_it_and_are_not_a_fault(tmp_path, keys):
    done = _verify(tmp_path, keys, _raw(_doc(host_version=2)))
    assert done.returncode == 3 and "it needs host files version 2" in done.stderr


@needs_tools
def test_the_archive_and_the_loaded_image_are_the_signed_ones(tmp_path, keys):
    archive = tmp_path / "image.tar.gz"
    raw = _raw(_doc())
    archive.write_bytes(ARCHIVE)
    good = ("--archive", archive.as_posix())
    assert _verify(tmp_path, keys, raw, *good).returncode == 0
    loaded = ("--loaded-image-id", _image()["id"])
    assert _verify(tmp_path, keys, raw, *good, *loaded).returncode == 0
    wrong = ("--loaded-image-id", "sha256:" + "e" * 64)
    assert "the loaded image is" in _verify(tmp_path, keys, raw, *wrong).stderr
    archive.write_bytes(ARCHIVE[:-1] + b"!")
    assert "the archive hashes to" in _verify(tmp_path, keys, raw, *good).stderr
    archive.write_bytes(ARCHIVE + b"!")
    assert "another size" in _verify(tmp_path, keys, raw, *good).stderr


def test_the_command_line_builds_a_release_and_its_way_back(tmp_path):
    lines = {
        "revision": NEW,
        **dict.fromkeys(
            ("image_id", "scanned_image_id", "runtime_checked_image_id", "archive_image_id"),
            _image()["id"],
        ),
        "runtime_check": "PASS scripts/ci/assert_image_runtime.py, from inside the image",
        "image_scan": "PASS no fixable HIGH or CRITICAL",
        "image_scan_fixable_high_critical": "0",
        "image_tag": _image()["tag"],
        "archive": _image()["archive"],
        "archive_bytes": str(len(ARCHIVE)),
        "archive_sha256": _image()["archive_sha256"],
        "search_rebuild_required": "NO",
    }
    manifest = tmp_path / "manifest.txt"
    manifest.write_text("".join(f"{k}: {v}\n" for k, v in lines.items()), encoding="utf-8")
    migrations = tmp_path / "migrations.txt"
    migrations.write_text("core.0005_instance_mark\n", encoding="ascii")
    old, new, back = (tmp_path / f"{n}.json" for n in ("old", "new", "back"))
    old.write_bytes(release_json.dump(_older()))
    notes, before = tmp_path / "notes.toml", tmp_path / "before.toml"
    before.write_text(_notes(("2027-01-02", ["Vana."])), encoding="utf-8")
    notes.write_text(
        _notes(("2027-01-03", ["Otsing leiab ka lühendi järgi."]), ("2027-01-02", ["Vana."])),
        encoding="utf-8",
    )
    told = ["--notes", str(notes), "--notes-before", str(before), "--previous", str(old)]
    common = ["--manifest", str(manifest), "--migrations", str(migrations), "--key-class", "live"]
    said = tmp_path / "release.toml"
    said.write_text('version = "r200"\n', encoding="utf-8")
    decided = ["--sequence", "5", "--said", str(said), "--host-version", "1"]
    build = ["build", *common, *decided, *told, "--follows", OLD, "--out", str(new)]
    assert release_json.main([*build, "--sequence", "0"]) == 1
    assert not new.exists()
    assert release_json.main([*build, "--previous-works-on-schema"]) == 0
    assert release_json.load(new) == _doc(
        changes=[GOOD["ordinary"]["changes"][0], *_older()["changes"]]
    )
    way_back = ["return", "--of", str(new), "--previous", str(old), "--out", str(back)]
    assert release_json.main([*way_back, "--sequence", "6"]) == 0
    assert release_json.main(["check", str(back)]) == 0
