"""The data audit's corrections (owner KO, 21.12.2026), as one act.

Synthetic letters only: the real list is a host file, not repository data.
"""

from __future__ import annotations

import io
import json

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from app.legacy_import import postipoiss
from app.legacy_import.audit_corrections import apply
from app.legacy_import.postipoiss_models import PairingState, PostipoissPairing
from app.submissions.enums import RecipientRole, SubmissionStatus
from app.submissions.models import Submission
from tests import factories
from tests.test_postipoiss import PDF, _letter, _package

pytestmark = pytest.mark.django_db


@pytest.fixture
def matters(db):
    return (
        factories.MatterFactory(reference_year=2014, reference_number=85),
        factories.MatterFactory(reference_year=2014, reference_number=86),
    )


@pytest.fixture
def applied(tmp_path, evidence_root, matters, specialist):
    """V2014-0072 applied, with its opinion, on 2014_85."""
    postipoiss.load(_package(tmp_path, [_letter("V2014-0072", tier="D")], blobs=(PDF,)), write=True)
    pairing = PostipoissPairing.objects.get(letter__kirja_id="V2014-0072")
    postipoiss.choose(pairing, actor=specialist, reference="2014_85")
    pairing.refresh_from_db()
    assert pairing.submission is not None
    return pairing


def _submission(pairing):
    pairing.refresh_from_db()
    return pairing.submission


def test_void_keeps_the_letter_on_its_teema_without_an_opinion(applied, specialist):
    submission = applied.submission
    report = apply(
        {"void": [{"submission": str(submission.pk), "reason": "Fail on teise teema kohta"}]},
        actor=specialist,
        write=True,
    )
    assert report.refused == [] and len(report.voided) == 1
    submission.refresh_from_db()
    assert submission.status == SubmissionStatus.REGISTERED_IN_ERROR
    applied.refresh_from_db()
    assert applied.state == PairingState.APPLIED and applied.submission is None
    assert "Audit 21.12" in applied.note


def test_void_can_send_the_letter_to_background(applied, specialist):
    submission = applied.submission
    apply(
        {
            "void": [
                {"submission": str(submission.pk), "reason": "Teemat pole", "letter": "background"}
            ]
        },
        actor=specialist,
        write=True,
    )
    applied.refresh_from_db()
    assert applied.state == PairingState.BACKGROUND and applied.matter is None


def test_a_letter_moves_to_the_right_teema(applied, matters, specialist):
    old = applied.submission
    report = apply(
        {"move_letter": [{"kirja_id": "V2014-0072", "to": "2014_86", "reason": "Vale teema"}]},
        actor=specialist,
        write=True,
    )
    assert report.refused == [] and report.moved == ["V2014-0072 2014_85 -> 2014_86"]
    old.refresh_from_db()
    assert old.status == SubmissionStatus.REGISTERED_IN_ERROR
    applied.refresh_from_db()
    assert applied.state == PairingState.APPLIED and applied.matter == matters[1]
    assert applied.submission.matter == matters[1]
    assert applied.submission.status == SubmissionStatus.SENT


def test_dates_move_through_the_correction_services(applied, matters, specialist):
    submission = applied.submission
    report = apply(
        {
            "sent_dates": [
                {"submission": str(submission.pk), "sent_on": "2014-04-10", "reason": "Fail"}
            ],
            "received_dates": [{"teema": "2014_85", "received_on": "2014-03-01", "reason": "x"}],
        },
        actor=specialist,
        write=True,
    )
    assert report.refused == []
    submission.refresh_from_db()
    assert str(timezone.localdate(submission.sent_at)) == "2014-04-10"
    matters[0].refresh_from_db()
    assert str(matters[0].received_date) == "2014-03-01"


def test_recipients_named_and_taken_from_letters(applied, specialist):
    submission = applied.submission
    submission.recipient_rows.all().delete()
    ministry = factories.OrganisationFactory(name="Rahandusministeerium")
    report = apply({"recipients_from_letters": {}}, actor=specialist, write=True)
    assert report.recipients_from_letters == 1
    assert list(
        submission.recipient_rows.filter(role=RecipientRole.ADDRESSEE).values_list(
            "organisation", flat=True
        )
    ) == [ministry.pk]

    other = factories.OrganisationFactory(name="Justiitsministeerium")
    apply(
        {
            "recipients": [
                {"submission": str(submission.pk), "organisation": "Justiitsministeerium"}
            ]
        },
        actor=specialist,
        write=True,
    )
    assert list(
        submission.recipient_rows.filter(role=RecipientRole.ADDRESSEE).values_list(
            "organisation", flat=True
        )
    ) == [other.pk]


def test_an_alias_resolves_a_letter_spelling(applied, specialist):
    submission = applied.submission
    submission.recipient_rows.all().delete()
    applied.letter.recipient = "RaM"
    applied.letter.save(update_fields=["recipient"])
    factories.OrganisationFactory(name="Rahandusministeerium")
    report = apply(
        {"recipients_from_letters": {"aliases": {"RaM": "Rahandusministeerium"}}},
        actor=specialist,
        write=True,
    )
    assert report.recipients_from_letters == 1


def test_one_refused_row_writes_nothing(tmp_path, settings, applied, specialist):
    settings.REAL_DATA_ALLOWED = True
    submission = applied.submission
    path = tmp_path / "list.json"
    path.write_text(
        json.dumps(
            {
                "sent_dates": [
                    {"submission": str(submission.pk), "sent_on": "2014-04-10", "reason": "x"}
                ],
                "received_dates": [{"teema": "2099_1", "received_on": "2014-03-01"}],
            }
        ),
        encoding="utf-8",
    )
    args = ["audit_corrections", "--list", str(path), "--actor", specialist.upn]
    out = io.StringIO()
    call_command(*args, "--dry-run", stdout=out)
    assert "PROOVIJOOKS" in out.getvalue() and "KEELDUTUD" in out.getvalue()
    with pytest.raises(CommandError):
        call_command(*args, stdout=io.StringIO())
    submission.refresh_from_db()
    assert str(timezone.localdate(submission.sent_at)) == "2014-03-10"
    assert Submission.objects.count() == 1


def test_a_letter_without_a_file_records_a_send_whose_content_is_unknown(
    tmp_path, evidence_root, matters, specialist
):
    postipoiss.load(
        _package(tmp_path, [_letter("V2014-0074", tier="D", files=())], blobs=()), write=True
    )
    pairing = PostipoissPairing.objects.get(letter__kirja_id="V2014-0074")
    postipoiss.choose(pairing, actor=specialist, reference="2014_85")
    pairing.refresh_from_db()
    assert pairing.state == PairingState.APPLIED and pairing.submission is None

    report = apply(
        {"record_without_file": [{"kirja_id": "V2014-0074"}]}, actor=specialist, write=True
    )

    assert report.refused == [] and len(report.without_file) == 1
    pairing.refresh_from_db()
    submission = pairing.submission
    assert submission.status == SubmissionStatus.SENT and submission.matter == matters[0]
    assert str(timezone.localdate(submission.sent_at)) == "2014-03-10"
    assert submission.final_version.mime_type == "text/plain"
    assert "fail puudub" in submission.final_version.original_filename
    again = apply(
        {"record_without_file": [{"kirja_id": "V2014-0074"}]}, actor=specialist, write=True
    )
    assert again.refused and "juba arvamus" in again.refused[0]
