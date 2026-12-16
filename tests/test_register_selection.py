"""Teemad: tick rows, then act (UI cleanup items 15–16, KO 16.12.2026).

A tick column in front of Pealkiri; while anything is ticked a bar offers
«Laadi Excel» and «Anna üle…» for the ticked rows; with nothing ticked the
table head carries ⤓ (the three downloads) and 🔧 (the column chooser); the
page size sits beside the pager. The script that keeps the bar in step is
exercised in `e2e/test_register_selection.py`; this file holds the markup it
works on.
"""

from __future__ import annotations

import pytest
from django.urls import reverse

from tests import factories

pytestmark = pytest.mark.django_db

REGISTER = reverse("matters:matter_list")


def _body(client, user, **params) -> str:
    client.force_login(user)
    return client.get(REGISTER, params).content.decode()


def test_every_row_has_a_tick_that_belongs_to_the_selection_form(client, specialist):
    matter = factories.MatterFactory(owner=specialist, title="Valitav teema")

    body = _body(client, specialist)

    assert '<form class="regselect__form" id="regselect" method="post"' in body
    assert (
        f'name="teemad" value="{matter.pk}" form="regselect" data-regselect-row '
        f'aria-label="Vali: Valitav teema"'
    ) in body
    assert 'data-regselect-page aria-label="Vali kõik selle lehe teemad"' in body
    # The bar is drawn hidden; the script shows it once something is ticked.
    assert '<div class="regselect__bar" data-regselect-bar hidden>' in body


def test_vali_koik_is_offered_only_when_the_narrowing_is_longer_than_the_page(client, specialist):
    for number in range(13):
        factories.MatterFactory(owner=specialist, title=f"Teema {number:02}")

    assert "data-regselect-all hidden>Vali kõik 13<" in _body(client, specialist, kaupa="12")
    assert "data-regselect-all hidden" not in _body(client, specialist, kaupa="30")


def test_the_head_carries_the_downloads_and_the_chooser_with_short_names(client, specialist):
    factories.MatterFactory(owner=specialist)

    body = _body(client, specialist)
    head = body[body.index("<thead>") : body.index("</thead>")]

    assert 'aria-label="Laadi Excel"' in head
    assert 'aria-label="Vali veerud"' in head
    for label in ("Tabelis kuvatud", "Kõik andmed", "Vana formaat"):
        assert f">{label}</a>" in head
    assert "exportmenu__help" not in body
    assert "Kitsas aknas" not in body
    assert "columnbar" not in body


def test_a_changed_column_set_marks_the_wrench(client, specialist):
    factories.MatterFactory(owner=specialist)

    body = _body(client, specialist, veerud="viide")

    assert 'aria-label="Vali veerud (muudetud)"' in body
    assert 'class="regtools__dot"' in body


def test_the_page_size_sits_beside_the_pager(client, specialist):
    factories.MatterFactory(owner=specialist)

    body = _body(client, specialist)
    count = body[
        body.index('class="registercount"') : body.index(
            "</p>", body.index('class="registercount"')
        )
    ]
    foot = body[body.index('class="registerfoot"') :]

    assert "näita korraga" not in count
    assert "näita korraga" in foot


def test_the_kellele_choice_offers_who_work_may_be_given_to(client, specialist):
    factories.MatterFactory(owner=specialist)
    colleague = factories.UserFactory(display_name="Ireen Võtja")

    body = _body(client, specialist)
    kellele = body[body.index('id="regselect-kellele"') :]
    kellele = kellele[: kellele.index("</div>")]

    assert f'<option value="{colleague.pk}">' in kellele
    assert f'formaction="{reverse("matters:bulk_handover")}"' in kellele


def test_saabunud_draws_no_ticks(client, specialist):
    factories.MatterFactory(owner=None, title="Saabunud teema")
    client.force_login(specialist)

    body = client.get(reverse("matters:inbox")).content.decode()

    assert "data-regselect-row" not in body
    assert "regselect" not in body
