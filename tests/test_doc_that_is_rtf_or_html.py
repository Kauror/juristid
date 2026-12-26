"""A `.doc` that is really RTF or a web page is read as what it is."""

from __future__ import annotations

import pytest

from app.documents.extraction.base import SourceFile
from app.documents.extraction.errors import ExtractionFailed
from app.documents.extraction.word97 import Word97Parser


def _payload(content: bytes):
    source = SourceFile(content=content, filename="kiri.doc", mime_type="application/msword")
    return Word97Parser().parse(source).derivatives[0]


def _text(content: bytes) -> str:
    return "\n".join(fragment.text for fragment in _payload(content).fragments)


RTF = (
    rb"{\rtf1\ansi\ansicpg1252\uc1{\fonttbl{\f0\fnil\fcharset186 Times;}{\f1\fcharset204 Arial;}}"
    rb"{\colortbl;\red0\green0\blue0;}{\stylesheet{\s1 Pealkiri;}}{\info{\author Keegi}}"
    rb"\pard\f0 T\'e4htaeg on \b kolm\b0  kuud: \'f0okolaad.\par" + b"\r\n"
    rb"\u352?ablon \{sulgudes\} \u-10179?\u-8704?\line j\'e4rgmine\par"
    rb"{\f1 \'cf\'f0\'e8\'e2\'e5\'f2}\par"
    rb'{\field{\*\fldinst HYPERLINK "http://naidis.invalid"}{\fldrslt Lingi tekst}}\par'
    rb"{\deleted kustutatud }j\'e4\'e4b{\pict\wmetafile8 0102ff}{\*\generator Word;}"
    rb"{\shp{\*\shpinst\shpleft0{\sp{\sn nimi}{\sv 1}}{\shptxt Kasti tekst\par}}}\par}"
)


def test_rtf_is_read_without_its_machinery() -> None:
    assert _text(RTF).splitlines() == [
        "Tähtaeg on kolm kuud: šokolaad.",
        "Šablon {sulgudes} \U0001f600",
        "järgmine",
        "Привет",
        "Lingi tekst",
        "jääbKasti tekst",
    ]
    assert _payload(RTF).metadata["format"] == "RTF"


def test_rtf_counts_towards_the_character_limit(settings) -> None:
    settings.EXTRACTION_MAX_CHARACTERS = 50
    with pytest.raises(ExtractionFailed) as refused:
        _text(RTF)
    assert refused.value.code == "character_limit"


@pytest.mark.parametrize(
    ("declared", "encoding"), [("windows-1257", "cp1257"), ("utf-8", "utf-8"), ("", "utf-8")]
)
def test_a_web_page_is_read_as_its_text(declared, encoding) -> None:
    meta = f'<meta http-equiv="Content-Type" content="text/html; charset={declared}">'
    page = (
        f'<html xmlns:w="urn:x"><head>{meta if declared else ""}<style>p {{color: red}}</style>'
        "</head><body><p>Šokolaadi žürii</p><script>x()</script></body></html>"
    )
    text = _text(page.encode(encoding))
    assert "Šokolaadi žürii" in text
    assert "color" not in text and "x()" not in text


def test_an_unknown_file_is_still_refused() -> None:
    with pytest.raises(ExtractionFailed) as refused:
        _text(b"midagi muud")
    assert refused.value.code == "invalid_container"
