"""Two pages compared byte for byte, less what differs on every request."""

from __future__ import annotations

import re
from typing import Any

#: A CSRF token is masked anew each time it is written into a page.
_TOKEN = re.compile(r'(?<=")[A-Za-z0-9]{64}(?=")')


def without_tokens(page: Any) -> str:
    """The page's text with its CSRF tokens taken out, and nothing else.

    A 404 stands in the application's own frame since 22.12.2026, whose forms
    each carry a token, so two identical refusals are no longer identical bytes.
    """
    text = page if isinstance(page, str) else page.content.decode()
    return _TOKEN.sub("", text)
