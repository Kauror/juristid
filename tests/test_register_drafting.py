"""«Arvamusi koostamisel» and the register's own instruction on a Teema's page.

The number is neither a count of submissions nor a count of open Teemad: it is open work
(a canonical fact) with no recorded send date (a source fact), and it keeps working when a
lawyer changes the canonical half.
"""

from __future__ import annotations

import datetime as dt

import pytest

from app.legacy_import.current_state import CurrentRegisterState
from app.matters import dashboard
from app.matters.closure_services import close_matter
from app.workflow.enums import Disposition
from tests.register_state import (
    CLOSED_HERE,
    DRAFTING,
    FINISHED,
    SENT,
    SENT_IN_WORDS,
    register_world,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    return register_world()


def titles(queryset) -> set[str]:
    return set(queryset.values_list("title", flat=True))


# =========================================================================
# Arvamusi koostamisel
# =========================================================================


def test_drafting_is_current_work_with_no_recorded_send_date(world) -> None:
    """A sent opinion, finished work and a Teema a person closed are none of it."""
    assert titles(dashboard.drafting_matters(world.people.head)) == {DRAFTING}


def test_a_send_cell_that_is_not_a_date_still_says_it_was_sent(world) -> None:
    """The register said so in words, so there is no date to read. Asking the date
    instead of the cell counted these as unfinished work."""
    row = CurrentRegisterState.objects.get(matter=world[SENT_IN_WORDS])
    assert (row.opinion_sent_recorded, row.opinion_sent_date) == (True, None)
    assert row.is_drafting is False
    assert set(CurrentRegisterState.objects.drafting().values_list("matter__title", flat=True)) == {
        DRAFTING,
        CLOSED_HERE,
    }
    by_date = CurrentRegisterState.objects.current().filter(opinion_sent_date__isnull=True)
    assert world[SENT_IN_WORDS].pk in by_date.values_list("matter_id", flat=True)


def test_a_dated_send_cell_is_recorded_and_parsed(world) -> None:
    row = CurrentRegisterState.objects.get(matter=world[SENT])
    assert (row.opinion_sent_recorded, row.opinion_sent_date) == (True, dt.date(2026, 5, 14))
    assert row.is_drafting is False


def test_finished_work_is_never_drafting(world) -> None:
    row = CurrentRegisterState.objects.get(matter=world[FINISHED])
    assert row.opinion_sent_recorded is False
    assert row.is_drafting is False


def test_closing_a_matter_here_removes_it_from_drafting_immediately(world) -> None:
    """The canonical half leads, which is what makes the number self-correcting.

    No touch of the derived table: a lawyer closes a
    file and the count is right on the next page load.
    """
    head = world.people.head
    matter = world[DRAFTING]
    before = dashboard.drafting_matters(head).count()

    close_matter(
        matter=matter,
        disposition=Disposition.RESPONSE_COMPLETE,
        reason="Sünteetiline lõpetamine.",
        actor=head,
    )

    assert dashboard.drafting_matters(head).count() == before - 1


def test_drafting_never_exceeds_the_active_set(world) -> None:
    head = world.people.head
    assert dashboard.drafting_matters(head).count() <= dashboard.active_matters(head).count()


# =========================================================================
# Scoping
# =========================================================================


def test_a_restricted_matter_contributes_to_no_breakdown_it_should_not(world) -> None:
    from app.core.enums import Visibility
    from tests import factories

    matter = world[DRAFTING]
    matter.visibility = Visibility.RESTRICTED
    matter.owner = None
    matter.save(update_fields=["visibility", "owner", "updated_at"])

    # A lawyer reads it since docs/adr/0042, and a READER since docs/adr/0181;
    # an administrator without a business role reads nothing, and that is the
    # scoping this breakdown has to respect.
    assert DRAFTING in titles(dashboard.drafting_matters(world.people.reader))
    outsider = factories.AdministratorFactory()
    assert not dashboard.drafting_matters(outsider).exists()


# =========================================================================
# The source instruction is shown, and creates nothing
# =========================================================================


def test_the_matter_page_shows_the_register_instruction(world, client) -> None:
    from django.urls import reverse

    matter = world[DRAFTING]
    state = CurrentRegisterState.objects.get(matter=matter)
    state.next_action_text = "Sünteetiline registri juhis."
    state.save(update_fields=["next_action_text", "updated_at"])

    client.force_login(world.people.head)
    response = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
    body = response.content.decode()

    assert response.status_code == 200
    assert "Excelist" in body
    assert "Sünteetiline registri juhis." in body


def test_a_structured_action_replaces_the_source_instruction(world, client) -> None:
    """Once somebody writes one here, the native workflow is the authority.

    Showing the older Excel wording beside it would invite acting on whichever
    was read first.
    """
    from django.urls import reverse

    from app.workflow.services import set_next_action

    matter = world[DRAFTING]
    state = CurrentRegisterState.objects.get(matter=matter)
    state.next_action_text = "Sünteetiline registri juhis."
    state.save(update_fields=["next_action_text", "updated_at"])
    set_next_action(
        matter=matter,
        text="Sünteetiline struktuurne samm.",
        actor=world.people.head,
        target_date=None,
        kind="MONITOR",
        date_semantics="REVIEW_ON",
    )

    client.force_login(world.people.head)
    body = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()

    assert "Sünteetiline struktuurne samm." in body
    assert "Excelist" not in body


def test_the_page_no_longer_explains_how_the_importer_works(world, client) -> None:
    """The provenance label is the whole explanation a reader needs.

    A sentence under every Matter restating that the importer derives neither a
    deadline nor a kind from this text answered a question nobody had asked. It
    described an implementation constraint; what stays is the register's own
    words and the label saying whose words they are.
    """
    from django.urls import reverse

    matter = world[DRAFTING]
    state = CurrentRegisterState.objects.get(matter=matter)
    state.next_action_text = "Sünteetiline registri juhis."
    state.save(update_fields=["next_action_text", "updated_at"])

    client.force_login(world.people.head)
    body = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()

    # The half that is useful, kept.
    assert "Sünteetiline registri juhis." in body
    assert "Excelist" in body

    # The half that was a lecture, gone.
    assert "Registri tekst" not in body
    assert "struktuurne tegevus" not in body
    assert "tähtaega ega liiki" not in body


def test_the_shown_instruction_carries_no_date_or_overdue_state(world, client) -> None:
    """It is text. No kind, no deadline, no *Tähtaeg möödas* (ADR 0021)."""
    from django.urls import reverse

    from app.workflow.models import NextAction

    matter = world[DRAFTING]
    state = CurrentRegisterState.objects.get(matter=matter)
    state.next_action_text = "Sünteetiline juhis tähtajaga 01.01.2020."
    state.save(update_fields=["next_action_text", "updated_at"])

    client.force_login(world.people.head)
    body = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()

    assert "Excelist" in body
    assert "Tähtaeg möödas" not in body
    assert not NextAction.objects.filter(matter=matter).exists()
