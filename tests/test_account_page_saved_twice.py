"""The account page: two administrators at once, and a link that could not be sent."""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.accounts import tokens
from app.accounts.enums import CredentialTokenPurpose, UserRole
from app.accounts.forms import field_name
from app.accounts.models import AccountCredentialToken
from tests import factories
from tests.admin_session import apply_admin_gate, full_admin, verified

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _gate(settings):
    return apply_admin_gate(settings)


def test_a_page_opened_before_another_save_does_not_undo_it(client):
    admin, secret = full_admin()
    verified(client, admin, secret)
    person = factories.UserFactory(role=UserRole.DEPARTMENT_HEAD)
    page = reverse("account_admin:detail", kwargs={"pk": person.pk})
    opened = client.get(page).context["form"]["revision"].value()
    assert opened and opened in client.get(page).content.decode()

    # Another administrator takes the role away meanwhile.
    type(person).objects.filter(pk=person.pk).update(role=UserRole.SPECIALIST)
    stale = {
        "display_name": person.display_name,
        "role": UserRole.DEPARTMENT_HEAD,
        "revision": opened,
        field_name("work.assign"): "on",
    }
    answer = client.post(page, stale)
    assert answer.status_code == 400
    person.refresh_from_db()
    assert person.role == UserRole.SPECIALIST

    stale["revision"] = client.get(page).context["form"]["revision"].value()
    assert client.post(page, stale).status_code == 302
    person.refresh_from_db()
    assert person.role == UserRole.DEPARTMENT_HEAD


def test_with_mail_off_the_link_already_handed_over_stays(client):
    admin, secret = full_admin()
    verified(client, admin, secret)
    person = factories.UserFactory(role=UserRole.SPECIALIST)
    handed = tokens.issue(user=person, purpose=CredentialTokenPurpose.ACTIVATION)
    answer = client.post(reverse("account_admin:send_link", kwargs={"pk": person.pk}), follow=True)
    assert tokens.is_live(handed.record)
    assert AccountCredentialToken.objects.filter(user=person).count() == 1
    message = [str(m) for m in answer.context["messages"]][-1]
    assert "linke ei saadeta ega kuvata" in message and "tühistati" not in message
