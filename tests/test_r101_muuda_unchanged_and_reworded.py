"""r101 J-14 (audit r99 FUNA-02): an unchanged «Muuda» writes nothing; rewording keeps notices.

Every day is fixed; nothing reads the wall clock for a decision the assertions
depend on.

* A `Muuda` save that changes nothing writes nothing: no superseded row, no
  `NEXT_ACTION_SET`, so the week's records gain no «Asendatud».
* A `Muuda` that changes only the words keeps the deadline's notices with their
  read state; a moved day or another person is notified anew, as before.
  ADR 0235 §3's classification of a rewording (*Asendatud*) is unchanged.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.urls import reverse

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.matters import workspace
from app.matters.week_overview import SUPERSEDED, classify_ended
from app.notifications.deadlines import reconcile_deadline_notifications
from app.notifications.inbox import deadline_rows, live_deadline_rows
from app.notifications.models import DeadlineNotification
from app.workflow.enums import ActionStatus
from app.workflow.models import NextAction
from app.workflow.services import set_next_action_for_new_work
from tests import factories
from tests.refusals import refused

#: A Wednesday. The step is due on Saturday, three days on.
TODAY = date(2026, 12, 2)
DUE = TODAY + timedelta(days=3)


def _unread(user) -> list[DeadlineNotification]:
    """The rows the inbox lists as new (`deadline_rows` lists unread rows only)."""
    return list(deadline_rows(user, TODAY))


def _step(matter, actor, text="Saada arvamus ministeeriumile", day=DUE):
    return set_next_action_for_new_work(matter=matter, text=text, target_date=day, actor=actor)


def _read_everything(user) -> None:
    rows = list(deadline_rows(user, TODAY))
    assert rows, "the scenario needs a delivered notice to read"
    DeadlineNotification.objects.filter(pk__in=[row.pk for row in rows]).update(
        read_at=rows[0].created_at
    )


# ---------------------------------------------------------------------------
# FUNA-02 — a save that changes nothing writes nothing
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_an_unchanged_muuda_writes_no_row_and_no_event(specialist):
    matter = factories.MatterFactory(owner=specialist)
    step = _step(matter, specialist)
    events = ChangeEvent.objects.filter(
        matter=matter, event_type=ChangeEventType.NEXT_ACTION_SET
    ).count()

    answered = workspace.change_current_action(
        matter=matter,
        actor=specialist,
        action_id=step.pk,
        text="  Saada arvamus ministeeriumile ",
        kind=step.kind,
        date_semantics=step.date_semantics,
        target_date=DUE,
        date_precision=step.date_precision,
        responsible=specialist,
    )

    assert answered.pk == step.pk
    assert list(NextAction.objects.filter(matter=matter).values_list("pk", "status")) == [
        (step.pk, ActionStatus.OPEN)
    ]
    assert (
        ChangeEvent.objects.filter(
            matter=matter, event_type=ChangeEventType.NEXT_ACTION_SET
        ).count()
        == events
    )


@pytest.mark.django_db
def test_an_unchanged_muuda_through_the_page_records_no_replacement(specialist, client):
    """The form path: the same words and day posted again — nothing «Asendatud»."""
    matter = factories.MatterFactory(owner=specialist)
    step = _step(matter, specialist)
    client.force_login(specialist)
    response = client.post(
        reverse("matters:set_action", kwargs={"pk": matter.pk}),
        {
            "action_id": str(step.pk),
            "text": step.text,
            "target_date": DUE.strftime("%d.%m.%Y"),
            "responsible": str(specialist.pk),
        },
        HTTP_HX_REQUEST="true",
    )

    assert response.status_code == 200
    assert not NextAction.objects.filter(matter=matter, status=ActionStatus.SUPERSEDED).exists()
    assert NextAction.objects.get(matter=matter, status=ActionStatus.OPEN).pk == step.pk


@pytest.mark.django_db
def test_a_changed_day_or_word_still_replaces_the_step(specialist):
    """Negative control: anything that changes is still written, as before."""
    matter = factories.MatterFactory(owner=specialist)
    step = _step(matter, specialist)

    moved = workspace.change_current_action(
        matter=matter,
        actor=specialist,
        action_id=step.pk,
        text=step.text,
        target_date=DUE + timedelta(days=7),
    )
    reworded = workspace.change_current_action(
        matter=matter,
        actor=specialist,
        action_id=moved.pk,
        text=step.text + ".",
        target_date=DUE + timedelta(days=7),
    )

    assert moved.pk != step.pk and reworded.pk != moved.pk
    step.refresh_from_db()
    assert step.status == ActionStatus.SUPERSEDED and step.replaced_by_id == moved.pk
    # A re-save on the same day is a replacement (ADR 0235 §3; since r104 FUNA-02 the text is
    # compared normalised, which this trailing «.» alone does not change).
    moved.refresh_from_db()
    assert classify_ended(moved) == SUPERSEDED


@pytest.mark.django_db
def test_a_muuda_naming_a_stale_step_is_refused_before_the_no_op_answer(specialist):
    from app.matters.workspace import STALE_ACTION_REFUSAL

    matter = factories.MatterFactory(owner=specialist)
    step = _step(matter, specialist)
    newer = workspace.change_current_action(
        matter=matter, actor=specialist, action_id=step.pk, text="Helista", target_date=DUE
    )

    with refused(STALE_ACTION_REFUSAL):
        workspace.change_current_action(
            matter=matter, actor=specialist, action_id=step.pk, text=step.text, target_date=DUE
        )
    assert NextAction.objects.get(matter=matter, status=ActionStatus.OPEN).pk == newer.pk


# ---------------------------------------------------------------------------
# FUNA-02 — a rewording that keeps the day keeps its notices
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_read_notice_stays_read_when_only_the_words_change(specialist):
    matter = factories.MatterFactory(owner=specialist)
    step = _step(matter, specialist)
    reconcile_deadline_notifications(TODAY)
    _read_everything(specialist)
    assert _unread(specialist) == []

    new = workspace.change_current_action(
        matter=matter,
        actor=specialist,
        action_id=step.pk,
        text="Saada arvamus ministeeriumile.",
        target_date=DUE,
    )
    reconcile_deadline_notifications(TODAY)

    assert new.pk != step.pk
    assert _unread(specialist) == [], "a reworded step with the same day came back unread"
    rows = list(DeadlineNotification.objects.filter(recipient=specialist))
    assert len(rows) == 1
    assert rows[0].source_id == new.pk and rows[0].retired_at is None
    assert rows[0].read_at is not None
    # Still live — in the history under the replacement, read.
    assert [row.source_id for row in live_deadline_rows(specialist, TODAY)] == [new.pk]


@pytest.mark.django_db
def test_a_moved_day_is_notified_again(specialist):
    """Negative control: a new day is a new deadline and is told as one."""
    matter = factories.MatterFactory(owner=specialist)
    step = _step(matter, specialist)
    reconcile_deadline_notifications(TODAY)
    _read_everything(specialist)

    new = workspace.change_current_action(
        matter=matter,
        actor=specialist,
        action_id=step.pk,
        text=step.text,
        target_date=TODAY + timedelta(days=1),
    )
    reconcile_deadline_notifications(TODAY)

    unread = _unread(specialist)
    assert [(row.source_id, row.source_date) for row in unread] == [
        (new.pk, TODAY + timedelta(days=1))
    ]
    old = DeadlineNotification.objects.get(source_id=step.pk)
    assert old.retired_at is not None


@pytest.mark.django_db
def test_a_step_given_to_a_colleague_is_notified_to_them(specialist, other_specialist):
    """Negative control: another person is a new recipient; nothing is carried."""
    matter = factories.MatterFactory(owner=specialist)
    step = _step(matter, specialist)
    reconcile_deadline_notifications(TODAY)
    _read_everything(specialist)

    new = workspace.change_current_action(
        matter=matter,
        actor=specialist,
        action_id=step.pk,
        text=step.text,
        target_date=DUE,
        responsible=other_specialist,
    )
    reconcile_deadline_notifications(TODAY)

    assert [row.source_id for row in _unread(other_specialist)] == [new.pk]
    assert _unread(specialist) == []
    assert DeadlineNotification.objects.get(source_id=step.pk).retired_at is not None
