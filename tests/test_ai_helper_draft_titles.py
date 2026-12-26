"""A draft sent out for opinions is a version of the draft; an opinion about it is not."""

from __future__ import annotations

import pytest

from app.ai_helpers import register_drafts

FILES = [{"name": "eelnõu.asice"}]
DRAFT = "Jäätmeseaduse muutmise seaduse eelnõu"


@pytest.mark.parametrize(
    "words",
    [
        "arvamuse avaldamiseks",
        "esitamine arvamuse avaldamiseks",
        "kooskõlastamiseks ja arvamuse avaldamiseks",
        "esitamine kooskõlastamiseks ja arvamuse avaldamiseks",
        "arvamuse andmiseks",
    ],
)
def test_a_draft_sent_for_opinions_is_the_same_draft(words):
    title = f"{DRAFT} {words}"
    assert register_drafts.is_version(title, FILES)
    assert register_drafts.key_of("KLIM_REGISTER", title, FILES) == register_drafts.key_of(
        "KLIM_REGISTER", f"{DRAFT} Vabariigi Valitsusele esitamine", FILES
    )


@pytest.mark.parametrize(
    "title",
    [
        f"Arvamus: {DRAFT}",
        f"Arvamuse avaldamine: {DRAFT}",
        f"Vastus: {DRAFT} arvamuse avaldamiseks",
    ],
)
def test_an_opinion_or_a_reply_is_not_a_version(title):
    assert not register_drafts.is_version(title, FILES)
