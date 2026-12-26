"""A Postipoiss letter, the opinion it stands as, and the Teema both are on.

Invented letters only.
"""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.documents.services import remove_document
from app.legacy_import import audit_corrections, opinion_links, postipoiss
from app.legacy_import.opinion_binary import OpinionArchiveBinary, OpinionArchiveMatterLink
from app.legacy_import.opinion_enums import ArchiveLinkBasis
from app.legacy_import.postipoiss_models import PairingBasis, PairingState, PostipoissPairing
from app.submissions.enums import SubmissionStatus
from app.submissions.models import Submission
from app.submissions.services import void_mistaken_registration
from tests import factories
from tests.refusals import refused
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


# -- the completion step -----------------------------------------------------------------------


def test_completing_letters_leaves_a_cancelled_opinion_cancelled(applied, specialist):
    submission = applied.submission
    void_mistaken_registration(submission=submission, actor=specialist, reason="Topelt.")
    audit_corrections._detach_letter(applied, how="keep", note="Audit", actor=specialist)

    report = postipoiss.complete_applied(write=True)

    applied.refresh_from_db()
    assert applied.submission is None
    assert (report.completed, len(report.skipped)) == (0, 1)
    assert list(Submission.objects.values_list("status", flat=True)) == [
        SubmissionStatus.REGISTERED_IN_ERROR
    ]


# -- the opinion's file ------------------------------------------------------------------------


def test_a_letter_whose_file_was_removed_from_the_teema_gets_one_that_opens(
    waiting,
    matter,  # noqa: F811
    specialist,
):
    old = postipoiss._final_version(
        matter, waiting.letter, waiting.letter.files.get(), specialist
    ).document
    remove_document(document=old, actor=specialist)

    postipoiss.accept(waiting, actor=specialist)

    waiting.refresh_from_db()
    version = waiting.submission.final_version
    assert version.document_id != old.pk and version.document.removed_at is None


# -- the automatic step and people -------------------------------------------------------------


def test_a_letter_a_person_put_back_is_not_linked_by_the_program(tmp_path, matter, specialist):  # noqa: F811
    postipoiss.load(_package(tmp_path, [_letter(ID, reference="2014_85", tier="A")]), write=True)
    pairing = PostipoissPairing.objects.get()
    postipoiss.leave_as_background(pairing, actor=specialist)
    postipoiss.reopen(pairing, actor=specialist)

    assert postipoiss.auto_apply(write=True).applied == 0
    pairing.refresh_from_db()
    assert pairing.state == PairingState.PENDING


def test_a_letter_joined_by_the_program_is_not_called_reviewed(tmp_path, matter):  # noqa: F811
    second = b"%PDF-1.4\n% second\n"
    postipoiss.load(
        _package(
            tmp_path,
            [
                _letter(ID, reference="2014_85", tier="A"),
                _letter("V2014-0086", reference="2014_85", tier="A", files=(second,)),
            ],
            blobs=(PDF, second),
        ),
        write=True,
    )
    assert postipoiss.auto_apply(write=True).joined_existing == 1
    assert set(OpinionArchiveMatterLink.objects.values_list("basis", flat=True)) == {
        ArchiveLinkBasis.APPLIED_SUBMISSION
    }
    assert opinion_links.link_findings() == []


# -- moving a letter that was filed on the wrong Teema -----------------------------------------


def test_a_letter_moves_once_its_opinion_is_deleted(client, applied, matter, specialist):  # noqa: F811
    right = factories.MatterFactory(reference_year=2014, reference_number=90)
    client.force_login(specialist)
    page = reverse("haldus:letters") + "?olek=seotud"
    decide = reverse("haldus:letters_decide", kwargs={"pk": applied.pk})
    assert "Võta tagasi" not in client.get(page).content.decode()
    client.post(decide, {"otsus": "taasta"})
    applied.refresh_from_db()
    assert applied.state == PairingState.APPLIED

    _void(applied, specialist)
    assert "Võta tagasi" in client.get(page).content.decode()
    client.post(decide, {"otsus": "taasta"})
    applied.refresh_from_db()
    assert (applied.state, applied.matter, applied.submission) == (PairingState.PENDING, None, None)
    assert not OpinionArchiveMatterLink.objects.filter(matter=matter).exists()

    client.post(decide, {"otsus": "vali", "viide": "2014_90"})
    applied.refresh_from_db()
    assert (applied.matter, applied.basis) == (right, PairingBasis.CHOSEN)
    assert applied.submission.matter == right
    assert OpinionArchiveMatterLink.objects.get().matter == right


def test_the_link_under_a_sent_opinion_stays_after_a_person_confirms_it(
    applied,
    matter,  # noqa: F811
    department_head,
):
    binary = OpinionArchiveBinary.objects.get()
    opinion_links.link_matter(
        binary=binary, matter=matter, basis=ArchiveLinkBasis.REVIEWED, actor=department_head
    )
    with pytest.raises(opinion_links.LinkRefused):
        opinion_links.unlink_matter(binary=binary, matter=matter, actor=department_head)

    _void(applied, department_head)
    opinion_links.unlink_matter(binary=binary, matter=matter, actor=department_head)
    assert not OpinionArchiveMatterLink.objects.exists()


def test_a_corrected_letter_leaves_no_link_behind_whatever_its_note(
    applied,
    matter,  # noqa: F811
    department_head,
):
    factories.MatterFactory(reference_year=2014, reference_number=90)
    OpinionArchiveMatterLink.objects.update(note="Oma märkus")
    audit_corrections._move(
        {"kirja_id": ID, "to": "2014_90", "reason": "Vale teema."},
        department_head,
        audit_corrections.AuditCorrectionReport(),
    )
    assert OpinionArchiveMatterLink.objects.get().matter.reference_number == 90


# -- references --------------------------------------------------------------------------------


def test_a_reference_that_is_no_number_is_refused_in_words(waiting, specialist):
    with refused("Teema viide on kujul aasta_number, näiteks 2014_85."):
        postipoiss.choose(waiting, actor=specialist, reference="2014_²")
    with refused("ei ole kujul aasta_number."):
        audit_corrections._matter("2014_²")
