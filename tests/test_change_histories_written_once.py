"""Three change histories are written once, and the database holds them to it.

The switches' history refuses UPDATE and DELETE. The other two belong to a Teema and go
with it, so they refuse UPDATE only. The settings of «Küsi andmetelt» have the same rule,
tested with their module (`tests/test_stats_chat_settings_history.py`).
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from app.ai_helpers.enums import ProposalAction, ProposalStatus
from app.ai_helpers.models import (
    HelperSwitch,
    HelperSwitchChange,
    KodaProposal,
    ProposalChange,
)
from app.legacy_import.lovable_sync_models import LovableSyncBaselineArchive, LovableSyncState
from app.matters.deletion import permanently_delete_matter, plan_matter_deletion
from tests import factories

pytestmark = pytest.mark.django_db

REFUSED = "does not permit"

#: The migration before each one that adds a rule here.
BEFORE = [
    ("ai_helpers", "0012_past_positions"),
    ("legacy_import", "0040_lovable_field_error"),
]


def _switch_change() -> HelperSwitchChange:
    return HelperSwitchChange.objects.create(switch=HelperSwitch.objects.first(), after={"on": 1})


def _proposal_change() -> ProposalChange:
    submission = factories.SubmissionFactory()
    proposal = KodaProposal.objects.create(
        submission=submission,
        matter=submission.matter,
        position=1,
        text="Pikendada tähtaega",
        status=ProposalStatus.ACCEPTED,
    )
    return ProposalChange.objects.create(
        proposal=proposal, action=ProposalAction.EDIT, actor=factories.UserFactory()
    )


def _archive() -> LovableSyncBaselineArchive:
    matter = factories.MatterFactory()
    state = LovableSyncState.objects.create(
        matter=matter, source_id=uuid.uuid4(), reference="2026_1", cohort="test", applied={}
    )
    return LovableSyncBaselineArchive.objects.create(
        state=state,
        matter=matter,
        cohort_before="a",
        cohort_after="b",
        archived_at=timezone.now(),
        reason="proov",
        package_sha256="0" * 64,
    )


ALL = [_switch_change, _proposal_change, _archive]


@pytest.mark.parametrize("make", ALL)
def test_a_written_row_cannot_be_changed(make: Any) -> None:
    row = make()
    rows = type(row).objects.filter(pk=row.pk)
    with pytest.raises(DatabaseError, match=REFUSED), transaction.atomic():
        rows.update(created_at=timezone.now())


def test_a_switchs_history_row_cannot_be_removed() -> None:
    row = _switch_change()
    with pytest.raises(DatabaseError, match=REFUSED), transaction.atomic():
        type(row).objects.filter(pk=row.pk).delete()
    assert type(row).objects.filter(pk=row.pk).exists()


@pytest.mark.parametrize("make", [_proposal_change, _archive])
def test_a_teemas_history_goes_with_the_teema(make: Any) -> None:
    row = make()
    matter = row.matter if hasattr(row, "matter") else row.proposal.matter
    permanently_delete_matter(
        matter=matter,
        actor=factories.DepartmentHeadFactory(),
        confirmation=plan_matter_deletion(matter).digest,
    )
    assert not type(row).objects.filter(pk=row.pk).exists()


def test_the_rules_can_be_taken_back_and_added_again() -> None:
    made = [make() for make in ALL]
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor = MigrationExecutor(connection)
    leaves = [key for key in executor.loader.graph.leaf_nodes() if key[0] in dict(BEFORE)]
    executor.migrate(BEFORE)
    for row in made:
        assert type(row).objects.filter(pk=row.pk).update(created_at=row.created_at) == 1
    MigrationExecutor(connection).migrate(leaves)
    for row in made:
        with pytest.raises(DatabaseError, match=REFUSED), transaction.atomic():
            type(row).objects.filter(pk=row.pk).update(created_at=row.created_at)
