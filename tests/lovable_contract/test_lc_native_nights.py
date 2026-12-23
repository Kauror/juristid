# ruff: noqa: F811 - the fixtures imported from fixtures.py are used as arguments
"""r103 acceptance: Lovable nights in every mode beside native Teemad (docs/adr/0241, 2026-11-30).

Extends `test_lc_native_namespace.py` (one COMPARE+APPLY pair) to the whole
operating cycle the owner runs: a paused OFF night (refused, writes nothing), a
CHECK in OFF, COMPARE, APPLY, the same APPLY again (idempotent), natives created
*between* nights, and Lovable's next sequential numbers arriving after them.
Across all of it the native Teemad, their work and
`NativeMatterReferenceSequence` are untouched by the synchronisation, and
Lovable's ``YYYY_N`` sequence is never moved by a native creation.
"""

from __future__ import annotations

import pytest

from app.legacy_import import lovable_sync
from app.legacy_import.lovable_sync_models import (
    LovableSyncNewTopic,
    LovableSyncState,
    SyncMode,
    SyncRunStatus,
    SyncTrigger,
)
from app.matters.entry_services import add_entry
from app.matters.matter_create_services import create_matter
from app.matters.models import Matter, MatterReferenceSequence, NativeMatterReferenceSequence
from app.workflow.services import set_next_action_for_new_work
from tests.lovable_contract.fixtures import pilot_on, world  # noqa: F401 - fixtures
from tests.lovable_contract.world import YEAR, lovable_row, ref, row_hashes, source_id

OK = (SyncRunStatus.SUCCEEDED, SyncRunStatus.REVIEW_ONLY)


def _owner(world):
    return world.people[next(iter(world.people))]


def _native(world, title: str) -> Matter:
    owner = _owner(world)
    matter = create_matter(title=title, actor=owner, owner=owner, reference_year=YEAR)
    add_entry(matter=matter, body=f"Töö: {title}", author=owner)
    set_next_action_for_new_work(
        matter=matter, text=f"Järgmine samm: {title}", actor=owner, responsible=owner
    )
    return matter


def _snapshot(natives: list[Matter]) -> dict[str, str]:
    from app.workflow.models import NextAction

    records: list = [Matter.all_objects.get(pk=m.pk) for m in natives]
    for matter in natives:
        records += list(matter.entries.all())
        records += list(NextAction._base_manager.filter(matter=matter))
    return row_hashes(records)


def _sequences() -> tuple[dict[int, int], dict[int, int]]:
    return (
        dict(MatterReferenceSequence.objects.values_list("year", "last_number")),
        dict(NativeMatterReferenceSequence.objects.values_list("year", "last_number")),
    )


def test_a_whole_cycle_of_nights_leaves_natives_and_their_sequence_untouched(world):
    natives = [_native(world, f"Natiivne töö {n}") for n in (1, 2)]
    assert [m.display_reference for m in natives] == [f"J-{YEAR}-001", f"J-{YEAR}-002"]
    work = _snapshot(natives)
    lovable_seq, native_seq = _sequences()
    assert native_seq == {YEAR: 2}

    # OFF: a paused synchronisation refuses the night and writes nothing.
    lovable_sync.set_mode(SyncMode.OFF, reason="kontraktitest")
    with pytest.raises(lovable_sync.SyncRefused, match="paused"):
        lovable_sync.run_sync(
            trigger=SyncTrigger.SCHEDULED, transport=world.lovable, backup_set="sets/x"
        )
    assert _snapshot(natives) == work and _sequences() == (lovable_seq, native_seq)

    # COMPARE, APPLY, and the same APPLY again.
    runs = [world.run(SyncMode.COMPARE), world.run(SyncMode.APPLY), world.run(SyncMode.APPLY)]
    for run in runs:
        assert run.status in OK, run.error
    repeat = runs[-1]
    assert repeat.counts.get("new_topics_created", 0) == 0
    assert _snapshot(natives) == work
    assert _sequences()[1] == native_seq
    assert not LovableSyncState.objects.filter(matter__in=natives).exists()

    # A native made between nights continues the J-sequence; Lovable's is untouched.
    lovable_before_between = _sequences()[0]
    between = _native(world, "Natiivne töö 3")
    assert between.display_reference == f"J-{YEAR}-003"
    lovable_after, native_after = _sequences()
    assert native_after == {YEAR: 3}
    assert lovable_after == lovable_before_between

    # Lovable's next two sequential topics arrive after the natives, in APPLY.
    highest = lovable_after[YEAR]
    following = [ref(highest + 1), ref(highest + 2)]
    for reference in following:
        world.lovable.put(source_id(reference), lovable_row(reference), version=1)
    run = world.run(SyncMode.APPLY)
    assert run.status == SyncRunStatus.SUCCEEDED, run.error
    assert run.counts["new_topics_created"] == 2
    assert all(world.matter(reference).is_open for reference in following)
    assert not LovableSyncNewTopic.objects.filter(reason=lovable_sync.NEW_REFERENCE_TAKEN).exists()

    # ... and a repeat of that night is idempotent: nothing new, natives unchanged.
    again = world.run(SyncMode.APPLY)
    assert again.status in OK, again.error
    assert again.counts.get("new_topics_created", 0) == 0
    assert (
        Matter.objects.filter(
            reference_year=YEAR, reference_number__in=[highest + 1, highest + 2]
        ).count()
        == 2
    )
    assert _snapshot(natives) == work
    assert _sequences()[1] == {YEAR: 3}
    assert not Matter.objects.filter(
        pk__in=[n.pk for n in natives], reference_number__isnull=False
    ).exists()


def test_a_check_in_off_reads_and_leaves_natives_alone(world):
    natives = [_native(world, "Natiivne töö kontrolliks")]
    work = _snapshot(natives)
    before = _sequences()
    lovable_sync.set_mode(SyncMode.OFF, reason="kontraktitest")
    try:
        lovable_sync.run_sync(trigger=SyncTrigger.CHECK, transport=world.lovable, backup_set="")
    except lovable_sync.SyncRefused as refusal:  # a CHECK may be rate-limited; never a write
        assert refusal.code != "PAUSED", refusal
    assert _snapshot(natives) == work
    assert _sequences() == before
