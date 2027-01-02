"""New koda.ee articles that carry a Teema's own file (docs/adr/0283 §10).

A part of the nightly maintenance step, off unless `settings.KODA_NEWS_CHECK`. The site's
list of pages names the articles changed lately; the ones neither filed nor suggested are
read, and an article is suggested when a file on its page is also a document of a Teema.
Names only are compared: no file is downloaded and no model is asked.
"""

from __future__ import annotations

import datetime as dt
import re
import time
import unicodedata
from collections import defaultdict
from html import unescape
from typing import Any
from urllib.parse import unquote, urlsplit

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from app.ai_helpers import news_match
from app.ai_helpers.models import NewsMatch
from app.core.enums import Visibility
from app.core.extensions import OutsideUnavailable
from app.documents.models import DocumentVersion
from app.matters.enums import WebsiteOverviewKind
from app.matters.models import Matter
from app.matters.publication_kind import classify_publication_url
from app.matters.publication_title import read_koda_page, title_from_html

LIST_URL = "https://www.koda.ee/sitemap.xml"
#: One page of the list is ~1.3 MB.
LIST_BYTES = 6 * 1024 * 1024
#: The newest articles are on one of the last pages of the list, or split between two.
PAGES_WITH_NEWS = 2
#: How long an article is looked at again: the document may reach the Teema after it.
LOOK_BACK = dt.timedelta(days=14)
#: How far apart the article and the document may be.
WINDOW = dt.timedelta(days=60)
#: A file on more Teemad than this says nothing about any of them.
MOST_TEEMAD = 3
#: A shorter name («arvamus», «lisa 1») is not evidence.
SHORTEST_NAME = 12
#: One night's most, and its time: the step has eight minutes for everything.
MOST_ARTICLES = 40
MOST_SECONDS = 180
PAUSE_SECONDS = 1.0

_ENTRY = re.compile(r"<(?:url|sitemap)>(.*?)</(?:url|sitemap)>", re.S)
_LOC = re.compile(r"<loc>\s*(.*?)\s*</loc>", re.S)
_CHANGED = re.compile(r"<lastmod>\s*(.*?)\s*</lastmod>", re.S)
_PUBLISHED = re.compile(r'"datePublished"\s*:\s*"([^"]+)"')
_FILE = re.compile(
    r'href="([^"]*/sites/default/files/[^"]+\.(?:pdf|docx?|rtf|odt|asice|bdoc|ddoc))(?:\?[^"]*)?"',
    re.I,
)


#: A page count is not a name: «Seletuskiri (18 lk).pdf».
_PAGES = re.compile(r"\d+\s*(?:lk|p|pp)(?![a-z])")
#: A bill's or a proposal's own number: «eelnõu 1082 SE», «COM(2026) 599». A year is not one.
_OWN_NUMBER = re.compile(r"(?<!\d)(?!(?:19|20)\d\d(?!\d))\d{3,4}(?!\d)")
#: Words, without their accents, that say what kind of document it is and not what it is about.
_KIND_OF_DOCUMENT = re.compile(
    r"(?:seaduse?|maaruse?|direktiivi?|otsuse?)?(?:eelnou|ettepanek|muudatus|muutmi)[a-z]*"
    r"|(?:seletuskir|kaaskir|arvamus|vastavustabel|valjatootamiskavatsus|teatis|dokument)[a-z]*"
    r"|(?:seadus|maarus|direktiiv|lisa|tabel|kiri|tekst|ministr|konsultatsioon)[a-z]{0,3}"
    r"|poliitili[a-z]*|euroopa|liidu|komisjoni?|vabariigi|valitsuse|koja|koda|kaubanduskoja"
    r"|loplik|allkirjastatud|proposal|regulation|directive|annex(?:es)?|explanatory|memorandum"
)
#: A shorter leftover («EN», «VTK», «ja») names no subject.
_SHORTEST_SUBJECT = 4


class KodaUnreadable(OutsideUnavailable):
    """koda.ee could not be read: the night's check did not happen."""


def file_key(name: str) -> str:
    """The same file however named: no ending, no copy number, letters and digits only."""
    stem = unicodedata.normalize("NFC", name).rsplit(".", 1)[0]
    stem = re.sub(r"(?:_\d{1,2}|\s*\(\d{1,2}\))$", "", stem.strip())
    return re.sub(r"[\W_]+", "", stem.casefold())


def says_its_subject(name: str) -> bool:
    """Whether the name is of one document and not of a kind of them. Unrelated Teemad each have
    a «Seletuskiri (18 lk).pdf» of their own."""
    plain = unicodedata.normalize("NFKD", name.rsplit(".", 1)[0].casefold())
    plain = "".join(letter for letter in plain if not unicodedata.combining(letter))
    plain = _PAGES.sub(" ", plain)
    return bool(_OWN_NUMBER.search(plain)) or any(
        len(word) >= _SHORTEST_SUBJECT and not _KIND_OF_DOCUMENT.fullmatch(word)
        for word in re.findall(r"[a-z]+", plain)
    )


def _entries(text: str) -> list[tuple[str, dt.datetime | None]]:
    found = []
    for entry in _ENTRY.findall(text):
        loc, changed = _LOC.search(entry), _CHANGED.search(entry)
        if loc:
            when = _moment(changed.group(1)) if changed else None
            found.append((unescape(loc.group(1)), when))
    return found


def _moment(text: str) -> dt.datetime | None:
    try:
        when = parse_datetime(text)
    except ValueError:
        return None
    if when is None or timezone.is_aware(when):
        return when
    return timezone.make_aware(when)


def changed_since(since: dt.datetime) -> list[str]:
    """The news articles changed since then, newest first."""
    pages = [loc for loc, _ in _entries(read_koda_page(LIST_URL, max_bytes=LIST_BYTES))]
    if not pages:
        raise KodaUnreadable
    found: list[tuple[dt.datetime, str]] = []
    with_news = 0
    for page in reversed(pages):
        listed = _entries(read_koda_page(page, max_bytes=LIST_BYTES))
        if not listed:
            raise KodaUnreadable
        news = [
            (when, url)
            for url, when in listed
            if classify_publication_url(url) == WebsiteOverviewKind.NEWS
        ]
        found += [(when, url) for when, url in news if when is not None and when >= since]
        with_news += bool(news)
        if with_news == PAGES_WITH_NEWS:
            break
    return [url for _, url in sorted(found, reverse=True)]


def files_on(page: str) -> dict[str, str]:
    """The files the page links to whose name can be evidence, by their comparable name."""
    named: dict[str, str] = {}
    for link in _FILE.findall(page):
        name = unquote(urlsplit(unescape(link)).path).rsplit("/", 1)[-1]
        key = file_key(name)
        if len(key) >= SHORTEST_NAME and says_its_subject(name):
            named.setdefault(key, name)
    return named


def documents_since(since: dt.date) -> dict[str, list[tuple[Any, dt.date]]]:
    """Teema and day of every document received since then, by comparable file name."""
    rows = (
        DocumentVersion.objects.filter(
            acquired_at__date__gte=since,
            document__removed_at__isnull=True,
            document__matter__deleted_at__isnull=True,
            document__matter__is_other_work=False,
        )
        .exclude(document__visibility_override=Visibility.RESTRICTED)
        # An archived OneNote page takes no news or overview (docs/adr/0285).
        .exclude(document__matter__in=Matter.objects.onenote_archive())
        .order_by()
        .values_list("original_filename", "document__matter", "acquired_at")
    )
    found = defaultdict(list)
    for name, matter, acquired in rows.iterator():
        found[file_key(name)].append((matter, timezone.localtime(acquired).date()))
    return found


def published_day(page: str) -> dt.date | None:
    """The day the page says it was published."""
    published = _PUBLISHED.search(page)
    when = _moment(published.group(1)) if published else None
    return timezone.localtime(when).date() if when is not None else None


def same_file(
    files: dict[str, str], day: dt.date, documents: dict[str, list[tuple[Any, dt.date]]]
) -> tuple[list[Matter], str] | None:
    """The Teemad that have one of the page's files, and that file's name."""
    for key, name in files.items():
        teemad = {matter for matter, got in documents.get(key, ()) if abs(got - day) <= WINDOW}
        if 0 < len(teemad) <= MOST_TEEMAD:
            return list(Matter.objects.filter(pk__in=teemad).order_by("pk")), name[:400]
    return None


def _article(
    url: str, page: str, documents: dict[str, list[tuple[Any, dt.date]]]
) -> news_match.Article | None:
    title, day = title_from_html(page), published_day(page)
    if not title or day is None:
        return None
    found = same_file(files_on(page), day, documents)
    if found is None:
        return None
    return news_match.Article(url, title[:300], day, found[0], same_file=found[1])


def run(*, now: dt.datetime | None = None) -> int:
    """One night: how many articles were suggested. 0 when switched off."""
    if not settings.KODA_NEWS_CHECK:
        return 0
    started = time.monotonic()
    now = now or timezone.now()
    known = news_match.filed() | set(NewsMatch.objects.values_list("address", flat=True))
    urls = [
        url for url in changed_since(now - LOOK_BACK) if news_match.address_key(url) not in known
    ]
    documents = documents_since((now - LOOK_BACK - WINDOW).date())
    articles, unread = [], 0
    looked = urls[:MOST_ARTICLES]
    for url in looked:
        if time.monotonic() - started > MOST_SECONDS:
            break
        time.sleep(PAUSE_SECONDS)
        page = read_koda_page(url)
        if not page:
            unread += 1
            continue
        article = _article(url, page, documents)
        if article is not None:
            articles.append(article)
    if looked and unread == len(looked):
        raise KodaUnreadable
    return news_match.load(articles).added
