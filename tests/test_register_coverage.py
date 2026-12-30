"""Which registers are read, and who is told when one is not (docs/adr/0278)."""

from __future__ import annotations

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from app.accounts.enums import Capability, UserRole
from app.core import production_status
from app.haldus import overview
from app.notifications import acknowledgement, feed, inbox
from app.register_watch import candidates, coverage, phrases, views, watch
from app.register_watch.models import (
    RegisterAlert,
    RegisterNoteSeen,
    RegisterState,
    TargetOrigin,
    WatchSource,
    WatchTarget,
)
from app.register_watch.sources import adr, http, pdr, riigikogu
from app.register_watch.sources.http import FetchError
from app.register_watch.sources.items import Found, Item
from tests import factories

pytestmark = pytest.mark.django_db

DAY = dt.date(2026, 12, 21)
KLIM = WatchSource.KLIM_REGISTER
#: Every source the sweep reads; Riigi Teataja's lists are the watch's own (ADR 0277).
SWEPT = set(WatchSource) - set(watch.DRAFT_LISTS)
KLIM_SENTENCE = "Kliimaministeeriumi dokumendiregistrit ei ole õnnestunud lugeda alates 21.12.2026."


@pytest.fixture(autouse=True)
def _sweep_on(settings):
    settings.REGISTER_SWEEP = True
    settings.REGISTER_WATCH_FETCH = True


@pytest.fixture
def manager(db):
    """The owner's kind of account: reads, and may manage accounts."""
    return factories.UserFactory(
        role=UserRole.READER, capability_overrides={Capability.MANAGE_ACCOUNTS.value: "allow"}
    )


def _night(day: dt.date, **errors: str) -> None:
    outcomes = dict.fromkeys(WatchSource, "")
    outcomes.update({WatchSource[name]: error for name, error in errors.items()})
    coverage.record_night(outcomes, today=day)


def _fail(nights: int, source: str = "KLIM_REGISTER") -> None:
    for n in range(nights):
        _night(DAY + dt.timedelta(days=n), **{source: "HTTP 503"})


def _teema(owner, ministry: str, title: str = "Jäätmeseaduse muutmise eelnõu"):
    matter = factories.MatterFactory(owner=owner, title=title)
    matter.source_organisations.add(factories.OrganisationFactory(name=ministry))
    return matter


def _page(client, matter, tab: str = "matter_detail") -> str:
    return client.get(reverse(f"matters:{tab}", kwargs={"pk": matter.pk})).content.decode()


# -- counting the nights -----------------------------------------------------------


def test_two_failed_nights_say_nothing_and_the_third_does():
    _fail(2)
    assert coverage.failing() == []
    _night(DAY + dt.timedelta(days=2), KLIM_REGISTER="HTTP 503")
    [state] = coverage.failing()
    assert state.source == KLIM and state.failing_since == DAY
    assert coverage.failing_sentence(state) == KLIM_SENTENCE


def test_a_second_run_on_the_same_day_is_not_another_night():
    for _ in range(4):
        _night(DAY, KLIM_REGISTER="HTTP 503")
    assert RegisterState.objects.get(source=KLIM).failed_nights == 1


def test_one_read_night_starts_the_count_again():
    _fail(3)
    _night(DAY + dt.timedelta(days=3))
    state = RegisterState.objects.get(source=KLIM)
    assert coverage.failing() == []
    assert state.failing_since is None and state.last_read_at is not None


def test_a_register_the_run_never_reached_was_not_read():
    for n in range(3):
        coverage.record_night({}, today=DAY + dt.timedelta(days=n))
    assert {state.source for state in coverage.failing()} == SWEPT


def test_a_register_the_watch_read_the_same_night_was_read(specialist):
    matter = _teema(specialist, "Kliimaministeerium")
    WatchTarget.objects.create(
        matter=matter, source=KLIM, identifier="Jäätmeseaduse", checked_at=timezone.now()
    )
    _fail(3)
    assert coverage.failing() == []
    # But an empty register answers the watch just as politely.
    for n in range(3):
        _night(DAY + dt.timedelta(days=n), KLIM_REGISTER=coverage.SILENT)
    assert [state.source for state in coverage.failing()] == [KLIM]


def test_switched_off_it_says_nothing(settings):
    _fail(3)
    settings.REGISTER_SWEEP = False
    assert coverage.failing() == []


def test_a_source_only_the_watch_reads_is_judged_by_the_watch(monkeypatch, specialist):
    """A later source the sweep never asks: no Teema on it, nothing to judge."""
    monkeypatch.setattr(coverage, "WATCH_ONLY", frozenset({KLIM}))
    outcomes = {source: "" for source in WatchSource if source != KLIM}

    def nights(first: int):
        for n in range(first, first + 3):
            coverage.record_night(outcomes, today=DAY + dt.timedelta(days=n))

    nights(0)
    assert coverage.failing() == []
    target = WatchTarget.objects.create(
        matter=_teema(specialist, "Kliimaministeerium"), source=KLIM, identifier="Jäätmeseaduse"
    )
    nights(3)
    assert coverage.failing() == []  # followed, but not asked (ADR 0277)
    WatchTarget.objects.filter(pk=target.pk).update(last_error="HTTP 503")
    nights(6)
    assert [state.source for state in coverage.failing()] == [KLIM]
    WatchTarget.objects.filter(pk=target.pk).update(checked_at=timezone.now())
    nights(9)
    assert coverage.failing() == []


# -- a register that answers with nothing --------------------------------------------


def _item(day: dt.date) -> Item:
    return Item(external_id="x", title="Kiri", occurred_on=day)


def test_a_recent_draft_settles_it_without_another_question(monkeypatch):
    def never(*args, **kwargs):
        raise AssertionError("no question needed")

    monkeypatch.setattr(pdr, "search", never)
    assert not coverage.is_silent(KLIM, [Found([_item(DAY)])], today=DAY)


@pytest.mark.parametrize(
    ("newest", "silent"),
    [
        (Found([_item(DAY - dt.timedelta(days=2))], reported=9), False),
        (Found([_item(DAY - dt.timedelta(days=30))], reported=9), True),
        (Found([], reported=0), True),
        (Found([]), False),
    ],
)
def test_a_pdr_register_is_silent_when_its_newest_document_is_old(monkeypatch, newest, silent):
    monkeypatch.setattr(pdr, "search", lambda register, text: newest)
    assert coverage.is_silent(KLIM, [Found()], today=DAY) is silent


@pytest.mark.parametrize(("reported", "silent"), [(0, True), (100, False), (None, False)])
def test_an_adr_register_is_silent_when_it_counts_nothing(monkeypatch, reported, silent):
    monkeypatch.setattr(adr, "search", lambda register, words, since: Found(reported=reported))
    assert coverage.is_silent(WatchSource.ADR_KUM, [Found()], today=DAY) is silent


def test_an_error_in_the_extra_question_is_not_held_against_the_register(monkeypatch):
    def broken(register, text):
        raise FetchError("HTTP 500")

    monkeypatch.setattr(pdr, "search", broken)
    assert not coverage.is_silent(KLIM, [Found()], today=DAY)


def test_the_riigikogu_in_recess_is_not_silent():
    assert not coverage.is_silent(WatchSource.RIIGIKOGU, [Found()], today=DAY)


# -- the sweep writes it -------------------------------------------------------------


def test_the_sweep_records_every_register(monkeypatch):
    def search_all(register, text, since):
        if register is pdr.KLIM:
            raise FetchError("HTTP 503")
        return Found([_item(DAY)], reported=1, rows=1, oldest=DAY)

    monkeypatch.setattr(riigikogu, "recent_drafts", lambda since: Found())
    monkeypatch.setattr(pdr, "search_all", search_all)
    monkeypatch.setattr(adr, "search_all", search_all)
    candidates.sweep(use_ai=False, today=DAY)

    assert set(RegisterState.objects.values_list("source", flat=True)) == SWEPT
    [broken] = RegisterState.objects.exclude(failed_nights=0)
    assert broken.source == KLIM and "503" in broken.last_error


def test_an_adr_register_is_also_searched_for_the_compound_word(monkeypatch):
    """«eelnõu» does not find «Seaduseelnõu» there (one missed on 10.12.2026)."""
    asked: dict[str, list[str]] = {"adr": [], "pdr": []}

    def record(kind):
        def search_all(register, words, since):
            asked[kind].append(words)
            return Found([_item(DAY)])

        return search_all

    monkeypatch.setattr(riigikogu, "recent_drafts", lambda since: Found())
    monkeypatch.setattr(pdr, "search_all", record("pdr"))
    monkeypatch.setattr(adr, "search_all", record("adr"))
    candidates.sweep(use_ai=False, today=DAY)

    assert asked["adr"].count("seaduseelnõu") == 6
    assert "seaduseelnõu" not in asked["pdr"]


# -- the Teema -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ministry", "whose"),
    [
        ("Siseministeerium", "Siseministeeriumi"),
        (
            "Regionaal- ja Põllumajandusministeerium",
            "Regionaal- ja Põllumajandusministeeriumi",
        ),
        ("Välisministeerium", "Välisministeeriumi"),
        ("Riigikantselei", "Riigikantselei"),
    ],
)
def test_a_teema_of_a_never_read_ministry_says_so(client, specialist, ministry, whose):
    # No word to look for its draft by in Riigi Teataja either (ADR 0277).
    matter = _teema(specialist, ministry, "Määruse eelnõu")
    client.force_login(specialist)
    # On «Registritest» only (28.12.2026).
    for elsewhere in ("matter_detail", "matter_documents"):
        assert "dokumendiregistrit ei saa automaatselt lugeda" not in _page(
            client, matter, elsewhere
        )
    body = _page(client, matter, "matter_registers")
    assert "<strong>Seda teemat registrist automaatselt ei uuendata.</strong>" in body
    assert f"{whose} dokumendiregistrit ei saa automaatselt lugeda." in body
    assert f'href="{coverage.UNREAD_REGISTERS[ministry]}"' in body
    assert ">Mine registrisse</a>" in body and "käsitsi" not in body.casefold()


@pytest.mark.parametrize("ministry_first", [True, False])
@pytest.mark.parametrize("ministry", ["Siseministeerium", "Kliimaministeerium"])
def test_the_note_does_not_depend_on_the_order_of_two_senders(specialist, ministry, ministry_first):
    """The names sort either way round: an association before the ministry and after it."""
    association = "Zooliit" if ministry_first else "Autoliit"
    matter = _teema(specialist, ministry)
    matter.source_organisations.add(factories.OrganisationFactory(name=association))
    _fail(3)
    [note] = coverage.notes(matter)
    assert note.text.startswith(ministry + "i ")


def test_a_never_read_ministrys_bill_in_the_riigikogu_is_watched(client, specialist):
    matter = _teema(specialist, "Siseministeerium", "Relvaseaduse eelnõu (973 SE)")
    client.force_login(specialist)
    assert "data-register-note" not in _page(client, matter)


def test_a_failing_register_is_said_on_its_ministrys_teemad_only(client, specialist):
    ours = _teema(specialist, "Kliimaministeerium")
    other = _teema(specialist, "Rahandusministeerium", "Käibemaksuseaduse muutmise eelnõu")
    client.force_login(specialist)
    assert "data-register-note" not in _page(client, ours)
    _fail(3)

    body = _page(client, ours)
    assert 'data-register-note="failing"' in body
    assert "<strong>Registri kontroll ebaõnnestus.</strong>" in body
    assert f"{KLIM_SENTENCE}" in body
    assert "data-register-note" not in _page(client, ours, "matter_documents")
    assert "data-register-note" not in _page(client, other)

    tab = client.get(reverse("matters:matter_registers", kwargs={"pk": ours.pk})).content.decode()
    assert KLIM_SENTENCE in tab and views.WATCHED_LINE not in tab

    _night(DAY + dt.timedelta(days=3))
    assert "data-register-note" not in _page(client, ours)


def test_a_bill_number_does_not_put_every_ministrys_failure_on_a_teema(specialist):
    """The watch searches a bill's number in every register; the note is the ministry's."""
    matter = _teema(specialist, "Rahandusministeerium", "Käibemaksuseaduse eelnõu (973 SE)")
    for source in watch.SEARCHED:
        WatchTarget.objects.create(
            matter=matter, source=source, identifier="973 SE", origin=TargetOrigin.TITLE
        )
    _fail(3)
    assert coverage.notes(matter) == []
    _fail(3, "RIIGIKOGU")
    [note] = coverage.notes(matter)
    assert note.text.startswith("Riigikogu dokumendiregistrit ei ole õnnestunud lugeda")


def test_a_closed_or_restricted_teema_carries_no_note(specialist):
    matter = _teema(specialist, "Siseministeerium")
    assert coverage.notes(matter)
    matter.is_open = False
    assert coverage.notes(matter) == []
    matter.is_open = True
    matter.visibility = "RESTRICTED"
    assert coverage.notes(matter) == []


def test_every_ministry_is_either_read_or_never_read_and_every_register_has_an_address():
    """A never-read register may have its drafts' stages read elsewhere, and only there."""
    assert set(watch.DRAFT_LISTS) == coverage.WATCH_ONLY
    both = set(coverage.UNREAD_REGISTERS) & set(phrases.MINISTRY_SOURCE)
    assert {phrases.MINISTRY_SOURCE[name] for name in both} == set(watch.DRAFT_LISTS)
    assert set(coverage.REGISTER_URLS) == set(WatchSource)


# -- the administrator ----------------------------------------------------------------


def test_the_administrator_is_told_once_and_nobody_else(manager, specialist):
    _fail(5)
    assert [alert.recipient_id for alert in RegisterAlert.objects.all()] == [manager.pk]
    [item] = inbox.inbox_for(manager)
    assert (item.title, item.label, item.note) == (
        "Registri kontroll ebaõnnestus",
        "Registrite jälgimine",
        KLIM_SENTENCE,
    )
    assert inbox.inbox_count(manager) == 1
    assert inbox.inbox_count(specialist) == 0


def test_the_notice_is_read_unread_and_gone_when_the_register_is_back(client, manager):
    _fail(3)
    alert = RegisterAlert.objects.get()
    client.force_login(manager)
    client.post(reverse("notifications:register_alert_read", kwargs={"pk": alert.pk}))
    assert inbox.inbox_count(manager) == 0
    assert feed.lookup(manager, inbox.TYPE_REGISTER_ALERT, alert.pk).state == inbox.STATE_READ
    client.post(reverse("notifications:register_alert_unread", kwargs={"pk": alert.pk}))
    assert inbox.inbox_count(manager) == 1

    _night(DAY + dt.timedelta(days=3))
    assert inbox.inbox_count(manager) == 0
    page = feed.history_page(manager, with_total=True)
    assert page.total == 1 and page.items[0].state == inbox.STATE_RESOLVED


def test_mark_all_read_takes_it_too(manager):
    _fail(3)
    acknowledgement.mark_all_read(manager, until=timezone.now())
    assert RegisterAlert.objects.get().read_at is not None


def test_another_persons_notice_is_not_found(client, manager, specialist):
    _fail(3)
    alert = RegisterAlert.objects.get()
    for name in ("register_alert_read", "register_alert_unread"):
        url = reverse(f"notifications:{name}", kwargs={"pk": alert.pk})
        client.force_login(specialist)
        assert client.post(url).status_code == 404
        client.force_login(manager)
        assert client.get(url).status_code == 405
    alert.refresh_from_db()
    assert alert.read_at is None


def test_a_second_outage_is_a_second_notice(manager):
    _fail(3)
    _night(DAY + dt.timedelta(days=3))
    for n in range(4, 7):
        _night(DAY + dt.timedelta(days=n), KLIM_REGISTER="HTTP 503")
    assert RegisterAlert.objects.count() == 2
    assert inbox.inbox_count(manager) == 1


# -- Haldus and the server's alarm ------------------------------------------------------


def test_haldus_lists_every_register_and_its_state():
    _fail(3)
    rows = {row.name: row for row in coverage.register_rows()}
    assert len(rows) == 16
    assert rows[KLIM.label].state == "Lugemine ebaõnnestub"
    assert rows["Kultuuriministeeriumi dokumendiregister"].state == "Loetakse"
    assert rows["Kultuuriministeeriumi dokumendiregister"].last_read_at is not None
    assert rows["Siseministeeriumi dokumendiregister"].state == "Ei loeta"
    assert rows["Siseministeeriumi dokumendiregister"].last_read_at is None


def test_haldus_draws_the_table_and_the_overview_signal(client, rf, monkeypatch, reader):
    _fail(3)
    healthy = type("Health", (), {"ok": True, "problem": ""})()
    monkeypatch.setattr(watch, "watch_health", lambda: healthy)
    monkeypatch.setattr(overview, "_riigikogu_problem", lambda: None)
    signal = overview._register_watch(rf.get("/"))
    assert signal.state == overview.PROBLEM and signal.text == KLIM_SENTENCE

    client.force_login(reader)
    body = client.get(reverse("haldus:register_watch_sources")).content.decode()
    assert '<th scope="col">Viimati loetud</th>' in body
    assert "Lugemine ebaõnnestub" in body and "Ei loeta" in body


def test_the_server_alarm_names_the_register():
    assert production_status._register_reading().ok
    _fail(3)
    row = production_status._register_reading()
    assert not row.ok
    assert row.label == "Register reading: Kliimaministeeriumi dokumendiregister"
    assert http.OUT_OF_TIME not in row.detail


def test_each_person_is_told_of_a_failing_register_once(client, specialist, department_head):
    """Owner, 28.12.2026: gone once the person has seen it or pressed ×, for that person and
    that Teema only; a register that is read and fails anew is said again."""
    ours = _teema(specialist, "Kliimaministeerium")
    other = _teema(specialist, "Kliimaministeerium", "Looduskaitseseaduse muutmise eelnõu")
    _fail(3)
    client.force_login(specialist)
    body = _page(client, ours)
    assert 'aria-label="Sulge"' in body and "intersect once" in body
    # Reading the page writes nothing by itself: the browser says when it was on the screen.
    assert not RegisterNoteSeen.objects.exists()
    seen = reverse("matters:register_note_seen", kwargs={"pk": ours.pk})
    # A failure that is not the present one is not kept.
    client.post(seen, {"allikas": KLIM, "alates": "2020-01-01"}, headers={"HX-Request": "true"})
    assert not RegisterNoteSeen.objects.exists()
    for _ in range(2):
        answer = client.post(
            seen, {"allikas": KLIM, "alates": DAY.isoformat()}, headers={"HX-Request": "true"}
        )
        assert answer.status_code == 200
    assert RegisterNoteSeen.objects.count() == 1
    assert "data-register-note" not in _page(client, ours)
    assert "data-register-note" in _page(client, other)
    tab = client.get(reverse("matters:matter_registers", kwargs={"pk": ours.pk})).content.decode()
    assert KLIM_SENTENCE in tab
    client.force_login(department_head)
    assert "data-register-note" in _page(client, ours)
    # Without a script × is a button that comes back to the Teema.
    answer = client.post(seen, {"allikas": KLIM, "alates": DAY.isoformat()})
    assert answer.status_code == 302 and "data-register-note" not in _page(client, ours)

    _night(DAY + dt.timedelta(days=3))
    for night in range(4, 7):
        _night(DAY + dt.timedelta(days=night), KLIM_REGISTER="ei vasta")
    assert "data-register-note" in _page(client, ours)
