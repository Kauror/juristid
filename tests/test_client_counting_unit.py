"""The authorization pages count one client as the front door does.

`app.accounts.throttle.counting_unit` is the one rule for what a client is
counted as; the consent page's address counter and the machine endpoints'
request limit use it too.
"""

from __future__ import annotations

import pytest
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.http import HttpRequest
from django.test import RequestFactory

from app.accounts import shared_gate
from app.core.client_ip import client_ip
from app.mcp_access import views

ONE_NETWORK = ("2001:db8:1:2::a", "2001:db8:1:2:ffff::b")
ANOTHER_NETWORK = "2001:db8:1:3::a"


def _request(address: str) -> HttpRequest:
    request = RequestFactory().post("/", HTTP_CF_CONNECTING_IP=address)
    request.session = SessionStore()
    return request


def _address_key(address: str) -> str:
    request = _request(address)
    return views.throttle_keys(request, client_ip(request))[1].key


def test_the_consent_page_counts_one_network_once():
    assert _address_key(ONE_NETWORK[0]) == _address_key(ONE_NETWORK[1])
    assert _address_key(ANOTHER_NETWORK) != _address_key(ONE_NETWORK[0])


def test_an_ipv4_address_is_still_counted_by_itself():
    expected = shared_gate.key_for_address("mcp-authorize|address|192.0.2.7")
    assert _address_key("192.0.2.7") == expected
    assert _address_key("192.0.2.8") != expected


def test_a_client_without_an_address_still_has_a_counter():
    keys = views.throttle_keys(_request("192.0.2.7"), None)
    assert keys[1].key == shared_gate.key_for_address("mcp-authorize|address|unknown")


def test_the_machine_endpoints_count_one_network_once(monkeypatch: pytest.MonkeyPatch):
    cache.clear()
    monkeypatch.setattr(views.time, "time", lambda: 1_000_000.0)
    monkeypatch.setattr(views, "RATE_LIMIT", 1)

    assert not views._rate_limited(_request(ONE_NETWORK[0]), "token")
    assert views._rate_limited(_request(ONE_NETWORK[1]), "token")
    assert not views._rate_limited(_request(ANOTHER_NETWORK), "token")
