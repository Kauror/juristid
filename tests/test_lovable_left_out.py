# ruff: noqa: F811 - the fixtures imported from fixtures.py are used as arguments
"""The topics a run leaves out (docs/adr/0213 §18): listed with a reason, clean only
when a person has decided each. Synthetic topics only."""

from __future__ import annotations

import datetime as dt

import pytest
from django.contrib.auth.models import AnonymousUser
from django.urls import reverse
from django.utils import timezone

from app.core import nightly_outcome
from app.legacy_import import lovable_inventory as inventory
from app.legacy_import import lovable_left_out, lovable_sync, sync_admin
from app.legacy_import import lovable_observability as obs
from app.legacy_import.lovable_inventory_models import (
    InventoryDecisionKind,
    LovableInventoryDecision,
    LovableInventoryRun,
)
from app.legacy_import.lovable_sync_models import LovableSyncRun, SyncRunStatus, SyncTrigger
from tests.admin_session import apply_admin_gate, technical_admin, verified
from tests.lovable_contract.fixtures import pilot_on, world  # noqa: F401 - fixtures
from tests.lovable_contract.world import import_outside_cohort, lovable_row, ref, source_id

pytestmark = pytest.mark.django_db

HOUR = dt.timedelta(hours=1)


def _outside(world, number, **values):
    """A closed topic Lovable has and no cohort follows."""
    row = lovable_row(ref(number), **{"operatiivne_ulatus": False, **values})
    world.lovable.put(source_id(ref(number)), row, version=1)
    return source_id(ref(number))


def _decide(world, topic, kind, matter=None):
    return LovableInventoryDecision.objects.create(
        source_id=topic,
        decision=kind,
        matter_id=matter.pk if matter is not None else None,
        reason="Näidisotsus",
        actor=next(iter(world.people.values())),
        decided_at=timezone.now(),
    )


def _reasons(run):
    return {t["nr"]: t["reason"] for t in run.left_out["topics"]}


def _numbers(run):
    return run.counts["left_out_undecided"], run.counts["left_out_new"]


def _step(run):
    return nightly_outcome.classify("lovable", since=run.started_at - HOUR, rc=0)


def _warned(run):
    lines = obs.status(AnonymousUser(), now=run.started_at + HOUR).warnings
    return [line for line in lines if line.startswith("Väljaspool")]


def test_an_empty_list_is_clean(world):
    run = world.run(trigger=SyncTrigger.SCHEDULED)
    assert run.left_out["topics"] == []
    assert _numbers(run) == (0, 0)
    assert lovable_left_out.left_out(run).clean
    assert lovable_sync.sync_health(now=run.started_at + HOUR).clean
    assert "left out" not in _step(run).reason
    assert _warned(run) == []


def test_an_undecided_topic_is_named_everywhere_and_fails_nothing(world):
    _outside(world, 201)
    run = world.run(trigger=SyncTrigger.SCHEDULED)

    assert (run.status, run.error, run.verified) == (SyncRunStatus.SUCCEEDED, "", True)
    assert _reasons(run) == {ref(201): lovable_left_out.NOT_KNOWN}
    assert _numbers(run) == (1, 1)
    health = lovable_sync.sync_health(now=run.started_at + HOUR)
    assert health.ok and not health.clean
    assert "1 topic(s) left out without a decision" in health.detail
    step = _step(run)
    assert step.outcome not in nightly_outcome.PROBLEMS
    assert "left out: 1 undecided, 1 new" in step.reason
    assert _warned(run) == ["Väljaspool sünkroonitavaid on otsuseta 1 teema."]
    assert "Väljaspool sünkroonitavaid: 1 (otsuseta 1, uusi 1)" in lovable_sync.summary_lines(run)


@pytest.mark.parametrize("kind", [InventoryDecisionKind.EXCLUDE, InventoryDecisionKind.LINK])
def test_a_decision_makes_it_clean(world, kind):
    topic = _outside(world, 201)
    night = world.run()
    linked = world.matter(ref(1)) if kind == InventoryDecisionKind.LINK else None
    _decide(world, topic, kind, linked)

    # At once on the pages, and as recorded by the next night.
    assert lovable_left_out.left_out(night).clean
    run = world.run()
    assert _numbers(run) == (0, 0)
    assert run.left_out["topics"][0]["decision"] == kind
    assert run.counts["outside_cohort"] == 1


def test_what_is_not_a_decision_to_leave_out(world):
    from app.matters.deletion import delete_matter

    undone, not_same, no_teema, gone = (_outside(world, n) for n in (201, 202, 203, 204))
    _decide(world, undone, InventoryDecisionKind.EXCLUDE)
    _decide(world, undone, InventoryDecisionKind.NOT_SAME)
    _decide(world, not_same, InventoryDecisionKind.NOT_SAME)
    _decide(world, no_teema, InventoryDecisionKind.LINK)
    _decide(world, gone, InventoryDecisionKind.LINK, world.matter(ref(3)))
    assert set(lovable_left_out.decided([undone, not_same, no_teema, gone])) == {gone}
    delete_matter(matter=world.matter(ref(3)), actor=None)
    assert lovable_left_out.decided([undone, not_same, no_teema, gone]) == {}


def test_a_topic_is_new_only_on_the_night_it_appears(world):
    _outside(world, 201)
    assert _numbers(world.run()) == (1, 1)
    assert _numbers(world.run()) == (1, 0)
    _outside(world, 202)
    run = world.run()
    assert _numbers(run) == (2, 1)
    assert {t["nr"]: t["new"] for t in run.left_out["topics"]} == {ref(201): False, ref(202): True}


def test_a_run_that_kept_no_list_does_not_hide_a_new_topic(world):
    _outside(world, 201)
    LovableSyncRun.objects.create(
        run_key="näidis-katkes",
        trigger=SyncTrigger.MANUAL,
        mode="APPLY",
        status=SyncRunStatus.FAILED,
        started_at=world.runs[-1].started_at + dt.timedelta(minutes=5),
        mapping_version="näidis",
    )
    assert _numbers(world.run()) == (1, 1)


def test_a_check_keeps_no_list_and_hides_none(world):
    _outside(world, 201)
    night = world.run()
    check = lovable_sync.run_sync(
        trigger=SyncTrigger.CHECK,
        transport=world.lovable,
        backup_set="",
        now=lambda: night.started_at + HOUR,
    )
    assert check.left_out is None and "left_out_undecided" not in check.counts
    assert not [line for line in lovable_sync.summary_lines(check) if "otsuseta" in line]
    assert lovable_left_out.latest().undecided == 1


def test_the_reasons_a_night_can_tell(world):
    from app.matters.deletion import delete_matter

    import_outside_cohort(world, [211])  # a Teema outside the cohorts holds the id
    delete_matter(matter=world.matter(ref(3)), actor=None)  # a tombstone
    _outside(world, 201, aasta=2098)
    _outside(world, 202, nr="")
    # Another topic of Lovable's carries the number of a followed one.
    world.lovable.put(source_id(ref(203)), lovable_row(ref(1), operatiivne_ulatus=False), version=1)
    run = world.run()
    found = {t["id"]: t["reason"] for t in run.left_out["topics"]}
    assert found == {
        source_id(ref(211)): inventory.EXACT_NOT_ENROLLED,
        source_id(ref(3)): inventory.TOMBSTONE_UUID,
        source_id(ref(201)): inventory.REFERENCE_YEAR_MISMATCH,
        source_id(ref(202)): inventory.NO_VALID_REFERENCE,
        source_id(ref(203)): inventory.SOURCE_REFERENCE_SHARED,
    }


def test_a_reason_only_a_full_reading_tells_comes_from_the_stored_inventory(world):
    archive, renumbered = _outside(world, 201), _outside(world, 202)
    LovableInventoryRun.objects.create(
        trigger="LEDGER",
        taken_at=dt.datetime(2026, 11, 1, 12, tzinfo=dt.UTC),
        reader_version=inventory.INVENTORY_VERSION,
        rows=[
            {
                "source_id": archive,
                "reference": ref(201),
                "reason": inventory.ARCHIVE_PAGE_GUID,
            },
            {
                "source_id": renumbered,
                "reference": ref(299),
                "reason": inventory.NEAR_IDENTICAL_TITLE,
            },
        ],
    )
    run = world.run()
    assert _reasons(run) == {
        ref(201): inventory.ARCHIVE_PAGE_GUID,
        ref(202): lovable_left_out.NOT_KNOWN,
    }
    shown = {r.number: r.reason for r in sync_admin.left_out_list(lovable_left_out.latest()).rows}
    assert shown == {
        ref(201): "Arhiivis olemas, teemaga sidumata (inventuur 1.11.2026)",
        ref(202): "Teadmata",
    }


def test_a_topic_the_run_creates_is_not_left_out_and_a_waiting_one_is(world):
    _outside(world, 50, operatiivne_ulatus=True)
    waiting = world.run(max_new_topics=0)
    assert waiting.status == SyncRunStatus.REVIEW_ONLY
    assert _reasons(waiting) == {ref(50): lovable_left_out.AWAITING_CREATION}

    run = world.run()
    assert run.counts["new_topics_created"] == 1
    assert run.left_out["topics"] == []


def test_a_list_that_cannot_be_built_is_said_and_costs_the_run_nothing(world, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("näidis")

    _outside(world, 201)
    monkeypatch.setattr(lovable_left_out, "build", broken)
    run = world.run(trigger=SyncTrigger.SCHEDULED)
    assert (run.status, run.left_out) == (SyncRunStatus.SUCCEEDED, None)
    assert run.counts["outside_cohort"] == 1
    assert not lovable_left_out.left_out(run).clean
    assert "left out: not known" in _step(run).reason
    assert not lovable_sync.sync_health(now=run.started_at + HOUR).clean
    assert _warned(run) == ["Väljaspool sünkroonitavaid teemade loendit ei õnnestunud koostada."]


def test_every_reason_has_words():
    codes = [
        value
        for name, value in vars(inventory).items()
        if name.isupper() and isinstance(value, str) and value == name
    ]
    told = {c for c in codes if c.startswith(("EXACT", "TOMBSTONE", "REFERENCE", "NEAR", "NO_"))}
    told |= {inventory.UUID_ON_SEVERAL_TEEMAD, inventory.SOURCE_REFERENCE_SHARED}
    told |= {inventory.SAME_REFERENCE_NO_IDENTITY, *lovable_left_out.INVENTORY_ONLY}
    told |= {lovable_left_out.NOT_KNOWN, lovable_left_out.AWAITING_CREATION}
    assert [c for c in sorted(told) if sync_admin.left_out_reason(c) == c] == []


def test_haldus_shows_the_list_and_an_old_run_still_renders(world, settings, client):
    apply_admin_gate(settings)
    tech, secret = technical_admin(is_synthetic=False)  # the world allows real data
    admin = verified(client, tech, secret)
    LovableSyncRun.objects.update(left_out=None)
    for old in LovableSyncRun.objects.all():
        old.counts = {k: v for k, v in old.counts.items() if not k.startswith("left_out")}
        old.save(update_fields=["counts"])
    assert lovable_left_out.latest() is None
    for name in ("haldus:data_sync", "haldus:lovable", "haldus:data_sync_history"):
        assert admin.get(reverse(name)).status_code == 200
    assert "data-left-out" not in admin.get(reverse("haldus:data_sync")).content.decode()

    topic = _outside(world, 201)
    _outside(world, 202)
    _decide(world, topic, InventoryDecisionKind.EXCLUDE)
    world.run()
    page = admin.get(reverse("haldus:data_sync")).content.decode()
    assert "Väljaspool sünkroonitavaid: 2, otsuseta 1" in page
    # The undecided first; numbers only, never a title.
    assert page.index(ref(202)) < page.index(ref(201))
    assert "Jäta inventuurist välja" in page
    assert "Kontraktiteema" not in page
    assert "#valjaspool" in admin.get(reverse("haldus:lovable")).content.decode()
