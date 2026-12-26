"""A proposal the committee's list has both under koda alone and among several proposers."""

from __future__ import annotations

import pytest

from app.ai_helpers import outcomes
from app.ai_helpers.enums import EvidenceLevel, ProposalStage, ProposalStatus
from app.ai_helpers.models import ProposalOutcome
from app.riigikogu import analysis
from tests import factories
from tests.test_ai_helper_stage_riigikogu import (
    BEFORE_2,
    LIST_UUID,
    _current,
    _night,
    _respond,
    _row,
    _setup,
    riigikogu,  # noqa: F401  (a fixture)
)

pytestmark = pytest.mark.django_db


def _both(prompt):
    if "Juhtivkomisjon:" not in prompt or "Tööandjate Keskliit" not in prompt:
        return _respond(prompt)
    refused = _row(
        prompt, BEFORE_2, "NOT_REFLECTED", "Juhtivkomisjon: JÄTTA ARVESTAMATA", LIST_UUID
    )
    return {"proposals": [refused]}


def test_a_set_aside_result_stays_set_aside_and_no_rows_are_added(riigikogu):  # noqa: F811
    _bill, early, _late = _setup(riigikogu)
    proposal = early[1]
    _night(analysis.MockModel(_both))
    row = _current(proposal, ProposalStage.READING)
    assert row is not None
    assert (row.outcome, row.evidence_level) == ("REFLECTED", EvidenceLevel.DIRECT)
    outcomes.decide(row, actor=factories.UserFactory(), accept=False)
    count = ProposalOutcome.objects.count()

    again = _night(analysis.MockModel(_both))
    assert again.sent == 0 and ProposalOutcome.objects.count() == count
    held = _current(proposal, ProposalStage.READING)
    assert held == row and held.status == ProposalStatus.DISMISSED
