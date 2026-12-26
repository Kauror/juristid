"""A removed `Menetluse link` frees its address for another link on the same Teema."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.core.errors import DomainError
from app.matters.models import MatterProceduralLink
from app.matters.procedural_link_services import (
    PROCEDURAL_LINK_DUPLICATE,
    correct_procedural_link,
    record_procedural_link,
)
from app.matters.removal import remove_matter_record

pytestmark = pytest.mark.django_db

FIRST = "https://eelnoud.valitsus.ee/main/mount/docList/synthetic-1"
SECOND = "https://eelnoud.valitsus.ee/main/mount/docList/synthetic-2"

BEFORE = ("matters", "0057_matter_aliases")
RELEASED = ("matters", "0058_procedural_link_address_released_on_removal")


def _add(matter, url, label=""):
    return record_procedural_link(
        matter=matter, kind="EIS", url=url, label=label, actor=matter.owner
    )


def _remove(matter, link):
    remove_matter_record(
        matter_id=matter.pk, kind_key="menetluslink", record_id=link.pk, actor=matter.owner
    )


def _correct(link, url, label=""):
    return correct_procedural_link(
        link=link, kind="EIS", url=url, label=label, actor=link.matter.owner
    )


def _one_address_removed_and_live(matter):
    removed = _add(matter, FIRST)
    _remove(matter, removed)
    live = _correct(_add(matter, SECOND), FIRST)
    return removed, live


def test_a_link_is_corrected_onto_an_address_removed_earlier(normal_matter):
    removed, live = _one_address_removed_and_live(normal_matter)

    live.refresh_from_db()
    removed.refresh_from_db()
    assert live.url == FIRST and live.removed_at is None
    assert removed.url == FIRST and removed.removed_at is not None
    assert list(MatterProceduralLink.objects.visible_to(normal_matter.owner)) == [live]


def test_a_live_link_still_holds_its_address(normal_matter):
    _add(normal_matter, FIRST)
    second = _add(normal_matter, SECOND)

    with pytest.raises(DomainError) as refused:
        _correct(second, FIRST)
    assert str(refused.value) == PROCEDURAL_LINK_DUPLICATE
    with pytest.raises(IntegrityError), transaction.atomic():
        MatterProceduralLink.objects.filter(pk=second.pk).update(url=FIRST)


def test_adding_the_address_again_meets_the_live_link_first(normal_matter):
    removed, live = _one_address_removed_and_live(normal_matter)
    recorded = ChangeEvent.objects.filter(
        matter=normal_matter, event_type=ChangeEventType.PROCEDURAL_LINK_RECORDED
    )
    before = recorded.count()

    assert _add(normal_matter, FIRST).pk == live.pk
    assert recorded.count() == before
    with pytest.raises(DomainError) as refused:
        _add(normal_matter, FIRST, label="Teine nimi")
    assert str(refused.value) == PROCEDURAL_LINK_DUPLICATE
    removed.refresh_from_db()
    assert removed.removed_at is not None


def test_when_all_are_removed_the_last_one_comes_back(normal_matter):
    removed, live = _one_address_removed_and_live(normal_matter)
    _remove(normal_matter, live)

    assert _add(normal_matter, FIRST).pk == live.pk
    removed.refresh_from_db()
    assert removed.removed_at is not None


@pytest.mark.parametrize("bring_back", [True, False])
def test_an_address_taken_at_the_same_moment_is_answered_in_words(
    normal_matter, monkeypatch, bring_back
):
    """The question found the address free; the database, a moment later, did not."""
    removed, live = _one_address_removed_and_live(normal_matter)
    third = _add(normal_matter, SECOND)
    if bring_back:
        original = MatterProceduralLink.objects.filter
        answers = [original(pk=removed.pk)]
        monkeypatch.setattr(
            MatterProceduralLink.objects,
            "select_for_update",
            lambda **_: type("Found", (), {"filter": lambda self, **__: answers[0]})(),
        )
        assert _add(normal_matter, FIRST).pk == live.pk
    else:
        monkeypatch.setattr(
            MatterProceduralLink.objects, "live", lambda: MatterProceduralLink.objects.none()
        )
        with pytest.raises(DomainError) as refused:
            _correct(third, FIRST)
        assert str(refused.value) == PROCEDURAL_LINK_DUPLICATE
    monkeypatch.undo()
    assert MatterProceduralLink.objects.live().get(url=FIRST).pk == live.pk


def _migrate_to(target: tuple[str, str]) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate([target])


def _leaf() -> tuple[str, str]:
    (leaf,) = MigrationExecutor(connection).loader.graph.leaf_nodes("matters")
    return leaf


def test_the_migration_goes_back_and_forward_over_rows(normal_matter):
    leaf = _leaf()
    removed = _add(normal_matter, FIRST)
    _remove(normal_matter, removed)
    live = _add(normal_matter, SECOND)

    _migrate_to(BEFORE)
    with pytest.raises(IntegrityError), transaction.atomic():
        MatterProceduralLink.objects.filter(pk=live.pk).update(url=FIRST)

    _migrate_to(RELEASED)
    MatterProceduralLink.objects.filter(pk=live.pk).update(url=FIRST)
    assert MatterProceduralLink.objects.filter(matter=normal_matter, url=FIRST).count() == 2

    # The narrower rule cannot hold these two rows: going back refuses, changing nothing.
    with pytest.raises(IntegrityError), transaction.atomic():
        _migrate_to(BEFORE)
    assert MatterProceduralLink.objects.filter(matter=normal_matter, url=FIRST).count() == 2
    _migrate_to(leaf)
