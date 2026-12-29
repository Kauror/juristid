"""A register's answer that changed shape, or was cut short, is never «nothing new».

Audit r99 (INTB-01, INTB-02, INTB-03). Every answer below is synthetic and travels
the real `sources.http` door (status mapping, JSON parsing) through the test
door of `tests/test_register_watch.py`, or the Riigikogu client with its
`get_json` replaced: nothing leaves the machine.

A source can answer HTTP 200 with a well-formed envelope and still have changed:
renamed row fields, absolute links, a foreign JSON shape. Before r101 each of
these read as an empty answer, and the night was green. Now an answer whose
rows cannot be read is a `FetchError` the run records; an answer read only in
part keeps what it gave and puts an «osaline» line on the run, so the nightly
verdict is PARTIAL and the Monitooring page says the search was incomplete.
"""

from __future__ import annotations

import datetime as dt
import json
import types
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from django.test import Client
from django.utils import timezone

from app.core import nightly_outcome
from app.register_watch import candidates, coverage, watch
from app.register_watch.models import SweepRun, TargetOrigin, WatchSource, WatchTarget
from app.register_watch.sources import adr, http, pdr, riigikogu, valitsus
from app.register_watch.sources.http import FetchError
from app.register_watch.sources.items import Found, Item
from tests.test_register_watch import _Opener, _Response

TODAY = dt.date(2026, 11, 29)
SINCE = TODAY - dt.timedelta(days=candidates.SWEEP_DAYS)


@pytest.fixture
def door(monkeypatch, settings):
    """`http` with the switch on and the network replaced (as in test_register_watch)."""
    settings.REGISTER_WATCH_FETCH = True
    monkeypatch.setattr(http, "_last_call", {})
    monkeypatch.setattr(http.time, "monotonic", lambda: 1000.0)
    monkeypatch.setattr(http.time, "sleep", lambda s: None)

    def use(outcome):
        opener = _Opener(outcome)
        monkeypatch.setattr(http, "_OPENER", opener)
        monkeypatch.setattr(http, "_FORM_OPENER", opener)
        return opener

    return types.SimpleNamespace(use=use)


def _json(body: object) -> _Response:
    return _Response(json.dumps(body).encode())


# -- PDR (HTM, Kliima) -----------------------------------------------------------------


def _pdr_rows(n: int, day: str = "2026-11-27") -> list[dict[str, str]]:
    return [{"id": f"id{i}", "title": f"Eelnõu {i}", "regDate": day} for i in range(n)]


def test_pdr_rows_with_renamed_fields_are_a_failure_not_nothing_new(door):
    rows = [{"uuid": f"u{i}", "name": f"Eelnõu {i}", "regDate": "2026-11-27"} for i in range(7)]
    door.use(_json({"recordsFiltered": 7, "data": rows}))
    with pytest.raises(FetchError, match="võõra kujuga"):
        pdr.search(pdr.HTM, "eelnõu")


def test_pdr_counting_matches_but_listing_none_is_a_failure(door):
    door.use(_json({"recordsFiltered": 12, "data": []}))
    with pytest.raises(FetchError, match="loendas 12"):
        pdr.search(pdr.KLIM, "eelnõu")


def test_pdr_genuinely_empty_is_still_nothing_new(door):
    door.use(_json({"recordsFiltered": 0, "data": []}))
    found = pdr.search(pdr.HTM, "eelnõu")
    assert found == [] and found.unread == 0 and found.short == 0


def test_pdr_one_unreadable_row_is_counted_and_the_rest_kept(door):
    rows = [*_pdr_rows(3), {"id": "x9", "regDate": "2026-11-27"}]
    door.use(_json({"recordsFiltered": 4, "data": rows}))
    found = pdr.search(pdr.HTM, "eelnõu")
    assert [item.external_id for item in found] == ["doc:id0", "doc:id1", "doc:id2"]
    assert found.unread == 1


def test_pdr_keeps_the_count_it_reports_beyond_one_page(door):
    door.use(_json({"recordsFiltered": 180, "data": _pdr_rows(pdr.PAGE)}))
    found = pdr.search(pdr.HTM, "eelnõu")
    assert len(found) == pdr.PAGE
    assert (found.reported, found.rows, found.short) == (180, pdr.PAGE, 130)


# -- PDR pages: the Kliima «eelnõu» answer of 2026-12-04 (TQ-D1-01) ----------------------
#
# The fixtures keep the real answer's day distribution (50 rows from 3.12 back to
# only 30.11, then 50 more back to 25.11) with synthetic ids and titles.

FIXTURES = Path(__file__).parent / "fixtures" / "pdr"
KLIIMA_NIGHT = dt.date(2026, 12, 4)
KLIIMA_SINCE = KLIIMA_NIGHT - dt.timedelta(days=candidates.SWEEP_DAYS)


class _Pages:
    """An opener that answers each ``offset`` with its own page (empty beyond them)."""

    def __init__(self, pages: list[bytes]):
        self.pages = pages
        self.offsets: list[int] = []

    def open(self, request, timeout=None):
        query = parse_qs(urlsplit(request.full_url).query)
        offset = int(query["offset"][0])
        self.offsets.append(offset)
        index = offset // pdr.PAGE
        if index < len(self.pages):
            return _Response(self.pages[index])
        return _json({"recordsFiltered": 52226, "data": []})


def _kliima_pages() -> list[bytes]:
    return [(FIXTURES / f"kliima-eelnou-2026-12-04-{n}.json").read_bytes() for n in ("p0", "p1")]


@pytest.fixture
def pages(door, monkeypatch):
    def use(bodies: list[bytes]) -> _Pages:
        opener = _Pages(bodies)
        monkeypatch.setattr(http, "_OPENER", opener)
        return opener

    return use


def test_kliima_first_page_alone_ends_inside_the_window():
    """The production night of 4.12: one page of 50 reached back only to 30.11."""
    page = json.loads(_kliima_pages()[0])
    days = {row["regDate"][:10] for row in page["data"]}
    assert min(days) == KLIIMA_SINCE.isoformat()


def test_pdr_sweep_reads_the_next_page_until_one_reaches_back_past_the_window(pages):
    opener = pages(_kliima_pages())
    found = pdr.search_all(pdr.KLIM, "eelnõu", since=KLIIMA_SINCE)
    assert opener.offsets == [0, pdr.PAGE]
    assert len(found) == 2 * pdr.PAGE and found.rows == 2 * pdr.PAGE
    assert found.reported == 52226 and found.oldest == dt.date(2026, 11, 25)
    assert candidates.shortfalls(WatchSource.KLIM_REGISTER, [found], since=KLIIMA_SINCE) == []


def test_pdr_sweep_stops_at_a_page_that_already_reaches_back(pages):
    opener = pages(
        [_json({"recordsFiltered": 900, "data": _pdr_rows(pdr.PAGE, "2026-11-01")}).body]
    )
    found = pdr.search_all(pdr.KLIM, "eelnõu", since=KLIIMA_SINCE)
    assert opener.offsets == [0] and len(found) == pdr.PAGE


def test_pdr_sweep_stops_at_a_short_page(pages):
    opener = pages([_json({"recordsFiltered": 7, "data": _pdr_rows(7, "2026-12-03")}).body])
    found = pdr.search_all(pdr.KLIM, "eelnõu", since=KLIIMA_SINCE)
    assert opener.offsets == [0] and (len(found), found.short) == (7, 0)


def test_pdr_sweep_stops_at_its_page_budget_and_says_so(pages):
    """Three full pages still inside the window: read no further, and the night is PARTIAL."""
    full = _json({"recordsFiltered": 52226, "data": _pdr_rows(pdr.PAGE, "2026-12-02")}).body
    opener = pages([full] * (pdr.MAX_PAGES + 2))
    found = pdr.search_all(pdr.KLIM, "eelnõu", since=KLIIMA_SINCE)
    assert opener.offsets == [n * pdr.PAGE for n in range(pdr.MAX_PAGES)]
    [line] = candidates.shortfalls(WatchSource.KLIM_REGISTER, [found], since=KLIIMA_SINCE)
    assert line == (
        f"loeti {pdr.MAX_PAGES * pdr.PAGE} uusimat dokumenti, mis ei ulatunud tagasi "
        "30.11.2026-ni; vanemad jäid lugemata"
    )


def test_pdr_sweep_keeps_page_one_when_a_later_page_fails(pages):
    """A failing second page must not lose the first: the night is PARTIAL, not an error."""
    first = _kliima_pages()[0]
    broken = _json({"recordsFiltered": 52226, "data": []}).body  # counts but lists none
    opener = pages([first, broken])
    found = pdr.search_all(pdr.KLIM, "eelnõu", since=KLIIMA_SINCE)
    assert opener.offsets == [0, pdr.PAGE]
    assert len(found) == pdr.PAGE and found.reported == 52226
    [line] = candidates.shortfalls(WatchSource.KLIM_REGISTER, [found], since=KLIIMA_SINCE)
    assert "vanemad jäid lugemata" in line


def test_a_failed_later_page_names_its_error_in_the_log(pages, caplog):
    """r109 review: the swallowed later-page error is logged with the page number, so a
    page 2 that fails every night does not read like a merely busy register."""
    first = _kliima_pages()[0]
    broken = _json({"recordsFiltered": 52226, "data": []}).body
    pages([first, broken])
    with caplog.at_level("WARNING", logger="app.register_watch"):
        pdr.search_all(pdr.KLIM, "eelnõu", since=KLIIMA_SINCE)
    [record] = [r for r in caplog.records if r.name == "app.register_watch"]
    assert "lehekülg 2 jäi lugemata" in record.getMessage()
    assert "loendas" in record.getMessage()


def test_every_later_page_is_spaced_and_bounded(pages, monkeypatch):
    """r109 review: each page goes through the source's spacing — three pages, two
    waits — so paging does not bypass the request pacing."""
    clock = [1000.0]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(http.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(http.time, "sleep", sleep)
    full = _json({"recordsFiltered": 52226, "data": _pdr_rows(pdr.PAGE, "2026-12-02")}).body
    opener = pages([full, full, full])
    pdr.search_all(pdr.KLIM, "eelnõu", since=KLIIMA_SINCE)
    assert opener.offsets == [0, pdr.PAGE, 2 * pdr.PAGE]
    assert len(sleeps) == pdr.MAX_PAGES - 1 and all(s > 0 for s in sleeps)


def test_a_run_deadline_stops_later_pages_and_the_night_is_partial(pages, monkeypatch):
    """r109 review: the run's time limit ends paging before the next wait; page one is
    kept and the window's uncovered start makes the night PARTIAL."""
    clock = [1000.0]
    monkeypatch.setattr(http.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(http.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    full = _json({"recordsFiltered": 52226, "data": _pdr_rows(pdr.PAGE, "2026-12-02")}).body
    opener = pages([full, full, full])
    with http.run_deadline(until=1000.5):
        found = pdr.search_all(pdr.KLIM, "eelnõu", since=KLIIMA_SINCE)
    assert opener.offsets == [0] and len(found) == pdr.PAGE
    assert len(candidates.shortfalls(WatchSource.KLIM_REGISTER, [found], since=KLIIMA_SINCE)) == 1


def test_pdr_sweep_first_page_failure_is_still_a_failure(pages):
    pages([_json({"recordsFiltered": 52226, "data": []}).body])
    with pytest.raises(FetchError, match="loendas"):
        pdr.search_all(pdr.KLIM, "eelnõu", since=KLIIMA_SINCE)


@pytest.mark.django_db
def test_the_kliima_night_of_4_december_is_whole_with_the_second_page(pages, settings):
    """Regression for the 4.12 PARTIAL: the same answer, read to the window's start."""
    settings.REGISTER_SWEEP = True
    pages(_kliima_pages())
    found = pdr.search_all(pdr.KLIM, "eelnõu", since=KLIIMA_SINCE)
    inside = [item for item in found if item.occurred_on >= KLIIMA_SINCE]
    assert len(inside) == 50 + 7  # the 4 rows of 30.11 on page one, 7 more on page two
    new, _listed = candidates.store(
        WatchSource.KLIM_REGISTER, list(found), since=KLIIMA_SINCE, marks=set()
    )
    assert new == len(inside)


# -- ADR (RIK, six ministries) ---------------------------------------------------------

ROW = (
    '<tr><td>1.1-10.1/{n}</td><td>27.11.2026</td><td><a href="{href}">Seaduse eelnõu {n}</a></td>'
    "<td>Õigusakti eelnõu</td><td>Ministeerium</td></tr>"
)


def _adr_page(href_fmt: str, n: int, total: int) -> str:
    rows = "".join(ROW.format(href=href_fmt.format(i), n=i) for i in range(n))
    return f"<table><tr><th>Viit</th></tr>{rows}</table> Näitan: 1-{n} Kokku: {total}"


def test_adr_page_counting_documents_whose_rows_do_not_parse_is_a_failure(door, monkeypatch):
    monkeypatch.setattr(adr, "_opened", {"jm"})
    door.use(_Response(_adr_page("https://adr.rik.ee/jm/dokument/{}", 3, 3).encode()))
    with pytest.raises(FetchError, match="loendas 3 dokumenti"):
        adr.search(adr.JDM, "eelnõu", since=SINCE)


def test_adr_genuinely_empty_is_still_nothing_new(door, monkeypatch):
    monkeypatch.setattr(adr, "_opened", {"jm"})
    door.use(_Response(b"<table><tr><th>Viit</th></tr></table> N\xc3\xa4itan: 0-0 Kokku: 0"))
    found = adr.search(adr.JDM, "eelnõu", since=SINCE)
    assert found == [] and found.reported == 0 and found.unread == 0


def test_adr_page_with_fewer_readable_rows_than_it_counts_says_so(door, monkeypatch):
    monkeypatch.setattr(adr, "_opened", {"jm"})
    good = "".join(ROW.format(href=f"/jm/dokument/{i}", n=i) for i in range(2))
    bad = ROW.format(href="https://adr.rik.ee/jm/dokument/7", n=7)
    page = f"<table><tr><th>Viit</th></tr>{good}{bad}</table> Näitan: 1-3 Kokku: 3"
    door.use(_Response(page.encode()))
    found = adr.search(adr.JDM, "eelnõu", since=SINCE)
    assert len(found) == 2 and found.unread == 1


def test_adr_total_with_a_thousands_space_is_read():
    assert adr.total("Näitan: 1-20 Kokku: 1 234") == 1234
    assert adr.total("Näitan: 1-20 Kokku: 95") == 95


def test_adr_sweep_keeps_the_count_beyond_its_three_pages(door, monkeypatch):
    monkeypatch.setattr(adr, "_opened", {"jm"})
    door.use(_Response(_adr_page("/jm/dokument/{}", adr.PAGE_SIZE, 95).encode()))
    found = adr.search_all(adr.JDM, "eelnõu", since=SINCE)
    assert len(found) == 3 * adr.PAGE_SIZE
    assert (found.reported, found.short) == (95, 35)


class _FormPages:
    """An opener that answers each ADR results page in turn: bytes, or an error to raise."""

    def __init__(self, outcomes: list[object]):
        self.outcomes = outcomes
        self.calls = 0

    def open(self, request, timeout=None):
        outcome = self.outcomes[self.calls]
        self.calls += 1
        if isinstance(outcome, BaseException):
            raise outcome
        return _Response(outcome)


@pytest.mark.parametrize("second", [b"<html>Hooldus</html>", OSError("ühendus katkes")])
def test_adr_sweep_keeps_page_one_when_a_later_page_fails(door, monkeypatch, second):
    """W4-04: a failing second page must not lose the first; the night is PARTIAL."""
    monkeypatch.setattr(adr, "_opened", {"jm"})
    first = _adr_page("/jm/dokument/{}", adr.PAGE_SIZE, 45).encode()
    opener = _FormPages([first, second])
    monkeypatch.setattr(http, "_FORM_OPENER", opener)
    found = adr.search_all(adr.JDM, "eelnõu", since=SINCE)
    assert opener.calls == 2
    assert len(found) == adr.PAGE_SIZE and (found.reported, found.short) == (45, 25)
    [line] = candidates.shortfalls(WatchSource.ADR_JDM, [found], since=SINCE)
    assert "loeti 20 dokumenti 45-st" in line


def test_adr_sweep_first_page_failure_is_still_a_failure(door, monkeypatch):
    monkeypatch.setattr(adr, "_opened", {"jm"})
    monkeypatch.setattr(http, "_FORM_OPENER", _FormPages([b"<html>Hooldus</html>"]))
    with pytest.raises(FetchError, match="ei ole tulemuste leht"):
        adr.search_all(adr.JDM, "eelnõu", since=SINCE)


# -- Riigikogu ---------------------------------------------------------------------------


@pytest.fixture
def rk(monkeypatch):
    answers: dict[str, object] = {}
    from app.riigikogu import client

    monkeypatch.setattr(client, "get_json", lambda path, params=None, **_: answers["next"])
    return answers


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"_embedded": {"drafts": [{"uuid": "x", "draftTypeCode": "SE", "title": "Eelnõu"}]}},
        {"error": "maintenance"},
        [],
    ],
)
def test_riigikogu_sweep_refuses_a_foreign_answer(rk, answer):
    rk["next"] = answer
    with pytest.raises(FetchError, match="võõra kujuga"):
        riigikogu.recent_drafts(SINCE)


@pytest.mark.parametrize("answer", [[], "x", {"_embedded": {}}, {}])
def test_riigikogu_find_bill_refuses_a_foreign_answer(rk, answer):
    rk["next"] = answer
    with pytest.raises(FetchError, match="võõra kujuga"):
        riigikogu.find_bill(973, "SE")


def test_riigikogu_find_bill_with_no_such_bill_is_none(rk):
    rk["next"] = {"_embedded": {"content": []}, "page": {"totalElements": 0}}
    assert riigikogu.find_bill(973, "SE") is None


def test_riigikogu_rows_with_a_renamed_type_key_are_a_failure(rk):
    rows = [{"uuid": f"u{i}", "typeCode": "SE", "title": f"Eelnõu {i}"} for i in range(4)]
    rk["next"] = {"_embedded": {"content": rows}, "page": {"totalElements": 4}}
    with pytest.raises(FetchError, match="võõra kujuga"):
        riigikogu.recent_drafts(SINCE)


def test_riigikogu_keeps_the_count_beyond_one_page(rk):
    rows = [
        {"uuid": f"u{i}", "draftTypeCode": "SE", "title": f"Eelnõu {i}", "initiated": "2026-11-26"}
        for i in range(riigikogu.SWEEP_PAGE)
    ]
    rk["next"] = {"_embedded": {"content": rows}, "page": {"totalElements": 230}}
    found = riigikogu.recent_drafts(SINCE)
    assert len(found) == riigikogu.SWEEP_PAGE and found.short == 130


def test_riigikogu_empty_window_is_still_nothing_new(rk):
    rk["next"] = {"page": {"totalElements": 0, "totalPages": 0}}
    assert riigikogu.recent_drafts(SINCE) == []


# -- valitsus.ee: a sitemap page that is not a sitemap ------------------------------------


def test_valitsus_sitemap_page_answering_an_error_page_is_not_read(monkeypatch):
    pages = {
        "/": "<html></html>",
        "/sitemap.xml": (
            "<sitemapindex><sitemap><loc>https://valitsus.ee/sitemap.xml?page=4</loc>"
            "</sitemap></sitemapindex>"
        ),
        "/sitemap.xml?page=4": "<html>Service temporarily unavailable</html>",
    }

    def fake(host, path, **_):
        if path in pages:
            return pages[path]
        raise FetchError(f"{host} vastas 404", status=404)

    monkeypatch.setattr(valitsus, "get_text", fake)
    found = valitsus.discover()
    assert not found.ok
    assert any("ei ole sisukaart" in str(error) for _, error in found.failures)
    look = valitsus.look(dt.date(2026, 12, 3), today=dt.date(2026, 12, 2), discovery=found)
    assert look.state != valitsus.NOT_FOUND


# -- the sweep: what fell short is on the run, and the night is PARTIAL -----------------


@pytest.fixture(autouse=True)
def _no_silence_question(monkeypatch):
    """The sweep's extra question to a register that showed nothing recent (ADR 0278)
    is tests/test_register_coverage.py's; here nothing may reach the network."""
    monkeypatch.setattr(coverage, "is_silent", lambda source, answers, *, today: False)


def _sweep_with(monkeypatch, settings, *, rk_answer, pdr_answer=None, adr_answer=None):
    settings.REGISTER_SWEEP = True
    settings.REGISTER_WATCH_FETCH = True
    monkeypatch.setattr(riigikogu, "recent_drafts", lambda since: rk_answer)
    monkeypatch.setattr(pdr, "search_all", lambda register, text, since: pdr_answer or Found())
    monkeypatch.setattr(adr, "search_all", lambda register, words, since: adr_answer or Found())
    return candidates.sweep(use_ai=False, today=TODAY)


def _verdict(run: SweepRun) -> str:
    return nightly_outcome._ledger(
        "register-sweep", run, 0, read=run.sources_read, new=run.items_new, other_running=False
    ).outcome


def _item(n: int, day: dt.date = TODAY) -> Item:
    return Item(external_id=f"draft:u{n}", title=f"Eelnõu number {n} (SE)", occurred_on=day)


@pytest.mark.django_db
def test_sweep_with_a_truncated_riigikogu_page_is_partial_and_keeps_what_it_read(
    monkeypatch, settings
):
    page = Found([_item(n) for n in range(3)], reported=7, rows=3, oldest=TODAY)
    run = _sweep_with(monkeypatch, settings, rk_answer=page)
    assert run.sources_read == 9 and run.items_new == 3
    [line] = run.errors
    assert line["osaline"] is True and "loeti 3 dokumenti 7-st" in line["viga"]
    assert _verdict(run) == nightly_outcome.PARTIAL


@pytest.mark.django_db
def test_sweep_with_unreadable_rows_is_partial(monkeypatch, settings):
    page = Found([_item(1)], reported=2, rows=2, unread=1, oldest=TODAY)
    run = _sweep_with(monkeypatch, settings, rk_answer=page)
    assert "1 rida vastuses ei olnud loetav" in run.errors[0]["viga"]
    assert _verdict(run) == nightly_outcome.PARTIAL


@pytest.mark.django_db
def test_sweep_pdr_page_that_reaches_back_past_the_window_is_whole(monkeypatch, settings):
    """The PDR search counts every match ever: a page reaching past the window is enough."""
    old = Item(external_id="doc:old", title="Vana eelnõu", occurred_on=SINCE - dt.timedelta(1))
    page = Found([old], reported=900, rows=50, oldest=old.occurred_on)
    run = _sweep_with(monkeypatch, settings, rk_answer=Found(), pdr_answer=page)
    assert run.errors == []
    assert _verdict(run) == nightly_outcome.SUCCEEDED_NO_NEW


@pytest.mark.django_db
def test_sweep_pdr_page_that_ends_inside_the_window_is_partial(monkeypatch, settings):
    recent = Item(external_id="doc:new", title="Uus eelnõu", occurred_on=TODAY)
    page = Found([recent], reported=900, rows=50, oldest=TODAY)
    run = _sweep_with(monkeypatch, settings, rk_answer=Found(), pdr_answer=page)
    assert {line["allikas"] for line in run.errors} == {
        WatchSource.HTM_REGISTER.label,
        WatchSource.KLIM_REGISTER.label,
    }
    assert _verdict(run) == nightly_outcome.PARTIAL


def _sweep_with_words(monkeypatch, settings, failing: set[str]) -> SweepRun:
    """Every PDR and ADR register answers «eelnõu» with one row of its own; the
    ``failing`` words raise `FetchError`."""

    def search_all(register, words, since):
        name = getattr(register, "code", None) or register.host
        if words in failing:
            raise FetchError(f"{name}: HTTP 500")
        return Found(
            [
                Item(
                    external_id=f"doc:{name}:{words}",
                    title="Uus eelnõu",
                    occurred_on=TODAY,
                )
            ],
            reported=1 if words == "eelnõu" else 0,
            rows=1,
            oldest=TODAY,
        )

    settings.REGISTER_SWEEP = True
    settings.REGISTER_WATCH_FETCH = True
    monkeypatch.setattr(riigikogu, "recent_drafts", lambda since: Found())
    monkeypatch.setattr(pdr, "search_all", search_all)
    monkeypatch.setattr(adr, "search_all", search_all)
    return candidates.sweep(use_ai=False, today=TODAY)


@pytest.mark.django_db
def test_sweep_one_failing_word_keeps_the_other_words_rows(monkeypatch, settings):
    """W4-04: «väljatöötamiskavatsus» failing kept no «eelnõu» rows before; now they are
    stored, every register is read, and the failed word makes the night PARTIAL."""
    run = _sweep_with_words(monkeypatch, settings, {"väljatöötamiskavatsus"})
    # One row per PDR register, and two per ADR one («eelnõu» and «seaduseelnõu»).
    assert run.sources_read == 9 and run.items_new == 14
    assert len(run.errors) == 8 and all(line["osaline"] for line in run.errors)
    assert all("«väljatöötamiskavatsus»: " in line["viga"] for line in run.errors)
    assert "HTTP 500" in run.errors[0]["viga"]
    assert _verdict(run) == nightly_outcome.PARTIAL


@pytest.mark.django_db
def test_sweep_every_word_failing_is_still_the_sources_error(monkeypatch, settings):
    run = _sweep_with_words(monkeypatch, settings, set(candidates.ADR_SWEEP_WORDS))
    assert run.sources_read == 1 and run.items_new == 0
    assert len(run.errors) == 8 and not any(line.get("osaline") for line in run.errors)


@pytest.mark.django_db
def test_sweep_with_a_changed_riigikogu_answer_is_not_a_clean_night(monkeypatch, settings, rk):
    """The audit's end-to-end case (INTB-01): `{}` from the Riigikogu used to be 9 of 9 read."""
    settings.REGISTER_SWEEP = True
    settings.REGISTER_WATCH_FETCH = True
    rk["next"] = {}
    monkeypatch.setattr(pdr, "search_all", lambda register, text, since: Found())
    monkeypatch.setattr(adr, "search_all", lambda register, words, since: Found())
    run = candidates.sweep(use_ai=False, today=TODAY)
    assert run.sources_read == 8
    assert run.errors[0]["allikas"] == WatchSource.RIIGIKOGU.label
    assert _verdict(run) == nightly_outcome.PARTIAL


# -- the register watch: a page that skipped documents says so ---------------------------


def _target(matter, *, checked: dt.datetime | None) -> WatchTarget:
    return WatchTarget.objects.create(
        matter=matter,
        source=WatchSource.ADR_JDM,
        identifier="toote nõuetele vastavus",
        label="toote nõuetele vastavus",
        origin=TargetOrigin.PERSON,
        checked_at=checked,
    )


def _ten_days_before_today() -> dt.datetime:
    # The suite's TODAY is fixed; a real-clock offset made the answers drift with the calendar.
    noon = dt.datetime.combine(TODAY, dt.time(12, 0))
    return timezone.make_aware(noon) - dt.timedelta(days=10)


def _adr_found(days: list[dt.date], *, reported: int) -> Found:
    items = [
        Item(external_id=f"adr:jm:{n}", title=f"Toote nõuetele vastavus {n}", occurred_on=day)
        for n, day in enumerate(days)
    ]
    return Found(items, reported=reported, rows=len(items), oldest=min(days))


@pytest.mark.django_db
def test_watch_page_that_skipped_documents_since_the_last_check_is_partial(
    normal_matter, monkeypatch, settings
):
    settings.REGISTER_WATCH_FETCH = True
    checked = _ten_days_before_today()
    target = _target(normal_matter, checked=checked)
    answer = _adr_found([TODAY - dt.timedelta(days=n) for n in range(3)], reported=40)
    monkeypatch.setattr(adr, "search", lambda register, words, since: answer)
    run = watch.run([normal_matter], use_ai=False, today=TODAY)
    target.refresh_from_db()
    assert target.findings.count() == 3
    assert "loeti 3 dokumenti 40-st" in target.last_error
    [line] = [e for e in run.errors if e.get("osaline")]
    assert line["allikas"] == str(target)
    assert (
        nightly_outcome._ledger(
            "register-watch", run, 0, read=run.targets_checked, new=3, other_running=False
        ).outcome
        == nightly_outcome.PARTIAL
    )


@pytest.mark.django_db
def test_watch_page_reaching_back_past_the_last_check_is_whole(
    normal_matter, monkeypatch, settings
):
    settings.REGISTER_WATCH_FETCH = True
    target = _target(normal_matter, checked=timezone.now() - dt.timedelta(days=1))
    answer = _adr_found([TODAY, TODAY - dt.timedelta(days=5)], reported=40)
    monkeypatch.setattr(adr, "search", lambda register, words, since: answer)
    run = watch.run([normal_matter], use_ai=False, today=TODAY)
    target.refresh_from_db()
    assert target.last_error == "" and run.errors == []


@pytest.mark.django_db
def test_watch_page_overlapping_what_was_found_before_is_whole(
    normal_matter, monkeypatch, settings
):
    settings.REGISTER_WATCH_FETCH = True
    target = _target(normal_matter, checked=_ten_days_before_today())
    answer = _adr_found([TODAY, TODAY], reported=40)
    target.findings.create(
        matter=normal_matter, external_id="adr:jm:1", title="Varasem", occurred_on=TODAY
    )
    monkeypatch.setattr(adr, "search", lambda register, words, since: answer)
    run = watch.run([normal_matter], use_ai=False, today=TODAY)
    target.refresh_from_db()
    assert target.last_error == "" and run.errors == []


# -- Monitooring «Uued eelnõud»: a failed or partial night is named ---------------------


def _page(user) -> str:
    client = Client()
    client.force_login(user)
    return client.get("/monitooring/eelnoud/").content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("errors", "read", "said", "empty"),
    [
        (
            [{"allikas": f"R{n}", "viga": "vastas 403"} for n in range(9)],
            0,
            "Viimane otsing ei saanud lugeda ühtki registrit.",
            "Uusi kandidaate ei leitud, sest ühtki registrit ei loetud.",
        ),
        (
            [{"viga": "Otsing katkes: OperationalError", "katkes": True}],
            2,
            "Viimane otsing katkes; registrid võisid jääda lugemata.",
            "Loetud registritest uusi kandidaate ei leitud.",
        ),
        (
            [
                {"allikas": "Riigikogu", "viga": "vastas 503"},
                {"allikas": "HTM", "viga": "loeti 50 dokumenti 90-st", "osaline": True},
            ],
            8,
            "Viimane otsing jäi poolikuks: 1 register jäi lugemata (Riigikogu), "
            "1 registri vastus jäi poolikuks (HTM).",
            "Loetud registritest uusi kandidaate ei leitud.",
        ),
    ],
)
def test_failed_or_partial_sweep_is_named_on_the_new_drafts_page(
    department_head, settings, errors, read, said, empty
):
    settings.REGISTER_SWEEP = True
    now = timezone.now()
    SweepRun.objects.create(
        started_at=now - dt.timedelta(hours=1), finished_at=now, sources_read=read, errors=errors
    )
    html = _page(department_head)
    assert said in html
    assert empty in html
    assert "Uusi kandidaate ei ole." not in html


@pytest.mark.django_db
def test_clean_sweep_page_still_says_nothing_new(department_head, settings):
    settings.REGISTER_SWEEP = True
    now = timezone.now()
    SweepRun.objects.create(
        started_at=now - dt.timedelta(hours=1), finished_at=now, sources_read=9, errors=[]
    )
    html = _page(department_head)
    assert "Uusi kandidaate ei ole." in html
    assert "poolikuks" not in html and "katkes" not in html


def test_model_failures_alone_do_not_make_the_registers_partial():
    run = types.SimpleNamespace(
        errors=[{"allikas": "Claude", "viga": "1 päringut ebaõnnestus"}],
        finished_at=timezone.now(),
        started_at=timezone.now(),
        sources_read=9,
    )
    assert candidates.run_problem(run) == ""  # type: ignore[arg-type]
