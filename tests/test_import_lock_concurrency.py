"""A lawyer's save on a Matter an import holds does not wait for the import (AUD-043).

Real threads and two connections. The policy-area apply is paused inside its
transaction, holding a Matter it names; meanwhile a second connection
inserts a row that references one of them — the `ChangeEvent` every save, upload
and search refresh writes. That insert takes `FOR KEY SHARE` on the Matter,
which the apply's old `FOR UPDATE` blocked for the whole batch and the
interactive strength, `FOR NO KEY UPDATE`, does not.

Two connections only (this machine's emulated PostgreSQL will not start many
backends at once).
"""

from __future__ import annotations

import threading

import pytest
from django.db import connections, transaction

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.audit.services import record_change_event
from app.legacy_import import onenote_policy_areas
from app.legacy_import.onenote_policy_areas import apply_policy_area_plan, build_policy_area_plan
from app.matters.models import Matter
from tests import factories
from tests.test_onenote_policy_area_enrichment import TAX_SECTION, _area, _link, _page

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)


def test_a_child_insert_completes_while_an_apply_holds_the_matter(monkeypatch):
    _area(TAX_SECTION, "maksundus")
    held_id = factories.MatterFactory().pk
    _link(Matter.objects.get(pk=held_id), _page(key="a", section=TAX_SECTION))
    plan = build_policy_area_plan()

    holding = threading.Event()
    release = threading.Event()
    real_add = onenote_policy_areas.add_source_derived_policy_areas

    def add_and_hold(**kwargs):
        result = real_add(**kwargs)
        if not holding.is_set():
            holding.set()
            release.wait(timeout=30)
        return result

    monkeypatch.setattr(onenote_policy_areas, "add_source_derived_policy_areas", add_and_hold)
    errors: list[BaseException] = []

    def apply() -> None:
        try:
            apply_policy_area_plan(plan, expect_plan_sha256=plan.digest)
        except BaseException as error:
            errors.append(error)
        finally:
            connections.close_all()

    applier = threading.Thread(target=apply)
    applier.start()
    try:
        assert holding.wait(timeout=30), "the apply never reached its first write"

        inserted = threading.Event()

        def insert_child() -> None:
            try:
                with transaction.atomic():
                    record_change_event(
                        event_type=ChangeEventType.MATTER_TITLE_CHANGED,
                        matter=Matter.objects.get(pk=held_id),
                        summary="Samaaegne salvestus",
                    )
                inserted.set()
            finally:
                connections.close_all()

        writer = threading.Thread(target=insert_child)
        writer.start()
        # The apply still holds every lock it took; the insert must not wait.
        assert inserted.wait(timeout=15), "a child insert waited for the import"
        writer.join(timeout=15)
    finally:
        release.set()
        applier.join(timeout=60)

    assert errors == []
    assert ChangeEvent.objects.filter(matter_id=held_id, summary="Samaaegne salvestus").exists()
