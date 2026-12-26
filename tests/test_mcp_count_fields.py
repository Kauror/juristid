"""`query_data` counts what a field means on the pages: an unset choice, a year, an addressee."""

from __future__ import annotations

from datetime import date

import pytest
from django.utils import timezone

from app.mcp_server import readers
from app.submissions.enums import RecipientRole, SubmissionStatus
from app.submissions.models import SubmissionRecipient
from app.workflow.enums import Disposition, Track
from tests import factories

pytestmark = pytest.mark.django_db


def _matter(owner, **extra):
    extra.setdefault("received_date", None)
    return factories.MatterFactory(owner=owner, **extra)


def _count(user, field, op, value, entity="matters"):
    answer = readers.query_data(
        user, entity=entity, filters=[{"field": field, "op": op, "value": value}]
    )
    return answer["matching_records"]


@pytest.mark.parametrize(
    ("field", "given"),
    [
        ("track", {"track": Track.values[0]}),
        ("disposition", {"disposition": Disposition.COMPLETED, "is_open": False}),
    ],
)
def test_an_unset_choice_is_missing(specialist, field, given):
    if "is_open" in given:
        given = {**given, "closed_at": timezone.now()}
    _matter(specialist)
    _matter(specialist)
    _matter(specialist, **given)

    assert _count(specialist, field, "is_null", True) == 2
    assert _count(specialist, field, "is_null", False) == 1


def test_a_missing_relation_is_still_missing(specialist):
    _matter(specialist)
    _matter(None)

    assert _count(specialist, "owner", "is_null", True) == 1
    assert _count(specialist, "owner", "is_null", False) == 1


@pytest.fixture
def two_numberings(specialist):
    imported = _matter(specialist, reference_year=2026, reference_number=4)
    own = _matter(
        specialist,
        reference_year=None,
        reference_number=None,
        native_reference_year=2026,
        native_reference_number=1,
    )
    return imported, own


def test_a_year_counts_both_ways_of_numbering(specialist, two_numberings):
    assert _count(specialist, "year", "eq", 2026) == 2
    grouped = readers.query_data(specialist, entity="matters", group_by=["year"])
    assert grouped["rows"] == [{"year": 2026, "count": 2}]


@pytest.mark.parametrize("entity", ["opinions", "important_dates", "engagements"])
def test_the_records_of_a_matter_count_under_its_year(specialist, two_numberings, entity):
    from app.matters.enums import EngagementKind
    from app.matters.models import MatterEngagement

    for matter in two_numberings:
        if entity == "opinions":
            factories.SubmissionFactory(
                matter=matter, status=SubmissionStatus.WITHDRAWN, sent_at=timezone.now()
            )
        elif entity == "important_dates":
            factories.ImportantDateFactory(matter=matter)
        else:
            MatterEngagement.objects.create(
                matter=matter,
                kind=EngagementKind.values[0],
                title="Voor",
                occurred_on=date(2026, 3, 1),
            )

    assert _count(specialist, "matter_year", "eq", 2026, entity) == 2


def test_only_an_addressee_is_counted_as_one(specialist):
    ministry = factories.OrganisationFactory(name="Näidisministeerium")
    copied = factories.OrganisationFactory(name="Näidisliit")
    opinion = factories.SubmissionFactory(
        matter=_matter(specialist), status=SubmissionStatus.WITHDRAWN, sent_at=timezone.now()
    )
    only_copied = factories.SubmissionFactory(
        matter=_matter(specialist), status=SubmissionStatus.WITHDRAWN, sent_at=timezone.now()
    )
    for submission, organisation, role in (
        (opinion, ministry, RecipientRole.ADDRESSEE),
        (opinion, copied, RecipientRole.FOR_INFORMATION),
        (only_copied, copied, RecipientRole.FOR_INFORMATION),
    ):
        SubmissionRecipient.objects.create(
            submission=submission, organisation=organisation, role=role
        )

    grouped = readers.query_data(specialist, entity="opinions", group_by=["recipient"])
    assert {row["recipient"]: row["count"] for row in grouped["rows"]} == {
        "Näidisministeerium": 1,
        None: 1,
    }
    assert _count(specialist, "recipient", "eq", "Näidisliit", "opinions") == 0
    assert _count(specialist, "recipient", "eq", "Näidisministeerium", "opinions") == 1
    assert _count(specialist, "recipient", "is_null", True, "opinions") == 1

    from app.mcp_server.readers import _submission

    row = _submission(opinion)
    assert row["recipients"] == ["Näidisministeerium"] and row["copied_to"] == ["Näidisliit"]


@pytest.mark.parametrize(
    ("entity", "field"), [("important_dates", "status"), ("register_findings", "relevance")]
)
def test_an_answer_says_which_records_its_count_holds(specialist, entity, field):
    note = readers.query_data(specialist, entity=entity)["note"]
    assert note and f"filter on {field}" in note
