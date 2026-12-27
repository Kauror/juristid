"""Two reminders on the desk that said more than there was to do (owner, 27.12.2026).

A withdrawn opinion asks for a look at its deadline, until a corrected one has gone
out. And the manager's «Vajab sekkumist» on a colleague's desk is the number of the
chip with the same words on the same page, and opens that chip's list.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from app.matters import my_work
from app.matters import work_items as wi
from app.matters.enums import ResponseDeadlineOutcome
from app.matters.response_deadlines import (
    change_response_deadline,
    ended_deadlines,
    resolve_response_deadline,
)
from app.submissions.enums import SubmissionStatus
from app.submissions.services import withdraw_submission
from app.workflow.enums import ActionKind, DatePrecision, DateSemantics
from app.workflow.services import set_next_action
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture
def send(capture_evidence):
    def _send(matter, days_ago, title="Koja arvamus"):
        version = capture_evidence(
            matter, b"%PDF-1.4 synthetic opinion", f"{title}.pdf", "application/pdf"
        )
        return factories.SubmissionFactory(
            matter=matter,
            title=title,
            status=SubmissionStatus.SENT,
            sent_at=timezone.now() - dt.timedelta(days=days_ago),
            final_version=version,
        )

    return _send


@pytest.fixture
def answered(specialist, send):
    """A Teema whose deadline was answered by an opinion sent five days ago."""
    matter = factories.MatterFactory(owner=specialist)
    deadline = timezone.localdate() - dt.timedelta(days=1)
    change_response_deadline(matter=matter, deadline=deadline, actor=specialist)
    matter.refresh_from_db()
    opinion = send(matter, 5)
    resolve_response_deadline(
        matter=matter,
        outcome=ResponseDeadlineOutcome.ANSWERED,
        actor=specialist,
        submission=opinion,
    )
    return matter, opinion


def _asks(matter, reader):
    """Whether the Teema and the work list ask for a look; they always agree."""
    (ended,) = ended_deadlines(matter, reader)
    listed = any(
        item.matter == matter and item.text == wi.WITHDRAWN_ANSWER_TEXT
        for item in wi.work_items(reader, responsible=reader)
    )
    assert ended.needs_review == listed
    return listed


def _withdraw(opinion, actor):
    withdraw_submission(submission=opinion, reason="Sünteetiline põhjus", actor=actor)


def test_the_reminder_ends_when_a_corrected_opinion_is_sent(specialist, answered, send):
    matter, opinion = answered
    _withdraw(opinion, specialist)
    assert _asks(matter, specialist)

    send(matter, 0, "Parandatud arvamus")

    assert not _asks(matter, specialist)


def test_no_reminder_when_the_corrected_opinion_went_out_first(specialist, answered, send):
    matter, opinion = answered
    send(matter, 1, "Parandatud arvamus")

    _withdraw(opinion, specialist)

    assert not _asks(matter, specialist)


def test_an_earlier_opinion_does_not_end_the_reminder(specialist, answered, send):
    matter, opinion = answered
    send(matter, 30, "Varasem arvamus")

    _withdraw(opinion, specialist)

    assert _asks(matter, specialist)


def test_the_reminder_returns_when_the_corrected_opinion_is_withdrawn_too(
    specialist, answered, send
):
    matter, opinion = answered
    corrected = send(matter, 0, "Parandatud arvamus")
    _withdraw(opinion, specialist)
    assert not _asks(matter, specialist)

    _withdraw(corrected, specialist)

    assert _asks(matter, specialist)


def test_an_opinion_on_another_teema_does_not_end_the_reminder(specialist, answered, send):
    matter, opinion = answered
    send(factories.MatterFactory(owner=specialist), 0)

    _withdraw(opinion, specialist)

    assert _asks(matter, specialist)


def test_the_managers_figure_is_the_chip_of_the_same_words(client, specialist, department_head):
    today = timezone.localdate()

    def late_step(owner, title):
        matter = factories.MatterFactory(owner=owner, title=title)
        set_next_action(
            matter=matter,
            text="Sünteetiline samm",
            kind=ActionKind.DO,
            date_semantics=DateSemantics.DEADLINE,
            target_date=today - dt.timedelta(days=3),
            date_precision=DatePrecision.EXACT,
            responsible=specialist,
            actor=specialist,
        )

    late_step(specialist, "Hiljaks jäänud")
    # Neither is on the chip: one has no step, the other is a colleague's Teema.
    factories.MatterFactory(owner=specialist, title="Ilma sammuta")
    late_step(factories.UserFactory(), "Kolleegi teema")

    page = my_work.build_my_work(department_head, today, subject=specialist)
    figure = next(row for row in page.quick if row.label == "Vajab sekkumist")
    assert figure.value == 1

    client.force_login(department_head)
    desk = reverse("matters:person_work", args=[specialist.pk])
    shown = client.get(desk + figure.url.split("#")[0])
    assert shown.status_code == 200
    portfolio = shown.context["work"].portfolio
    assert [row.matter.title for row in portfolio.rows] == ["Hiljaks jäänud"]
    assert f'id="{figure.url.split("#")[1]}"' in shown.content.decode()
