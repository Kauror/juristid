"""`Muuda kulgu` open in two places: the second save keeps the first one's dates."""

from __future__ import annotations

from datetime import date
from html.parser import HTMLParser

import pytest
from django.urls import reverse

from app.matters.models import MatterTimelineStep
from app.matters.process_phases import PHASE_RIIGIKOGU, PHASE_VALITSUS
from app.taxonomy.models import LegalInstrumentType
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
