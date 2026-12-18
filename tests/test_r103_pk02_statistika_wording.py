"""r103 PK-02: Statistika wording and periods (audit r99 DATA-05, UX-06, UX-15, DATA-13).

Text and links only: no figure changes here. What each test pins:

* DATA-05 — the registered-submissions breakdown says it counts registered
  opinions, not every sent one.
* UX-06 — a lawyer reads Estonian names; catalogue keys are muted codes beside
  them, never the only label, and the build's stage is an operator's word.
* UX-15 — a Statistika tab carries the period over, in the words the
  destination reads, or nothing when it has no equal.
* DATA-13 — a period the opinion list cannot show is said, not swapped
  silently for the last 12 months, and a count over such a span links nowhere.
"""

from __future__ import annotations

import datetime as dt
import re
import uuid

import pytest
from django.urls import reverse
from django.utils import timezone

from app.legacy_import.lovable_sync_models import (
    LovableOpinionOutcome,
    LovableSyncRun,
    OpinionOutcome,
    SyncMode,
    SyncTrigger,
)
from app.reporting import metric_catalogue as keys
from app.reporting import opinion_stats as stats
from app.reporting import opinion_views
from app.reporting.context import ReportingContext, parse_period
from app.reporting.metric_catalogue import DEFERRED_METRICS, deferred_metrics, definition
from app.reporting.selectors import sent_opinions
from tests import factories

TODAY = dt.date(2026, 11, 16)
_REAL_LOCALDATE = timezone.localdate

#: A catalogue key or enum value: capitals and underscores, six or more.
RAW_KEY = re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]{4,}\b")


def _without_code(html: str) -> str:
    """The page's text with every <code> element and every tag attribute removed."""
    html = re.sub(r"<code\b[^>]*>.*?</code>", "", html, flags=re.S)
    html = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S)
    return re.sub(r"<[^>]+>", " ", html)


def _main(html: str) -> str:
    start = html.index("<main")
    return html[start : html.index("</main>", start)]


# ---------------------------------------------------------------------------
# DATA-05: the registered-submissions breakdown says what it counts
# ---------------------------------------------------------------------------


def test_the_breakdown_by_kind_says_it_counts_registered_opinions():
    """Not every sent opinion: only the ones registered as a submission (DATA-05)."""
    spec = definition(keys.SUBMISSIONS_BY_KIND)

    assert spec.label_et == "Registreeritud arvamused liigi järgi"
    # A label, not a definition change: the version stays.
    assert spec.version == 2


# ---------------------------------------------------------------------------
# UX-06: Estonian names first, keys only as muted codes
# ---------------------------------------------------------------------------


def test_every_deferred_metric_has_an_estonian_name():
    rows = deferred_metrics()

    assert [key for _name, key, _reason in rows] == list(DEFERRED_METRICS)
    for name, key, reason in rows:
        assert name and not RAW_KEY.search(name), key
        assert reason == DEFERRED_METRICS[key]
        # No model field path in the reason either.
        assert "Submission." not in reason and "sent_at" not in reason, key


@pytest.mark.django_db
def test_andmekvaliteet_shows_no_raw_key_outside_a_code(client, world):
    client.force_login(world.martin)

    body = client.get(reverse("reporting:quality")).content.decode()

    for name, key, _reason in deferred_metrics():
        assert name in body
        assert f'<code class="muted">{key}</code>' in body
    leaked = RAW_KEY.findall(_without_code(_main(body)))
    assert leaked == [], leaked


@pytest.mark.django_db
def test_definitsioonid_shows_no_raw_key_outside_a_code(client, world):
    client.force_login(world.martin)

    body = client.get(reverse("reporting:definitions")).content.decode()

    assert "Teemasid perioodil" in body
    assert '<code class="muted">MATTERS_TOTAL@1</code>' in body
    # The time basis is named in Estonian, not by its enum value.
    assert "Saabumise kuupäev" in body
    leaked = RAW_KEY.findall(_without_code(_main(body)))
    assert leaked == [], leaked


@pytest.mark.django_db
def test_a_cards_definition_panel_names_no_key(client, world):
    """«Kuidas arvutatakse?» on a card: plain questions, the basis a word.

    The version number left the card's panel (owner, 2026-12-14): it is a
    developer's fact, and Definitsioonid still shows it beside the key.
    """
    client.force_login(world.martin)

    body = client.get(reverse("reporting:matters"), {"periood": "koik"}).content.decode()

    assert "Mida loetakse" in body
    assert "Definitsiooni versioon" not in body
    for jargon in ("Populatsioon", "kirje liik", "päritolu NATIVE"):
        assert jargon not in body, jargon
    assert not re.search(r"[A-Z_]{6,}@\d", body)
    for value in ("REPORTING_YEAR", "RECEIVED_DATE", "POINT_IN_TIME", "WHOLE_CORPUS"):
        assert value not in _without_code(_main(body)), value


@pytest.mark.django_db
def test_a_lawyer_on_haldus_does_not_see_the_stage(client, settings):
    """The build line keeps its revision and time; stage and environment are operators' (UX-06)."""
    settings.APPLICATION_BUILT_AT = "2026-08-19T11:52:22Z"
    settings.APPLICATION_REVISION = "ceb324c"
    settings.APPLICATION_STAGE = "Stage 4"
    settings.APPLICATION_ENVIRONMENT = "production"
    client.force_login(factories.UserFactory())

    body = client.get(reverse("haldus:index")).content.decode()
    start = body.index('id="rakenduse-versioon"')
    line = body[start : body.index("</p>", start)]

    assert "ceb324c" in line and "19.8.2026 14:52" in line
    assert "Stage 4" not in line and "production" not in line


# ---------------------------------------------------------------------------
# UX-15: a tab carries the period
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("period", "expected"),
    [
        (stats.year_period(2024, TODAY), "2024"),
        (stats.year_period(2026, TODAY), "2026"),
        (stats.custom_period(dt.date(2022, 1, 1), TODAY), "2022-2026"),
        (stats.custom_period(dt.date(2023, 1, 1), dt.date(2024, 12, 31)), "2023-2024"),
        (stats.custom_period(dt.date(2024, 1, 1), dt.date(2024, 12, 31)), "2024"),
        # Since ADR 0261 the year tabs read days: the last 12 months and any two days
        # travel as they are. The last 3 months still have no equal there.
        (stats.rolling_period("3", TODAY), ""),
        (stats.rolling_period("12", TODAY), "12kuud"),
        (
            stats.custom_period(dt.date(2024, 3, 1), dt.date(2024, 12, 31)),
            "2024-03-01..2024-12-31",
        ),
        (
            stats.custom_period(dt.date(2024, 1, 1), dt.date(2024, 6, 30)),
            "2024-01-01..2024-06-30",
        ),
    ],
)
def test_ulevaades_period_in_the_year_tabs_words(period, expected):
    assert opinion_views.reporting_period(period, TODAY) == expected


@pytest.fixture
def frozen_today(monkeypatch):
    def frozen(value=None, timezone=None):
        return TODAY if value is None else _REAL_LOCALDATE(value, timezone)

    monkeypatch.setattr("django.utils.timezone.localdate", frozen)
    return TODAY


def _tabs(body: str) -> dict[str, str]:
    found = re.findall(
        r'<a class="tabs__tab[^"]*"\s+(?:aria-current="page"\s+)?href="([^"]+)">([^<]+)</a>', body
    )
    return {label: href.replace("&amp;", "&") for href, label in found}


@pytest.mark.django_db
def test_a_year_chosen_on_ulevaade_is_the_year_on_seis(client, specialist, frozen_today):
    """Ülevaade → Seis keeps 2024 instead of dropping it (UX-15)."""
    client.force_login(specialist)

    tabs = _tabs(
        client.get(
            reverse("reporting:dashboard"), {"periood": "aasta", "aasta": "2024"}
        ).content.decode()
    )

    assert tabs["Seis"] == "/statistika/seis/?periood=2024"
    assert tabs["Teemad"] == "/statistika/teemad/?periood=2024"
    assert tabs["Tegevus"] == "/statistika/tegevus/?periood=2024"
    assert tabs["Ülevaade"] == "/statistika/?periood=aasta&aasta=2024"
    seis = client.get(tabs["Seis"])
    assert seis.context["reporting"].period.key == "2024"


@pytest.mark.django_db
def test_rolling_months_on_ulevaade_are_not_passed_off_as_a_year(client, specialist, frozen_today):
    client.force_login(specialist)

    tabs = _tabs(client.get(reverse("reporting:dashboard"), {"periood": "3"}).content.decode())

    assert tabs["Seis"] == "/statistika/seis/"
    assert tabs["Ülevaade"] == "/statistika/?periood=3"


@pytest.mark.django_db
def test_a_period_chosen_on_seis_is_the_same_span_on_ulevaade(client, specialist, frozen_today):
    """Seis «Käesolev aasta» used to reach Ülevaade as «periood=kaesolev»: 12 months, silently."""
    client.force_login(specialist)

    current = _tabs(client.get(reverse("reporting:overview")).content.decode())
    previous = _tabs(
        client.get(reverse("reporting:overview"), {"periood": "eelmine"}).content.decode()
    )
    years = _tabs(
        client.get(reverse("reporting:overview"), {"periood": "2023-2024"}).content.decode()
    )

    # The shared quick period travels by its own name, which Ülevaade reads (ADR 0261).
    assert current["Ülevaade"] == "/statistika/?periood=kaesolev"
    assert client.get(current["Ülevaade"]).context["period"] == stats.quick_period(
        stats.CURRENT_YEAR, TODAY
    )
    assert previous["Ülevaade"] == "/statistika/?periood=aasta&aasta=2025"
    assert years["Ülevaade"] == "/statistika/?periood=vali&alates=2023-01-01&kuni=2024-12-31"
    # The year tabs keep the whole filter state, as before.
    assert current["Teemad"] == "/statistika/teemad/?periood=kaesolev"
    dashboard = client.get(previous["Ülevaade"])
    assert dashboard.context["period"] == stats.year_period(2025, TODAY)
    assert dashboard.context["period_refusal"] == ""


@pytest.mark.django_db
def test_a_year_ulevaade_cannot_show_is_not_carried(client, specialist, frozen_today):
    client.force_login(specialist)

    tabs = _tabs(client.get(reverse("reporting:overview"), {"periood": "2008"}).content.decode())

    assert tabs["Ülevaade"] == "/statistika/"


# ---------------------------------------------------------------------------
# DATA-13: a period the list cannot show is said
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "params",
    [
        {"periood": "aasta", "aasta": "2008"},
        {"periood": "aasta", "aasta": "2027"},
        {"periood": "vali", "alates": "2008-01-01", "kuni": "2008-12-31"},
        {"periood": "vali", "alates": "2026-11-01", "kuni": "2026-11-17"},
        {"periood": "midagi"},
    ],
)
def test_an_unreadable_period_is_refused_in_words(params):
    """The fallback stays the last 12 months, but the reader is told (DATA-13)."""
    assert stats.parse_period(params, TODAY) == stats.rolling_period("12", TODAY)

    refusal = stats.period_refusal(params, TODAY)

    assert "ei saa lugeda" in refusal
    assert "01.01.2011–16.11.2026" in refusal
    assert "viimase 12 kuu" in refusal


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"periood": ""},
        {"periood": "3"},
        {"periood": "aasta", "aasta": "2011"},
        {"periood": "vali", "alates": "2011-01-01", "kuni": "2026-11-16"},
    ],
)
def test_a_readable_or_absent_period_needs_no_word(params):
    assert stats.period_refusal(params, TODAY) == ""


@pytest.mark.django_db
def test_the_opinion_list_says_when_it_cannot_show_the_period(client, specialist, frozen_today):
    client.force_login(specialist)

    refused = client.get(reverse("reporting:opinion_rows"), {"periood": "aasta", "aasta": "2008"})
    shown = client.get(reverse("reporting:opinion_rows"), {"periood": "aasta", "aasta": "2024"})
    page = client.get(reverse("reporting:dashboard"), {"periood": "aasta", "aasta": "2008"})

    assert "Aadressis olevat perioodi ei saa lugeda" in refused.content.decode()
    assert "Aadressis olevat perioodi ei saa lugeda" not in shown.content.decode()
    assert "Aadressis olevat perioodi ei saa lugeda" in page.content.decode()


def _context(viewer, period: str) -> ReportingContext:
    return ReportingContext(
        viewer=viewer, period=parse_period(period, TODAY), today=TODAY, now=timezone.now()
    )


@pytest.mark.django_db
def test_a_count_over_a_span_the_list_cannot_show_links_nowhere(specialist, frozen_today):
    """A 2008 bar used to open the last 12 months under its own number (DATA-13)."""
    context = _context(specialist, "koik")

    assert sent_opinions.rows_url(context, year=2008) == ""
    assert sent_opinions.rows_url(context, year=2027) == ""
    assert sent_opinions.rows_url(context, since=dt.date(2009, 1, 1)) == ""
    assert sent_opinions.rows_url(_context(specialist, "2008")) == ""
    assert sent_opinions.rows_url(_context(specialist, "2009-2012")) == ""
    # What the list can show still links, as before.
    assert sent_opinions.rows_url(context, year=2011) == (
        "/statistika/arvamused-valja/?periood=aasta&aasta=2011"
    )
    assert sent_opinions.rows_url(_context(specialist, "2023-2024")) == (
        "/statistika/arvamused-valja/?periood=vali&alates=2023-01-01&kuni=2024-12-31"
    )
    # «Kõik aastad» travels by its own name, which the list reads (ADR 0261).
    assert sent_opinions.rows_url(context) == "/statistika/arvamused-valja/?periood=koik"


@pytest.mark.django_db
def test_a_2009_opinion_counts_without_a_link_to_a_list_that_omits_it(specialist, frozen_today):
    """The audit's regression case: a fact in 2009 and its bar must not disagree."""
    matter = factories.MatterFactory(owner=specialist, title="Vana teema")
    at = dt.datetime(2026, 11, 11, 3, 0, tzinfo=dt.UTC)
    run = LovableSyncRun.objects.create(
        run_key=f"pk02-{uuid.uuid4().hex[:12]}",
        trigger=SyncTrigger.SCHEDULED,
        mode=SyncMode.APPLY,
        started_at=at,
        mapping_version="lovable-sync/test",
    )
    LovableOpinionOutcome.objects.create(
        matter=matter,
        source_id=uuid.uuid4(),
        outcome=OpinionOutcome.SENT,
        sent_on=dt.date(2009, 5, 5),
        run=run,
        source_snapshot_sha256="0" * 64,
        recorded_at=at,
    )
    context = _context(specialist, "koik")

    years = {fact.sent_on.year for fact in sent_opinions.facts(context)}

    assert 2009 in years
    assert sent_opinions.rows_url(context, year=2009) == ""
