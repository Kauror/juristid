"""Search grouped under Teemad: the hits and the Teemad are counted apart."""

from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from app.search import services
from tests import factories

pytestmark = pytest.mark.django_db

WORD = "Pudelitagatis"


def _label(html: str) -> str:
    from django.utils.html import strip_tags

    label = html.split('<p class="sectionlabel">', 1)[1].split("</p>", 1)[0]
    return " ".join(strip_tags(label).split())


@pytest.fixture
def signed(client):
    user = factories.UserFactory()
    for number in range(3):
        matter = factories.MatterFactory(title=f"Näidis {number}", owner=user)
        for entry in range(2):
            factories.EntryFactory(matter=matter, body=f"Märge {entry}: {WORD} jutt")
    client.force_login(user)
    return client


def test_a_paged_answer_names_hits_teemad_and_the_range(signed, monkeypatch):
    monkeypatch.setitem(services.search_grouped_page.__kwdefaults__, "per_page", 2)
    url = reverse("search:search")
    assert _label(signed.get(url, {"q": WORD}).content.decode()) == "Vasted 6 · 3 Teemat · 1–2"
    second = signed.get(url, {"q": WORD, "leht": "2"}).content.decode()
    assert _label(second) == "Vasted 6 · 3 Teemat · 3–3"


def test_one_page_and_the_flat_list_read_as_before(signed):
    url = reverse("search:search")
    assert _label(signed.get(url, {"q": WORD}).content.decode()) == "Vasted 6"
    flat = signed.get(url, {"q": WORD, "ruhmita": "ei"}).content.decode()
    assert _label(flat) == "Vasted 6"


def test_the_number_of_teemad_costs_no_query(signed, monkeypatch):
    url = reverse("search:search")
    signed.get(url, {"q": WORD})
    with CaptureQueriesContext(connection) as whole:
        signed.get(url, {"q": WORD})
    monkeypatch.setitem(services.search_grouped_page.__kwdefaults__, "per_page", 2)
    with CaptureQueriesContext(connection) as paged:
        signed.get(url, {"q": WORD})
    assert len(paged) <= len(whole)
