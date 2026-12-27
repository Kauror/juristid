"""What stops a question before it costs anything (docs/adr/0260 §4).

Checked in this order, each answered in the person's words: the model key is missing,
the month's spend has reached the cap, the person has asked their daily number, the
person already has a question running, `RUNNING_AT_ONCE` questions are already running. A refused
question is stored (status REFUSED, the reason) and nothing is sent to the model.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django.utils import timezone

from app.stats_chat import access
from app.stats_chat.enums import QuestionStatus

SERVICE = "stats_chat"
#: Questions running at once, all people together. Each has a thread and a database connection
#: of its own in the web container and holds no gunicorn thread (`background`). Checked under
#: the settings row's lock (`services.begin`), so it holds at any instant.
RUNNING_AT_ONCE = 5
#: A question still RUNNING after this long has lost its process: twice the time an answer may
#: take (`loop.DEADLINE_SECONDS`). `services.settle_broken` then closes it.
RUNNING_STALE = dt.timedelta(minutes=5)

NO_KEY = "Mudeli võti on seadistamata, küsimusi ei saa praegu esitada."
CAP_REACHED = (
    "Selle kuu kulupiir ({cap} €) on täis. Küsida saab jälle järgmise kuu esimesest päevast."
)
NO_PRICE = "Mudeli hind on teadmata, seega ei saa kulupiiri kontrollida. Küsimusi praegu ei võeta."
DAILY_REACHED = "Tänased {limit} küsimust on küsitud. Homme saab jälle küsida."
ALREADY_RUNNING = "Sinu eelmine küsimus on veel vastamisel. Oota, kuni see valmis saab."
BUSY = "Praegu vastatakse teistele küsimustele. Proovi minuti pärast uuesti."


@dataclass(frozen=True)
class Spend:
    known_eur: Decimal
    unpriced: tuple[str, ...]


def month_spend(today: dt.date | None = None) -> Spend:
    """This month's spend of this module alone, from the AI usage ledger."""
    from app.ai_usage import report

    start, end = report.period("month", today)
    summary = report.summarise(start, end, service=SERVICE)
    return Spend(summary.totals.cost_eur, tuple(summary.unpriced_models))


def may_cache(model: str) -> bool:
    """Whether the provider may be asked to keep repeated text (docs/adr/0260, 27.12.2026).

    Only while today's price for the model has both cache prices: without them the month's
    spend would be unknown and the cap could not be checked. So adding the price to the
    register is what switches this on.
    """
    from app.ai_usage import report

    price = report.PriceBook.load().price(model, timezone.localdate())
    return (
        price is not None
        and price.cache_read_per_mtok is not None
        and price.cache_creation_per_mtok is not None
    )


def _today_start() -> dt.datetime:
    now = timezone.localtime()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def asked_today(user: Any) -> int:
    from app.stats_chat.models import Question

    return (
        Question.objects.filter(user=user, created_at__gte=_today_start())
        .exclude(status=QuestionStatus.REFUSED)
        .count()
    )


def _running() -> Any:
    from app.stats_chat.models import Question

    return Question.objects.filter(
        status=QuestionStatus.RUNNING, created_at__gte=timezone.now() - RUNNING_STALE
    )


def money_refusal(chat_settings: Any) -> str:
    """The key, the price and the monthly cap: what holds for every request of the module,
    the test set's included; "" when a request may be sent."""
    if not access.model_key():
        return NO_KEY
    spend = month_spend()
    if spend.unpriced:
        return NO_PRICE
    if spend.known_eur >= chat_settings.monthly_cap_eur:
        return CAP_REACHED.format(cap=chat_settings.monthly_cap_eur)
    return ""


def refusal(user: Any, chat_settings: Any) -> str:
    """Why this question may not be asked now; "" when it may."""
    money = money_refusal(chat_settings)
    if money:
        return money
    if asked_today(user) >= chat_settings.daily_limit:
        return DAILY_REACHED.format(limit=chat_settings.daily_limit)
    running = _running()
    if running.filter(user=user).exists():
        return ALREADY_RUNNING
    if running.count() >= RUNNING_AT_ONCE:
        return BUSY
    return ""
