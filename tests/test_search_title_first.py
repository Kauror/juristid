"""A Teema whose title holds the searched word in any form outranks a text-only hit.

KO 17.12.2026: «pakendiseadus» put «Pakendiseaduse … muutmise seaduse eelnõu» among
the text hits («vaste: sõna algus»), because the inflected title word reached only
the prefix tier. The title-only vector against the stem prefix is its own tier now,
between the title phrase and everything matched in the text.
"""

from __future__ import annotations

import uuid

import pytest

from app.accounts.models import User
from app.matters.models import Matter
from app.search.indexing import rebuild_all
from app.search.models import SearchSourceKind
from app.search.services import TIER_TITLE_WORD, search_documents

pytestmark = pytest.mark.django_db


def _user():
    email = f"title.{uuid.uuid4().hex[:8]}@example.invalid"
    return User.objects.create(
        email=email, upn=email, display_name="Mari Maasikas", role="SPECIALIST"
    )


def test_an_inflected_title_word_outranks_the_same_word_in_the_text():
    user = _user()
    in_text = Matter.objects.create(
        title="Jäätmeseaduse muutmise eelnõu",
        brief_summary="Muudetakse ka pakendiseadust ja pakendiseaduse rakendusakte.",
        owner=user,
        reference_year=2026,
        reference_number=770001,
    )
    in_title = Matter.objects.create(
        title="Pakendiseaduse ja teiste seaduste muutmise seaduse eelnõu",
        owner=user,
        reference_year=2026,
        reference_number=770002,
    )
    rebuild_all()

    rows = list(
        search_documents(query="pakendiseadus", user=user, source_kinds=[SearchSourceKind.MATTER])
    )

    assert [row.matter_id for row in rows] == [in_title.pk, in_text.pk]
    assert rows[0].match_tier == TIER_TITLE_WORD
    assert rows[1].match_tier < TIER_TITLE_WORD


def test_every_word_must_be_in_the_title_for_the_title_tier():
    user = _user()
    Matter.objects.create(
        title="Pakendiseaduse muutmise eelnõu",
        owner=user,
        reference_year=2026,
        reference_number=770003,
    )
    rebuild_all()

    rows = list(
        search_documents(
            query="pakendiseadus tubakas", user=user, source_kinds=[SearchSourceKind.MATTER]
        )
    )

    assert all(row.match_tier != TIER_TITLE_WORD for row in rows)
