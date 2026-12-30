"""The background virus check (docs/adr/0270).

The scanner side runs against a socket server that speaks clamd's own protocol, because the
framing is the thing under test.
"""

from __future__ import annotations

import datetime as dt
import socket
import threading

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from app.audit.models import SecurityAuditEvent
from app.core import production_status
from app.core.errors import DomainError
from app.documents import file_scan, scanner_backends
from app.documents.models import DocumentVersion, FileScan, FileScannerControl
from app.documents.panel import list_path
from app.documents.scan_models import FileScanDecision, FileScanState
from app.haldus import overview
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified

pytestmark = pytest.mark.django_db

#: What the stand-in scanner calls a virus. Not EICAR: the test storage is a real folder, and the
#: scanner on a developer's machine would take such a file away.
BAD = b"made-up finding"
#: Signatures of today: a fixed day would turn them stale four days later.
VERSION = f"ClamAV 1.5.5/28220/{dt.datetime.now(dt.UTC).ctime()}"
HALDUS = reverse("haldus:file_scan")


class FakeClamd:
    """Reassembles the stream as clamd does; `answer` decides from the bytes that arrived."""

    def __init__(self) -> None:
        self.received: list[bytes] = []
        self.version = VERSION
        self.answer = lambda body: (
            "stream: Eicar-Test-Signature FOUND" if BAD in body else "stream: OK"
        )
        self._server = socket.create_server(("127.0.0.1", 0))
        self.port = self._server.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                sock, _ = self._server.accept()
            except OSError:
                return
            with sock, sock.makefile("rb") as stream:
                command = b""
                while not command.endswith(b"\x00"):
                    command += stream.read(1)
                if command == b"zVERSION\x00":
                    sock.sendall(self.version.encode() + b"\x00")
                    continue
                body = b""
                while size := int.from_bytes(stream.read(4), "big"):
                    body += stream.read(size)
                self.received.append(body)
                reply = self.answer(body)
                if reply:
                    sock.sendall(reply.encode() + b"\x00")

    def close(self) -> None:
        self._server.close()


@pytest.fixture
def clamd(settings):
    server = FakeClamd()
    settings.MALWARE_SCANNER_BACKEND = "clamav"
    settings.MALWARE_SCANNER_HOST = "127.0.0.1"
    settings.MALWARE_SCANNER_PORT = server.port
    settings.MALWARE_SCANNER_TIMEOUT_SECONDS = 5
    yield server
    server.close()


@pytest.fixture
def switched_on(clamd, specialist):
    file_scan.switch(on=True, actor=specialist)
    return clamd


@pytest.fixture
def add(capture_evidence, normal_matter):
    def _add(content: bytes = b"tavaline sisu", name: str = "kiri.pdf") -> DocumentVersion:
        return capture_evidence(normal_matter, content, name, "application/pdf")

    return _add


def _scan(version: DocumentVersion) -> FileScan:
    return FileScan.objects.get(sha256=version.sha256)


# -- which files wait ----------------------------------------------------------------------


def test_nothing_is_examined_until_it_is_switched_on(clamd, add) -> None:
    add()
    assert file_scan.run_turn() == file_scan.Turn()
    assert not FileScan.objects.exists() and not clamd.received


def test_files_stored_before_the_switch_are_never_examined(clamd, add, specialist) -> None:
    old = add(b"vana")
    file_scan.switch(on=True, actor=specialist)
    new = add(b"uus")

    assert file_scan.run_turn().examined == 1
    assert clamd.received == [b"uus"]
    assert _scan(new).state == FileScanState.CLEAN
    assert not FileScan.objects.filter(sha256=old.sha256).exists()
    assert file_scan.run_turn().examined == 0


def test_files_stored_while_it_was_off_are_caught_up(switched_on, add, specialist) -> None:
    file_scan.switch(on=False, actor=specialist)
    version = add()
    assert file_scan.run_turn().examined == 0

    file_scan.switch(on=True, actor=specialist)
    assert file_scan.run_turn().examined == 1
    assert _scan(version).state == FileScanState.CLEAN


def test_the_same_content_twice_is_examined_once(switched_on, add) -> None:
    add(b"sama", "a.pdf")
    add(b"sama", "b.pdf")
    assert file_scan.run_turn().examined == 1
    assert len(switched_on.received) == 1


def test_a_save_does_not_wait_for_the_scanner(switched_on, add, monkeypatch) -> None:
    """The save path does not reach the scanner at all, so it cannot be slow or fail with it."""

    def refuse(*_args, **_kwargs):
        raise AssertionError("a save asked the scanner")

    monkeypatch.setattr(scanner_backends, "backend", refuse)
    add()
    assert not FileScan.objects.exists()


# -- what an answer means ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "state"),
    [
        ("stream: OK", "CLEAN"),
        ("stream: Win.Test.EICAR_HDB-1 FOUND", "FOUND"),
        # Stopped before the end, or not opened: never «clean», and not a virus either.
        ("stream: Heuristics.Limits.Exceeded.MaxScanTime FOUND", "UNCHECKED"),
        ("stream: Heuristics.Encrypted.PDF FOUND", "UNCHECKED"),
        ("INSTREAM size limit exceeded. ERROR", "UNCHECKED"),
        ("stream: Time limit reached ERROR", "UNCHECKED"),
        ("OK", "UNCHECKED"),
        ("midagi muud", "UNCHECKED"),
    ],
)
def test_only_one_answer_is_clean(reply: str, state: str) -> None:
    assert scanner_backends.interpret(reply).state == state


def test_a_scanner_that_is_down_leaves_the_file_waiting(switched_on, add) -> None:
    add()
    switched_on.close()
    assert file_scan.run_turn().unavailable
    assert not FileScan.objects.exists()


def test_a_scanner_without_signatures_is_not_a_scanner(switched_on, add) -> None:
    """clamd with no database answers, and would call everything clean."""
    add()
    switched_on.version = "ClamAV 1.5.5"
    assert file_scan.run_turn().unavailable
    assert not FileScan.objects.exists()


def test_a_file_that_breaks_the_scanner_ends_and_does_not_hold_the_others(switched_on, add) -> None:
    switched_on.answer = lambda body: "" if b"katki" in body else "stream: OK"
    bad, good = add(b"katki"), add(b"terve")

    assert file_scan.run_turn(limit=1).examined == 1
    assert _scan(bad).state == FileScanState.WAITING
    file_scan.run_turn(limit=1)
    assert _scan(good).state == FileScanState.CLEAN
    file_scan.run_turn()
    file_scan.run_turn()
    assert _scan(bad).state == FileScanState.UNCHECKED
    assert file_scan.run_turn().examined == 0


@pytest.mark.parametrize("error", [PermissionError("ei tohi"), ValueError("ootamatu")])
def test_a_file_that_cannot_be_read_goes_behind_the_others(
    switched_on, add, monkeypatch, error
) -> None:
    bad, good = add(b"katki"), add(b"terve")
    examine = file_scan._examine

    def _examine(version):
        if version.pk == bad.pk:
            raise error
        return examine(version)

    monkeypatch.setattr(file_scan, "_examine", _examine)
    file_scan.run_turn(limit=1)
    file_scan.run_turn(limit=1)
    assert _scan(good).state == FileScanState.CLEAN
    file_scan.run_turn(limit=1)
    file_scan.run_turn(limit=1)
    assert _scan(bad).state == FileScanState.UNCHECKED


def test_a_stored_file_that_is_not_its_checksum_is_not_called_clean(switched_on, add) -> None:
    version = add()
    version.sha256 = "0" * 64  # In memory only: the database refuses to change evidence.
    assert file_scan.scan_version(version) == FileScanState.UNCHECKED


# -- the lock ------------------------------------------------------------------------------


@pytest.fixture
def infected(switched_on, add) -> DocumentVersion:
    version = add(b"algus " + BAD + b" lopp")
    assert file_scan.run_turn().found == 1
    return version


@pytest.mark.parametrize("route", ["documents:download", "documents:open"])
def test_a_found_file_gives_no_bytes_and_its_page_says_why(signed_in, infected, route: str) -> None:
    page = list_path(infected.document, part="andmed")
    url = reverse(route, args=[infected.pk])
    for answer in (signed_in.get(url), signed_in.head(url)):
        assert answer.status_code == 302 and answer.url == page

    listed = signed_in.get(page).content.decode()
    shown = listed[listed.index("data-docpanel-body") :]
    assert "Faili ei saa avada: viirusekontroll leidis sellest ohu." in shown
    assert url not in shown
    refused = SecurityAuditEvent.objects.filter(succeeded=False, subject_id=infected.pk)
    assert [e.detail["outcome"] for e in refused] == ["locked_by_virus_check"]


def test_every_copy_of_the_content_is_locked(signed_in, infected, add) -> None:
    copy = add(b"algus " + BAD + b" lopp", "koopia.pdf")
    assert signed_in.get(reverse("documents:download", args=[copy.pk])).status_code == 302


def test_unexamined_and_unchecked_files_open(signed_in, switched_on, add) -> None:
    switched_on.answer = lambda body: "stream: Heuristics.Limits.Exceeded.MaxScanTime FOUND"
    version = add()
    url = reverse("documents:download", args=[version.pk])
    assert signed_in.get(url).status_code == 200
    file_scan.run_turn()
    assert _scan(version).state == FileScanState.UNCHECKED
    assert signed_in.get(url).status_code == 200


def test_the_lock_outlives_the_switch(signed_in, infected, specialist) -> None:
    file_scan.switch(on=False, actor=specialist)
    assert signed_in.get(reverse("documents:download", args=[infected.pk])).status_code == 302


def test_a_decision_opens_the_file_and_can_be_taken_back(signed_in, infected, specialist) -> None:
    url = reverse("documents:download", args=[infected.pk])
    scan = _scan(infected)
    file_scan.decide(scan, decision=FileScanDecision.ALLOWED, actor=specialist)
    assert signed_in.get(url).status_code == 200
    file_scan.decide(scan, decision=FileScanDecision.KEPT, actor=specialist)
    assert signed_in.get(url).status_code == 302
    with pytest.raises(DomainError, match="Tundmatu otsus"):
        file_scan.decide(scan, decision=FileScanDecision.SEEN, actor=specialist)


# -- the administrator is told -------------------------------------------------------------


def _row() -> production_status.CheckResult:
    return production_status._file_scan()


def test_the_status_row(infected, specialist) -> None:
    assert not _row().ok and "1 file(s) locked" in _row().detail
    file_scan.decide(_scan(infected), decision=FileScanDecision.KEPT, actor=specialist)
    assert _row().ok


def test_a_silent_scanner_and_old_signatures_are_problems(switched_on, add) -> None:
    file_scan.run_turn()
    assert _row().ok
    long_ago = timezone.now() - dt.timedelta(days=5)
    FileScannerControl.objects.update(signatures_at=long_ago)
    assert "signatures" in _row().detail and not _row().ok
    # Silent since long after the last switching on, not only since the last answer.
    FileScannerControl.objects.update(
        signatures_at=timezone.now(), last_answer_at=long_ago, switched_on_at=long_ago
    )
    assert "does not answer" in _row().detail and not _row().ok


def test_a_file_that_waits_too_long_is_a_problem_though_the_scanner_answers(
    switched_on, add
) -> None:
    add()
    FileScannerControl.objects.update(last_answer_at=timezone.now())
    assert _row().ok
    later = timezone.now() + dt.timedelta(hours=2, minutes=5)
    FileScannerControl.objects.update(last_answer_at=later, signatures_at=later)
    found = file_scan.health(later)
    assert found.stuck and not found.ok and not found.silent
    # A pause is not a stopped check: the wait counts from the last switching on.
    FileScannerControl.objects.update(switched_on_at=later)
    assert file_scan.health(later).ok


def test_off_is_green(clamd) -> None:
    assert _row() == production_status.CheckResult("file_scan", "Virus check", True, "off")


def test_the_overview_line(infected) -> None:
    line = overview._file_scan(None)
    assert (line.state, line.text) == (overview.PROBLEM, "Otsust ootab 1 lukustatud fail.")
    assert overview._files(2, "lukustatud ") == "2 lukustatud faili"


# -- Haldus → Viirusekontroll --------------------------------------------------------------


def test_the_page_is_not_there_without_a_scanner_or_for_a_lawyer(signed_in, settings) -> None:
    assert signed_in.get(HALDUS).status_code == 404
    settings.MALWARE_SCANNER_BACKEND = "clamav"
    assert signed_in.get(HALDUS).status_code == 404
    assert signed_in.post(reverse("haldus:file_scan_switch"), {"sees": "1"}).status_code == 404


@pytest.fixture
def gate(settings):
    return apply_admin_gate(settings)


def test_the_administrator_switches_decides_and_reads_no_name_they_may_not_see(
    client, gate, clamd, add
) -> None:
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    assert "Lülita sisse" in client.get(HALDUS).content.decode()
    client.post(reverse("haldus:file_scan_switch"), {"sees": "1"})
    assert file_scan.control().enabled

    version = add(BAD, "Salajane pealkiri.pdf")
    file_scan.run_turn()
    page = client.get(HALDUS).content.decode()
    assert "Eicar-Test-Signature" in page and "Fail (.pdf)" in page
    assert "Salajane pealkiri" not in page

    scan = _scan(version)
    client.post(reverse("haldus:file_scan_decide", args=[scan.pk]), {"otsus": "ALLOWED"})
    scan.refresh_from_db()
    assert (scan.decision, scan.decided_by) == (FileScanDecision.ALLOWED, tech)
    assert "Allalaadimine lubatud" in client.get(HALDUS).content.decode()


def test_the_worker_turns_once_and_leaves_its_mark(switched_on, add, tmp_path, monkeypatch) -> None:
    from app.documents.management.commands import run_file_scanner

    monkeypatch.setattr(run_file_scanner, "HEARTBEAT", tmp_path / "mark")
    with pytest.raises(SystemExit):
        call_command("run_file_scanner", "--check")
    run_file_scanner.HEARTBEAT.touch()
    call_command("run_file_scanner", "--check")
    add()
    call_command("run_file_scanner", "--once")
    assert FileScan.objects.get().state == FileScanState.CLEAN
