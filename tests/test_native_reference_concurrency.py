"""Three native creations at once take three «J-YYYY-NNN» numbers (docs/adr/0241).

Real transactions and threads (≤3 connections), against real PostgreSQL: the row
lock on `NativeMatterReferenceSequence` serialises the allocation, so no two
Teemad share a number and none is skipped, and Lovable's sequence is untouched.
"""

from __future__ import annotations

import threading

import pytest
from django.db import connections

from app.legacy_import.lovable_sync_models import LovableSyncControl, SyncMode
from app.matters.matter_create_services import create_matter
from app.matters.models import Matter, MatterReferenceSequence, NativeMatterReferenceSequence
from tests import factories

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


def test_three_concurrent_native_creations_take_three_numbers():
    LovableSyncControl.objects.update_or_create(pk=1, defaults={"mode": SyncMode.APPLY})
    MatterReferenceSequence.objects.create(year=2026, last_number=240)
    owner = factories.UserFactory()
    barrier = threading.Barrier(3)
    errors: list[BaseException] = []

    def create(n: int) -> None:
        try:
            barrier.wait(timeout=15)
            create_matter(title=f"Samaaegne {n}", actor=owner, reference_year=2026)
        except BaseException as error:
            errors.append(error)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=create, args=(n,)) for n in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert errors == []
    numbers = sorted(
        Matter.objects.filter(title__startswith="Samaaegne").values_list(
            "native_reference_number", flat=True
        )
    )
    assert numbers == [1, 2, 3]
    assert NativeMatterReferenceSequence.objects.get(year=2026).last_number == 3
    assert MatterReferenceSequence.objects.get(year=2026).last_number == 240
