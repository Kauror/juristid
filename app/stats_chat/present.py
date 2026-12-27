"""The answer's own sentence as the page shows it: escaped, its addresses named links.

How a table's cells read is `app.reporting.table_present`, which the sentence shares its
links with.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping
from typing import Any

from django.utils.html import escape
from django.utils.safestring import SafeString, mark_safe

from app.reporting.table_present import URL_RE, link_html

#: Beside a source whose file has more text than was read for the answer.
PART = "loetud ainult osa failist"
#: Above koda's opinions on the subject that were found and not read.
UNREAD = "Otsing leidis ka need koja arvamused, mida ma ei lugenud:"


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


def source(row: Mapping[str, Any]) -> dict[str, Any]:
    """One source as the card lists it: its name with the page, Teema and day, and the label."""
    from app.ai_helpers import results
    from app.reporting.proposal_outcomes import GUESSED, LABELS, WITH

    title = str(row.get("title") or "")
    place = str(row.get("place") or "")
    try:
        sent = dt.date.fromisoformat(str(row.get("date") or ""))
        when = f"{sent.day}.{sent.month}.{sent.year}"
    except ValueError:
        when = ""
    url = str(row.get("url") or "")
    return {
        "number": row.get("number"),
        "name": f"{title}, {place}" if place else title,
        "where": " · ".join(part for part in (str(row.get("matter") or ""), when) if part),
        "part": PART if row.get("part") else "",
        "url": url if url.startswith(("https://", "http://", "/")) else "",
        "quote": row.get("quote"),
        "label": {
            results.CONFIRMED: LABELS[WITH],
            results.BY_AI: LABELS[GUESSED],
            "ai": LABELS[GUESSED],
        }.get(str(row.get("basis") or ""), ""),
        "confirmed": row.get("basis") == results.CONFIRMED,
    }


def source_lines(card: Mapping[str, Any]) -> list[str]:
    """The sources for the Excel file, one a line."""
    lines = []
    for row in card.get("sources") or []:
        found = source(row)
        named = " · ".join(
            found[key] for key in ("name", "where", "part", "label", "url") if found[key]
        )
        lines.append(f"[{found['number']}] {named}: «{found['quote']}»")
    unread = card.get("unread")
    if unread:
        lines.append(UNREAD)
        lines += [f"{day(row['day'])} {row['title']}" for row in unread["rows"]]
        if unread["more"]:
            lines.append(f"ja veel {unread['more']}")
    return lines


def day(value: dt.date) -> str:
    return f"{value.day}.{value.month}.{value.year}"
