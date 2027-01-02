"""The export as Excel, as ZIP files, and back into an empty Juristid (docs/adr/0268 §8–9)."""

from __future__ import annotations

import json
import shutil
import tempfile
import zipfile
from io import StringIO
from pathlib import Path
from urllib.parse import unquote

import pytest
from django.apps import apps
from django.conf import settings
from django.core.files.storage import storages
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from openpyxl import load_workbook

from app.accounts.selectors import persona_candidates
from app.data_export import catalogue, exporter, load, parts, workbook
from app.data_export.files import PATH_LIMIT
from tests.data_export_world import NOW, make_world
from tests.factories import AdministratorFactory


@pytest.fixture
def world(evidence_root, capture_evidence, specialist):
    return make_world(capture_evidence, specialist)


def _export(parent: Path, **options) -> Path:
    export = exporter.Export(parent, reserve_bytes=0, now=NOW, **options)
    assert export.run().problems == []
    return export.final


def _unpack(folder: Path, into: Path) -> Path:
    for part in folder.glob("*.zip"):
        with zipfile.ZipFile(part) as archive:
            archive.extractall(into)
    return into / parts.TOP


# -- Excel -----------------------------------------------------------------


@pytest.mark.django_db
def test_every_link_in_the_workbook_opens_something(world, tmp_path):
    root = _export(tmp_path)

    book = load_workbook(root / workbook.WORKBOOK)

    assert book.sheetnames == list(workbook.SHEETS)
    counted = {}
    for sheet in book:
        links = [cell.hyperlink.target for row in sheet for cell in row if cell.hyperlink]
        counted[sheet.title] = (sheet.max_row - 1, len(links))
        for target in links:
            assert (root / unquote(target)).is_file(), target
    assert counted["Teemad"] == (2, 4)
    assert counted["Teemata kirjad"] == (1, 1)
    assert counted["Teemata OneNote"] == (1, 1)
    assert counted["Teemata failid"] == (2, 2)
    # Five documents, three archive files, a file with no Teema, the shared page's two files
    # twice, two XML originals; the file that never came has no link, once for each Teema.
    assert counted["Failid"] == (15, 13)
    assert counted["Puudu"] == (2, 0)


@pytest.mark.django_db
def test_the_workbook_shows_a_title_as_typed_and_runs_nothing(world, tmp_path):
    type(world.second).objects.filter(pk=world.second.pk).update(title='=HYPERLINK("http://x")')

    root = _export(tmp_path)

    sheet = load_workbook(root / workbook.WORKBOOK)["Teemad"]
    (cell,) = [row[1] for row in sheet if str(row[1].value).startswith("=")]
    assert cell.data_type == "s"
    assert cell.hyperlink.target.endswith("/teema.html")


# -- ZIP files -------------------------------------------------------------


@pytest.mark.django_db
def test_the_parts_together_are_the_folder(world, tmp_path):
    whole = tmp_path / "kaust"
    zipped = tmp_path / "zip"
    whole.mkdir()
    zipped.mkdir()
    root = _export(whole)
    folder = _export(zipped, zip_bytes=1)

    assert [path.name for path in zipped.iterdir()] == [folder.name]
    names = {path.name for path in folder.iterdir()}
    assert {"KUIDAS.txt", "kontrollsummad.txt"} <= names
    listed = parts.read_lines((folder / "kontrollsummad.txt").read_text(encoding="utf-8"))
    assert set(listed) == {name for name in names if name.endswith(".zip")}
    unpacked = _unpack(folder, tmp_path / "lahti")
    load.check_unpacked(unpacked)

    def relative(top: Path) -> set[str]:
        return {path.relative_to(top).as_posix() for path in top.rglob("*") if path.is_file()}

    assert relative(unpacked) == relative(root)


def _tree(root: Path, sizes: dict[str, int]) -> None:
    for path, size in sizes.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(b"x" * size)


def test_small_years_share_a_part_a_large_one_is_split_and_a_teema_never_is(tmp_path):
    _tree(
        tmp_path,
        {
            "index.html": 10,
            "teemad/2019/2019_1 a/teema.html": 20,
            "teemad/2020/2020_1 a/teema.html": 30,
            "teemad/2021/2021_1 a/teema.html": 40,
            "teemad/2021/2021_1 a/failid/a.pdf": 40,
            "teemad/2021/2021_2 b/teema.html": 60,
            "teemad/2022/2022_1 suur/teema.html": 500,
            "teemata/kirjad.html": 5,
        },
    )

    planned = {part.name: part.paths for part in parts.plan(tmp_path, 100)}

    assert list(planned) == [
        "ulevaade",
        "teemad-2019-2020",
        "teemad-2021-osa1",
        "teemad-2021-osa2",
        "teemad-2022",
        "teemata",
    ]
    assert len(planned["teemad-2021-osa1"]) == 2
    assert planned["teemad-2022"] == ["teemad/2022/2022_1 suur/teema.html"]


def test_a_part_that_does_not_hold_what_it_should_is_refused(tmp_path, monkeypatch):
    root, out = tmp_path / "a", tmp_path / "b"
    out.mkdir()
    _tree(root, {"index.html": 10})
    monkeypatch.setattr(parts, "checksums", lambda root: {"index.html": "0" * 64})

    with pytest.raises(parts.PartsWrong):
        parts.write_parts(root, out, stem="x", limit=100, how_to="")


@pytest.mark.django_db
def test_the_longest_path_still_unpacks_on_windows(world):
    long = "Väga pikk pealkiri ja nimi, mis ei lõpe kuidagi ära " * 6
    type(world.first).objects.filter(pk=world.first.pk).update(title=long)
    versions = apps.get_model("documents.DocumentVersion").objects
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("ALTER TABLE documents_documentversion DISABLE TRIGGER USER")
    versions.update(original_filename=long[:200] + ".pdf")
    apps.get_model("legacy_import.PostipoissLetter").objects.update(title=long[:250])
    apps.get_model("legacy_import.PostipoissLetterFile").objects.update(
        filename=long[:200] + ".pdf"
    )
    # Not `tmp_path`: on Windows its own length is what would fail.
    with tempfile.TemporaryDirectory() as short:
        folder = _export(Path(short), zip_bytes=10**9)
        paths = []
        for part in folder.glob("*.zip"):
            with zipfile.ZipFile(part) as archive:
                paths += archive.namelist()

    assert max(map(len, paths)) <= PATH_LIMIT
    assert max(map(len, paths)) > PATH_LIMIT - 40


# -- and back again --------------------------------------------------------


@pytest.fixture
def exported(world, tmp_path):
    """The parts, unpacked elsewhere; then the database and the stores are emptied."""
    folder = _export(tmp_path, zip_bytes=1)
    unpacked = _unpack(folder, tmp_path / "mujal")
    call_command("flush", interactive=False, verbosity=0)
    for alias in (settings.EVIDENCE_STORAGE_ALIAS, settings.LEGACY_SOURCE_STORAGE_ALIAS):
        location = Path(storages[alias].location)
        shutil.rmtree(location)
        location.mkdir()
    return unpacked


def _load(root: Path) -> str:
    out = StringIO()
    call_command("load_export", source=str(root), stdout=out, stderr=out)
    return out.getvalue()


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_everything_is_built_up_again_from_the_export_alone(world, exported, tmp_path):
    assert "Everything is as in the export." in _load(exported)

    Matter = apps.get_model("matters.Matter")
    first = Matter.objects.get(pk=world.first.pk)
    assert first.title == world.first.title
    names = {document.current_version.original_filename for document in first.documents.all()}
    assert {"Seletuskiri #1.pdf", "ekslik.pdf"} <= names
    # The strongest question: does the copy export to the same thing?
    again = tmp_path / "uuesti"
    again.mkdir()
    second = _export(again)
    for model in catalogue.exported_models():
        if model._meta.label == "accounts.User":  # switched off on purpose
            continue
        name = f"andmed/{model._meta.label}.jsonl"
        assert (second / name).read_bytes() == (exported / name).read_bytes(), name


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_the_guards_are_back_on_and_nobody_can_sign_in(world, exported):
    _load(exported)

    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pg_trigger WHERE tgenabled = 'D'")
        assert cursor.fetchone() == (0,)
    assert '"is_active":true' in (exported / "andmed/accounts.User.jsonl").read_text(
        encoding="utf-8"
    ).replace(" ", "")
    assert not persona_candidates().exists()
    for user in apps.get_model("accounts.User").objects.all():
        assert not user.has_usable_password()
        assert not user.is_active
        assert user.capability_overrides == {}


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_row_that_points_nowhere_stops_the_loading_and_leaves_nothing(world, exported):
    path = exported / "andmed" / "organisations.Organisation.jsonl"
    path.write_text("", encoding="utf-8")
    sums = parts.checksums(exported, skip=(parts.CHECKSUMS,))
    (exported / parts.CHECKSUMS).write_text(parts.as_lines(sums), encoding="utf-8")

    with pytest.raises(Exception, match="foreign key"):
        _load(exported)

    assert not apps.get_model("matters.Matter").objects.exists()


@pytest.mark.django_db
def test_it_never_loads_into_a_register_in_use(world, tmp_path):
    root = _export(tmp_path)

    with pytest.raises(CommandError, match="not empty"):
        _load(root)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "label",
    [
        "accounts.User",
        "matters.Matter",
        "documents.Document",
        "legacy_import.PostipoissLetter",
        "legacy_import.LegacySourcePage",
        "legacy_import.OpinionArchiveBinary",
    ],
)
def test_one_kind_of_row_is_enough_to_refuse(world, tmp_path, monkeypatch, label):
    """A loading that stopped half way may hold letters and no Teema. Nothing is deleted."""
    root = _export(tmp_path)
    assert label in load._MUST_BE_EMPTY
    monkeypatch.setattr(load, "_MUST_BE_EMPTY", (label,))
    count = apps.get_model(label)._base_manager.count()

    with pytest.raises(CommandError, match=f"not empty: {label}"):
        _load(root)

    assert apps.get_model(label)._base_manager.count() == count > 0


@pytest.mark.django_db
def test_a_packing_that_stops_names_every_folder_it_leaves(world, tmp_path, monkeypatch):
    by = AdministratorFactory(capability_overrides={"accounts.manage": "allow"}).upn

    def full(*args, **options):
        raise exporter.NotEnoughSpace("the disk is full")

    monkeypatch.setattr(parts, "_check_part", full)
    said = StringIO()

    with pytest.raises(CommandError, match="Not enough free space"):
        call_command(
            "export_all_data",
            out=str(tmp_path),
            by=by,
            reason="proov",
            reserve_gb=0,
            zip_mb=1,
            stdout=said,
            stderr=said,
        )

    left = sorted(path for path in tmp_path.iterdir() if path.is_dir())
    assert len([path for path in left if path.name.endswith(exporter.UNFINISHED)]) == 2
    for folder in left:
        if folder.name.endswith(exporter.UNFINISHED):
            assert f"delete it: {folder}" in said.getvalue()


@pytest.mark.django_db
def test_a_missing_part_and_a_changed_file_are_noticed(world, tmp_path):
    root = _export(tmp_path)
    (root / "teemad.csv").write_text("muudetud", encoding="utf-8")
    with pytest.raises(CommandError, match="have changed, the first is teemad"):
        _load(root)
    shutil.rmtree(root / "teemata")
    with pytest.raises(CommandError, match="files are missing"):
        _load(root)


@pytest.mark.django_db
def test_an_export_of_other_tables_is_refused(world, tmp_path):
    root = _export(tmp_path)
    told = root / "andmed" / "versioon.json"
    shape = json.loads(told.read_text(encoding="utf-8"))
    shape["migratsioonid"]["matters"] = ["0001_initial"]
    told.write_text(json.dumps(shape), encoding="utf-8")
    sums = parts.checksums(root, skip=(parts.CHECKSUMS,))
    (root / parts.CHECKSUMS).write_text(parts.as_lines(sums), encoding="utf-8")

    with pytest.raises(CommandError, match="tables have changed"):
        _load(root)
