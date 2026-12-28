"""The nightly look at new koda.ee articles (docs/adr/0283 §10)."""

from __future__ import annotations

import datetime as dt
from urllib.parse import quote

import pytest
from django.utils import timezone

from app.ai_helpers import news_watch, overview_watch
from app.ai_helpers.models import NewsMatch
from app.core import nightly_outcome
from app.core.enums import Visibility
from app.core.management.commands import nightly_maintenance
from app.documents.models import Document
from app.matters.website_overview_services import plan_website_overview, publish_website_overview
from tests import factories
from tests.test_haldus_waiting import _list

pytestmark = pytest.mark.django_db

NOW = timezone.make_aware(dt.datetime(2026, 12, 27, 0, 30))
SITE = "https://www.koda.ee"
NEWS = f"{SITE}/et/uudised/"
FILE = "10 12 2026 Kriisiplaani nõuded eelnõu"


class Site:
    """koda.ee, as far as the check reads it."""

    def __init__(self) -> None:
        self.articles: dict[str, tuple[dt.datetime, str]] = {}
        self.read: list[str] = []
        self.down: set[str] = set()

    def add(self, name: str, *files: str, day: dt.datetime = NOW - dt.timedelta(days=2)) -> str:
        links = "".join(f'<a href="/sites/default/files/2026-12/{quote(f)}">x</a>' for f in files)
        self.articles[NEWS + name] = (
            day,
            f'<meta property="og:title" content="Uudis {name}">'
            f'<script>{{"datePublished":"{day.isoformat()}"}}</script>{links}',
        )
        return NEWS + name

    def __call__(self, url: str, **_: object) -> str:
        self.read.append(url)
        if url in self.down:
            return ""
        if url == news_watch.LIST_URL:
            return "".join(
                f"<sitemap><loc>{SITE}/sitemap.xml?page={n}</loc></sitemap>" for n in range(1, 6)
            )
        if "sitemap.xml?page=" in url:
            other = f"<url><loc>{SITE}/et/teenused</loc></url>"
            if url.endswith(("3", "4")):
                half = url.endswith("4")
                return other + "".join(
                    f"<url><loc>{link}</loc><lastmod>{day.isoformat()}</lastmod></url>"
                    for n, (link, (day, _)) in enumerate(self.articles.items())
                    if bool(n % 2) == half
                )
            return other
        return self.articles[url][1]


@pytest.fixture
def site(monkeypatch, settings):
    settings.KODA_NEWS_CHECK = True
    fake = Site()
    monkeypatch.setattr(news_watch, "read_koda_page", fake)
    monkeypatch.setattr(news_watch, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(overview_watch, "run", lambda *, now: 0)
    # An article nobody matches, so that both of the last pages hold news.
    fake.add("vana", day=NOW - dt.timedelta(days=400))
    fake.add("vana-kaks", day=NOW - dt.timedelta(days=400))
    return fake


@pytest.fixture
def document(capture_evidence, pdf_bytes):
    def make(matter, name=f"{FILE}.docx", *, days_ago=3, **fields):
        day = NOW - dt.timedelta(days=days_ago)
        version = capture_evidence(matter, pdf_bytes, name, "application/pdf", acquired_at=day)
        if fields:
            Document.objects.filter(pk=version.document_id).update(**fields)
        return version

    return make


@pytest.fixture
def teema(specialist):
    return factories.MatterFactory(owner=specialist, title="Kriisiplaanid")


def test_an_article_with_the_teemas_file_is_suggested_once(site, document, teema, signed_in):
    document(teema)
    url = site.add("kriisiplaan", "lisa.pdf", f"{FILE}_0.pdf")
    site.add("muu", "Hoopis teine pikk fail.pdf")
    assert news_watch.run(now=NOW) == 1
    row = NewsMatch.objects.get()
    assert (row.url, row.title, row.same_file, row.reason) == (
        url,
        "Uudis kriisiplaan",
        f"{FILE}_0.pdf",
        "",
    )
    assert list(row.matters.all()) == [teema] and row.published_on == dt.date(2026, 12, 25)
    page = _list(signed_in, liik="uudised")
    assert f"Sama fail: {FILE}_0.pdf" in page and "AI:" not in page
    site.read.clear()
    assert news_watch.run(now=NOW) == 0
    assert url not in site.read, "a suggested article is not read again"
    assert NEWS + "muu" in site.read, "one without a match is, while it is new"
    assert NEWS + "vana" not in site.read


def test_an_article_a_lawyer_added_is_not_read(site, document, teema, specialist):
    document(teema)
    url = site.add("kriisiplaan", f"{FILE}.pdf")
    publish_website_overview(
        overview=plan_website_overview(matter=teema, actor=specialist),
        url=url,
        published_on=None,
        actor=specialist,
    )
    assert news_watch.run(now=NOW) == 0 and url not in site.read


@pytest.mark.parametrize(
    ("name", "fields"),
    [
        ("lisa 1.pdf", {}),
        ("Seletuskiri (18 lk)_0.pdf", {}),
        (f"{FILE}.pdf", {"visibility_override": Visibility.RESTRICTED}),
        (f"{FILE}.pdf", {"removed_at": NOW}),
        (f"{FILE}.pdf", {"days_ago": 70}),
    ],
)
def test_what_is_no_evidence(site, document, teema, name, fields):
    document(teema, name, **fields)
    site.add("kriisiplaan", name)
    assert news_watch.run(now=NOW) == 0


@pytest.mark.parametrize(("teemad", "suggested"), [(3, 1), (4, 0)])
def test_a_file_on_many_teemad_says_nothing(site, document, specialist, teemad, suggested):
    for _ in range(teemad):
        document(factories.MatterFactory(owner=specialist))
    site.add("kriisiplaan", f"{FILE}.pdf")
    assert news_watch.run(now=NOW) == suggested
    assert NewsMatch.matters.through.objects.count() == teemad * suggested


def test_switched_off_reads_nothing(site, settings):
    settings.KODA_NEWS_CHECK = False
    assert news_watch.run(now=NOW) == 0 and site.read == []


@pytest.mark.parametrize("down", [news_watch.LIST_URL, f"{SITE}/sitemap.xml?page=4", "all"])
def test_koda_ee_not_answering_alarms_on_the_third_night(site, down):
    url = site.add("kriisiplaan", f"{FILE}.pdf")
    site.down.add(url if down == "all" else down)
    for night, outcome in enumerate(
        (nightly_outcome.SUCCEEDED_NO_NEW, nightly_outcome.SUCCEEDED_NO_NEW, nightly_outcome.FAILED)
    ):
        since = NOW + dt.timedelta(days=night)
        counts = nightly_maintenance.run(now=NOW)
        assert (counts["unread"], counts["failed"], counts["status"]) == (["koda_news"], [], "ok")
        verdict = nightly_outcome.classify("maintenance", since=since, rc=0, reported=counts)
        assert verdict.outcome == outcome and "koda_news" in verdict.reason
        assert verdict.counts["unread_koda_news"] == 1
        nightly_outcome.remember(verdict, rc=0, seconds=1, night="", cycle_start=since)


def test_a_fault_of_our_own_fails_the_same_night(site, monkeypatch):
    monkeypatch.setattr(news_watch, "documents_since", lambda since: 1 / 0)
    counts = nightly_maintenance.run(now=NOW)
    assert counts["failed"] == ["koda_news"] and counts["unread"] == []


def test_one_night_reads_a_bounded_number_and_a_dry_run_none(site, monkeypatch):
    monkeypatch.setattr(news_watch, "MOST_ARTICLES", 2)
    for n in range(5):
        site.add(f"uudis-{n}")
    news_watch.run(now=NOW)
    assert sum(NEWS in url for url in site.read) == 2
    site.read.clear()
    nightly_maintenance.run(dry_run=True, now=NOW)
    assert site.read == []


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Koja arvamus_0.pdf", "koja arvamus.docx"),
        ("Koja-arvamus (1).pdf", "Koja arvamus.asice"),
        ("KOJA ARVAMUS.PDF", "koja_arvamus.pdf"),
    ],
)
def test_the_same_file_under_another_name(one, other):
    assert news_watch.file_key(one) == news_watch.file_key(other)
    assert news_watch.file_key("Arvamus 2025.pdf") != news_watch.file_key("Arvamus 2026.pdf")


@pytest.mark.parametrize(
    ("name", "says"),
    [
        ("Seletuskiri (18 lk)_0.pdf", False),
        ("Seaduseelnõu (4 lk).pdf", False),
        ("Määruse ettepanek (200 lk).pdf", False),
        ("Poliitiline teatis _16 lk_.pdf", False),
        ("Koja arvamus 2026.pdf", False),
        ("Määruse eelnõu ja seletuskiri EN.docx", False),
        ("Seletuskiri 1082 SE.pdf", True),
        ("Ettepanek COM(2026) 599.pdf", True),
        ("CELEX_52026PC0482_ET_TXT.pdf", True),
        ("Üleriigilise planeeringu seletuskiri (2).pdf", True),
        ("EN_2027_piirarv_VVm.pdf", True),
    ],
)
def test_a_name_of_a_kind_of_document_is_no_evidence(name, says):
    assert news_watch.says_its_subject(name) is says
