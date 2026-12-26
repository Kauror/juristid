"""What «Arhiivikirjad» and «Võimalikud seosed» say about a letter that is an opinion.

Invented letters only.
"""

from __future__ import annotations

import re

import pytest
from django.urls import reverse

from app.legacy_import import postipoiss
from app.legacy_import.archive_views import _matter_by_reference, _served_filename
from app.legacy_import.opinion_binary import OpinionArchiveBinary
from app.legacy_import.opinion_search import ArchiveFilters, archive_counts, search_archive
from app.legacy_import.postipoiss_models import PostipoissPairing
from app.matters.models import Matter
from app.related_materials import engine
from app.submissions.services import void_mistaken_registration
from tests import factories
from tests.test_postipoiss import PDF, _letter, _package, matter  # noqa: F401

pytestmark = pytest.mark.django_db

ID = "V2014-0085"


@pytest.fixture
def waiting(tmp_path, matter):  # noqa: F811
    postipoiss.load(_package(tmp_path, [_letter(ID, reference="2014_85", tier="B")]), write=True)
    return PostipoissPairing.objects.get(letter__kirja_id=ID)


@pytest.fixture
def applied(waiting, specialist):
    postipoiss.accept(waiting, actor=specialist)
    waiting.refresh_from_db()
    return waiting


def _void(pairing, actor):
    void_mistaken_registration(submission=pairing.submission, actor=actor)
    pairing.refresh_from_db()


def test_juristids_own_number_names_a_teema_too(department_head):
    own = factories.MatterFactory(reference_year=None, reference_number=None)
    Matter.objects.filter(pk=own.pk).update(native_reference_year=2026, native_reference_number=1)
    assert postipoiss.matter_by_reference(department_head, "J-2026-001") == own
    # And in the archive letter's own form.
    assert _matter_by_reference(Matter.objects.all(), "J-2026-001") == own


# -- «Arhiivikirjad» ---------------------------------------------------------------------------


def test_the_archive_counts_a_letter_that_is_an_opinion(client, applied, specialist):
    assert archive_counts(specialist)["with_submission"] == 1
    client.force_login(specialist)
    body = client.get(reverse("legacy_import:opinion_archive_browse")).content.decode()
    assert re.search(r"reviewstate--applied\">Arvamus<", body)

    _void(applied, specialist)
    assert archive_counts(specialist)["with_submission"] == 0


def test_a_letter_with_no_date_comes_after_the_dated_ones(tmp_path, specialist):
    undated, dated = b"%PDF-1.4\n% undated\n", b"%PDF-1.4\n% dated\n"
    letters = [
        _letter("V2014-0001", files=(undated,), letter_date=None),
        _letter("V2014-0002", files=(dated,)),
    ]
    postipoiss.load(_package(tmp_path, letters, blobs=(undated, dated)), write=True)
    rows = list(search_archive(user=specialist, filters=ArchiveFilters()))
    assert [row.document_date is None for row in rows] == [False, True]


def test_the_archive_list_reads_no_whole_letter(client, applied, specialist):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    client.force_login(specialist)
    with CaptureQueriesContext(connection) as asked:
        client.get(reverse("legacy_import:opinion_archive_browse"))
    listed = [
        q["sql"]
        for q in asked
        if 'FROM "legacy_import_opinionarchivesearchdocument"' in q["sql"] and "LIMIT" in q["sql"]
    ]
    assert listed and not any('"body_text"' in sql for sql in listed)


# -- «Võimalikud seosed» -----------------------------------------------------------------------


def test_a_letter_that_is_an_opinion_is_offered_once(applied, specialist):
    subject = factories.MatterFactory(title=applied.letter.title)
    profile = engine.build_profile(subject, specialist)
    assert not engine._archive_rows(profile, specialist).exists()

    _void(applied, specialist)
    assert engine._archive_rows(profile, specialist).exists()


# -- «Ava kiri» --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mime_type", "filename", "suffix"),
    [
        ("application/vnd.etsi.asic-e+zip", "", ".asice"),
        ("application/octet-stream", "kiri.bdoc", ".bdoc"),
        ("application/pdf", "kiri.pdf", ".pdf"),
        ("application/octet-stream", "", ".pdf"),
    ],
)
def test_a_letter_is_saved_under_a_name_that_opens(waiting, mime_type, filename, suffix):
    binary = OpinionArchiveBinary.objects.get()
    OpinionArchiveBinary.objects.filter(pk=binary.pk).update(mime_type=mime_type)
    binary.postipoiss_files.update(filename=filename or "kiri")
    binary.refresh_from_db()
    assert _served_filename(binary).endswith(suffix)
