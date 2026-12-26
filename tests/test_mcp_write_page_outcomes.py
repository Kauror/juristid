"""The approval page says what happened: out of date, refused or saved, each as what it is."""

from __future__ import annotations

import pytest

from app.mcp_writes import approval_views, proposals, review
from app.mcp_writes.models import McpWriteProposal, ProposalStatus
from app.workflow.services import set_next_action
from tests import factories
from tests import test_mcp_write_proposals_support as support
from tests.gate import apply_shared_gate
from tests.test_mcp_write_approval import (
    approve,
    as_persona,
    body,
    op,
    prepared,
    stand_ins,
    title_of,
    url,
    world,
)

__all__ = ["op", "stand_ins", "world"]

pytestmark = pytest.mark.django_db

#: The outcome line itself; the persona switcher prints its own success message without a role.
SUCCESS = 'message--success" role="status"'


@pytest.fixture(autouse=True)
def behind_the_gate(settings):
    apply_shared_gate(settings)
    support.enable(settings)


def test_a_step_a_colleague_replaced_first_makes_the_change_out_of_date(world):
    matter, user = world["matter"], world["user"]
    set_next_action(matter=matter, text="Helista", actor=user)
    answer = proposals.prepare(
        access=world["access"],
        user=user,
        operation_name="complete_action",
        raw_arguments={"matter": str(matter.pk), "what_was_done": "Helistasin"},
    )
    assert isinstance(answer, dict), answer
    proposal = McpWriteProposal.objects.get(pk=answer["proposal"]["id"])
    assert review.derive(proposal, user).problem == ""

    set_next_action(matter=matter, text="Kirjuta", actor=factories.UserFactory())

    reviewed = review.derive(proposal, user)
    assert (reviewed.problem, reviewed.reason) == ("stale", "state_changed")
    assert reviewed.binding == ""


def test_only_a_saved_change_is_shown_as_a_success(client, world):
    as_persona(client, world["user"])

    declined = prepared(world, title="Esimene")
    page = body(client.post(url(declined), {"otsus": "keeldu"}))
    assert approval_views.DECLINED in page and SUCCESS not in page
    page = body(client.get(url(declined)))
    assert approval_views.DECLINED in page and SUCCESS not in page

    failed = prepared(world, title="Teine")
    McpWriteProposal.objects.filter(pk=failed.pk).update(status=ProposalStatus.FAILED)
    page = body(client.get(url(failed)))
    assert approval_views.FAILED_TEXT in page and SUCCESS not in page

    saved = prepared(world, title="Kolmas")
    page = body(approve(client, saved))
    assert approval_views.DONE in page and SUCCESS in page
    assert title_of(world) == "Kolmas"


def test_a_changed_hidden_field_asks_for_a_new_look(client, world):
    proposal = prepared(world)
    as_persona(client, world["user"])
    before = title_of(world)

    page = client.post(
        url(proposal),
        {"otsus": "kinnita", "sidumine": "õ" * 64, "kood": support.GOOD_CODE},
    )

    assert page.status_code == 409 and approval_views.CHANGED in body(page)
    assert title_of(world) == before
    proposal.refresh_from_db()
    assert proposal.status == ProposalStatus.PENDING
