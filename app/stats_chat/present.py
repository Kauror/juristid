"""The answer's own sentence as the page shows it: escaped, its addresses named links.

How a table's cells read is `app.reporting.table_present`, which the sentence shares its
links with.
"""

from __future__ import annotations

import re

from django.utils.html import escape
from django.utils.safestring import SafeString, mark_safe

from app.reporting.table_present import URL_RE, link_html


def answer_html(text: str) -> list[SafeString]:
    """The answer's paragraphs, escaped, with every web address a named link."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    out = []
    for paragraph in paragraphs:
        pieces: list[str] = []
        last = 0
        for match in URL_RE.finditer(paragraph):
            url = match.group(0)
            trailing = ""
            while url and url[-1] in ".,;:!?)":
                # «(https://…/teemad/…/).» — the bracket and the full stop are the sentence's.
                if url[-1] == ")" and url.count("(") >= url.count(")"):
                    break
                trailing = url[-1] + trailing
                url = url[:-1]
            pieces.append(escape(paragraph[last : match.start()]))
            pieces.append(link_html(url))
            pieces.append(escape(trailing))
            last = match.end()
        pieces.append(escape(paragraph[last:]))
        out.append(mark_safe("".join(pieces).replace("\n", "<br>")))  # noqa: S308 — escaped above
    return out
