"""A register that was down is read back to its last read night (ADR 0218 §1)."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from django.utils import timezone

from app.register_watch import candidate_notices, candidates
from app.register_watch.models import SweepRun, TopicCandidate, WatchSource
from app.register_watch.sources import adr, http, pdr, riigikogu
from app.register_watch.sources.http import FetchError
from app.register_watch.sources.items import Found, Item

pytestmark = pytest.mark.django_db

SOURCE = WatchSource.ADR_MKM
FAILED = {"allikas": SOURCE.label, "viga": "vastas 503"}
WORDS = candidates.ADR_SWEEP_WORDS
ADR_SEARCH_ALL = adr.search_all


def _night(days_ago: int, errors: list[dict] | None = None) -> None:
    started = timezone.now() - dt.timedelta(days=days_ago)
    SweepRun.objects.create(started_at=started, finished_at=started, errors=errors or [])


def _back(source: WatchSource = SOURCE) -> int | None:
    """How many days back tonight reaches beyond the usual window, if it does."""
    today = timezone.localdate()
    owed = candidates._owed(source, today=today)
    return None if owed is None else (today - owed.since).days


def _days_ago(days: int) -> dt.date:
    return timezone.localdate() - dt.timedelta(days=days)


@pytest.fixture(autouse=True)
def registers(settings, monkeypatch) -> dict[str, Any]:
    """Every register answers with nothing; a test puts one's own search in its place."""
    settings.REGISTER_SWEEP = True
    monkeypatch.setattr(riigikogu, "recent_drafts", lambda since: [])
    monkeypatch.setattr(pdr, "search_all", lambda *args, **kwargs: [])
    monkeypatch.setattr(adr, "search_all", lambda *args, **kwargs: [])
    monkeypatch.setattr("app.register_watch.coverage.is_silent", lambda *args, **kwargs: False)


def test_the_usual_night_owes_nothing():
    assert _back() is None
    _night(1)
    assert _back() is None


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
    assert _back() == 14
    # A partly read answer, or another register's failure, is not a missed night.
    _night(0, [FAILED | {"osaline": True}])
    assert _back() is None


def test_another_register_keeps_its_own_window():
    _night(11)
    _night(10, [FAILED])
    _night(1, [FAILED])
    assert _back(WatchSource.ADR_RAM) is None


def test_logs_written_before_the_reach_existed():
    """The earlier shape: no list of what was left, and no mark of a failed word."""
    partial = {"allikas": WatchSource.ADR_RAM.label, "viga": "«eelnõu»: 503", "osaline": True}
    claude = {"allikas": "Claude", "viga": "1 päringut ebaõnnestus"}
    for ago in range(1, 90):
        _night(ago, [FAILED, partial, claude])
    # One that failed every night goes as far back as the reach allows; the others nowhere.
    assert _back() == candidates.CATCH_UP_DAYS
    assert {s: _back(s) for s in candidates._WORDS if s != SOURCE} == {
        s: None for s in candidates._WORDS if s != SOURCE
    }
    # Which registers a stopped night left out was not written: it counts for none of them.
    _night(0, [{"viga": "Otsing peatus", "ajapiir": True}])
    assert _back(WatchSource.ADR_RAM) is None
    SweepRun.objects.filter(started_at__date__gte=_days_ago(2)).update(
        errors=[{"viga": "Otsing peatus", "ajapiir": True}]
    )
    assert _back(WatchSource.ADR_RAM) == 6


def _outage(days: int) -> None:
    _night(days)
    for ago in range(1, days):
        _night(ago, [FAILED])


def test_a_draft_published_during_the_outage_is_listed(monkeypatch):
    published = Item("adr:mkm:1", "Näidisseaduse eelnõu", _days_ago(8))

    def search_all(register, words, *, since, **pages):
        shown = register is adr.MKM and published.occurred_on >= since
        return [published] if shown else []

    monkeypatch.setattr(adr, "search_all", search_all)
    _outage(9)

    assert candidates.sweep(use_ai=False).candidates_new == 1
    assert _back() is None


def _long_register(monkeypatch, pages: int) -> list[int]:
    """MKM's search over ``pages`` full pages, one day a page; the pages asked for."""
    asked: list[int] = []

    def search(register, words, *, since, page_number=1):
        if register is not adr.MKM or words != "eelnõu":
            return Found([], reported=0)
        asked.append(page_number)
        rows = [
            Item(f"adr:mkm:{page_number}-{n}", f"Seadus{page_number}x{n} eelnõu", _days_ago(day))
            for n in range(adr.PAGE_SIZE)
            if (day := page_number + 1) and _days_ago(day) >= since and page_number <= pages
        ]
        return Found(rows, reported=pages * adr.PAGE_SIZE, rows=len(rows))

    monkeypatch.setattr(adr, "search", search)
    return asked


@pytest.fixture
def real_search(registers, monkeypatch):
    """The registers' own paging over the test's `adr.search`."""
    monkeypatch.setattr(adr, "search_all", ADR_SEARCH_ALL)


def test_what_one_night_does_not_reach_the_next_reads_on_from(real_search, monkeypatch):
    monkeypatch.setattr(candidates, "CATCH_UP_PAGES", 4)
    asked = _long_register(monkeypatch, pages=10)
    _outage(20)

    first = candidates.sweep(use_ai=False)
    assert max(asked) == 4
    (left,) = [e["jätkub"] for e in first.errors if "jätkub" in e]
    assert left["lehed"] == {"eelnõu": 5}
    SweepRun.objects.filter(pk=first.pk).update(started_at=timezone.now() - dt.timedelta(days=1))

    asked.clear()
    second = candidates.sweep(use_ai=False)
    # The usual window's pages, then on from the fifth.
    assert [n for n in asked if n > 3] == [5, 6, 7, 8]
    SweepRun.objects.filter(pk=second.pk).update(started_at=timezone.now() - dt.timedelta(hours=1))
    third = candidates.sweep(use_ai=False)
    assert not [e for e in third.errors if "jätkub" in e]
    assert TopicCandidate.objects.count() == 10 * adr.PAGE_SIZE
    assert _back() is None


def test_catching_up_waits_when_the_nights_time_is_short(real_search, monkeypatch):
    asked = _long_register(monkeypatch, pages=10)
    _outage(20)
    with http.run_deadline(candidates.CATCH_UP_LEAVES - 1):
        run = candidates.sweep(use_ai=False)
    assert run.sources_read == len(candidates._WORDS) + 1
    assert max(asked) == 3
    (left,) = [e["jätkub"] for e in run.errors if "jätkub" in e]
    assert left["lehed"] == dict.fromkeys(WORDS, 1)


def test_a_page_that_fails_is_where_the_next_night_begins(real_search, monkeypatch):
    _long_register(monkeypatch, pages=10)
    whole = adr.search

    def search(register, words, *, since, page_number=1):
        if page_number == 6:
            raise FetchError("vastas 503")
        return whole(register, words, since=since, page_number=page_number)

    monkeypatch.setattr(adr, "search", search)
    _outage(20)
    run = candidates.sweep(use_ai=False)
    (left,) = [e["jätkub"] for e in run.errors if "jätkub" in e]
    assert left["lehed"] == {"eelnõu": 6}


def test_what_a_long_window_did_not_hold_is_said_on_the_run(monkeypatch):
    def recent_drafts(since):
        long_window = since < _days_ago(candidates.SWEEP_DAYS)
        return Found([], reported=130 if long_window else 0)

    monkeypatch.setattr(riigikogu, "recent_drafts", recent_drafts)
    _night(20)
    for ago in range(1, 20):
        _night(ago, [{"allikas": WatchSource.RIIGIKOGU.label, "viga": "vastas 503"}])
    run = candidates.sweep(use_ai=False)
    (line,) = run.errors
    assert line["allikas"] == WatchSource.RIIGIKOGU.label
    assert "130" in line["viga"]
    assert _back(WatchSource.RIIGIKOGU) is None


def test_a_long_search_of_the_other_registers_reads_on_too(monkeypatch):
    monkeypatch.undo()
    asked: list[int] = []

    def search(register, text, *, offset=0):
        asked.append(offset)
        day = _days_ago(offset // pdr.PAGE)
        return Found([Item(f"doc:{offset}", "Eelnõu", day)], rows=pdr.PAGE, oldest=day)

    monkeypatch.setattr(pdr, "search", search)
    first = pdr.search_all(pdr.KLIM, "eelnõu", since=_days_ago(4), max_pages=3)
    assert (asked, first.next_page) == ([0, 50, 100], 4)
    asked.clear()
    rest = pdr.search_all(pdr.KLIM, "eelnõu", since=_days_ago(4), max_pages=9, first_page=4)
    assert (asked, rest.next_page) == ([150, 200, 250], None)


def test_the_bell_counts_only_the_recent_drafts_of_an_outage(real_search, monkeypatch):
    told: list[int] = []
    monkeypatch.setattr(candidate_notices, "notify", told.append)
    _long_register(monkeypatch, pages=20)
    _outage(30)

    run = candidates.sweep(use_ai=False)

    # A page a day from the second day back, twenty drafts each.
    assert told == [(candidates.BELL_DAYS - 1) * adr.PAGE_SIZE]
    assert run.candidates_new > told[0]


def test_a_draft_with_two_recent_papers_rings_once(monkeypatch):
    told: list[int] = []
    monkeypatch.setattr(candidate_notices, "notify", told.append)
    papers = [Item(f"adr:mkm:{n}", "Näidisseaduse eelnõu", _days_ago(n)) for n in (1, 2)]
    monkeypatch.setattr(
        adr, "search_all", lambda register, *a, **k: papers if register is adr.MKM else []
    )
    candidates.sweep(use_ai=False)
    assert TopicCandidate.objects.get().items.count() == 2
    assert told == [1]


@pytest.mark.parametrize("fault", [FetchError("vastas 503"), ValueError("vigane rida")])
def test_a_fault_while_catching_up_is_named_on_the_run(monkeypatch, fault):
    def _fails(*_args: object) -> None:
        raise fault

    monkeypatch.setattr(candidates, "_read_owed", _fails)
    _outage(9)
    [line] = candidates.sweep(use_ai=False).errors
    assert str(fault) in line["viga"] and http.OUT_OF_TIME not in line["viga"]
    assert line["jätkub"]["lehed"]


# -- the same night's second try ------------------------------------------------------


def _faults(monkeypatch, faults: dict[str, int], items: list[Item], status: int = 500):
    """Kliima's search fails ``faults[word]`` times before it answers ``items``; the words asked."""
    asked: list[str] = []

    def search_all(register, word, *, since, **pages):
        if register is not pdr.KLIM:
            return []
        asked.append(word)
        if faults.get(word, 0) > 0:
            faults[word] -= 1
            raise FetchError(f"adr.envir.ee vastas {status}", status=status)
        return items if word == "eelnõu" else []

    monkeypatch.setattr(pdr, "search_all", search_all)
    return asked


DRAFT = "Näidisseaduse eelnõu"


def test_a_register_that_failed_is_read_after_the_others_and_told_once(monkeypatch):
    told: list[int] = []
    judged: list[int] = []
    monkeypatch.setattr(candidate_notices, "notify", told.append)
    monkeypatch.setattr(
        "app.register_watch.candidates_ai.judge_unjudged",
        lambda usage, client=None: judged.append(TopicCandidate.objects.count()),
    )
    both = dict.fromkeys(candidates.SWEEP_WORDS, 1)
    asked = _faults(monkeypatch, both, [Item("doc:1", DRAFT, _days_ago(1))])

    run = candidates.sweep()

    assert asked == [*candidates.SWEEP_WORDS] * 2
    assert run.errors == [] and run.sources_read == len(candidates._WORDS) + 1
    assert run.candidates_new == 1
    # The model and the bell come after the second try, once.
    assert judged == [1] and told == [1]


def test_a_register_that_fails_twice_stays_the_nights_error(monkeypatch):
    both = dict.fromkeys(candidates.SWEEP_WORDS, 9)
    asked = _faults(monkeypatch, both, [])

    run = candidates.sweep(use_ai=False)

    assert len(asked) == 4
    label = WatchSource.KLIM_REGISTER.label
    assert run.errors == [{"allikas": label, "viga": "adr.envir.ee vastas 500"}]
    assert run.sources_read == len(candidates._WORDS)
    assert _back(WatchSource.KLIM_REGISTER) is None  # one night: still inside the next window
    assert not candidates._was_read(WatchSource.KLIM_REGISTER, run)


def test_one_failed_word_is_read_again_and_the_register_counts_once(monkeypatch):
    papers = [Item("doc:1", DRAFT, _days_ago(1))]
    _faults(monkeypatch, {"väljatöötamiskavatsus": 1}, papers)

    run = candidates.sweep(use_ai=False)

    assert run.errors == [] and run.sources_read == len(candidates._WORDS) + 1
    assert (run.items_new, run.candidates_new) == (1, 1)


def test_a_worse_second_try_keeps_what_the_first_one_read(monkeypatch):
    left = iter([False, True, True, True])  # word 1 reads, word 2 fails; then both fail

    def search_all(register, word, *, since, **pages):
        if register is pdr.KLIM and next(left):
            raise FetchError("adr.envir.ee vastas 500", status=500)
        return []

    monkeypatch.setattr(pdr, "search_all", search_all)

    run = candidates.sweep(use_ai=False)

    (line,) = run.errors
    assert line["osaline"] and line["otsisõna"]
    assert run.sources_read == len(candidates._WORDS) + 1


def test_a_refusal_is_not_asked_again(monkeypatch):
    asked = _faults(monkeypatch, dict.fromkeys(candidates.SWEEP_WORDS, 1), [], status=404)
    assert len(candidates.sweep(use_ai=False).errors) == 1
    assert len(asked) == 2
