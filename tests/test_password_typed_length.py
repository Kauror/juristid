"""A password far over the length limit is refused as it was typed."""

from __future__ import annotations

import pytest
from django.test import Client

from app.accounts import passwords
from tests.admin_session import apply_admin_gate, full_admin, pass_gate, step_up


@pytest.mark.django_db
def test_a_very_long_password_is_refused_as_it_was_typed(settings):
    apply_admin_gate(settings)
    admin, secret = full_admin()
    long_value = "o\u0303" * 1_000
    assert passwords.normalise(long_value) == long_value
    browser = pass_gate(Client())
    refused = step_up(browser, admin, secret, password=long_value)
    assert refused.status_code == 400
    # The accents of an ordinary password are still composed.
    assert passwords.normalise("o\u0303" * 100) == "õ" * 100
