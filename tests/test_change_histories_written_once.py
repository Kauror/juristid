"""Four change histories are written once, and the database holds them to it.

Two refuse UPDATE and DELETE. The other two belong to a Teema and go with it, so they
refuse UPDATE only.
"""

from __future__ import annotations

import datetime as dt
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
from app.stats_chat import services
from app.stats_chat.models import RETENTION_DAYS, ChatSettingsChange, Question
from tests import factories

pytestmark = pytest.mark.django_db

REFUSED = "does not permit"

#: The migration before each one that adds a rule here.
BEFORE = [
    ("ai_helpers", "0012_past_positions"),
    ("stats_chat", "0002_the_settings_row"),
    ("legacy_import", "0040_lovable_field_error"),
]


def _switch_change() -> HelperSwitchChange:
    return HelperSwitchChange.objects.create(switch=HelperSwitch.objects.first(), after={"on": 1})


def _settings_change() -> ChatSettingsChange:
    return ChatSettingsChange.objects.create(after={"daily_limit": 10})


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


ALL = [_switch_change, _settings_change, _proposal_change, _archive]


@pytest.mark.parametrize("make", ALL)
def test_a_written_row_cannot_be_changed(make: Any) -> None:
    row = make()
    rows = type(row).objects.filter(pk=row.pk)
    with pytest.raises(DatabaseError, match=REFUSED), transaction.atomic():
        rows.update(created_at=timezone.now())


@pytest.mark.parametrize("make", [_switch_change, _settings_change])
def test_a_settings_history_row_cannot_be_removed(make: Any) -> None:
    row = make()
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


def test_old_questions_are_still_deleted() -> None:
    old = Question.objects.create(
        user=factories.UserFactory(), conversation=uuid.uuid4(), text="Mitu teemat?"
    )
    _settings_change()
    services.forget_old(now=timezone.now() + dt.timedelta(days=RETENTION_DAYS + 1))
    assert not Question.objects.filter(pk=old.pk).exists()
    assert ChatSettingsChange.objects.count() == 1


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
