"""New koda.ee overviews («Hetkel käsil») and the Teemad they seem to be about (docs/adr/0283 §13).

A part of the nightly maintenance step, under the same switch as the news
(`settings.KODA_NEWS_CHECK`). The section's list and the newest page of its archive are read,
because a page leaves the list when its deadline passes. An overview neither filed nor suggested
is compared with the Teemad of its time: the same file, otherwise the words of the titles
together with the lawyer named on the page, the ministry and the dates. No model is asked.
"""

from __future__ import annotations

import datetime as dt
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from html import unescape
from typing import Any
from urllib.parse import urljoin

from django.conf import settings
from django.db.models import Prefetch, Q
from django.utils import timezone

from app.ai_helpers import news_match, news_watch
from app.ai_helpers.models import NewsMatch
from app.ai_helpers.news_watch import KodaUnreadable
from app.core.text import normalize_for_matching
from app.matters.models import Matter, MatterEngagement
from app.matters.publication_title import read_koda_page, title_from_html
from app.related_materials import text
from app.submissions.enums import SubmissionStatus
from app.submissions.models import Submission

LIST_URL = "https://www.koda.ee/et/meie-moju/hetkel-kasil"
ARCHIVE_URL = f"{LIST_URL}/arhiiv"
#: One night's most, and its time: the step has eight minutes for everything.
MOST_PAGES = 30
MOST_SECONDS = 90

#: How long before the overview a Teema may have begun, and how long after it.
BEGAN_BEFORE = dt.timedelta(days=365)
BEGAN_AFTER = dt.timedelta(days=30)
#: A deadline, a round or a sent opinion this near belongs to the same piece of work.
NEAR_BEFORE = dt.timedelta(days=14)
NEAR_AFTER = dt.timedelta(days=60)

#: What each likeness is worth. A likeness of words is always needed, and never enough. Words
#: found only in the overview's text need every sign beside them. Set by the trial of 28.12.2026.
SAME_WORD, LIKE_WORD, ONE_MORE, TEXT_WORD = 3, 2, 1, 1
OWNER, COLLABORATOR, MINISTRY, DATES = 2, 1, 1, 1
NEEDED_WORDS, NEEDED, NEEDED_BY_TEXT = 2, 5, 6
#: Two compounds beginning alike: «tarbijakaitsepakett», «tarbijakaitsealane».
LIKE_LETTERS = 9
MOST_TEEMAD = 3
#: A Teema this much less like than the likeliest is left out.
FAR_BEHIND = 2

_LINK = re.compile(r'href="(/et/meie-moju/hetkel-kasil/[^"?#]+)"')
_LAWYER = re.compile(r'people--sideblock--name">\s*([^<]+)')
_BODY = re.compile(
    r"node--type-current-draft node--view-mode-full[^>]*>(.*?)"
    r"(?:people--sideblock|footer-contact|\Z)",
    re.S,
)
_TAG = re.compile(r"<[^>]+>")
#: What the titles of these pages say whatever they are about.
_SAID_OF_ANY = tuple(
    text.stem(word)
    for word in (
        "avalda jaga mõtteid arvad mõjutab mõjutavad ettevõtet ettevõtjate ettevõtlus "
        "plaanitav plaanitakse kavandatav kavandatakse puudutab seoses teada vasta uuendamine "
        "ajakohastamine ettepaneku muudatustest nõuded nõuete euroopa komisjoni direktiiv "
        "tagasiside tähtaeg pakett kuidas eestis programm raamistik hindamise kasutamise "
        "vastavuse volituste arvestuse esitatavate tingimused lahendused"
    ).split()
)


@dataclass(frozen=True)
class Page:
    url: str
    title: str
    day: dt.date
    words: str
    lawyers: frozenset[str]
    files: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Likeness:
    matter: Matter
    score: int
    words: tuple[str, ...]
    signs: tuple[str, ...]


def listed() -> list[str]:
    """The overviews on the section's list and on the newest page of its archive."""
    found: list[str] = []
    for address in (LIST_URL, ARCHIVE_URL):
        page = read_koda_page(address)
        links = [urljoin(LIST_URL, unescape(link)) for link in _LINK.findall(page)]
        links = [link for link in links if link != ARCHIVE_URL]
        # The list may be empty for a while; the archive never is.
        if not page or (address == ARCHIVE_URL and not links):
            raise KodaUnreadable
        found += links
    return list(dict.fromkeys(found))


def read(url: str, page: str) -> Page | None:
    title = title_from_html(page)
    day = news_watch.published_day(page)
    if not title or day is None:
        return None
    body = _BODY.search(page)
    words = " ".join(unescape(_TAG.sub(" ", body.group(1))).split()) if body else ""
    lawyers = frozenset(
        normalize_for_matching(" ".join(unescape(name).split())) for name in _LAWYER.findall(page)
    )
    return Page(url, title[:300], day, words, lawyers, news_watch.files_on(page))


def teemad_since(day: dt.date) -> list[Matter]:
    """The Teemad an overview of ``day`` or later may be about, read once for all of them."""
    sent = Submission.objects.filter(status=SubmissionStatus.SENT, sent_at__isnull=False)
    since = timezone.make_aware(dt.datetime.combine(day - NEAR_BEFORE, dt.time()))
    return list(
        Matter.objects.real_data()
        .without_onenote_archive()
        .filter(
            Q(is_open=True)
            | Q(closed_at__gte=since)
            # Closed in the old register, which kept no closing day.
            | Q(closed_at__isnull=True, received_date__gte=day - BEGAN_BEFORE)
        )
        .select_related("owner", "addressee_organisation")
        .prefetch_related(
            "source_organisations",
            "collaborators",
            Prefetch("submissions", queryset=sent, to_attr="opinions_out"),
            Prefetch("engagements", queryset=MatterEngagement.objects.live(), to_attr="rounds"),
        )
        .order_by("pk")
    )


def _near(matter: Any, day: dt.date) -> bool:
    days = [matter.response_deadline]
    days += [timezone.localtime(one.sent_at).date() for one in matter.opinions_out]
    days += [one.occurred_on for one in matter.rounds]
    return any(one and day - NEAR_BEFORE <= one <= day + NEAR_AFTER for one in days)


def _of_its_time(matter: Matter, day: dt.date, near: bool) -> bool:
    if matter.closed_at and timezone.localtime(matter.closed_at).date() < day - NEAR_BEFORE:
        return False
    began = matter.received_date or timezone.localtime(matter.created_at).date()
    return began <= day + BEGAN_AFTER and (near or began >= day - BEGAN_BEFORE)


def _said_of_any(key: str) -> bool:
    return any(key == said or text.same_word(key, said) for said in _SAID_OF_ANY)


def _subject(*texts: str) -> list[text.Term]:
    return [term for term in text.subject_terms(*texts, limit=12) if not _said_of_any(term.key)]


def _alike(one: str, other: str) -> bool:
    return len(one) >= LIKE_LETTERS and one[:LIKE_LETTERS] == other[:LIKE_LETTERS]


def _words(matter: Matter, titled: list[text.Term], page: Page) -> tuple[int, int, tuple[str, ...]]:
    """How much the Teema's title and the overview say the same: the score, what is enough,
    and the words."""
    terms = _subject(matter.title, *(matter.alternate_titles or []))
    same = [t for t in terms if any(text.same_word(t.key, p.key) for p in titled)]
    like = [t for t in terms if t not in same and any(_alike(t.key, p.key) for p in titled)]
    if same or like:
        best = SAME_WORD if same else LIKE_WORD
        score = best + ONE_MORE * (len(same) + len(like) - 1)
        return score, NEEDED, tuple(t.display for t in (*same, *like))
    found = text.matching_terms(terms, page.words)[:NEEDED_WORDS]
    return TEXT_WORD * len(found), NEEDED_BY_TEXT, tuple(t.display for t in found)


def _people(matter: Matter, page: Page) -> int:
    def named(user: Any) -> bool:
        # koda.ee gives the full name; Juristid shows most lawyers by the first name alone.
        name = normalize_for_matching(user.display_name) if user is not None else ""
        return bool(name) and any(name in (full, full.split(" ")[0]) for full in page.lawyers)

    if named(matter.owner):
        return OWNER
    return COLLABORATOR if any(named(one) for one in matter.collaborators.all()) else 0


def _ministry(matter: Matter, folded: str) -> bool:
    bodies = [*matter.source_organisations.all(), matter.addressee_organisation]
    names = [normalize_for_matching(one.name) for one in bodies if one is not None]
    return any("ministeerium" in name and name in folded for name in names)


def likeness(page: Page, matters: Iterable[Matter]) -> list[Likeness]:
    """The Teemad like enough to suggest, the likeliest first."""
    titled = _subject(page.title)
    folded = normalize_for_matching(page.words)
    found = []
    for matter in matters:
        near = _near(matter, page.day)
        if not _of_its_time(matter, page.day, near):
            continue
        score, needed, words = _words(matter, titled, page)
        if score < NEEDED_WORDS:
            continue
        people, ministry = _people(matter, page), _ministry(matter, folded)
        score += people + MINISTRY * ministry + DATES * near
        signs = (
            *(("sama jurist",) if people else ()),
            *(("sama ministeerium",) if ministry else ()),
            *(("lähedased kuupäevad",) if near else ()),
        )
        if score >= needed:
            found.append(Likeness(matter, score, words, signs))
    return sorted(found, key=lambda one: -one.score)


def best(found: list[Likeness]) -> list[Likeness]:
    """At most `MOST_TEEMAD`, all near the likeliest. Teemad equally like that do not all fit
    say nothing."""
    found = [one for one in found if found[0].score - one.score < FAR_BEHIND]
    if len(found) <= MOST_TEEMAD:
        return found
    beyond = found[MOST_TEEMAD].score
    return [one for one in found[:MOST_TEEMAD] if one.score > beyond]


def match(
    page: Page, documents: dict[str, list[tuple[Any, dt.date]]], matters: list[Matter]
) -> news_match.Article | None:
    by_file = news_watch.same_file(page.files, page.day, documents)
    if by_file is not None:
        teemad, name = by_file
        return news_match.Article(page.url, page.title, page.day, teemad, same_file=name)
    chosen = best(likeness(page, matters))
    if not chosen:
        return None
    words = list(dict.fromkeys(word for one in chosen for word in one.words))
    reason = "Sarnane: " + ", ".join((text.format_list(words), *chosen[0].signs))
    return news_match.Article(
        page.url, page.title, page.day, [one.matter for one in chosen], reason=reason[:500]
    )


def run(*, now: dt.datetime | None = None) -> int:
    """One night: how many overviews were suggested. 0 when switched off."""
    if not settings.KODA_NEWS_CHECK:
        return 0
    started = time.monotonic()
    since = timezone.localtime((now or timezone.now()) - news_watch.LOOK_BACK).date()
    known = news_match.filed() | set(NewsMatch.objects.values_list("address", flat=True))
    looked = [url for url in listed() if news_match.address_key(url) not in known][:MOST_PAGES]
    pages, unread = [], 0
    for url in looked:
        if time.monotonic() - started > MOST_SECONDS:
            break
        time.sleep(news_watch.PAUSE_SECONDS)
        body = read_koda_page(url)
        unread += not body
        page = read(url, body) if body else None
        if page is not None and page.day >= since:
            pages.append(page)
    if looked and unread == len(looked):
        raise KodaUnreadable
    if not pages:
        return 0
    documents = news_watch.documents_since(since - news_watch.WINDOW)
    matters = teemad_since(since)
    articles = [match(page, documents, matters) for page in pages]
    return news_match.load(one for one in articles if one is not None).added
