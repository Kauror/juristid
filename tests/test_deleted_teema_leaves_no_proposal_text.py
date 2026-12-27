"""What an AI client proposed about a Teema goes with the Teema's text (docs/adr/0165 §5).

The rows stay; their text is emptied. The database lets exactly that through, and only
for a Teema that has been deleted for good.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.db import DatabaseError, transaction
from django.utils import timezone

from app.matters.deletion import permanently_delete_matter, plan_matter_deletion
from app.matters.models import Matter
from app.mcp_writes import proposals
from app.mcp_writes.models import (
    McpWriteApproval,
    McpWriteEvent,
    McpWriteProposal,
    ProposalStatus,
)
from tests import factories
from tests import test_mcp_write_proposals_support as support

pytestmark = pytest.mark.django_db

OLD = "Sünteetiline vana pealkiri"
NEW = "Sünteetiline uus pealkiri"
PROPOSAL_EMPTY: dict[str, Any] = {
    "arguments": {},
    "canonical_arguments": {},
    "state": {},
    "preview": {},
    "result": {},
}
APPROVAL_EMPTY: dict[str, Any] = {"canonical_arguments": {}, "state": {}, "preview": {}}


@pytest.fixture(autouse=True)
def writes_on(settings, monkeypatch):
    support.enable(settings)
    support.register(monkeypatch)
    support.install_access(monkeypatch)


@pytest.fixture
def writer():
    user = factories.UserFactory()
    return user, support.writer(user)[2]


def _propose(writer, matter, *, save: bool) -> McpWriteProposal:
    user, access = writer
    answer = proposals.prepare(
        access=access,
        user=user,
        operation_name="test_rename_matter",
        raw_arguments={"matter": str(matter.pk), "title": NEW},
    )
    proposal = McpWriteProposal.objects.get(pk=answer["proposal"]["id"])
    if save:
        support.approve_and_save(proposal)
        proposal.refresh_from_db()
        assert proposal.status == ProposalStatus.EXECUTED
    return proposal


def _delete(matter) -> None:
    permanently_delete_matter(
        matter=matter,
        actor=factories.DepartmentHeadFactory(),
        confirmation=plan_matter_deletion(matter).digest,
    )


def _row(model, pk) -> dict[str, Any]:
    return model.objects.filter(pk=pk).values().get()


def _refused(model, pk, **values) -> None:
    before = _row(model, pk)
    with pytest.raises(DatabaseError), transaction.atomic():
        model.objects.filter(pk=pk).update(**values)
    assert _row(model, pk) == before


def _marked_deleted(matter) -> None:
    """The Teema's row alone, so that the guards can be asked before the text is gone."""
    Matter.all_objects.filter(pk=matter.pk).update(deleted_at=timezone.now())


def test_a_saved_change_keeps_its_trail_and_loses_its_text(writer):
    matter = factories.MatterFactory(owner=writer[0], title=OLD)
    proposal = _propose(writer, matter, save=True)
    approval = McpWriteApproval.objects.get(proposal=proposal)
    kept = _row(McpWriteProposal, proposal.pk)
    approved = _row(McpWriteApproval, approval.pk)
    assert OLD in str(kept) and NEW in str(approved)

    _delete(matter)

    assert _row(McpWriteProposal, proposal.pk) == {**kept, **PROPOSAL_EMPTY}
    assert _row(McpWriteApproval, approval.pk) == {**approved, **APPROVAL_EMPTY}


def test_a_waiting_change_ends_and_loses_its_text(writer):
    matter = factories.MatterFactory(owner=writer[0], title=OLD)
    proposal = _propose(writer, matter, save=False)

    _delete(matter)

    left = _row(McpWriteProposal, proposal.pk)
    assert left["status"] == ProposalStatus.STALE
    assert {name: left[name] for name in PROPOSAL_EMPTY} == PROPOSAL_EMPTY
    event = McpWriteEvent.objects.filter(proposal=proposal).order_by("-created_at").first()
    assert event is not None and event.detail == {"code": "teema_deleted"}


def test_the_change_that_made_the_teema_is_found_by_its_result(writer):
    """`create_matter` has no target; the Teema it made is in its result."""
    elsewhere = factories.MatterFactory(owner=writer[0], title=OLD)
    made = factories.MatterFactory(owner=writer[0], title=NEW)
    source = _propose(writer, elsewhere, save=False)
    created = McpWriteProposal.objects.get(pk=source.pk)
    created.pk = None
    created._state.adding = True
    created.id = McpWriteProposal._meta.pk.get_default()
    created.correlation_id = created.id
    created.operation = "create_matter"
    created.target_matter_id = None
    created.save()
    McpWriteProposal.objects.filter(pk=created.pk).update(
        status=ProposalStatus.EXECUTED,
        executed_at=timezone.now(),
        result={"matter_id": str(made.pk), "saved": {"title": NEW}},
    )

    _delete(made)

    left = _row(McpWriteProposal, created.pk)
    assert {name: left[name] for name in PROPOSAL_EMPTY} == PROPOSAL_EMPTY
    assert NEW in str(_row(McpWriteProposal, source.pk))  # about the other Teema


@pytest.mark.parametrize("closed", [False, True])
def test_a_teema_that_is_not_deleted_keeps_its_text(writer, closed):
    """An open Teema, and a closed one, which can be opened again."""
    matter = factories.MatterFactory(owner=writer[0], title=OLD)
    proposal = _propose(writer, matter, save=True)
    if closed:
        Matter.objects.filter(pk=matter.pk).update(
            is_open=False, closed_at=timezone.now(), disposition="COMPLETED"
        )

    _refused(McpWriteProposal, proposal.pk, **PROPOSAL_EMPTY)
    _refused(McpWriteApproval, proposal.approval.pk, **APPROVAL_EMPTY)


@pytest.mark.parametrize(
    "change",
    [
        {"operation": "muu"},
        {"client_id": "muu"},
        {"arguments_digest": "0" * 64},
        {"failure_code": "muu"},
        {"updated_at": timezone.now()},
        {"status": ProposalStatus.DECLINED},
        {"preview": {"summary": "uus tekst"}},
        {"result": {"saved": "uus tekst"}},
    ],
    ids=lambda change: "-".join(change),
)
def test_nothing_else_on_a_proposal_may_change_with_it(writer, change):
    matter = factories.MatterFactory(owner=writer[0], title=OLD)
    proposal = _propose(writer, matter, save=True)
    _marked_deleted(matter)

    _refused(McpWriteProposal, proposal.pk, **{**PROPOSAL_EMPTY, **change})


@pytest.mark.parametrize(
    "change",
    [{"binding_digest": "0" * 64}, {"method": "recent_totp"}, {"state": {"title": "uus tekst"}}],
    ids=lambda change: "-".join(change),
)
def test_nothing_else_on_an_approval_may_change_with_it(writer, change):
    matter = factories.MatterFactory(owner=writer[0], title=OLD)
    proposal = _propose(writer, matter, save=True)
    _marked_deleted(matter)

    _refused(McpWriteApproval, proposal.approval.pk, **{**APPROVAL_EMPTY, **change})


def test_a_change_still_waiting_is_not_emptied(writer):
    matter = factories.MatterFactory(owner=writer[0], title=OLD)
    proposal = _propose(writer, matter, save=False)
    _marked_deleted(matter)

    _refused(McpWriteProposal, proposal.pk, **PROPOSAL_EMPTY)


def test_the_rows_themselves_are_never_deleted(writer):
    matter = factories.MatterFactory(owner=writer[0], title=OLD)
    proposal = _propose(writer, matter, save=True)
    _marked_deleted(matter)

    for rows in (
        McpWriteApproval.objects.filter(proposal=proposal),
        McpWriteProposal.objects.filter(pk=proposal.pk),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            rows._raw_delete(rows.db)
