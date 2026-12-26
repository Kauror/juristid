"""The staging loops: a swept form, a stop between two files, a failing disk."""

from __future__ import annotations

import signal
from datetime import date
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone

from app.documents.uploads import AcceptedUpload
from app.matters import intake_extraction, intake_staging
from app.matters.management.commands import prune_intake_staging, run_intake_reader
from app.matters.models import MatterIntakeFile, MatterIntakeSession
from app.workflow.dates import period_in_window, period_starts_after
from app.workflow.enums import DatePrecision

pytestmark = pytest.mark.django_db


def _upload(name: str) -> AcceptedUpload:
    content = b"%PDF-1.4 sisu"
    return AcceptedUpload(content=content, filename=name, mime_type="application/pdf")


def test_a_file_for_a_swept_form_is_refused_and_not_kept(specialist, evidence_root):
    session = MatterIntakeSession.objects.create(owner=specialist, expires_at=timezone.now())
    MatterIntakeSession.objects.filter(pk=session.pk).delete()

    result = intake_staging.stage_uploads(
        owner=specialist, uploads=[_upload("kiri.pdf")], session=session
    )

    assert result.session is None
    assert "kiri.pdf" in result.refusal
    assert not MatterIntakeFile.objects.exists()


def test_the_reader_can_stop_between_two_files(monkeypatch, specialist, evidence_root):
    intake_staging.stage_uploads(
        owner=specialist, uploads=[_upload("a.pdf"), _upload("b.pdf"), _upload("c.pdf")]
    )
    handlers = {}
    monkeypatch.setattr(run_intake_reader.signal, "signal", handlers.__setitem__)
    drain = intake_extraction.drain

    def stopped_meanwhile(*, limit: int = 25):
        read = drain(limit=limit)
        handlers[signal.SIGTERM](signal.SIGTERM, None)
        return read

    monkeypatch.setattr(intake_extraction, "drain", stopped_meanwhile)
    call_command("run_intake_reader", "--once", stdout=StringIO())

    assert intake_extraction.pending_intake_files().count() == 2


def test_a_disk_error_does_not_end_the_sweeping_loop(monkeypatch):
    stopping = {"now": False}

    def broken() -> int:
        stopping["now"] = True
        raise OSError("disk")

    monkeypatch.setattr(prune_intake_staging, "_sweep_held", broken)
    monkeypatch.setattr(
        intake_staging,
        "sweep_stale_sessions",
        lambda **_kwargs: intake_staging.SweepReport(sessions=0, files=2, objects=0, released=1),
    )
    out = StringIO()
    command = prune_intake_staging.Command(stdout=out)
    command._turns({"limit": 1, "max_bytes": 1}, 0.0, stopping)

    assert "vabastati: 1" in out.getvalue()


def test_a_rough_date_outside_the_accepted_years_does_not_fail_a_list():
    far = date(2150, 4, 1)
    today = date(2026, 12, 1)
    assert period_starts_after(far, DatePrecision.QUARTER, day=today)
    assert period_in_window(far, DatePrecision.YEAR, start=today, end=None, today=today)
