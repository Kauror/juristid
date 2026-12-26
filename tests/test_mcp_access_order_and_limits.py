"""Tokens: one order of locks, one end for a connection, and a rate window that starts again."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from app.mcp_access import services, views
from app.mcp_access.models import McpToken, TokenKind
from tests import factories
from tests import mcp_access_support as support
from tests.gate import apply_shared_gate

pytestmark = pytest.mark.django_db

TOKEN = "/oauth/token"  # noqa: S105 - an address
GRANT_TABLE = '"mcp_access_mcpaccessgrant"'


@pytest.fixture(autouse=True)
def enabled(settings):
    apply_shared_gate(settings)
    support.enable(settings)


@pytest.fixture
def moment(monkeypatch):
    return support.freeze_totp(monkeypatch)


@pytest.fixture
def person(moment):
    user = factories.UserFactory()
    _, secret = support.enrolled(user, moment)
    return user, secret


def _refresh(issued):
    return services.refresh(
        client_id=support.PUBLIC_CLIENT,
        refresh_token=issued.refresh_token,
        resource="",
        scope="",
        ip_address=None,
    )


def _locked_tables(work) -> list[str]:
    with CaptureQueriesContext(
        connection,
    ) as queries:
        work()
    held = [q["sql"] for q in queries.captured_queries if "FOR UPDATE" in q["sql"]]
    return [sql.split(" FROM ", 1)[1].split(" ", 1)[0] for sql in held]


def test_every_token_writer_holds_the_grant_first(person, moment):
    user, secret = person
    code = support.code_for(user, secret, moment)
    issued = []

    def exchange():
        issued.append(
            services.exchange_code(
                client_id=support.PUBLIC_CLIENT,
                code=code,
                redirect_uri=support.PUBLIC_REDIRECT,
                code_verifier=support.VERIFIER,
                resource=support.RESOURCE,
                ip_address=None,
            )
        )

    assert _locked_tables(exchange)[0] == GRANT_TABLE
    assert isinstance(issued[0], services.IssuedTokens)
    assert _locked_tables(lambda: issued.append(_refresh(issued[0])))[0] == GRANT_TABLE
    assert isinstance(issued[1], services.IssuedTokens)
    revoke = _locked_tables(
        lambda: services.revoke_token(
            client_id=support.PUBLIC_CLIENT, token=issued[1].refresh_token, ip_address=None
        )
    )
    assert revoke[0] == GRANT_TABLE
    assert not McpToken.objects.filter(revoked_at__isnull=True).exists()


def test_a_renewed_access_token_ends_with_its_connection(person, moment, settings):
    settings.MCP_REFRESH_FAMILY_MAX_SECONDS = 10 * 24 * 3600
    settings.MCP_ACCESS_TOKEN_SECONDS = 3600
    user, secret = person
    issued = support.tokens_for(user, secret, moment)
    started = timezone.now() - timedelta(days=10) + timedelta(minutes=5)
    McpToken.objects.filter(family_id=issued.family_id).update(family_started_at=started)

    renewed = _refresh(issued)

    assert isinstance(renewed, services.IssuedTokens)
    access = McpToken.objects.get(
        family_id=issued.family_id,
        kind=TokenKind.ACCESS,
        revoked_at__isnull=True,
        issued_at__gt=started,
        expires_at=started + timedelta(days=10),
    )
    assert access.expires_at == started + timedelta(days=10)
    assert 0 < renewed.expires_in <= 300


def test_an_address_over_its_limit_is_let_in_again_in_the_next_window(client, monkeypatch):
    now = [1_800_000_000.0]
    monkeypatch.setattr(views.time, "time", lambda: now[0])

    def ask() -> int:
        return client.post(
            TOKEN,
            "grant_type=x",
            content_type="application/x-www-form-urlencoded",
            REMOTE_ADDR="192.0.2.7",
        ).status_code

    assert [ask() for _ in range(views.RATE_LIMIT + 1)][-1] == 429
    now[0] += views.RATE_WINDOW
    assert ask() == 401
