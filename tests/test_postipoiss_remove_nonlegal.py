"""Deleting Postipoiss letters that are not legal work (owner, 9.12.2026; ADR 0216 §9)."""

from __future__ import annotations

import hashlib
import json

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from app.legacy_import import postipoiss
from app.legacy_import.opinion_binary import OpinionArchiveBinary, OpinionArchiveMatterLink
from app.legacy_import.opinion_enums import ArchiveLinkBasis
from app.legacy_import.opinion_search import rebuild_archive_index
from app.legacy_import.opinion_search_models import OpinionArchiveSearchDocument
from app.legacy_import.postipoiss_models import (
    PairingState,
    PairingTier,
    PostipoissLetter,
    PostipoissLetterFile,
    PostipoissPairing,
)
from app.legacy_import.postipoiss_removed import REMOVED_KIRJA_IDS
from tests import factories

pytestmark = pytest.mark.django_db


def _letter(kirja_id: str, title: str, *, sha: str | None = None, storage=None):
    letter = PostipoissLetter.objects.create(
        kirja_id=kirja_id,
        year=2026,
        title=title,
        recipient="Iraagi saatkond Helsingis",
        package_sha256="0" * 64,
    )
    PostipoissPairing.objects.create(
        letter=letter, tier=PairingTier.F, state=PairingState.BACKGROUND
    )
    if sha:
        key = f"opinion-archive/{sha[:2]}/{sha[2:4]}/{sha}"
        if storage is not None:
            from django.core.files.base import ContentFile

            storage.save(key, ContentFile(b"%PDF-1.4 kinnitus"))
        binary = OpinionArchiveBinary.objects.create(
            sha256=sha,
            size_bytes=17,
            mime_type="application/pdf",
            storage_key=key,
            source_archive_sha256="p" * 64,
            materialized_at=timezone.now(),
        )
        PostipoissLetterFile.objects.create(letter=letter, binary=binary, filename="k.pdf")
    return letter


@pytest.fixture
def storage(evidence_root):
    from app.documents.services import evidence_storage

    return evidence_storage()


def test_a_removed_letter_takes_its_file_bytes_and_search_row(storage):
    _letter("V2026-row0210", "Kinnituskiri", sha="a" * 64, storage=storage)
    rebuild_archive_index(force=True)
    key = OpinionArchiveBinary.objects.get().storage_key
    assert OpinionArchiveSearchDocument.objects.count() == 1

    report = postipoiss.remove_letters(["V2026-row0210"], write=True)

    assert len(report.letters_removed) == 1
    assert report.bytes_removed == 1
    assert not PostipoissLetter.objects.exists()
    assert not PostipoissPairing.objects.exists()
    assert not PostipoissLetterFile.objects.exists()
    assert not OpinionArchiveBinary.objects.exists()
    assert not OpinionArchiveSearchDocument.objects.exists()
    assert not storage.exists(key)


def test_a_dry_run_removes_nothing(storage):
    _letter("V2026-row0210", "Kinnituskiri", sha="a" * 64, storage=storage)
    key = OpinionArchiveBinary.objects.get().storage_key

    report = postipoiss.remove_letters(["V2026-row0210"], write=False)

    assert len(report.letters_removed) == 1
    assert PostipoissLetter.objects.count() == 1
    assert OpinionArchiveBinary.objects.count() == 1
    assert storage.exists(key)


def test_a_letter_tied_to_a_teema_stops_the_whole_list():
    _letter("V2026-0209", "Kinnituskiri")
    tied = _letter("V2026-0216", "Liikmelisuse tõend eng", sha="b" * 64)
    matter = factories.MatterFactory()
    OpinionArchiveMatterLink.objects.create(
        binary=tied.files.get().binary,
        matter=matter,
        basis=ArchiveLinkBasis.REVIEWED,
        linked_at=timezone.now(),
    )

    report = postipoiss.remove_letters(["V2026-0209", "V2026-0216"], write=True)

    assert report.refused == ["V2026-0216: fail on teemaga seotud"]
    assert report.letters_removed == []
    assert PostipoissLetter.objects.count() == 2


def test_an_applied_letter_is_refused():
    letter = _letter("V2026-0214", "ATA järelpäring")
    matter = factories.MatterFactory()
    PostipoissPairing.objects.filter(letter=letter).update(
        state=PairingState.APPLIED, matter=matter
    )

    report = postipoiss.remove_letters(["V2026-0214"], write=True)

    assert report.refused == ["V2026-0214: kiri on teemaga seotud"]
    assert PostipoissLetter.objects.count() == 1


def test_a_number_not_in_the_reviewed_list_stops_the_list():
    """Removing an unlisted number would let the next package bring it back."""
    _letter("V2026-0209", "Kinnituskiri")
    _letter("V2099-0001", "Kinnituskiri")

    report = postipoiss.remove_letters(["V2026-0209", "V2099-0001"], write=True)

    assert report.not_listed == ["V2099-0001"]
    assert PostipoissLetter.objects.count() == 2


#: The owner had these brought back on 2.1.2027: lobbying, not administration.
BROUGHT_BACK = frozenset(
    {
        "V2009-0022",
        "V2010-0143",
        "V2010-0197",
        "V2012-0153",
        "V2014-0306",
        "V2015-0090",
        "V2015-0190",
        "V2017-0043",
        "V2017-0118",
        "V2018-0070",
        "V2019-0154",
        "V2019-0156",
        "V2019-0278",
        "V2020-row0117",
        "V2020-row0147",
        "V2021-0171",
        "V2022-0066",
        "V2022-0241",
        "V2023-0126",
        "V2023-0129",
        "V2024-0055",
        "V2024-0078",
        "V2025-0108",
        "V2026-0061",
    }
)


def test_the_reviewed_list_is_the_owners_59_and_72_less_the_24_brought_back():
    assert len(BROUGHT_BACK) == 24
    assert len(REMOVED_KIRJA_IDS) == 59 + 72 - 24
    assert not BROUGHT_BACK & REMOVED_KIRJA_IDS
    assert "V2015-0020" not in REMOVED_KIRJA_IDS  # an opinion that mentions ATA
    assert {"V2026-row0210", "V2026-0209", "V2026-0216", "V2026-0214"} <= REMOVED_KIRJA_IDS


def test_a_second_run_is_a_no_op():
    _letter("V2026-0209", "Kinnituskiri")
    postipoiss.remove_letters(["V2026-0209"], write=True)

    again = postipoiss.remove_letters(["V2026-0209"], write=True)

    assert again.already_removed == ["V2026-0209"]
    assert again.letters_removed == []


def test_the_command_refuses_and_says_so(tmp_path, settings):
    settings.REAL_DATA_ALLOWED = True
    _letter("V2026-0209", "Kinnituskiri")
    listing = tmp_path / "ids.txt"
    listing.write_text("V2026-0209\nV2099-0001\n", encoding="utf-8")

    with pytest.raises(CommandError, match="Midagi ei eemaldatud"):
        call_command("postipoiss_import", "remove-list", "--kirja-ids", str(listing))
    assert PostipoissLetter.objects.count() == 1


@pytest.mark.parametrize(
    ("title", "service"),
    [
        ("Kinnituskiri", True),
        ("Letter of Confirmation No. 210", True),
        ("Liikmelisuse tõend eng", True),
        ("ATA järelpäring", True),
        ("Atanstaat", False),
        ("Arvamuse esitamine … 20.2 ATA Carnet", False),
        ("Pöördumine seoses sertifikaatide riigilõivuga", False),
        ("Käibemaksuseaduse muutmise seaduse eelnõu", False),
    ],
)
def test_service_letters_are_recognised_by_the_start_of_the_title(title, service):
    assert postipoiss.is_service_letter(title) is service


def _package(tmp_path, letters):
    root = tmp_path / "pkg"
    (root / "files").mkdir(parents=True)
    manifest = {"letters": letters}
    body = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    (root / postipoiss.MANIFEST).write_bytes(body)
    return root, hashlib.sha256(body).hexdigest()


def test_a_later_package_skips_removed_numbers_and_new_service_letters(tmp_path):
    letters = [
        {"kirja_id": "V2026-0209", "title": "Kinnituskiri", "year": 2026},
        {"kirja_id": "V2026-0400", "title": "Kinnituskiri", "year": 2026},
        {"kirja_id": "V2026-0401", "title": "Jäätmeseaduse eelnõu", "year": 2026},
    ]
    root, _ = _package(tmp_path, letters)
    package = postipoiss.read_package(root)

    report = postipoiss.load(package, write=True)

    assert report.skipped_removed == 1
    assert [item.split()[0] for item in report.skipped_service] == ["V2026-0400"]
    assert list(PostipoissLetter.objects.values_list("kirja_id", flat=True)) == ["V2026-0401"]


def test_a_letter_brought_back_is_loaded_again_and_can_no_longer_be_removed(tmp_path):
    row = {"kirja_id": "V2018-0070", "title": "Arvamus", "year": 2018}
    root, _ = _package(tmp_path, [row])

    report = postipoiss.load(postipoiss.read_package(root), write=True)

    assert report.skipped_removed == 0
    assert PostipoissLetter.objects.get().kirja_id == "V2018-0070"
    assert postipoiss.remove_letters(["V2018-0070"], write=True).not_listed == ["V2018-0070"]
    assert PostipoissLetter.objects.count() == 1
