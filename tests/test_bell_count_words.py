"""The bell's number in words agrees with it."""

from __future__ import annotations

import pytest
from django.template.loader import render_to_string


@pytest.mark.parametrize(
    ("count", "words"), [(1, ": 1 teavitus<"), (2, ": 2 teavitust<"), (11, ": 11 teavitust<")]
)
def test_the_bell_says_its_number_in_the_right_form(count, words):
    assert words in render_to_string("notifications/_bell_count.html", {"count": count})


def test_an_empty_bell_says_nothing():
    assert "teavitus" not in render_to_string("notifications/_bell_count.html", {"count": 0})
