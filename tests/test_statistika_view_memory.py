"""Remembered Statistika chart views (KO 18.12.2026, docs/adr/0262).

«When the user clicks on ... a pie, it has to stay a pie graph until the user
changes it. Without any save buttons». The endpoint keeps the view for the
person signed in and nobody else, refuses any block or view outside the closed
lists, and the Statistika pages hand the saved views to the script.
"""

from __future__ import annotations

import json

import pytest
from django.test import Client
from django.urls import reverse

from app.accounts import disclosures
from app.accounts.models import ChartViewPreference
from app.reporting import metric_catalogue as catalogue
from app.reporting import view_choices
from tests import factories

pytestmark = pytest.mark.django_db

SAVE = "accounts:save_chart_view"
RESET = "accounts:reset_disclosures"
METRIC = catalogue.MATTERS_BY_OWNER


def _rows(person) -> dict[str, str]:
    return dict(ChartViewPreference.objects.filter(user=person).values_list("key", "view"))


def _signed_in(client: Client, person=None):
    person = person or factories.UserFactory()
    client.force_login(person)
    return person


def test_a_view_is_kept_for_the_sender_and_the_last_click_wins(client):
    person = _signed_in(client)

    assert client.post(reverse(SAVE), {"key": METRIC, "view": "sektor"}).status_code == 204
    assert client.post(reverse(SAVE), {"key": METRIC, "view": "tulbad"}).status_code == 204
    assert client.post(reverse(SAVE), {"key": "ulevaade-kuud", "view": "joon"}).status_code == 204

    assert _rows(person) == {METRIC: "tulbad", "ulevaade-kuud": "joon"}


def test_another_persons_views_are_untouched(client):
    other = factories.UserFactory()
    view_choices.remember(other, METRIC, "sektor")
    _signed_in(client)

    client.post(reverse(SAVE), {"key": METRIC, "view": "tabel"})

    assert _rows(other) == {METRIC: "sektor"}


@pytest.mark.parametrize(
    ("key", "view"),
    [
        ("", "sektor"),
        ("chart-3", "sektor"),
        ("ulevaade-midagi", "joon"),
        (METRIC + " ", "sektor"),
        (METRIC, ""),
        (METRIC, "pirukas"),
        (METRIC, "SEKTOR"),
    ],
)
def test_an_unknown_block_or_view_is_a_400_and_writes_nothing(client, key, view):
    person = _signed_in(client)
    assert client.post(reverse(SAVE), {"key": key, "view": view}).status_code == 400
    assert _rows(person) == {}


def test_an_anonymous_caller_and_a_get_write_nothing(client):
    assert client.post(reverse(SAVE), {"key": METRIC, "view": "sektor"}).status_code == 302
    _signed_in(client)
    assert client.get(reverse(SAVE)).status_code == 405
    assert not ChartViewPreference.objects.exists()


def test_the_write_needs_the_csrf_token():
    client = Client(enforce_csrf_checks=True)
    person = _signed_in(client)
    assert client.post(reverse(SAVE), {"key": METRIC, "view": "sektor"}).status_code == 403
    assert _rows(person) == {}


def test_every_ulevaade_panel_and_trend_is_a_known_block():
    for key in ("kuud", "voog", "liigid", "valdkonnad", "saatjad", "aeg", "otsus"):
        assert view_choices.is_known(f"ulevaade-{key}")
    for trend in ("sent", "days", "ontime", "eu", "koda"):
        assert view_choices.is_known(f"ulevaade-trend-{trend}")


def test_the_reset_forgets_chart_views_with_the_folds(client):
    person = _signed_in(client)
    other = factories.UserFactory()
    view_choices.remember(person, METRIC, "sektor")
    view_choices.remember(other, METRIC, "sektor")
    disclosures.remember(person, "riigikogu.mentions", opened=True)

    client.post(reverse(RESET), {"next": "/haldus/"})

    assert _rows(person) == {}
    assert _rows(other) == {METRIC: "sektor"}


def _saved_on(client, url) -> dict[str, str]:
    response = client.get(url)
    assert response.status_code == 200
    html = response.content.decode()
    start = html.index('<script id="statview-saved" type="application/json">')
    body = html[start:].split(">", 1)[1].split("</script>", 1)[0]
    assert 'name="statview-endpoint"' in html
    # The token stat-views.js posts with: the account menu's sign-out form carries it
    # on every signed-in page (the CSRF cookie is HttpOnly, as for disclosures.js).
    assert 'name="csrfmiddlewaretoken"' in html
    return json.loads(body)


@pytest.mark.parametrize("name", ["reporting:dashboard", "reporting:matters"])
def test_the_statistika_pages_carry_the_persons_views(client, name):
    person = factories.UserFactory()
    client.force_login(person)
    view_choices.remember(person, METRIC, "sektor")
    view_choices.remember(factories.UserFactory(), "ulevaade-kuud", "joon")

    assert _saved_on(client, reverse(name)) == {METRIC: "sektor"}
