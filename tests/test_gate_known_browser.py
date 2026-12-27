"""One person's wrong shared passwords do not make a colleague on the same network wait."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from app.accounts import known_browser
from app.accounts.models import SharedGateThrottle
from tests.gate import PASSWORD, apply_shared_gate

pytestmark = pytest.mark.django_db

OFFICE = "192.0.2.10"
ELSEWHERE = "192.0.2.77"


@pytest.fixture(autouse=True)
def gate(settings):
    return apply_shared_gate(settings)


def _try(client: Client, password: str = "vale", network: str = OFFICE) -> bool:  # noqa: S107
    answer = client.post(
        reverse("accounts:shared_gate"), {"password": password}, REMOTE_ADDR=network, secure=True
    )
    return answer.status_code == 302


def _again(client: Client) -> Client:
    """The same browser later: signed out, its mark kept."""
    later = Client()
    name = known_browser.cookie_name()
    later.cookies[name] = client.cookies[name].value
    return later


def _known(network: str = OFFICE) -> Client:
    client = Client()
    assert _try(client, PASSWORD, network)
    return _again(client)


def _lock(client: Client, network: str = OFFICE) -> None:
    for _ in range(5):
        assert not _try(client, network=network)


def test_a_known_browser_gets_in_while_its_network_is_locked():
    colleague = _known()
    _lock(Client())

    assert not _try(Client(), PASSWORD), "a new browser waits, as before"
    assert _try(colleague, PASSWORD)
    assert not _try(Client(), PASSWORD), "and its sign-in lifts nobody else's lock"


def test_a_known_browsers_mistakes_are_its_own():
    one, other = _known(), _known()
    _lock(one)

    assert not _try(one, PASSWORD)
    assert _try(other, PASSWORD)
    assert _try(Client(), PASSWORD)


def test_a_copied_mark_shares_one_counter_wherever_it_is_used():
    browser = _known()
    copy = _again(browser)
    for network in (OFFICE, ELSEWHERE, "192.0.2.78", "192.0.2.79", "192.0.2.80"):
        assert not _try(copy, network=network)

    assert not _try(copy, PASSWORD, "192.0.2.81")
    assert not _try(browser, PASSWORD), "the browser itself waits with its copy"


def test_known_browsers_on_one_network_have_an_upper_limit():
    browsers = [_known() for _ in range(6)]
    for browser in browsers[:4]:
        _lock(browser)

    assert not _try(browsers[4], PASSWORD)
    # The limit is that network's: elsewhere, and for a new browser, nothing has changed.
    assert _try(browsers[5], PASSWORD, ELSEWHERE)
    assert _try(Client(), PASSWORD)


def test_a_right_password_clears_the_browsers_own_count():
    browser = _known()
    for _ in range(4):
        assert not _try(browser)
    assert _try(browser, PASSWORD)

    assert not SharedGateThrottle.objects.exists()


def test_a_mark_does_not_open_the_gate():
    answer = _known().get(reverse("core:home"), secure=True)
    assert answer.status_code == 302 and answer["Location"].startswith(
        reverse("accounts:shared_gate")
    )


@pytest.mark.parametrize("change", ["password", "age", "forged", "nonsense"])
def test_a_mark_that_does_not_hold_counts_with_the_network(settings, monkeypatch, change):
    browser = _known()
    name = known_browser.cookie_name()
    password = PASSWORD
    if change == "password":
        password = settings.SHARED_GATE_PASSWORD = "uus-parool-mida-keegi-ei-tea"  # noqa: S105
    elif change == "age":
        monkeypatch.setattr(known_browser, "MAX_AGE_SECONDS", -1)
    elif change == "forged":
        browser.cookies[name] = browser.cookies[name].value[:-1] + "_"
    else:
        browser.cookies[name] = "midagi muud"
    _lock(Client())

    assert not _try(browser, password)


def test_the_cookie_is_the_servers_only_and_names_nobody(settings):
    settings.SESSION_COOKIE_SECURE = True
    client = Client()
    assert _try(client, PASSWORD)

    cookie = client.cookies["__Host-juristid-browser"]
    assert cookie["secure"] and cookie["httponly"] and cookie["samesite"] == "Lax"
    assert cookie["path"] == "/" and not cookie["domain"]
    assert int(cookie["max-age"]) == 90 * 24 * 60 * 60
    assert PASSWORD not in cookie.value and OFFICE not in cookie.value


def test_the_nightly_clean_up_takes_old_browser_counters_too():
    from app.accounts import cleanup

    assert not _try(_known())
    assert SharedGateThrottle.objects.count() == 2
    old = timezone.now() - timedelta(days=91)
    SharedGateThrottle.objects.update(last_failure_at=old)
    cleanup.purge_expired()
    assert not SharedGateThrottle.objects.exists()
