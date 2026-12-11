"""The files review of 10.12.2026 (KO): reviewed lists, decided as one act.

`choose-list` puts waiting and background letters on the named Teema, the way
«Vali teema» does; `background-list` leaves waiting letters as background with
a note; both write nothing when one row is refused. `remove_duplicate_copy`
takes a loose OneNote copy off a Teema — open or closed — only while another
live file there holds the same bytes, and never a linked one; its command
needs the dry run's digest.
"""

from __future__ import annotations

import io

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from app.documents.enums import DocumentRole
from app.documents.services import add_evidence_version, create_document, remove_duplicate_copy
from app.legacy_import import postipoiss
from app.legacy_import.postipoiss_models import PairingBasis, PairingState, PostipoissPairing
from app.submissions.models import Submission
from tests import factories
from tests.refusals import refused
from tests.test_postipoiss import PDF, _letter, _package

pytestmark = pytest.mark.django_db


@pytest.fixture
def matters(db):
    return (
        factories.MatterFactory(reference_year=2014, reference_number=85),
        factories.MatterFactory(reference_year=2014, reference_number=86),
    )


@pytest.fixture
def letters(tmp_path, evidence_root, matters):
    postipoiss.load(
        _package(
            tmp_path,
            [
                _letter("V2014-0072", tier="D"),
                _letter("V2014-0073", tier="F", letter_date="2014-03-11"),
                _letter("V2014-0074", tier="D", files=()),
            ],
        ),
        write=True,
    )
    PostipoissPairing.objects.filter(letter__kirja_id="V2014-0073").update(
        state=PairingState.BACKGROUND, decided_at=timezone.now()
    )


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_choose_list_files_waiting_and_background_letters(
    tmp_path, settings, letters, matters, specialist
):
    settings.REAL_DATA_ALLOWED = True
    pairs = _write(tmp_path, "pairs.txt", "# review\nV2014-0072;2014_85\nV2014-0073;2014_86\n")
    args = ["postipoiss_import", "choose-list", "--pairs", pairs, "--actor", specialist.upn]

    out = io.StringIO()
    call_command(*args, "--dry-run", stdout=out)
    assert "otsustatud: 2" in out.getvalue() and "PROOVIJOOKS" in out.getvalue()
    assert not Submission.objects.exists()

    call_command(*args, stdout=io.StringIO())
    for kirja_id, matter in (("V2014-0072", matters[0]), ("V2014-0073", matters[1])):
        pairing = PostipoissPairing.objects.get(letter__kirja_id=kirja_id)
        assert pairing.state == PairingState.APPLIED and pairing.matter == matter
        assert pairing.basis == PairingBasis.CHOSEN and pairing.decided_by == specialist
    assert Submission.objects.count() == 2


def test_one_refused_row_writes_nothing(tmp_path, settings, letters, specialist):
    settings.REAL_DATA_ALLOWED = True
    pairs = _write(tmp_path, "pairs.txt", "V2014-0072;2014_85\nV2014-0073;2099_1\n")
    with pytest.raises(CommandError, match="Midagi ei salvestatud"):
        call_command(
            "postipoiss_import",
            "choose-list",
            "--pairs",
            pairs,
            "--actor",
            specialist.upn,
            stdout=io.StringIO(),
        )
    assert not Submission.objects.exists()
    assert PostipoissPairing.objects.get(letter__kirja_id="V2014-0072").state == (
        PairingState.PENDING
    )


def test_a_repeated_letter_is_refused(tmp_path, letters, specialist):
    pairs = _write(tmp_path, "pairs.txt", "V2014-0072;2014_85\nV2014-0072;2014_86\n")
    with pytest.raises(CommandError, match="mitu korda"):
        call_command(
            "postipoiss_import",
            "choose-list",
            "--pairs",
            pairs,
            "--actor",
            specialist.upn,
            "--dry-run",
            stdout=io.StringIO(),
        )


def test_background_list_needs_a_note_and_takes_only_waiting_letters(
    tmp_path, settings, letters, specialist
):
    settings.REAL_DATA_ALLOWED = True
    ids = _write(tmp_path, "ids.txt", "V2014-0072\nV2014-0074\n")
    base = ["postipoiss_import", "background-list", "--kirja-ids", ids]
    with pytest.raises(CommandError, match="--note"):
        call_command(*base, "--actor", specialist.upn, stdout=io.StringIO())

    call_command(*base, "--actor", specialist.upn, "--note", "Teemat pole", stdout=io.StringIO())
    for kirja_id in ("V2014-0072", "V2014-0074"):
        pairing = PostipoissPairing.objects.get(letter__kirja_id=kirja_id)
        assert pairing.state == PairingState.BACKGROUND and pairing.note == "Teemat pole"

    again = _write(tmp_path, "again.txt", "V2014-0073\n")
    with pytest.raises(CommandError, match="Midagi ei salvestatud"):
        call_command(
            "postipoiss_import",
            "background-list",
            "--kirja-ids",
            again,
            "--actor",
            specialist.upn,
            "--note",
            "x",
            stdout=io.StringIO(),
        )


# -- duplicate copies ---------------------------------------------------------------------


def _file(matter, title, content, role=DocumentRole.LEGACY_MATERIAL):
    document = create_document(matter=matter, title=title, role=role, created_by=None)
    add_evidence_version(
        document=document,
        content=content,
        original_filename=title,
        mime_type="application/pdf",
        uploaded_by=None,
        acquired_at=timezone.now(),
    )
    document.refresh_from_db()
    return document


def test_a_copy_goes_while_its_twin_stays_on_a_closed_teema(evidence_root, specialist):
    matter = factories.MatterFactory(owner=specialist)
    twin = _file(matter, "lisa.pdf", PDF, role=DocumentRole.EMAIL_ATTACHMENT)
    copy = _file(matter, "lisa.pdf", PDF)
    type(matter).objects.filter(pk=matter.pk).update(is_open=False, record_mode="ARCHIVE")

    removed = remove_duplicate_copy(document=copy, actor=specialist)

    assert removed.is_removed and removed.versions.count() == 1
    twin.refresh_from_db()
    assert not twin.is_removed


def test_a_lone_file_or_a_non_legacy_file_is_refused(evidence_root, specialist):
    matter = factories.MatterFactory(owner=specialist)
    lone = _file(matter, "ainus.pdf", PDF)
    other = factories.MatterFactory(owner=specialist)
    _file(other, "ainus.pdf", PDF)  # the same bytes on another Teema do not count
    attachment = _file(matter, "a.pdf", b"%PDF-1.4 a", role=DocumentRole.EMAIL_ATTACHMENT)
    _file(matter, "a.pdf", b"%PDF-1.4 a")

    for document in (lone, attachment):
        with refused("pole sama sisuga"):
            remove_duplicate_copy(document=document, actor=specialist)


def test_the_last_of_two_copies_stays(evidence_root, specialist):
    matter = factories.MatterFactory(owner=specialist)
    first = _file(matter, "x.pdf", PDF)
    second = _file(matter, "x.pdf", PDF)
    remove_duplicate_copy(document=second, actor=specialist)
    with refused("pole sama sisuga"):
        remove_duplicate_copy(document=first, actor=specialist)


def test_the_command_needs_the_digest_and_writes_all_or_nothing(
    tmp_path, evidence_root, specialist
):
    matter = factories.MatterFactory(owner=specialist)
    _file(matter, "x.pdf", PDF, role=DocumentRole.EMAIL_ATTACHMENT)
    copy = _file(matter, "x.pdf", PDF)
    lone = _file(matter, "y.pdf", b"%PDF-1.4 y")
    good = _write(tmp_path, "good.txt", f"{copy.pk}\n")
    bad = _write(tmp_path, "bad.txt", f"{copy.pk}\n{lone.pk}\n")

    out = io.StringIO()
    call_command("remove_duplicate_copies", "--ids", bad, stdout=out)
    assert "keeldutud                    1" in out.getvalue()
    bad_digest = next(x.split()[-1] for x in out.getvalue().splitlines() if "sha256" in x)
    with pytest.raises(CommandError, match="Midagi ei eemaldatud"):
        call_command(
            "remove_duplicate_copies",
            "--ids",
            bad,
            "--apply",
            "--actor",
            specialist.get_username(),
            "--expect-sha256",
            bad_digest,
            stdout=io.StringIO(),
        )
    copy.refresh_from_db()
    assert not copy.is_removed

    out = io.StringIO()
    call_command("remove_duplicate_copies", "--ids", good, stdout=out)
    digest = next(x.split()[-1] for x in out.getvalue().splitlines() if "sha256" in x)
    with pytest.raises(CommandError, match="expect-sha256"):
        call_command(
            "remove_duplicate_copies",
            "--ids",
            good,
            "--apply",
            "--actor",
            specialist.get_username(),
            "--expect-sha256",
            "0" * 64,
            stdout=io.StringIO(),
        )
    call_command(
        "remove_duplicate_copies",
        "--ids",
        good,
        "--apply",
        "--actor",
        specialist.get_username(),
        "--expect-sha256",
        digest,
        stdout=io.StringIO(),
    )
    copy.refresh_from_db()
    assert copy.is_removed
