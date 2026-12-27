"""Haldus → Tagasiside: a list that stops at its cap says how many there are."""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from django.urls import reverse

from app.haldus import feedback_views
from tests import factories
from tests.test_feedback import _client, _save

pytestmark = pytest.mark.django_db


@pytest.fixture
def three_comments(monkeypatch):
    client = _client(factories.UserFactory())
    for number in range(3):
        _save(client, body=f"Kommentaar {number}")
    return client


def test_a_capped_list_and_its_file_say_the_whole_number(three_comments, monkeypatch):
    monkeypatch.setattr(feedback_views, "MAX_ROWS", 2)
    response = three_comments.get(reverse("haldus:feedback"))
    html = response.content.decode()
    assert "Näidatud 2 uusimat, kokku 3." in html
    assert '<span class="pagehead__context">3</span>' in html
    assert "Kommentaar 2" in html and "Kommentaar 0" not in html

    export = three_comments.get(reverse("haldus:feedback_export"))
    data = json.loads(zipfile.ZipFile(io.BytesIO(export.content)).read("tagasiside.json"))
    assert (len(data["comments"]), data["total"]) == (2, 3)


@pytest.mark.parametrize("cap", [3, 500])
def test_a_whole_list_says_nothing_more(three_comments, monkeypatch, cap):
    monkeypatch.setattr(feedback_views, "MAX_ROWS", cap)
    html = three_comments.get(reverse("haldus:feedback")).content.decode()
    assert "uusimat" not in html
    assert '<span class="pagehead__context">3</span>' in html
