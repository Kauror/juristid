"""The rail's «Viga Lovable'is»: what Lovable has wrong, while it still has it.

Synthetic Teemad only: the real list is a host file, not repository data.
"""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse

from app.legacy_import.audit_corrections import apply
from app.legacy_import.lovable_errors import error_lines
from app.legacy_import.lovable_sync_models import LovableFieldError
from app.taxonomy.models import LegalInstrumentType
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture
def matter(specialist):
    return factories.MatterFactory(
        reference_year=2014,
        reference_number=85,
        title="Näidisseaduse muutmime ja selle määru",
        received_date=datetime.date(2014, 3, 9),
        owner=specialist,
    )


def _row(field, wrong, right):
    return {"teema": "2014_85", "field": field, "wrong": wrong, "right": right}


def _note(actor, *rows):
    return apply({"lovable_errors": list(rows)}, actor=actor, write=True)


def test_the_rail_says_what_is_wrong_and_what_is_right(client, matter, specialist):
    report = _note(
        specialist,
        _row("title", "muutmime", "muutmine"),
        _row("received", "2014-03-09", "2014-02-07"),
    )
    assert report.refused == [] and len(report.lovable_errors) == 2

    client.force_login(specialist)
    page = client.get(reverse("matters:matter_detail", args=[matter.pk])).content.decode()
    note = page.split('class="railerror">')[1].split("</p>")[0]
    assert "pealkirjas «muutmime», õige «muutmine»" in note
    assert "saabus 9.3.2014, õige 7.2.2014" in note
    # The value itself stays as Lovable sent it.
    matter.refresh_from_db()
    assert "muutmime" in matter.title and matter.received_date == datetime.date(2014, 3, 9)


def test_a_teema_without_an_error_says_nothing(client, matter, specialist):
    client.force_login(specialist)
    page = client.get(reverse("matters:matter_detail", args=[matter.pk])).content.decode()
    assert "railerror" not in page


def test_a_title_error_is_a_whole_word(matter, specialist):
    _note(specialist, _row("title", "määru", "määrus"))
    assert error_lines(matter) == ["pealkirjas «määru», õige «määrus»"]
    matter.title = "Näidisseaduse muutmine ja selle määrus"
    assert error_lines(matter) == []


def test_the_note_ends_when_lovable_corrects_the_date(matter, specialist):
    _note(specialist, _row("received", "2014-03-09", "2014-02-07"))
    matter.received_date = datetime.date(2014, 2, 7)
    assert error_lines(matter) == []
    matter.received_date = None
    assert error_lines(matter) == []


def test_the_instrument_note_follows_the_instrument(matter, specialist):
    wrong, right = LegalInstrumentType.objects.order_by("sort_order", "pk")[:2]
    matter.legal_instruments.set([wrong])
    _note(specialist, _row("legal_act", wrong.label_et, right.label_et))
    assert error_lines(matter) == [f"õigusakt «{wrong.label_et}», õige «{right.label_et}»"]
    matter.legal_instruments.set([right])
    assert error_lines(matter) == []


@pytest.mark.parametrize(
    ("row", "said"),
    [
        (_row("title", "muutmise", "muutmine"), "ei ole praegu väärtust"),
        (_row("title", "muutmime", ""), "peavad olema antud"),
        (_row("title", "muutmime", "muutmime"), "peavad olema antud"),
        (_row("owner", "muutmime", "muutmine"), "field peab olema"),
        (_row("received", "9.3.2014", "2014-02-07"), "Vigane kuupäev"),
    ],
)
def test_a_row_that_is_not_an_error_now_is_refused(matter, specialist, row, said):
    report = _note(specialist, row)
    assert len(report.refused) == 1 and said in report.refused[0]
    assert not LovableFieldError.objects.exists()


def test_the_same_list_twice_keeps_one_note(matter, specialist):
    _note(specialist, _row("title", "muutmime", "muutmise"))
    _note(specialist, _row("title", "muutmime", "muutmine"))
    assert [error.right for error in LovableFieldError.objects.all()] == ["muutmine"]
