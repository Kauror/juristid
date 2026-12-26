"""What the assisted reading takes for a deadline, and how long it may think."""

from __future__ import annotations

import time
from datetime import date

import pytest

from app.legacy_import.register_next_actions import _scan_dates
from app.matters.intake_suggestions import textscan
from app.matters.intake_suggestions import vocabulary as vocab
from app.matters.intake_suggestions.types import Confidence


@pytest.mark.parametrize(
    "sentence",
    [
        "Direktiivi (EL) 2024/825 ülevõtmise tähtaeg on 27.03.2026.",
        "Liikmesriigid peavad direktiivi üle võtma hiljemalt 7. juuniks 2026.",
        "Direktiiv tuleb Eesti õigusesse üle võtta hiljemalt 27.03.2026.",
    ],
)
def test_the_day_a_directive_must_be_transposed_by_is_no_answer_date(sentence):
    (found,) = textscan.find_deadline_dates(sentence)
    assert found.strength == Confidence.LOW


@pytest.mark.parametrize(
    "sentence",
    [
        "Palume arvamust direktiivi ülevõtmise eelnõu kohta hiljemalt 18.09.2026.",
        "Ootame ettepanekuid, kuidas direktiiv üle võtta, hiljemalt 18.09.2026.",
    ],
)
def test_a_request_about_a_transposition_keeps_its_own_deadline(sentence):
    (found,) = textscan.find_deadline_dates(sentence)
    assert (found.value, found.strength) == (date(2026, 9, 18), Confidence.HIGH)


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(textscan, "_today", lambda: date(2026, 9, 1), raising=False)


@pytest.mark.parametrize("written", ["18. 09. 2026", "18.09. 2026", "18.09.26"])
def test_a_loosely_written_day_is_read(written):
    text = f"Palume esitada arvamus hiljemalt {written}."
    (found,) = textscan.find_deadline_dates(text)
    assert (found.value, found.span) == (date(2026, 9, 18), written)
    assert found.strength == Confidence.HIGH


@pytest.mark.parametrize("written", ["1.2.26.4", "31.02.26", "7.1.4.26", "12.10.26/4"])
def test_a_number_that_is_no_day_is_not_read(written):
    assert textscan.find_deadline_dates(f"Palume vastata hiljemalt punkt {written}") == []


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("18.09.98", False),
        ("10.11.12", False),
        ("31.08.24", False),
        ("01.09.24", True),
        ("01.09.31", True),
        ("02.09.31", False),
    ],
)
def test_a_two_digit_year_is_read_only_near_today(written, read):
    text = f"Palume esitada arvamus hiljemalt {written}."
    assert len(textscan.find_deadline_dates(text)) == read


def test_a_date_at_the_cut_of_a_long_line_is_not_lost():
    ask = "Palume esitada arvamus hiljemalt 18. septembril 2026 meile"
    for shift in range(0, len(ask), 3):
        text = "sõna " * 3_990
        text = text[: textscan.SCAN_CHUNK - shift - 1].rstrip().ljust(1) + " " + ask + " sõna" * 50
        assert [found.value for found in textscan.find_deadline_dates(text)] == [date(2026, 9, 18)]


def _seconds(work) -> float:
    started = time.perf_counter()
    work()
    return time.perf_counter() - started


def test_long_unbroken_text_is_read_quickly():
    word = "a" * 60_000
    line = textscan.HeadLine(text=word, block=None, start=0)
    signals = vocab.INSTRUMENT_RULES["seadus"]
    assert _seconds(lambda: textscan.count_head_signals([line], signals)) < 2
    assert _seconds(lambda: textscan.subject_title("eelnõu seadus " + "-" * 60_000 + "x")) < 2
    assert _seconds(lambda: vocab.MEIE_TEIE_REFERENCE.search("meie" + " " * 3_000 + "x")) < 2
    assert _seconds(lambda: vocab.LABELLED_REFERENCE.search("viide" + " " * 20_000 + "x")) < 2


def test_many_dates_in_one_text_are_read_quickly_and_all():
    text = "01.02.2026 " * 12_000
    assert _seconds(lambda: _scan_dates(text)) < 4
    assert len(_scan_dates(text).mentions) == 12_000
