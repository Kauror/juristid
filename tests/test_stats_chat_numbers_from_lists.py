"""A count in «Küsi»'s sentence is not vouched for by the dates and ids of a long list."""

from __future__ import annotations

import pytest

from app.stats_chat import answer

QUESTION = "Mitu arvamust saatsime 2026. aastal välja?"
RESULT = {
    "summary": {"sent": 40},
    "opinions": [
        {
            "id": f"3f{day:02d}ab{day}-77c1-4{day:02d}7-9a55-12{day:02d}5e6f7a8b",
            "sent_on": f"2026-10-{day:02d}",
            "teema": "Töölepingu seaduse muutmine",
            "reference": f"2026_{100 + day}",
            "url": f"https://example.test/teemad/{day}/",
        }
        for day in range(2, 32)
    ],
}


def _known(result=RESULT):
    return answer.known_numbers([result], QUESTION, "2026-12-26")


@pytest.mark.parametrize("count", ["17", "7", "12", "10"])
def test_a_count_only_a_date_or_an_id_holds_is_marked(count):
    assert answer.unverified_numbers(f"Saatsime {count} arvamust.", _known()) == [count]


@pytest.mark.parametrize(
    "sentence",
    [
        "Saatsime 2026. aastal 40 arvamust.",
        "Viimane läks välja 31.10.2026.",
        "Ajavahemikus 5.10.–31.10.2026 saatsime 40 arvamust.",
        "Ajavahemikus 5.–31. oktoobrini 2026 saatsime 40 arvamust.",
        "Ajavahemikus 5. kuni 31. oktoober 2026 saatsime 40 arvamust.",
        "Between 5 and 31 October 2026 we sent 40.",
        "Vahemikus 1.10–31.10.2026 oli neid 40.",
        "The last one went out on 31 October 2026.",
        "The last one went out on October 31, 2026.",
        "Oktoobris (10.2026) saatsime 40 arvamust.",
        "Viimane oli Teema 2026_131.",
        # The rows of a whole list may be counted.
        "Tabelis on 30 arvamust.",
    ],
)
def test_a_known_date_a_reference_and_a_real_count_pass(sentence):
    assert answer.unverified_numbers(sentence, _known()) == []


def test_a_date_no_result_holds_is_marked():
    one = _known({"opinions": [{"sent_on": "2026-10-09"}]})
    assert answer.unverified_numbers("Viimane läks välja 9.10.2026.", one) == []
    assert answer.unverified_numbers("Viimane läks välja 31.8.2026.", one)


def test_the_rows_of_a_part_of_a_list_are_no_count():
    part = {**RESULT, "has_more": True}
    assert answer.unverified_numbers("Saatsime 30 arvamust.", _known(part)) == ["30"]


def test_a_numbers_own_text_still_counts():
    known = answer.known_numbers({"note": "Kokku 12 teemat, neist 81,5% õigel ajal."})
    assert answer.unverified_numbers("12 teemat, 81,5%", known) == []


def test_a_date_after_a_label_is_not_read_as_its_count():
    rows = [
        {"name": "Kliimaministeerium", "sent": 21, "last": "2026-10-08"},
        {"name": "Rahandusministeerium", "sent": 18, "last": "2026-10-09"},
    ]
    said = "Kliimaministeerium 8.10.2026 ja Rahandusministeerium 9.10.2026"
    assert answer.mislabelled_numbers(said, [rows]) == []
    assert answer.mislabelled_numbers("Kliimaministeerium 18", [rows]) == [
        "18 (Kliimaministeerium)"
    ]


def test_a_readers_own_code_is_no_rows_name():
    """Trial, 27.12.2026: a right 251 was marked, because one trend's code is «koda»."""
    result = {"figures": {"opinions_sent": 251}, "trends": [{"trend": "koda", "rows": []}]}
    assert answer.mislabelled_numbers("Tänavu saatis koda 251 arvamust.", [result]) == []
