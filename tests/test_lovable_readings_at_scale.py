"""What the nightly readings keep in memory and how often they walk a list; a refusal's trace.

Everything runs on invented registers; nothing leaves the process.
"""

from __future__ import annotations

import datetime as dt

import pytest

from app.audit.models import SecurityAuditEvent
from app.legacy_import import lovable_observation, sync_admin
from app.legacy_import.parity import oracle
from tests import factories
from tests.lovable_contract.test_parity_fresh import _empty_view
from tests.test_lovable_observation_collector import (  # noqa: F401
    NIGHT,
    _observe,
    _register,
    observing,
)

pytestmark = pytest.mark.django_db


def test_older_readings_are_kept_as_the_ids_they_saw(observing, monkeypatch):  # noqa: F811
    source = _register()
    for days in (3, 2, 1):
        _observe(source, NIGHT - dt.timedelta(days=days))
    kept: list[dict] = []
    real = lovable_observation.compare

    def compare(run, document, baseline, older, **kwargs):
        kept.extend(older)
        return real(run, document, baseline, older, **kwargs)

    monkeypatch.setattr(lovable_observation, "compare", compare)
    _observe(source, NIGHT)

    assert len(kept) == 2
    for reading in kept:
        assert set(reading) == {"index"}
        assert reading["index"] and all(set(entry) == {"id"} for entry in reading["index"])


class _Walked(list):
    walks = 0

    def __iter__(self):
        self.walks += 1
        return super().__iter__()


def test_the_comparison_walks_each_list_once():
    view = _empty_view()
    view.stage_links, view.commencements = _Walked(), _Walked()
    oracle.compare(view, today=dt.date(2099, 1, 1), references=[])
    assert (view.stage_links.walks, view.commencements.walks) == (1, 1)


def test_a_refused_removal_of_an_owner_name_stays_in_the_log():
    admin = factories.UserFactory()
    with pytest.raises(sync_admin.SyncRequestRefused):
        sync_admin.unpin_owner_name(admin, alias_id=None)
    (event,) = SecurityAuditEvent.objects.filter(detail__action="DATA_SYNC_REQUEST_REFUSED")
    assert (event.succeeded, event.detail["code"]) == (False, "NOT_FOUND")
