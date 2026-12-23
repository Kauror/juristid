"""r104 J-14 (2)–(4): reopening refreshes «Uus asi»; a reworded postponement is a postponement.

Owner decision J-14 of 30.11.2026.

* (2) FUNA-07, alternative d (ADR 0051 amendment): a hand-over of a closed Teema still
  raises its notice, hidden while the Teema is closed; «Ava uuesti» dates the owner's
  unread notice at the reopening — the same row, never a second one — and raises none
  where there was none, and leaves a read notice read.
* (3) FUNA-02 remainder, alternative c (ADR 0235 §3 amendment): whether a successor is the
  same step compares its text with case, whitespace and trailing punctuation ignored;
  any other change of the words is still *Asendatud*.
* (4) FUNA-03 remainder (HR-07), kept: the Teema page still corrects `Saabus` on a closed
  Teema, MCP still refuses every write on one.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from app.matters import week_overview as wo
from app.matters.assignment_services import assign_matter
from app.matters.closure_services import close_matter, reopen_matter_into_stage
from app.matters.matter_edit_services import matter_field_revision
from app.matters.models import Matter, MatterAssignmentNotice
from app.matters.person_work import unread_assignment_notices
from app.workflow.enums import Disposition
from app.workflow.models import StageVocabulary
from app.workflow.services import set_next_action
from tests import factories
from tests.test_mcp_write_operations_support import public_origin  # noqa: F401 - fixture

pytestmark = pytest.mark.django_db


def stage(key: str) -> StageVocabulary:
    return StageVocabulary.objects.get(key=key)


def closed_and_handed_over(specialist, other_specialist):
    matter = factories.MatterFactory(owner=specialist, stage=stage("consultation"))
    close_matter(
        matter=matter,
        disposition=Disposition.MONITORING_STOPPED,
        actor=specialist,
        follow_ups_confirmed=True,
    )
    matter.refresh_from_db()
    assign_matter(matter=matter, owner=other_specialist, actor=specialist)
    notice = MatterAssignmentNotice.objects.get(matter=matter, recipient=other_specialist)
    # Raised months before anybody reopens the file.
    long_ago = timezone.now() - dt.timedelta(days=120)
    MatterAssignmentNotice.objects.filter(pk=notice.pk).update(created_at=long_ago)
    Matter.objects.filter(pk=matter.pk).update(closed_at=long_ago - dt.timedelta(days=1))
    return matter, notice, long_ago


# ---------------------------------------------------------------------------
# (2) FUNA-07 — «Uus asi» at reopening
# ---------------------------------------------------------------------------


def test_a_closed_hand_over_stays_hidden_until_reopening_then_reads_as_new(
    specialist, other_specialist
):
    matter, notice, long_ago = closed_and_handed_over(specialist, other_specialist)
    assert unread_assignment_notices(other_specialist) == []

    before = timezone.now()
    reopen_matter_into_stage(matter=matter, stage=stage("consultation"), actor=specialist)

    shown = unread_assignment_notices(other_specialist)
    assert [row.pk for row in shown] == [notice.pk]  # the same row: no duplicate
    assert shown[0].created_at >= before > long_ago
    assert shown[0].assigned_by == specialist
    assert MatterAssignmentNotice.objects.filter(matter=matter).count() == 1


def test_reopening_raises_no_notice_where_there_was_none(specialist, other_specialist):
    matter = factories.MatterFactory(owner=other_specialist, stage=stage("consultation"))
    close_matter(
        matter=matter,
        disposition=Disposition.MONITORING_STOPPED,
        actor=other_specialist,
        follow_ups_confirmed=True,
    )
    reopen_matter_into_stage(matter=matter, stage=stage("consultation"), actor=specialist)

    assert not MatterAssignmentNotice.objects.filter(matter=matter).exists()
    assert unread_assignment_notices(other_specialist) == []


def test_a_hand_over_from_before_the_closure_does_not_come_back(specialist, other_specialist):
    """Owner, 22.12.2026: the owner had the Teema on their desk until it was closed."""
    matter = factories.MatterFactory(owner=specialist, stage=stage("consultation"))
    assign_matter(matter=matter, owner=other_specialist, actor=specialist)
    assert len(unread_assignment_notices(other_specialist)) == 1
    close_matter(
        matter=matter,
        disposition=Disposition.MONITORING_STOPPED,
        actor=specialist,
        follow_ups_confirmed=True,
    )

    reopen_matter_into_stage(matter=matter, stage=stage("consultation"), actor=specialist)

    assert unread_assignment_notices(other_specialist) == []
    notice = MatterAssignmentNotice.objects.get(matter=matter)
    assert notice.viewed_at is None and notice.superseded_at is not None


def test_a_read_or_superseded_notice_is_not_refreshed(
    specialist, other_specialist, department_head
):
    matter, notice, long_ago = closed_and_handed_over(specialist, other_specialist)
    MatterAssignmentNotice.objects.filter(pk=notice.pk).update(viewed_at=long_ago)

    reopen_matter_into_stage(matter=matter, stage=stage("consultation"), actor=specialist)

    notice.refresh_from_db()
    assert notice.created_at == long_ago and notice.viewed_at == long_ago
    assert unread_assignment_notices(other_specialist) == []


# ---------------------------------------------------------------------------
# (3) FUNA-02 — a reworded postponement
# ---------------------------------------------------------------------------


def _replaced(specialist, first_text: str, second_text: str, second_day: dt.date):
    matter = factories.MatterFactory(owner=specialist)
    first = set_next_action(
        matter=matter, text=first_text, target_date=dt.date(2026, 10, 8), actor=specialist
    )
    set_next_action(matter=matter, text=second_text, target_date=second_day, actor=specialist)
    first.refresh_from_db()
    return first


@pytest.mark.parametrize(
    "second",
    [
        "saada arvamus ministeeriumile",  # case
        "Saada  arvamus\tministeeriumile",  # whitespace
        "Saada arvamus ministeeriumile.",  # trailing punctuation
        " SAADA arvamus ministeeriumile!! ",  # all three
    ],
)
def test_a_later_day_with_the_same_words_normalised_is_postponed(specialist, second):
    first = _replaced(specialist, "Saada arvamus ministeeriumile", second, dt.date(2026, 10, 15))
    assert wo.classify_ended(first) == wo.POSTPONED


def test_an_earlier_day_with_the_same_words_normalised_is_a_date_change(specialist):
    first = _replaced(specialist, "Koosta arvamus.", "koosta arvamus", dt.date(2026, 10, 1))
    assert wo.classify_ended(first) == wo.DATE_CHANGED


@pytest.mark.parametrize(
    "second",
    [
        "Saada arvamus ministeeriumile ja liikmetele",  # another word
        "Saada arvamus, ministeeriumile",  # inner punctuation
        "Saada arvamus ministeeriumile 2",  # a number
    ],
)
def test_any_other_change_of_words_is_still_superseded(specialist, second):
    first = _replaced(specialist, "Saada arvamus ministeeriumile", second, dt.date(2026, 10, 15))
    assert wo.classify_ended(first) == wo.SUPERSEDED


def test_the_same_day_normalised_is_still_a_replacement(specialist):
    first = _replaced(specialist, "Koosta arvamus", "koosta arvamus.", dt.date(2026, 10, 8))
    assert wo.classify_ended(first) == wo.SUPERSEDED


def test_same_step_text_ignores_only_case_spacing_and_the_closing_punctuation():
    assert wo.same_step_text("Koosta  arvamus…", "koosta arvamus")
    assert wo.same_step_text("", None)
    assert not wo.same_step_text("Koosta arvamus", "Koosta arvamust")
    assert not wo.same_step_text("Koosta: arvamus", "Koosta arvamus")


# ---------------------------------------------------------------------------
# (4) FUNA-03 remainder — UI corrects a closed Teema, MCP stays strict
# ---------------------------------------------------------------------------


def test_the_page_still_corrects_saabus_on_a_closed_teema(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist, stage=stage("consultation"))
    close_matter(
        matter=matter,
        disposition=Disposition.MONITORING_STOPPED,
        actor=specialist,
        follow_ups_confirmed=True,
    )
    matter.refresh_from_db()
    day = dt.date(2026, 10, 2)

    signed_in.post(
        reverse("matters:update_field", kwargs={"pk": matter.pk, "field": "received_date"}),
        {
            "received_date": day.strftime("%d.%m.%Y"),
            "revision": matter_field_revision(matter, "received_date"),
        },
        HTTP_HX_REQUEST="true",
    )

    matter.refresh_from_db()
    assert not matter.is_open
    assert matter.received_date == day


@pytest.mark.usefixtures("public_origin")
def test_mcp_still_refuses_a_write_on_a_closed_teema(specialist):
    from tests.test_mcp_write_operations_support import refusal

    matter = factories.MatterFactory(owner=specialist, stage=stage("consultation"))
    close_matter(
        matter=matter,
        disposition=Disposition.MONITORING_STOPPED,
        actor=specialist,
        follow_ups_confirmed=True,
    )
    refused = refusal("update_matter", specialist, matter=str(matter.pk), title="Parandatud")
    assert refused.code == "domain_rule"
