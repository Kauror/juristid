"""Activating one imported register row as current work.

`promote_matter_to_full` made the reviewed 2026 rows current in bulk, and it is
still what `reactivate_historical_matter` ends with when a person takes an old
file up again.

The load-bearing assertions are the negative ones. Promotion must not invent a
next action out of `JÄRGMISEKS` free text, a submission out of a `VÄLJA` date,
or a closure timestamp the register never held, because each of those would be
indistinguishable from a real one afterwards.
"""

from __future__ import annotations

import pytest

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.matters.enums import MatterOrigin, RecordMode
from app.matters.register_services import promote_matter_to_full
from app.search.models import SearchDocument
from app.submissions.models import Submission
from app.workflow.models import NextAction
from tests.refusals import refused
from tests.synthetic_portfolio import (
    ALREADY_FULL,
    CLOSED,
    OWNED_CANDIDATE,
    UNASSIGNED,
    Portfolio,
    build_portfolio,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def portfolio() -> Portfolio:
    return build_portfolio()


def test_promotion_makes_an_archive_row_a_full_open_matter(portfolio: Portfolio) -> None:
    promote_matter_to_full(matter=portfolio.matter(OWNED_CANDIDATE))

    matter = portfolio.matter(OWNED_CANDIDATE)
    assert matter.record_mode == RecordMode.FULL
    assert matter.is_open is True
    assert matter.origin == MatterOrigin.PROMOTED_LEGACY


def test_an_unassigned_row_is_promoted_without_acquiring_an_owner(portfolio: Portfolio) -> None:
    """Having no owner is a state to show, not a reason to hide the file."""
    promote_matter_to_full(matter=portfolio.matter(UNASSIGNED))

    matter = portfolio.matter(UNASSIGNED)
    assert matter.record_mode == RecordMode.FULL
    assert matter.owner is None


def test_promotion_preserves_everything_the_register_already_said(portfolio: Portfolio) -> None:
    before = portfolio.matter(OWNED_CANDIDATE)
    reference = (before.reference_year, before.reference_number)
    source_reference_count = before.source_references.count()

    promote_matter_to_full(matter=portfolio.matter(OWNED_CANDIDATE))

    after = portfolio.matter(OWNED_CANDIDATE)
    assert (after.reference_year, after.reference_number) == reference
    assert after.stage_id == before.stage_id
    assert after.received_date == before.received_date
    assert after.response_deadline == before.response_deadline
    assert after.addressee_organisation_id == before.addressee_organisation_id
    assert after.source_references.count() == source_reference_count


def test_promotion_fabricates_no_next_action_no_submission_and_no_closure(
    portfolio: Portfolio,
) -> None:
    """The source says `Ootame ministeeriumi vastust`. It stays free text.

    Turning every `JÄRGMISEKS` string into a DO with a deadline is exactly the
    conflation the register suffered from: the same column holds a thing to do,
    a thing to wait for and somebody else's expected timing, and this product
    exists partly to keep those apart (Stage-2F brief 19).
    """
    promote_matter_to_full(matter=portfolio.matter(OWNED_CANDIDATE))

    matter = portfolio.matter(OWNED_CANDIDATE)
    assert not NextAction.objects.filter(matter=matter).exists()
    assert not Submission.objects.filter(matter=matter).exists()
    assert matter.closed_at is None
    assert matter.disposition == ""


def test_a_closed_archive_row_is_refused_and_gains_no_date(portfolio: Portfolio) -> None:
    """A closed FULL Matter needs a closure timestamp the register never had."""
    with refused("Suletud arhiivikirjet ei aktiveerita; sulgemise kuupäeva allikas ei ole."):
        promote_matter_to_full(matter=portfolio.matter(CLOSED))

    closed = portfolio.matter(CLOSED)
    assert closed.record_mode == RecordMode.ARCHIVE
    assert closed.is_open is False
    assert closed.closed_at is None, "a closure date the register never held is not invented"


def test_a_matter_that_is_already_full_is_left_alone(portfolio: Portfolio) -> None:
    with refused("Teema on juba täielik kirje."):
        promote_matter_to_full(matter=portfolio.matter(ALREADY_FULL))


def test_a_promotion_is_audited_with_its_provenance(portfolio: Portfolio) -> None:
    promote_matter_to_full(
        matter=portfolio.matter(OWNED_CANDIDATE), provenance={"operation": "sünteetiline"}
    )

    event = ChangeEvent.objects.get(
        matter=portfolio.matter(OWNED_CANDIDATE),
        event_type=ChangeEventType.MATTER_PROMOTED,
    )
    assert event.payload["operation"] == "sünteetiline"
    assert event.payload["from_record_mode"] == RecordMode.ARCHIVE.value
    assert event.payload["to_record_mode"] == RecordMode.FULL.value


def test_a_promoted_matter_is_in_the_search_projection(portfolio: Portfolio) -> None:
    promote_matter_to_full(matter=portfolio.matter(OWNED_CANDIDATE))

    matter = portfolio.matter(OWNED_CANDIDATE)
    assert SearchDocument.objects.filter(matter=matter, source_kind="MATTER").exists()
