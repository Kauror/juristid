"""«Taasta» after «Ühenda»: each mark stands once, at the proposal it was given to."""

from __future__ import annotations

import pytest

from app.ai_helpers import ledger
from app.ai_helpers.enums import ProposalStatus, Verdict
from app.ai_helpers.models import KodaProposal
from tests import factories
from tests.test_statistika_proposal_outcomes import _outcome, _proposals

pytestmark = pytest.mark.django_db


def _mark(proposal, verdict=Verdict.YES, note=""):
    return ledger.mark(proposal, actor=factories.UserFactory(), verdict=verdict, note=note)


def _marked() -> dict[str, str]:
    rows = KodaProposal.objects.filter(status=ProposalStatus.ACCEPTED).exclude(verdict="")
    return dict(rows.values_list("text", "verdict"))


def test_a_restored_proposal_takes_its_mark_back():
    actor = factories.UserFactory()
    kept, other = _proposals("Esimene", "Teine")
    outcome = _outcome(other)
    KodaProposal.objects.filter(pk=other.pk).update(chosen_outcome=outcome)
    _mark(other, note="Märkus")
    ledger.merge([kept, other], actor=actor)
    assert _marked() == {"Esimene": "YES"}

    ledger.restore(other, actor=actor)
    assert _marked() == {"Teine": "YES"}
    kept.refresh_from_db()
    other.refresh_from_db()
    assert (kept.note, kept.marked_by, kept.marked_at, kept.chosen_outcome) == ("",) + (None,) * 3
    assert (other.note, other.chosen_outcome) == ("Märkus", outcome)


def test_the_kept_proposals_own_mark_stays():
    actor = factories.UserFactory()
    kept, other = _proposals("Esimene", "Teine")
    _mark(kept)
    _mark(other)
    ledger.merge([kept, other], actor=actor)
    ledger.restore(other, actor=actor)
    assert _marked() == {"Esimene": "YES", "Teine": "YES"}


def test_a_mark_given_after_the_merge_stays():
    actor = factories.UserFactory()
    kept, other = _proposals("Esimene", "Teine")
    _mark(other)
    ledger.merge([kept, other], actor=actor)
    _mark(kept, Verdict.NO)
    ledger.restore(other, actor=actor)
    assert _marked() == {"Esimene": "NO", "Teine": "YES"}


def test_the_mark_of_one_still_merged_takes_its_place():
    actor = factories.UserFactory()
    kept, second, third = _proposals("Esimene", "Teine", "Kolmas")
    _mark(second)
    _mark(third, Verdict.PARTLY)
    ledger.merge([kept, second, third], actor=actor)
    ledger.restore(second, actor=actor)
    assert _marked() == {"Esimene": Verdict.PARTLY, "Teine": "YES"}


def test_a_chain_of_merges_comes_apart_with_one_mark():
    actor = factories.UserFactory()
    first, second, third = _proposals("Esimene", "Teine", "Kolmas")
    _mark(third)
    ledger.merge([second, third], actor=actor)
    ledger.merge([first, second], actor=actor)
    ledger.restore(second, actor=actor)
    assert _marked() == {"Teine": "YES"}
    ledger.restore(third, actor=actor)
    assert _marked() == {"Kolmas": "YES"}
