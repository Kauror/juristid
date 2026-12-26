"""«Saadetud arvamused ajas» keeps to the chosen days, and «no comments» is no opinion."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from django.utils import timezone

from app.reporting import metric_catalogue as keys
from app.reporting.context import from_params
from app.reporting.services import compute
from app.submissions.enums import SubmissionKind
from app.submissions.services import (
    attach_final_evidence,
    create_submission,
    mark_submission_sent,
)
from tests import factories

pytestmark = pytest.mark.django_db

TODAY = date(2026, 6, 15)


def _sent(matter, day: date, kind: str = SubmissionKind.FORMAL_OPINION):
    actor = matter.owner
    submission = create_submission(
        matter=matter,
        title=f"Näidisarvamus {day}",
        kind=kind,
        actor=actor,
        recipients=[factories.OrganisationFactory()],
    )
    attach_final_evidence(
        submission=submission,
        content=b"%PDF-1.4 arvamus",
        original_filename="arvamus.pdf",
        mime_type="application/pdf",
        actor=actor,
    )
    submission.refresh_from_db()
    return mark_submission_sent(
        submission=submission,
        actor=actor,
        sent_at=timezone.make_aware(datetime(day.year, day.month, day.day, 12)),
    )


def _context(viewer, period: str):
    return from_params(viewer, {"periood": period}, today=TODAY)


def test_twelve_months_count_only_their_own_days(client, department_head):
    matter = factories.MatterFactory(owner=factories.UserFactory())
    for day in (
        date(2025, 2, 1),  # before the twelve months, in a year they touch
        date(2025, 9, 1),
        date(2026, 1, 10),
        date(2026, 5, 1),
    ):
        _sent(matter, day)
    context = _context(department_head, "12kuud")
    card = compute(keys.SUBMISSIONS_SENT, context)
    trend = compute(keys.SUBMISSIONS_SENT_BY_PERIOD, context)
    assert {s.label: s.value for s in trend.segments} == {"2025": 1, "2026": 2}
    assert trend.value == card.value == 3

    client.force_login(department_head)
    for segment in trend.segments:
        assert client.get(segment.url).context["total"] == segment.value


def test_a_whole_year_still_opens_that_year(department_head):
    _sent(factories.MatterFactory(owner=factories.UserFactory()), date(2025, 2, 1))
    (segment,) = compute(
        keys.SUBMISSIONS_SENT_BY_PERIOD, _context(department_head, "2025")
    ).segments
    assert segment.value == 1
    assert "aasta=2025" in segment.url


def test_a_no_comments_answer_is_not_counted_as_an_opinion(department_head):
    matter = factories.MatterFactory(owner=factories.UserFactory())
    _sent(matter, date(2026, 5, 1))
    _sent(matter, date(2026, 5, 2), SubmissionKind.NO_OBJECTION_RESPONSE)
    only_answer = factories.MatterFactory(owner=factories.UserFactory())
    _sent(only_answer, date(2026, 5, 3), SubmissionKind.NO_OBJECTION_RESPONSE)

    context = _context(department_head, "koik")
    buckets = compute(keys.MATTERS_BY_SUBMISSION_COUNT, context)
    assert [segment.value for segment in buckets.segments] == [1, 1, 0]
    assert compute(keys.MATTERS_WITH_MULTIPLE_SUBMISSIONS, context).value == 0
    by_kind = compute(keys.SUBMISSIONS_BY_KIND, context)
    assert by_kind.value == by_kind.population_count == 1


def test_the_lists_behind_the_opinion_counts_agree_with_them(client, department_head):
    """Teemad with two opinions, one, only a «no comments» answer, and nothing at all."""
    two, one, answered, _empty = (
        factories.MatterFactory(owner=factories.UserFactory()) for _ in range(4)
    )
    _sent(two, date(2026, 5, 1))
    _sent(two, date(2026, 5, 4))
    _sent(two, date(2026, 5, 5), SubmissionKind.NO_OBJECTION_RESPONSE)
    _sent(one, date(2026, 5, 2))
    _sent(answered, date(2026, 5, 3), SubmissionKind.NO_OBJECTION_RESPONSE)
    context = _context(department_head, "koik")
    client.force_login(department_head)

    groups = compute(keys.MATTERS_BY_SUBMISSION_COUNT, context)
    assert [segment.value for segment in groups.segments] == [2, 1, 1]
    # The register cannot filter by how many opinions, so no group is a link; the
    # heading opens every Teema the three groups divide.
    assert [segment.url for segment in groups.segments] == ["", "", ""]
    assert client.get(groups.drillthrough_url).context["total"] == groups.value == 4

    several = compute(keys.MATTERS_WITH_MULTIPLE_SUBMISSIONS, context)
    assert several.value == groups.segments[2].value == 1
    # Its link opens the Teemad it was counted among.
    assert client.get(several.drillthrough_url).context["total"] == several.population_count == 4

    # The opinions themselves: the same three on the total, the kind and their lists.
    by_kind = compute(keys.SUBMISSIONS_BY_KIND, context)
    assert by_kind.value == by_kind.population_count == 3
    assert client.get(by_kind.drillthrough_url).context["total"] == 3
    for segment in by_kind.segments:
        assert client.get(segment.url).context["total"] == segment.value
