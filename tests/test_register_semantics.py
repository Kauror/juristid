"""What one register cell says: `VÄLJA`, `KELLELE` and the two feedback counts."""

from __future__ import annotations

import datetime as dt

import pytest

from app.legacy_import.register_semantics import (
    AddresseeCardinality,
    OpinionSentState,
    addressee_cardinality,
    opinion_sent_state,
    parse_member_count,
    split_addressees,
)


@pytest.mark.parametrize(
    ("cell", "parsed", "expected"),
    [
        ("10.03.2026", dt.date(2026, 3, 10), OpinionSentState.DATE),
        ("ei saatnud", None, OpinionSentState.NOT_SENT),
        (" Ei saatnud ", None, OpinionSentState.NOT_SENT),
        # It says the opposite about whether the work is finished.
        ("ei saatnud veel", None, OpinionSentState.RECORDED_OTHER),
        ("saadetud koos teisega", None, OpinionSentState.RECORDED_OTHER),
        ("", None, OpinionSentState.BLANK),
        (None, None, OpinionSentState.BLANK),
    ],
)
def test_valja_is_read_as_four_answers(cell, parsed, expected) -> None:
    assert opinion_sent_state(cell, parsed_date=parsed) == expected


@pytest.mark.parametrize(
    ("cell", "names", "cardinality"),
    [
        ("", (), AddresseeCardinality.BLANK),
        # Estonian ministries are called «X- ja Y-ministeerium»; `ja` separates nothing.
        (
            "Majandus- ja Näidisministeerium",
            ("Majandus- ja Näidisministeerium",),
            AddresseeCardinality.SINGLE,
        ),
        (
            "Näidisministeerium, Näidisamet ning Näidiskomisjon",
            ("Näidisministeerium", "Näidisamet", "Näidiskomisjon"),
            AddresseeCardinality.MULTIPLE,
        ),
        ("Näidisamet; Näidisamet", ("Näidisamet",), AddresseeCardinality.SINGLE),
    ],
)
def test_kellele_names_every_body_it_names(cell, names, cardinality) -> None:
    assert split_addressees(cell) == names
    assert addressee_cardinality(cell) == cardinality


@pytest.mark.parametrize(
    ("cell", "count"),
    [
        (None, None),
        ("", None),
        ("0", 0),
        (0, 0),
        ("273", 273),
        ("273.0", 273),
        ("5,0", 5),
        ("-1", None),
        ("umbes 20", None),
        ("2.5", None),
        (True, None),
    ],
)
def test_a_blank_count_is_not_a_zero(cell, count) -> None:
    assert parse_member_count(cell) == count
