"""The nightly look at new koda.ee overviews (docs/adr/0283 §13)."""

from __future__ import annotations

import datetime as dt
from urllib.parse import quote

import pytest
from django.utils import timezone

from app.ai_helpers import news_match, news_watch, overview_watch
from app.ai_helpers.enums import ProposalStatus
from app.ai_helpers.models import NewsMatch
from app.core.management.commands import nightly_maintenance
from app.matters.enums import WebsiteOverviewKind
from app.matters.models import MatterWebsiteOverview
from app.matters.website_overview_services import plan_website_overview, publish_website_overview
from tests import factories
from tests.test_haldus_waiting import _list

pytestmark = pytest.mark.django_db

NOW = timezone.make_aware(dt.datetime(2026, 12, 27, 0, 30))
DAY = dt.date(2026, 12, 15)
PATH = "/et/meie-moju/hetkel-kasil/"
SITE = "https://www.koda.ee"
TITLE = "Avalda arvamust uue tarbijakaitsealase koostöö määruse ettepaneku kohta"
MINISTRY = "Majandus- ja Kommunikatsiooniministeerium"


def html(title=TITLE, *, day=DAY, body="", lawyer="Marija Näidis", files=()):
    """An overview as koda.ee draws it, down to what the check reads."""
    links = "".join(
        f'<a href="/sites/default/files/content-type/content/2026-12/{quote(f)}">x</a>'
        for f in files
    )
    return (
        f'<meta property="og:title" content="{title}">'
        f'<script>{{"datePublished":"{day.isoformat()}T09:46:58+02:00"}}</script>'
        '<div class="node node--type-current-draft node--view-mode-full ds-2col">'
        f"<p>{body}</p>{links}</div>"
        f'<div class="people--sideblock"><h3 class="people--sideblock--name">\n {lawyer} </h3>'
    )


class Site:
    def __init__(self) -> None:
        self.current: dict[str, str] = {}
        self.archive: dict[str, str] = {PATH + "vana": html("Vana", day=dt.date(2025, 1, 1))}
        self.read: list[str] = []
        self.down: set[str] = set()

    def add(self, name, page, *, archived=True):
        (self.archive if archived else self.current)[PATH + name] = page
        return SITE + PATH + name

    def __call__(self, url, **_):
        self.read.append(url)
        if url in self.down:
            return ""
        for address, pages in (
            (overview_watch.LIST_URL, self.current),
            (overview_watch.ARCHIVE_URL, self.archive),
        ):
            if url == address:
                own = f'<a href="{PATH}arhiiv">Arhiiv</a><a href="?page=1">2</a>'
                return own + "".join(f'<a href="{p}">a</a><a href="{p}">Vaata</a>' for p in pages)
        return (self.current | self.archive)[url.removeprefix(SITE)]


@pytest.fixture
def site(monkeypatch, settings):
    settings.KODA_NEWS_CHECK = True
    fake = Site()
    monkeypatch.setattr(overview_watch, "read_koda_page", fake)
    monkeypatch.setattr(news_watch, "PAUSE_SECONDS", 0)
    return fake


@pytest.fixture
def lawyer(specialist):
    specialist.display_name = "Marija Näidis"
    specialist.save()
    return specialist


@pytest.fixture
def teema(lawyer):
    def make(title="EL tarbijakaitsepakett", **fields):
        given = {"owner": lawyer, "received_date": dt.date(2026, 12, 1), **fields}
        return factories.MatterFactory(title=title, **given)

    return make


def test_an_overview_is_suggested_once_and_yes_files_it_as_one(site, teema, signed_in, lawyer):
    matter = teema(response_deadline=dt.date(2026, 12, 23))
    teema("Pakendiseaduse muutmine", response_deadline=dt.date(2026, 12, 23))
    url = site.add("tarbijakaitse", html())
    assert overview_watch.run(now=NOW) == 1
    row = NewsMatch.objects.get()
    assert (row.url, row.title, row.published_on, row.same_file) == (url, TITLE, DAY, "")
    assert list(row.matters.all()) == [matter]
    assert row.reason == "Sarnane: tarbijakaitsepakett, sama jurist, lähedased kuupäevad"
    page = _list(signed_in, liik="uudised")
    assert f"Ülevaade · koda.ee · 15.12.2026 · {row.reason}" in page and "AI:" not in page

    site.read.clear()
    assert overview_watch.run(now=NOW) == 0
    assert url not in site.read, "a suggested overview is not read again"

    news_match.accept(row, actor=lawyer, matters=[matter])
    filed = MatterWebsiteOverview.objects.get(matter=matter)
    assert (filed.kind, filed.url, filed.title) == (WebsiteOverviewKind.OVERVIEW, url, TITLE)
    news_match.take_back(row, actor=lawyer)
    row.refresh_from_db()
    assert row.status == ProposalStatus.PENDING
    assert not MatterWebsiteOverview.objects.live().filter(matter=matter).exists()


def test_a_lawyer_shown_by_the_first_name_is_the_one_on_the_page(teema, lawyer):
    matter = teema()
    page = overview_watch.read("u", html())
    for shown, points in (("Marija", 2), ("Marija Näidis", 2), ("Mari", 0), ("Näidis", 0), ("", 0)):
        matter.owner.display_name = shown
        assert overview_watch._people(matter, page) == points, shown


@pytest.mark.parametrize(("deadline", "suggested"), [(dt.date(2026, 12, 23), 1), (None, 0)])
def test_words_only_in_the_text_need_every_sign(site, teema, deadline, suggested):
    ministry = factories.OrganisationFactory(name=MINISTRY)
    teema("Tootevastutus ja võlaõigus", addressee_organisation=ministry, response_deadline=deadline)
    text = f"Tootevastutus muutub, võlaõigus samuti. {MINISTRY}"
    site.add("vastutus", html("Kes hakkavad vastutama puudusega toote eest?", body=text))
    assert overview_watch.run(now=NOW) == suggested


def test_a_teema_far_behind_the_likeliest_is_left_out(site, teema):
    right = teema("Reisibüroode ja reisijateveo käibemaks", response_deadline=dt.date(2026, 12, 23))
    teema("Reisijate pakett")
    site.add("reis", html("Jaga mõtteid reisibüroode ja reisijateveo käibemaksu kohta"))
    assert overview_watch.run(now=NOW) == 1
    assert list(NewsMatch.objects.get().matters.all()) == [right]


@pytest.mark.parametrize("archived", [True, False])
def test_the_list_and_the_archive_are_both_read(site, teema, archived):
    teema(response_deadline=dt.date(2026, 12, 23))
    site.add("tarbijakaitse", html(), archived=archived)
    assert overview_watch.run(now=NOW) == 1


@pytest.mark.parametrize(("received", "suggested"), [("2026-11-20", 1), ("2025-11-20", 0)])
def test_a_closed_teema_without_a_closing_day_is_compared(site, teema, received, suggested):
    began = dt.date.fromisoformat(received)
    due = dt.date(2026, 12, 23)
    teema(is_open=False, record_mode="ARCHIVE", received_date=began, response_deadline=due)
    site.add("tarbijakaitse", html())
    assert overview_watch.run(now=NOW) == suggested


def test_the_same_file_is_enough(site, teema, capture_evidence, pdf_bytes):
    matter = teema("Hoopis muu pealkiri", owner=None)
    name = "Pakendimääruse ettepanek ja seletuskiri (111 lk).pdf"
    got = NOW - dt.timedelta(days=20)
    capture_evidence(matter, pdf_bytes, name, "application/pdf", acquired_at=got)
    site.add("tarbijakaitse", html(files=[name]))
    assert overview_watch.run(now=NOW) == 1
    row = NewsMatch.objects.get()
    assert (row.same_file, row.reason, list(row.matters.all())) == (name, "", [matter])


@pytest.mark.parametrize(
    ("title", "fields"),
    [
        # The same lawyer, ministry and dates, and nothing about the subject.
        ("Pakendiseaduse muutmine", {}),
        # The words alone.
        ("EL tarbijakaitsepakett", {"owner": None, "response_deadline": None}),
        # Another time.
        (
            "EL tarbijakaitsepakett",
            {"received_date": dt.date(2024, 3, 1), "response_deadline": None},
        ),
        ("EL tarbijakaitsepakett", {"received_date": dt.date(2027, 3, 1)}),
        # What every such page says is not a subject.
        ("Euroopa Komisjoni ettepaneku mõjutav muudatus", {}),
    ],
)
def test_what_is_not_like_enough(site, teema, title, fields):
    teema(title, **{"response_deadline": dt.date(2026, 12, 23), **fields})
    site.add("tarbijakaitse", html(body=MINISTRY))
    assert overview_watch.run(now=NOW) == 0


def test_the_ministry_counts_in_any_case_form(teema):
    body = factories.OrganisationFactory(name=MINISTRY)
    matter = teema("Tarbijakaitseseaduse muutmine", owner=None, addressee_organisation=body)
    matter.response_deadline = dt.date(2026, 12, 23)
    matter.save()
    page = overview_watch.read(
        "u",
        html(
            "Mida arvad tarbijakaitseseaduse muudatustest?",
            body=("Seisukoha saadan majandus- ja kommunikatsiooniministeeriumile."),
        ),
    )
    (found,) = overview_watch.likeness(page, overview_watch.teemad_since(DAY))
    assert found.signs == ("sama ministeerium", "lähedased kuupäevad")


@pytest.mark.parametrize(("teemad", "suggested"), [(3, 3), (4, 0)])
def test_teemad_equally_like_that_do_not_all_fit_say_nothing(site, teema, teemad, suggested):
    for _ in range(teemad):
        teema(response_deadline=dt.date(2026, 12, 23))
    site.add("tarbijakaitse", html())
    overview_watch.run(now=NOW)
    assert NewsMatch.matters.through.objects.count() == suggested


def test_an_overview_a_lawyer_added_or_an_old_one_is_not_suggested(site, teema, lawyer):
    matter = teema(response_deadline=dt.date(2026, 12, 23))
    url = site.add("tarbijakaitse", html())
    site.add("eelmine", html(day=dt.date(2026, 11, 30)))
    plan = plan_website_overview(matter=matter, actor=lawyer)
    publish_website_overview(overview=plan, url=url, published_on=None, actor=lawyer)
    assert overview_watch.run(now=NOW) == 0 and url not in site.read


def test_switched_off_and_a_dry_run_read_nothing(site, settings):
    nightly_maintenance.run(dry_run=True, now=NOW)
    settings.KODA_NEWS_CHECK = False
    assert overview_watch.run(now=NOW) == 0 and site.read == []


@pytest.mark.parametrize("down", [overview_watch.LIST_URL, overview_watch.ARCHIVE_URL, "pages"])
def test_koda_ee_not_answering_is_named(site, monkeypatch, settings, down):
    monkeypatch.setattr(news_watch, "run", lambda *, now: 0)
    site.down |= {SITE + PATH + "vana"} if down == "pages" else {down}
    counts = nightly_maintenance.run(now=NOW)
    assert (counts["unread"], counts["failed"]) == (["koda_overviews"], [])


def test_a_solution_is_not_a_subject():
    """The trial of 28.12.2026 tied the two titles by «lahendused» and the lawyer."""
    of_page = overview_watch._subject("Mida arvad digiidentiteedikukru lahendusest?")
    of_teema = overview_watch._subject("Tööga seotud tervisekahju hüvitamise lahendused")
    assert of_page and of_teema
    assert not [t for t in (*of_page, *of_teema) if t.key.startswith("lahend")]
