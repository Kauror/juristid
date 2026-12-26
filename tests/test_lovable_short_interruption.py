"""A connection that drops for a moment is tried again, a bounded number of times.

Everything is invented; nothing leaves the process.
"""

from __future__ import annotations

import http.client
import urllib.error
from typing import Any

import pytest

from app.legacy_import import lovable_source
from app.legacy_import.lovable_source import INDEX_COLUMNS, SourceError
from tests.lovable_postgrest_fake import PostgrestFake
from tests.test_lovable_postgrest_transport import _topics, _transport


@pytest.mark.parametrize(
    "dropped",
    [
        urllib.error.URLError("lookup failed"),
        ConnectionResetError("reset"),
        TimeoutError("slow"),
        http.client.IncompleteRead(b"[", 10),
    ],
)
def test_a_short_interruption_is_read_again(dropped):
    fake = PostgrestFake({"topic": _topics(3)})
    failures = [dropped, dropped]
    pauses: list[float] = []

    def opener(request: Any, timeout: float) -> Any:
        if request.get_method() == "GET" and failures:
            raise failures.pop()
        return fake(request, timeout)

    transport = lovable_source.HttpTransport(
        _transport(fake).config, opener=opener, pause=pauses.append
    )
    assert len(transport.select("topic", INDEX_COLUMNS, filters={}, order="id")) == 3
    assert pauses == [lovable_source.RETRY_PAUSE_SECONDS, 2 * lovable_source.RETRY_PAUSE_SECONDS]


def test_the_sign_in_is_tried_again_too_and_a_lasting_interruption_refuses():
    asked = []
    pauses: list[float] = []

    def opener(request: Any, _timeout: float) -> Any:
        asked.append(request.get_method())
        raise urllib.error.URLError("down")

    transport = lovable_source.HttpTransport(
        _transport(PostgrestFake({})).config, opener=opener, pause=pauses.append
    )
    with pytest.raises(SourceError) as refused:
        transport.select("topic", INDEX_COLUMNS, filters={}, order="id")
    assert refused.value.code == "UNREACHABLE"
    assert asked == ["POST"] * lovable_source.READ_ATTEMPTS and len(pauses) == 2
