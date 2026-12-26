"""An ownerless row offers «Määra ▾» only where the choice would be accepted."""

from __future__ import annotations

import uuid

import pytest
from django.urls import reverse

from app.legacy_import.lovable_pilot import REGISTER_COHORT
from app.legacy_import.lovable_sync_models import LovableSyncControl, LovableSyncState, SyncMode
from tests import factories

pytestmark = pytest.mark.django_db


def _row(client, matter) -> str:
    body = client.get(reverse("matters:matter_list")).content.decode()
    start = body.index(f'data-matter-row="{matter.pk}"')
    return body[start : body.index("</tr>", start)]


def test_the_control_is_offered_only_where_it_works(client, specialist) -> None:
    LovableSyncControl.objects.update_or_create(pk=1, defaults={"mode": SyncMode.APPLY})
    held = factories.MatterFactory(owner=None, former_owner_name="Endine Näidis")
    LovableSyncState.objects.create(
        matter=held, source_id=uuid.uuid4(), reference="2099_1", cohort=REGISTER_COHORT
    )
    own = factories.MatterFactory(owner=None, former_owner_name="Teine Näidis")
    client.force_login(specialist)

    assert "uxassign__trigger" not in _row(client, held)
    assert "endine: Endine Näidis" in _row(client, held)
    assert "uxassign__trigger" in _row(client, own)
    assert "endine: Teine Näidis" in _row(client, own)
