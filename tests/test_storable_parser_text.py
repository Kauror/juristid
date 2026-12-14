"""Parser text is made storable before it leaves the parser (14.12.2026).

Six PDFs crashed the parser child (a lone UTF-16 surrogate in their text cannot
be written as UTF-8) and three failed to save (PostgreSQL refuses NUL).
"""

from __future__ import annotations

import json

from app.documents.enums import DerivativeKind
from app.documents.extraction.base import DerivativePayload, Fragment, ParseResult, storable_text
from app.documents.extraction.isolation import encode_result

LONE = "\ud835"  # the high half of a mathematical letter, without its low half


def test_nul_is_dropped_and_a_lone_surrogate_is_replaced():
    assert storable_text("a\x00b") == "ab"
    assert storable_text(f"x{LONE}y") == "x\ufffdy"


def test_ordinary_text_is_kept_exactly():
    for text in ("", "Õigusloome § 1 – “jõustub” 😀", "rida\n\nlõik\t"):
        assert storable_text(text) == text


def test_a_fragment_and_its_label_are_storable_whatever_the_parser_gave():
    fragment = Fragment(text=f"lk 1\x00{LONE}", locator_label=f"lehekülg\x00 1{LONE}")
    assert fragment.text == "lk 1\ufffd"
    assert fragment.locator_label == "lehekülg 1\ufffd"


def test_metadata_is_storable_too():
    payload = DerivativePayload(
        kind=DerivativeKind.EXTRACTED_TEXT,
        metadata={"title": "pealkiri\x00", "authors": [f"a{LONE}"], "pages": 3},
    )
    assert payload.metadata == {"title": "pealkiri", "authors": ["a\ufffd"], "pages": 3}


def test_the_child_answer_can_be_written_as_utf8():
    result = ParseResult(
        derivatives=(
            DerivativePayload(
                kind=DerivativeKind.EXTRACTED_TEXT,
                fragments=(Fragment(text=f"tekst{LONE}\x00"),),
            ),
        )
    )
    encoded = json.dumps(encode_result(result, text_only=False), ensure_ascii=False)
    assert "\x00" not in encoded
    encoded.encode("utf-8")  # raised UnicodeEncodeError before the fix
