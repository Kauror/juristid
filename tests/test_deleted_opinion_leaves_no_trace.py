"""Deleting a sent opinion undoes what registering it did (docs/adr/0120, 22.12.2026).

The full UI test of 22 December: «Kustuta» took the opinion off the card, and the
deadline then read «vajab ülevaatamist» with «tagasi võetud arvamus», the file stayed
on Dokumendid and `Teema käik` kept «lisas dokumendi ja Kontrolli …».
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.documents.models import Document
from app.documents.services import add_evidence_version, link_document_to_record
from app.matters import work_items as wi
from app.matters.closure_services import close_matter
from app.matters.enums import ResponseAnswerKind, ResponseDeadlineChange, ResponseDeadlineOutcome
from app.matters.models import MatterResponseDeadline
from app.matters.response_deadlines import (
    change_response_deadline,
    deadline_revision,
    ended_deadlines,
    resolve_response_deadline,
)
from app.matters.workspace import add_matter_koda_opinion, check_opinion_follow_up
from app.reporting.opinions import opinion_facts
from app.submissions.enums import SubmissionStatus
from app.submissions.models import Submission
from app.submissions.services import (
    register_sent_opinion_on_open_matter,
    void_mistaken_registration,
)
from app.workflow.enums import ActionStatus, Disposition, FollowUpOutcome
from app.workflow.models import NextAction
from tests import factories

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("evidence_root")]


def _day(n: int) -> dt.date:
    return timezone.localdate() + dt.timedelta(days=n)


def _pdf(name: str) -> SimpleUploadedFile:
    return SimpleUploadedFile(
        name, b"%PDF-1.4 synthetic " + name.encode(), content_type="application/pdf"
    )


def _asked(owner, deadline):
    matter = factories.MatterFactory(owner=owner)
    change_response_deadline(matter=matter, deadline=deadline, actor=owner)
    matter.refresh_from_db()
    return matter


def _opinion(matter, author, *, files=("arvamus.pdf",), answers=False, sent_on=None, **extra):
    """`+ Koja arvamus`, the ordinary door: the file and the opinion in one save."""
    return add_matter_koda_opinion(
        matter=matter,
        author=author,
        uploads=[_pdf(name) for name in files],
        recipients=[factories.OrganisationFactory()],
        sent_on=sent_on or _day(0),
        answers_deadline=deadline_revision(matter) if answers else None,
        **extra,
    ).record


def _delete(client, opinion):
    response = client.post(
        reverse("submissions:void_registration", kwargs={"pk": opinion.pk}), {"tagasi": "teema"}
    )
    assert response.status_code == 302
    opinion.refresh_from_db()
    assert opinion.status == SubmissionStatus.REGISTERED_IN_ERROR


def _page(client, matter) -> str:
    return client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()


def test_the_page_reads_as_if_the_opinion_was_never_registered(signed_in, specialist):
    matter = _asked(specialist, _day(1))
    requested_at = matter.response_requested_at
    opinion = _opinion(matter, specialist, answers=True)
    assert "arvamus.pdf" in _page(signed_in, matter)

    _delete(signed_in, opinion)

    matter.refresh_from_db()
    assert matter.response_deadline == _day(1)
    assert matter.response_requested_at == requested_at
    assert not MatterResponseDeadline.objects.filter(matter=matter).exists()
    assert set(wi.response_obligations(specialist)) == {matter}
    body = _page(signed_in, matter)
    for trace in ("tagasi võetud", "võeti tagasi", "vajab ülevaatamist", "arvamus.pdf"):
        assert trace not in body
    assert "Kontrolli, kas adressaa" not in body
    assert not Document.objects.visible_to(specialist).filter(matter=matter).exists()

    voided = ChangeEvent.objects.get(
        matter=matter, event_type=ChangeEventType.SUBMISSION_REGISTRATION_VOIDED
    )
    assert voided.payload["deadlines"] == [{"deadline": _day(1).isoformat(), "became": "CURRENT"}]
    assert len(voided.payload["files_removed"]) == 1


def test_a_deadline_a_later_request_followed_is_not_brought_back(signed_in, specialist):
    matter = _asked(specialist, _day(1))
    opinion = _opinion(matter, specialist, answers=True)
    matter.refresh_from_db()
    change_response_deadline(matter=matter, deadline=_day(20), actor=specialist)

    _delete(signed_in, opinion)

    matter.refresh_from_db()
    assert matter.response_deadline == _day(20)
    (ended,) = ended_deadlines(matter, specialist)
    assert ended.outcome == ResponseDeadlineOutcome.SUPERSEDED
    assert ended.submission is None and not ended.needs_review


def test_a_replaced_deadline_stays_replaced(signed_in, specialist):
    matter = _asked(specialist, _day(1))
    opinion = _opinion(matter, specialist)
    change_response_deadline(
        matter=matter,
        deadline=_day(9),
        actor=specialist,
        change=ResponseDeadlineChange.REPLACED,
        previous_outcome=ResponseDeadlineOutcome.ANSWERED,
        previous_submission=opinion,
    )

    _delete(signed_in, opinion)

    (ended,) = ended_deadlines(matter, specialist)
    assert ended.outcome == ResponseDeadlineOutcome.SUPERSEDED
    matter.refresh_from_db()
    assert matter.response_deadline == _day(9)


def test_a_closed_teema_stays_closed_with_nothing_owed(signed_in, specialist):
    matter = _asked(specialist, _day(1))
    opinion = _opinion(matter, specialist, answers=True)
    matter.refresh_from_db()
    close_matter(
        matter=matter,
        disposition=Disposition.OTHER,
        actor=specialist,
        reason="Sünteetiline",
        follow_ups_confirmed=True,
    )

    _delete(signed_in, opinion)

    matter.refresh_from_db()
    assert not matter.is_open and matter.response_deadline is None
    (ended,) = ended_deadlines(matter, specialist)
    assert ended.outcome == ResponseDeadlineOutcome.CLOSED and ended.submission is None
    assert not Document.objects.visible_to(specialist).filter(matter=matter).exists()


def test_the_persons_own_words_stay_and_the_opinion_is_not_named(signed_in, specialist):
    matter = _asked(specialist, _day(1))
    opinion = _opinion(matter, specialist)
    resolve_response_deadline(
        matter=matter,
        outcome=ResponseDeadlineOutcome.ANSWERED,
        actor=specialist,
        submission=opinion,
        note="Vastasime ka koosolekul.",
    )

    _delete(signed_in, opinion)

    (ended,) = ended_deadlines(matter, specialist)
    assert ended.note == "Vastasime ka koosolekul."
    assert ended.submission is None
    assert not ended.needs_review and not ended.answer_withdrawn


def test_an_answer_recorded_before_the_opinion_stands_on_its_own_again(signed_in, specialist):
    matter = _asked(specialist, _day(0))
    answer = resolve_response_deadline(
        matter=matter,
        outcome=ResponseDeadlineOutcome.ANSWERED,
        actor=specialist,
        note="Saadeti e-kirjaga.",
        answered_on=_day(0),
        answer_kind=ResponseAnswerKind.WRITTEN,
    )
    opinion = _opinion(matter, specialist, answers_earlier=answer.pk)
    answer.refresh_from_db()
    assert answer.submission_id == opinion.pk

    _delete(signed_in, opinion)

    answer.refresh_from_db()
    assert answer.submission_id is None
    assert answer.outcome == ResponseDeadlineOutcome.ANSWERED
    assert answer.answer_kind == ResponseAnswerKind.WRITTEN


def test_every_file_of_the_save_goes(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    opinion = _opinion(matter, specialist, files=("kiri.pdf", "lisa.pdf"))
    assert Document.objects.visible_to(specialist).filter(matter=matter).count() == 2

    _delete(signed_in, opinion)

    assert not Document.objects.visible_to(specialist).filter(matter=matter).exists()
    # Removed, never destroyed.
    assert Document.objects.filter(matter=matter, removed_at__isnull=False).count() == 2
    opinion.refresh_from_db()
    assert opinion.final_version_id is not None


def test_a_file_already_on_the_teema_stays(signed_in, specialist, capture_evidence):
    matter = factories.MatterFactory(owner=specialist)
    version = capture_evidence(
        matter, b"%PDF-1.4 synthetic", "varem.pdf", "application/pdf", role="KODA_SUBMISSION_FINAL"
    )
    opinion = register_sent_opinion_on_open_matter(
        document=version.document,
        version=version,
        title="Arvamus",
        actor=specialist,
        recipients=[factories.OrganisationFactory()],
        sent_at=timezone.make_aware(dt.datetime.combine(_day(0), dt.time.min)),
        sent_at_precision="DATE",
    )

    _delete(signed_in, opinion)

    assert Document.objects.visible_to(specialist).filter(pk=version.document_id).exists()


def test_a_file_another_record_uses_stays(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    opinion = _opinion(matter, specialist)
    document = opinion.final_version.document
    entry = factories.EntryFactory(matter=matter, author=specialist)
    link_document_to_record(document=document, record=entry, actor=specialist)

    _delete(signed_in, opinion)

    assert Document.objects.visible_to(specialist).filter(pk=document.pk).exists()


def test_a_file_with_a_newer_version_stays(signed_in, specialist, other_specialist):
    """The later version is somebody's work after the opinion's own save."""
    matter = factories.MatterFactory(owner=specialist)
    opinion = _opinion(matter, specialist)
    document = opinion.final_version.document
    add_evidence_version(
        document=document,
        content=b"%PDF-1.4 synthetic newer",
        original_filename="uuem.pdf",
        mime_type="application/pdf",
        uploaded_by=other_specialist,
    )

    _delete(signed_in, opinion)

    assert Document.objects.visible_to(specialist).filter(pk=document.pk).exists()


def test_the_right_registration_becomes_the_answer_when_the_wrong_one_goes(signed_in, specialist):
    """A answers the deadline, A2 is registered correctly, A is deleted: nothing is owed."""
    matter = _asked(specialist, _day(1))
    wrong = _opinion(matter, specialist, answers=True)
    right = _opinion(matter, specialist, files=("oige.pdf",))

    _delete(signed_in, wrong)

    matter.refresh_from_db()
    assert matter.response_deadline is None
    row = MatterResponseDeadline.objects.get(matter=matter)
    assert row.submission_id == right.pk
    assert row.outcome == ResponseDeadlineOutcome.ANSWERED
    assert set(wi.response_obligations(specialist)) == set()
    assert len(opinion_facts(specialist)) == 1


def test_of_several_standing_opinions_the_first_sent_answers_and_none_is_counted_twice(
    signed_in, specialist
):
    matter = _asked(specialist, _day(1))
    wrong = _opinion(matter, specialist, answers=True)
    first = _opinion(matter, specialist, files=("b.pdf",))
    _opinion(matter, specialist, files=("c.pdf",))

    _delete(signed_in, wrong)

    assert MatterResponseDeadline.objects.get(matter=matter).submission_id == first.pk
    assert len(opinion_facts(specialist)) == 2


def test_an_opinion_sent_before_the_request_does_not_answer_it(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    _opinion(matter, specialist, files=("varasem.pdf",), sent_on=_day(-3))
    change_response_deadline(matter=matter, deadline=_day(1), actor=specialist)
    matter.refresh_from_db()
    wrong = _opinion(matter, specialist, answers=True)

    _delete(signed_in, wrong)

    matter.refresh_from_db()
    assert matter.response_deadline == _day(1)


def test_an_operators_correction_leaves_the_file(specialist):
    matter = factories.MatterFactory(owner=specialist)
    opinion = _opinion(matter, specialist)

    void_mistaken_registration(submission=opinion, actor=specialist, reason="Audit")

    assert Document.objects.visible_to(specialist).filter(matter=matter).exists()


def test_a_check_somebody_carried_out_stays_in_the_history(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    opinion = _opinion(matter, specialist)
    check = NextAction.objects.get(follow_up__submission=opinion)
    check_opinion_follow_up(
        matter=matter,
        author=specialist,
        action_id=check.pk,
        outcome=FollowUpOutcome.RESPONSE_RECEIVED,
        body="Ministeerium vastas telefonis.",
    )

    _delete(signed_in, opinion)

    check.refresh_from_db()
    assert check.status == ActionStatus.COMPLETED
    assert "Ministeerium vastas telefonis." in _page(signed_in, matter)
    assert Submission.objects.get(pk=opinion.pk).status == SubmissionStatus.REGISTERED_IN_ERROR
