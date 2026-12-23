"""`Menetlusliik` on `Uus teema` and `Muuda teemat` (owner's decision 2026-12-11, docs/adr/0254)."""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.matters.form_fields import resolve_track
from app.matters.matter_create_forms import MatterCreateForm
from app.matters.matter_edit_forms import MatterEditForm, edit_initial
from app.matters.models import Matter
from app.taxonomy.models import LegalInstrumentType
from app.workflow.enums import Track
from tests import factories

pytestmark = pytest.mark.django_db

CREATE = reverse("matters:matter_create")


def koja_ettepanek() -> LegalInstrumentType:
    return LegalInstrumentType.objects.get(key="koja-ettepanek")


def another_instrument() -> LegalInstrumentType:
    return LegalInstrumentType.objects.filter(is_active=True).exclude(key="koja-ettepanek").first()


def test_resolve_track_lets_the_instrument_win_only_when_it_moved():
    assert resolve_track(chosen="DOMESTIC", initiative_rule=True) == Track.KODA_INITIATIVE
    assert resolve_track(chosen="KODA_INITIATIVE", initiative_rule=False) == ""
    assert resolve_track(chosen="STRATEGY", initiative_rule=False) == "STRATEGY"
    assert resolve_track(chosen="EU_INITIATIVE", initiative_rule=None) == "EU_INITIATIVE"
    assert resolve_track(chosen="", initiative_rule=None) == ""


def test_both_pages_offer_the_seven_values_and_maaramata():
    for form in (MatterCreateForm(), MatterEditForm(matter=factories.MatterFactory())):
        labels = [str(label) for _value, label in form.fields["track"].choices]
        assert labels == ["Määramata", *[str(label) for _v, label in Track.choices]]


def test_uus_teema_draws_menetlusliik(signed_in):
    page = signed_in.get(CREATE).content.decode()
    assert 'id="menetlusliik"' in page
    assert "ELi õiguse ülevõtmine" in page


def test_uus_teema_saves_the_chosen_menetlusliik(signed_in):
    response = signed_in.post(
        CREATE, {"title": "Menetlusliigiga", "track": "NATIONAL_TRANSPOSITION"}
    )
    assert response.status_code == 302
    assert Matter.objects.get(title="Menetlusliigiga").track == Track.NATIONAL_TRANSPOSITION


def test_uus_teema_without_an_answer_stays_maaramata(signed_in):
    signed_in.post(CREATE, {"title": "Ilma menetlusliigita"})
    assert Matter.objects.get(title="Ilma menetlusliigita").track == ""


def test_the_koja_instrument_still_makes_an_initiative():
    form = MatterCreateForm(
        {
            "title": "Koja ettepanek",
            "track": "DOMESTIC",
            "legal_instruments": str(koja_ettepanek().pk),
        }
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["track"] == Track.KODA_INITIATIVE
    assert form.cleaned_data["koda_initiative"] is True


def test_muuda_teemat_arrives_with_the_stored_answer_and_saves_a_new_one():
    matter = factories.MatterFactory(track=Track.DOMESTIC)
    assert edit_initial(matter)["track"] == "DOMESTIC"
    bound = MatterEditForm({"title": matter.title, "track": "STRATEGY"}, matter=matter)
    assert bound.is_valid(), bound.errors
    assert bound.cleaned_data["track"] == Track.STRATEGY


def test_a_post_without_the_field_keeps_the_stored_answer():
    matter = factories.MatterFactory(track=Track.EU_INITIATIVE)
    bound = MatterEditForm({"title": matter.title}, matter=matter)
    assert bound.is_valid(), bound.errors
    assert bound.cleaned_data["track"] == Track.EU_INITIATIVE


def test_a_posted_maaramata_clears_it():
    matter = factories.MatterFactory(track=Track.EU_INITIATIVE)
    bound = MatterEditForm({"title": matter.title, "track": ""}, matter=matter)
    assert bound.is_valid(), bound.errors
    assert bound.cleaned_data["track"] == ""


def test_changing_away_from_the_koja_instrument_ends_the_initiative():
    matter = factories.MatterFactory(track=Track.KODA_INITIATIVE)
    matter.legal_instruments.set([koja_ettepanek()])
    bound = MatterEditForm(
        {
            "title": matter.title,
            "track": "KODA_INITIATIVE",
            "legal_instruments": str(another_instrument().pk),
        },
        matter=matter,
    )
    assert bound.is_valid(), bound.errors
    assert bound.cleaned_data["track"] == ""
    assert bound.cleaned_data["koda_initiative"] is False
