"""The register's answer to a typed search keeps the actions the page had."""

from __future__ import annotations

import pytest
from django.urls import reverse

from tests import factories

pytestmark = pytest.mark.django_db

REGISTER = reverse("matters:matter_list")


def _typed(client) -> str:
    response = client.get(REGISTER, {"q": "pakendiseadus"}, headers={"HX-Request": "true"})
    body = response.content.decode()
    assert "<html" not in body
    assert "Pakendiseadus" in body
    return body


def test_a_typed_search_keeps_the_selection_actions_and_the_row_control(client, specialist) -> None:
    colleague = factories.UserFactory()
    factories.MatterFactory(title="Pakendiseadus", owner=None)
    client.force_login(specialist)

    body = _typed(client)

    assert "Anna üle…" in body
    assert "Saada vastutajale" in body
    assert f'<option value="{colleague.pk}">' in body
    assert "uxassign__trigger" in body


def test_a_typed_search_offers_a_reader_no_assignment(client, reader) -> None:
    factories.MatterFactory(title="Pakendiseadus", owner=None)
    client.force_login(reader)

    body = _typed(client)

    assert "Anna üle…" not in body
    assert "uxassign__trigger" not in body
