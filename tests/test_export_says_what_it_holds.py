"""What an export says about the files it holds, and what is left when one ends badly."""

from __future__ import annotations

import datetime as dt
import json
import shutil

import pytest
from django.utils import timezone

from app.audit.enums import SecurityEventType
from app.audit.models import SecurityAuditEvent
from app.data_export import requests
from app.data_export.files import copy_proved
from app.data_export.models import ExportRequest, ExportState
from app.documents.links import DocumentLink
from tests.admin_session import full_admin
from tests.test_data_export import _bundle, _held, _run, world  # noqa: F401
from tests.test_data_export_parts import _export as _export_parts
from tests.test_data_export_parts import _load
from tests.test_haldus_export import _finished, folder  # noqa: F401
from tests.test_haldus_export import _run as _run_next


def _emptied(root):
    from pathlib import Path

    from django.conf import settings
    from django.core.files.storage import storages
    from django.core.management import call_command

    call_command("flush", interactive=False, verbosity=0)
    for alias in (settings.EVIDENCE_STORAGE_ALIAS, settings.LEGACY_SOURCE_STORAGE_ALIAS):
        location = Path(storages[alias].location)
        shutil.rmtree(location)
        location.mkdir()
    return root


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_loading_names_the_files_it_did_not_bring(world, tmp_path):  # noqa: F811
    _held(b"jagatud leht")

    said = _load(_emptied(_export_parts(tmp_path)))

    # The document and the page's file that the lock kept back, and the one never found.
    assert "3 file(s) the export lists are not in this Juristid:" in said
    assert "jagatud.docx: lukus viirusekontrolli järel" in said
    assert "kadunud.docx: faili ei leitud hoidlast" in said


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_loading_names_a_page_file_that_stays_in_the_folder(world, tmp_path):  # noqa: F811
    from app.legacy_import.source_pages import LegacySourceResource
    from tests.data_export_world import _on_page

    page = LegacySourceResource.objects.first().source_page
    _on_page(page, "ootel.docx", b"ootel sisu")
    root = _export_parts(tmp_path)
    # As when the sealed capture had it: the folder holds the file.
    listing = root / "failid.csv"
    lines = listing.read_text(encoding="utf-8-sig").splitlines(keepends=True)
    lines = [
        line.replace("faili ei leitud hoidlast", "").replace("kadunud", "ootel")
        if "ootel.docx" in line
        else line
        for line in lines
    ]
    listing.write_text("".join(lines), encoding="utf-8-sig", newline="")
    from app.data_export import parts

    sums = parts.checksums(root, skip=(parts.CHECKSUMS,))
    (root / parts.CHECKSUMS).write_text(parts.as_lines(sums), encoding="utf-8")

    said = _load(_emptied(root))

    assert "ootel.docx: only in the export" in said


@pytest.mark.django_db
def test_a_removed_file_is_not_linked_from_the_record_it_belonged_to(world, tmp_path):  # noqa: F811
    gone = world.first.documents.get(versions__original_filename="ekslik.pdf")
    kept = world.first.documents.filter(removed_at=None).first()
    entry = world.first.entries.get(removed_at=None)
    for document in (gone, kept):
        DocumentLink.objects.create(document=document, entry=entry)

    root, _ = _run(tmp_path)

    place, bundle = _bundle(root, world.first)
    page = (place / "teema.html").read_text(encoding="utf-8")
    assert "ekslik.pdf" not in page
    assert page.count(">" + kept.current_version.original_filename + "<") == 2
    assert "ekslik.pdf" in json.dumps(bundle, ensure_ascii=False)


class _Broken:
    def __init__(self) -> None:
        self.left = [b"algus"]

    def read(self, _size):
        if self.left:
            return self.left.pop()
        raise OSError("Input/output error")


def test_a_file_that_stops_reading_is_listed_and_the_export_goes_on(tmp_path):
    problem = copy_proved(_Broken(), tmp_path / "fail.pdf", sha256="", size=None)
    assert problem == "faili sisu ei vasta andmebaasis kirjas olevale"


@pytest.mark.django_db
def test_the_page_counts_the_files_that_are_there(world, folder, evidence_root):  # noqa: F811
    admin, _ = full_admin()
    item = requests.ask(actor=admin, reason="proov")
    _run_next()
    item.refresh_from_db()
    (event,) = SecurityAuditEvent.objects.filter(
        event_type=SecurityEventType.EXPORT_GENERATED, detail__state="finished"
    )
    assert event.detail["missing"] == 2
    assert item.files == event.detail["files"] - 2


@pytest.mark.django_db
def test_an_export_that_was_cut_off_has_an_ending_in_the_log(folder):  # noqa: F811
    admin, _ = full_admin()
    requests.ask(actor=admin, reason="proov")

    def stopped():
        return SecurityAuditEvent.objects.filter(
            event_type=SecurityEventType.EXPORT_GENERATED,
            detail__state="stopped",
            actor=admin,
            succeeded=False,
        ).count()

    now = timezone.now()
    ExportRequest.objects.update(state=ExportState.RUNNING, started_at=now)
    requests.interrupted()
    assert stopped() == 1
    requests.interrupted()
    assert stopped() == 1

    ExportRequest.objects.update(state=ExportState.RUNNING, started_at=now)
    requests.tidy(now + requests.LOST_AFTER + dt.timedelta(minutes=1))
    assert stopped() == 2


@pytest.mark.django_db
def test_an_export_that_never_began_has_an_ending_in_the_log(folder, monkeypatch):  # noqa: F811
    admin, _ = full_admin()
    item = requests.ask(actor=admin, reason="proov")

    def broken(*args, **kwargs):
        raise OSError("hoidla puudub")

    monkeypatch.setattr(requests, "Export", broken)
    with pytest.raises(OSError, match="hoidla puudub"):
        requests.run_next(reserve_bytes=0, zip_bytes=0)
    item.refresh_from_db()
    assert item.state == ExportState.FAILED
    requests.interrupted()
    events = SecurityAuditEvent.objects.filter(event_type=SecurityEventType.EXPORT_GENERATED)
    ended = events.exclude(detail__state="requested")
    assert [(e.detail["state"], e.succeeded, e.actor) for e in ended] == [("stopped", False, admin)]


@pytest.mark.django_db
def test_files_that_could_not_be_deleted_are_reported(folder, monkeypatch):  # noqa: F811
    admin, _ = full_admin()
    item = _finished(folder, admin)

    def refused(path):
        raise PermissionError(path)

    monkeypatch.setattr(requests.shutil, "rmtree", refused)
    requests.delete(item, actor=admin)
    now = timezone.now()
    assert requests.health(now)[0]  # the next `tidy` tries again within minutes
    assert not requests.health(now + dt.timedelta(hours=2))[0]

    monkeypatch.undo()
    shutil.rmtree(folder / item.folder)
    assert requests.health(now + dt.timedelta(hours=2))[0]
