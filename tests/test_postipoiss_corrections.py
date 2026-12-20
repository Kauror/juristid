"""Postipoiss rows carrying another letter's facts or file (owner, 20.12.2026).

Synthetic letters only: the real list is a host file, not repository data.
"""

from __future__ import annotations

import hashlib
import json

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from app.legacy_import import postipoiss
from app.legacy_import.opinion_binary import OpinionArchiveBinary
from app.legacy_import.opinion_search import rebuild_archive_index
from app.legacy_import.opinion_search_models import OpinionArchiveSearchDocument
from app.legacy_import.postipoiss_corrections import load_corrections
from app.legacy_import.postipoiss_models import (
    PairingState,
    PairingTier,
    PostipoissLetter,
    PostipoissLetterFile,
    PostipoissPairing,
)
from tests import factories
from tests.refusals import refused

pytestmark = pytest.mark.django_db

OLD_ID = "V2031-0002 (in 2030 list, row 2)"
NEW_ID = "V2030-0002"
WRONG_SHA = "a" * 64


def _corrections(tmp_path, *, wrong=(("V2031-0027", WRONG_SHA, "V2031-0025"),)):
    path = tmp_path / "corrections.json"
    path.write_text(
        json.dumps(
            {
                "renamed": [
                    {
                        "old_kirja_id": OLD_ID,
                        "kirja_id": NEW_ID,
                        "letter_date": "2030-01-10",
                        "title": "Arvamus näidisseaduse eelnõu kohta",
                        "recipient": "Näidisministeerium",
                        "evidence": "Fail: «Meie 10.01.2030 nr 4/2».",
                    }
                ],
                "wrong_files": [
                    {"kirja_id": kirja_id, "sha256": sha, "belongs_to": owner}
                    for kirja_id, sha, owner in wrong
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def _binary(sha: str) -> OpinionArchiveBinary:
    return OpinionArchiveBinary.objects.get_or_create(
        sha256=sha,
        defaults={
            "size_bytes": 10,
            "mime_type": "application/pdf",
            "storage_key": f"opinion-archive/{sha[:2]}/{sha[2:4]}/{sha}",
            "source_archive_sha256": "p" * 64,
            "materialized_at": timezone.now(),
        },
    )[0]


def _letter(kirja_id, *, sha=None, title="Kiri", state=PairingState.PENDING, matter=None, **kw):
    letter = PostipoissLetter.objects.create(
        kirja_id=kirja_id,
        year=kw.pop("year", 2031),
        title=title,
        package_sha256="0" * 64,
        **kw,
    )
    PostipoissPairing.objects.create(
        letter=letter,
        tier=PairingTier.C,
        state=state,
        matter=matter,
        suggested_reference="2031_2",
    )
    if sha:
        PostipoissLetterFile.objects.create(letter=letter, binary=_binary(sha), filename="k.docx")
    return letter


def _overwritten_row():
    return _letter(
        OLD_ID,
        sha="3" * 64,
        title="Teise kirja pealkiri",
        recipient="Teine ministeerium",
        year=2030,
        register_row=2,
        state=PairingState.BACKGROUND,
        body="NäidisministeeriumMeie 10.01.2030 nr 4/2 Arvamus",
    )


def _apply(tmp_path, *, write=True, **kw):
    return postipoiss.apply_corrections(
        write=write, corrections=load_corrections(_corrections(tmp_path, **kw))
    )


def test_the_overwritten_row_becomes_the_letter_its_file_is(tmp_path):
    letter = _overwritten_row()
    _letter("V2031-0025", sha=WRONG_SHA)
    _letter("V2031-0027", sha=WRONG_SHA)
    rebuild_archive_index(force=True)

    report = _apply(tmp_path)

    letter.refresh_from_db()
    assert report.renamed == [f"{OLD_ID} -> {NEW_ID}"]
    assert letter.kirja_id == NEW_ID
    assert letter.recipient == "Näidisministeerium"
    assert letter.title == "Arvamus näidisseaduse eelnõu kohta"
    assert str(letter.letter_date) == "2030-01-10"
    assert letter.registered_on is None
    assert letter.files.count() == 1
    pairing = letter.pairing
    assert pairing.suggested_reference == ""
    assert pairing.state == PairingState.BACKGROUND
    assert "parandatud" in pairing.note
    row = OpinionArchiveSearchDocument.objects.get(binary__sha256="3" * 64)
    assert row.title == "Arvamus näidisseaduse eelnõu kohta"
    assert row.recipient == "Näidisministeerium"


def test_a_second_run_changes_nothing(tmp_path):
    _overwritten_row()
    _apply(tmp_path)

    again = _apply(tmp_path)

    assert again.renamed == []
    assert NEW_ID in again.already_done


def test_a_wrong_file_leaves_the_letter_and_stays_with_its_own(tmp_path):
    owner = _letter(
        "V2031-0025", sha=WRONG_SHA, state=PairingState.APPLIED, matter=factories.MatterFactory()
    )
    wrong = _letter("V2031-0027", sha=WRONG_SHA, body="kirja 4/25 tekst")

    report = _apply(tmp_path)

    wrong.refresh_from_db()
    assert any(item.startswith("V2031-0027") for item in report.files_taken_off)
    assert wrong.files.count() == 0
    assert wrong.body == ""
    assert owner.files.count() == 1
    assert OpinionArchiveBinary.objects.filter(sha256=WRONG_SHA).exists()


def test_a_wrong_file_is_kept_where_its_own_letter_does_not_hold_it(tmp_path):
    _letter("V2031-0027", sha=WRONG_SHA)

    report = _apply(tmp_path)

    assert any(item.startswith("V2031-0027") for item in report.refused)
    assert PostipoissLetterFile.objects.filter(letter__kirja_id="V2031-0027").count() == 1


def test_nothing_is_changed_when_one_correction_is_refused(tmp_path):
    _overwritten_row()
    _letter("V2031-0027", sha=WRONG_SHA)

    with pytest.raises(CommandError):
        call_command(
            "postipoiss_import", "corrections", "--corrections", str(_corrections(tmp_path))
        )

    assert PostipoissLetter.objects.filter(kirja_id=OLD_ID).exists()


def test_a_dry_run_writes_nothing(tmp_path):
    _overwritten_row()

    call_command(
        "postipoiss_import",
        "corrections",
        "--dry-run",
        "--corrections",
        str(_corrections(tmp_path)),
    )

    assert PostipoissLetter.objects.filter(kirja_id=OLD_ID).exists()


def test_the_command_needs_a_corrections_file():
    with pytest.raises(CommandError):
        call_command("postipoiss_import", "corrections", "--dry-run")


def test_a_malformed_corrections_file_is_an_error_not_an_empty_list(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(
        '{"wrong_files": [{"kirja_id": "V2031-0027", "sha256": "x", "belongs_to": "V2031-0025"}]}'
    )

    with refused("Postipoisi paranduste failis on puudulik rida."):
        load_corrections(path)


def test_a_letter_applied_to_a_teema_is_never_corrected_here(tmp_path):
    _letter("V2031-0025", sha=WRONG_SHA)
    _letter(
        "V2031-0027", sha=WRONG_SHA, state=PairingState.APPLIED, matter=factories.MatterFactory()
    )

    report = _apply(tmp_path, write=False)

    assert any("seotud teemaga" in item for item in report.refused)


def _package(tmp_path, letters, blobs):
    root = tmp_path / "pkg"
    (root / "files").mkdir(parents=True)
    for blob in blobs:
        (root / "files" / hashlib.sha256(blob).hexdigest()).write_bytes(blob)
    body = json.dumps({"letters": letters}, ensure_ascii=False).encode("utf-8")
    (root / postipoiss.MANIFEST).write_bytes(body)
    return postipoiss.read_package(root)


def test_a_later_package_does_not_bring_a_corrected_row_or_file_back(tmp_path):
    blob = b"%PDF-1.4 kiri 4/70"
    sha = hashlib.sha256(blob).hexdigest()
    corrections = load_corrections(
        _corrections(tmp_path, wrong=(("V2031-0069", sha, "V2031-0070"),))
    )
    _letter("V2031-0069")
    package = _package(
        tmp_path,
        [
            {"kirja_id": OLD_ID, "title": "Teise kirja pealkiri", "year": 2030},
            {
                "kirja_id": "V2031-0069",
                "title": "Näidisseadus",
                "year": 2031,
                "files": [{"sha256": sha, "filename": "kiri.pdf"}],
            },
        ],
        [blob],
    )

    report = postipoiss.load(package, write=True, corrections=corrections)

    assert report.skipped_removed == 1
    assert not PostipoissLetter.objects.filter(kirja_id=OLD_ID).exists()
    assert PostipoissLetterFile.objects.filter(letter__kirja_id="V2031-0069").count() == 0


@pytest.mark.parametrize(
    ("kirja_id", "body", "flagged"),
    [
        ("V2031-0027", "Meie 02.02.2031 nr 4/25 Arvamus", True),
        ("V2031-0002 (in 2030 list, row 2)", "Meie 10.01.2030 nr 4/2", True),
        ("V2031-0281", "Meie 11.12.2028 nr 4/ 334 Arvamus", True),
        ("V2031-0003", "Meie 08.01.2030 nr 4/3 Arvamus", False),
        ("V2031-0128", "Meie 01.05.2031 nr 4/127 Arvamus", True),
        ("V2031-0002", "Meie 05.01.2031 nr 4/2 Arvamus", False),
        ("REG-PUUDUB-2030-008", "Meie 24.03.2001", False),
        ("V2031-0110", "Meie 01.04.2031 nr 4/11015191 Tallinn", False),
    ],
)
def test_a_heading_naming_another_letter_is_flagged(kirja_id, body, flagged):
    assert bool(postipoiss.number_mismatch(kirja_id, body)) is flagged
