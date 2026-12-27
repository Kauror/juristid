"""Deriving archive links leaves alone a proposal a person turned down."""

from __future__ import annotations

import pytest

from app.legacy_import.opinion_binary import OpinionArchiveMatterLink
from app.legacy_import.opinion_enums import OpinionCandidateState, OpinionMatchClass
from app.legacy_import.opinion_links import derive_links
from tests.test_opinion_archive_review import (  # noqa: F401
    batch,
    binary,
    candidate,
    item,
)

pytestmark = pytest.mark.django_db

EXACT = OpinionMatchClass.EXACT_BINARY_MATTER


@pytest.mark.parametrize(
    ("state", "links"),
    [
        (OpinionCandidateState.PENDING, 1),
        (OpinionCandidateState.LINKED, 1),
        (OpinionCandidateState.APPLIED, 1),
        (OpinionCandidateState.REJECTED, 0),
        (OpinionCandidateState.DUPLICATE, 0),
        (OpinionCandidateState.NOT_AN_OPINION, 0),
        (OpinionCandidateState.DEFERRED, 0),
        (OpinionCandidateState.SUPERSEDED, 0),
    ],
)
def test_only_a_proposal_nobody_turned_down_becomes_a_link(
    item,  # noqa: F811
    normal_matter,
    state,
    links,
):
    candidate(item, matter=normal_matter, klass=EXACT, state=state)
    derive_links()
    assert OpinionArchiveMatterLink.objects.count() == links
