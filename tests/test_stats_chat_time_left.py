"""Every attempt of one «Küsi» request ends within the question's own time."""

from __future__ import annotations

import functools
import time

import anthropic
import httpx2
import pytest

from app.ai_usage.recorder import Recorder
from app.stats_chat import loop


@pytest.fixture
def attempts(monkeypatch):
    """The read time of each attempt sent; every one is answered «overloaded»."""
    sent: list[float] = []

    def answer(request):
        sent.append(request.extensions["timeout"]["read"])
        return httpx2.Response(529, json={})

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setattr(loop.access, "model_key", lambda: "test-key-not-real")
    monkeypatch.setattr(loop.outbound, "require_open", lambda *_: None)
    monkeypatch.setattr(
        anthropic,
        "DefaultHttpxClient",
        functools.partial(anthropic.DefaultHttpxClient, transport=httpx2.MockTransport(answer)),
    )
    return sent


def _create(left: float) -> None:
    client = loop._make_client(left, Recorder("x", "m"))
    client.beta.messages.create(
        model="m", max_tokens=1, messages=[{"role": "user", "content": "x"}]
    )


def test_a_second_attempt_gets_only_the_time_left(attempts, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(loop.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(time, "sleep", lambda _s: now.__setitem__(0, now[0] + 55))
    with pytest.raises(anthropic.APIError):
        _create(90)
    assert attempts == [loop.REQUEST_TIMEOUT, 35.0]


def test_no_second_attempt_once_the_time_is_up(attempts, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(loop.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(time, "sleep", lambda _s: now.__setitem__(0, now[0] + 90))
    with pytest.raises(anthropic.APIError):
        _create(90)
    assert attempts == [loop.REQUEST_TIMEOUT]
