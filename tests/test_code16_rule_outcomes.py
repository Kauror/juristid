# ruff: noqa: F811 - pytest fixtures imported from the sync suites are used as arguments
"""CODE-16 (audit r99) remainder: outcome tests for two surviving rule mutants.

* M09 — `department_dashboard.closed_matters` without ``record_mode=FULL``: no
  test put an archive closure inside an Osakond window.
* M28/M28b — the night's whole `_plan_archive` call for a tombstoned Teema
  removed: 412 sync tests stayed green (QA26-TEST-05).

The other survivors are covered elsewhere: M12 in
`tests/test_r101_closed_teema_deadline.py` and `tests/test_r103_pk07_ops_health.py`
(CODE-10), M29 there too (CODE-07); M22/M25 wait for owner decision J-15 D3/D4.
Every title and name is invented.
"""

from __future__ import annotations

import pytest
from django.utils import timezone

from app.legacy_import.lovable_sync_models import SyncOutcome
from app.matters.models import Matter
from app.workflow.models import NextAction
from tests import factories
from tests.test_lovable_pilot import pilot_on, world  # noqa: F401
from tests.test_r4_authority import _at, _decisions, _matter, _run, reference  # noqa: F401

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# CODE-16 M09 — an archive closure inside an Osakond window is not «Lõpetatud»
# ---------------------------------------------------------------------------


def test_an_archive_closure_in_the_window_is_not_a_closed_teema(department_head, specialist):
    """CODE-16 M09: Tehtud's «suletud» and Muudatused' «Lõpetatud teemad» count
    current work only; an archive row closed inside the window is not one."""
    from app.matters import department_changes as dc
    from app.matters import department_dashboard as dd
    from app.matters.closure_services import close_matter
    from app.matters.enums import RecordMode
    from app.workflow.enums import Disposition

    native = factories.MatterFactory(owner=specialist)
    close_matter(matter=native, disposition=Disposition.MONITORING_STOPPED, actor=specialist)
    archive = factories.ArchiveMatterFactory()
    Matter.all_objects.filter(pk=archive.pk).update(
        is_open=False, closed_at=timezone.now(), disposition=Disposition.MONITORING_STOPPED
    )
    archive.refresh_from_db()
    assert archive.record_mode == RecordMode.ARCHIVE and not archive.is_open

    changes = dc.build_changes(department_head)
    closed = dd.closed_matters(
        department_head, since=changes.period.start, until=changes.period.end
    )
    assert list(closed.values_list("pk", flat=True)) == [native.pk]
    assert changes.outputs is not None and changes.outputs.closed == 1


# ---------------------------------------------------------------------------
# CODE-16 M28 — a tombstoned Teema through a night
# ---------------------------------------------------------------------------


def test_a_tombstoned_teema_is_planned_by_the_earlier_rules_and_written_nothing(reference):
    """CODE-16 M28/M28b (QA26-TEST-05). Lovable changes a deleted Teema's title and
    step: the night still plans it — every change recorded for a person's review,
    none of it written — rather than skipping it silently."""
    from app.audit.models import ChangeEvent

    matter = _matter("2026_238")
    Matter.all_objects.filter(pk=matter.pk).update(deleted_at=timezone.now())
    before = Matter.all_objects.values("title").get(pk=matter.pk)
    steps = list(NextAction.objects.filter(matter=matter).values_list("pk", "text", "status"))
    events = ChangeEvent.objects.filter(matter_id=matter.pk).count()
    reference["source"].edit(
        "2026_238", teema="Uus pealkiri Lovable'ist", jargmiseks="Saadan arvamuse"
    )

    run = _run(reference, at=_at(0))

    found = _decisions(run, "2026_238")
    assert {"title", "next_action_text"} <= set(found), sorted(found)
    assert all(d.outcome != SyncOutcome.APPLIED for d in found.values())
    assert Matter.all_objects.values("title").get(pk=matter.pk) == before
    assert (
        list(NextAction.objects.filter(matter=matter).values_list("pk", "text", "status")) == steps
    )
    assert ChangeEvent.objects.filter(matter_id=matter.pk).count() == events
