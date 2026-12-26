"""Contact details leave a text before it is sent, however it is written and however long."""

from __future__ import annotations

import time

import pytest

from app.ai_helpers import koda_said


@pytest.mark.parametrize(
    "number",
    [
        "(+372) 604 0060",
        "tel (+372) 604 0060",
        "tel: +372 604 0060",
        "+372 5123 4567",
        "mob 512 3456",
        "mob. 5123 4567",
        "Mobiil: 512 34567",
        "5123 4567",
        "51234567",
    ],
)
def test_a_phone_number_is_removed_whole(number):
    assert koda_said.scrub(f"Kontakt: {number}, Tallinn") == "Kontakt: [telefon], Tallinn"


@pytest.mark.parametrize(
    "text",
    [
        "Summa 500 000 eurot",
        "Summa 5 000 000 eurot",
        "aastatel 2026 2027",
        "RT I 2023, 12",
        "12 5123 4567",
        "mobiilne töökoht 2026",
    ],
)
def test_sums_and_years_stay(text):
    assert koda_said.scrub(text) == text


def test_addresses_of_any_length_are_removed():
    long = "a" * 200
    text = f"Kiri: mari.maasikas+koda@naide.ee, <{long}@naide.co.ee>"
    assert koda_said.scrub(text) == "Kiri: [e-post], <[e-post]>"


@pytest.mark.parametrize("text", ["a" * 60_000, "a." * 30_000, "tel" + " " * 60_000 + "x"])
def test_a_long_unbroken_text_is_read_quickly(text):
    began = time.perf_counter()
    assert koda_said.scrub(text) == text
    assert time.perf_counter() - began < 10
