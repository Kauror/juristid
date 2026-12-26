"""The virus check when something other than the file is in trouble, and what a ZIP brings along."""

from __future__ import annotations

import datetime as dt
import io
import zipfile

import pytest
from django.utils import timezone

from app.documents import file_scan
from app.documents.file_door import RefusalReason
from app.documents.scan_models import FileScannerControl, FileScanState
from tests.test_file_door import PDF, PROGRAM, package, reason, word
from tests.test_file_scan import BAD, _scan, add, clamd, switched_on  # noqa: F401 (fixtures)

pytestmark = pytest.mark.django_db


def test_a_storage_that_fails_leaves_its_files_waiting(switched_on, add, monkeypatch):  # noqa: F811
    version = add()
    with monkeypatch.context() as away:

        def _gone(_version):
            raise OSError(5, "Input/output error")

        away.setattr(file_scan, "_examine", _gone)
        for _turn in range(5):
            file_scan.run_turn()
    assert _scan(version).state == FileScanState.WAITING
    file_scan.run_turn()
    assert _scan(version).state == FileScanState.CLEAN


def test_a_try_that_broke_off_never_replaces_an_answer(switched_on, add):  # noqa: F811
    version = add(b"algus " + BAD)
    file_scan.run_turn()
    file_scan._broke_off(version.sha256, "teine")
    assert _scan(version).state == FileScanState.FOUND and file_scan.is_locked(version)


def test_switching_on_after_a_pause_is_not_silence(switched_on, specialist):  # noqa: F811
    long_ago = timezone.now() - dt.timedelta(days=9)
    file_scan.switch(on=False, actor=specialist)
    FileScannerControl.objects.update(started_at=long_ago, last_answer_at=long_ago)
    file_scan.switch(on=True, actor=specialist)
    assert not file_scan.health().silent


def test_a_check_switched_on_without_a_scanner_is_a_problem(switched_on, settings):  # noqa: F811
    settings.MALWARE_SCANNER_BACKEND = "none"
    assert not file_scan.health().ok


def test_what_a_mac_or_windows_adds_is_let_through_only_as_itself():
    twin = b"\x00\x05\x16\x07" + b"\x00" * 60
    assert reason("p.zip", package({"__MACOSX/._a.pdf": twin, "a.pdf": PDF})) is None
    assert reason("p.zip", package({".DS_Store": b"\x00\x00\x00\x01Bud1", "a.pdf": PDF})) is None
    for name in ("__MACOSX/fail.exe", "__MACOSX/._a.pdf", "Thumbs.db"):
        assert reason("p.zip", package({name: PROGRAM})) == RefusalReason.ZIP_MEMBER, name


def test_macros_are_seen_in_a_document_too_large_to_open():
    def _padded(content: bytes) -> bytes:
        buffer = io.BytesIO(content)
        with zipfile.ZipFile(buffer, "a", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("word/media/tais.bin", b"0" * 5_000_000)
        return buffer.getvalue()

    assert reason("kiri.docx", _padded(word(macros=True))) == RefusalReason.MACROS
    assert reason("kiri.docx", _padded(word())) is None
