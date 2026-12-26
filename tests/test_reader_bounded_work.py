"""Damaged files cost the reader time in proportion to their size."""

from __future__ import annotations

import time

import pytest

from app.documents.extraction import pdf, word97


def _seconds(work) -> float:
    started = time.perf_counter()
    work()
    return time.perf_counter() - started


@pytest.mark.parametrize(
    "font_map",
    [
        b"beginbfchar " * 60_000,
        b"beginbfchar beginbfrange " * 30_000,
        b"beginbfrange " + b"<0000><FFFF><1000>" * 20_000 + b" endbfrange",
    ],
    ids=["never-closed", "two-kinds", "wide-ranges"],
)
def test_a_damaged_font_map_is_read_in_one_pass(font_map) -> None:
    assert _seconds(lambda: pdf._tounicode_names(font_map)) < 5


def test_a_font_map_names_the_same_characters_as_before() -> None:
    font_map = (
        b"2 beginbfchar <01><00AD> <02><0041> endbfchar beginbfchar "
        b"1 beginbfrange <10><20><F010> endbfrange beginbfrange"
        b"<30><31>[<0042><0000>] endbfrange"
    )
    assert pdf._tounicode_names(font_map) == {0x00AD, 0xF020, 0x0000}
    assert pdf._tounicode_names(b"beginbfrange <00><05><0000> endbfrange") == frozenset()


def test_many_unfinished_fields_are_read_in_one_pass() -> None:
    text = "\x13\x14" * 100_000 + "x" * 100_000
    assert _seconds(lambda: word97._clean(text)) < 5
    assert word97._clean("a\x13I\x13J\x14k\x15L\x14b\x14c\x15d\x15e") == "abcde"
