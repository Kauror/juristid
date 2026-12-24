"""Riigi Teataja's list of draft procedures as a register source (ADR 0277).

Every answer is synthetic, in the shape the site gave on 2026-12-24, and goes
through the real `sources.http` door with the network replaced. The list is not
a published interface, so most of these tests are about an answer that changed:
it must be a failed reading, never «nothing new».
"""

from __future__ import annotations

import datetime as dt
import json

import pytest
from django.urls import reverse
from django.utils import timezone

from app.register_watch import ai, coverage, phrases, register_files, views, watch
from app.register_watch.models import (
    FindingStatus,
    RegisterState,
    WatchFinding,
    WatchSource,
    WatchTarget,
)
from app.register_watch.sources import http, riigi_teataja
from app.register_watch.sources.http import FetchError
from tests import factories
from tests.test_register_watch import _Response

pytestmark = pytest.mark.django_db

TODAY = dt.date(2026, 12, 24)
SINCE = TODAY - dt.timedelta(days=watch.SEARCH_DAYS)
EIS = "https://eelnoud.valitsus.ee/main/mount/docList/00000000-0000-0000-0000-00000000000"


def _stage(name, when, status, level="Siseministeerium", url=EIS + "1?activity=1"):
    return {"etapp": name, "aeg": when, "staatus": status, "tasand": level, "menetlusTeave": url}


def _row(number, title, *stages):
    return {
        "id": 1,
        "menetlusKaik": number,
        "pealkiri": title,
        "eelnouLiik": "SEAD",
        "menetluseAlgus": "2026-12-02T11:31:55.328Z",
        "etapid": list(stages) or [_stage("Kooskõlastamine", "2026-12-02T11:31:55Z", "Algatatud")],
    }


WEAPONS = _row(
    "SIM/26-9001",
    "Relvaseaduse ja\nlõhkematerjaliseaduse muutmise seadus",
    _stage("Esitamine", "2026-12-21T22:30:00Z", "Esitatud", "Vabariigi Valitsus"),
    _stage("Kooskõlastamine", "2026-12-15T21:59:00Z", "Lõppenud"),
    _stage("Kooskõlastamine", "2026-12-15T21:59:00Z", "Lõppenud", url=EIS + "1?activity=2"),
    _stage("Kooskõlastamine", "2026-12-02T11:31:55.328Z", "Algatatud"),
)


class _Site:
    """The search as the site does it: number prefix, one piece of text in the title."""

    def __init__(self, *rows, cap=30, answer=None, blind=False):
        self.rows, self.cap, self.answer, self.blind = rows, cap, answer, blind
        self.asked: list[dict] = []
        self.requests: list = []

    def open(self, request, timeout=None):
        body = json.loads(request.data)
        self.asked.append(body)
        self.requests.append(request)
        if self.answer is not None:
            return _Response(json.dumps(self.answer).encode())
        word = body["general"]["searchText"].casefold()
        found = [
            row
            for row in self.rows
            if row["menetlusKaik"].startswith(body["precise"]["menetluseNr"])
            and word in row["pealkiri"].casefold()
            and not (self.blind and word)
        ]
        # The site shows a draft once per matching stage, and counts it so.
        found = [row for row in found for _ in row["etapid"]]
        return _Response(json.dumps({"kokku": len(found), "tulemused": found[: self.cap]}).encode())


@pytest.fixture
def site(monkeypatch, settings):
    settings.REGISTER_WATCH_FETCH = True
    monkeypatch.setattr(http, "_last_call", {})
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    monkeypatch.setattr(riigi_teataja, "_proved", {})

    def use(*rows, **how):
        opener = _Site(*rows, **how)
        monkeypatch.setattr(http, "_OPENER", opener)
        return opener

    return use


def _stages(text, **how):
    return riigi_teataja.stages("SIM", text, since=SINCE, today=TODAY, **how)


# -- reading -----------------------------------------------------------------------


def test_each_stage_of_the_named_draft_is_one_item(site):
    site(WEAPONS, _row("SIM/26-9002", "Relvaseaduse rakendamise määrus"))

    found = _stages("Relvaseaduse lõhkematerjaliseaduse")

    assert [(item.occurred_on.isoformat(), item.title) for item in found] == [
        # 22:30 UTC is already the next day in Tallinn.
        (
            "2026-12-22",
            "Esitamine (esitatud): Relvaseaduse ja lõhkematerjaliseaduse muutmise seadus",
        ),
        (
            "2026-12-15",
            "Kooskõlastamine (lõppenud): Relvaseaduse ja lõhkematerjaliseaduse muutmise seadus",
        ),
        (
            "2026-12-02",
            "Kooskõlastamine (algatatud): Relvaseaduse ja lõhkematerjaliseaduse muutmise seadus",
        ),
    ]
    assert found[0].detail == "SIM/26-9001 · Vabariigi Valitsus"
    assert found[0].url == EIS + "1?activity=1"
    assert (found.short, found.unread) == (0, 0)


def test_only_the_first_word_is_sent_and_nothing_says_who_asks(site):
    opener = site(WEAPONS)

    _stages("Relvaseaduse lõhkematerjaliseaduse")

    [body] = opener.asked
    assert body["general"]["searchText"] == "Relvaseaduse"
    assert body["precise"] == {
        "menetluseNr": "SIM/",
        "menetluseAlgus": "2022-01-01T00:00:00+02:00",
    }
    [request] = opener.requests
    assert request.full_url == f"https://{riigi_teataja.HOST}{riigi_teataja.PATH}"
    assert request.get_header("User-agent") == http.PLAIN_USER_AGENT
    assert "Juristid" not in str(request.headers) and "Kaubandus" not in str(request.headers)


def test_an_eis_number_follows_that_one_draft(site):
    opener = site(WEAPONS, _row("SIM/26-90011", "Muu eelnõu"))

    found = _stages(" sim/26-9001 ")

    assert {item.detail.split(" · ")[0] for item in found} == {"SIM/26-9001"}
    assert opener.asked[0]["general"]["searchText"] == ""


def test_an_eis_number_that_is_not_there_is_an_error(site):
    site(WEAPONS)
    with pytest.raises(FetchError, match="SIM/26-1234 ei leitud"):
        _stages("SIM/26-1234")
    with pytest.raises(FetchError, match="ei ole selle ministeeriumi"):
        _stages("REM/26-0001")


def test_an_old_draft_that_moves_again_gives_only_the_new_stage(site):
    site(
        _row(
            "SIM/25-9003",
            "Relvaseaduse muutmise seadus",
            _stage("Esitamine", "2026-12-20T08:00:00Z", "Esitatud"),
            _stage("Kooskõlastamine", "2025-03-01T08:00:00Z", "Algatatud"),
        )
    )
    assert [item.occurred_on for item in _stages("Relvaseaduse")] == [dt.date(2026, 12, 20)]


def test_a_draft_is_followed_to_its_publication(site):
    act = "https://www.riigiteataja.ee/akt/100000000000"
    site(
        _row(
            "SIM/26-9004",
            "Relvaseaduse muutmise seadus",
            _stage("Avaldamine", "2026-12-22T08:00:00Z", None, "Riigi Teataja", act),
            _stage(
                "Menetlus lõppenud",
                "2026-12-16T08:00:00Z",
                "Vastu võetud",
                "Riigikogu",
                "http://www.riigikogu.ee/tegevus/eelnoud/eelnou/x",
            ),
        )
    )

    published, adopted = _stages("Relvaseaduse")
    assert (published.title, published.url) == ("Avaldamine: Relvaseaduse muutmise seadus", act)
    assert adopted.url == "https://www.riigikogu.ee/tegevus/eelnoud/eelnou/x"

    assert [i.title for i in _stages("Relvaseaduse", parliament=False)] == [published.title]


@pytest.mark.parametrize(
    "url", ["javascript:alert(1)", "https://example.test/x", None, "https://[x", EIS + "a b"]
)
def test_an_address_elsewhere_becomes_the_lists_own_page(site, url):
    stage = _stage("Kooskõlastamine", "2026-12-02T11:00:00Z", "Algatatud", url=url)
    site(_row("SIM/26-9001", "Relvaseaduse muutmise seadus", stage))
    [item] = _stages("Relvaseaduse")
    assert item.url == "https://www.riigiteataja.ee/et/eelnoud/menetluskaik/SIM/26-9001"


# -- a full page -------------------------------------------------------------------


def _many(year, n):
    return [_row(f"SIM/{year}-{i:04d}", f"Relvaseaduse muudatus {i}") for i in range(n)]


def test_more_than_a_page_is_read_a_year_at_a_time(site):
    opener = site(*_many(26, 20), *_many(25, 20))

    found = _stages("Relvaseaduse")

    assert [body["precise"]["menetluseNr"] for body in opener.asked] == [
        "SIM/",
        "SIM/26-",
        "SIM/25-",
        "SIM/24-",
        "SIM/23-",
        "SIM/22-",
    ]
    assert len(found) == 40 and found.short == 0


def test_a_year_that_does_not_fit_is_said(site):
    site(*_many(26, 45))
    target = WatchTarget(source=WatchSource.RT_SIM, identifier="Relvaseaduse")
    found = _stages("Relvaseaduse")
    assert watch.shortfall(target, found, today=TODAY) == (
        "loeti 30 rida 45-st, ülejäänud jäid lugemata"
    )


# -- an answer that changed ----------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "words"),
    [
        ([], "võõra kujuga"),
        ({"total": 1, "results": []}, "võõra kujuga"),
        ({"kokku": 1}, "võõra kujuga"),
        ({"kokku": "0", "tulemused": []}, "võõra kujuga"),
        ({"kokku": 4, "tulemused": []}, "loendas 4"),
        ({"kokku": 1, "tulemused": [{**WEAPONS, "etapid": []}]}, "võõra kujuga"),
        ({"kokku": 1, "tulemused": [{"number": "SIM/26-9001"}]}, "võõra kujuga"),
        ({"kokku": 1, "tulemused": [_row("REM/26-0001", "Relvaseaduse")]}, "võõra kujuga"),
        ({"kokku": 1, "tulemused": [_row("SIM/26-0001", "Muu")]}, "ei vasta otsingule"),
        ({"kokku": 0, "tulemused": []}, "ei näita ühtki eelnõu"),
    ],
)
def test_a_changed_answer_is_a_failed_reading(site, answer, words):
    site(answer=answer)
    with pytest.raises(FetchError, match=words):
        _stages("Relvaseaduse")


def test_nothing_found_is_believed_only_while_the_search_works(site):
    opener = site(_row("SIM/26-9002", "Kodakondsuse seaduse muutmine"))
    assert _stages("Relvaseaduse") == []
    assert len(opener.asked) == 3  # the search, the newest draft, and that draft by its word
    assert _stages("Lennundusseaduse") == []
    assert len(opener.asked) == 4  # proved once a run

    riigi_teataja._proved.clear()
    site(_row("SIM/26-9002", "Kodakondsuse seaduse muutmine"), blind=True)
    with pytest.raises(FetchError, match="ei leia olemasolevat"):
        _stages("Relvaseaduse")


def test_a_stage_that_cannot_be_read_is_counted(site):
    bad = {"nimi": "Kooskõlastamine"}
    good = _stage("Kooskõlastamine", "2026-12-02T11:00:00Z", "Algatatud")
    site(_row("SIM/26-9001", "Relvaseaduse muutmise seadus", good, bad))
    found = _stages("Relvaseaduse")
    assert (len(found), found.unread) == (1, 1)


# -- the watch ---------------------------------------------------------------------


def _teema(ministry="Siseministeerium", **extra):
    extra.setdefault("title", "Relvaseaduse ja lõhkematerjaliseaduse muutmise seaduse eelnõu")
    matter = factories.MatterFactory(**extra)
    matter.source_organisations.add(factories.OrganisationFactory(name=ministry))
    return matter


@pytest.mark.parametrize(
    ("ministry", "source"),
    [
        ("Siseministeerium", WatchSource.RT_SIM),
        ("Regionaal- ja Põllumajandusministeerium", WatchSource.RT_REM),
        ("Välisministeerium", WatchSource.RT_VAM),
    ],
)
def test_the_three_ministries_are_followed_by_the_titles_words(ministry, source):
    matter = _teema(ministry)
    assert phrases.ministry_source(matter) == source
    [target] = watch.ensure_targets(matter)
    assert (target.source, target.identifier) == (source, "Relvaseaduse lõhkematerjaliseaduse")


def test_a_night_offers_the_stages_once_and_asks_no_model(site, settings, monkeypatch):
    settings.REGISTER_WATCH_AI = True
    judged = []
    monkeypatch.setattr(ai, "judge", lambda matter, found, usage, client=None: judged.extend(found))
    site(WEAPONS)
    matter = _teema()

    record = watch.run([matter], today=TODAY)
    assert (record.errors, record.findings_offered) == ([], 3)
    assert judged == []
    assert watch.run([matter], today=TODAY).findings_new == 0

    finding = WatchFinding.objects.filter(matter=matter, status=FindingStatus.PENDING).first()
    assert finding is not None
    assert register_files.locate(finding.target.source, finding.external_id) == []


def test_a_failed_night_is_on_the_run_and_not_a_check(site):
    site(answer={"kokku": 0, "tulemused": []})
    matter = _teema()

    record = watch.run([matter], use_ai=False, today=TODAY)

    target = WatchTarget.objects.get(matter=matter)
    assert target.checked_at is None and "ei näita ühtki eelnõu" in target.last_error
    assert len(record.errors) == 1 and record.targets_checked == 0


def test_a_followed_bill_brings_its_parliament_stages_itself(site):
    site(
        _row(
            "SIM/26-9004",
            "Relvaseaduse ja lõhkematerjaliseaduse muutmise seadus",
            _stage("Esimene lugemine", "2026-12-16T08:00:00Z", "Saadetud", "Riigikogu"),
            _stage("Esitamine", "2026-12-10T08:00:00Z", "Esitatud", "Vabariigi Valitsus"),
        )
    )
    matter = _teema()
    [target] = watch.ensure_targets(matter)
    assert len(watch.read(target, today=TODAY)) == 2
    WatchTarget.objects.create(
        matter=matter, source=WatchSource.RIIGIKOGU, identifier="u", origin="LINKED"
    )
    assert [i.title.split(" ")[0] for i in watch.read(target, today=TODAY)] == ["Esitamine"]


def test_the_tab_says_the_stages_are_read_and_the_letters_are_not(client, specialist):
    matter = _teema(owner=specialist)
    client.force_login(specialist)
    tab = reverse("matters:matter_registers", kwargs={"pk": matter.pk})
    page = reverse("matters:matter_detail", kwargs={"pk": matter.pk})
    note = (
        "<strong>Automaatselt loetakse ainult eelnõu etappe Riigi Teatajast.</strong> "
        "Siseministeeriumi dokumendiregistrit ei saa automaatselt lugeda. "
        f'<a href="{coverage.UNREAD_REGISTERS["Siseministeerium"]}" target="_blank" '
        'rel="noopener noreferrer">Mine registrisse</a>'
    )

    assert note in client.get(tab).content.decode()
    watch.ensure_targets(matter)
    for url in (page, tab):
        body = client.get(url).content.decode()
        assert note in body and coverage.UNREAD_REGISTERS["Siseministeerium"] in body

    WatchTarget.objects.create(
        matter=matter, source=WatchSource.RIIGIKOGU, identifier="u", origin="LINKED"
    )
    assert views.WATCHED_LINE in client.get(tab).content.decode()
    assert "data-register-note" not in client.get(page).content.decode()


@pytest.fixture
def _sweep_on(settings):
    settings.REGISTER_SWEEP = True


def _nights(first: int, last: int) -> None:
    """The watch, then the sweep's record, which never holds a Riigi Teataja list."""
    for n in range(first, last):
        day = TODAY + dt.timedelta(days=n)
        watch.run(use_ai=False, today=day)
        coverage.record_night({}, today=day)


@pytest.mark.usefixtures("_sweep_on")
def test_three_nights_the_list_cannot_be_read_are_said_on_the_teema(client, specialist, site):
    matter = _teema(owner=specialist)
    site(answer={"tulemused": "?"})
    _nights(0, 2)
    assert coverage.notes(matter)[0].kind == "stages"
    _nights(2, 3)

    [note] = coverage.notes(matter)
    assert note.kind == "failing" and note.link == "Ava Riigi Teataja"
    assert note.text.startswith(
        "Siseministeeriumi eelnõude etappe ei ole õnnestunud Riigi Teatajast lugeda alates "
    )
    assert note.text.endswith(". Kontrolli eelnõu etappe ja ministeeriumi kirju.")
    client.force_login(specialist)
    page = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
    assert riigi_teataja.LIST_URL in page.content.decode()

    # Nobody follows the ministry any more: there is nothing left to fail.
    WatchTarget.objects.update(active=False)
    _nights(3, 4)
    assert not RegisterState.objects.filter(source=WatchSource.RT_SIM).exists()


def test_a_night_without_a_question_counts_neither_way(site):
    _teema()
    site(answer={"tulemused": "?"})
    _nights(0, 1)
    WatchTarget.objects.update(updated_at=timezone.now() - dt.timedelta(days=1))
    for n in range(1, 4):
        coverage.record_night({}, today=TODAY + dt.timedelta(days=n))
    assert RegisterState.objects.get(source=WatchSource.RT_SIM).failed_nights == 1
    assert not RegisterState.objects.filter(source=WatchSource.RT_REM).exists()


def test_a_list_read_that_night_is_read_whatever_the_sweep_did(site):
    _teema()
    site(WEAPONS)
    _nights(0, 3)
    state = RegisterState.objects.get(source=WatchSource.RT_SIM)
    assert state.failed_nights == 0 and state.last_read_at is not None


@pytest.mark.parametrize("association", ["Autoliit", "Zooliit"])
def test_an_association_beside_the_ministry_changes_nothing(association):
    matter = _teema()
    matter.source_organisations.add(factories.OrganisationFactory(name=association))
    [target] = watch.ensure_targets(matter)
    assert target.source == WatchSource.RT_SIM
    [note] = coverage.notes(matter)
    assert note.kind == "stages" and note.text.startswith("Siseministeeriumi ")


def test_a_bill_in_the_riigikogu_does_not_carry_the_lists_failure(monkeypatch):
    matter = _teema(title="Relvaseaduse eelnõu (973 SE)")
    broken = RegisterState(source=WatchSource.RT_SIM, failed_nights=3, failing_since=TODAY)
    monkeypatch.setattr(coverage, "failing", lambda: [broken])
    assert coverage.notes(matter) == []


def test_a_lawyer_can_give_an_eis_number_on_the_tab(client, specialist):
    matter = _teema(owner=specialist)
    client.force_login(specialist)
    client.post(
        reverse("register_watch:phrase", kwargs={"pk": matter.pk}),
        {"allikas": WatchSource.RT_SIM, "sonad": "SIM/26-9001", "tagasi": "teema"},
    )
    assert WatchTarget.objects.get(matter=matter, active=True).identifier == "SIM/26-9001"
