"""What AI clients proposed about a Teema that was deleted for good (docs/adr/0165 §5).

A proposal keeps the client's arguments and a preview, and an approval a copy of them:
the Teema's own text. The rows stay, with who, when, which operation and what became of
it; the text goes. The database allows this one change and checks it (migration 0004).
"""

from __future__ import annotations

from typing import Any

from django.db.models import Q

from app.mcp_writes.models import (
    FINAL_STATUSES,
    McpWriteApproval,
    McpWriteEventType,
    McpWriteProposal,
    ProposalStatus,
)
from app.mcp_writes.proposals import record


def clear_text_about(matter_id: Any) -> int:
    """Empty every proposal about the Teema, and its approval; how many proposals.

    Inside the deleting transaction, once the Teema is marked deleted. One that still
    waited can no longer be approved, so it ends as «Vananenud» first.
    """
    about = McpWriteProposal.objects.filter(
        Q(target_matter_id=matter_id)
        | Q(target_matter_id__isnull=True, result__matter_id=str(matter_id))
    )
    ids = []
    for proposal in about.select_for_update().order_by("pk"):
        if proposal.status not in FINAL_STATUSES:
            proposal.status = ProposalStatus.STALE
            proposal.failure_code = "stale"
            proposal.save(update_fields=["status", "failure_code", "updated_at"])
            record(
                McpWriteEventType.EXPIRED, succeeded=False, proposal=proposal, code="teema_deleted"
            )
        ids.append(proposal.pk)
    # The approvals first: a created Teema is known by its proposal's result.
    McpWriteApproval.objects.filter(proposal_id__in=ids).update(
        canonical_arguments={}, state={}, preview={}
    )
    McpWriteProposal.objects.filter(pk__in=ids).update(
        arguments={}, canonical_arguments={}, state={}, preview={}, result={}
    )
    return len(ids)


def on_matter_deleted_for_good(*, matter_id: Any, **_kwargs: Any) -> None:
    clear_text_about(matter_id)
