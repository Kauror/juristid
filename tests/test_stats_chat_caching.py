"""«Küsi»: repeated text is cached only while its price is known (docs/adr/0260, 27.12.2026)."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

import pytest
from django.utils import timezone

from app.ai_usage import prices
from app.stats_chat import limits, loop, services
from tests import factories
from tests.test_stats_chat import COUNT_BY_YEAR, _final, _script, _tool_use
from tests.test_stats_chat_reading import asker  # noqa: F401

pytestmark = pytest.mark.django_db


def _price(**changed: Any) -> None:
    prices.add_price(
        **{
            "provider": "anthropic",
            "model": loop.DEFAULT_MODEL,
            "tier": "standard",
            "currency": "EUR",
            "input_per_mtok": "4",
            "output_per_mtok": "20",
            "cache_read_per_mtok": "0.20",
            "cache_creation_per_mtok": "5",
            "effective_from": timezone.localdate() - dt.timedelta(days=1),
            "source_url": "https://example.test/prices",
            "verified_on": timezone.localdate(),
            **changed,
        }
    )


def _requests(user: Any, *replies: Any) -> list[dict[str, Any]]:
    client = _script(*replies)
    services.ask(user, "Mitu Teemat?", client_factory=lambda left, rec: client)
    return client.requests


@pytest.mark.parametrize(
    "missing", [None, {"cache_creation_per_mtok": None}, {"cache_read_per_mtok": None}]
)
def test_without_both_prices_nothing_is_cached(asker, missing):  # noqa: F811
    if missing:
        _price(**missing)
    assert not limits.may_cache(loop.DEFAULT_MODEL)
    for request in _requests(asker, _tool_use("t1", "query_data", COUNT_BY_YEAR), _final()):
        assert "cache_control" not in str(request)


def test_with_its_price_the_rules_and_the_texts_so_far_are_cached(asker):  # noqa: F811
    _price()
    sent = _requests(asker, _tool_use("t1", "query_data", COUNT_BY_YEAR), _final())
    assert len(sent) == 2
    for request in sent:
        assert request["cache_control"] == {"type": "ephemeral"}  # five minutes, never an hour
        rules, who = request["system"]
        assert rules["cache_control"] == {"type": "ephemeral"}
        assert "cache_control" not in who
    assert sent[0]["system"] == sent[1]["system"] and sent[0]["tools"] == sent[1]["tools"]


def test_the_last_allowed_request_stores_no_texts(asker, monkeypatch):  # noqa: F811
    _price()
    monkeypatch.setattr(loop, "MAX_ROUNDS", 2)
    first, last = _requests(asker, _tool_use("t1", "query_data", COUNT_BY_YEAR), _final())
    assert "cache_control" in first
    assert last["tool_choice"] == {"type": "none"} and "cache_control" not in last
    assert last["system"] == first["system"]


def test_a_cached_question_has_a_known_cost(asker):  # noqa: F811
    from app.ai_usage import report

    factories.MatterFactory()
    _price()
    cost = report.cost_of(
        report.PriceBook.load(),
        model=loop.DEFAULT_MODEL,
        day=timezone.localdate(),
        status="MEASURED",
        input_tokens=0,
        output_tokens=0,
        cache_read=1_000_000,
        cache_creation=1_000_000,
    )
    assert cost.eur == Decimal("5.20")
