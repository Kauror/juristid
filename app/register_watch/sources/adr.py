"""RIK's public document register (ADR) for six ministries, read through its search form.

Justice and Digital (`jm`), Economic Affairs (`mkm`), Finance (`ram`), Social
Affairs (`som`), Culture (`kum`) and Defence (`kaitseministeerium`) publish
their registers on `adr.rik.ee/<code>/` (the Government Office's instance there
is empty: no document types, nothing found — not read). There
is no API and no feed: the advanced search is an HTML form posted in a
session, answered with a results table, newest first, twenty to a page. It
matches whole words, case-insensitively, and all of them (checked
2026-11-17). Documents are public at `/<code>/dokument/<id>`.

`search` reads one page from a start date, `search_all` a few; what lies
beyond them is not read on a later night either, so the page's own «Kokku: N»
is kept (`Found`) and a caller can say how much was left unread. A page that
does not look like a results page, or that counts documents but has no row
that can be read, is a `FetchError`, never an empty answer, so a change of
layout shows up as an error in the run (audit INTB-01/02).
"""

from __future__ import annotations

import datetime as dt
import html
import re
from dataclasses import dataclass

from app.register_watch.sources.http import FetchError, get_text, post_form
from app.register_watch.sources.items import Found, Item, oldest_day

HOST = "adr.rik.ee"


@dataclass(frozen=True)
class Register:
    code: str

    @property
    def search_path(self) -> str:
        return f"/{self.code}/otsing"

    def document_url(self, number: str) -> str:
        return f"https://{HOST}/{self.code}/dokument/{number}"


JDM = Register("jm")
MKM = Register("mkm")
RAM = Register("ram")
SOM = Register("som")
KUM = Register("kum")
KAM = Register("kaitseministeerium")

_opened: set[str] = set()
_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_TAG = re.compile(r"<[^>]+>")
#: «Kokku: 95», «Kokku: 1 234» (a space or a no-break space between thousands).
_TOTAL = re.compile(r"Kokku:\s*(\d+(?:[ \u00a0]\d{3}\b)*)")


def _clean(fragment: str) -> str:
    return " ".join(html.unescape(_TAG.sub(" ", fragment)).split())


def _day(text: str) -> dt.date | None:
    try:
        return dt.datetime.strptime(text.strip(), "%d.%m.%Y").date()
    except ValueError:
        return None


def total(page: str) -> int | None:
    """The page's own «Kokku: N»: how many documents match the whole search."""
    found = _TOTAL.search(page)
    if found is None:
        return None
    return int(re.sub(r"\D", "", found.group(1)))


def parse(register: Register, page: str, *, page_number: int = 1) -> Found:
    """The rows of one results page.

    The page says how many documents match («Kokku: N»), so it says how many
    rows this page should hold. None of them readable is a `FetchError`; some
    of them is a `Found` with ``unread`` counted.
    """
    if "Kokku:" not in page or "<table" not in page:
        raise FetchError(f"{HOST}/{register.code} vastus ei ole tulemuste leht")
    reported = total(page)
    link = re.compile(rf'href="/{re.escape(register.code)}/dokument/(\d+)"')
    items: list[Item] = []
    undated = 0
    for row in _ROW.findall(page):
        found = link.search(row)
        cells = [_clean(cell) for cell in _CELL.findall(row)]
        if not found or len(cells) < 5:
            continue
        number, day, title, kind, party = cells[0], cells[1], cells[2], cells[3], cells[4]
        if not title:
            continue
        occurred_on = _day(day)
        undated += occurred_on is None
        items.append(
            Item(
                external_id=f"adr:{register.code}:{found.group(1)}",
                title=title[:500],
                occurred_on=occurred_on,
                url=register.document_url(found.group(1)),
                detail=" · ".join(part for part in (number, kind, party) if part)[:300],
            )
        )
    expected = (
        min(PAGE_SIZE, max(0, reported - (page_number - 1) * PAGE_SIZE))
        if reported is not None
        else len(items)
    )
    if expected and not items:
        raise FetchError(
            f"{HOST}/{register.code} loendas {reported} dokumenti, kuid ühtki rida ei saanud lugeda"
        )
    return Found(
        items,
        reported=reported,
        rows=max(expected, len(items)),
        unread=max(0, expected - len(items)),
        undated=undated,
        oldest=oldest_day(items),
    )


def search(register: Register, words: str, *, since: dt.date, page_number: int = 1) -> Found:
    """Documents registered since ``since`` whose title has every word in ``words``."""
    if register.code not in _opened:
        get_text(HOST, register.search_path)
        _opened.add(register.code)
    page = post_form(
        HOST,
        register.search_path,
        {
            "title": words,
            "regDateBegin": since.strftime("%d.%m.%Y"),
            "pageNumber": str(page_number),
        },
    )
    return parse(register, page, page_number=page_number)


#: Results to a page, as the register serves them.
PAGE_SIZE = 20


def search_all(
    register: Register, words: str, *, since: dt.date, max_pages: int = 3, first_page: int = 1
) -> Found:
    """`search`, page after page while pages come back full (the sweep, ADR 0218 §1).

    At most ``max_pages`` pages: the result keeps the first page's «Kokku: N», so
    what was left beyond them shows as `Found.short`. A failure on the first page
    is a `FetchError`; on a later page the pages already read are kept, and the
    first page's count above them makes the night PARTIAL (as PDR, TQ-D1-01).
    ``first_page`` reads on where an earlier night stopped (`Found.next_page`): newer
    documents only move the older ones to later pages, so none is passed over.
    """
    pages: list[Found] = []
    next_page: int | None = first_page
    for number in range(first_page, first_page + max_pages):
        try:
            rows = search(register, words, since=since, page_number=number)
        except FetchError:
            if not pages:
                raise
            break
        pages.append(rows)
        next_page = number + 1
        if len(rows) + rows.unread < PAGE_SIZE:
            next_page = None
            break
    whole = Found.joined(pages)
    whole.reported = pages[0].reported
    whole.rows += (first_page - 1) * PAGE_SIZE
    whole.next_page = next_page
    return whole
