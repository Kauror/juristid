"""Haldus → Eksport: asked for, made by the server, downloaded, deleted (docs/adr/0268 §10)."""

from __future__ import annotations

import datetime as dt
import io
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from app.accounts import admin_session
from app.audit.enums import SecurityEventType
from app.audit.models import SecurityAuditEvent
from app.core.errors import DomainError
from app.data_export import requests, slots
from app.data_export.exporter import Export, NotEnoughSpace
from app.data_export.models import ExportRequest, ExportState
from app.haldus.export_views import _blocks, content_of
from tests.admin_session import apply_admin_gate, choose, full_admin, pass_gate, verified
from tests.data_export_world import make_world
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

PAGE = "/haldus/eksport/"


@pytest.fixture
def folder(settings, tmp_path, monkeypatch):
    path = tmp_path / "eksport"
    path.mkdir()
    settings.DATA_EXPORT_ROOT = str(path)
    monkeypatch.setattr(slots, "FOLDER", tmp_path)
    return path


@pytest.fixture
def signed(client, settings, folder):
    apply_admin_gate(settings)
    client.admin, client.secret = full_admin()
    return verified(client, client.admin, client.secret)


def _poll() -> str:
    out = io.StringIO()
    call_command("data_export_requests", "poll", stdout=out)
    return out.getvalue().strip()


def _run() -> None:
    call_command("data_export_requests", "run-next", reserve_gb=0, stdout=io.StringIO())


def _finished(folder, actor, **values) -> ExportRequest:
    """A finished export without making one."""
    name = values.pop("folder", "juristid-eksport-2026-12-23-1200")
    (folder / name).mkdir()
    (folder / name / "juristid-2026-12-23-ulevaade.zip").write_bytes(b"sisu")
    now = timezone.now()
    return ExportRequest.objects.create(
        **{
            "state": ExportState.READY,
            "requested_by": actor,
            "reason": "proov",
            "requested_at": now,
            "started_at": now,
            "finished_at": now,
            "expires_at": now + requests.KEPT,
            "folder": name,
            "complete": True,
            "parts": [{"name": "juristid-2026-12-23-ulevaade.zip", "size": 4}],
            **values,
        }
    )


def _link(item: ExportRequest, name: str = "juristid-2026-12-23-ulevaade.zip") -> str:
    return reverse("haldus:export_download", kwargs={"pk": item.pk, "name": name})


def _events(kind: str) -> list[SecurityAuditEvent]:
    return list(SecurityAuditEvent.objects.filter(event_type=kind).order_by("pk"))


# -- the whole way -------------------------------------------------------------------------


def test_from_the_button_to_the_download(signed, folder, evidence_root, capture_evidence):
    make_world(capture_evidence, UserFactory())

    assert signed.post(PAGE, {"reason": "kolimise proov"}).status_code == 302
    waiting = signed.get(PAGE).content.decode()
    assert "Ootab käivitamist" in waiting and "Koosta eksport" not in waiting
    assert _poll() == "DUE"
    _run()
    assert _poll() == "NOTHING"

    item = ExportRequest.objects.get()
    assert (item.state, item.complete, item.teemad) == (ExportState.READY, True, 2)
    body = signed.get(PAGE).content.decode()
    assert "Kõik on olemas" in body and "Koosta eksport" in body
    for part in item.parts:
        response = signed.get(_link(item, part["name"]))
        content = b"".join(response.streaming_content)
        assert len(content) == part["size"]
        assert "attachment" in response["Content-Disposition"]
        assert "no-store" in response["Cache-Control"]
        if part["name"].endswith(".zip"):
            assert zipfile.ZipFile(io.BytesIO(content)).testzip() is None
    downloads = _events(SecurityEventType.DATA_EXPORT_DOWNLOADED)
    assert [row.detail["file"] for row in downloads] == [part["name"] for part in item.parts]
    assert {row.actor_id for row in downloads} == {signed.admin.pk}
    states = [row.detail["state"] for row in _events(SecurityEventType.EXPORT_GENERATED)]
    assert states == ["requested", "started", "finished"]


# -- who, and how fresh --------------------------------------------------------------------


def test_nobody_else_finds_the_page_or_a_file(client, settings, folder):
    apply_admin_gate(settings)
    admin, _ = full_admin()
    item = _finished(folder, admin)
    pass_gate(client)
    choose(client, UserFactory())

    assert client.get(PAGE).status_code == 404
    assert client.post(PAGE, {"reason": "x"}).status_code == 404
    assert client.get(_link(item)).status_code == 404
    assert client.post(reverse("haldus:export_delete", args=[item.pk])).status_code == 404
    assert ExportRequest.objects.get().state == ExportState.READY


def test_there_is_no_page_where_exports_are_not_set_up(signed, settings):
    settings.DATA_EXPORT_ROOT = ""
    assert signed.get(PAGE).status_code == 404
    assert requests.health() == (True, "off")


def test_an_old_proof_starts_nothing_and_hands_out_nothing(signed, folder, monkeypatch):
    item = _finished(folder, signed.admin)
    with monkeypatch.context() as stale:
        stale.setattr(admin_session, "needs_fresh_proof", lambda request: True)
        for response in (signed.post(PAGE, {"reason": "minu põhjus"}), signed.get(_link(item))):
            assert response.status_code == 302
            assert response["Location"].startswith(reverse("haldus:reauthenticate"))

    assert ExportRequest.objects.count() == 1
    assert not _events(SecurityEventType.DATA_EXPORT_DOWNLOADED)


def test_the_reason_typed_before_the_code_is_still_there_after_it(signed, monkeypatch):
    with monkeypatch.context() as stale:
        stale.setattr(admin_session, "needs_fresh_proof", lambda request: True)
        signed.post(PAGE, {"reason": "minu põhjus"})

    assert 'value="minu põhjus"' in signed.get(PAGE).content.decode()


# -- one at a time, with a reason ----------------------------------------------------------


def test_a_reason_is_needed_and_a_second_request_changes_nothing(signed):
    assert signed.post(PAGE, {"reason": "  "}).status_code == 400
    assert not ExportRequest.objects.exists()
    signed.post(PAGE, {"reason": "esimene"})
    assert signed.post(PAGE, {"reason": "teine"}).status_code == 302
    assert ExportRequest.objects.get().reason == "esimene"


def test_the_database_itself_refuses_two_open_requests(folder):
    admin, _ = full_admin()
    requests.ask(actor=admin, reason="esimene")
    with pytest.raises(IntegrityError), transaction.atomic():
        ExportRequest.objects.create(
            requested_by=admin, reason="teine", requested_at=timezone.now(), state="RUNNING"
        )


# -- what goes wrong -----------------------------------------------------------------------


def test_a_failed_export_says_so_and_the_next_can_be_asked_for(signed, folder, monkeypatch):
    signed.post(PAGE, {"reason": "proov"})

    def full(self):
        (folder / self.root.name).mkdir()
        raise NotEnoughSpace("0.1 GiB free")

    monkeypatch.setattr(Export, "run", full)
    with pytest.raises(CommandError, match="GiB free"):
        _run()

    assert ExportRequest.objects.get().state == ExportState.FAILED
    body = signed.get(PAGE).content.decode()
    assert "Ebaõnnestus" in body and "Koosta eksport" in body
    assert len(list(folder.iterdir())) == 1
    _poll()
    assert not list(folder.iterdir())


def test_the_account_is_asked_again_when_the_export_starts(folder):
    admin, _ = full_admin()
    requests.ask(actor=admin, reason="proov")
    type(admin).objects.filter(pk=admin.pk).update(is_active=False)

    with pytest.raises(CommandError):
        _run()

    assert ExportRequest.objects.get().state == ExportState.FAILED
    assert not list(folder.iterdir())
    assert _events(SecurityEventType.ACCESS_REFUSED)


def test_a_killed_export_is_closed_by_the_host_or_by_time(folder):
    admin, _ = full_admin()
    item = requests.ask(actor=admin, reason="proov")
    now = timezone.now()
    ExportRequest.objects.update(state=ExportState.RUNNING, started_at=now)
    half = folder / "juristid-eksport-2026-12-23-1200.pooleli"
    half.mkdir()

    _poll()
    item.refresh_from_db()
    assert item.state == ExportState.RUNNING and half.is_dir()

    requests.tidy(now + requests.LOST_AFTER + dt.timedelta(minutes=1))
    item.refresh_from_db()
    assert item.state == ExportState.FAILED and not half.exists()

    ExportRequest.objects.update(state=ExportState.RUNNING, started_at=now)
    call_command("data_export_requests", "interrupted")
    item.refresh_from_db()
    assert item.state == ExportState.FAILED


def test_an_export_that_lacks_something_can_be_downloaded_and_says_so(signed, folder):
    item = _finished(folder, signed.admin, complete=False)
    body = signed.get(PAGE).content.decode()
    assert "Midagi on puudu" in body and "Kõik on olemas" not in body
    assert _link(item) in body


# -- gone after seven days, or at once -----------------------------------------------------


def test_after_seven_days_the_files_are_deleted_and_the_row_stays(folder):
    admin, _ = full_admin()
    item = _finished(folder, admin)
    (folder / "keegi teine").mkdir()

    requests.tidy(item.expires_at - dt.timedelta(minutes=1))
    assert (folder / item.folder).is_dir()
    requests.tidy(item.expires_at)

    item.refresh_from_db()
    assert item.state == ExportState.DELETED
    assert [path.name for path in folder.iterdir()] == ["keegi teine"]
    (event,) = _events(SecurityEventType.DATA_EXPORT_DELETED)
    assert event.detail == {"by": "age"}


def test_past_its_days_nothing_is_handed_out_even_before_the_job_comes(signed, folder):
    item = _finished(folder, signed.admin, expires_at=timezone.now())
    assert signed.get(_link(item)).status_code == 404
    assert _link(item) not in signed.get(PAGE).content.decode()


def test_kustuta_deletes_now(signed, folder):
    item = _finished(folder, signed.admin)
    assert signed.post(reverse("haldus:export_delete", args=[item.pk])).status_code == 302

    assert not list(folder.iterdir())
    assert signed.get(_link(item)).status_code == 404
    (event,) = _events(SecurityEventType.DATA_EXPORT_DELETED)
    assert event.detail == {"by": "person"} and event.actor_id == signed.admin.pk


@pytest.mark.parametrize("name", ["muu.zip", "..", "..%2Fsaladus.txt", "saladus.txt"])
def test_only_a_listed_file_is_handed_out(signed, folder, name):
    item = _finished(folder, signed.admin)
    (folder / "saladus.txt").write_text("ei")
    (folder / item.folder / "saladus.txt").write_text("ei")
    response = signed.get(f"{PAGE}{item.pk}/{name}")
    assert response.status_code in (301, 404)
    assert not _events(SecurityEventType.DATA_EXPORT_DOWNLOADED)


def test_run_next_without_a_folder_leaves_the_request_waiting(folder, settings):
    admin, _ = full_admin()
    requests.ask(actor=admin, reason="proov")
    settings.DATA_EXPORT_ROOT = os.path.join(str(folder), "pole")
    with pytest.raises(DomainError, match="is not a folder"):
        requests.run_next(reserve_bytes=0, zip_bytes=1)
    assert ExportRequest.objects.get().state == ExportState.PENDING


# -- three at once -------------------------------------------------------------------------


@pytest.fixture
def connection_kept(monkeypatch):
    """Closing a response ends the request, and Django then drops the test's own connection."""
    monkeypatch.setattr(connection, "close_if_unusable_or_obsolete", lambda: None)


def test_a_download_does_not_keep_a_database_connection(monkeypatch, tmp_path):
    closed = []
    fake = SimpleNamespace(in_atomic_block=False, close=lambda: closed.append(True))
    monkeypatch.setattr("app.haldus.export_views.connection", fake)
    (tmp_path / "fail").write_bytes(b"sisu")
    with (tmp_path / "fail").open("rb") as handle:
        blocks = _blocks(handle)
        assert not closed
        assert next(blocks) == b"sisu"
    assert closed


@pytest.mark.usefixtures("connection_kept")
def test_a_fourth_download_waits_and_a_broken_one_frees_its_place(signed, folder, monkeypatch):
    item = _finished(folder, signed.admin)
    (folder / item.folder / item.parts[0]["name"]).write_bytes(b"x" * 100)
    monkeypatch.setattr("app.haldus.export_views.BLOCK", 10)
    running = [signed.get(_link(item)) for _ in range(slots.SLOTS)]
    broken = running[0]
    content = iter(broken.streaming_content)
    assert next(content) == b"x" * 10

    refused = signed.get(_link(item))
    assert refused.status_code == 302 and refused["Location"] == PAGE
    assert "Oota, kuni eelmine allalaadimine lõpeb." in signed.get(PAGE).content.decode()
    # What was not handed out is not in the log as handed out.
    assert len(_events(SecurityEventType.DATA_EXPORT_DOWNLOADED)) == slots.SLOTS

    broken.close()
    running.append(signed.get(_link(item)))
    assert running[-1].status_code == 200
    for response in running:
        response.close()


@pytest.mark.usefixtures("connection_kept")
def test_a_download_that_cannot_start_keeps_no_place(signed, folder, monkeypatch):
    item = _finished(folder, signed.admin)

    def refuse(*args, **kwargs):
        raise RuntimeError("no row, no file")

    with monkeypatch.context() as broken:
        broken.setattr(requests, "record_download", refuse)
        for _ in range(slots.SLOTS + 1):
            with pytest.raises(RuntimeError, match="no row"):
                signed.get(_link(item))
    response = signed.get(_link(item))
    assert response.status_code == 200
    response.close()


def test_the_places_are_shared_by_processes_and_a_dead_one_gives_its_own_back(folder):
    code = (
        "import sys, time; from pathlib import Path; from app.data_export import slots;"
        "slots.FOLDER = Path(sys.argv[1]);"
        "held = [slots.take() for _ in range(slots.SLOTS)];"
        "print(None in held, flush=True); time.sleep(60)"
    )
    worker = subprocess.Popen(  # noqa: S603 - this interpreter, a fixed text
        [sys.executable, "-c", code, str(slots.FOLDER)],
        stdout=subprocess.PIPE,
        text=True,
        cwd=Path(__file__).resolve().parents[1],
    )
    try:
        assert worker.stdout is not None
        assert worker.stdout.readline().strip() == "False"
        assert slots.take() is None
    finally:
        worker.kill()
        worker.communicate()
    place = slots.take()
    assert place is not None
    place.close()


# -- the operator, and the words -----------------------------------------------------------


def test_the_operator_hears_of_a_job_that_never_comes(folder):
    admin, _ = full_admin()
    requests.ask(actor=admin, reason="proov")
    now = timezone.now()
    assert requests.health(now)[0]
    assert not requests.health(now + dt.timedelta(hours=25))[0]
    ExportRequest.objects.all().delete()
    item = _finished(folder, admin)
    assert requests.health(item.expires_at)[0]
    assert not requests.health(item.expires_at + dt.timedelta(days=2))[0]


@pytest.mark.parametrize(
    ("name", "holds"),
    [
        ("juristid-2026-12-23-ulevaade.zip", "Juristid.xlsx, loendid ja andmetabelid"),
        ("juristid-2026-12-23-ulevaade-osa2.zip", "Juristid.xlsx, loendid ja andmetabelid, osa 2"),
        ("juristid-2026-12-23-teemad-2011-2019.zip", "Teemad 2011–2019"),
        ("juristid-2026-12-23-teemad-2026-osa3.zip", "Teemad 2026, osa 3"),
        ("juristid-2026-12-23-teemata.zip", "Kirjad ja failid ilma teemata"),
        ("kontrollsummad.txt", "Kontrollsummad"),
        ("KUIDAS.txt", "Lahtipakkimise juhis"),
    ],
)
def test_each_file_says_what_it_holds(name, holds):
    assert content_of(name) == holds
