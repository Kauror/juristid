"""Setting up an authenticator asks for the password again when the sign-in is old."""

from __future__ import annotations

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from app.accounts import local_auth
from tests.local_auth import PASSWORD, apply_local_password, person, sign_in

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _local(settings):
    return apply_local_password(settings)


def test_an_old_sign_in_asks_for_the_password_and_then_goes_on(client):
    admin, _ = person(manage=True, delegate=True)
    sign_in(client, admin)
    enrol = reverse("accounts:security_enrol")
    assert client.get(enrol).status_code == 200

    session = client.session
    old = timezone.now() - dt.timedelta(hours=3)
    session[local_auth.SESSION_STRONG_AT] = old.isoformat()
    session.save()
    asked = client.get(enrol)
    again = reverse("accounts:reauthenticate")
    assert asked.status_code == 302 and asked["Location"].startswith(again)

    # Reachable though the enrolment is mandatory, and it leads back.
    assert client.get(asked["Location"]).status_code == 200
    answered = client.post(asked["Location"], {"password": PASSWORD, "code": "", "next": enrol})
    assert answered.status_code == 302 and answered["Location"] == enrol
    assert client.get(enrol).status_code == 200
