"""A Teema deleted for good is not in an export, and an export made before is not handed out."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
from io import StringIO
from pathlib import Path

import pytest
from django.conf import settings
from django.core.files.storage import storages
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from app.audit.models import ChangeEvent
from app.data_export import exporter, requests, rows
from app.data_export.models import ExportRequest, ExportState
from app.documents.scan_models import FileScan, FileScanDecision, FileScanState
from app.matters.deletion import (
    TOMBSTONE_TITLE,
    permanently_delete_matter,
    plan_matter_deletion,
)
from app.matters.models import EntryRevision, Matter
from tests.admin_session import apply_admin_gate, full_admin, verified
from tests.data_export_world import NOW, make_world
from tests.factories import DepartmentHeadFactory, EntryFactory, MatterFactory

pytestmark = pytest.mark.django_db

WORDS = "Kustutatud asja sõnad"
FILE = "juristid-2026-12-23-ulevaade.zip"


def _delete(matter) -> None:
    permanently_delete_matter(
        matter=matter,
        actor=DepartmentHeadFactory(),
        confirmation=plan_matter_deletion(matter).digest,
    )


# -- the export itself ---------------------------------------------------------------------


@pytest.fixture
def exported(evidence_root, capture_evidence, specialist, tmp_path):
    """The invented Juristid, one more Teema with a history, and that one deleted."""
    world = make_world(capture_evidence, specialist)
    gone = MatterFactory(title=WORDS, aliases=[WORDS])
    entry = EntryFactory(matter=gone, body=WORDS)
    EntryRevision.objects.create(entry=entry, revision_number=1, body=WORDS)
    ChangeEvent.objects.create(
        matter=gone, event_type="MATTER_UPDATED", summary=WORDS, payload={"title": WORDS}
    )
    _delete(gone)
    # As a Teema deleted before its other names were emptied too.
    Matter.all_objects.filter(pk=gone.pk).update(aliases=[WORDS])
    export = exporter.Export(tmp_path, reserve_bytes=0, now=NOW)
    report = export.run()
    assert report.problems == []
    return world, gone, export


def test_a_deleted_teema_has_no_folder_and_no_line(exported):
    world, _gone, export = exported

    listed = {str(row["id"]) for row in export.teemad}
    assert listed == {str(world.first.pk), str(world.second.pk)}
    assert len(list(export.final.glob("teemad/*/*/teema.json"))) == 2
    for name in ("index.html", "teemad.csv"):
        assert TOMBSTONE_TITLE not in (export.final / name).read_text(encoding="utf-8")


def test_nothing_in_the_export_says_what_it_was(exported):
    _world, _gone, export = exported

    for path in export.final.rglob("*"):
        if path.is_file():
            assert WORDS.encode() not in path.read_bytes(), path


def test_its_row_stays_so_that_the_tables_can_be_loaded(exported):
    _world, gone, export = exported

    def lines(label: str) -> list[dict]:
        path: Path = export.final / "andmed" / f"{label}.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    (row,) = [row for row in lines("matters.Matter") if row["id"] == str(gone.pk)]
    assert row["title"] == TOMBSTONE_TITLE and row["deleted_at"]
    kept = [row for row in lines("audit.ChangeEvent") if row["matter_id"] == str(gone.pk)]
    assert kept and all((row["summary"], row["payload"]) == ("", {}) for row in kept)
    others = [row for row in lines("audit.ChangeEvent") if row["matter_id"] != str(gone.pk)]
    here = {str(event["id"]): event for event in rows.table_rows(ChangeEvent)}
    assert all(here[row["id"]]["summary"] == row["summary"] for row in others)


def test_the_export_says_so(exported):
    _world, _gone, export = exported

    for name in ("LOEMIND.txt", "VORMING.txt"):
        said = " ".join((export.final / name).read_text(encoding="utf-8").split())
        assert (
            "Jäädavalt kustutatud teemadest on tabelites alles ainult tühjad read, millele "
            "teised read viitavad. Nende «deleted_at» on täidetud."
        ) in said


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_it_loads_back_into_an_empty_juristid(exported):
    _world, gone, export = exported
    call_command("flush", interactive=False, verbosity=0)
    for alias in (settings.EVIDENCE_STORAGE_ALIAS, settings.LEGACY_SOURCE_STORAGE_ALIAS):
        location = Path(storages[alias].location)
        shutil.rmtree(location)
        location.mkdir()
    out = StringIO()

    call_command("load_export", source=str(export.final), stdout=out, stderr=out)

    assert "Everything is as in the export." in out.getvalue()
    assert Matter.all_objects.get(pk=gone.pk).deleted_at is not None


# -- an export made before -----------------------------------------------------------------


@pytest.fixture
def signed(client, settings, tmp_path):
    folder = tmp_path / "eksport"
    folder.mkdir()
    settings.DATA_EXPORT_ROOT = str(folder)
    apply_admin_gate(settings)
    client.admin, secret = full_admin()
    return verified(client, client.admin, secret)


@pytest.fixture
def made(signed, settings) -> ExportRequest:
    """An export that began an hour ago."""
    name = "juristid-eksport-2026-12-23-1200"
    folder = Path(settings.DATA_EXPORT_ROOT) / name
    folder.mkdir()
    (folder / FILE).write_bytes(b"sisu")
    began = timezone.now() - dt.timedelta(hours=1)
    return ExportRequest.objects.create(
        state=ExportState.READY,
        requested_by=signed.admin,
        reason="proov",
        requested_at=began,
        started_at=began,
        finished_at=began,
        expires_at=began + requests.KEPT,
        folder=name,
        complete=True,
        parts=[{"name": FILE, "size": 4}],
    )


def _aged(record, **ago) -> None:
    type(record)._base_manager.filter(pk=record.pk).update(
        created_at=timezone.now() - dt.timedelta(**ago)
    )


def _handed_out(signed, made) -> bool:
    link = reverse("haldus:export_download", kwargs={"pk": made.pk, "name": FILE})
    page = signed.get(reverse("haldus:export")).content.decode()
    status = signed.get(link).status_code
    assert (link in page) == (status == 200)
    assert ("Vananenud" in page) == (status == 404)
    assert "Kustuta" in page and "Koosta eksport" in page
    return status == 200


def test_a_teema_deleted_since_stops_the_download(signed, made):
    matter = MatterFactory()
    _aged(matter, days=2)
    assert _handed_out(signed, made)

    _delete(matter)

    assert not _handed_out(signed, made)


def test_a_teema_made_and_deleted_since_was_never_in_it(signed, made):
    _delete(MatterFactory())

    assert _handed_out(signed, made)


def test_a_teema_deleted_before_is_not_in_it_either(signed, made):
    matter = MatterFactory()
    _aged(matter, days=2)
    _delete(matter)
    Matter.all_objects.filter(pk=matter.pk).update(deleted_at=timezone.now() - dt.timedelta(days=1))

    assert _handed_out(signed, made)


@pytest.mark.parametrize(
    ("held_days", "found_days", "decision", "handed_out"),
    [
        (2, 0, FileScanDecision.NONE, False),
        (2, 0, FileScanDecision.ALLOWED, True),  # an administrator has opened it
        (2, 1, FileScanDecision.NONE, True),  # locked already when the export was made
        (0, 0, FileScanDecision.NONE, True),  # came to Juristid after it
    ],
    ids=["locked since", "opened", "locked before", "newer file"],
)
def test_a_file_locked_since_stops_the_download(
    signed, made, evidence_root, capture_evidence, held_days, found_days, decision, handed_out
):
    version = capture_evidence(MatterFactory(), b"faili sisu", "fail.pdf", "application/pdf")
    _aged(version, days=held_days)
    FileScan.objects.create(
        sha256=hashlib.sha256(b"faili sisu").hexdigest(),
        state=FileScanState.FOUND,
        decision=decision,
        scanned_at=timezone.now() - dt.timedelta(days=found_days),
    )

    assert _handed_out(signed, made) is handed_out
