"""A Postipoiss letter, the opinion it stands as, and the Teema both are on.

Invented letters only.
"""

from __future__ import annotations

import zipfile

import pytest
from django.urls import reverse

from app.documents.extraction.orchestrator import extract_document_version
from app.documents.models import Document
from app.documents.services import remove_document
from app.legacy_import import audit_corrections, opinion_links, postipoiss
from app.legacy_import.opinion_binary import OpinionArchiveBinary, OpinionArchiveMatterLink
from app.legacy_import.opinion_enums import ArchiveLinkBasis
from app.legacy_import.postipoiss_models import PairingBasis, PairingState, PostipoissPairing
from app.matters.closure_services import close_matter
from app.submissions.enums import SubmissionStatus
from app.submissions.models import Submission
from app.submissions.services import void_mistaken_registration
from tests import factories
from tests import synthetic_corpus as corpus
from tests.refusals import refused
from tests.test_left_out_attachments import ASICE, EML, message, package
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


# -- the letter's file under Dokumendid ---------------------------------------------------------


def _on_the_teema(matter):  # noqa: F811
    return set(Document.objects.filter(matter=matter, removed_at__isnull=True))


def test_a_letter_taken_back_takes_its_file_off_the_teema(applied, matter, specialist):  # noqa: F811
    document = applied.submission.final_version.document
    close_matter(matter=matter, disposition="COMPLETED", actor=specialist)
    _void(applied, specialist)
    assert _on_the_teema(matter) == {document}

    postipoiss.reopen(applied, actor=specialist)

    assert _on_the_teema(matter) == set()
    assert document.versions.count() == 1  # the row and the bytes stay

    # Tied to the same Teema again, it gets a file that opens.
    postipoiss.choose(applied, actor=specialist, reference="2014_85")
    assert len(_on_the_teema(matter)) == 1


def _another_letter_with_the_file(applied, matter, specialist):  # noqa: F811
    from app.legacy_import.postipoiss_models import PostipoissLetter

    letter = PostipoissLetter.objects.get()
    file = letter.files.get()
    for row in (letter, file):
        row.pk = None
        row._state.adding = True
    letter.kirja_id = "V2014-0099"
    letter.save()
    file.letter = letter
    file.save()
    PostipoissPairing.objects.create(
        letter=letter, state=PairingState.APPLIED, matter=matter, tier=applied.tier
    )


def _another_opinion_on_it(applied, matter, specialist):  # noqa: F811
    factories.SubmissionFactory(
        matter=matter,
        status=SubmissionStatus.SENT,
        sent_at=applied.submission.sent_at,
        final_version=applied.submission.final_version,
    )


def _a_link_to_a_record(applied, matter, specialist):  # noqa: F811
    from app.documents.links import DocumentLink

    entry = factories.EntryFactory(matter=matter)
    DocumentLink.objects.create(
        document=applied.submission.final_version.document, entry=entry, created_by=specialist
    )


def _a_persons_own_upload(applied, matter, specialist):  # noqa: F811
    from app.documents.models import DocumentVersion

    DocumentVersion.objects.filter(pk=applied.submission.final_version_id).update(
        source_identifier=""
    )


@pytest.mark.parametrize(
    "held_by",
    [
        _another_letter_with_the_file,
        _another_opinion_on_it,
        _a_link_to_a_record,
        _a_persons_own_upload,
    ],
)
def test_a_file_something_else_uses_stays(applied, matter, specialist, held_by):  # noqa: F811
    document = applied.submission.final_version.document
    held_by(applied, matter, specialist)
    _void(applied, specialist)

    postipoiss.reopen(applied, actor=specialist)

    assert document in _on_the_teema(matter)


@pytest.mark.parametrize("carried_twice", [False, True])
def test_a_letter_filed_as_a_signed_container_takes_the_letter_inside_it_along(
    tmp_path,
    matter,  # noqa: F811
    specialist,
    capture_evidence,
    carried_twice,
):
    letter = corpus.government_pdf()
    signed = package({"mimetype": ASICE.encode(), "kiri.pdf": letter}, method=zipfile.ZIP_STORED)
    row = _letter(ID, reference="2014_85", tier="B", files=(signed,))
    row["files"][0]["filename"] = "arvamus.asice"
    postipoiss.load(_package(tmp_path, [row], blobs=(signed,)), write=True)
    pairing = PostipoissPairing.objects.get()
    postipoiss.accept(pairing, actor=specialist)
    pairing.refresh_from_db()
    extract_document_version(pairing.submission.final_version)
    inside = Document.objects.get(matter=matter, title="kiri.pdf")
    assert _on_the_teema(matter) == {pairing.submission.final_version.document, inside}
    kept = set()
    if carried_twice:
        mail = capture_evidence(matter, message({"kiri.pdf": letter}), "saabunud.eml", EML)
        extract_document_version(mail)
        kept = {mail.document, inside}
    _void(pairing, specialist)

    postipoiss.reopen(pairing, actor=specialist)

    assert _on_the_teema(matter) == kept


# -- references --------------------------------------------------------------------------------


def test_a_reference_that_is_no_number_is_refused_in_words(waiting, specialist):
    with refused("Teema viide on kujul aasta_number, näiteks 2014_85."):
        postipoiss.choose(waiting, actor=specialist, reference="2014_²")
    with refused("ei ole kujul aasta_number."):
        audit_corrections._matter("2014_²")
