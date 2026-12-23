# ruff: noqa: F811 - the fixtures imported from fixtures.py are used as arguments
"""A night of synchronisation and the Teemad created in Juristid (docs/adr/0241, 2026-11-30).

Lovable is one-way: a native Teema is never sent there (nothing writes to
Lovable), never enrolled in a cohort, never overwritten, never retired or
deleted for being absent from Lovable, and never matched to a Lovable topic by
title or number. Its «J-YYYY-NNN» reference lives in its own columns, so
Lovable's next ``YYYY_N`` imports however many native Teemad exist.
"""

from __future__ import annotations

from app.legacy_import import lovable_sync
from app.legacy_import.lovable_sync_models import (
    LovableSyncNewTopic,
    LovableSyncState,
    SyncMode,
    SyncRunStatus,
)
from app.matters.entry_services import add_entry
from app.matters.matter_create_services import create_matter
from app.matters.models import Matter, MatterReferenceSequence
from tests.lovable_contract.fixtures import pilot_on, world  # noqa: F401 - fixtures
from tests.lovable_contract.world import (
    YEAR,
    lovable_row,
    ref,
    row_hashes,
    source_id,
)


def _natives(world, count: int = 3) -> list[Matter]:
    owner = world.people[next(iter(world.people))]
    made = []
    for n in range(1, count + 1):
        # Lovable's own year and the same title as Lovable's topic: the
        # namespaces, not a different year, keep them apart.
        matter = create_matter(
            title=f"Kontraktiteema {ref(n)}", actor=owner, owner=owner, reference_year=YEAR
        )
        add_entry(matter=matter, body=f"Eelnõude töölaua töö {n}", author=owner)
        made.append(matter)
    return made


def _work(matters: list[Matter]) -> dict[str, str]:
    from app.workflow.models import NextAction

    records: list = [Matter.all_objects.get(pk=m.pk) for m in matters]
    for matter in matters:
        records += list(matter.entries.all())
        records += list(NextAction._base_manager.filter(matter=matter))
    return row_hashes(records)


def test_a_night_leaves_native_teemad_and_their_work_untouched(world):
    natives = _natives(world)
    assert [m.display_reference for m in natives] == [f"J-{YEAR}-00{n}" for n in (1, 2, 3)]
    before = _work(natives)
    # Lovable changes the topics whose titles the natives share.
    for number in range(1, 4):
        world.lovable.edit(
            ref(number), teema=f"Kontraktiteema {ref(number)}", hetkeseis="valitsuses"
        )

    for mode in (SyncMode.COMPARE, SyncMode.APPLY):
        run = world.run(mode)
        assert run.status in (SyncRunStatus.SUCCEEDED, SyncRunStatus.REVIEW_ONLY), run.error

    assert _work(natives) == before
    assert not LovableSyncState.objects.filter(matter__in=natives).exists()
    assert Matter.objects.filter(pk__in=[m.pk for m in natives]).count() == 3


def test_lovables_next_numbers_import_after_many_native_creations(world):
    """The REFERENCE_TAKEN collision (ADR 0203): natives first, then Lovable's next sequential
    topic (and the one the shared sequence would have handed out) arrive."""
    before = dict(MatterReferenceSequence.objects.values_list("year", "last_number"))
    _natives(world, count=5)
    assert dict(MatterReferenceSequence.objects.values_list("year", "last_number")) == before

    following = ref(4)  # Lovable's next sequential number
    sequence_next = ref(before[YEAR] + 1)  # what a shared sequence would have taken
    for reference in (following, sequence_next):
        world.lovable.put(source_id(reference), lovable_row(reference), version=1)

    run = world.run()

    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    assert run.counts["new_topics_created"] == 2
    assert world.matter(following).is_open and world.matter(sequence_next).is_open
    held = LovableSyncNewTopic.objects.filter(reason=lovable_sync.NEW_REFERENCE_TAKEN)
    assert not held.exists()


def test_the_identity_counts_never_read_a_native_teema_as_lovables(world):
    """`operational_not_in_juristid` reads ``YYYY_N`` only: a native J-2099-004
    is no stand-in for Lovable's 2099_4."""
    _natives(world, count=4)
    reference = ref(4)
    world.lovable.put(source_id(reference), lovable_row(reference), version=1)
    run = world.run(SyncMode.COMPARE)
    assert run.status in (SyncRunStatus.SUCCEEDED, SyncRunStatus.REVIEW_ONLY), run.error
    assert lovable_sync._reference_hold(reference) == ""
