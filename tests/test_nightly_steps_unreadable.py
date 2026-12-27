"""Haldus → Registrid: «Öine tsükkel» stays on the page when its record cannot be read."""

from __future__ import annotations

import logging

import pytest
from django.urls import reverse

from app.core import nightly_outcome
from tests import factories
from tests.admin_session import apply_admin_gate, choose, full_admin, technical_admin, verified

pytestmark = pytest.mark.django_db


@pytest.fixture
def signed(client, settings):
    apply_admin_gate(settings)
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    choose(client, factories.UserFactory())
    return client


def test_an_unreadable_record_is_said_and_logged(signed, monkeypatch, caplog):
    def broken():
        raise RuntimeError("cache table is gone")

    monkeypatch.setattr(nightly_outcome, "remembered", broken)
    with caplog.at_level(logging.WARNING, logger="app.haldus.register_watch_views"):
        response = signed.get(reverse("haldus:register_watch"))
    assert response.status_code == 200
    html = response.content.decode()
    assert 'id="regwatchlog-nightly"' in html
    section = html.split('id="regwatchlog-nightly"', 1)[1].split("</section>", 1)[0]
    assert "Seisu ei õnnestunud lugeda." in section
    assert "RuntimeError" in caplog.text


def test_nothing_recorded_yet_still_leaves_the_section_out(signed, monkeypatch):
    monkeypatch.setattr(nightly_outcome, "remembered", list)
    response = signed.get(reverse("haldus:register_watch"))
    assert response.status_code == 200
    assert "regwatchlog-nightly" not in response.content.decode()
