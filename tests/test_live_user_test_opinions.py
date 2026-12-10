"""Live user test 10.12.2026, PR 1: an opinion's state is told the same way everywhere.

L-142 a late answer says how late; the deadline box is ticked when drawn.
L-145 Tegevused names who registered the opinion.
L-257 a withdrawn opinion does not read as standing on the timeline,
      in Viimased tegevused or in the side panel.
L-155 Otsing marks a withdrawn opinion.
L-170 the delete page says which final opinions were withdrawn.
L-230 «Viimati saadetud» reads sends that are not documents.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.utils import timezone

from app.legacy_import.current_state import (
    CurrentRegisterState,
    OpinionSentState,
    RegisterCurrency,
)
from app.matters.deletion import plan_matter_deletion
from app.matters.enums import ResponseDeadlineOutcome
from app.matters.recent_activity import _submission_detail
from app.matters.register_columns import _later_sends
from app.matters.response_deadlines import (
    change_response_deadline,
    ended_deadlines,
    resolve_response_deadline,
)
from app.matters.timeline import submission_milestone
from app.search.indexing import rebuild_all
from app.search.services import search
from app.submissions.enums import SubmissionStatus
from app.submissions.services import withdraw_submission
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture
def send(capture_evidence):
    def _send(matter, *, title="Koja arvamus", sent_on=None, by=None):
        version = capture_evidence(
            matter, b"%PDF-1.4 synthetic opinion", f"{title}.pdf", "application/pdf"
        )
        when = timezone.now()
        if sent_on is not None:
            when = timezone.make_aware(dt.datetime.combine(sent_on, dt.time(12)))
        return factories.SubmissionFactory(
            matter=matter,
            title=title,
            status=SubmissionStatus.SENT,
            sent_at=when,
            sent_by=by,
            final_version=version,
        )

    return _send


def _answered(owner, send, *, deadline, sent_on):
    matter = factories.MatterFactory(owner=owner)
    change_response_deadline(matter=matter, deadline=deadline, actor=owner)
    matter.refresh_from_db()
    opinion = send(matter, sent_on=sent_on)
    resolve_response_deadline(
        matter=matter, outcome=ResponseDeadlineOutcome.ANSWERED, actor=owner, submission=opinion
    )
    matter.refresh_from_db()
    return matter, opinion


def test_a_late_answer_says_how_late(specialist, send):
    today = timezone.localdate()
    matter, _ = _answered(specialist, send, deadline=today - dt.timedelta(9), sent_on=today)

    (ended,) = ended_deadlines(matter, specialist)

    assert ended.late_by == 9
    assert not ended.answer_withdrawn


def test_an_answer_on_time_is_not_late(specialist, send):
    today = timezone.localdate()
    matter, _ = _answered(specialist, send, deadline=today, sent_on=today - dt.timedelta(1))

    (ended,) = ended_deadlines(matter, specialist)

    assert ended.late_by == 0


def test_a_withdrawn_answer_is_marked_and_not_late(specialist, send):
    today = timezone.localdate()
    matter, opinion = _answered(specialist, send, deadline=today - dt.timedelta(9), sent_on=today)
    withdraw_submission(submission=opinion, reason="Sünteetiline", actor=specialist)

    (ended,) = ended_deadlines(matter, specialist)

    assert ended.answer_withdrawn and ended.needs_review
    assert ended.late_by == 0


def test_the_timeline_names_the_registrar_and_marks_a_withdrawal(specialist, send):
    matter = factories.MatterFactory(owner=specialist)
    opinion = send(matter, by=specialist)

    assert f"registreeris {specialist.display_name}" in submission_milestone(opinion).sub

    withdraw_submission(submission=opinion, reason="Sünteetiline", actor=specialist)
    opinion.refresh_from_db()

    assert submission_milestone(opinion).sub.startswith("hiljem tagasi võetud")
    assert _submission_detail(opinion).endswith("(tagasi võetud)")


def test_search_marks_a_withdrawn_opinion(specialist, send):
    matter = factories.MatterFactory(owner=specialist)
    opinion = send(matter, title="Hiline-arvamus-QA")
    withdraw_submission(submission=opinion, reason="Sünteetiline", actor=specialist)
    rebuild_all()

    rows = [row for row in search(query="Hiline-arvamus-QA", user=specialist) if row.submission_id]

    assert rows
    assert all(row.source_title.endswith("· tagasi võetud") for row in rows)


def test_the_delete_page_counts_withdrawn_final_opinions(specialist, send):
    matter = factories.MatterFactory(owner=specialist)
    opinion = send(matter)
    send(matter, title="Teine")
    withdraw_submission(submission=opinion, reason="Sünteetiline", actor=specialist)

    plan = plan_matter_deletion(matter)

    assert (plan.sent_opinions, plan.withdrawn_opinions) == (2, 1)


def test_last_sent_reads_the_register_date(specialist):
    matter = factories.MatterFactory(owner=specialist)
    day = dt.date(2026, 11, 20)
    reference = factories.MatterSourceReferenceFactory(matter=matter)
    CurrentRegisterState.objects.create(
        matter=matter,
        source_reference=reference,
        source_snapshot_sha256="1" * 64,
        source_sheet="2026",
        source_row_number=reference.source_row_number,
        currency=RegisterCurrency.CURRENT,
        opinion_sent_recorded=True,
        opinion_sent_state=OpinionSentState.DATE,
        opinion_sent_date=day,
        observed_at=timezone.now(),
    )
    last: dict = {}

    _later_sends(last, [matter.pk])

    assert last == {matter.pk: day}
