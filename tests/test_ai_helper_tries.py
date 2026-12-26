"""What uses up a helper's tries, and which items a night reads first."""

from __future__ import annotations

import datetime as dt
import uuid

import pytest
from django.utils import timezone

from app.ai_helpers import bill_changes, koda_said, past_positions, proposal_listing, runner
from app.ai_helpers.enums import ListingState, ProposalStatus
from app.ai_helpers.models import OpinionLine, OpinionListing, PastPositions
from app.documents.derivatives import DocumentTextFragment
from app.riigikogu.models import Bill
from tests import test_ai_helper_koda_said as said
from tests import test_ai_helper_past_positions as past
from tests import test_ai_helper_proposal_listing as listing
from tests.refusals import refused
from tests.test_ai_helper_bill_changes import _follow
from tests.test_ai_helper_koda_said import _sent
from tests.test_register_ai_call_characterization import FakeClient

pytestmark = pytest.mark.django_db


def test_failed_presses_leave_the_nights_tries(specialist):
    current, earlier = past._pair(specialist)
    past._on()
    failing = FakeClient(fail=RuntimeError("boom"))
    for _ in range(past_positions.MAX_ATTEMPTS):
        with refused(f"{runner.FAILED.capitalize()}."):
            past_positions.run_now(specialist, current, failing)
    assert PastPositions.objects.get(matter=current).attempts == 0
    past._run(past._answer(past._item(earlier)))
    row = PastPositions.objects.get(matter=current)
    assert (row.status, row.attempts) == (ListingState.DONE, 1)


def test_an_opinion_given_up_on_is_read_again_when_its_text_changes():
    submission = _sent(listing.TEXT)
    switch = listing._on()
    failing = FakeClient(fail=RuntimeError("boom"))
    for _ in range(proposal_listing.MAX_ATTEMPTS + 1):
        listing._run(switch, failing)
    assert len(failing.requests) == proposal_listing.MAX_ATTEMPTS

    fragment = DocumentTextFragment.objects.get(derivative__version=submission.final_version)
    fragment.text = f"{listing.TEXT} Lisatud lause."
    fragment.save()
    listing._run(switch, failing)
    held = OpinionListing.objects.get(submission=submission)
    assert (held.state, held.attempts) == (ListingState.FAILED, 1)
    listing._run(switch, listing._client(*listing.ROWS))
    held.refresh_from_db()
    assert held.state == ListingState.DONE


def test_bills_with_one_text_take_turns():
    now = timezone.now()
    bills = [
        Bill.objects.create(
            uuid=uuid.UUID(int=n),
            mark=n,
            type_code="SE",
            membership=15,
            title="X",
            fetched_at=read,
        )
        for n, read in ((1, now), (2, now - dt.timedelta(days=2)), (3, None))
    ]
    for bill in reversed(bills):
        _follow(bill)
    assert bill_changes.linked_uuids() == [str(bills[i].uuid) for i in (2, 1, 0)]


@pytest.mark.parametrize(
    ("quote", "status"),
    [("teeb ettepaneku", ProposalStatus.REJECTED), (said.QUOTE, ProposalStatus.ACCEPTED)],
)
def test_a_line_needs_more_than_a_few_words_of_the_opinion(quote, status):
    submission = _sent()
    koda_said.run(said._on(), 5, False, said._answer(submission, quote=quote))
    assert OpinionLine.objects.get(submission=submission).status == status
    submission.refresh_from_db()
    assert bool(submission.summary) == (status == ProposalStatus.ACCEPTED)
