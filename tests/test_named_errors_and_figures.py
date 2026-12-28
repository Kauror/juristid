"""A refusal names its control, and a figure names its column, for a screen reader."""

from __future__ import annotations

import re
from datetime import date

import pytest
from django.urls import reverse

from tests import factories

pytestmark = pytest.mark.django_db


def _html(client, name: str, data: dict | None = None, **kwargs) -> str:
    response = client.get(reverse(name, kwargs=kwargs or None), data or {})
    assert response.status_code == 200
    return response.content.decode()


def test_an_unreadable_year_names_its_own_sentence(signed_in):
    html = _html(signed_in, "matters:matter_list", {"aasta": "eelmine"})
    box = re.search(r'<input class="field__input" type="text" name="aasta"[^>]*>', html)
    assert box and 'aria-invalid="true"' in box[0]
    assert 'aria-describedby="filter-aasta-viga"' in box[0]
    assert html.count('id="filter-aasta-viga"') == 1


def test_a_refused_date_range_names_its_own_sentence(signed_in):
    html = _html(
        signed_in,
        "matters:matter_list",
        {"saabus_alates": "2.2.2026", "saabus_kuni": "1.1.2026"},
    )
    assert 'aria-describedby="filter-vahemik-viga"' in html
    assert html.count('id="filter-vahemik-viga"') == 1


def test_a_refused_owner_names_its_sentence_on_the_choice_group(signed_in):
    response = signed_in.post(
        reverse("matters:matter_create"), {"title": "Teema", "owner": "puudub"}
    )
    html = response.content.decode()
    error = response.context["form"]["owner"].auto_id + "_error"
    assert f'id="{error}"' in html
    assert f'<fieldset class="field" aria-describedby="{error}">' in html


def test_an_area_row_is_a_disclosure_with_its_figures_named(client, department_head):
    area = factories.PolicyAreaFactory()
    matter = factories.MatterFactory(owner=department_head, response_deadline=date(2025, 1, 2))
    matter.policy_areas.add(area)
    client.force_login(department_head)
    html = _html(client, "matters:department", {"vaade": "valdkonniti"})
    row = html.split('class="arearow__summary"', 1)[1].split("</summary>", 1)[0]
    assert (
        "role="
        not in html.split('class="areatable"', 1)[1]
        .split("</section>", 1)[0]
        .split('class="arearow__body"', 1)[0]
    )
    for name in ("Avatud", "Üle tähtaja", "Tegevuseta"):
        assert f'<span class="visually-hidden">{name} </span>' in row


def test_sizes_read_beside_each_other_are_all_in_megabytes():
    from app.documents.pending import megabytes

    assert megabytes(2743848368) == "2616,7 MB"
    assert megabytes(3233792) == "3,1 MB"
    assert megabytes(0) == "0,0 MB"
