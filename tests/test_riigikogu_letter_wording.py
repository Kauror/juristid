"""What a letter says about the bill is not taken for what it asks of koda (ADR 0225 §5)."""

from __future__ import annotations

import datetime as dt

import pytest

from app.riigikogu import deadlines
from app.riigikogu.enums import DeadlineKind, ExtractionStatus

SENT = dt.date(2026, 11, 10)
ASKED = "Palume Teie arvamust hiljemalt 24.11.2026."


def _read(text: str) -> tuple[dt.date | None, str, bool]:
    found = deadlines.extract(text, letter_date=SENT)
    due = found.date_of(DeadlineKind.OPINION_REQUEST)
    return (due.day if due else None), found.status, found.cancelled


@pytest.mark.parametrize(
    "about_the_bill",
    [
        "Eelnõuga pikendatakse maksusoodustuse tähtaega 1. jaanuarini 2027.",
        "Maksusoodustuse kohaldamise tähtaega pikendatakse 1. jaanuarini 2027.",
        "Eelnõu kohaselt pikendatakse kohustuse täitmise tähtaega, mis lõpeb 1. jaanuaril 2027.",
    ],
)
def test_a_date_the_bill_extends_is_not_kodas_deadline(about_the_bill):
    for text in (f"{about_the_bill} {ASKED}", f"{ASKED} {about_the_bill}"):
        assert _read(text) == (dt.date(2026, 11, 24), ExtractionStatus.FOUND, False)
    assert _read(about_the_bill)[0] is None


@pytest.mark.parametrize(
    "text",
    [
        "Pikendame varasemat tähtaega 28. novembrini.",
        "Tähtaega pikendatakse 28. novembrini.",
        "Arvamuse esitamise tähtaega on pikendatud 28. novembrini.",
        f"{ASKED} Uus tähtaeg on 28.11.2026.",
    ],
)
def test_the_letters_own_extension_is_still_one(text):
    assert _read(text)[0] == dt.date(2026, 11, 28)


@pytest.mark.parametrize(
    "text",
    [
        "Eelnõuga tühistatakse loa nõue, mille kohta palume arvamust hiljemalt 24.11.2026.",
        "Kuna 20.11 kavandatud istung ei toimu, ootame arvamust hiljemalt 24.11.2026.",
        f"20.11 kavandatud istung jääb ära. {ASKED}",
    ],
)
def test_a_request_that_still_stands_is_not_cancelled(text):
    day, _status, cancelled = _read(text)
    assert (day, cancelled) == (dt.date(2026, 11, 24), False)


@pytest.mark.parametrize(
    "text",
    [
        "Teatame, et 26.11 kavandatud arutelu jääb ära ja kutse tühistatakse.",
        "Kutse avaldada arvamust hiljemalt 24.11.2026 tühistatakse.",
        "Palume mitte arvestada kutset esitada arvamus hiljemalt 24.11.2026.",
    ],
)
def test_a_withdrawn_invitation_is_cancelled(text):
    assert _read(text)[2]
