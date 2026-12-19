"""A-18: every Statistika page has its own tab title, page name first.

The audit found two pairs of pages sharing a title («Statistika» for both the
first page and Seis; «Statistika · Ajalooline materjal» for both the history
and its list) and the order flipping between pages. The tab name itself is
«eelnõude töölaud» after an em dash, as Lovable's tabs read (owner, 19.12.2026; before
that «Õigusloome», 10.12.2026).
"""

from __future__ import annotations

import re

import pytest
from django.urls import reverse

from tests import factories

pytestmark = pytest.mark.django_db

STATISTIKA_PAGES = (
    "reporting:dashboard",
    "reporting:overview",
    "reporting:matters",
    "reporting:activity",
    "reporting:historical",
    "reporting:materials",
    "reporting:quality",
    "reporting:definitions",
    "reporting:opinion_rows",
    "reporting:classification",
)
TITLE = re.compile(r"<title>(.*?)</title>", re.S)


def _title(client, name: str) -> str:
    response = client.get(reverse(name))
    assert response.status_code == 200, name
    found = TITLE.search(response.content.decode())
    assert found, name
    return " ".join(found.group(1).split())


@pytest.fixture
def titles(client):
    client.force_login(factories.DepartmentHeadFactory())
    return {name: _title(client, name) for name in STATISTIKA_PAGES}


def test_no_two_statistika_pages_share_a_title(titles):
    assert len(set(titles.values())) == len(titles), titles


def test_the_page_name_comes_first_and_the_tab_name_is_eelnoude_toolaud(titles):
    for name, title in titles.items():
        assert title.endswith(" — eelnõude töölaud"), (name, title)
        assert "Õigusloome" not in title and "Juristid" not in title, (name, title)
        if name != "reporting:dashboard":
            assert title.endswith(" · Statistika — eelnõude töölaud"), (name, title)
    assert titles["reporting:dashboard"] == "Statistika — eelnõude töölaud"
    assert titles["reporting:overview"] == "Seis · Statistika — eelnõude töölaud"
