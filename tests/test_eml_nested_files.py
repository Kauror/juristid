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
