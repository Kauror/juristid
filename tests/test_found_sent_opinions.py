"""Hand-matched sent opinions from OneNote and SharePoint (found_sent_opinions)."""

from __future__ import annotations

import datetime as dt
import hashlib

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from app.documents.enums import DocumentRole
from app.documents.models import Document
from app.submissions.enums import SubmissionStatus
from app.submissions.models import Submission
from tests import factories

pytestmark = pytest.mark.django_db

DOCX = b"PK\x03\x04 found opinion"
OTHER = b"%PDF-1.4 another found opinion"


@pytest.fixture(autouse=True)
def real_data(settings):
    settings.REAL_DATA_ALLOWED = True


@pytest.fixture
def actor(db):
    user = factories.UserFactory(email="jurist@example.invalid")
    user.is_superuser = True
    user.save()
    return user


def _line(ref, name, data, sent_on="2021-06-14", source="OneNote", sha=None):
    return "\t".join(
        [ref, sent_on, source, name, sha or hashlib.sha256(data).hexdigest(), name, "leht"]
    )


def _run(tmp_path, lines, *, files, dry_run=False, expect=None):
    folder = tmp_path / "files"
    folder.mkdir(exist_ok=True)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    manifest = tmp_path / "manifest.tsv"
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    args = ["found_sent_opinions", "--manifest", str(manifest), "--files", str(folder)]
    args += ["--actor", "jurist@example.invalid"]
    if dry_run:
        args.append("--dry-run")
    if expect is not None:
        args += ["--expect", str(expect)]
    call_command(*args)


def test_places_the_file_as_the_sent_opinion_of_its_teema(tmp_path, actor):
    matter = factories.MatterFactory(reference_year=2021, reference_number=100)
    _run(tmp_path, [_line("2021_100", "a.docx", DOCX)], files={"a.docx": DOCX}, expect=1)

    submission = Submission.objects.get(matter=matter)
    assert submission.status == SubmissionStatus.SENT
    assert timezone.localtime(submission.sent_at).date() == dt.date(2021, 6, 14)
    assert submission.channel == "OneNote"
    version = submission.final_version
    assert version.sha256 == hashlib.sha256(DOCX).hexdigest()
    assert version.document.matter == matter
    assert version.document.role == DocumentRole.KODA_SUBMISSION_FINAL


def test_one_refused_line_writes_nothing(tmp_path, actor):
    factories.MatterFactory(reference_year=2021, reference_number=100)
    factories.MatterFactory(reference_year=2014, reference_number=44)
    lines = [
        _line("2021_100", "a.docx", DOCX),
        _line("2014_44", "b.pdf", OTHER, sha="0" * 64, source="SharePoint"),
    ]
    with pytest.raises(CommandError):
        _run(tmp_path, lines, files={"a.docx": DOCX, "b.pdf": OTHER})
    assert not Submission.objects.exists()
    assert not Document.objects.exists()


def test_a_teema_with_a_sent_opinion_near_the_date_is_refused(tmp_path, actor):
    matter = factories.MatterFactory(reference_year=2021, reference_number=100)
    _run(tmp_path, [_line("2021_100", "a.docx", DOCX)], files={"a.docx": DOCX})
    with pytest.raises(CommandError):
        _run(
            tmp_path,
            [_line("2021_100", "b.pdf", OTHER, sent_on="2021-06-16", source="SharePoint")],
            files={"b.pdf": OTHER},
        )
    assert Submission.objects.filter(matter=matter).count() == 1


def test_dry_run_leaves_nothing(tmp_path, actor):
    factories.MatterFactory(reference_year=2021, reference_number=100)
    _run(tmp_path, [_line("2021_100", "a.docx", DOCX)], files={"a.docx": DOCX}, dry_run=True)
    assert not Submission.objects.exists()
    assert not Document.objects.exists()


def test_wrong_count_is_refused_before_anything(tmp_path, actor):
    factories.MatterFactory(reference_year=2021, reference_number=100)
    with pytest.raises(CommandError):
        _run(tmp_path, [_line("2021_100", "a.docx", DOCX)], files={"a.docx": DOCX}, expect=2)
    assert not Submission.objects.exists()


def test_an_informal_opinion_keeps_its_kind(tmp_path, actor):
    matter = factories.MatterFactory(reference_year=2026, reference_number=173)
    line = _line("2026_173", "a.docx", DOCX, sent_on="2026-08-10", source="OneNote")
    _run(tmp_path, [line + "\tINFORMAL_WRITTEN_RESPONSE"], files={"a.docx": DOCX}, expect=1)

    submission = Submission.objects.get(matter=matter)
    assert submission.kind == "INFORMAL_WRITTEN_RESPONSE"
    assert submission.status == SubmissionStatus.SENT


def test_a_line_without_kind_is_a_formal_opinion_from_any_listed_source(tmp_path, actor):
    matter = factories.MatterFactory(reference_year=2013, reference_number=12)
    line = _line("2013_12", "a.docx", DOCX, sent_on="2013-01-24", source="koda.orgusaar.ee")
    _run(tmp_path, [line], files={"a.docx": DOCX}, expect=1)

    assert Submission.objects.get(matter=matter).kind == "FORMAL_OPINION"


def test_an_unknown_kind_is_refused(tmp_path, actor):
    factories.MatterFactory(reference_year=2021, reference_number=100)
    with pytest.raises(CommandError, match="tundmatu liik"):
        _run(tmp_path, [_line("2021_100", "a.docx", DOCX) + "\tMUU"], files={"a.docx": DOCX})


def test_a_no_comments_answer_run_twice_is_refused_the_second_time(tmp_path, actor):
    matter = factories.MatterFactory(reference_year=2025, reference_number=99)
    line = _line("2025_99", "a.txt", DOCX, sent_on="2025-06-19") + "\tNO_OBJECTION_RESPONSE"
    _run(tmp_path, [line], files={"a.txt": DOCX}, expect=1)

    with pytest.raises(CommandError):
        _run(tmp_path, [line], files={"a.txt": DOCX}, expect=1)
    assert Submission.objects.filter(matter=matter).count() == 1
