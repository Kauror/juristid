"""What the register recorded about a Teema, as the Teema's page says it.

A blank is not a zero, and «the cell holds something» is not «the cell holds a date».
Every title, name, institution and sentence below is invented (master specification
5.3, 23.5).
"""

from __future__ import annotations

import datetime as dt

import pytest

from app.legacy_import.current_state import CurrentRegisterState, RegisterCurrency
from app.legacy_import.register_semantics import AddresseeCardinality, OpinionSentState
from app.workflow.enums import ActionKind, DateSemantics
from app.workflow.services import set_next_action
from tests.register_state import register_teema
from tests.synthetic_portfolio import MINISTRY_NAME, build_people, build_register

pytestmark = pytest.mark.django_db

#: An invented instruction, the way the register writes one.
WAIT_AND_REVIEW = "ootan valitsusele saatmist, vaata üle 15.09"

#: The page's label for the register's own feedback observation, in full. The
#: engagement composer carries a placeholder that begins with the same two
#: words, so a shorter needle would match a page that rendered no counts.
FEEDBACK_LABEL = "Liikmete tagasiside · registri vaatlus"


@pytest.fixture
def world():
    return build_register(build_people())


def teema(register, *, title: str, number: int, **cells):
    return register_teema(register, title, number=number, **cells)


def state_for(matter) -> CurrentRegisterState:
    return CurrentRegisterState.objects.get(matter=matter)


def test_a_decision_not_to_send_is_recorded_and_carries_no_date(world):
    state = state_for(
        teema(world, title="Sünteetiline varjendieelnõu", number=9, opinion_sent_cell="ei saatnud")
    )
    assert state.opinion_sent_state == OpinionSentState.NOT_SENT
    assert state.opinion_not_sent is True
    assert state.opinion_sent_date is None
    assert state.opinion_sent_recorded is True


def test_every_addressee_the_cell_names_is_read_back(world):
    state = state_for(
        teema(
            world,
            title="Sünteetiline riigikaitse-eelnõu",
            number=12,
            addressee_cell=f"{MINISTRY_NAME}, Näidisamet, Näidiskomisjon",
        )
    )
    assert state.addressee_cardinality == AddresseeCardinality.MULTIPLE
    assert state.addressees == (MINISTRY_NAME, "Näidisamet", "Näidiskomisjon")


def test_nothing_divides_one_count_by_the_other():
    """The columns are not subsets of one another: more members may answer than were
    asked directly, so a rate computed from them would be wrong and look authoritative."""
    assert not hasattr(CurrentRegisterState, "member_feedback_rate")


def signed_in_page(client, user, matter) -> str:
    from django.urls import reverse

    client.force_login(user)
    return client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()


def test_the_page_shows_both_counts_and_says_which_is_which(world, client):
    """The line the product owner asked for, in the register's own terms.

    Labelled as the register's observation rather than as live analytics: a
    campaign's recipient count is a different population and belongs on the
    campaign row.
    """
    matter = teema(
        world,
        title="Sünteetiline kaasamise eelnõu",
        number=40,
        feedback_requested_cell="273",
        feedback_responded_cell="5",
    )

    body = signed_in_page(client, world.people.sandra, matter)

    # The full label, not just its first two words: the engagement composer's
    # own placeholder text reads "Näiteks: Liikmete tagasiside küsimine", and a
    # looser assertion would pass on a page that renders nothing at all.
    assert FEEDBACK_LABEL in body
    assert "otse küsitud 273" in body
    assert "vastas 5" in body


def test_a_measured_zero_reads_as_zero_and_a_blank_reads_as_teadmata(world, client):
    """The rendering failure a template filter would have produced silently.

    ``{{ value|default:"—" }}`` renders a measured zero as a missing one,
    because ``0`` is falsy. That is the whole reason the two values are decided
    in Python before the template sees them.
    """
    measured = teema(
        world,
        title="Sünteetiline nullvastuse eelnõu",
        number=41,
        feedback_requested_cell="220",
        feedback_responded_cell="0",
    )
    partial = teema(
        world,
        title="Sünteetiline poolik eelnõu",
        number=42,
        feedback_requested_cell="336",
    )

    body = signed_in_page(client, world.people.sandra, measured)
    assert "otse küsitud 220" in body
    assert "vastas 0" in body
    assert "teadmata" not in body

    body = signed_in_page(client, world.people.sandra, partial)
    assert "otse küsitud 336" in body
    assert "vastas teadmata" in body


def test_a_matter_with_no_counts_shows_no_feedback_line(world, client):
    """Absence is not a zero either, and it is not a row saying so."""
    matter = teema(world, title="Sünteetiline vaikne eelnõu", number=43)

    body = signed_in_page(client, world.people.sandra, matter)
    assert FEEDBACK_LABEL not in body


def test_the_page_says_ei_saatnud_in_words(world, client):
    matter = teema(
        world,
        title="Sünteetiline saatmata eelnõu",
        number=44,
        opinion_sent_cell="ei saatnud",
    )

    body = signed_in_page(client, world.people.sandra, matter)
    assert "ei saatnud" in body


def test_the_page_lists_every_addressee_the_register_named(world, client):
    matter = teema(
        world,
        title="Sünteetiline mitme adressaadiga eelnõu",
        number=45,
        addressee_cell=f"{MINISTRY_NAME}, Näidisamet",
    )

    body = signed_in_page(client, world.people.sandra, matter)
    assert "Adressaadid registris" in body
    assert MINISTRY_NAME in body
    assert "Näidisamet" in body


def test_a_continuation_reference_can_be_followed(world, client):
    """Followable when this database holds the Matter, plain text when not.

    No canonical relationship is created either way; the reference is read at
    render time from the derived state, exactly as the register wrote it.
    """
    successor = teema(world, title="Sünteetiline järgnev eelnõu", number=46)
    predecessor = teema(
        world,
        title="Sünteetiline eelnev eelnõu",
        number=47,
        next_action_cell=f"Jätkub teema {successor.display_reference} all.",
        currency=RegisterCurrency.SUPERSEDED,
        continues_under=successor.display_reference,
    )

    body = signed_in_page(client, world.people.sandra, predecessor)
    assert "Registri järgi jätkub" in body
    assert str(successor.pk) in body


def test_the_structured_action_reaches_the_page(world, client):
    """An action read out of the register shows the sentence it was read from."""
    matter = teema(
        world,
        title="Sünteetiline järgmiseks eelnõu",
        number=48,
        next_action_cell=WAIT_AND_REVIEW,
    )
    set_next_action(
        matter=matter,
        text=WAIT_AND_REVIEW,
        kind=ActionKind.WAIT,
        date_semantics=DateSemantics.REVIEW_ON,
        target_date=dt.date(2026, 9, 15),
        source_text=WAIT_AND_REVIEW,
        provenance={"source": "CURRENT_REGISTER"},
    )

    body = signed_in_page(client, world.people.sandra, matter)
    assert WAIT_AND_REVIEW in body
