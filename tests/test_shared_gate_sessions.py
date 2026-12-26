"""What a session behind the shared gate keeps, and what renews it.

The gate belongs to the browser, the persona is a choice, and the administrator
session is a proof of its own (docs/adr/0016, 0186). All data is synthetic.
"""

from __future__ import annotations

import pytest
from django.test import Client
from django.urls import reverse

from app.accounts.enums import UserRole
from app.accounts.models import User
from tests.admin_session import apply_admin_gate, choose, full_admin, pass_gate, verified
from tests.local_auth import person

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _gate(settings):
    return apply_admin_gate(settings)


def _working_as(user: User) -> Client:
    browser = pass_gate(Client())
    assert choose(browser, user).status_code == 302
    assert browser.get(reverse("matters:my_work")).status_code == 200
    return browser


def test_a_changed_role_keeps_the_gate_and_the_persona():
    colleague, _ = person()
    admin, secret = full_admin()
    working = _working_as(colleague)

    administrator = verified(Client(), admin, secret)
    page = administrator.get(reverse("account_admin:detail", kwargs={"pk": colleague.pk}))
    data = {
        name: field.initial if field.initial is not None else ""
        for name, field in ((n, page.context["form"][n]) for n in page.context["form"].fields)
    }
    data = {name: value for name, value in data.items() if value not in (False, "")}
    data["role"] = UserRole.DEPARTMENT_HEAD.value
    saved = administrator.post(reverse("account_admin:detail", kwargs={"pk": colleague.pk}), data)
    assert saved.status_code == 302
    colleague.refresh_from_db()
    assert colleague.role == UserRole.DEPARTMENT_HEAD
    assert colleague.security_epoch == 1

    answer = working.get(reverse("matters:my_work"))
    assert answer.status_code == 200
    assert answer.wsgi_request.user.role == UserRole.DEPARTMENT_HEAD


def test_a_changed_address_does_not_refuse_the_next_upload():
    colleague, _ = person()
    working = _working_as(colleague)
    User.objects.filter(pk=colleague.pk).update(security_epoch=1)
    answer = working.post(
        reverse("matters:my_work"), {"x": "1"}, headers={"accept": "application/json"}
    )
    assert answer.status_code == 405


def test_a_persona_nobody_may_choose_any_more_goes_and_the_gate_stays():
    colleague, _ = person()
    working = _working_as(colleague)
    User.objects.filter(pk=colleague.pk).update(role=UserRole.READER, security_epoch=1)
    answer = working.get(reverse("matters:department"))
    assert answer["Location"].startswith(reverse("accounts:choose_persona"))
    assert not answer.wsgi_request.user.is_authenticated


def test_a_switched_off_persona_goes_and_the_gate_stays():
    colleague, _ = person()
    working = _working_as(colleague)
    User.objects.filter(pk=colleague.pk).update(is_active=False, security_epoch=1)
    answer = working.get(reverse("matters:department"))
    assert answer["Location"].startswith(reverse("accounts:choose_persona"))
    assert not answer.wsgi_request.user.is_authenticated
