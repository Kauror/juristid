"""One question per classification — the lawyers' second feedback round.

`docs/adr/0090`. Package 1 took three things off `Uus teema` that asked for
attention before a question had been answered; this round says the *questions*
overlapped. What is pinned here is the behaviour of the reduced form and, much
more importantly, everything the reduction is not allowed to touch.

The two reviewed vocabularies have their own files —
`tests/test_reference_stages.py` and `tests/test_reference_legal_instruments.py`
own the manifests, the migrations and the compatibility tables. This one is
about the form, the derivation and the record.

Four classes of defect are what these tests exist for, and every one of them
would look like a working feature:

* a Matter created under the reduced form carrying a classification nobody
  gave it — most dangerously a `Menetlusliik` guessed from `Õigusakt`, which no
  instrument type entails;
* an edit about one field silently rewriting another — the defect PR #231 fixed
  for `Hetkeseis`, waiting to happen to `Matter.track`;
* *Koda has stopped working on this* leaking into `Hetkeseis`, which answers a
  different question about a different actor;
* a historical value disappearing because the vocabulary moved on.
"""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.matters.closure_services import close_matter
from app.matters.matter_create_forms import MatterCreateForm
from app.matters.matter_edit_forms import MatterEditForm, edit_initial
from app.matters.models import Matter
from app.organisations.models import Organisation, OrganisationType
from app.taxonomy.legal_instruments import (
    DOMESTIC_LEGAL_INSTRUMENT_KEYS,
    EU_LEGAL_INSTRUMENT_KEYS,
    OTHER_LEGAL_INSTRUMENT_KEYS,
)
from app.taxonomy.models import LegalInstrumentType
from app.workflow.enums import Disposition, Track
from app.workflow.models import StageVocabulary
from tests import factories

pytestmark = pytest.mark.django_db

CREATE = reverse("matters:matter_create")


@pytest.fixture
def ministry():
    return Organisation.objects.create(
        name="Majandus- ja Kommunikatsiooniministeerium",
        organisation_type=OrganisationType.MINISTRY,
    )


def instrument(key: str) -> LegalInstrumentType:
    return LegalInstrumentType.objects.get(key=key)


def stage(key: str) -> StageVocabulary:
    return StageVocabulary.objects.get(key=key)


def edit_payload(matter: Matter, **overrides: object) -> dict:
    """What `Muuda teemat` posts for an unchanged record, plus the overrides.

    Built from `edit_initial` so that a test changing one field is genuinely
    changing one field: a hand-written payload omits whatever it forgets, and an
    omitted value on this form means *cleared*, which is the very thing several
    of these tests are asserting does not happen.
    """
    initial = edit_initial(matter)
    payload: dict = {}
    for name, value in initial.items():
        if value is None or value == "":
            continue
        if isinstance(value, list):
            payload[name] = [str(item) for item in value]
        else:
            payload[name] = str(value)
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# 1 — what the create form asks, and what it no longer asks
# ---------------------------------------------------------------------------


def test_the_create_form_asks_menetlusliik_but_has_no_adressaat_field():
    """`Adressaat` is gone from the form, not hidden on the page; `Menetlusliik`
    is asked again, by a person (docs/adr/0254)."""
    fields = MatterCreateForm().fields
    assert "track" in fields
    assert "addressee_organisation" not in fields
    assert "addressee_name" not in fields
    assert "addressee_is_manual" not in fields
    # The three questions that remain, plus Valdkond.
    assert {"stage", "legal_instruments", "source_organisations", "policy_areas"} <= set(fields)


def test_adressaat_is_not_drawn_on_the_page(signed_in):
    page = signed_in.get(CREATE).content.decode()

    # `Menetlusliik` is a question again (docs/adr/0254).
    assert "Menetlusliik" in page
    # The Matter's `Adressaat` is not asked. The only «Adressaat» on the page
    # since 2026-10-12 is the *sent proposal's* addressee — a different fact,
    # `SubmissionRecipient`, inside «Märgi saadetud Koja arvamuseks»
    # (docs/adr/0151 amendment of 2026-10-12).
    outside = page.split('id="saadetud-koja-arvamus"', 1)[0]
    assert "Adressaat" not in outside
    assert 'name="track"' in page
    assert 'name="addressee_organisation"' not in page
    assert "addressee_is_manual" not in page
    assert "data-addressee-disclosure" not in page


def test_the_classification_rows_are_in_the_reviewed_order(signed_in):
    """Saatja · Õigusakt · Hetkeseis · Valdkond, and nothing between them.

    The instrument first since docs/adr/0130 §1 (it was last, docs/adr/0090 §7),
    and the stage it guides directly under it since the 2026-10-02 amendment.
    """
    page = signed_in.get(CREATE).content.decode()
    positions = [
        page.index('id="saatja-valik"'),
        page.index('name="legal_instruments"'),
        page.index('name="stage"'),
        # The Valdkond chip row. It was `data-valdkond-disclosure` on a fold,
        # then a menu's trigger; it is a plain chip row again (docs/adr/0096 §2).
        page.index('name="policy_areas"'),
    ]
    assert positions == sorted(positions)


def test_a_posted_track_is_the_persons_answer(signed_in, ministry):
    """`Menetlusliik` is a field again (docs/adr/0254): a posted value is saved."""
    signed_in.post(
        CREATE,
        {
            "title": "Võltsitud menetlusliik",
            "track": Track.NATIONAL_TRANSPOSITION,
            "source_organisations": [str(ministry.pk)],
        },
    )
    matter = Matter.objects.get(title="Võltsitud menetlusliik")
    assert matter.track == Track.NATIONAL_TRANSPOSITION


def test_a_forged_addressee_is_not_part_of_the_request(signed_in, ministry):
    other = Organisation.objects.create(name="Riigikogu", organisation_type=OrganisationType.OTHER)
    signed_in.post(
        CREATE,
        {
            "title": "Võltsitud adressaat",
            "addressee_organisation": str(other.pk),
            "addressee_name": "Keegi Muu",
            "source_organisations": [str(ministry.pk)],
        },
    )
    matter = Matter.objects.get(title="Võltsitud adressaat")
    assert matter.addressee_organisation is None


def test_muuda_teemat_does_not_default_its_addressee(signed_in, specialist, ministry):
    """Inherited from `tests/test_addressee_defaults_to_sender.py`, which this round retired.

    That file pinned ADR 0069's default and its twenty-four boundaries; the
    default is gone with the question and so is the file. This one assertion is
    kept because it is about the surface the round did *not* touch: `Muuda
    teemat` is a person correcting a record that already exists, and deriving an
    addressee there would be the edit form quietly rewriting a fact nobody
    touched.
    """
    matter = factories.MatterFactory(owner=specialist, title="Muudetav")

    signed_in.post(
        reverse("matters:matter_edit", args=[matter.pk]),
        {
            "title": matter.title,
            "brief_summary": matter.brief_summary,
            "visibility": matter.visibility,
            "source_organisations": [str(ministry.pk)],
        },
    )

    matter.refresh_from_db()
    assert list(matter.source_organisations.all()) == [ministry]
    assert matter.addressee_organisation is None


def test_a_single_sender_no_longer_answers_adressaat(signed_in, ministry):
    """ADR 0069's default is superseded on this surface, and by removal.

    A Matter now arrives with a sender and no recipient, and gains one when Koda
    decides who to answer — which is a different act, on a different day.
    """
    signed_in.post(
        CREATE,
        {
            "title": "Pakendiseaduse muutmise eelnõu",
            "source_organisations": [str(ministry.pk)],
        },
    )
    matter = Matter.objects.get(title="Pakendiseaduse muutmise eelnõu")
    assert list(matter.source_organisations.all()) == [ministry]
    assert matter.addressee_organisation is None


# ---------------------------------------------------------------------------
# 2 — siseriiklik or ELiga seotud, readable from the type and written by nobody
# ---------------------------------------------------------------------------


def test_the_two_groups_cover_the_offered_vocabulary_and_nothing_else():
    """The distinction the lawyers kept, as a property of the vocabulary.

    A Matter carries its `Õigusakt` types and each offered type belongs to one
    of the two groups, so *siseriiklik or ELiga seotud* is answerable from
    stored data without anybody being asked a second time. A retired
    version-1.0 row is in neither, which is the honest answer:
    `Konsultatsioon` may be either and `Eelnõu` says nothing.
    """
    offered = {item.key for item in LegalInstrumentType.objects.filter(is_active=True)}
    assert DOMESTIC_LEGAL_INSTRUMENT_KEYS | EU_LEGAL_INSTRUMENT_KEYS == offered
    assert DOMESTIC_LEGAL_INSTRUMENT_KEYS.isdisjoint(EU_LEGAL_INSTRUMENT_KEYS)

    retired = {item.key for item in LegalInstrumentType.objects.filter(is_active=False)}
    assert retired.isdisjoint(DOMESTIC_LEGAL_INSTRUMENT_KEYS | EU_LEGAL_INSTRUMENT_KEYS)


def test_creating_a_matter_writes_no_menetlusliik_at_all(signed_in, ministry):
    """Scenario A. The page asks Saatja, Valdkond, Hetkeseis and Õigusakt.

    `Menetlusliik` is left as nobody answered it. Deriving `DOMESTIC` from
    `Seadus` would be reducing a seven-value classification to a domestic/EU
    boolean, and it would be wrong about exactly the files the distinction
    exists for: a `Seadus` transposing a directive is a domestic instrument on a
    `NATIONAL_TRANSPOSITION` track (docs/adr/0090 §4).
    """
    signed_in.post(
        CREATE,
        {
            "title": "Pakendiseaduse muutmise eelnõu",
            "source_organisations": [str(ministry.pk)],
            "stage": str(stage("consultation").pk),
            "legal_instruments": [str(instrument("seadus").pk)],
        },
    )
    matter = Matter.objects.get(title="Pakendiseaduse muutmise eelnõu")

    assert matter.track == ""
    assert matter.stage is not None and matter.stage.key == "consultation"
    assert [item.key for item in matter.legal_instruments.all()] == ["seadus"]
    assert list(matter.source_organisations.all()) == [ministry]


def test_an_eu_matter_is_recognisable_without_a_second_question(signed_in):
    """Scenario B. The EU-ness is on the record, in the type, and nowhere guessed."""
    signed_in.post(
        CREATE,
        {
            "title": "Ehitustoodete direktiivi ettepanek",
            "stage": str(stage("eu_procedure").pk),
            "legal_instruments": [str(instrument("direktiiv").pk)],
        },
    )
    matter = Matter.objects.get(title="Ehitustoodete direktiivi ettepanek")

    assert matter.track == ""
    chosen = {item.key for item in matter.legal_instruments.all()}
    assert chosen <= EU_LEGAL_INSTRUMENT_KEYS
    assert matter.stage is not None and matter.stage.key == "eu_procedure"


def test_nothing_anywhere_infers_a_track_from_an_instrument(signed_in):
    """The refusal, over the whole vocabulary rather than over an example.

    Every offered type, one Matter each, and not one of them arrives carrying a
    `Menetlusliik` — least of all `NATIONAL_TRANSPOSITION`. The one exception
    since 2026-10-12 is the owner's: «Koja ettepanek või pöördumine» is the
    Chamber's own initiative and is filed as `Koja algatus` (docs/adr/0151
    amendment, narrowing docs/adr/0090 §4 for this instrument only).
    """
    for item in LegalInstrumentType.objects.filter(is_active=True):
        title = f"Ainult õigusakt {item.key}"
        payload = {"title": title, "legal_instruments": [str(item.pk)]}
        if item.key in OTHER_LEGAL_INSTRUMENT_KEYS:
            # The two escape hatches refuse a save without the text beside
            # them, so the POST has to be one the form accepts — otherwise
            # this would assert that a *refused* save writes no track.
            payload["legal_instrument_other"] = "Mõni muu dokument"
        signed_in.post(CREATE, payload)
        matter = Matter.objects.filter(title=title).first()
        assert matter is not None, item.key
        expected = Track.KODA_INITIATIVE if item.key == "koja-ettepanek" else ""
        assert matter.track == expected, f"{item.key} wrote {matter.track!r}"


def test_menetlusliik_is_answered_beside_the_instrument_not_derived_from_it(signed_in):
    """A `Seadus` on an `ELi õiguse ülevõtmine` track: the two answers are
    independent, and the chip is what is stored (docs/adr/0254 §3)."""
    signed_in.post(
        CREATE,
        {
            "title": "Seadus ja võltsitud menetlusliik",
            "track": Track.NATIONAL_TRANSPOSITION,
            "legal_instruments": [str(instrument("seadus").pk)],
        },
    )
    assert (
        Matter.objects.get(title="Seadus ja võltsitud menetlusliik").track
        == Track.NATIONAL_TRANSPOSITION
    )


def test_menetlusliik_is_stored_and_no_longer_asked(signed_in, specialist):
    """The column keeps every value; the ordinary Teema UI stopped asking.

    This drove `update_field` on `track` and then read the vocabulary back off
    `MatterEditForm`. Neither exists now: `Menetlusliik` left the Teema forms
    and the rail with `Sildid` and the Matter-level `Kellele`, and the endpoint
    went with the control rather than being left reachable behind no button
    (docs/adr/0097 §3).

    What has to stay true is that the *data* is untouched — the importers, the
    register refresh and the cutover all still write it — and that the
    withdrawal is a withdrawal rather than a hidden write path.
    """
    matter = factories.MatterFactory(
        title="Ülevõtmine, seadus", owner=specialist, track=Track.NATIONAL_TRANSPOSITION
    )
    matter.legal_instruments.set([instrument("seadus")])

    url = reverse("matters:update_field", kwargs={"pk": matter.pk, "field": "track"})
    response = signed_in.post(url, {"track": Track.EU_INITIATIVE})

    assert response.status_code == 404
    matter.refresh_from_db()
    assert matter.track == Track.NATIONAL_TRANSPOSITION
    assert [item.key for item in matter.legal_instruments.all()] == ["seadus"]
    # It is asked on `Muuda teemat` again (docs/adr/0254); the rail's inline
    # endpoint stays gone.
    assert "track" in MatterEditForm(matter=matter).fields
    # The vocabulary itself is untouched, which is what the register still
    # filters on and what the importers still write.
    assert set(Track.values)


# ---------------------------------------------------------------------------
# 3 — a historical Matter keeps everything it was carrying
# ---------------------------------------------------------------------------


@pytest.fixture
def historical(specialist, ministry):
    """Scenario C — a Matter filed under version 1.0, in every dimension.

    A retired stage, a retired legal-instrument type, a stored `track` nothing
    would derive, and an addressee.
    """
    retired_stage = stage("government")
    retired_stage.is_active = False
    retired_stage.save(update_fields=["is_active"])

    matter = factories.MatterFactory(
        title="Vana teema",
        owner=specialist,
        stage=retired_stage,
        track=Track.NATIONAL_TRANSPOSITION,
        addressee_organisation=ministry,
    )
    matter.legal_instruments.set([instrument("strateegia")])
    matter.source_organisations.set([ministry])
    return matter


def test_the_historical_matter_keeps_every_value_when_an_unrelated_field_is_edited(
    signed_in, historical
):
    url = reverse("matters:matter_edit", kwargs={"pk": historical.pk})
    response = signed_in.post(url, edit_payload(historical, title="Vana teema, parandatud"))
    assert response.status_code == 302, response.status_code
    assert response["Location"] == reverse("matters:matter_detail", kwargs={"pk": historical.pk})

    historical.refresh_from_db()
    assert historical.title == "Vana teema, parandatud"
    assert historical.stage is not None and historical.stage.key == "government"
    assert historical.track == Track.NATIONAL_TRANSPOSITION
    assert [item.key for item in historical.legal_instruments.all()] == ["strateegia"]
    assert historical.addressee_organisation is not None


def test_changing_the_oigusakt_on_an_edit_does_not_rederive_the_track(signed_in, historical):
    """The defect PR #231 fixed for `Hetkeseis`, refused for `Matter.track`.

    Deriving here would silently overwrite a classification somebody chose,
    under an edit that was about something else. `Menetlusliik` is a visible
    control on this page, so a lawyer who wants a different value sets it.
    """
    url = reverse("matters:matter_edit", kwargs={"pk": historical.pk})
    signed_in.post(
        url,
        edit_payload(historical, legal_instruments=[str(instrument("direktiiv").pk)]),
    )

    historical.refresh_from_db()
    assert [item.key for item in historical.legal_instruments.all()] == ["direktiiv"]
    assert historical.track == Track.NATIONAL_TRANSPOSITION


def test_a_historical_matter_keeps_its_menetlusliik_and_its_adressaat(historical):
    """The form stopped offering them; the record did not stop holding them.

    This asserted that `Muuda teemat` offered all three, which was the whole
    argument for keeping them on that page (docs/adr/0090 §4, §5). The owner
    withdrew it, so what is asserted now is the consequence that actually
    matters for a Matter filed under version 1.0: nothing was cleared, and a
    save of this page does not clear it either (docs/adr/0097 §3, §4).
    """
    fields = MatterEditForm(matter=historical).fields
    assert "track" in fields  # asked again (docs/adr/0254); the stored value is kept
    assert "addressee_organisation" not in fields
    assert "addressee_name" not in fields

    assert historical.track
    assert historical.addressee_organisation is not None


def test_the_edit_form_offers_back_the_retired_stage_and_the_retired_instrument(historical):
    form = MatterEditForm(matter=historical)
    offered_stages = [str(value) for value, _label in form.fields["stage"].choices]
    assert str(historical.stage.pk) in offered_stages

    offered_instruments = [str(value) for value, _label in form.fields["legal_instruments"].choices]
    assert str(instrument("strateegia").pk) in offered_instruments


def test_the_create_form_offers_neither_retired_value():
    """Retired values are historical, never a choice for new work."""
    retired_stage = stage("government")
    retired_stage.is_active = False
    retired_stage.save(update_fields=["is_active"])

    form = MatterCreateForm()
    assert str(retired_stage.pk) not in [
        str(value) for value, _label in form.fields["stage"].choices
    ]
    assert str(instrument("strateegia").pk) not in [
        str(value) for value, _label in form.fields["legal_instruments"].choices
    ]


# ---------------------------------------------------------------------------
# 4 — stage and disposition, after docs/adr/0131 §9–§10
# ---------------------------------------------------------------------------
#
# This round drew «stage is not disposition» (ADR 0032) and asserted that
# «Rohkem ei tegele» was no stage and that «Jõustunud» closed nothing. The
# owner's workflow decision of 2026-10-02 supersedes both, going forward: the
# stages below are how a lawyer ends a file, and the closure they write is
# still a `Disposition`.


def test_closing_as_monitoring_stopped_still_records_the_disposition(signed_in, specialist):
    """The disposition outlives the panel: `close_matter` still records it."""
    matter = factories.MatterFactory(title="Jälgitav teema", owner=specialist)
    close_matter(matter=matter, disposition=Disposition.MONITORING_STOPPED, actor=specialist)

    matter.refresh_from_db()
    assert matter.disposition == Disposition.MONITORING_STOPPED
    assert matter.is_open is False


def test_the_stage_control_offers_rohkem_ei_tegele_as_a_stage(signed_in):
    """Vocabulary 3.0: eleven reviewed stages on `Uus teema`, the last «Rohkem ei tegele»."""
    page = signed_in.get(CREATE).content.decode()
    assert "Rohkem ei tegele" in page

    offered = [str(label) for _value, label in MatterCreateForm().fields["stage"].choices]
    assert offered[-1] == "Rohkem ei tegele"
    assert "Koda ei tegele edasi" not in offered
    # Django's named blank option, then the eleven reviewed stages.
    assert len(offered) == 12
    assert StageVocabulary.objects.filter(key="monitoring_stopped").exists()


def test_choosing_joustunud_on_uus_teema_files_the_teema_closed(signed_in, ministry):
    """Scenario E, as decided on 2026-10-02: «Jõustunud» ends the file."""
    signed_in.post(
        CREATE,
        {
            "title": "Jõustunud seadus",
            "source_organisations": [str(ministry.pk)],
            "stage": str(stage("in_force").pk),
            "legal_instruments": [str(instrument("seadus").pk)],
        },
    )
    matter = Matter.objects.get(title="Jõustunud seadus")

    assert matter.stage is not None and matter.stage.key == "in_force"
    assert matter.is_open is False
    assert matter.disposition == Disposition.COMPLETED


def test_choosing_joustumise_ootel_keeps_the_teema_open(signed_in, ministry):
    signed_in.post(
        CREATE,
        {
            "title": "Jõustumise ootel seadus",
            "source_organisations": [str(ministry.pk)],
            "stage": str(stage("awaiting_entry").pk),
            "legal_instruments": [str(instrument("seadus").pk)],
        },
    )
    matter = Matter.objects.get(title="Jõustumise ootel seadus")

    assert matter.is_open is True
    assert matter.disposition == ""


# ---------------------------------------------------------------------------
# 5 — one word for one fact
# ---------------------------------------------------------------------------


def test_the_teema_rail_answers_the_sender_question_once(signed_in, specialist, ministry):
    """Scenario F. `Kellelt` is gone; the fact and its control are not."""
    matter = factories.MatterFactory(title="Saatjaga teema", owner=specialist)
    matter.source_organisations.set([ministry])

    page = signed_in.get(
        reverse("matters:matter_detail", kwargs={"pk": matter.pk})
    ).content.decode()
    rail = page[page.index('id="teema-andmed"') :]
    rail = rail[: rail.index("</aside>")]

    assert ">Kellelt<" not in rail
    assert ">Saatja<" in rail
    # The fact itself, and the control that edits it, are untouched.
    assert ministry.name in rail
    assert "field='source_organisations'" in rail or "source_organisations" in rail
    # And `Kellele` is not a row at all any more — which is the strongest form
    # of «the two are never merged» this rail can take (docs/adr/0097 §4).
    assert ">Kellele<" not in rail


def test_the_edit_form_calls_the_sender_saatja():
    assert MatterEditForm().fields["source_organisations"].label == "Saatja"
    assert MatterCreateForm().fields["source_organisations"].label == "Saatja"


# ---------------------------------------------------------------------------
# 6 — the `Muu` rows, and what they do not signal
# ---------------------------------------------------------------------------


def test_either_reviewed_muu_requires_the_text_beside_it(signed_in):
    response = signed_in.post(
        CREATE,
        {
            "title": "Muu ilma tekstita",
            "legal_instruments": [str(instrument("muu-siseriiklik").pk)],
        },
    )
    assert response.status_code == 400
    assert not Matter.objects.filter(title="Muu ilma tekstita").exists()


def test_the_reviewed_muu_rows_keep_the_free_text(signed_in):
    signed_in.post(
        CREATE,
        {
            "title": "Muu ELi dokument",
            "legal_instruments": [str(instrument("muu-eli-dokument").pk)],
            "legal_instrument_other": "Roheline raamat",
        },
    )
    matter = Matter.objects.get(title="Muu ELi dokument")
    assert matter.legal_instrument_other == "Roheline raamat"
    # Its group is readable from the type; the column stays unanswered.
    assert {item.key for item in matter.legal_instruments.all()} <= EU_LEGAL_INSTRUMENT_KEYS
    assert matter.track == ""


def test_unticking_the_muu_row_clears_the_text(signed_in):
    signed_in.post(
        CREATE,
        {
            "title": "Seadus, mitte muu",
            "legal_instruments": [str(instrument("seadus").pk)],
            "legal_instrument_other": "midagi muud",
        },
    )
    assert Matter.objects.get(title="Seadus, mitte muu").legal_instrument_other == ""


def test_all_three_muu_rows_reveal_the_same_box():
    """Version 1.0's `Muu` included, because Matters filed before this hold it."""
    form = MatterCreateForm()
    offered = {str(item.pk) for item in form.fields["legal_instruments"].queryset}
    values = set(form.other_instrument_values)
    assert values == {
        str(instrument("muu-siseriiklik").pk),
        str(instrument("muu-eli-dokument").pk),
    }
    assert values <= offered

    matter = factories.MatterFactory(title="Vana muu")
    matter.legal_instruments.set([instrument("muu")])
    edit = MatterEditForm(matter=matter)
    assert str(instrument("muu").pk) in edit.other_instrument_values


def test_a_shared_muu_is_not_a_similarity_signal(specialist, ministry):
    """Two files that both failed to fit the list have agreed about nothing."""
    from app.related_materials.engine import build_profile

    matter = factories.MatterFactory(title="Esimene muu", owner=specialist)
    matter.legal_instruments.set([instrument("muu-siseriiklik")])
    profile = build_profile(matter)
    assert profile.instrument_names == {}
