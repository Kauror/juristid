"""Files inside an e-mail's nested containers are taken out, once, after the others."""

from __future__ import annotations

import pytest

from app.documents.extraction.base import SourceFile
from app.documents.extraction.email_eml import EmlParser

PDF = "Content-Type: application/pdf; name=lisa.pdf\nContent-Disposition: {}; filename=lisa.pdf\n"
HEAD = "Subject: Lisa\nFrom: a@naidis.invalid\nMIME-Version: 1.0\n"


def _container(subtype: str, boundary: str, *parts: str) -> str:
    inner = "".join(f"--{boundary}\n{part}\n" for part in parts)
    return f'Content-Type: multipart/{subtype}; boundary="{boundary}"\n\n{inner}--{boundary}--\n'


def _text(kind: str, body: str) -> str:
    return f"Content-Type: text/{kind}; charset=utf-8\n\n{body}\n"


def _pdf(disposition: str = "attachment") -> str:
    return PDF.format(disposition) + "\n%PDF-1.4 sisu\n"


def _parse(message: str):
    source = SourceFile(
        content=(HEAD + message).encode(), filename="kiri.eml", mime_type="message/rfc822"
    )
    return EmlParser().parse(source)


APPLE = _container(
    "alternative",
    "a",
    _text("plain", "Tere"),
    _container("mixed", "b", _text("html", "<p>Tere</p>"), _pdf("inline"), _text("html", "<br>")),
)
MAILING_LIST = _container(
    "mixed",
    "a",
    _container("mixed", "b", _text("plain", "Tere"), _pdf()),
    _text("plain", "Listist lahkumine"),
)
SIGNED = _container(
    "signed",
    "a",
    _container("mixed", "b", _text("plain", "Tere"), _pdf()),
    "Content-Type: application/pkcs7-signature; name=smime.p7s\n"
    "Content-Disposition: attachment; filename=smime.p7s\n\nallkiri\n",
)


@pytest.mark.parametrize(
    ("message", "names"),
    [
        (APPLE, ["lisa.pdf"]),
        (MAILING_LIST, ["lisa.pdf"]),
        (SIGNED, ["smime.p7s", "lisa.pdf"]),
        (_container("mixed", "a", _text("plain", "Tere"), _pdf()), ["lisa.pdf"]),
    ],
    ids=["apple", "mailing-list", "signed", "ordinary"],
)
def test_the_file_is_taken_out(message, names) -> None:
    result = _parse(message)
    assert [part.filename for part in result.attachments] == names
    assert not any(part.inline for part in result.attachments)
    assert any("Tere" in f.text for payload in result.derivatives for f in payload.fragments)


def test_a_text_form_of_the_body_is_not_a_file() -> None:
    message = _container(
        "mixed",
        "a",
        _container(
            "alternative",
            "b",
            _text("plain", "Tere"),
            "Content-Type: text/calendar; name=kutse.ics\n\nBEGIN:VCALENDAR\n",
            _text("html", "<p>Tere</p>"),
        ),
    )
    assert _parse(message).attachments == ()


def _picture(name: str, disposition: str = "", content_id: str = "pilt1") -> str:
    shown = f"Content-Disposition: {disposition}; filename={name}\n" if disposition else ""
    return (
        f"Content-Type: image/png; name={name}\nContent-ID: <{content_id}>\n{shown}\npildi sisu\n"
    )


def _outlook(name: str = "image001.png", disposition: str = "") -> str:
    drawn = _text("html", '<p>Tere</p><img src="cid:pilt1">')
    return _container(
        "mixed",
        "a",
        _container(
            "alternative",
            "b",
            _text("plain", "Tere"),
            _container("related", "c", drawn, _picture(name, disposition)),
        ),
        _pdf(),
    )


@pytest.mark.parametrize("disposition", ["", "inline"])
def test_an_outlook_message_lists_its_files_and_pictures_as_before(disposition) -> None:
    """The file first, then the drawn picture, marked inline; nothing twice."""
    result = _parse(_outlook(disposition=disposition))
    assert [(part.filename, part.inline) for part in result.attachments] == [
        ("lisa.pdf", False),
        ("image001.png", True),
    ]


def test_an_outlook_message_in_one_more_container_adds_only_its_file() -> None:
    """The picture keeps its place and its mark; the file it never listed comes after."""
    wrapped = _container("mixed", "x", _outlook(), _text("plain", "Listist lahkumine"))
    assert [(part.filename, part.inline) for part in _parse(wrapped).attachments] == [
        ("image001.png", True),
        ("lisa.pdf", False),
    ]


@pytest.mark.parametrize("disposition", ["", "inline", "attachment"])
def test_a_drawn_picture_outside_the_usual_container_is_not_a_file(disposition) -> None:
    """Drawn by a later HTML part, under a name of its own, beside a real file."""
    message = _container(
        "alternative",
        "a",
        _text("plain", "Tere"),
        _container(
            "mixed",
            "b",
            _text("html", "<p>Tere</p>"),
            _pdf(),
            _text("html", '<img src="cid:pilt1">'),
            _picture("logo.png", disposition),
        ),
    )
    listed = {part.filename: part.inline for part in _parse(message).attachments}
    assert listed == {"lisa.pdf": False, "logo.png": True}
