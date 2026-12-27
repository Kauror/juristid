"""The MCP read budget (J-16 / INTB-08, docs/adr/0185 §7).

A token could page through everything its person may read, at the worker
pool's concurrency, for ever: nothing counted read calls. Now each token
family may make 600 read-tool calls in any rolling 10 minutes and 5,000 in
any rolling 24 hours, counted in the `mcp` process; over that a call answers
«rate limited» with the seconds to wait, and reads nothing.

The counting is tested on `ReadBudget` with a clock the test moves; the
wiring through the real ASGI application with the stand-in readers and token
verification of `tests/mcp_server_fakes.py` (no database).
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from typing import Any

import anyio
import pytest

from app.mcp_access.verification import NO_FAMILY, VerifiedAccess
from app.mcp_server import read_budget
from app.mcp_server import server as mcp_server
from app.mcp_server.read_budget import ONE_DAY, TEN_MINUTES, ReadBudget, budget_key
from tests import mcp_server_fakes as fx


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def _budget(per_10m: int = 600, per_day: int = 5000) -> tuple[ReadBudget, Clock]:
    clock = Clock()
    return ReadBudget(per_10m=per_10m, per_day=per_day, clock=clock), clock


# -- the counting -----------------------------------------------------------------------


def test_the_decided_limits_are_the_defaults(settings):
    assert settings.MCP_READ_CALLS_PER_10M == 600
    assert settings.MCP_READ_CALLS_PER_DAY == 5000
    budget = ReadBudget.from_settings()
    assert (budget.per_10m, budget.per_day) == (600, 5000)


def test_the_601st_call_in_ten_minutes_is_refused_with_the_exact_wait():
    budget, clock = _budget()
    for _ in range(600):
        assert budget.admit("family:a") is None
        clock.now += 0.5  # 600 calls over 300 seconds
    refusal = budget.admit("family:a")
    assert refusal is not None
    assert (refusal.window, refusal.limit) == ("10m", 600)
    # The first call was 300 seconds ago: it ages out in another 300.
    assert refusal.retry_after_seconds == 300
    assert budget.used("family:a") == (600, 600), "a refused call is not counted"


def test_the_window_rolls_waiting_the_named_seconds_is_enough():
    budget, clock = _budget(per_10m=3, per_day=100)
    for _ in range(3):
        assert budget.admit("family:a") is None
        clock.now += 10
    refusal = budget.admit("family:a")
    assert refusal is not None and refusal.retry_after_seconds == TEN_MINUTES - 30
    clock.now += refusal.retry_after_seconds - 1
    assert budget.admit("family:a") is not None, "one second early is still refused"
    clock.now += 1
    assert budget.admit("family:a") is None, "the oldest call aged out: one more fits"
    assert budget.admit("family:a") is not None, "and only one"


def test_a_rolling_window_never_admits_twice_the_limit_across_a_boundary():
    """A fixed window would admit 600 just before its end and 600 just after."""
    budget, clock = _budget()
    clock.now += TEN_MINUTES - 1
    admitted = 0
    for _ in range(1200):
        if budget.admit("family:a") is None:
            admitted += 1
        clock.now += 0.001
    assert admitted == 600


def test_the_day_budget_holds_across_many_ten_minute_windows():
    budget, clock = _budget()
    admitted = 0
    # 600 calls at the start of every 10 minutes: the 10-minute budget alone would allow all.
    for _window in range(10):
        for _ in range(600):
            if budget.admit("family:a") is None:
                admitted += 1
        clock.now += TEN_MINUTES
    assert admitted == 5000
    refusal = budget.admit("family:a")
    assert refusal is not None
    assert (refusal.window, refusal.limit) == ("1d", 5000)
    # The first call was 6,000 s ago; it ages out of the day 80,400 s from now.
    assert refusal.retry_after_seconds == int(ONE_DAY - 10 * TEN_MINUTES)
    clock.now += refusal.retry_after_seconds
    assert budget.admit("family:a") is None


def test_families_are_counted_apart():
    budget, _clock = _budget(per_10m=2, per_day=10)
    assert budget.admit("family:a") is None
    assert budget.admit("family:a") is None
    assert budget.admit("family:a") is not None
    assert budget.admit("family:b") is None, "another connection has its own budget"
    assert budget.admit("user:c") is None


def _access(*, user: uuid.UUID, family: uuid.UUID) -> VerifiedAccess:
    import datetime as dt

    return VerifiedAccess(
        token_id=uuid.uuid4(),
        user_id=user,
        grant_id=uuid.uuid4(),
        client_id="https://chatgpt.com/oauth/client.json",
        scopes=frozenset({"juristid.read"}),
        resource=fx.RESOURCE,
        expires_at=dt.datetime.now(dt.UTC),
        family_id=family,
    )


def test_a_refreshed_token_keeps_its_familys_budget_and_names_no_token():
    person, family = uuid.uuid4(), uuid.uuid4()
    first = _access(user=person, family=family)
    refreshed = _access(user=person, family=family)
    assert first.token_id != refreshed.token_id
    assert budget_key(first) == budget_key(refreshed) == f"family:{family}"
    assert str(first.token_id) not in budget_key(first)
    # A new authorization of the same person is a new family, a separate budget.
    assert budget_key(_access(user=person, family=uuid.uuid4())) != budget_key(first)
    # An access built by hand without a family is counted per person.
    assert budget_key(_access(user=person, family=NO_FAMILY)) == f"user:{person}"


def test_concurrent_calls_never_take_the_last_place_twice():
    budget = ReadBudget(per_10m=600, per_day=5000)
    admitted: list[int] = []
    start = threading.Barrier(3)

    def hammer() -> None:
        start.wait()
        mine = sum(1 for _ in range(400) if budget.admit("family:a") is None)
        admitted.append(mine)

    threads = [threading.Thread(target=hammer) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sum(admitted) == 600
    assert budget.used("family:a") == (600, 600)


def test_a_family_whose_day_is_over_is_forgotten():
    budget, clock = _budget()
    budget.admit("family:a")
    clock.now += ONE_DAY + read_budget.SWEEP_SECONDS
    budget.admit("family:b")
    assert "family:a" not in budget._calls


def test_the_limits_must_be_positive():
    with pytest.raises(ValueError, match="at least 1"):
        ReadBudget(per_10m=0, per_day=5000)


# -- through the server -----------------------------------------------------------------


@pytest.fixture
def fakes(settings, monkeypatch):
    fx.configure(settings)
    return fx.install(monkeypatch)


def _calls(settings: Any, plan: list[tuple[str, str, dict[str, Any]]]) -> list[dict[str, Any]]:
    async def scenario() -> list[dict[str, Any]]:
        results = []
        async with fx.client(mcp_server.build_app()) as http:
            for n, (token, name, arguments) in enumerate(plan):
                results.append(await fx.call(http, name, arguments, token=token, request_id=n))
        return results

    out: list[dict[str, Any]] = anyio.run(scenario)
    return out


SEARCH = ("search", {"query": "pakendiseadus"})


def test_over_budget_a_call_is_refused_with_retry_information_and_reads_nothing(
    fakes, settings, caplog
):
    settings.MCP_READ_CALLS_PER_10M = 3
    with caplog.at_level(logging.INFO):
        results = _calls(settings, [(fx.GOOD_TOKEN, *SEARCH)] * 5)
    assert [r.get("isError") is True for r in results] == [False, False, False, True, True]
    refused = results[3]
    text = refused["content"][0]["text"]
    assert text.startswith("Rate limited:")
    assert "3 calls per 10 minutes" in text
    meta = refused["_meta"]["juristid/rate_limited"]
    assert meta["error"] == "rate_limited"
    assert (meta["window"], meta["limit"]) == ("10m", 3)
    assert isinstance(meta["retry_after_seconds"], int) and 1 <= meta["retry_after_seconds"] <= 600
    assert f"Retry after {meta['retry_after_seconds']} seconds" in text
    assert "structuredContent" not in refused
    assert fx.SECRET_SNIPPET not in json.dumps(refused)
    # The readers ran for the three admitted calls only.
    assert [name for name, *_ in fakes.calls] == ["search_results"] * 3
    outcomes = [
        json.loads(r.getMessage().split(" ", 1)[1])["outcome"]
        for r in caplog.records
        if r.name == "app.mcp_server.calls"
    ]
    assert outcomes == ["ok", "ok", "ok", "rate_limited"], "the first refusal in a row only"
    warnings = [r for r in caplog.records if "read budget exhausted" in r.getMessage()]
    assert len(warnings) == 1, "one warning per exhaustion, not one per refused call"
    assert fx.GOOD_TOKEN not in caplog.text


def test_a_refresh_shares_the_budget_and_another_person_has_their_own(fakes, settings):
    settings.MCP_READ_CALLS_PER_10M = 2
    results = _calls(
        settings,
        [
            (fx.GOOD_TOKEN, *SEARCH),
            (fx.REFRESHED_TOKEN, *SEARCH),
            (fx.REFRESHED_TOKEN, *SEARCH),
            (fx.OTHER_PERSON_TOKEN, *SEARCH),
            (fx.GOOD_TOKEN, *SEARCH),
        ],
    )
    assert [r.get("isError") is True for r in results] == [False, False, True, False, True]


def test_concurrent_calls_of_one_connection_are_counted_exactly(fakes, settings):
    settings.MCP_READ_CALLS_PER_10M = 5
    settings.MCP_MAX_CONCURRENT_CALLS = 3
    fakes.behaviour["search_results"] = fx.slow(0.05)
    results: list[dict[str, Any]] = []

    async def scenario() -> None:
        async with fx.client(mcp_server.build_app()) as http:

            async def one(n: int) -> None:
                results.append(await fx.call(http, *SEARCH, request_id=n))

            async with anyio.create_task_group() as group:
                for n in range(9):
                    group.start_soon(one, n)

    anyio.run(scenario)
    assert sum(1 for r in results if r.get("isError") is not True) == 5
    assert len(fakes.calls) == 5


#: A research session as ChatGPT runs one: searches, fetches, the matter, its
#: activity and documents, a list, the commencements — sixty calls in a row.
RESEARCH_SESSION = [
    ("search", {"query": "pakendiseadus"}),
    ("fetch", {"id": "doc:33333333-3333-4333-8333-333333333333"}),
    ("search_records", {"query": "arvamus"}),
    ("get_matter", {"matter": "2026_225"}),
    ("get_matter_activity", {"matter": "2026_225"}),
    ("get_matter_documents", {"matter": "2026_225"}),
    ("list_matters", {}),
    ("get_upcoming_commencements", {}),
    ("search_records", {"query": "eelnõu", "page": 2}),
    ("search", {"query": "jäätmeseadus"}),
] * 6


def test_an_ordinary_research_session_never_meets_the_budget(fakes, settings):
    results = _calls(settings, [(fx.GOOD_TOKEN, name, args) for name, args in RESEARCH_SESSION])
    assert len(results) == 60
    assert not [r for r in results if r.get("isError") is True]
    assert len(fakes.calls) == 60
