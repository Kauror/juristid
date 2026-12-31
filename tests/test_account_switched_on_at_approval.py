"""Approving and switching on a colleague in one step, behind the shared gate (docs/adr/0145)."""

from __future__ import annotations

import datetime as dt

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from app.accounts import admin_session, administration, capabilities, credentials, tokens
from app.accounts.enums import Capability, CredentialTokenPurpose, ProvisioningState, UserRole
from app.accounts.models import User
from app.accounts.selectors import department_workers
from app.audit.enums import SecurityEventType
from app.audit.models import SecurityAuditEvent
from tests.admin_session import apply_admin_gate, choose, full_admin, pass_gate, verified
from tests.local_auth import PASSWORD, administrator, apply_local_password, sign_in

pytestmark = pytest.mark.django_db

BUTTON = "Kinnita ja lülita sisse"


@pytest.fixture(autouse=True)
def _gate(settings):
    return apply_admin_gate(settings)


def _url(person: User, name: str = "approve_and_activate") -> str:
    return reverse(f"account_admin:{name}", kwargs={"pk": person.pk})


def _waiting(**extra) -> User:
    extra.setdefault("provisioning_state", ProvisioningState.PENDING)
    return User.objects.create_user(
        upn="uus.kolleeg@koda.ee",
        email="uus.kolleeg@koda.ee",
        display_name="Uus Kolleeg",
        is_active=False,
        **extra,
    )


def _untouched(person: User) -> None:
    before = person.provisioning_state
    person.refresh_from_db()
    assert not person.is_active and person.provisioning_state == before
    assert person.approved_at is None


def test_a_new_colleague_is_approved_and_switched_on_in_one_step(client):
    admin, secret = full_admin()
    verified(client, admin, secret)
    created = client.post(
        reverse("account_admin:create"),
        {"display_name": "Uus Kolleeg", "email": "uus.kolleeg@koda.ee", "role": "SPECIALIST"},
    )
    person = User.objects.get(upn="uus.kolleeg@koda.ee")
    assert not person.is_active  # creating still switches nothing on
    page = client.get(created["Location"]).content.decode()
    assert BUTTON in page and "Kinnita ja saada kutse" not in page  # no link is ever sent here
    assert "kutse lingi kaudu" not in page

    answer = client.post(_url(person), follow=True)
    assert [str(m) for m in answer.context["messages"]] == ["Konto on aktiivne."]
    assert BUTTON not in answer.content.decode()
    person.refresh_from_db()
    assert person.is_active and person.provisioning_state == ProvisioningState.ACTIVATED
    assert person.approved_by == admin and not person.has_usable_password()
    assert person in department_workers()
    row = SecurityAuditEvent.objects.get(
        event_type=SecurityEventType.ACCOUNT_ACTIVATED, subject_id=person.pk
    )
    assert row.actor == admin and row.detail["password_set"] is False

    colleague = pass_gate(Client())
    assert choose(colleague, person).status_code == 302
    assert colleague.session["_auth_user_id"] == str(person.pk)


@pytest.mark.parametrize(
    "power",
    [
        {"role": UserRole.ADMINISTRATOR},
        {"capability_overrides": {Capability.MANAGE_ACCOUNTS.value: capabilities.ALLOW}},
        {"is_staff": True},
        {"is_superuser": True},
    ],
)
def test_an_account_with_administrative_power_is_never_switched_on_this_way(client, power):
    admin, secret = full_admin()
    verified(client, admin, secret)
    person = _waiting(**power)
    page = client.get(_url(person, "detail")).content.decode()
    assert BUTTON not in page
    # The approval the operator's link needs, for whoever may be given one; no other account
    # shows a button that sends nothing (KO 31.12.2026).
    assert "saada kutse" not in page
    offered = _url(person, "send_link") in page
    assert offered is admin_session.may_receive_administrator_link(person)
    assert (">Kinnita</button>" in page) is offered
    client.post(_url(person))
    _untouched(person)
    assert SecurityAuditEvent.objects.filter(
        event_type=SecurityEventType.ACCESS_REFUSED, subject_id=person.pk
    ).exists()


def test_an_invited_or_switched_off_account_is_not_switched_on_this_way(client):
    admin, secret = full_admin()
    verified(client, admin, secret)
    person = _waiting(provisioning_state=ProvisioningState.INVITED)
    for state in (ProvisioningState.INVITED, ProvisioningState.ACTIVATED):
        User.objects.filter(pk=person.pk).update(provisioning_state=state)
        person.refresh_from_db()
        assert BUTTON not in client.get(_url(person, "detail")).content.decode()
        client.post(_url(person))
        _untouched(person)


def test_only_a_verified_administrator_may_do_it():
    person = _waiting()
    admin, _secret = full_admin()
    # Behind the gate under the administrator's name, without the administrator session.
    persona = pass_gate(Client())
    choose(persona, admin)
    for client in (Client(), pass_gate(Client()), persona):
        assert client.post(_url(person)).status_code in (302, 404)
        _untouched(person)
    with pytest.raises(administration.AdministrationRefused):
        administration.approve_and_activate(actor=admin, user=person)
    _untouched(person)


def test_it_needs_a_recent_proof_of_identity(client):
    admin, secret = full_admin()
    verified(client, admin, secret)
    person = _waiting()
    session = client.session
    state = dict(session[admin_session.SESSION_STATE])
    state["strong_at"] = (timezone.now() - dt.timedelta(seconds=660)).isoformat()
    session[admin_session.SESSION_STATE] = state
    session.save()
    asked = client.post(_url(person))
    assert asked.status_code == 302 and asked["Location"] != _url(person, "detail")
    _untouched(person)


def test_with_personal_passwords_the_step_does_not_exist(client, settings):
    apply_local_password(settings)
    administrator(client)
    person = _waiting()
    page = client.get(_url(person, "detail")).content.decode()
    assert BUTTON not in page and "kutse lingi kaudu" in page
    client.post(_url(person))
    _untouched(person)


def test_after_a_change_to_personal_passwords_it_opens_nothing_until_one_is_set(
    client, settings, mailoutbox
):
    admin, secret = full_admin()
    verified(client, admin, secret)
    person = _waiting()
    client.post(_url(person))
    person.refresh_from_db()
    assert person.is_active
    in_use = pass_gate(Client())
    choose(in_use, person)

    apply_local_password(settings)
    for typed in ("", PASSWORD, person.password, "!"):
        browser = Client()
        sign_in(browser, person, password=typed)
        assert "_auth_user_id" not in browser.session, typed
    # The session opened behind the shared gate does not carry over.
    assert in_use.get(reverse("matters:matter_list")).status_code == 302
    # Nor can a stranger ask for a link to an account that has no password.
    Client().post(reverse("accounts:forgot_password"), {"email": person.upn})
    assert not mailoutbox

    office = Client()
    sign_in(office, admin, secret=secret)
    office.post(_url(person, "send_link"))
    assert len(mailoutbox) == 1
    issued = tokens.issue(user=person, purpose=CredentialTokenPurpose.ACTIVATION)
    assert credentials.set_password_with_link(
        proof=tokens.proof_of(issued.token),
        purpose=CredentialTokenPurpose.ACTIVATION,
        password=PASSWORD,
    )
    own = Client()
    sign_in(own, person)
    assert own.session["_auth_user_id"] == str(person.pk)
