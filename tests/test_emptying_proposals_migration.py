"""`mcp_writes/0004` forward, back and forward again, with rows in both tables."""

from __future__ import annotations

from typing import Any

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from app.matters.models import Matter
from app.mcp_writes.models import McpWriteApproval, McpWriteProposal
from tests import factories
from tests.test_deleted_teema_leaves_no_proposal_text import (  # noqa: F401 - fixtures
    APPROVAL_EMPTY,
    PROPOSAL_EMPTY,
    _propose,
    writer,
    writes_on,
)

pytestmark = pytest.mark.django_db

BEFORE = ("mcp_writes", "0003_mcptoolcall")
AFTER = ("mcp_writes", "0004_a_deleted_teemas_text_may_be_emptied")


def _migrate_to(target: tuple[str, str]) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate([target])


def _rows() -> list[Any]:
    return [
        list(model.objects.order_by("pk").values())
        for model in (McpWriteProposal, McpWriteApproval)
    ]


def _refuses(rows: Any, **change: Any) -> None:
    """The database refuses the change, or the DELETE when none is given, and nothing moves."""
    before = _rows()
    assert rows.exists()
    with pytest.raises(DatabaseError, match=r"never|does not permit"):
        with transaction.atomic():
            rows.update(**change) if change else rows._raw_delete(rows.db)
    assert _rows() == before


def test_forward_back_and_forward_keep_the_rows_and_the_guards(writer):  # noqa: F811
    live, gone = (factories.MatterFactory(owner=writer[0]) for _ in range(2))
    kept, emptied = (_propose(writer, matter, save=True) for matter in (live, gone))
    Matter.all_objects.filter(pk=gone.pk).update(deleted_at=timezone.now())
    before = _rows()

    def proposal(row: McpWriteProposal) -> Any:
        return McpWriteProposal.objects.filter(pk=row.pk)

    def approval(row: McpWriteProposal) -> Any:
        return McpWriteApproval.objects.filter(proposal=row)

    def live_rows_are_guarded() -> None:
        _refuses(proposal(kept), operation="muu")
        _refuses(proposal(kept), **PROPOSAL_EMPTY)
        _refuses(proposal(kept))
        _refuses(approval(kept), method="muu")
        _refuses(approval(kept), **APPROVAL_EMPTY)
        _refuses(approval(kept))

    live_rows_are_guarded()

    _migrate_to(BEFORE)
    assert _rows() == before
    live_rows_are_guarded()
    # The earlier guards know no exception.
    _refuses(proposal(emptied), **PROPOSAL_EMPTY)
    _refuses(approval(emptied), **APPROVAL_EMPTY)

    _migrate_to(AFTER)
    assert _rows() == before
    live_rows_are_guarded()
    assert approval(emptied).update(**APPROVAL_EMPTY) == 1
    assert proposal(emptied).update(**PROPOSAL_EMPTY) == 1
    live_rows_are_guarded()
    _refuses(proposal(emptied))
    _refuses(approval(emptied))

    # Back once more, now with emptied rows there.
    after = _rows()
    _migrate_to(BEFORE)
    assert _rows() == after
    _migrate_to(AFTER)
    assert _rows() == after
