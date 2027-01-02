"""The export: every Teema, every file, and proof of it (docs/adr/0268).

Everything here is invented (tests/data_export_world.py).
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
from io import StringIO
from pathlib import Path

import pytest
from django.core.files.storage import storages
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from app.accounts.models import User
from app.audit.models import SecurityAuditEvent
from app.data_export import catalogue, exporter
from app.data_export.checks import check_folder
from app.data_export.files import LOCKED, Folder, safe_name
from app.documents.scan_models import FileScan, FileScanDecision, FileScanState
from tests.data_export_world import NOW, PASSWORD, make_world


@pytest.fixture
def world(evidence_root, capture_evidence, specialist):
    return make_world(capture_evidence, specialist)


def _run(parent: Path) -> tuple[Path, exporter.Export]:
    export = exporter.Export(parent, reserve_bytes=0, now=NOW)
    export.run()
    return export.final, export


def _bundle(root: Path, matter) -> tuple[Path, dict]:
    (folder,) = root.glob(f"teemad/*/{matter.display_reference} *")
    return folder, json.loads((folder / "teema.json").read_text(encoding="utf-8"))


def _table(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle, delimiter=";"))


@pytest.mark.django_db
def test_the_whole_world_is_in_the_folder(world, tmp_path):
    root, _ = _run(tmp_path)

    outcome = json.loads((root / "kontroll.json").read_text(encoding="utf-8"))
    assert outcome["probleemid"] == []
    assert outcome["terviklik"] is True
    compared = {row["mis"]: (row["andmebaasis"], row["ekspordis"]) for row in outcome["vordlused"]}
    assert compared["Teemad"] == (2, 2)
    assert compared["Dokumentide failid"] == (5, 5)
    assert compared["Arhiivikirjade failid"] == (3, 3)
    assert compared["Postipoisi kirjad"] == (2, 2)
    assert compared["teemade kirjed: sissekanded"] == (2, 2)
    assert {row["viide"] for row in _table(root / "teemad.csv")} == {
        world.first.display_reference,
        world.second.display_reference,
    }


@pytest.mark.django_db
def test_a_teema_folder_holds_its_files_under_their_own_names(world, tmp_path):
    root, _ = _run(tmp_path)

    folder, bundle = _bundle(root, world.first)
    names = {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.glob("failid/**/*")
        if path.is_file()
    }
    assert names == {
        "failid/Seletuskiri #1.pdf": b"esimene",
        "failid/seletuskiri #1 (2).PDF": b"teine",
        "failid/eemaldatud/ekslik.pdf": b"eemaldatud sisu",
        "failid/kiri.html": b"arhiiv 1",
        "failid/onenote/jagatud.docx": b"jagatud leht",
    }
    # The removed copy is not written twice, and still says where its content is.
    (copy,) = [item for item in bundle["failid"] if item["nimi"] == "koopia.pdf"]
    assert (copy["tee"], copy["eemaldatud"]) == ("failid/Seletuskiri #1.pdf", True)


@pytest.mark.django_db
def test_the_json_names_what_its_ids_mean(world, tmp_path):
    root, _ = _run(tmp_path)

    _, bundle = _bundle(root, world.first)
    assert bundle["teema"]["title"] == world.first.title
    assert bundle["teema"]["owner_nimi"] == world.first.owner.display_name
    (recipient,) = bundle["kirjed"]["arvamuste_saajad"]
    assert recipient["organisation_nimi"] == "Näidisministeerium"
    assert bundle["kirjad"][0]["kiri"]["body"] == "Kiri teemale: kirja tekst"
    assert bundle["onenote"][0]["leht"]["derived_text"] == "Jagatud leht: lehe tekst"


@pytest.mark.django_db
def test_the_page_reads_and_runs_nothing(world, tmp_path):
    root, _ = _run(tmp_path)

    folder, _ = _bundle(root, world.first)
    page = (folder / "teema.html").read_text(encoding="utf-8")
    for shown in (
        "Lühike kokkuvõte õäöü",
        "Koja arvamus käibemaksust",
        "Saaja: Näidisministeerium",
        "<p>Kohtusime <strong>eile</strong></p>",
        "Kiri teemale: kirja tekst",
        "Jagatud leht: lehe tekst",
        "kadunud.docx (puudu:",
        'href="failid/Seletuskiri%20%231.pdf"',
    ):
        assert shown in page
    assert "<script" not in page
    assert "<b>muudatus</b>" not in page
    assert "Valel teemal tehtud märge" not in page
    assert "ekslik.pdf" not in page
    index = (root / "index.html").read_text(encoding="utf-8")
    assert "Teine teema" in index


@pytest.mark.django_db
def test_what_belongs_to_no_teema_has_its_own_place(world, tmp_path):
    root, _ = _run(tmp_path)

    (letter,) = root.glob("teemata/kirjad/2021/V-2 *")
    # Attached under the very name the export's own page has: neither replaces the other.
    assert (letter / "failid" / "kiri.html").read_bytes() == b"arhiiv 2"
    assert "Kiri teemata: kirja tekst" in (letter / "kiri.html").read_text(encoding="utf-8")
    assert len(list(root.glob("teemata/onenote/*/leht.html"))) == 1
    (rest,) = (root / "teemata" / "arhiivifailid").iterdir()
    assert rest.read_bytes() == b"arhiiv 3"
    (loose,) = (root / "teemata" / "failid-teemata").iterdir()
    assert (loose.name, loose.read_bytes()) == ("vana memo.txt", b"teemata fail")
    assert len(list((root / "andmed" / "onenote-xml").iterdir())) == 2


@pytest.mark.django_db
def test_a_file_juristid_never_had_is_listed_and_does_not_fail_the_export(world, tmp_path):
    root, _ = _run(tmp_path)

    missing = _table(root / "puudu.csv")
    assert {row["nimi"] for row in missing} == {"kadunud.docx"}
    assert {row["juristidi_oma"] for row in missing} == {"ei"}


@pytest.mark.django_db
def test_a_lost_or_changed_file_fails_the_export_and_is_named(world, tmp_path):
    lost, changed = world.first.documents.filter(removed_at=None).order_by("pk")
    evidence = Path(storages["evidence"].location)
    os.chmod(evidence / lost.current_version.storage_key, 0o600)
    (evidence / lost.current_version.storage_key).unlink()
    os.chmod(evidence / changed.current_version.storage_key, 0o600)
    (evidence / changed.current_version.storage_key).write_bytes(b"midagi muud")

    root, _ = _run(tmp_path)

    outcome = json.loads((root / "kontroll.json").read_text(encoding="utf-8"))
    assert outcome["terviklik"] is False
    assert "Dokumentide failid: andmebaasis 5, ekspordis 3" in outcome["probleemid"]
    own = [row for row in _table(root / "puudu.csv") if row["juristidi_oma"] == "jah"]
    assert {row["nimi"] for row in own} == {
        lost.current_version.original_filename,
        changed.current_version.original_filename,
    }
    assert "MIDAGI ON PUUDU" in (root / "LOEMIND.txt").read_text(encoding="utf-8")


@pytest.mark.django_db
def test_the_check_reads_the_disk_not_the_exporters_word(world, tmp_path):
    root, _ = _run(tmp_path)
    folder, _ = _bundle(root, world.first)
    (folder / "failid" / "Seletuskiri #1.pdf").write_bytes(b"rikutud")
    (root / "andmed" / "matters.Entry.jsonl").write_text("", encoding="utf-8")

    problems = "\n".join(check_folder(root).problems)

    assert "faili sisu on vale" in problems
    assert "tabel matters.Entry: andmebaasis 2, ekspordis 0" in problems


@pytest.mark.django_db
def test_no_password_no_private_note_and_no_sign_in_row_leaves(world, tmp_path):
    root, _ = _run(tmp_path)

    everything = "\n".join(
        path.read_text(encoding="utf-8")
        for path in root.rglob("*")
        if path.suffix in {".json", ".jsonl", ".csv", ".html", ".txt"}
        and "failid" not in path.parts
    )
    stored = User.objects.get(pk=world.administrator.pk).password
    assert stored
    assert stored not in everything
    assert PASSWORD not in everything
    assert "isiklik mõte" not in everything
    left_out = json.loads((root / "kontroll.json").read_text(encoding="utf-8"))[
        "teadlikult_valja_jaetud"
    ]
    assert left_out["matters.MatterPersonalNote"]["ridu"] == 1


def _command(parent: Path, by: str, **options) -> str:
    out = StringIO()
    call_command(
        "export_all_data",
        out=str(parent),
        by=by,
        reason="proov",
        reserve_gb=options.pop("reserve_gb", 0),
        stdout=out,
        stderr=out,
        **options,
    )
    return out.getvalue()


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_the_command_runs_in_its_own_snapshot_and_leaves_a_trace(world, tmp_path):
    """Outside a test's transaction, where the read-only snapshot is really asked for."""
    assert not connection.in_atomic_block

    printed = _command(tmp_path, world.administrator.upn.upper())

    assert "Complete." in printed
    (root,) = tmp_path.iterdir()
    assert not root.name.endswith(exporter.UNFINISHED)
    events = SecurityAuditEvent.objects.filter(event_type="EXPORT_GENERATED").order_by("pk")
    assert [event.detail["state"] for event in events] == ["started", "finished"]
    assert {event.actor_id for event in events} == {world.administrator.pk}
    assert events.last().detail["teemad"] == 2


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["specialist", "department_head", "reader"])
def test_only_an_account_administrator_may_export(who, request, tmp_path):
    person = request.getfixturevalue(who)

    with pytest.raises(CommandError, match="Nothing was exported"):
        _command(tmp_path, person.upn)

    assert list(tmp_path.iterdir()) == []
    assert SecurityAuditEvent.objects.get().event_type == "ACCESS_REFUSED"


@pytest.mark.django_db
def test_a_switched_off_administrator_may_not_export(world, tmp_path):
    User.objects.filter(pk=world.administrator.pk).update(is_active=False)

    with pytest.raises(CommandError, match="Nothing was exported"):
        _command(tmp_path, world.administrator.upn)


@pytest.mark.django_db
def test_too_little_space_stops_it_before_the_first_file(world, tmp_path):
    with pytest.raises(CommandError, match="Not enough free space"):
        _command(tmp_path, world.administrator.upn, reserve_gb=10_000_000)

    assert list(tmp_path.iterdir()) == []


@pytest.mark.django_db
@pytest.mark.parametrize("stage", ["_letters_without_teema", "_other_archive_files", "_listing"])
def test_a_disk_that_fills_up_later_stops_it_and_it_looks_unfinished(
    world, tmp_path, monkeypatch, stage
):
    export = exporter.Export(tmp_path, reserve_bytes=0, now=NOW)
    real = getattr(export, stage)

    def filled_up():
        export.reserve_bytes = 1 << 60
        real()

    monkeypatch.setattr(export, stage, filled_up)

    with pytest.raises(exporter.NotEnoughSpace):
        export.run()
    assert [path.name for path in tmp_path.iterdir()] == [export.root.name]


@pytest.mark.django_db
def test_the_space_asked_for_covers_what_is_written(world, tmp_path, monkeypatch):
    monkeypatch.setattr(exporter, "TABLES_ALLOWANCE", 0)
    needed = exporter.Export(tmp_path, reserve_bytes=0, now=NOW)._bytes_needed()

    root, _ = _run(tmp_path)

    copied = [
        path
        for path in root.rglob("*")
        if path.is_file()
        and ({"failid", "arhiivifailid", "onenote-xml"} & set(path.relative_to(root).parts[:-1]))
    ]
    assert copied
    assert needed >= sum(path.stat().st_size for path in copied)


@pytest.mark.django_db
def test_a_table_nobody_has_decided_about_stays_inside_and_is_reported(
    world, tmp_path, monkeypatch
):
    label = "taxonomy.Tag"
    monkeypatch.setattr(catalogue, "EXPORTED", catalogue.EXPORTED - {label})

    root, _ = _run(tmp_path)

    outcome = json.loads((root / "kontroll.json").read_text(encoding="utf-8"))
    assert outcome["terviklik"] is False
    assert any(label in problem for problem in outcome["probleemid"])
    assert not (root / "andmed" / f"{label}.jsonl").exists()


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Õigusloome.pdf", "Õigusloome.pdf"),
        ("../../etc/passwd", "_.._etc_passwd"),
        ('a<b>c:"d"|e?*.docx', "a_b_c__d__e__.docx"),
        ("CON.txt", "_CON.txt"),
        ("rida\nvahetus\t.pdf", "rida vahetus .pdf"),
        ("lõpus punkt. ", "lõpus punkt"),
        ("", "fail"),
        ("...", "fail"),
    ],
)
def test_a_name_is_one_every_file_system_takes(name, expected):
    assert safe_name(name) == expected


def test_a_long_name_keeps_its_extension():
    short = safe_name("ä" * 300 + ".docx")

    assert len(short) == 80
    assert short.endswith("….docx")


def test_a_folder_never_hands_out_one_path_twice(tmp_path):
    folder = Folder(tmp_path, "teema", kept={"failid/onenote"})

    given = [
        folder.reserve(name, within="failid") for name in ("A.pdf", "a.PDF", "OneNote", "A.pdf")
    ]

    assert given == [
        "teema/failid/A.pdf",
        "teema/failid/a (2).PDF",
        "teema/failid/OneNote (2)",
        "teema/failid/A (3).pdf",
    ]


# -- files the virus check holds (§11) -------------------------------------


def _held(content: bytes, **values) -> None:
    FileScan.objects.create(
        sha256=hashlib.sha256(content).hexdigest(),
        state=FileScanState.FOUND,
        detail="Made-Up",
        **values,
    )


@pytest.mark.django_db
def test_a_locked_file_stays_inside_is_listed_and_is_explained(world, tmp_path):
    _held(b"jagatud leht")
    _held(b"teine", decision=FileScanDecision.ALLOWED)

    root, _ = _run(tmp_path)

    assert json.loads((root / "kontroll.json").read_text(encoding="utf-8"))["terviklik"] is True
    held = [row for row in _table(root / "puudu.csv") if row["markus"] == LOCKED]
    # The document, and the same content on the OneNote page two Teemad share.
    assert [row["nimi"] for row in held] == ["jagatud.docx"] * 3
    copied = [path.read_bytes() for path in root.rglob("*") if path.is_file()]
    assert b"jagatud leht" not in copied and b"teine" in copied
    assert "Dokumentide failid, lukus viirusekontrolli järel: andmebaasis 1, ekspordis 0" in (
        root / "LOEMIND.txt"
    ).read_text(encoding="utf-8")


@pytest.mark.django_db
def test_the_check_does_not_take_the_exporters_word_for_a_lock(world, tmp_path, monkeypatch):
    digest = hashlib.sha256(b"teine").hexdigest()
    monkeypatch.setattr(exporter, "locked_contents", lambda: frozenset({digest}))

    export = exporter.Export(tmp_path, reserve_bytes=0, now=NOW)

    assert any("Dokumentide failid" in problem for problem in export.run().problems)
