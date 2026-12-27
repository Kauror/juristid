"""An old imported Teema leaving current work ends what it owed, as every closure does (ENG-006).

Two paths make a Teema stop being current work: a person closing it (`close_matter`) and the
historical default (`mark_historical_archive_inactive`). Both call one helper,
`end_live_work_for_closure`, which ends the open step, a planned `Kodulehe ülevaade` and an
open `Kaasamine` feedback wait, each with its own event.

Synthetic data only, the real services and transactions throughout.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.core.invariants import SERVICE_RULES, check_domain_invariants
from app.matters import (
    closure_services,
    engagement_services,
    register_services,
    website_overview_services,
)
from app.matters.enums import EngagementKind, RecordMode, WebsiteOverviewStatus
from app.matters.models import Matter, MatterEngagement, MatterWebsiteOverview
from app.matters.work_items import open_feedback_waits, work_items
from app.workflow.enums import ActionStatus
from app.workflow.models import NextAction
from app.workflow.services import set_next_action
from tests.test_historical_cutover import register_matter

pytestmark = pytest.mark.django_db


@pytest.fixture
def matter(specialist) -> Matter:
    """An imported Teema of an earlier year, still open."""
    return register_matter(2014)


def _events(matter, event_type) -> int:
    return ChangeEvent.objects.filter(matter=matter, event_type=event_type).count()


def _wait(matter, actor) -> MatterEngagement:
    engagement = engagement_services.add_engagement(
        matter=matter,
        kind=EngagementKind.SURVEY,
        title="Sünteetilised liikmed",
        occurred_on=timezone.localdate() - dt.timedelta(days=3),
        feedback_deadline=timezone.localdate() + dt.timedelta(days=10),
        actor=actor,
    )
    assert engagement.has_open_feedback_wait
    return engagement


def _plan_overview(matter, actor) -> MatterWebsiteOverview:
    return website_overview_services.plan_website_overview(matter=matter, actor=actor)


def _step(matter, actor) -> NextAction:
    return set_next_action(
        matter=matter,
        text="Sünteetiline järgmine samm.",
        actor=actor,
        target_date=timezone.localdate() + dt.timedelta(days=5),
        kind="DO",
        date_semantics="DEADLINE",
    )


def _nothing_owed(matter) -> None:
    assert not NextAction.objects.filter(matter=matter, status=ActionStatus.OPEN).exists()
    assert not MatterWebsiteOverview.objects.filter(
        matter=matter, status=WebsiteOverviewStatus.PLANNED
    ).exists()
    assert not MatterEngagement.objects.filter(
        matter=matter, feedback_deadline__isnull=False, feedback_closed_at__isnull=True
    ).exists()


# =========================================================================
# Retirement ends every obligation, with the canonical events
# =========================================================================


def test_retiring_cancels_a_planned_overview_with_its_own_event(matter, specialist) -> None:
    overview = _plan_overview(matter, specialist)

    register_services.mark_historical_archive_inactive(matter=matter, actor=None)

    overview.refresh_from_db()
    assert overview.status == WebsiteOverviewStatus.CANCELLED
    assert _events(matter, ChangeEventType.WEBSITE_OVERVIEW_CANCELLED) == 1
    assert _events(matter, ChangeEventType.MATTER_HISTORICAL_CUTOVER_CLOSED) == 1
    # The truthful cause: nobody closed it, so no ordinary closure is recorded.
    assert _events(matter, ChangeEventType.MATTER_CLOSED) == 0
    matter.refresh_from_db()
    assert (matter.disposition, matter.closed_at, matter.closed_by) == ("", None, None)


def test_retiring_closes_an_open_feedback_wait_with_its_own_event(matter, specialist) -> None:
    engagement = _wait(matter, specialist)

    register_services.mark_historical_archive_inactive(matter=matter, actor=None)

    engagement.refresh_from_db()
    assert not engagement.has_open_feedback_wait
    assert _events(matter, ChangeEventType.ENGAGEMENT_FEEDBACK_CLOSED) == 1


def test_retiring_ends_all_three_at_once(matter, specialist) -> None:
    _plan_overview(matter, specialist)
    _wait(matter, specialist)
    action = _step(matter, specialist)

    register_services.mark_historical_archive_inactive(matter=matter, actor=None)

    _nothing_owed(matter)
    action.refresh_from_db()
    assert action.status == ActionStatus.CANCELLED
    assert _events(matter, ChangeEventType.NEXT_ACTION_CANCELLED) == 1
    assert _events(matter, ChangeEventType.WEBSITE_OVERVIEW_CANCELLED) == 1
    assert _events(matter, ChangeEventType.ENGAGEMENT_FEEDBACK_CLOSED) == 1


def test_close_matter_still_ends_them_through_the_same_helper(normal_matter, specialist) -> None:
    _plan_overview(normal_matter, specialist)
    _wait(normal_matter, specialist)
    _step(normal_matter, specialist)

    # Confirmed, as the closing person does for live work (docs/adr/0152).
    closure_services.close_matter(
        matter=normal_matter, disposition="COMPLETED", actor=specialist, follow_ups_confirmed=True
    )

    _nothing_owed(normal_matter)
    assert _events(normal_matter, ChangeEventType.MATTER_CLOSED) == 1


# =========================================================================
# Nothing revives
# =========================================================================


def test_reactivation_does_not_revive_what_retirement_ended(matter, specialist) -> None:
    overview = _plan_overview(matter, specialist)
    engagement = _wait(matter, specialist)
    register_services.mark_historical_archive_inactive(matter=matter, actor=None)
    matter.refresh_from_db()

    register_services.reactivate_historical_matter(
        matter=matter, actor=specialist, attestation="Töö jätkub tegelikult."
    )

    matter.refresh_from_db()
    assert matter.is_open and matter.record_mode == RecordMode.FULL
    overview.refresh_from_db()
    engagement.refresh_from_db()
    assert overview.status == WebsiteOverviewStatus.CANCELLED
    assert not engagement.has_open_feedback_wait
    assert not open_feedback_waits(specialist).filter(matter=matter).exists()
    assert not [item for item in work_items(specialist) if item.matter.pk == matter.pk]


# =========================================================================
# All or nothing
# =========================================================================


def test_a_failure_after_one_side_effect_rolls_the_whole_retirement_back(
    matter, specialist, monkeypatch
) -> None:
    overview = _plan_overview(matter, specialist)
    _wait(matter, specialist)

    def boom(**kwargs):
        raise RuntimeError("synthetic failure after the overview was cancelled")

    monkeypatch.setattr(closure_services, "close_open_feedback_waits_for_closure", boom)

    with pytest.raises(RuntimeError):
        register_services.mark_historical_archive_inactive(matter=matter, actor=None)

    matter.refresh_from_db()
    overview.refresh_from_db()
    assert (matter.record_mode, matter.is_open) == (RecordMode.ARCHIVE, True)
    assert overview.status == WebsiteOverviewStatus.PLANNED
    assert _events(matter, ChangeEventType.WEBSITE_OVERVIEW_CANCELLED) == 0
    assert _events(matter, ChangeEventType.MATTER_HISTORICAL_CUTOVER_CLOSED) == 0


# =========================================================================
# The integrity queries read zero
# =========================================================================


def test_the_integrity_queries_read_zero_after_every_closure_path(matter, specialist) -> None:
    for make in (_plan_overview, _wait, _step):
        make(matter, specialist)
    register_services.mark_historical_archive_inactive(matter=matter, actor=None)

    kinds = {finding.kind for finding in check_domain_invariants().findings}
    assert not kinds & {
        "closed-matter-open-next-action",
        "closed-matter-planned-website-overview",
        "closed-matter-open-feedback-wait",
    }


def test_the_integrity_queries_name_a_row_a_bypass_left_behind(matter, specialist) -> None:
    """The audit's Q02/Q16/Q17 still catch the state, however it was reached."""
    overview = _plan_overview(matter, specialist)
    engagement = _wait(matter, specialist)
    action = _step(matter, specialist)
    Matter.objects.filter(pk=matter.pk).update(is_open=False, record_mode=RecordMode.ARCHIVE)

    findings = {(f.kind, f.subject) for f in check_domain_invariants().findings}

    assert ("closed-matter-open-next-action", str(action.pk)) in findings
    assert ("closed-matter-planned-website-overview", str(overview.pk)) in findings
    assert ("closed-matter-open-feedback-wait", str(engagement.pk)) in findings
    assert {kind for kind, _ in findings} <= SERVICE_RULES
