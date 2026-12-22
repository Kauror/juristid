"""QA-03 / F-09, F-13: a TEST record is unmistakable where it is listed and counted.

TEST Teemad stay in the registers and the workload — they are records somebody
holds — but every row says TEST and every count that includes one says how
many and that they stay out of reporting. Reporting itself still excludes them
(that is not changed here). Every record is synthetic.
"""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.matters.models import MatterDataClass
from tests import factories
from tests.test_arvamused_under_teemad import sent_submission

pytestmark = pytest.mark.django_db


@pytest.fixture
def two_opinions(specialist, capture_evidence):
    real = factories.MatterFactory(owner=specialist, title="Päris pakendiseadus")
    test = factories.MatterFactory(
        owner=specialist, title="Proovi ehitusseadustik", data_class=MatterDataClass.TEST
    )
    for matter, title in ((real, "Päris seisukoht"), (test, "Proovi seisukoht")):
        evidence = capture_evidence(matter, b"%PDF-1.4 synthetic", "arvamus.pdf", "application/pdf")
        sent_submission(matter, evidence=evidence, title=title)
    return real, test


def _row_of(html: str, title: str) -> str:
    at = html.index(title)
    return html[max(0, at - 400) : at]


def test_the_sent_register_marks_the_test_opinion_and_says_so(client, specialist, two_opinions):
    client.force_login(specialist)

    html = client.get(reverse("submissions:sent")).content.decode()

    assert "2 arvamust" in html
    assert "neist 1 testteema arvamus" in html
    # The count is the note; its explanation went (owner, 22.12.2026, choice 5).
    assert "selles arvus sees" not in html
    assert "badge--test" in _row_of(html, "Proovi ehitusseadustik")
    assert "badge--test" not in _row_of(html, "Päris pakendiseadus")


def test_the_arvamused_block_under_teemad_does_the_same(client, specialist, two_opinions):
    client.force_login(specialist)

    html = client.get(reverse("submissions:embedded_block")).content.decode()

    assert "neist 1 testteema arvamus" in html
    assert "badge--test" in _row_of(html, "Proovi ehitusseadustik")


def test_without_a_test_opinion_nothing_is_said(client, specialist, capture_evidence):
    matter = factories.MatterFactory(owner=specialist, title="Päris pakendiseadus")
    evidence = capture_evidence(matter, b"%PDF-1.4 synthetic", "arvamus.pdf", "application/pdf")
    sent_submission(matter, evidence=evidence, title="Päris seisukoht")
    client.force_login(specialist)

    html = client.get(reverse("submissions:sent")).content.decode()

    assert "data-counts-test" not in html


def test_osakond_says_how_many_open_teemad_are_test(client, department_head, specialist):
    factories.MatterFactory(owner=specialist, title="Päris teema")
    factories.MatterFactory(owner=specialist, title="Proovi teema", data_class=MatterDataClass.TEST)
    client.force_login(department_head)

    html = client.get(reverse("matters:department")).content.decode()

    assert "neist 1 testteema" in html
    # The count is the note; its explanation went (owner, 22.12.2026, choice 5).
    assert "päris aruandlusse ja statistikasse ei lähe" not in html
