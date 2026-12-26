"""Ministry document registers on the HiA PDR software, searched by title.

The Ministry of Education and Research (`dok.hm.ee`) and the Ministry of Climate
(`adr.envir.ee`) publish their registers through the same JSON search:
``/api/v1/documents.json?title=…&sortBy=regDate&sortDir=desc``. ``title`` matches
anywhere in the title, so «eelnõu» also finds «eelnõule», «eelnõude»: about a dozen
Kliima documents a working day, every match ever counted in ``recordsFiltered``
(52 226 on 2026-12-04). The date filter the form offers is ignored by the API, so
`search_all` reads page after page (``offset``), newest first, until a page reaches
back past the window or comes back short, at most ``max_pages``: what lies beyond
the window's start is never read on a later night either, because the next night's
window starts later still (tech-quality review r108, TQ-D1-01). The answer says how
many match, so a caller can tell when the pages did not reach back far enough
(`Found`), and a page whose rows cannot be read is a `FetchError`, never «nothing
new» (audit INTB-01/02).
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass

from app.register_watch.sources.http import FetchError, get_json
from app.register_watch.sources.items import Found, Item, oldest_day, parse_day, reported_count

logger = logging.getLogger("app.register_watch")

PAGE = 50


@dataclass(frozen=True)
class Register:
    host: str

    def document_url(self, uuid: str) -> str:
        return f"https://{self.host}/et/document.html?id={uuid}"


HTM = Register(host="dok.hm.ee")
KLIM = Register(host="adr.envir.ee")


def search(register: Register, text: str, *, offset: int = 0) -> Found:
    """The newest documents whose title contains ``text`` (from the ``offset``-th on).

    An answer whose rows are all unreadable, or that counts matches but lists
    none, is a `FetchError`; a few unreadable rows are counted in ``unread``.
    """
    data = get_json(
        register.host,
        "/api/v1/documents.json",
        {
            "title": text,
            "offset": offset,
            "limit": PAGE,
            "sortBy": "regDate",
            "sortDir": "desc",
            "fields": "id,regCode,regDate,title,extOrganization",
        },
    )
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise FetchError(f"{register.host} vastus on võõra kujuga")
    rows = data["data"]
    reported = reported_count(data.get("recordsFiltered"))
    if reported and not rows:
        raise FetchError(f"{register.host} loendas {reported} dokumenti, kuid ei andnud ühtki")
    items: list[Item] = []
    undated = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = row.get("id")
        title = row.get("title")
        title = title.strip() if isinstance(title, str) else ""
        if not key or not title:
            continue
        day = parse_day(row.get("regDate"))
        undated += day is None
        detail = " · ".join(
            part
            for part in (
                str(row.get("regCode") or "").strip(),
                str(row.get("extOrganization") or "").strip(),
            )
            if part
        )
        items.append(
            Item(
                external_id=f"doc:{key}",
                title=title[:500],
                occurred_on=day,
                url=register.document_url(str(key)),
                detail=detail[:300],
            )
        )
    if rows and not items:
        raise FetchError(f"{register.host} vastuse read on võõra kujuga ({len(rows)} rida)")
    return Found(
        items,
        reported=reported,
        rows=len(rows),
        unread=len(rows) - len(items),
        undated=undated,
        oldest=oldest_day(items),
    )


#: Pages the nightly sweep reads per word at most: 150 Kliima «eelnõu» rows reach
#: back about two working weeks, three times the sweep's window (ADR 0218 §1).
MAX_PAGES = 3


def search_all(
    register: Register,
    text: str,
    *,
    since: dt.date,
    max_pages: int = MAX_PAGES,
    first_page: int = 1,
) -> Found:
    """`search`, page after page while pages come back full and still inside the window.

    Stops at the first page whose oldest row is before ``since`` (the newest-first
    order then covers the whole window), or that is short, or after ``max_pages``.
    A failure on the first page is a `FetchError`; on a later page the pages already
    read are kept and the window's uncovered start makes the night PARTIAL.
    The result keeps the first page's ``recordsFiltered``; its ``oldest`` is the
    oldest of every page, so `candidates.shortfalls` can still tell a window the
    pages did not reach back across (the run is PARTIAL, never quietly whole).
    ``first_page`` reads on where an earlier night stopped, as `adr.search_all`.
    """
    pages: list[Found] = []
    next_page: int | None = first_page
    for number in range(first_page - 1, first_page - 1 + max_pages):
        try:
            page = search(register, text, offset=number * PAGE)
        except FetchError as error:
            if not pages:
                raise
            # A later page failed: keep what was read. Its oldest row is still inside
            # the window, so `candidates.shortfalls` reports the night PARTIAL, as r108
            # did with its one page, instead of losing page one with the error. The
            # error itself goes to the log, so a page that fails every night is told
            # apart from a register that is merely busy (independent review, r109).
            logger.warning(
                "%s «%s»: lehekülg %d jäi lugemata, loetud lehekülgi %d: %s",
                register.host,
                text,
                number + 1,
                len(pages),
                error,
            )
            break
        pages.append(page)
        next_page = number + 2
        if page.rows < PAGE or (page.oldest is not None and page.oldest < since):
            next_page = None
            break
    whole = Found.joined(pages)
    whole.reported = pages[0].reported
    whole.rows += (first_page - 1) * PAGE
    whole.next_page = next_page
    return whole
