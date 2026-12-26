"""When the administrator session renews its identifier and the form token (docs/adr/0186)."""

from __future__ import annotations

import pytest
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.backends.db import SessionStore
from django.test import Client
from django.urls import reverse

from app.accounts import admin_session
from tests.admin_session import apply_admin_gate, full_admin, pass_gate, verified
from tests.local_auth import PASSWORD, code

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _gate(settings):
    return apply_admin_gate(settings)


def test_the_administrators_password_renews_the_session_and_the_form_token():
    admin, _ = full_admin()
    browser = pass_gate(Client())
    browser.get(reverse("haldus:sign_in"))
    before = browser.session.session_key
    token = browser.cookies["csrftoken"].value
    answer = browser.post(reverse("haldus:sign_in"), {"email": admin.upn, "password": PASSWORD})
    assert answer["Location"] == reverse("haldus:sign_in_code")
    assert browser.session.session_key != before
    assert browser.cookies["csrftoken"].value != token
    assert not SessionStore().exists(before)


def test_opening_the_administrator_session_renews_the_form_token():
    admin, secret = full_admin()
    browser = pass_gate(Client())
    browser.post(reverse("haldus:sign_in"), {"email": admin.upn, "password": PASSWORD})
    token = browser.cookies["csrftoken"].value
    browser.post(reverse("haldus:sign_in_code"), {"code": code(secret, admin)})
    assert admin_session.SESSION_STATE in browser.session
    assert browser.cookies["csrftoken"].value != token


def test_an_ended_administrator_session_is_not_saved_back():
    admin, secret = full_admin()
    browser = verified(Client(), admin, secret)
    old_key = browser.session.session_key
    running = SessionStore(old_key)  # a request that began before the button
    assert admin_session.SESSION_STATE in running

    assert browser.post(reverse("haldus:sign_out")).status_code == 302
    assert admin_session.SESSION_STATE not in browser.session
    assert browser.session.session_key != old_key
    running["note"] = "x"
    with pytest.raises(UpdateError):
        running.save()
    assert admin_session.SESSION_STATE not in browser.session
    assert browser.get(reverse("accounts:choose_persona")).status_code == 200
