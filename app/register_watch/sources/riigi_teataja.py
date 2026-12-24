"""Riigi Teataja's public list of draft procedures (ADR 0277).

Every draft that entered EIS is listed there with its EIS number, title and
stages: coordination and the Government in EIS, then the Riigikogu, the
President and the publication. It gives the stages, never the documents. The
watch reads it for the ministries whose own registers no program may read;
EIS itself forbids programs, so its addresses are only linked to, never opened.

The search page (``/et/otsing/eelnoud``) asks ``POST /public-api/api/v1/otsing/eelnoud``;
``robots.txt`` does not forbid it (read 2026-12-24). It is **not a published
interface**, so an answer is trusted only while it looks like one:

* a missing count or list, a count with no rows, or rows none of which can be
  read is a `FetchError`;
* so are rows of which none holds the word asked for, or the number prefix: the
  site then no longer reads that field;
* an answer of nothing is believed only after the same search has found a draft
  known to be there (`_prove_search_works`).

Observed on 2026-12-24: at most `PAGE` rows, no second page; the same draft comes
once per matching stage, and the count counts those too; ``searchText`` is one
piece of text, found inside words; the date field needs a time zone.
"""

from __future__ import annotations

import datetime as dt
import html
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from app.register_watch.sources.http import FetchError, post_json
from app.register_watch.sources.items import Found, Item, reported_count

HOST = "www.riigiteataja.ee"
PATH = "/public-api/api/v1/otsing/eelnoud"
PAGE = 30
#: The search page, where a person looks.
LIST_URL = f"https://{HOST}/et/otsing/eelnoud"
TALLINN = ZoneInfo("Europe/Tallinn")
#: How far back a draft may have started and still be followed: a parliament's term.
FOLLOW_YEARS = 4
PARLIAMENT = "Riigikogu"
#: An EIS number: the ministry's letters, the year, the running number.
NUMBER = re.compile(r"([A-ZÕÄÖÜŠŽ]{2,4})/\d{2}-\d{1,6}")
WORD = re.compile(r"[^\W\d_]{5,}")
#: Where a stage's own address may lead a reader; any other becomes the list's own page.
LINK_HOSTS = frozenset(
    {
        "eelnoud.valitsus.ee",
        "www.riigikogu.ee",
        "www.riigiteataja.ee",
        "dhs-avalik.vpk.ee",
        "atp.amphora.ee",
    }
)
#: Seconds a proved search stays proved: one night's run asks once per ministry.
PROOF_SECONDS = 3600.0
_proved: dict[str, float] = {}


@dataclass(frozen=True)
class Draft:
    number: str
    title: str
    stages: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class Answer:
    drafts: list[Draft]
    reported: int
    rows: int
    unread: int


def draft_number(text: str) -> str:
    """``text`` as an EIS number («SIM/26-1378»), or ``""`` when it is not one."""
    clean = (text or "").strip().upper()
    return clean if NUMBER.fullmatch(clean) else ""


def page_url(number: str) -> str:
    """The draft's own page in Riigi Teataja."""
    return f"https://{HOST}/et/eelnoud/menetluskaik/{quote(number, safe='/')}"


def _line(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _ask(number: str, word: str = "", *, started: dt.date | None = None) -> Answer:
    """One search: drafts whose EIS number begins with ``number`` and title holds ``word``."""
    precise: dict[str, Any] = {"menetluseNr": number}
    if started is not None:
        moment = dt.datetime.combine(started, dt.time(), tzinfo=TALLINN)
        precise["menetluseAlgus"] = moment.isoformat()
    data = post_json(
        HOST,
        PATH,
        {
            "general": {
                "searchInText": False,
                "searchInTitle": bool(word),
                "searchText": word,
                "searchText2": "",
                "logicalOperator": "AND",
                "morphSearch": False,
                "sort": "esimeseEtapiAeg",
                "sortAscending": False,
            },
            "precise": precise,
        },
    )
    rows = data.get("tulemused") if isinstance(data, dict) else None
    reported = reported_count(data.get("kokku")) if isinstance(data, dict) else None
    if not isinstance(rows, list) or reported is None:
        raise FetchError(f"{HOST} vastus on võõra kujuga")
    if reported and not rows:
        raise FetchError(f"{HOST} loendas {reported} eelnõu, kuid ei näidanud ühtki")
    drafts: dict[str, Draft] = {}
    unread = 0
    for row in rows:
        draft = _draft(row)
        if draft is None or not draft.number.startswith(number):
            unread += 1
        else:
            drafts.setdefault(draft.number, draft)
    if rows and not drafts:
        raise FetchError(f"{HOST} vastuse read on võõra kujuga ({len(rows)} rida)")
    if drafts and word and not any(_holds(d, word) for d in drafts.values()):
        raise FetchError(f"{HOST} vastus ei vasta otsingule")
    return Answer(list(drafts.values()), reported, len(rows), unread)


def _draft(row: Any) -> Draft | None:
    if not isinstance(row, dict):
        return None
    number, title, stages = (
        _line(row.get("menetlusKaik")),
        _line(row.get("pealkiri")),
        row.get("etapid"),
    )
    if not NUMBER.fullmatch(number) or not title or not isinstance(stages, list) or not stages:
        return None
    if not all(isinstance(one, dict) for one in stages):
        return None
    return Draft(number, title, tuple(stages))


def _holds(draft: Draft, text: str) -> bool:
    title = draft.title.casefold()
    return all(word in title for word in text.casefold().split())


def _prove_search_works(prefix: str) -> None:
    """Before «nothing found» is believed: the newest draft must be findable by its own word.

    A renamed field can leave the site answering 0 politely for ever. A
    ministry always has drafts, so an empty list of them is a failure too.
    """
    proved = _proved.get(prefix)
    if proved is not None and time.monotonic() - proved < PROOF_SECONDS:
        return
    newest = _ask(prefix)
    for draft in newest.drafts:
        words = WORD.findall(draft.title)
        if not words:
            continue
        if not _ask(draft.number, max(words, key=len)).drafts:
            raise FetchError(f"{HOST} otsing ei leia olemasolevat eelnõu")
        _proved[prefix] = time.monotonic()
        return
    raise FetchError(f"{HOST} ei näita ühtki eelnõu ({prefix})")


def _moment(value: Any) -> dt.date | None:
    """A stage's UTC time as the day in Tallinn."""
    try:
        moment = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return moment.astimezone(TALLINN).date() if moment.tzinfo else moment.date()


def _link(value: Any, number: str) -> str:
    """The stage's own address when it is one a reader may be sent to, over https."""
    url = html.unescape(value).strip() if isinstance(value, str) else ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return page_url(number)
    if parts.scheme not in ("http", "https") or parts.netloc not in LINK_HOSTS or len(url) > 1000:
        return page_url(number)
    if any(ch.isspace() or not ch.isprintable() for ch in url):
        return page_url(number)
    return parts._replace(scheme="https").geturl()


def _stage_items(draft: Draft, *, since: dt.date, parliament: bool) -> tuple[list[Item], int]:
    """The draft's stages from ``since`` on, one per stage, status and day; and how many
    could not be read. EIS repeats a stage for each round of it."""
    items: dict[str, Item] = {}
    unread = 0
    for stage in draft.stages:
        name, status = _line(stage.get("etapp")), _line(stage.get("staatus"))
        level, day = _line(stage.get("tasand")), _moment(stage.get("aeg"))
        if not name or day is None:
            unread += 1
            continue
        if day < since or (level == PARLIAMENT and not parliament):
            continue
        said = f"{name} ({status[0].lower()}{status[1:]})" if status else name
        key = f"rt:{draft.number}:{day.isoformat()}:{name}:{status}"[:200]
        if key not in items:
            items[key] = Item(
                external_id=key,
                title=f"{said}: {draft.title}"[:500],
                occurred_on=day,
                url=_link(stage.get("menetlusTeave"), draft.number),
                detail=" · ".join(part for part in (draft.number, level) if part)[:300],
            )
    return list(items.values()), unread


def stages(
    prefix: str, text: str, *, since: dt.date, today: dt.date, parliament: bool = True
) -> Found:
    """What happened since ``since`` to the ministry's drafts that ``text`` names.

    ``prefix`` is the ministry's EIS letters. ``text`` is one draft's EIS number,
    or words that must all be in the title; only the first is sent, because the
    site takes several as one piece of text. ``parliament=False`` leaves the
    Riigikogu's stages out: the Teema already follows the bill there.
    """
    number = draft_number(text)
    if number:
        if not number.startswith(f"{prefix}/"):
            raise FetchError(f"{number} ei ole selle ministeeriumi eelnõu number")
        answer = _ask(number)
        drafts = [draft for draft in answer.drafts if draft.number == number]
        if not drafts:
            _prove_search_works(f"{prefix}/")
            raise FetchError(f"eelnõu {number} ei leitud")
        reported, rows, unread = answer.rows, answer.rows, answer.unread
    else:
        drafts, reported, rows, unread = _by_words(prefix, text, today=today)
    items: list[Item] = []
    for draft in drafts:
        found, missed = _stage_items(draft, since=since, parliament=parliament)
        items.extend(found)
        unread += missed
    items.sort(key=lambda item: (item.occurred_on or since, item.external_id), reverse=True)
    return Found(items, reported=reported, rows=rows, unread=unread)


def _by_words(prefix: str, text: str, *, today: dt.date) -> tuple[list[Draft], int, int, int]:
    first = text.split()[0]
    started = dt.date(today.year - FOLLOW_YEARS, 1, 1)
    answers = [_ask(f"{prefix}/", first, started=started)]
    if answers[0].reported > answers[0].rows:
        # One answer holds `PAGE` rows and there is no second page: a year at a time.
        answers = [
            _ask(f"{prefix}/{year % 100:02d}-", first)
            for year in range(today.year, started.year - 1, -1)
        ]
    if not any(answer.rows for answer in answers):
        _prove_search_works(f"{prefix}/")
    drafts = {d.number: d for answer in answers for d in answer.drafts if _holds(d, text)}
    return (
        list(drafts.values()),
        sum(answer.reported for answer in answers),
        sum(answer.rows for answer in answers),
        sum(answer.unread for answer in answers),
    )
