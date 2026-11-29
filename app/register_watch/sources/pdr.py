"""Ministry document registers on the HiA PDR software, searched by title.

The Ministry of Education and Research (`dok.hm.ee`) and the Ministry of Climate
(`adr.envir.ee`) publish their registers through the same JSON search:
``/api/v1/documents.json?title=…&sortBy=regDate&sortDir=desc``. The date filter
the form offers is ignored by the API, so only the newest page is read: what
lies beyond it is not read on a later night either. The answer says how many
match (``recordsFiltered``, every match ever), so a caller can tell when the
page did not reach back far enough (`Found`), and a page whose rows cannot be
read is a `FetchError`, never «nothing new» (audit INTB-01/02).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.register_watch.sources.http import FetchError, get_json
from app.register_watch.sources.items import Found, Item, oldest_day, parse_day, reported_count

PAGE = 50


@dataclass(frozen=True)
class Register:
    host: str

    def document_url(self, uuid: str) -> str:
        return f"https://{self.host}/et/document.html?id={uuid}"


HTM = Register(host="dok.hm.ee")
KLIM = Register(host="adr.envir.ee")


def search(register: Register, text: str) -> Found:
    """The newest documents whose title contains ``text``.

    An answer whose rows are all unreadable, or that counts matches but lists
    none, is a `FetchError`; a few unreadable rows are counted in ``unread``.
    """
    data = get_json(
        register.host,
        "/api/v1/documents.json",
        {
            "title": text,
            "offset": 0,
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
