"""`Muuda kulgu` open in two places: the second save keeps the first one's dates."""

from __future__ import annotations

from datetime import date
from html.parser import HTMLParser

import pytest
from django.urls import reverse

from app.matters.closure_services import change_stage
from app.matters.models import MatterTimelineStep
from app.matters.process_phases import PHASE_KOOSKOLASTUS, PHASE_RIIGIKOGU, PHASE_VALITSUS
from app.taxonomy.models import LegalInstrumentType
from app.workflow.models import StageVocabulary
from tests import factories

pytestmark = pytest.mark.django_db


class _Fields(HTMLParser):
    """What a browser would post from the panel, untouched."""

    def __init__(self) -> None:
        super().__init__()
        self.data: dict[str, str] = {}
        self._select = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "select":
            self._select = a.get("name", "")
            self.data.setdefault(self._select, "")
        elif tag == "option" and "selected" in a and self._select:
            self.data[self._select] = a.get("value", "")
        elif tag == "input" and a.get("name") and "disabled" not in a:
            if a.get("type") in ("checkbox", "radio"):
                if "checked" in a:
                    self.data[a["name"]] = a.get("value", "on")
            else:
                self.data[a["name"]] = a.get("value") or ""


def _posted(html: str) -> dict[str, str]:
    parser = _Fields()
    parser.feed(html)
    parser.data.pop("csrfmiddlewaretoken", None)
    return parser.data


@pytest.fixture
def matter(specialist):
    matter = factories.MatterFactory(owner=specialist, track="")
    matter.legal_instruments.add(LegalInstrumentType.objects.get(key="seadus"))
    return matter


def _url(matter) -> str:
    return reverse("matters:timeline_steps", kwargs={"pk": matter.pk})


def _open(client, matter) -> dict[str, str]:
    return _posted(client.get(_url(matter), headers={"HX-Request": "true"}).content.decode())


def _dates(matter) -> dict[str, date]:
    return {
        row.phase_key: row.occurs_on
        for row in MatterTimelineStep.objects.filter(matter=matter).exclude(phase_key="")
    }


def test_the_second_save_keeps_a_date_this_person_never_touched(signed_in, matter):
    first, second = _open(signed_in, matter), _open(signed_in, matter)
    signed_in.post(_url(matter), {**first, f"{PHASE_RIIGIKOGU}__date": "01.03.2027"})

    refused = signed_in.post(_url(matter), {**second, f"{PHASE_VALITSUS}__date": "01.02.2027"})
    assert refused.status_code == 409
    assert _dates(matter) == {PHASE_RIIGIKOGU: date(2027, 3, 1)}

    saved = signed_in.post(_url(matter), _posted(refused.content.decode()))
    assert saved.status_code == 200
    assert _dates(matter) == {
        PHASE_RIIGIKOGU: date(2027, 3, 1),
        PHASE_VALITSUS: date(2027, 2, 1),
    }


def test_a_date_both_changed_is_shown_beside_the_box(signed_in, matter):
    first, second = _open(signed_in, matter), _open(signed_in, matter)
    signed_in.post(_url(matter), {**first, f"{PHASE_RIIGIKOGU}__date": "17.03.2027"})

    refused = signed_in.post(_url(matter), {**second, f"{PHASE_RIIGIKOGU}__date": "05.04.2027"})
    page = refused.content.decode()

    assert refused.status_code == 409
    assert _posted(page)[f"{PHASE_RIIGIKOGU}__date"].endswith("4.2027")
    assert "Eeldatav: 17.3.2027" in page


def test_a_step_somebody_else_added_and_dated_survives(signed_in, matter):
    first, second = _open(signed_in, matter), _open(signed_in, matter)
    signed_in.post(
        _url(matter), {**first, "uus__title": "Komisjoni istung", "uus_date": "10.03.2027"}
    )

    refused = signed_in.post(_url(matter), {**second, "uus__title": "Teine ring"})
    assert refused.status_code == 409
    saved = signed_in.post(_url(matter), _posted(refused.content.decode()))

    assert saved.status_code == 200
    steps = MatterTimelineStep.objects.filter(matter=matter, phase_key="")
    assert {(row.title, row.occurs_on) for row in steps} == {
        ("Komisjoni istung", date(2027, 3, 10)),
        ("Teine ring", None),
    }


@pytest.fixture
def step(signed_in, matter, specialist):
    change_stage(
        matter=matter, stage=StageVocabulary.objects.get(key="consultation"), actor=specialist
    )
    signed_in.post(
        _url(matter),
        {
            **_open(signed_in, matter),
            f"{PHASE_KOOSKOLASTUS}__date": "01.02.2027",
            f"{PHASE_VALITSUS}__date": "01.03.2027",
            f"{PHASE_RIIGIKOGU}__date": "01.04.2027",
            "uus__title": "Komisjoni istung",
            "uus_date": "10.03.2027",
            "uus__after": PHASE_VALITSUS,
        },
    )
    return MatterTimelineStep.objects.get(matter=matter, phase_key="")


@pytest.mark.parametrize(
    ("part", "theirs", "mine", "shown"),
    [
        ("_date", "11.03.2027", "12.03.2027", "Eeldatav: 11.3.2027"),
        ("_date", "", "12.03.2027", "Eeldatav: —"),
        ("__title", "Kolleegi nimetus", "Minu nimetus", "Nimetus: Kolleegi nimetus"),
        ("__after", PHASE_RIIGIKOGU, PHASE_KOOSKOLASTUS, "Asukoht: Pärast: Riigikogus 1.4.2027"),
    ],
)
def test_an_added_steps_answer_both_changed_is_shown(
    signed_in, matter, step, part, theirs, mine, shown
):
    name = f"samm{step.pk.hex}{part}"
    first, second = _open(signed_in, matter), _open(signed_in, matter)
    assert signed_in.post(_url(matter), {**first, name: theirs}).status_code == 200

    refused = signed_in.post(_url(matter), {**second, name: mine})
    page = refused.content.decode()

    assert refused.status_code == 409
    assert _posted(page)[name].replace(".03.", ".3.") == mine.replace(".03.", ".3.")
    assert f">{shown}<" in page


def test_a_step_a_colleague_just_renamed_is_not_removed_unseen(signed_in, matter, step):
    prefix = f"samm{step.pk.hex}"
    first, second = _open(signed_in, matter), _open(signed_in, matter)
    signed_in.post(_url(matter), {**first, f"{prefix}__title": "Kolleegi nimetus"})

    refused = signed_in.post(_url(matter), {**second, f"{prefix}__remove": "on"})
    page = refused.content.decode()
    assert ">Nimetus: Kolleegi nimetus<" in page

    assert signed_in.post(_url(matter), _posted(page)).status_code == 200
    step.refresh_from_db()
    assert step.title == "Kolleegi nimetus"

    # Asked again on the page that shows it, the removal goes through.
    again = {**_open(signed_in, matter), f"{prefix}__remove": "on"}
    assert signed_in.post(_url(matter), again).status_code == 200
    assert not MatterTimelineStep.objects.filter(pk=step.pk).exists()
