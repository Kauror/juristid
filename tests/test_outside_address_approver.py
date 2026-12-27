"""An outside address approved on the server, with no account behind it, names who did it."""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from tests import factories
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("by_a_person", [False, True])
def test_the_exception_line_always_says_who(client, settings, by_a_person):
    apply_admin_gate(settings)
    tech, secret = technical_admin()
    approver, _ = full_admin(display_name="Kinnitaja Näidis")
    person = factories.UserFactory(
        email_exception_reason="Lepinguline partner",
        email_exception_approved_at=timezone.now(),
        email_exception_approved_by=approver if by_a_person else None,
    )
    verified(client, tech, secret)
    html = client.get(reverse("account_admin:detail", args=[person.pk])).content.decode()
    said = "Kinnitaja Näidis" if by_a_person else "süsteem"
    assert f"Lepinguline partner · {said}, " in html
