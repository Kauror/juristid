"""A fresh proof is a privilege proof: it rotates the session and the CSRF token (SEC-10).

The step-up itself (`/haldus/sisene/kood/`) and the personal sign-in already
rotate the session identifier, so an identifier planted before them is not the
one that carries them afterwards. The re-authentication before a change did
not: a correct password and code at `/haldus/kinnita/` refreshed the proof time
inside the same identifier (audit r99 SEC-10, evidence/SEC/admin-stepup.txt
step 12). Anybody who had learnt that identifier inherited the fresh proof with
it. Now every accepted proof saves the session under a new key, deletes the old
row, and issues a new CSRF token — the same pair `local_views._rotate` uses at
sign-in. A refused proof rotates nothing: it proved nothing.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.conf import settings as django_settings
from django.contrib.sessions.models import Session
from django.urls import reverse
from django.utils import timezone

from app.accounts import admin_session, local_auth
from tests.admin_session import apply_admin_gate, full_admin, verified
from tests.local_auth import PASSWORD, apply_local_password, code, person, sign_in

pytestmark = pytest.mark.django_db


def _csrf(client) -> str:
    morsel = client.cookies.get(django_settings.CSRF_COOKIE_NAME)
    return morsel.value if morsel is not None else ""


def _age_administrator_proof(client) -> None:
    session = client.session
    state = dict(session[admin_session.SESSION_STATE])
    state["strong_at"] = (timezone.now() - timedelta(seconds=601)).isoformat()
    session[admin_session.SESSION_STATE] = state
    session.save()


def test_the_administrator_reauthentication_rotates_the_session_and_the_csrf_token(
    client, settings
):
    apply_admin_gate(settings)
    admin, secret = full_admin()
    verified(client, admin, secret)
    _age_administrator_proof(client)
    client.get(reverse("haldus:reauthenticate"))  # the page sets the CSRF cookie
    before_key = client.session.session_key
    before_csrf = _csrf(client)
    assert before_key and before_csrf

    proved = client.post(
        reverse("haldus:reauthenticate"),
        {"password": PASSWORD, "code": code(secret, admin), "next": reverse("haldus:index")},
    )

    assert proved.status_code == 302 and proved["Location"] == reverse("haldus:index")
    after_key = client.session.session_key
    assert after_key != before_key
    assert not Session.objects.filter(session_key=before_key).exists()
    assert _csrf(client) not in ("", before_csrf)
    # The rotation kept what the session holds: the proof is fresh, the
    # administrator session is still open, and nothing asks for it again.
    state = client.session[admin_session.SESSION_STATE]
    strong_at = timezone.datetime.fromisoformat(state["strong_at"])
    assert timezone.now() - strong_at < timedelta(seconds=60)
    assert state["user"] == str(admin.pk)
    assert client.get(reverse("haldus:index")).status_code == 200


def test_a_refused_administrator_reauthentication_keeps_the_session_key(client, settings):
    apply_admin_gate(settings)
    admin, secret = full_admin()
    verified(client, admin, secret)
    _age_administrator_proof(client)
    before_key = client.session.session_key

    refused_proof = client.post(
        reverse("haldus:reauthenticate"), {"password": "not-the-password", "code": "000000"}
    )

    assert refused_proof.status_code == 400
    assert "Parool või kood ei sobinud." in refused_proof.content.decode()
    assert client.session.session_key == before_key


def test_the_personal_reauthentication_rotates_the_session_and_the_csrf_token(client, settings):
    apply_local_password(settings)
    user, secret = person(totp=True)
    sign_in(client, user, secret=secret)
    session = client.session
    session[local_auth.SESSION_STRONG_AT] = (
        timezone.now() - timedelta(seconds=settings.LOCAL_AUTH_REAUTH_SECONDS + 60)
    ).isoformat()
    session.save()
    client.get(reverse("accounts:reauthenticate"))
    before_key = client.session.session_key
    before_csrf = _csrf(client)
    assert before_key and before_csrf

    proved = client.post(
        reverse("accounts:reauthenticate"),
        {"password": PASSWORD, "code": code(secret, user), "next": reverse("accounts:security")},
    )

    assert proved.status_code == 302 and proved["Location"] == reverse("accounts:security")
    assert client.session.session_key != before_key
    assert not Session.objects.filter(session_key=before_key).exists()
    assert _csrf(client) not in ("", before_csrf)
    assert client.session[local_auth.SESSION_USER] == str(user.pk)
