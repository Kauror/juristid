"""r104 J-12 option C (owner, 30.11.2026): the ECB USD reference rate, fetched nightly and
stored insert-only (`app.ai_usage.ecb`, ADR 0236 amendment). Synthetic data; the network is a
fake (`fetch`), never the ECB.

What is proved: the stored figure is the ECB's own «USD per 1 EUR» and converts a USD price as
the operator's `set_ai_price --fx-per-eur` does; the date is the file's ``Cube time``; an
existing rate is never modified; a run is idempotent; missed publication days are caught up from
the 90-day file without inventing a weekend or holiday rate; every malformed, foreign,
implausible, oversize or unavailable answer stores nothing and says why; the nightly verdict and
the Haldus line say what happened; the five-day staleness rule is unchanged.
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.urls import reverse

from app.ai_usage import ecb, prices, report
from app.ai_usage.models import AiFxRate, AiPrice, UsageStatus
from app.core import integration_status, nightly_outcome
from app.core.models import NightlyStepRecord
from app.register_watch.sources import http
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified

pytestmark = pytest.mark.django_db

FRI = dt.date(2026, 11, 27)
MON = dt.date(2026, 11, 30)
TUE = dt.date(2026, 12, 1)


def _xml(days: dict[dt.date, str | list[str] | None], *, ns: str = ecb.EUROFXREF) -> bytes:
    """An ECB-shaped file. A day's value: one rate, several USD rates, or None (no USD)."""
    cubes = []
    for day, value in sorted(days.items(), reverse=True):
        rows = ["<Cube currency='JPY' rate='162.10'/>"]
        for rate in [] if value is None else [value] if isinstance(value, str) else value:
            rows.append(f"<Cube currency='USD' rate='{rate}'/>")
        rows.append("<Cube currency='GBP' rate='0.8421'/>")
        cubes.append(f"<Cube time='{day.isoformat()}'>{''.join(rows)}</Cube>")
    return (
        "<?xml version='1.0' encoding='UTF-8'?>"
        f'<gesmes:Envelope xmlns:gesmes="{ecb.GESMES}" xmlns="{ns}">'
        "<gesmes:subject>Reference rates</gesmes:subject>"
        "<gesmes:Sender><gesmes:name>European Central Bank</gesmes:name></gesmes:Sender>"
        f"<Cube>{''.join(cubes)}</Cube></gesmes:Envelope>"
    ).encode()


class FakeECB:
    """The network: answers per URL; records what was asked and the size limit it was given."""

    def __init__(self, daily: bytes | Exception, history: bytes | Exception | None = None):
        self.answers = {ecb.DAILY_URL: daily, ecb.HISTORY_URL: history}
        self.asked: list[tuple[str, int]] = []

    def __call__(self, url: str, max_bytes: int) -> bytes:
        self.asked.append((url, max_bytes))
        answer = self.answers[url]
        if answer is None:
            raise AssertionError(f"not expected: {url}")
        if isinstance(answer, Exception):
            raise answer
        return answer

    @property
    def urls(self) -> list[str]:
        return [url for url, _ in self.asked]


@pytest.fixture(autouse=True)
def _on(settings):
    settings.AI_FX_FETCH = True
    apply_admin_gate(settings)
    from django.core.cache import cache

    cache.delete(ecb.LAST_ATTEMPT_KEY)  # the in-process cache outlives a test


def _store(day: dt.date, rate: str, source: str = "https://www.ecb.europa.eu/manual") -> None:
    prices.add_rate(currency="USD", on_date=day, per_eur=rate, source=source)


def _rates() -> dict[dt.date, Decimal]:
    return dict(AiFxRate.objects.filter(currency="USD").values_list("on_date", "per_eur"))


# -- success, direction, date ------------------------------------------------------------


def test_a_new_publication_is_stored_with_the_ecbs_own_date_and_figure():
    _store(FRI, "1.0957")
    fake = FakeECB(_xml({MON: "1.0612"}))
    result = ecb.retrieve(today=TUE, fetch=fake)
    assert result.status == ecb.STORED and result.stored == [MON]
    row = AiFxRate.objects.get(currency="USD", on_date=MON)
    # The publication day (Cube time), not the day of the run; the URL is the source.
    assert (row.on_date, row.per_eur, row.source) == (MON, Decimal("1.0612"), ecb.DAILY_URL)
    # Friday → Monday leaves no weekday unread: the 90-day file is not needed.
    assert fake.urls == [ecb.DAILY_URL]
    assert fake.asked[0][1] == ecb.DAILY_MAX_BYTES


def test_the_stored_figure_is_usd_per_eur_and_converts_a_usd_price_as_set_ai_price_does():
    """Known pair: ECB «1 EUR = 1.25 USD». A USD 1.25 cost is EUR 1.00, never EUR 1.5625."""
    _store(dt.date(2026, 11, 26), "1.24")
    ecb.retrieve(today=dt.date(2026, 11, 28), fetch=FakeECB(_xml({FRI: "1.25"})))
    call_command(
        "set_ai_price",
        "--currency",
        "USD",
        "--fx-per-eur",
        "1.25",
        "--fx-date",
        FRI.isoformat(),
        "--fx-source",
        "https://www.ecb.europa.eu/x",
    )  # the operator's command with the same figure: «already present», no second row
    assert _rates()[FRI] == Decimal("1.25")
    AiPrice.objects.create(
        model="m",
        currency="USD",
        input_per_mtok=Decimal("1.25"),
        output_per_mtok=Decimal("0"),
        effective_from=dt.date(2026, 11, 1),
        source_url="https://example.test/p",
        verified_on=dt.date(2026, 11, 26),
    )
    cost = report.cost_of(
        report.PriceBook.load(),
        model="m",
        day=FRI,
        status=UsageStatus.MEASURED,
        input_tokens=1_000_000,
        output_tokens=0,
        cache_read=0,
        cache_creation=0,
    )
    assert (cost.original, cost.currency, cost.eur, cost.rate_on) == (
        Decimal("1.25"),
        "USD",
        Decimal("1"),
        FRI,
    )


# -- weekends, holidays, idempotence, conflicts ------------------------------------------


def test_a_weekend_has_no_publication_and_is_not_an_error():
    _store(FRI, "1.0957")
    fake = FakeECB(_xml({FRI: "1.0957"}))
    result = ecb.retrieve(today=dt.date(2026, 11, 29), fetch=fake)  # Sunday
    assert result.status == ecb.NO_NEW and not result.stored
    assert "nädalavahetus" in result.reason
    assert fake.urls == [ecb.DAILY_URL]
    assert _rates() == {FRI: Decimal("1.0957")}
    verdict = nightly_outcome.classify(
        "ecb-fx",
        since=dt.datetime(2026, 11, 28, 22, tzinfo=dt.UTC),
        rc=0,
        reported=result.counts(),
    )
    assert verdict.outcome == nightly_outcome.SUCCEEDED_NO_NEW


def test_missed_days_across_a_holiday_are_caught_up_without_inventing_a_rate():
    """Easter 2027: Good Friday 26.3 and Easter Monday 29.3 have no ECB rate. The newest stored
    rate is Wednesday 24.3; Thursday 25.3 was missed. Tuesday 30.3's run reads the 90-day file
    and stores 25.3 and 30.3 — and nothing for 26–29.3."""
    _store(dt.date(2027, 3, 24), "1.0800")
    history = _xml(
        {
            dt.date(2027, 3, 30): "1.0830",
            dt.date(2027, 3, 25): "1.0810",
            dt.date(2027, 3, 24): "1.0800",
            dt.date(2027, 3, 23): "1.0790",
        }
    )
    fake = FakeECB(_xml({dt.date(2027, 3, 30): "1.0830"}), history)
    result = ecb.retrieve(today=dt.date(2027, 3, 31), fetch=fake)
    assert result.status == ecb.STORED
    assert result.stored == [dt.date(2027, 3, 25), dt.date(2027, 3, 30)]
    assert fake.urls == [ecb.DAILY_URL, ecb.HISTORY_URL]
    assert fake.asked[1][1] == ecb.HISTORY_MAX_BYTES
    assert sorted(_rates()) == [dt.date(2027, 3, 24), dt.date(2027, 3, 25), dt.date(2027, 3, 30)]
    caught = AiFxRate.objects.get(on_date=dt.date(2027, 3, 25))
    assert caught.source == ecb.HISTORY_URL
    # 29.3 is priced with the rate on or before it (25.3), as before; nothing was copied to it.
    assert report.PriceBook.load().rate("USD", dt.date(2027, 3, 29)).on_date == dt.date(2027, 3, 25)
    # The older date (23.3) before the newest stored one is not back-filled.
    assert dt.date(2027, 3, 23) not in _rates()


def test_catch_up_is_bounded_to_ninety_days():
    _store(dt.date(2026, 6, 1), "1.1000")  # long ago
    published = {TUE - dt.timedelta(days=n) for n in (1, 2, 50, 89, 90, 91, 120)}
    published = {d for d in published if d.weekday() < 5}
    fake = FakeECB(_xml({MON: "1.0600"}), _xml(dict.fromkeys(published, "1.0600")))
    result = ecb.retrieve(today=TUE, fetch=fake)
    assert result.status == ecb.STORED
    within = sorted(d for d in published if (TUE - d).days <= ecb.CATCH_UP_DAYS)
    assert result.stored == within and len(within) < len(published)
    assert set(_rates()) == {dt.date(2026, 6, 1), *within}


def test_a_second_run_changes_nothing():
    _store(FRI, "1.0957")
    for _ in range(2):
        result = ecb.retrieve(today=TUE, fetch=FakeECB(_xml({MON: "1.0612"})))
    assert result.status == ecb.NO_NEW and result.already == 1 and not result.stored
    assert AiFxRate.objects.filter(currency="USD").count() == 2


def test_a_stored_rate_that_differs_from_the_ecbs_is_refused_and_never_rewritten():
    _store(FRI, "1.0957")
    result = ecb.retrieve(today=dt.date(2026, 11, 28), fetch=FakeECB(_xml({FRI: "1.1000"})))
    assert result.status == ecb.CONFLICT
    assert "salvestatud kurss erineb EKP omast; kurssi ei muudetud" in result.reason
    assert "1.0957" in result.reason and "1.1000" in result.reason
    assert _rates() == {FRI: Decimal("1.0957")}
    verdict = nightly_outcome.classify(
        "ecb-fx",
        since=dt.datetime(2026, 11, 27, 22, tzinfo=dt.UTC),
        rc=0,
        reported=result.counts(),
    )
    assert verdict.outcome == nightly_outcome.PARTIAL and "not rewritten" in verdict.reason


# -- refusals: nothing is stored -------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "said"),
    [
        (b"<gesmes:Envelope", "ei ole XML"),
        (_xml({MON: "1.0612"}, ns="http://example.test/other"), "vale nimeruum"),
        (_xml({MON: None}), "USD kurss puudub või on mitu korda (0)"),
        (_xml({MON: ["1.0612", "1.0613"]}), "USD kurss puudub või on mitu korda (2)"),
        (_xml({MON: "1,0612"}), "ei ole kümnendarv"),
        (_xml({MON: "1.0612345"}), "ei ole kümnendarv"),
        (_xml({MON: "0.0957"}), "väljaspool usutavat vahemikku"),
        (_xml({MON: "1.0612", FRI: "1.0957"}), "päevafailis on 2 kuupäeva"),
        (_xml({dt.date(2026, 12, 2): "1.0612"}), "on tulevikus"),
        (_xml({MON: "1.0612"}).replace(b"?>", b'?><!DOCTYPE x [<!ENTITY a "b">]>', 1), "DTD"),
        (b"x" * (ecb.DAILY_MAX_BYTES + 1), "suurem kui"),
        (b"   ", "tühi"),
    ],
    ids=[
        "not-xml",
        "wrong-namespace",
        "missing-usd",
        "two-usd",
        "comma-decimal",
        "seven-places",
        "implausible",
        "two-days-in-daily",
        "future-date",
        "dtd",
        "oversize",
        "empty",
    ],
)
def test_a_refused_answer_stores_nothing_and_says_why(body, said):
    _store(FRI, "1.0957")
    result = ecb.retrieve(today=TUE, fetch=FakeECB(body))
    assert result.status == ecb.MALFORMED
    assert said in result.reason, result.reason
    assert _rates() == {FRI: Decimal("1.0957")}
    verdict = nightly_outcome.classify(
        "ecb-fx",
        since=dt.datetime(2026, 11, 30, 22, tzinfo=dt.UTC),
        rc=1,
        reported=result.counts(),
    )
    assert verdict.outcome == nightly_outcome.FAILED
    assert verdict.reason.startswith("ECB answer refused; nothing stored")


def test_a_jump_of_more_than_ten_percent_from_the_stored_rate_is_refused():
    _store(FRI, "1.0957")
    result = ecb.retrieve(today=TUE, fetch=FakeECB(_xml({MON: "1.2500"})))
    assert result.status == ecb.MALFORMED and "erineb eelmisest" in result.reason
    assert MON not in _rates()


@pytest.mark.parametrize(
    "failure",
    [
        http.DeadlineExceeded("www.ecb.europa.eu ei vastanud ettenähtud aja jooksul"),
        http.FetchError("www.ecb.europa.eu vastas 503", status=503),
    ],
    ids=["timeout", "http-503"],
)
def test_an_unavailable_source_stores_nothing_and_warns(monkeypatch, failure, caplog):
    _store(FRI, "1.0957")

    def door(url, **kw):
        assert url == ecb.DAILY_URL and kw["permitted"] == ecb.URLS
        assert kw["seconds"] == ecb.CALL_SECONDS and kw["max_bytes"] == ecb.DAILY_MAX_BYTES
        raise failure

    monkeypatch.setattr(http, "get_fixed", door)
    result = ecb.retrieve(today=TUE)  # the real fetch, through the register watch's door
    assert result.status == ecb.UNAVAILABLE
    assert result.reason.startswith("EKP allikas ei vastanud: ") and str(failure) in result.reason
    assert _rates() == {FRI: Decimal("1.0957")}
    assert "ecb rate: nothing stored (unavailable)" in caplog.text
    verdict = nightly_outcome.classify(
        "ecb-fx",
        since=dt.datetime(2026, 11, 30, 22, tzinfo=dt.UTC),
        rc=1,
        reported=result.counts(),
    )
    assert verdict.outcome == nightly_outcome.FAILED
    assert verdict.reason.startswith("ECB source unavailable; nothing stored")


def test_a_catch_up_whose_history_cannot_be_read_stores_not_even_the_daily_rate():
    """Storing Tuesday's rate behind a missed Monday would leave a hole no later night fills."""
    _store(dt.date(2026, 11, 26), "1.0950")  # Thursday: Friday was missed
    fake = FakeECB(_xml({MON: "1.0612"}), ecb.SourceError("late"))
    result = ecb.retrieve(today=TUE, fetch=fake)
    assert result.status == ecb.UNAVAILABLE
    assert list(_rates()) == [dt.date(2026, 11, 26)]


def test_the_two_files_disagreeing_on_a_date_is_refused():
    _store(dt.date(2026, 11, 26), "1.0950")
    fake = FakeECB(_xml({MON: "1.0612"}), _xml({MON: "1.0700", FRI: "1.0957"}))
    result = ecb.retrieve(today=TUE, fetch=fake)
    assert result.status == ecb.MALFORMED and "annavad eri kursi" in result.reason
    assert list(_rates()) == [dt.date(2026, 11, 26)]


def test_the_door_refuses_any_address_but_the_two_ecb_files_before_opening_a_socket(settings):
    settings.REGISTER_WATCH_FETCH = False  # get_fixed has the caller's switch, not this one
    for url in (
        "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip",
        "http://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml",
        "https://evil.example/stats/eurofxref/eurofxref-daily.xml",
    ):
        with pytest.raises(http.FetchError, match="keelatud aadress"):
            http.get_fixed(url, permitted=ecb.URLS, max_bytes=10, seconds=1)


def test_switched_off_nothing_is_fetched(settings):
    settings.AI_FX_FETCH = False
    fake = FakeECB(_xml({MON: "1.0612"}))
    result = ecb.retrieve(today=TUE, fetch=fake)
    assert result.status == ecb.OFF and fake.asked == []
    verdict = nightly_outcome.classify(
        "ecb-fx", since=dt.datetime(2026, 11, 30, 22, tzinfo=dt.UTC), rc=0, reported=None
    )
    assert verdict.outcome == nightly_outcome.SKIPPED_DELIBERATE


# -- the command and the nightly step ---------------------------------------------------


def test_the_command_ends_with_the_machine_line_and_fails_when_nothing_could_be_read(
    monkeypatch, capsys
):
    _store(FRI, "1.0957")
    monkeypatch.setattr(ecb, "_https_get", FakeECB(_xml({MON: "1.0612"})))
    monkeypatch.setattr(ecb.timezone, "localdate", lambda: TUE)
    call_command("fetch_ecb_rates", "--outcome-json")
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert last.startswith(ecb.OUTCOME_PREFIX)
    reported = json.loads(last.removeprefix(ecb.OUTCOME_PREFIX))
    assert (reported["status"], reported["stored"], reported["published"]) == (
        "stored",
        1,
        MON.isoformat(),
    )
    monkeypatch.setattr(ecb, "_https_get", FakeECB(ecb.SourceError("503")))
    with pytest.raises(SystemExit) as stopped:
        call_command("fetch_ecb_rates", "--outcome-json")
    assert stopped.value.code == 1
    assert '"status": "unavailable"' in capsys.readouterr().out


def test_the_step_is_scheduled_in_its_own_lane_with_its_budget():
    from django.conf import settings

    from app.core import nightly_schedule

    assert "ecb-fx" in nightly_outcome.STEPS and "ecb-fx" in nightly_outcome.NEW_STEPS
    assert nightly_schedule.EXECUTION_BUDGET["ecb-fx"] == dt.timedelta(minutes=8)
    assert nightly_schedule.FINISH_BY["ecb-fx"] <= nightly_schedule.CYCLE_COMPLETE_BY
    text = (settings.BASE_DIR / "scripts/deploy/juristid-nightly-cycle.sh").read_text("utf-8")
    # ecb-fx still has its own lane; survey-stats follows it inside that lane (ADR 0246 amendment)
    lane = "(\n  run_step ecb-fx - || true\n  run_step survey-stats - || true\n) &\necb_lane=$!"
    assert lane in text
    assert "bounded ecb-fx fetch_ecb_rates --outcome-json" in text
    # ecb-fx is a bounded step; survey-stats, maintenance and documents follow it in the list.
    [line] = [row for row in text.splitlines() if row.startswith("BOUNDED_STEPS=(")]
    assert "ecb-fx" in line.removeprefix("BOUNDED_STEPS=(").removesuffix(")").split()
    assert "survey-stats" in line


def test_a_night_before_the_kit_installs_the_step_is_not_partial_for_it():
    """Released before the host script: the step is «not installed», never «kirje puudub»."""
    start = dt.datetime(2026, 11, 30, 22, 0, tzinfo=dt.UTC)
    for step in nightly_outcome.STEPS:
        if step != "ecb-fx":
            nightly_outcome.remember(
                nightly_outcome.StepOutcome(step, nightly_outcome.SUCCEEDED),
                rc=0,
                cycle_start=start,
            )
    later = start + dt.timedelta(days=1, hours=7)
    [night] = [n for n in integration_status.history(30, now=later).nights if n.start == start]
    ecb_step = next(s for s in night.steps if s.step == "ecb-fx")
    assert not ecb_step.expected and not ecb_step.missing
    assert night.state == integration_status.COMPLETED
    # From its first record on it counts: a later night without it is «kirje puudub».
    nightly_outcome.remember(
        nightly_outcome.StepOutcome("ecb-fx", nightly_outcome.FAILED, "ECB source unavailable"),
        rc=1,
        cycle_start=start + dt.timedelta(days=1),
    )
    for step in nightly_outcome.STEPS:
        if step != "ecb-fx":
            for days in (1, 2):
                nightly_outcome.remember(
                    nightly_outcome.StepOutcome(step, nightly_outcome.SUCCEEDED),
                    rc=0,
                    cycle_start=start + dt.timedelta(days=days),
                )
    nights = {
        n.day: n for n in integration_status.history(30, now=later + dt.timedelta(days=2)).nights
    }
    first = nights[dt.date(2026, 12, 2)]
    assert first.state == integration_status.FAILED  # the ECB step's failure is said
    second = nights[dt.date(2026, 12, 3)]
    assert next(s for s in second.steps if s.step == "ecb-fx").missing
    assert NightlyStepRecord.objects.filter(step="ecb-fx").count() == 1


# -- Haldus «Arvestuse seis» -------------------------------------------------------------


@pytest.fixture
def admin(client):
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    return client


def test_the_page_says_the_last_retrieval_and_that_a_failure_changed_nothing(admin):
    _store(FRI, "1.0957")
    AiPrice.objects.create(
        model="m",
        currency="USD",
        input_per_mtok=Decimal("1"),
        output_per_mtok=Decimal("1"),
        effective_from=dt.date(2026, 11, 1),
        source_url="https://example.test/p",
        verified_on=dt.date(2026, 11, 26),
    )
    page = admin.get(reverse("haldus:ai_usage")).content.decode()
    assert "Automaatset EKP kursi laadimist pole veel toimunud" in page
    assert "manage.py fetch_ecb_rates" in page
    ecb.retrieve(today=TUE, fetch=FakeECB(ecb.SourceError("503")))
    page = admin.get(reverse("haldus:ai_usage")).content.decode()
    assert 'statechip--problem">EKP kursi laadimine ebaõnnestus</span>' in page
    assert "EKP allikas ei vastanud: 503" in page
    assert "Ühtegi salvestatud kurssi ei muudetud" in page
    ecb.retrieve(today=TUE, fetch=FakeECB(_xml({MON: "1.0612"})))
    page = admin.get(reverse("haldus:ai_usage")).content.decode()
    assert '">EKP kurss laaditud</span>' in page and "salvestati 1 EKP kurssi" in page


def test_the_staleness_rule_is_unchanged():
    assert prices.STALE_RATE_DAYS == 5
    [state] = report.rate_states(_book_with(MON), MON + dt.timedelta(days=6))
    assert state.stale and state.stale_from == MON + dt.timedelta(days=6)
    [fresh] = report.rate_states(_book_with(MON), MON + dt.timedelta(days=5))
    assert not fresh.stale


def _book_with(day: dt.date) -> report.PriceBook:
    AiFxRate.objects.all().delete()
    AiPrice.objects.all().delete()
    AiPrice.objects.create(
        model="m",
        currency="USD",
        input_per_mtok=Decimal("1"),
        output_per_mtok=Decimal("1"),
        effective_from=dt.date(2026, 11, 1),
        source_url="https://example.test/p",
        verified_on=dt.date(2026, 11, 26),
    )
    ecb.retrieve(
        today=day + dt.timedelta(days=1),
        fetch=FakeECB(_xml({day: "1.0612"}), _xml({day: "1.0612"})),
    )
    return report.PriceBook.load()
