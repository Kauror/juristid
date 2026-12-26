"""Which pictures a stored message's HTML body draws, read like every other file.

`app.documents.signature_images` tells a signature logo from an annex by whether
the body draws it (`cid:…`). Asked again about a message already stored, the
answer comes from the message's bytes, so it is found where those are opened: a
parser of its own behind `isolation.parse_isolated`, never in the process that
asks. Its media type is no file's: `app.documents.signature_scan` asks for it by
name, and nothing is stored from it.
"""

from __future__ import annotations

import io
import re

from app.documents.extraction.base import (
    DerivativePayload,
    Fragment,
    ParseResult,
    SourceFile,
    registry,
)
from app.documents.extraction.email_eml import _html, parse_bounded_message
from app.documents.extraction.email_msg import _text
from app.documents.extraction.limits import current_limits

BODY_PICTURES_MIME_TYPE = "application/x-juristid-email-body-pictures"

_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
#: A reference as the body writes it, up to the quote or bracket that ends it.
_REFERENCE = re.compile(r"cid:[^\"'<>\r\n]{1,400}", re.IGNORECASE)


class BodyPicturesParser:
    name = "email-pictures"
    version = "1"
    mime_types = frozenset({BODY_PICTURES_MIME_TYPE})

    def parse(self, source: SourceFile) -> ParseResult:
        html = _msg_html(source.content) if source.content.startswith(_OLE) else _eml_html(source)
        references = dict.fromkeys(match.group(0) for match in _REFERENCE.finditer(html))
        return ParseResult(
            derivatives=(DerivativePayload(fragments=(Fragment(text="\n".join(references)),)),)
        )


def _msg_html(content: bytes) -> str:
    import extract_msg

    message = extract_msg.openMsg(io.BytesIO(content))
    try:
        return _text(message, "htmlBody")
    finally:
        message.close()


def _eml_html(source: SourceFile) -> str:
    return _html(parse_bounded_message(source.content, current_limits()))


registry.register(BodyPicturesParser())
