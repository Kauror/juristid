"""A register that was down is read back to its last read night (ADR 0218 §1)."""

from __future__ import annotations

import datetime as dt

import pytest
from django.test import override_settings
from django.utils import timezone

from app.register_watch import candidates
from app.register_watch.models import SweepRun, WatchSource
from app.register_watch.sources import adr, pdr, riigikogu
from app.register_watch.sources.http import FetchError
from app.register_watch.sources.items import Item

pytestmark = pytest.mark.django_db

SOURCE = WatchSource.ADR_MKM
FAILED = {"allikas": SOURCE.label, "viga": "vastas 503"}


def _night(days_ago: int, errors: list[dict] | None = None) -> None:
    started = timezone.now() - dt.timedelta(days=days_ago)
    SweepRun.objects.create(started_at=started, finished_at=started, errors=errors or [])


def _start(source: WatchSource = SOURCE) -> int:
    """How many days back tonight reads."""
    today = timezone.localdate()
    return (today - candidates._window_start(source, today=today)).days


def test_the_usual_night_reads_four_days():
    assert _start() == 4
    _night(1)
    assert _start() == 4


@pytest.mark.parametrize(
    "error",
    [
        FAILED,
        FAILED | {"osaline": True, "otsisõna": True},
        {"viga": "Otsing katkes", "katkes": True},
        {"viga": "Otsing peatus", "ajapiir": True, "lugemata": [SOURCE.value]},
    ],
)
def test_nights_without_the_register_are_read_later(error):
    _night(11)
    for ago in range(1, 11):
        _night(ago, [error])
    assert _start() == 14
    # A partly read answer, or another register's failure, is not a missed night.
    _night(0, [FAILED | {"osaline": True}])
    assert _start() == 4


def test_another_register_keeps_its_own_window():
    _night(11)
    _night(10, [FAILED])
    _night(1, [FAILED])
    assert _start(WatchSource.ADR_RAM) == 4


def test_the_reach_has_an_end():
    for ago in (90, 59, 1):
        _night(ago, [FAILED])
    assert _start() == candidates.CATCH_UP_DAYS


@override_settings(REGISTER_SWEEP=True)
def test_a_draft_published_during_the_outage_is_listed(monkeypatch):
    today = timezone.localdate()
    published = Item("adr:mkm:1", "Näidisseaduse eelnõu", today - dt.timedelta(days=8))

    def down(*args, **kwargs):
        raise FetchError("vastas 503")

    def search_all(register, words, *, since, max_pages=3):
        shown = register is adr.MKM and published.occurred_on >= since
        return [published] if shown else []

    monkeypatch.setattr(riigikogu, "recent_drafts", down)
    monkeypatch.setattr(pdr, "search_all", down)
    monkeypatch.setattr(adr, "search_all", search_all)
    _night(9)
    for ago in range(1, 9):
        _night(ago, [FAILED])

    assert candidates.sweep(use_ai=False).candidates_new == 1
