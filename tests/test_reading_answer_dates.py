"""Answer dates without a year, and answer dates beside a word about the draft.

Missing a date costs a lawyer one field; a wrong one costs a deadline. So most
of what is pinned here is what is *not* read.
"""

from __future__ import annotations

from datetime import date

import pytest

from app.documents.enums import DocumentRole
from app.matters.intake_suggestions import textscan
from app.matters.intake_suggestions.analysis import _written_on
from app.matters.intake_suggestions.types import Confidence
from tests.intake_corpus import message, page

WRITTEN = date(2026, 9, 1)


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(textscan, "_today", lambda: date(2026, 9, 5))


def _read(sentence, written_on=WRITTEN):
    return [
        (found.value, found.strength)
        for found in textscan.find_deadline_dates(sentence, written_on=written_on)
        if found.strength != Confidence.LOW
    ]


@pytest.mark.parametrize(
    "sentence",
    [
        "Palume esitada arvamus hiljemalt 18. septembriks.",
        "Palume esitada arvamus hiljemalt 18. septembril.",
        "Palume esitada arvamus hiljemalt reedel 18. septembril.",
        "Ootame Teie tagasisidet 18. septembriks.",
        "Teie ettepanekud on oodatud hiljemalt 18. septembriks.",
        "Palume vastata hiljemalt 18.09.",
        "Palume vastata hiljemalt 18.09 kell 12.00.",
        "Kui on küsimusi, helistage, aga palume tagasisidet hiljemalt 18.09",
    ],
)
def test_a_day_without_a_year_is_offered_and_never_certain(sentence):
    assert _read(sentence) == [(date(2026, 9, 18), Confidence.MEDIUM)]


def test_the_year_is_the_letters_own():
    ask = "Palume esitada arvamus hiljemalt 15. jaanuariks."
    assert _read(ask, date(2026, 12, 20)) == [(date(2027, 1, 15), Confidence.MEDIUM)]
    assert _read(ask, date(2024, 1, 3)) == [(date(2024, 1, 15), Confidence.MEDIUM)]


def test_no_year_is_guessed():
    ask = "Palume esitada arvamus hiljemalt 18. septembriks."
    assert _read(ask, None) == []
    # The day has just passed, so it was another year's or another letter's.
    assert _read(ask, date(2026, 9, 19)) == []
    assert _read("Palume esitada arvamus hiljemalt 31. novembriks.") == []


@pytest.mark.parametrize(
    "sentence",
    [
        "Direktiiv tuleb Eesti õigusesse üle võtta hiljemalt 18. septembriks.",
        "Palume arvamust direktiivi kohta, mis tuleb üle võtta hiljemalt 18. septembriks.",
        "Palume arvamust eelnõu kohta, mis avaldatakse hiljemalt 18. septembriks.",
        "Palume arvamust eelnõu kohta mis avaldatakse hiljemalt 18. septembriks.",
        "Palume arvamust korra kohta: aruanne esitatakse iga aasta 18. septembriks.",
        "Ettevõtja esitab aruande hiljemalt 18. septembriks.",
        "Palume arvestada et aruanne esitatakse hiljemalt 18. septembriks.",
        "Palume arvamust 18. septembri koosoleku päevakorra kohta.",
        "Kohtusime 18. septembril ja palume Teie arvamust.",
        "Palume arvamust punkti 18.09 kohta.",
        "Palume vastata täna hiljemalt 18.09.",
        "Palume vastata hiljemalt kell 18.09.",
        "Palume arvamust hiljemalt 18.09 kehtima hakkava korra kohta.",
        "Palume arvamust eelnõu kohta, mis jõustub 18. septembriks.",
    ],
)
def test_another_day_without_a_year_is_not_read(sentence):
    assert _read(sentence) == []


def test_a_written_year_is_never_replaced():
    assert _read("Palume esitada arvamus hiljemalt 18. septembriks 2027.") == [
        (date(2027, 9, 18), Confidence.HIGH)
    ]
    assert _read("Palume esitada arvamus hiljemalt 2027. aasta 18. septembriks.") == [
        (date(2027, 9, 18), Confidence.HIGH)
    ]


@pytest.mark.parametrize(
    "sentence",
    [
        "Palume arvamust avaldatud eelnõu kohta hiljemalt 18.09.2026.",
        "Palume arvamust muudetud eelnõule hiljemalt 18.09.2026.",
        "Ootame ettepanekuid saadetud eelnõu kohta hiljemalt 18. septembriks 2026.",
        "Palume saata arvamus vastuseks käesolevale kirjale hiljemalt 18.09.2026.",
        "Palume tagasisidet uue redaktsiooni kohta hiljemalt 18.09.2026.",
        "Vastuseks Teie 04.09.2026 kirjale palume arvamust hiljemalt 18.09.2026.",
    ],
)
def test_a_word_about_the_draft_does_not_take_the_answer_date_away(sentence):
    assert _read(sentence) == [(date(2026, 9, 18), Confidence.HIGH)]


@pytest.mark.parametrize(
    "sentence",
    [
        "Palume arvamust eelnõu kohta mis avaldatakse hiljemalt 18.09.2026.",
        "Palume arvamust eelnõu kohta, mis peab olema kinnitatud hiljemalt 18.09.2026.",
        "Palume arvamust eelnõu kohta mis peab olema kinnitatud hiljemalt 18.09.2026.",
        "Palume arvamust 18.09.2026 avaldatud eelnõu kohta.",
        "Palume arvamust hiljemalt 18.09.2026 avaldatud eelnõu kohta.",
        "Palume arvamust direktiivi kohta mille ülevõtmise tähtaeg on 18.09.2026.",
        "Palume arvamust muudetud direktiivi kohta, mis tuleb üle võtta hiljemalt 18.09.2026.",
        "Palume arvamust seaduse jõustumise kohta hiljemalt 18.09.2026.",
    ],
)
def test_a_date_of_something_else_is_still_not_an_answer_date(sentence):
    assert _read(sentence) == []


def test_the_day_a_letter_was_written():
    header = "Näidisministeerium\nTeie 28.08.2026 nr 1-7/26\nMeie 01.09.2026 nr 2-1/9\n\nEelnõu"
    assert textscan.find_written_on(header) == date(2026, 9, 1)
    assert textscan.find_written_on("Tallinn, 02.09.2026\n\nLugupeetud partnerid") == date(
        2026, 9, 2
    )
    assert textscan.find_written_on("Tallinn, 02.10.2026\n\nLugupeetud partnerid") is None
    assert textscan.find_written_on("Seadus jõustub 01.07.2026.") is None
    assert textscan.find_written_on("Palume vastata hiljemalt 04.09.2026.") is None


def test_a_message_was_written_when_it_was_sent():
    mail = message(subject="Eelnõu", from_name="Mari", from_email="m@naidis.invalid", body="Tere")
    assert _written_on(mail) == date(2026, 9, 5)
    letter = page("Tallinn, 02.09.2026\n\nTere", "kiri.pdf")
    assert letter.role != DocumentRole.ORIGINAL_EMAIL
    assert _written_on(letter) == date(2026, 9, 2)
