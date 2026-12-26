"""Two writers of one connection at the same moment: both finish, neither is turned away."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from django.db import connection, connections, transaction

from app.mcp_access import services
from app.mcp_access.models import McpAccessGrant
from tests import factories
from tests import mcp_access_support as support
from tests.gate import apply_shared_gate

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)

DEADLINE = 20


def _somebody_waits_for_a_lock() -> bool:
    with connection.cursor() as cursor:
        # The view is a snapshot kept for the whole transaction otherwise.
        cursor.execute("SELECT pg_stat_clear_snapshot()")
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        return bool(cursor.fetchone()[0])


def test_a_renewal_and_a_change_of_the_account_both_finish(settings, monkeypatch):
    apply_shared_gate(settings)
    support.enable(settings)
    moment = support.freeze_totp(monkeypatch)
    user = factories.UserFactory()
    _, secret = support.enrolled(user, moment)
    issued = support.tokens_for(user, secret, moment)
    services.grant_write(user=user, provenance="test")
    outcome: list[Any] = []

    def withdraw() -> None:
        try:
            services.revoke_write(user=user, reason="proov", provenance="test")
            outcome.append("ok")
        except Exception as exc:
            outcome.append(exc)
        finally:
            connections.close_all()

    other = threading.Thread(target=withdraw)
    with transaction.atomic():
        renewed = services.refresh(
            client_id=support.PUBLIC_CLIENT,
            refresh_token=issued.refresh_token,
            resource="",
            scope="",
            ip_address=None,
        )
        # The renewal holds the grant; the other has the account and waits for the grant.
        other.start()
        until = time.monotonic() + DEADLINE
        while not _somebody_waits_for_a_lock():
            assert time.monotonic() < until and other.is_alive(), outcome
            time.sleep(0.02)
    other.join(DEADLINE)

    assert isinstance(renewed, services.IssuedTokens)
    assert outcome == ["ok"]
    assert not McpAccessGrant.objects.get(user=user).write_is_enabled
