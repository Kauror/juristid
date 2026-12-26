"""The nightly clean-up: what is 90 days out of use goes, what is in use or on record stays."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.db import transaction
from django.utils import timezone

from app.accounts import throttle
from app.accounts import tokens as sign_in_links
from app.accounts.enums import ThrottleScope
from app.accounts.models import (
    AccountCredentialToken,
    AuthenticationThrottle,
    SharedGateThrottle,
    TrustedSignInSource,
)
from app.core.management.commands import nightly_maintenance
from app.mcp_access import cleanup, services
from app.mcp_access.models import (
    GrantStatus,
    McpAccessEvent,
    McpAccessGrant,
    McpAuthenticator,
    McpAuthorizationCode,
    McpAuthorizeThrottle,
    McpEnrolmentLink,
    McpToken,
)
from app.mcp_access.verification import verify_access_token
from app.mcp_writes.models import McpWriteCounter
from tests import factories
from tests import mcp_access_support as support
from tests.gate import apply_shared_gate

pytestmark = pytest.mark.django_db

DAY = timedelta(days=1)
RETENTION = timedelta(days=90)


@pytest.fixture(autouse=True)
def enabled(settings):
    apply_shared_gate(settings)
    support.enable(settings)


@pytest.fixture
def connected(monkeypatch):
    moment = support.freeze_totp(monkeypatch)
    user = factories.UserFactory()
    _, secret = support.enrolled(user, moment)
    return user, support.tokens_for(user, secret, moment)


def _refresh(issued: Any) -> Any:
    return services.refresh(
        client_id=support.PUBLIC_CLIENT,
        refresh_token=issued.refresh_token,
        resource="",
        scope="",
        ip_address=None,
    )


def _rows(model: Any) -> int:
    return model.objects.count()


def _purge(**kwargs: Any) -> dict[str, Any]:
    counts = nightly_maintenance.run(**kwargs)
    assert counts["failed"] == []
    return counts


# -- a connection ----------------------------------------------------------------------------


def test_a_connection_in_use_keeps_its_old_tokens_and_its_code(connected):
    user, first = connected
    second = _refresh(first)
    long_ago = timezone.now() - RETENTION - DAY
    # The first pair and the code are long over; the second pair is live.
    old = McpToken.objects.filter(replaced_by__isnull=False) | McpToken.objects.filter(
        revoked_at__isnull=False
    )
    old.update(expires_at=long_ago, revoked_at=long_ago)
    McpAuthorizationCode.objects.update(expires_at=long_ago, used_at=long_ago)
    before = set(McpToken.objects.values_list("pk", flat=True))
    assert len(before) == 4

    _purge()

    assert set(McpToken.objects.values_list("pk", flat=True)) == before
    assert _rows(McpAuthorizationCode) == 1
    # Nobody is signed out: the access token works and the connection renews.
    assert verify_access_token(second.access_token).user_id == user.pk
    assert isinstance(_refresh(second), services.IssuedTokens)
    # And a spent token presented again still ends the connection.
    _refresh(first)
    assert not McpToken.objects.filter(revoked_at__isnull=True).exists()


def test_an_ended_connection_goes_whole_after_ninety_days(connected):
    user, first = connected
    _refresh(first)
    ended = timezone.now()
    McpToken.objects.update(expires_at=ended + 5 * DAY, revoked_at=ended)
    McpAuthorizationCode.objects.update(expires_at=ended, used_at=ended)
    McpEnrolmentLink.objects.update(expires_at=ended + 5 * DAY, used_at=ended)
    events = _rows(McpAccessEvent)
    [listed] = services.grant_rows()

    cleanup.purge_expired(now=ended + RETENTION)
    assert _rows(McpToken) == 4 and _rows(McpAuthorizationCode) == 1

    at = ended + RETENTION + timedelta(seconds=1)
    assert cleanup.purge_expired(now=at, dry_run=True) == 6 and _rows(McpToken) == 4
    assert cleanup.purge_expired(now=at) == 6
    assert _rows(McpToken) == _rows(McpAuthorizationCode) == _rows(McpEnrolmentLink) == 0
    assert cleanup.purge_expired(now=at) == 0

    # Who was given access, and when, stays.
    grant = McpAccessGrant.objects.get(user=user)
    assert grant.status == GrantStatus.ACTIVE and _rows(McpAuthenticator) == 1
    assert _rows(McpAccessEvent) == events > 0
    [after] = services.grant_rows()
    assert after.last_used is not None and listed.last_used is not None
    assert abs(after.last_used - listed.last_used) < timedelta(seconds=5)


def test_a_connection_that_only_expired_goes_too(connected):
    long_ago = timezone.now() - RETENTION - DAY
    McpToken.objects.update(expires_at=long_ago)
    _purge()
    assert _rows(McpToken) == 0


def test_a_live_enrolment_link_stays_and_a_dead_one_goes():
    waiting, late = factories.UserFactory(), factories.UserFactory()
    services.grant_access(user=waiting, provenance="test")
    services.grant_access(user=late, provenance="test")
    McpEnrolmentLink.objects.filter(grant__user=late).update(
        expires_at=timezone.now() - RETENTION - DAY
    )

    _purge()

    assert [link.grant.user for link in McpEnrolmentLink.objects.all()] == [waiting]
    # The person can still be sent a new one.
    services.issue_enrolment_link(user=late, provenance="test")


# -- counters --------------------------------------------------------------------------------


def _failures(model: Any, key: dict[str, Any], **at: Any) -> Any:
    return model.objects.create(**key, failures=2, **at)


@pytest.mark.parametrize(
    ("model", "field", "extra"),
    [
        (SharedGateThrottle, "client_key", {}),
        (AuthenticationThrottle, "key_digest", {"scope": "SIGN_IN_PAIR"}),
    ],
)
def test_a_lockout_in_force_and_a_recent_failure_stay(model, field, extra):
    now = timezone.now()
    old = now - RETENTION - DAY
    _failures(model, {field: "old", **extra}, last_failure_at=old)
    _failures(model, {field: "old-lock", **extra}, last_failure_at=old, locked_until=old)
    _failures(model, {field: "locked", **extra}, last_failure_at=old, locked_until=now + DAY)
    _failures(model, {field: "recent", **extra}, last_failure_at=now - RETENTION + DAY)
    _failures(model, {field: "undated", **extra})
    _failures(model, {field: "undated-old", **extra})
    model.objects.filter(**{field: "undated-old"}).update(updated_at=old)

    assert _purge(dry_run=True)["sign_ins_deleted"] == 3
    assert _purge()["sign_ins_deleted"] == 3

    assert set(model.objects.values_list(field, flat=True)) == {"locked", "recent", "undated"}


def test_the_connection_counters_go_by_their_own_window():
    now = timezone.now()
    old = now - RETENTION - DAY
    for name, at in (("old", old), ("recent", now - RETENTION + DAY)):
        McpAuthorizeThrottle.objects.create(key=name, failures=3, window_started_at=at)
        McpWriteCounter.objects.create(
            principal=name, bucket="prepare", period="1d", period_start=at, first_at=at, last_at=at
        )

    assert _purge()["connections_deleted"] == 2

    assert McpAuthorizeThrottle.objects.get().key == "recent"
    assert McpWriteCounter.objects.get().principal == "recent"


def test_a_counter_deleted_while_an_attempt_begins_is_made_again(monkeypatch):
    now = timezone.now()
    manager = type(McpAuthorizeThrottle.objects)
    real = manager.get_or_create
    calls = []

    def then_deleted(self, *args, **kwargs):
        answer = real(self, *args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            self.all().delete()
        return answer

    monkeypatch.setattr(manager, "get_or_create", then_deleted)
    assert services._held_throttle("k", now=now).key == "k" and len(calls) == 2


def test_a_sign_in_counter_deleted_while_an_attempt_begins_is_made_again(monkeypatch):
    manager = type(AuthenticationThrottle.objects)
    real = manager.get_or_create
    calls = []

    def then_deleted(self, *args, **kwargs):
        answer = real(self, *args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            self.all().delete()
        return answer

    monkeypatch.setattr(manager, "get_or_create", then_deleted)
    counter = throttle.Counter(scope=ThrottleScope.SIGN_IN_PAIR, key="k")
    with transaction.atomic(), throttle.holding([counter]) as held:
        assert held.wait() == 0
        assert AuthenticationThrottle.objects.get().key_digest == "k" and len(calls) == 2


# -- one-time sign-in links ------------------------------------------------------------------


def test_a_usable_sign_in_link_stays_and_dead_ones_go():
    from app.accounts.enums import CredentialTokenPurpose

    purpose = CredentialTokenPurpose.values[0]
    people = [factories.UserFactory() for _ in range(3)]
    for person in people:
        sign_in_links.issue(user=person, purpose=purpose)
    old = timezone.now() - RETENTION - DAY
    links = AccountCredentialToken.objects
    links.filter(user=people[1]).update(used_at=old)
    links.filter(user=people[2]).update(created_at=old - DAY, expires_at=old)
    TrustedSignInSource.objects.create(key_digest="known", last_success_at=old)

    assert _purge()["sign_ins_deleted"] == 2

    assert links.get().user == people[0]
    assert sign_in_links.has_outstanding(user=people[0], purpose=purpose)
    # A known network is no counter and no link: it stays.
    assert _rows(TrustedSignInSource) == 1
