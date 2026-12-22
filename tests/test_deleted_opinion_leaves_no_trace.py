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
from app.documents.services import link_document_to_record
from app.matters import work_items as wi
from app.matters.enums import ResponseAnswerKind, ResponseDeadlineChange, ResponseDeadlineOutcome
from app.matters.models import MatterResponseDeadline
from app.matters.response_deadlines import (
    change_response_deadline,
    deadline_revision,
    ended_deadlines,
    resolve_response_deadline,
)
from app.matters.services import close_matter
from app.matters.workspace import add_matter_koda_opinion, check_opinion_follow_up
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


def _opinion(matter, author, *, files=("arvamus.pdf",), answers=False, **extra):
    """`+ Koja arvamus`, the ordinary door: the file and the opinion in one save."""
    return add_matter_koda_opinion(
        matter=matter,
        author=author,
        uploads=[_pdf(name) for name in files],
        recipients=[factories.OrganisationFactory()],
        sent_on=_day(0),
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
        matter=matter, disposition=Disposition.OTHER, actor=specialist, note="Sünteetiline"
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
