"""Stage-0 surfaces: health, landing page and the gated development sign-in."""

from __future__ import annotations

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db


def test_healthz_reports_database_connectivity(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["database"] == "ok"


def test_home_page_renders_for_anonymous_visitors(client, settings):
    """The doorway names the stage it is running, whatever that stage is."""
    settings.APPLICATION_STAGE = "Stage 1"
    response = client.get(reverse("core:home"))
    assert response.status_code == 200
    body = response.content.decode()
    assert settings.APPLICATION_NAME in body
    assert "Stage 1" in body


def test_development_sign_in_is_absent_unless_explicitly_enabled(client, settings):
    settings.DEV_LOGIN_ENABLED = False
    assert client.get(reverse("accounts:dev_login")).status_code == 404


def test_development_sign_in_only_offers_synthetic_users(client, settings, specialist):
    from app.accounts.models import User

    real_user = User.objects.create_user(upn="real@example.invalid", display_name="Päris")
    settings.DEV_LOGIN_ENABLED = True

    response = client.get(reverse("accounts:dev_login"))
    assert response.status_code == 200
    body = response.content.decode()
    # Assert on identifiers: display names can collide with the page's own copy.
    assert str(specialist.pk) in body
    assert str(real_user.pk) not in body
    assert specialist.display_name in body


def test_signing_in_as_a_synthetic_user_works(client, settings, specialist):
    settings.DEV_LOGIN_ENABLED = True
    response = client.post(
        reverse("accounts:dev_login"), {"user_id": str(specialist.pk)}, follow=True
    )
    assert response.status_code == 200
    assert response.context["user"].is_authenticated


def test_signing_in_as_an_unknown_user_is_refused(client, settings):
    from app.audit.enums import SecurityEventType
    from app.audit.models import SecurityAuditEvent

    settings.DEV_LOGIN_ENABLED = True
    response = client.post(reverse("accounts:dev_login"), {"user_id": "not-a-user"})
    assert response.status_code == 400
    assert SecurityAuditEvent.objects.filter(
        event_type=SecurityEventType.AUTHENTICATION_FAILED
    ).exists()


def test_design_token_page_requires_authentication(client, settings, specialist):
    settings.DEV_LOGIN_ENABLED = True
    settings.DEBUG = True
    assert client.get(reverse("core:design_tokens")).status_code == 302

    # On a development server any signed-in reader opens it. It was open to
    # every persona in a deployment too until audit r99 INV-06; see below.
    client.force_login(specialist)
    response = client.get(reverse("core:design_tokens"))
    assert response.status_code == 200
    body = response.content.decode()
    # Assert against what the view exposes, so renaming a token does not mean
    # editing this test.
    for token in response.context["surface_tokens"]:
        assert token in body


def test_design_token_page_is_development_tooling_in_a_deployment(
    client, settings, specialist, department_head, administrator
):
    """Audit r99 INV-06: without DEBUG only the readers Arendusseis opens for see it."""
    settings.DEBUG = False
    url = reverse("core:design_tokens")

    client.force_login(specialist)
    refused = client.get(url)
    assert refused.status_code == 404
    assert "Disainisüsteemi alus" not in refused.content.decode()

    client.force_login(department_head)
    assert client.get(url).status_code == 200

    client.force_login(administrator)
    assert client.get(url).status_code == 200


def test_favicon_no_longer_404s(client):
    """Browsers request this whether or not the page links an icon.

    Without it every visit logged `Not Found: /favicon.ico`, which is noise that
    makes a real 404 harder to notice.
    """
    response = client.get("/favicon.ico")
    assert response.status_code in {301, 302}
    # The round emblem (UI-02), not the wordmark the icon used to be.
    assert "koda-round-favicon" in response["Location"]


def test_the_page_links_an_icon_so_browsers_need_not_probe(client, specialist):
    client.force_login(specialist)
    body = client.get(reverse("matters:department")).content.decode()
    assert 'rel="icon"' in body
