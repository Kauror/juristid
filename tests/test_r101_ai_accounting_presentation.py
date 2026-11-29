"""r101 J-12 (audit r99 INTB-04/05/06): how AI kasutus presents what it knows. Synthetic only.

The rule (ADR 0236) is unchanged and kept apart, everywhere: a **complete** total; a known
subtotal that is a true **lower bound** (cache tokens not reported, «vähemalt»); an
**estimate** on a stale price or rate («ligikaudu» — may be too high as easily as too low);
an **unknown** cost; **no activity**. What r101 changes is only how that is shown:

* INTB-06 — the CSV's «Maksumus on alampiir» is «jah» only for a true lower bound; a stale-rate
  estimate is its own column, and so is «cache tokens not reported»; the cost per classified
  item uses the same decimal point as every other cost.
* INTB-05 — a day whose cost is wholly unknown draws «? teadmata», never an empty (zero) bar;
  a day with an unknown part carries «+ ?»; the cost trend rounds to cents (half up), never
  truncates, and its summary says the known total and the days with an unknown part.
* INTB-04 — the state section shows the newest exchange rate, the first day it counts as old,
  and the existing command that enters a verified ECB rate; STALE_RATE_DAYS is still 5.

Prices: USD 4 in / 20 out / 0.2 cache-read per million tokens; one rate, 27.11.2026, 2 USD/EUR.

  A  28.11  1,000,000 in, cache NOT reported      2.000 EUR  lower bound (rate 1 day old)
  B  3.12   1,000,000 in, cache 0                  2.000 EUR  estimate (rate 6 days old)
  B' 3.12   1,000,000 in, cache NOT reported       2.000 EUR  estimate, cache unknown too
  C  4.12   no usage reported                      unknown
  D  5.12   3,000 in                               0.006 EUR  (0.6 cents: rounds to 1)
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from decimal import Decimal
from typing import Any

import pytest
from django.urls import reverse
from django.utils import timezone

from app.ai_usage import prices, report
from app.ai_usage.models import AiAttempt, AiFxRate, AiOperation, AiPrice, Outcome, UsageStatus
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified

pytestmark = pytest.mark.django_db

M = "claude-opus-5-5"
TZ = report.TALLINN
RATE_DAY = dt.date(2026, 11, 27)
A, B, C, D = (
    dt.date(2026, 11, 28),
    dt.date(2026, 12, 3),
    dt.date(2026, 12, 4),
    dt.date(2026, 12, 5),
)
RANGE = {"periood": "custom", "alates": A.isoformat(), "kuni": D.isoformat()}


@pytest.fixture(autouse=True)
def _gate(settings):
    return apply_admin_gate(settings)


def _at(day: dt.date, hour: int) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hour, 0), tzinfo=TZ)


def _priced(day: dt.date, hour: int, tokens: int, *, cache: int | None = 0) -> AiAttempt:
    op = AiOperation.objects.create(
        service="watch_findings",
        requested_model=M,
        started_at=_at(day, hour),
        finished_at=_at(day, hour) + dt.timedelta(seconds=20),
        outcome=Outcome.SUCCEEDED,
        items_presented=4,
        items_classified=4,
    )
    return AiAttempt.objects.create(
        operation=op,
        sequence=1,
        started_at=_at(day, hour),
        outcome="OK",
        requested_model=M,
        actual_model=M,
        retry_class="final",
        usage_status=UsageStatus.MEASURED,
        input_tokens=tokens,
        output_tokens=0,
        cache_read_tokens=cache,
        cache_creation_tokens=cache,
    )


def _price(**kw: Any) -> None:
    AiPrice.objects.create(
        model=M,
        currency="USD",
        input_per_mtok=Decimal("4"),
        output_per_mtok=Decimal("20"),
        cache_read_per_mtok=Decimal("0.2"),
        effective_from=dt.date(2026, 11, 1),
        source_url="https://example.test/p",
        verified_on=dt.date(2026, 11, 26),
    )


@pytest.fixture
def ledger() -> None:
    _price()
    AiFxRate.objects.create(
        currency="USD", on_date=RATE_DAY, per_eur=Decimal("2"), source="synthetic ECB"
    )
    _priced(A, 10, 1_000_000, cache=None)
    _priced(B, 10, 1_000_000)
    _priced(B, 11, 1_000_000, cache=None)
    op = AiOperation.objects.create(
        service="candidates",
        requested_model=M,
        started_at=_at(C, 10),
        finished_at=_at(C, 10) + dt.timedelta(seconds=20),
        outcome=Outcome.SUCCEEDED,
    )
    AiAttempt.objects.create(
        operation=op,
        sequence=1,
        started_at=_at(C, 10),
        outcome="OK",
        requested_model=M,
        retry_class="final",
        usage_status=UsageStatus.UNAVAILABLE,
    )
    _priced(D, 10, 3_000)


@pytest.fixture
def admin(client):
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    return client


# -- the distinction itself is unchanged -------------------------------------------------------


def test_lower_bound_estimate_unknown_and_complete_stay_apart(ledger):
    assert prices.STALE_RATE_DAYS == 5  # the policy is not changed here (INTB-04)
    fresh = report.summarise(A, A).totals
    assert (fresh.qualifier, fresh.is_lower_bound, fresh.cost_eur) == (
        "vähemalt ",
        True,
        Decimal(2),
    )
    stale = report.summarise(B, B).totals
    assert stale.stale_rate == 2 and stale.qualifier == "ligikaudu " and not stale.is_lower_bound
    unknown = report.summarise(C, C).totals
    assert unknown.unknown_cost_attempts == 1 and unknown.cost_eur == 0 and not unknown.complete
    assert report.known_money(unknown) == "vähemalt 0.0000 €"  # never a bare «0 €»


# -- INTB-06: the CSV says what each figure is ----------------------------------------------------


def _csv(admin) -> list[dict[str, str]]:
    text = admin.get(reverse("haldus:ai_usage_csv"), RANGE).content.decode("utf-8")
    rows = list(csv.reader(io.StringIO(text), delimiter=";"))
    return [dict(zip(rows[0], row, strict=True)) for row in rows[1:]]


def test_the_csv_marks_only_true_lower_bounds_as_lower_bounds(ledger, admin):
    by_day = {(row["Algus"][:10], row["Vahemälu tokenid teadmata"]): row for row in _csv(admin)}
    a = by_day[(A.isoformat(), "jah")]
    assert (a["Maksumus on alampiir"], a["Hinnang vanal hinnal või kursil"]) == ("jah", "")
    b = by_day[(B.isoformat(), "")]  # a stale-rate estimate is NOT a lower bound (ADR 0236)
    assert (b["Maksumus on alampiir"], b["Hinnang vanal hinnal või kursil"]) == ("", "jah")
    both = by_day[(B.isoformat(), "jah")]  # cache unknown on a stale rate: an estimate
    assert (both["Maksumus on alampiir"], both["Hinnang vanal hinnal või kursil"]) == ("", "jah")
    c = by_day[(C.isoformat(), "")]
    assert c["Hinnanguline maksumus EUR"] == "teadmata" and c["Maksumus on alampiir"] == ""
    assert all("," not in row["Hinnanguline maksumus EUR"] for row in by_day.values())


def test_the_cost_per_item_uses_the_same_decimal_point_as_every_cost(ledger, admin):
    page = admin.get(reverse("haldus:ai_usage"), RANGE)
    [watch] = [row for row in page.context["service_rows"] if row[1].items_classified == 16]
    per_item = watch[4]
    assert per_item.startswith("ligikaudu ") and per_item.endswith(" €")
    assert "," not in per_item and "." in per_item
    assert per_item in page.content.decode()


# -- INTB-05: unknown is never drawn as zero; cents are rounded --------------------------------


def test_a_wholly_unknown_day_draws_no_zero_bar(ledger, admin):
    page = admin.get(reverse("haldus:ai_usage"), RANGE).content.decode()
    rows = page.split('<section class="panel" aria-labelledby="aiusage-days">')[1]
    rows = rows.split("</section>")[0]
    c_row = next(r for r in rows.split("<tr>") if f"{C.day}.{C.month}.{C.year}</a>" in r)
    assert "? teadmata" in c_row and "<progress" not in c_row
    a_row = next(r for r in rows.split("<tr>") if f"{A.day}.{A.month}.{A.year}</a>" in r)
    assert "<progress" in a_row and "+ ?" not in a_row


def test_the_cost_trend_rounds_cents_and_says_the_known_total(ledger, admin):
    page = admin.get(reverse("haldus:ai_usage"), RANGE)
    chart = {c["key"]: c for c in page.context["charts"]}["cost"]
    assert [p.value for p in chart["trend"].points] == [200, 400, 0, 1]  # D: 0.6 cents → 1
    assert chart["summary"] == (
        "4 päeva, teadaolev kokku 601 senti; 1 päeval on osa maksumusest teadmata "
        "(joonisel ainult teadaolev osa)."
    )


# -- INTB-04: the rate's age and the way to enter a verified one --------------------------------


def test_the_rate_state_says_when_estimates_turn_approximate():
    _price()
    AiFxRate.objects.create(currency="USD", on_date=RATE_DAY, per_eur=Decimal("2"), source="s")
    book = report.PriceBook.load()
    [before] = report.rate_states(book, dt.date(2026, 12, 2))
    assert (before.currency, before.on_date, before.stale) == ("USD", RATE_DAY, False)
    assert before.stale_from == dt.date(2026, 12, 3)
    [after] = report.rate_states(book, dt.date(2026, 12, 3))
    assert after.stale
    AiFxRate.objects.all().delete()
    [missing] = report.rate_states(report.PriceBook.load(), dt.date(2026, 12, 3))
    assert (missing.on_date, missing.stale) == (None, True)


@pytest.mark.parametrize(("age", "chip"), [(0, "Kurss"), (10, "Vana kurss")])
def test_the_page_shows_the_rate_and_the_command_that_enters_one(admin, age, chip):
    _price()
    today = report.local_date(timezone.now())
    AiFxRate.objects.create(
        currency="USD",
        on_date=today - dt.timedelta(days=age),
        per_eur=Decimal("1.0957"),
        source="s",
    )
    page = admin.get(reverse("haldus:ai_usage")).content.decode()
    assert f'">{chip}</span> USD: uusim salvestatud kurss' in page
    assert "1.0957 USD = 1 €" in page
    assert "manage.py set_ai_price --currency USD --fx-per-eur" in page
    if age:
        assert "«ligikaudu», mitte alampiir" in page
    else:
        assert "loetakse see vanaks" in page
