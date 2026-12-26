"""A refused write is logged by its rule, without the row it quoted."""

from __future__ import annotations

import logging
import sys

from django.conf import settings

from app.core.log_format import WithoutRowsFormatter

ROW = "DETAIL:  Failing row contains (7, Salajane pealkiri\n\nteine lõik, null)."


def _written(message: str, *, chained: bool = False) -> str:
    try:
        try:
            raise ValueError(message)
        except ValueError as error:
            if chained:
                raise RuntimeError(str(error)) from error
            raise
    except Exception:
        record = logging.LogRecord("x", logging.ERROR, "f", 1, "salvestus", None, sys.exc_info())
    return WithoutRowsFormatter("%(levelname)s %(message)s").format(record)


def test_the_row_is_left_out_and_the_rule_stays():
    rule = 'new row for relation "t" violates check constraint "nimi_olemas"'
    for chained in (False, True):
        text = _written(f"{rule}\n{ROW}", chained=chained)
        assert "nimi_olemas" in text and "ERROR salvestus" in text
        assert "pealkiri" not in text and "teine lõik" not in text
        assert not chained or "RuntimeError" in text


def test_an_ordinary_line_is_untouched():
    record = logging.LogRecord("x", logging.INFO, "f", 1, "tehtud %s", ("7",), None)
    assert WithoutRowsFormatter("%(message)s").format(record) == "tehtud 7"


def test_the_process_log_uses_it():
    assert settings.LOGGING["formatters"]["standard"]["()"].endswith("WithoutRowsFormatter")
