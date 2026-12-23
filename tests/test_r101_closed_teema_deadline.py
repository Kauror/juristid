"""r101 J-14 (audit r99 FUNA-03, HR-07): no new or moved «Arvamuse tähtaeg» on a closed Teema.

A closed Teema takes no new or moved deadline from a person: the service
refuses it with the closed-Teema sentence, as MCP and
`request_response_deadline` do, and its header offers no deadline editor. The
synchronisation and ending the held deadline are unchanged. Also CODE-16 M12:
the closure hold's escalation day. Every day is fixed.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.urls import reverse

from app.matters.closure_services import close_matter, reopen_matter_into_stage
from app.matters.enums import ResponseDeadlineOutcome
from app.matters.locks import CLOSED_MATTER_REFUSAL
from app.matters.models import MatterResponseDeadline
from app.matters.response_deadlines import change_response_deadline, deadline_revision
from app.workflow.enums import Disposition
from app.workflow.models import StageVocabulary
from tests import factories
from tests.refusals import refused

#: A Wednesday, and a deadline three days on.
TODAY = date(2026, 12, 2)
DUE = TODAY + timedelta(days=3)


def _stage(key: str) -> StageVocabulary:
    return StageVocabulary.objects.get(key=key)


# ---------------------------------------------------------------------------
# FUNA-03 / HR-07 — no new or moved Arvamuse tähtaeg on a closed Teema
# ---------------------------------------------------------------------------


def _closed(owner, **fields):
    matter = factories.MatterFactory(owner=owner, stage=_stage("consultation"), **fields)
    close_matter(
        matter=matter,
        disposition=Disposition.MONITORING_STOPPED,
        actor=owner,
        follow_ups_confirmed=True,
    )
    matter.refresh_from_db()
    assert not matter.is_open
    return matter


@pytest.mark.django_db
def test_a_person_cannot_set_a_deadline_on_a_closed_teema(specialist):
    matter = _closed(specialist)

    with refused(CLOSED_MATTER_REFUSAL):
        change_response_deadline(matter=matter, deadline=DUE, actor=specialist)

    matter.refresh_from_db()
    assert matter.response_deadline is None and matter.response_requested_at is None
    assert not MatterResponseDeadline.objects.filter(matter=matter).exists()


@pytest.mark.django_db
def test_a_person_cannot_move_the_deadline_a_teema_closed_with(specialist):
    from app.matters.enums import ResponseDeadlineChange

    matter = factories.MatterFactory(owner=specialist, stage=_stage("consultation"))
    change_response_deadline(matter=matter, deadline=DUE, actor=specialist)
    close_matter(
        matter=matter,
        disposition=Disposition.MONITORING_STOPPED,
        actor=specialist,
        follow_ups_confirmed=True,
    )
    matter.refresh_from_db()

    with refused(CLOSED_MATTER_REFUSAL):
        change_response_deadline(
            matter=matter,
            deadline=DUE + timedelta(days=10),
            actor=specialist,
            change=ResponseDeadlineChange.MOVED,
        )
    matter.refresh_from_db()
    assert matter.response_deadline == DUE


@pytest.mark.django_db
def test_ending_the_held_deadline_and_the_sync_are_unchanged(specialist):
    """Negative control: a correction that ends the deadline, and a source that records one."""
    matter = factories.MatterFactory(owner=specialist, stage=_stage("consultation"))
    change_response_deadline(matter=matter, deadline=DUE, actor=specialist)
    close_matter(
        matter=matter,
        disposition=Disposition.MONITORING_STOPPED,
        actor=specialist,
        follow_ups_confirmed=True,
    )
    matter.refresh_from_db()

    change_response_deadline(
        matter=matter,
        deadline=None,
        actor=specialist,
        previous_outcome=ResponseDeadlineOutcome.ANSWERED,
        previous_note="Vastati ministeeriumile e-kirjaga.",
    )
    matter.refresh_from_db()
    assert matter.response_deadline is None

    change_response_deadline(
        matter=matter, deadline=DUE, actor=None, provenance={"source": "LOVABLE_SYNC"}
    )
    matter.refresh_from_db()
    assert matter.response_deadline == DUE


@pytest.mark.django_db
def test_the_header_door_refuses_and_the_closed_header_offers_no_editor(specialist, client):
    matter = _closed(specialist)
    client.force_login(specialist)
    door = reverse("matters:response_deadline", kwargs={"pk": matter.pk})

    page = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
    assert page.status_code == 200
    assert door not in page.content.decode()

    response = client.post(
        door,
        {
            "response_deadline": DUE.strftime("%d.%m.%Y"),
            "tegevus": "muuda",
            "revision": deadline_revision(matter),
        },
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 400
    matter.refresh_from_db()
    assert matter.response_deadline is None

    inline = client.post(
        reverse("matters:update_field", kwargs={"pk": matter.pk, "field": "response_deadline"}),
        {"response_deadline": DUE.strftime("%d.%m.%Y")},
        HTTP_HX_REQUEST="true",
    )
    assert inline.status_code == 400
    matter.refresh_from_db()
    assert matter.response_deadline is None


@pytest.mark.django_db
def test_an_open_teema_still_offers_and_takes_its_deadline(specialist, client):
    """Negative control: the open header and door are unchanged."""
    matter = factories.MatterFactory(owner=specialist, stage=_stage("consultation"))
    client.force_login(specialist)
    door = reverse("matters:response_deadline", kwargs={"pk": matter.pk})

    page = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
    assert door in page.content.decode()
    response = client.post(
        door,
        {
            "response_deadline": DUE.strftime("%d.%m.%Y"),
            "tegevus": "muuda",
            "revision": deadline_revision(matter),
        },
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 200
    matter.refresh_from_db()
    assert matter.response_deadline == DUE


@pytest.mark.django_db
def test_no_request_made_after_the_closure_is_ended_by_it_on_reopening(specialist):
    """The FUNA-03 history: with the refusal there is no such request to end."""
    matter = _closed(specialist)
    with refused(CLOSED_MATTER_REFUSAL):
        change_response_deadline(matter=matter, deadline=DUE, actor=specialist)

    reopen_matter_into_stage(matter=matter, stage=_stage("consultation"), actor=specialist)

    assert not MatterResponseDeadline.objects.filter(
        matter=matter, outcome=ResponseDeadlineOutcome.CLOSED
    ).exists()


# ---------------------------------------------------------------------------
# CODE-16 M12 — the closure hold's escalation day (Haldus chip)
# ---------------------------------------------------------------------------


def test_a_closure_hold_is_over_14_days_the_morning_after_its_escalation_day():
    # CODE-10 (audit r99): this test pinned the chip on the escalation day itself,
    # while the bell escalates the morning after and both say «üle 14 päeva». The
    # chip now reads the bell's predicate (`escalation_passed`), so the boundary
    # it pins moved by one day; M12 (`<` mutated to `<=`) is still killed.
    from app.legacy_import.lovable_closure_hold import ClosureHold
    from app.matters.closure_work import LiveWork

    day = date(2026, 12, 14)
    hold = ClosureHold(
        matter_id=None,
        reference="2026_1",
        run_id=None,
        since=day - timedelta(days=14),
        escalates_on=day,
        counted=LiveWork(),
    )
    assert not hold.escalated(day - timedelta(days=1))
    assert not hold.escalated(day)  # 14 days: the owner is told, not yet «üle 14 päeva»
    assert hold.escalated(day + timedelta(days=1))
    unarmed = ClosureHold(
        matter_id=None,
        reference="2026_1",
        run_id=None,
        since=day,
        escalates_on=None,
        counted=LiveWork(),
    )
    assert not unarmed.escalated(day + timedelta(days=30))
