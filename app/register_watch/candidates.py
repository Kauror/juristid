"""The nightly sweep for drafts that are not a Teema yet, and what is done with them (ADR 0218).

`sweep` asks every readable register for what is new — the Riigikogu for the
bills initiated in the last days, each ministry register for the documents whose
title names a draft — leaves out what already belongs to a Teema, and gathers
the rest into `TopicCandidate`s, one per draft. The model then says how the
draft may touch entrepreneurs (`app.register_watch.candidates_ai`).

A person dismisses a candidate (`dismiss`), ties it to an existing Teema
(`attach`) or opens Uus teema from it (`prefill`, then `adopt` once the Teema is
saved). Neither the sweep nor the model creates a Teema or writes on one.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import QuerySet
from django.utils import timezone

from app.core.errors import DomainError
from app.matters.models import Matter
from app.register_watch import phrases
from app.register_watch.models import (
    CandidateItem,
    CandidateStatus,
    FindingStatus,
    Relevance,
    Strength,
    SweepRun,
    TopicCandidate,
    WatchFinding,
    WatchSource,
    WatchTarget,
)
from app.register_watch.sources import adr, http, pdr, riigikogu
from app.register_watch.sources.http import FetchError
from app.register_watch.sources.items import Found, Item

logger = logging.getLogger(__name__)

#: What a register title is searched for: the words a draft's papers carry.
SWEEP_WORDS = ("eelnõu", "väljatöötamiskavatsus")
#: RIK's register (ADR) matches a word from its beginning: «eelnõu» does not find
#: «Seaduseelnõu», which the Ministry of Culture writes (one was missed on
#: 10.12.2026). The PDR search looks inside words and needs no second one.
ADR_SWEEP_WORDS = (*SWEEP_WORDS, "seaduseelnõu")
#: How far back each night reads. Registers enter a document a day or two late,
#: so the window overlaps; a document is stored once (`CandidateItem`'s constraint).
#: It is also all the first sweep brings in: older drafts are not candidates.
SWEEP_DAYS = 4
#: How far back a night reaches for a register that could not be read before it.
CATCH_UP_DAYS = 60
#: And at most this many result pages per word a night; the next night reads on.
CATCH_UP_PAGES = 15
#: Catching up stops with this much of the step's time left, for the model's turn.
CATCH_UP_LEAVES = 600.0
#: The bell counts a draft whose newest paper is at most this old: older ones, found
#: after an outage, stand on the list without ringing.
BELL_DAYS = 14
ALREADY_DECIDED = "See kandidaat on juba otsustatud."
ALREADY_RUNNING = "Uute eelnõude otsing juba käib."
#: «Hinda uuesti» refused: the candidate has a verdict, or still has attempts left.
RETRY_NOT_EXHAUSTED = (
    "Seda kandidaati ei pea uuesti hindama: hinnang on olemas või katseid on veel."
)
#: «Hinda uuesti» refused: the one manual retry was already used.
RETRY_ALREADY_USED = "Seda kandidaati on juba korra uuesti hindamiseks saadetud."
RUN_LOCK = 218_0001
#: The strengths shown folded at the foot of the list.
FOLDED = (Strength.WEAK, Strength.NONE)
#: At most this many register links are written on a Teema from one candidate.
MAX_LINKS = 5

#: Words that say what a letter does with a draft, not which draft (lower case).
_LETTER = frozenset(
    """
    edastamine esitamine arvamus arvamuse arvamuste avaldamiseks avaldamine kooskõlastamisele
    kooskõlastus kooskõlastuse kooskõlastamisest kiri kirja vastus vastuskiri seisukoht seisukoha
    seisukohad tagasiside palve taotlus märkused märkuste märkusega märkustega arvestamisel
    ettepanekud ettepanekute teadmiseks saatmine tutvumiseks arutelu kaasamine kaasamiseks
    täiendav täiendatud täiendavaks mittekooskõlastamine eelnõuga eelnõude eelnõus
    väljatöötamiskavatsusele väljatöötamiskavatsuse väljatöötamiskavatsust istungile
    riigikogu otsus ettepaneku tegemine valitsusele resolutsioon kooskõlastamine
    """.split()
)
#: How many leading distinctive words say which draft: two titles whose first
#: words agree this far (or one ends where the other goes on) are one draft.
KEY_WORDS = 3
#: Papers with one name are one draft while they follow each other this closely: a
#: consultation, the opinions on it and the answers to them. After a longer silence
#: the same name is taken for the next draft amending the same act.
SAME_ROUND_DAYS = 45
#: The longest silence inside one draft's life, when something says it is the same
#: draft: the register's case number, the title's own «uuesti», or its first bill.
DRAFT_LIFE_DAYS = 365
#: A register number's case: all of «8-1/5465-3» but the paper's own last number.
_CASE = re.compile(r"^(\S+/\S+)-\d+$")
#: A title that says itself the draft was sent before.
_AGAIN = re.compile(
    r"\b(kordus|korduv|teistkord|teist korda|uuesti|täiendatud|parandatud|uuendatud"
    r"|täiendav\w* (kooskõlast|arvamus|esita))",
    re.IGNORECASE,
)

#: Titles that name an administrative act on one place, permit or person, not
#: a rule for business: kept on the list as «Ei puutu», folded, and never sent
#: to the model (ADR 0218 §3). Matched as word stems, lower case.
ADMINISTRATIVE = (
    "detailplaneering",
    "projekteerimistingimus",
    "ehitusloa",
    "ehitusluba",
    "keskkonnaloa",
    "keskkonnaluba",
    "korrastamistingimus",
    "käskkiri",
    "käskkirja",
    "müügikäskkirja",
    "finantskorrektsiooni",
    "maareformi",
    "ettekirjutuse",
    "liivakarjäär",
    "kruusakarjäär",
    "mäeeraldise",
    "kinnistu",
    "kinnisasja",
    "keskkonnamõju eelhinnang",
    "hindamise algatamata",
    "silla rekonstrueerimise",
)
ADMINISTRATIVE_REASON = (
    "Haldusakt ühe koha, loa või isiku kohta, mitte ettevõtjaid puudutav õigusakt."
)


def administrative(title: str) -> bool:
    text = (title or "").casefold()
    return any(stem in text for stem in ADMINISTRATIVE)


def enabled() -> bool:
    return bool(getattr(settings, "REGISTER_SWEEP", False))


def match_key(title: str) -> str:
    """The title's distinctive words, lower case: what says *which* draft.

    «Äriseadustiku muutmise seaduse eelnõu kooskõlastamiseks esitamine» and
    «Arvamus äriseadustiku muutmise seaduse eelnõule» share one key, so the
    second document joins the first one's candidate. A sender ADR appends after
    «_» is not part of the draft's name. A title with no distinctive word at
    all («Eelnõu kooskõlastamiseks») has the empty key: it names no draft, so it
    joins nothing (`_same_draft`).
    """
    text = re.sub(r"\([^)]*\)", " ", (title or "").split("_")[0])
    text = re.sub(r"[„“”\"«»]", " ", text)
    chosen: list[str] = []
    for word in phrases.WORD.findall(text):
        if word.endswith("-"):
            # «Haridus- ja teadusministri»: the first half of a joined name.
            continue
        clean = word.strip("-").casefold()
        if (
            len(clean) < 3
            or clean.isdigit()
            or clean in phrases.GENERIC
            or clean in _LETTER
            or phrases.MINISTER.search(clean)
            or clean in chosen
        ):
            continue
        chosen.append(clean)
        if len(chosen) == 8:
            break
    return " ".join(chosen)[:300]


def _same_draft(one: str, other: str) -> bool:
    """Two keys name one draft: their leading words agree as far as both go."""
    a, b = one.split()[:KEY_WORDS], other.split()[:KEY_WORDS]
    if not a or not b:
        return False
    shorter = min(len(a), len(b))
    return a[:shorter] == b[:shorter]


def _case(source: str, detail: str) -> tuple[str, str] | None:
    """The register's own case of a letter: «8-1/5465-3» is the third paper of «8-1/5465»."""
    match = _CASE.match((detail or "").split(" · ")[0].strip())
    return (source, match.group(1)) if match else None


def _hidden(candidate: TopicCandidate) -> bool:
    """Nobody is shown what joins it: it is decided, or folded at the foot of the list."""
    return candidate.status != CandidateStatus.NEW or candidate.strength in FOLDED


def _names_more(item: Item, papers: list[CandidateItem], candidate: TopicCandidate) -> bool:
    """The item's draft name goes on where every earlier paper's name ended."""

    def words(title: str) -> int:
        return len((match_key(draft_name(title)) or match_key(title)).split()[:KEY_WORDS])

    known = [words(paper.title) for paper in papers] or [words(candidate.title)]
    return words(item.title) > max(known)


def _joins(source: WatchSource, item: Item, candidate: TopicCandidate) -> bool | None:
    """Whether the item is about this candidate's draft, whose name agrees with its own.

    Many drafts amend one act under one name, so the name alone does not say it
    (ADR 0218, amendment 2026-12-26). ``True`` is certain (the same bill number or
    register case), ``None`` is likely, ``False`` is another draft.
    """
    papers = list(candidate.items.all())
    bills = {p.external_id for p in papers if p.source == WatchSource.RIIGIKOGU}
    if source == WatchSource.RIIGIKOGU and bills:
        return False  # two bills are two drafts, whatever they are called
    marks = {mark for p in papers if (mark := riigikogu.bill_mark(p.title)) is not None}
    mark = riigikogu.bill_mark(item.title)
    if mark is not None and marks:
        return mark in marks

    days = [p.occurred_on for p in papers if p.occurred_on is not None]
    days = days or [timezone.localdate(candidate.listed_at)]
    quiet = (
        min(abs((item.occurred_on - day).days) for day in days)
        if item.occurred_on is not None
        else None
    )
    if quiet is not None and quiet > DRAFT_LIFE_DAYS:
        return False
    case = _case(source, item.detail)
    if case is not None and any(_case(p.source, p.detail) == case for p in papers):
        return True
    if quiet is None:
        # When it came is not known: its name alone files it under no row nobody is shown.
        return False if _hidden(candidate) else None
    if source == WatchSource.RIIGIKOGU or _AGAIN.search(item.title):
        return None
    if quiet > SAME_ROUND_DAYS:
        return False
    if _hidden(candidate) and _names_more(item, papers, candidate):
        return False
    return None


def _candidate_for(source: WatchSource, item: Item, key: str) -> TopicCandidate | None:
    """The candidate of the same draft, or ``None``: a certain one, else the newest likely one."""
    if not key:
        return None
    likely = None
    for candidate in (
        TopicCandidate.objects.filter(match_key__startswith=key.split()[0])
        .prefetch_related("items")
        .order_by("-listed_at")
    ):
        if not _same_draft(key, candidate.match_key):
            continue
        joins = _joins(source, item, candidate)
        if joins:
            return candidate
        if joins is None and likely is None:
            likely = candidate
    return likely


# -- reading -----------------------------------------------------------------------


class _WordFailed(list[Item]):
    """The answer of one sweep word that failed while the source's other word read:
    no rows, and the error, which `shortfalls` puts on the run (W4-04)."""

    def __init__(self, word: str, error: FetchError):
        super().__init__()
        self.word = word
        self.error = error


def _each_word(search: Callable[[str], Any], words: tuple[str, ...] = SWEEP_WORDS) -> list[Any]:
    """One answer per word. A word that fails keeps the other words'
    rows and is said on the run; only every word failing is the source's error."""
    answers: list[Any] = []
    errors: list[FetchError] = []
    for word in words:
        try:
            answers.append(search(word))
        except FetchError as error:
            errors.append(error)
            answers.append(_WordFailed(word, error))
    if len(errors) == len(words):
        raise errors[0]
    return answers


def _was_read(source: WatchSource, run: SweepRun) -> bool:
    """Whether the run read the register to the end of its window, as its log says."""
    for error in run.errors or []:
        if not isinstance(error, dict):
            continue
        if error.get("katkes"):
            return False
        if error.get("ajapiir") and source.value in error.get("lugemata", [source.value]):
            return False
        if error.get("allikas") == source.label and (
            not error.get("osaline") or error.get("otsisõna")
        ):
            return False
    return True


@dataclass(frozen=True)
class _Owed:
    """What a register's missed nights left unread: from ``since`` on, and for each search
    word not read to the end the page to read on from."""

    since: dt.date
    pages: dict[str, int]


#: Each register the sweep searches by word, in the order it reads them.
_SEARCHED: tuple[tuple[WatchSource, Any, Any, tuple[str, ...]], ...] = (
    (WatchSource.HTM_REGISTER, pdr, pdr.HTM, SWEEP_WORDS),
    (WatchSource.KLIM_REGISTER, pdr, pdr.KLIM, SWEEP_WORDS),
    (WatchSource.ADR_JDM, adr, adr.JDM, ADR_SWEEP_WORDS),
    (WatchSource.ADR_MKM, adr, adr.MKM, ADR_SWEEP_WORDS),
    (WatchSource.ADR_RAM, adr, adr.RAM, ADR_SWEEP_WORDS),
    (WatchSource.ADR_SOM, adr, adr.SOM, ADR_SWEEP_WORDS),
    (WatchSource.ADR_KUM, adr, adr.KUM, ADR_SWEEP_WORDS),
    (WatchSource.ADR_KAM, adr, adr.KAM, ADR_SWEEP_WORDS),
)
_WORDS = {source: words for source, _module, _register, words in _SEARCHED}


def _left_over(source: WatchSource, run: SweepRun) -> _Owed | None:
    """What the run itself wrote as still to be read of this register."""
    for error in run.errors or []:
        if isinstance(error, dict) and error.get("allikas") == source.label and "jätkub" in error:
            left = error["jätkub"]
            return _Owed(dt.date.fromisoformat(left["algus"]), dict(left["lehed"]))
    return None


def _owed(source: WatchSource, *, today: dt.date, tonight: SweepRun | None = None) -> _Owed | None:
    """What this register still owes beyond the usual window, as the runs' logs say."""
    usual = today - dt.timedelta(days=SWEEP_DAYS)
    earliest = today - dt.timedelta(days=CATCH_UP_DAYS)
    runs = SweepRun.objects.filter(started_at__date__gte=earliest).order_by("-started_at")
    if tonight is not None:
        runs = runs.exclude(pk=tonight.pk)
    last: dt.date | None = None
    left: _Owed | None = None
    newest = True
    for run in runs:
        last = timezone.localdate(run.started_at)
        if run.finished_at is not None and _was_read(source, run):
            left = _left_over(source, run)
            break
        newest = False
    if last is None:
        return None
    # The night of ``last`` read (or would have read) up to the day it started.
    start = last - dt.timedelta(days=SWEEP_DAYS - 1)
    if left is not None and newest and start >= usual:
        return _Owed(max(earliest, left.since), left.pages)
    if left is not None:
        start = min(start, left.since)
    if start >= usual:
        return None
    return _Owed(max(earliest, start), dict.fromkeys(_WORDS.get(source, ("",)), 1))


def _sources(since: dt.date) -> Iterator[tuple[WatchSource, Any]]:
    """Each source and the call that reads it: one answer per query (a `Found`, or a
    plain list from a stand-in). The call raises `FetchError` when nothing was read."""
    yield WatchSource.RIIGIKOGU, lambda: [riigikogu.recent_drafts(since)]
    for source, module, register, words in _SEARCHED:
        yield (
            source,
            lambda m=module, r=register, w=words: _each_word(
                lambda word: m.search_all(r, word, since=since), w
            ),
        )


def _read_owed(source: WatchSource, owed: _Owed) -> tuple[list[Any], _Owed | None]:
    """Up to `CATCH_UP_PAGES` more pages a word of what is owed; the answers, and the rest."""
    if source == WatchSource.RIIGIKOGU:
        return [riigikogu.recent_drafts(owed.since)], None
    module, register = next((m, r) for s, m, r, _words in _SEARCHED if s == source)
    answers: list[Any] = []
    left: dict[str, int] = {}
    for word, page in owed.pages.items():
        try:
            found = module.search_all(
                register, word, since=owed.since, first_page=page, max_pages=CATCH_UP_PAGES
            )
        except FetchError as error:
            answers.append(_WordFailed(word, error))
            left[word] = page
            continue
        answers.append(found)
        following = getattr(found, "next_page", None)
        if following is not None:
            left[word] = following
    return answers, _Owed(owed.since, left) if left else None


def _catch_up(record: SweepRun, read: list[WatchSource], today: dt.date, marks: Any) -> None:
    """After every register's usual window: what the registers read tonight still owe.

    Runs in the time the step has left, so a long outage never costs a register its usual
    night, and what is not reached is written on the run for the next night to go on with.
    """
    for source in read:
        owed = _owed(source, today=today, tonight=record)
        if owed is None:
            continue
        rest: _Owed | None = owed
        said: list[str] = []
        why = http.OUT_OF_TIME
        time_left = http.remaining()
        spare = None if time_left is None else time_left - CATCH_UP_LEAVES
        if spare is None or spare > 0:
            try:
                with http.run_deadline(spare):
                    answers, rest = _read_owed(source, owed)
                items = [item for answer in answers for item in answer]
                with transaction.atomic():
                    new, listed = store(source, items, since=owed.since, marks=marks)
                record.items_new += new
                record.candidates_new += listed
                said = shortfalls(source, answers, since=owed.since)
            except FetchError as error:
                rest, why = owed, _error_text(error)
            except Exception as error:
                logger.exception("register sweep: catching up %s", source)
                rest, why = owed, _error_text(error)
        if rest is None and not said:
            continue
        line: dict[str, Any] = {
            "allikas": source.label,
            "viga": "; ".join(said) or f"{owed.since:%d.%m.%Y}: {why}",
            "osaline": True,
        }
        if rest is not None:
            line["jätkub"] = {"algus": rest.since.isoformat(), "lehed": rest.pages}
        record.errors.append(line)


def shortfalls(source: WatchSource, answers: list[Any], *, since: dt.date) -> list[str]:
    """What the source's answers say was left unread this night (audit INTB-01/02).

    A row that could not be read, a row with no readable date (the window drops
    it), and a source that counted more than it gave inside the window. The PDR
    search ignores dates and counts every match ever: its page fell short only
    when even its oldest row is inside the window.
    """
    unread = undated = 0
    beyond: list[str] = []
    every_match_ever = source in (WatchSource.HTM_REGISTER, WatchSource.KLIM_REGISTER)
    failed: list[str] = []
    for answer in answers:
        if isinstance(answer, _WordFailed):
            failed.append(f"«{answer.word}»: {_error_text(answer.error)}")
            continue
        if not isinstance(answer, Found):
            continue
        unread += answer.unread
        undated += answer.undated
        if not answer.short:
            continue
        reaches_back = answer.oldest is not None and answer.oldest < since
        if every_match_ever and reaches_back:
            continue
        if every_match_ever:
            # The count is every match ever, not the window's: say what is known
            # — the newest rows read did not reach back to the window's start.
            beyond.append(
                f"loeti {answer.rows} uusimat dokumenti, mis ei ulatunud tagasi "
                f"{since:%d.%m.%Y}-ni; vanemad jäid lugemata"
            )
        else:
            beyond.append(
                f"loeti {answer.rows} dokumenti {answer.reported or 0}-st, ülejäänud jäid lugemata"
            )
    lines = []
    if unread:
        lines.append(f"{unread} rida vastuses ei olnud loetav")
    if undated:
        lines.append(f"{undated} real ei olnud loetavat kuupäeva")
    lines.extend(beyond)
    lines.extend(failed)
    return lines


def _watched_marks() -> set[tuple[int, str]]:
    """The bills («973 SE») the open Teemad already name in their titles."""
    marks = set()
    for title in Matter.objects.filter(is_open=True, deleted_at__isnull=True).values_list(
        "title", flat=True
    ):
        mark = riigikogu.bill_mark(title)
        if mark is not None:
            marks.add(mark)
    return marks


def _belongs_to_a_teema(source: WatchSource, item: Item, marks: set[tuple[int, str]]) -> bool:
    """Already the business of the per-Teema watch (ADR 0217): not a new topic."""
    if riigikogu.bill_mark(item.title) in marks:
        return True
    if source == WatchSource.RIIGIKOGU:
        uuid = item.external_id.removeprefix("draft:")
        if WatchTarget.objects.filter(source=source, identifier=uuid).exists():
            return True
    # What a Teema's own search came upon and the model called unrelated is no Teema's
    # business, unless a person put it on that Teema all the same (owner, 27.12.2026).
    return (
        WatchFinding.objects.filter(target__source=source, external_id=item.external_id[:200])
        .exclude(
            relevance=Relevance.UNRELATED,
            status__in=[
                FindingStatus.PENDING,
                FindingStatus.DISMISSED,
                FindingStatus.BASELINE,
            ],
        )
        .exists()
    )


def _reopen_if_it_moved(candidate: TopicCandidate, source: WatchSource) -> bool:
    """A dismissed draft comes back when it reaches the Riigikogu (ADR 0218 §5).

    One still waiting but folded is judged again then, as the bill it has become.
    """
    if source != WatchSource.RIIGIKOGU:
        return False
    folded = candidate.status == CandidateStatus.NEW and candidate.strength in FOLDED
    if candidate.status != CandidateStatus.DISMISSED and not folded:
        return False
    if candidate.items.filter(source=WatchSource.RIIGIKOGU).exists():
        return False
    now = timezone.now()
    if folded:
        candidate.strength = Strength.UNJUDGED
        candidate.reason = ""
        candidate.listed_at = now
        candidate.save(update_fields=["strength", "reason", "listed_at", "updated_at"])
        return True
    candidate.reopened_at = now
    _back_on_the_list(candidate, now)
    return True


def reopen_for_an_invitation(candidate: TopicCandidate) -> TopicCandidate:
    """A dismissed draft koda is now invited to comment on waits again (ADR 0218 §5).

    The caller asks once per invitation. A draft that became a Teema or joined one
    stays decided. ``reopened_at`` is left alone: the row reads it as «jõudis Riigikokku».
    """
    locked = TopicCandidate.objects.select_for_update().get(pk=candidate.pk)
    if locked.status == CandidateStatus.DISMISSED:
        _back_on_the_list(locked, timezone.now())
    return locked


def returned_for_an_invitation(candidate: TopicCandidate) -> bool:
    """Whether an invitation is what last put this waiting draft on the list.

    The invitation is recorded and the draft listed again in one save, so the
    draft is older than the letter's record and was listed after it. A draft
    that was waiting already keeps its earlier `listed_at`, and one made for the
    letter is younger. Reads `invitations`, which the page fetches once.
    """
    return candidate.listed_at != candidate.reopened_at and any(
        candidate.created_at < invitation.created_at <= candidate.listed_at
        for invitation in candidate.invitations.all()
    )


def _back_on_the_list(candidate: TopicCandidate, now: dt.datetime) -> None:
    candidate.status = CandidateStatus.NEW
    candidate.strength = Strength.UNJUDGED
    candidate.listed_at = now
    candidate.decided_by = None
    candidate.decided_at = None
    candidate.save(
        update_fields=[
            "status",
            "strength",
            "listed_at",
            "reopened_at",
            "decided_by",
            "decided_at",
            "updated_at",
        ]
    )


def store(
    source: WatchSource, items: list[Item], *, since: dt.date, marks: set[tuple[int, str]]
) -> tuple[int, int]:
    """Keep the documents not seen before; ``(new documents, candidates put on the list)``."""
    new = listed = 0
    for item in items:
        if item.occurred_on is None or item.occurred_on < since:
            continue
        external_id = item.external_id[:200]
        if CandidateItem.objects.filter(source=source, external_id=external_id).exists():
            continue
        if _belongs_to_a_teema(source, item, marks):
            continue
        key = match_key(item.title)
        candidate = _candidate_for(source, item, key)
        if candidate is None:
            # A bill or a decision before the Riigikogu is never one place's act.
            noise = source != WatchSource.RIIGIKOGU and administrative(item.title)
            candidate = TopicCandidate.objects.create(
                title=item.title[:500] or "(pealkirjata)",
                match_key=key,
                strength=Strength.NONE if noise else Strength.UNJUDGED,
                reason=ADMINISTRATIVE_REASON if noise else "",
            )
            listed += 1
        elif _reopen_if_it_moved(candidate, source):
            listed += 1
        CandidateItem.objects.create(
            candidate=candidate,
            source=source,
            external_id=external_id,
            title=item.title[:500] or "(pealkirjata)",
            occurred_on=item.occurred_on,
            url=item.url[:1000],
            detail=item.detail[:300],
        )
        new += 1
    return new, listed


# -- one run -----------------------------------------------------------------------


@contextmanager
def _one_run_at_a_time() -> Iterator[None]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [RUN_LOCK])
        (taken,) = cursor.fetchone()
    if not taken:
        raise DomainError(ALREADY_RUNNING)
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [RUN_LOCK])


def _error_text(error: BaseException) -> str:
    if isinstance(error, FetchError):
        return str(error)[:300]
    return f"{type(error).__name__}: {error}"[:300]


def _read_register(
    record: SweepRun,
    source: WatchSource,
    read: Callable[[], list[Any]],
    outcomes: dict[WatchSource, str],
    since: dt.date,
    marks: set[tuple[int, str]],
    today: dt.date,
) -> bool:
    """Read one register, store what is new and write its night in ``outcomes``.

    Returns whether the register, or one of its search words, met a passing fault
    (`http.may_pass`), so that asking once more may help.
    """
    from app.register_watch import coverage

    try:
        answers = read()
        items = [item for answer in answers for item in answer]
        with transaction.atomic():
            new, listed = store(source, items, since=since, marks=marks)
    except Exception as error:
        if not isinstance(error, FetchError):
            logger.exception("register sweep: %s", source)
        record.errors.append({"allikas": source.label, "viga": _error_text(error)})
        outcomes[source] = _error_text(error)
        return http.may_pass(error)
    record.sources_read += 1
    silent = coverage.is_silent(source, answers, today=today)
    outcomes[source] = coverage.SILENT if silent else ""
    failed = [answer.error for answer in answers if isinstance(answer, _WordFailed)]
    missing = shortfalls(source, answers, since=since)
    if missing:
        # What was read is kept; what was not is said, so the night
        # is partial rather than a clean «nothing new» (INTB-01/02).
        said = {"allikas": source.label, "viga": "; ".join(missing), "osaline": True}
        if failed:
            # One of the search words was not read: next night reaches back.
            said["otsisõna"] = True
        record.errors.append(said)
    record.items_new += new
    record.candidates_new += listed
    return any(http.may_pass(error) for error in failed)


def _second_try(
    record: SweepRun,
    source: WatchSource,
    read: Callable[[], list[Any]],
    outcomes: dict[WatchSource, str],
    since: dt.date,
    marks: set[tuple[int, str]],
    today: dt.date,
) -> None:
    """Ask a register once more, before the model and the bell, which run once for the night.

    The better of the two answers stands: a second try that fails outright leaves the
    first one's words, count and error line as they were.
    """
    before = list(record.errors)
    first = outcomes[source]
    counted = record.sources_read
    first_line = next(e for e in before if e.get("allikas") == source.label)
    was_read = bool(first_line.get("osaline"))
    _read_register(record, source, read, outcomes, since, marks, today)
    if record.sources_read == counted:
        record.errors = before
        outcomes[source] = first
        return
    record.errors.remove(first_line)
    if was_read:
        record.sources_read = counted


def sweep(*, use_ai: bool = True, ai_client: Any = None, today: dt.date | None = None) -> SweepRun:
    """Read every register once for new drafts, judge the unjudged, tell the readers.

    A register that fails is written in the run's log and the others are still
    read; one that met a passing fault is then asked once more. A failure of the
    run itself closes it as stopped before it is raised.
    """
    from app.register_watch import candidate_notices, candidates_ai, coverage

    today = today or timezone.localdate()
    with _one_run_at_a_time():
        record = SweepRun.objects.create(started_at=timezone.now())
        usage = candidates_ai.Usage()
        since = today - dt.timedelta(days=SWEEP_DAYS)
        try:
            marks = _watched_marks()
            #: Each register's night: its error, or "" when it was read (ADR 0278).
            outcomes: dict[WatchSource, str] = {}
            #: Registers that met a passing fault: asked once more after the others.
            again: list[tuple[WatchSource, Any]] = []
            for source, read in _sources(since):
                if http.out_of_time():
                    # The nightly step's time is spent (ADR 0231): one line, and
                    # the rest is read next night.
                    left = [s.value for s in WatchSource if s not in outcomes]
                    record.errors.append(
                        {
                            "viga": f"Otsing peatus: {http.OUT_OF_TIME}",
                            "ajapiir": True,
                            "lugemata": left,
                        }
                    )
                    break
                if _read_register(record, source, read, outcomes, since, marks, today):
                    again.append((source, read))
            for source, read in again:
                if http.out_of_time():
                    break
                _second_try(record, source, read, outcomes, since, marks, today)
            coverage.record_night(outcomes, today=today)
            owing = [source for source, error in outcomes.items() if error in ("", coverage.SILENT)]
            _catch_up(record, owing, today, marks)
            _take_off_what_a_teema_covers(record)
            if use_ai:
                try:
                    candidates_ai.judge_unjudged(usage, client=ai_client)
                except Exception as error:
                    logger.exception("register sweep: judging")
                    record.errors.append({"allikas": "Claude", "viga": _error_text(error)})
            with transaction.atomic():
                candidate_notices.notify(
                    worth_telling()
                    .filter(
                        listed_at__gte=record.started_at,
                        items__occurred_on__gte=today - dt.timedelta(days=BELL_DAYS),
                    )
                    .count()
                )
        except BaseException as error:
            record.errors.append({"viga": f"Otsing katkes: {_error_text(error)}", "katkes": True})
            _close(record, usage)
            raise
        _close(record, usage)
    return record


def _take_off_what_a_teema_covers(record: SweepRun) -> None:
    """Before the model and the bell: neither is asked about a draft a Teema already covers."""
    from app.register_watch import already_teema

    try:
        _done, failed = already_teema.reconcile()
    except Exception as error:
        logger.exception("register sweep: matching the list with the Teemad")
        record.errors.append({"viga": f"Teemadega võrdlemine: {_error_text(error)}"})
        return
    if failed:
        record.errors.append({"viga": f"Teemadega võrdlemine: {failed} eelnõu jäi sidumata"})


def _close(record: SweepRun, usage: Any) -> None:
    record.ai_calls = usage.calls
    record.ai_input_tokens = usage.input_tokens
    record.ai_output_tokens = usage.output_tokens
    record.ai_model = usage.model[:80]
    record.ai_judged = usage.judged
    record.ai_failures = usage.failures
    if usage.failures:
        record.errors.append(
            {
                "allikas": "Claude",
                "viga": f"{usage.failures} päringut ebaõnnestus: {usage.last_failure}",
            }
        )
    if getattr(usage, "topics_left_out", 0):
        from app.register_watch import candidates_ai

        # The cap on Teemad offered for a link, recorded on the run rather than
        # only logged (audit HR-09): a number, never a title.
        record.errors.append(
            {
                "allikas": "Claude",
                "viga": (
                    f"{usage.topics_left_out} avatud teemat jäi mudelile pakkumata "
                    f"(pakutakse {candidates_ai.TOPICS_SHOWN} uusimat)"
                ),
            }
        )
    record.finished_at = timezone.now()
    record.save()


# -- the reader's side -------------------------------------------------------------


def waiting() -> QuerySet[TopicCandidate]:
    """The list: candidates nobody has decided, newest first."""
    return TopicCandidate.objects.filter(status=CandidateStatus.NEW).order_by("-listed_at", "pk")


def worth_telling() -> QuerySet[TopicCandidate]:
    """What the bell and Osakond count: not folded, and named (a title that says which draft).

    A candidate the Riigikogu invited koda on is always worth telling, whatever the
    model's verdict and whether the model ran at all (ADR 0225 §6).
    """
    from django.db.models import Q

    invited = Q(invitations__isnull=False)
    return waiting().filter((~Q(strength__in=FOLDED) & ~Q(match_key="")) | invited).distinct()


def _lock_new(candidate: TopicCandidate) -> TopicCandidate:
    locked = TopicCandidate.objects.select_for_update().get(pk=candidate.pk)
    if locked.status != CandidateStatus.NEW:
        raise DomainError(ALREADY_DECIDED)
    return locked


def _decide(candidate: TopicCandidate, status: CandidateStatus, actor: Any, matter: Any) -> None:
    candidate.status = status
    candidate.matter = matter
    candidate.decided_by = actor
    candidate.decided_at = timezone.now()
    candidate.save(update_fields=["status", "matter", "decided_by", "decided_at", "updated_at"])


@transaction.atomic
def dismiss(candidate: TopicCandidate, *, actor: Any) -> TopicCandidate:
    """«Märgi loetuks». It returns only if the draft later reaches the
    Riigikogu, or the Riigikogu later invites koda to comment on it."""
    locked = _lock_new(candidate)
    _decide(locked, CandidateStatus.DISMISSED, actor, None)
    return locked


def judging_exhausted(candidate: TopicCandidate) -> bool:
    """Waiting «Hindamata» with every model attempt spent (INTB-14)."""
    from app.register_watch.candidates_ai import MAX_ATTEMPTS

    return (
        candidate.status == CandidateStatus.NEW
        and candidate.strength == Strength.UNJUDGED
        and bool(candidate.match_key)
        and candidate.ai_attempts >= MAX_ATTEMPTS
    )


@transaction.atomic
def retry_judging(candidate: TopicCandidate, *, actor: Any) -> TopicCandidate:
    """«Hinda uuesti»: the model may be asked about this candidate again (INTB-14).

    Only for a candidate waiting «Hindamata» whose `MAX_ATTEMPTS` are spent, and
    **once**: the attempts go back to 0 and `ai_retry_at` / `ai_retry_by` record
    who did it and when — the candidate's own audit of the act; a second press
    is refused. Nothing is judged here: the next nightly sweep asks the model,
    at most `MAX_ATTEMPTS` more times. The strength stays «Hindamata» until an
    answer gives one; nothing is classified by a person's press."""
    locked = _lock_new(candidate)
    if locked.ai_retry_at is not None:
        raise DomainError(RETRY_ALREADY_USED)
    if not judging_exhausted(locked):
        raise DomainError(RETRY_NOT_EXHAUSTED)
    locked.ai_attempts = 0
    locked.ai_retry_at = timezone.now()
    locked.ai_retry_by = actor
    locked.save(update_fields=["ai_attempts", "ai_retry_at", "ai_retry_by", "updated_at"])
    logger.info(
        "register sweep: candidate %s sent for judging again by user %s",
        locked.pk,
        getattr(actor, "pk", None),
    )
    return locked


def _link_items(candidate: TopicCandidate, matter: Any, actor: Any) -> int:
    """Write the candidate's register addresses on the Teema as `Menetluse link`s."""
    from app.matters.enums import ProceduralLinkKind
    from app.matters.workspace import add_matter_procedural_link

    written = 0
    seen: set[str] = set()
    for item in candidate.items.exclude(url="").order_by("-occurred_on", "pk"):
        if item.url in seen:
            continue
        seen.add(item.url)
        kind = (
            ProceduralLinkKind.RIIGIKOGU
            if item.source == WatchSource.RIIGIKOGU
            else ProceduralLinkKind.MINISTRY_REGISTER
        )
        label = (item.detail.split(" · ")[0] or item.title)[:120]
        add_matter_procedural_link(
            matter=matter, author=actor, kind=kind, url=item.url, label=label
        )
        written += 1
        if written == MAX_LINKS:
            break
    return written


def _tie_bills(candidate: TopicCandidate, matter: Any, actor: Any) -> None:
    """A candidate's Riigikogu bills become the Teema's followed bills (ADR 0224 §2).

    The person's «Seo» or «Uus teema» is the confirmation: the tie is by the bill's
    UUID, so the Teema is followed whatever its title says.

    **Nothing while the Riigikogu monitoring is off** (`bills.switched_on`, ADR 0224
    «What the switch disables»): a `LINKED` tie is read every night by the existing
    register watch, so tying here would switch the new following on through the
    candidate workflow. The candidate is attached or adopted exactly as before.
    """
    import uuid as uuid_module

    from app.riigikogu import bills
    from app.riigikogu.models import Bill

    if not bills.switched_on():
        return

    for external in candidate.items.filter(source=WatchSource.RIIGIKOGU).values_list(
        "external_id", flat=True
    ):
        try:
            key = uuid_module.UUID(external.removeprefix("draft:"))
        except ValueError:
            continue
        bill = Bill.objects.filter(uuid=key).first()
        if bill is None:
            bill = Bill.objects.create(uuid=key, title=candidate.title[:1000])
        try:
            bills.link(matter, bill, actor=actor)
        except DomainError:
            continue


@transaction.atomic
def attach(candidate: TopicCandidate, matter: Any, *, actor: Any) -> TopicCandidate:
    """«Seo olemasolevaga»: the documents become the existing Teema's `Menetluse link`s."""
    locked = _lock_new(candidate)
    _link_items(locked, matter, actor)
    _tie_bills(locked, matter, actor)
    _decide(locked, CandidateStatus.ATTACHED, actor, matter)
    return locked


@transaction.atomic
def adopt_if_new(candidate: TopicCandidate, matter: Any, *, actor: Any) -> bool:
    """After Uus teema was saved from the candidate: link its documents, close it.

    A candidate somebody decided meanwhile is left as it is (``False``): the
    Teema just saved stands either way. From the next night the per-Teema
    watch (ADR 0217) follows the new Teema by its title like any other.
    """
    locked = TopicCandidate.objects.select_for_update().get(pk=candidate.pk)
    if locked.status != CandidateStatus.NEW:
        return False
    _link_items(locked, matter, actor)
    _tie_bills(locked, matter, actor)
    _decide(locked, CandidateStatus.ADDED, actor, matter)
    return True


def for_create(user: Any, pk: Any) -> TopicCandidate | None:
    """The candidate Uus teema was opened from, if this person may still add it."""
    from app.register_watch import candidate_notices

    if not pk or not candidate_notices.may_decide(user):
        return None
    try:
        return waiting().filter(pk=pk).first()
    except (ValueError, TypeError, ValidationError):
        return None


#: Words a covering letter opens with before it names the draft.
_LEADING = frozenset(
    "arvamus tagasiside seisukoht seisukoha ettepanekud kooskõlastamiseks kooskõlastus".split()
)
#: The word that ends a draft's own name, as it is written in the Teema title.
_DRAFT_WORDS = (("eelnõu", "eelnõu"), ("väljatöötamiskavatsus", "väljatöötamiskavatsus"))


def draft_name(title: str) -> str:
    """A covering letter's title cut to the draft it is about.

    «Arvamus riigihangete seaduse muutmise väljatöötamiskavatsusele» becomes
    «Riigihangete seaduse muutmise väljatöötamiskavatsus»; «Spordiseaduse
    täiendamise seaduse eelnõu kooskõlastamine» becomes «… seaduse eelnõu». A
    title that does not name a draft before the word is returned as it was.
    """
    words = (title or "").split()
    while words and words[0].casefold().strip(":") in _LEADING:
        words = words[1:]
    for index, word in enumerate(words):
        folded = word.casefold()
        for stem, plain in _DRAFT_WORDS:
            if folded.startswith(stem) and index > 0:
                named = " ".join([*words[:index], plain])
                return named[0].upper() + named[1:]
    return title


def _teema_title(candidate: TopicCandidate) -> str:
    """The Riigikogu's name for the bill when it has one (it carries «NNN SE»), else the draft's."""
    bill = candidate.items.filter(source=WatchSource.RIIGIKOGU).order_by("-occurred_on").first()
    return (bill.title if bill is not None else draft_name(candidate.title))[:1000]


def create_initial(candidate: TopicCandidate) -> dict[str, Any]:
    """Uus teema's starting values: title, sender, the day it appeared."""
    from app.organisations.models import Organisation

    initial: dict[str, Any] = {"title": _teema_title(candidate)}
    name = sender_name(candidate)
    if name:
        sender = Organisation.objects.filter(name=name).first()
        if sender is not None:
            initial["source_organisations"] = [sender.pk]
    first = candidate.items.exclude(occurred_on=None).order_by("occurred_on").first()
    if first is not None:
        initial["received_date"] = first.occurred_on
    return initial


#: Who sends a draft round, as the registers write the name.
_SENDS_DRAFTS = re.compile(r"ministeerium$|^Riigikantselei$")
#: A paper about somebody else's draft: its sender is not the draft's.
_ABOUT_A_DRAFT = re.compile(
    r"arvamus(?!e avald)|tagasiside|seisuko|ettepanek|tähelepanek|märkus|vastus|resolutsioon",
    re.IGNORECASE,
)


def sender_name(candidate: TopicCandidate) -> str:
    """Who sent the draft round, when its papers say so, else ``""``.

    A bill comes from the Riigikogu. A ministry's draft reaches several registers as an
    incoming letter («… · Sissetulev kiri · Kaitseministeerium»): the first day's incoming
    letters must all name one sender. The register a paper stands in is its receiver, which
    is why it is never the answer (owner, 2026-12-28).
    """
    items = list(candidate.items.all())
    if any(item.source == WatchSource.RIIGIKOGU for item in items):
        return "Riigikogu"
    letters = []
    for item in items:
        parts = [part.strip() for part in item.detail.split(" · ")]
        if (
            item.occurred_on is not None
            and len(parts) > 2
            and parts[1] == "Sissetulev kiri"
            and not _ABOUT_A_DRAFT.search(item.title)
        ):
            letters.append((item.occurred_on, parts[-1]))
    if not letters:
        return ""
    first = min(day for day, _name in letters)
    senders = {name for day, name in letters if day == first}
    if len(senders) != 1:
        return ""
    sender = senders.pop()
    return sender if _SENDS_DRAFTS.search(sender) else ""


# -- is it working ------------------------------------------------------------------

#: The sweep is a step of the nightly cycle (ADR 0229), after the register watch;
#: its first run is due by `nightly_schedule.step_due`. A finished run older than
#: this is missed: a night is 23-25 hours across a change of offset, and the sweep may
#: finish up to its finish-by after the cycle starts, so 25 h + 6 h = 31 h.
STALE_AFTER = dt.timedelta(hours=25) + dt.timedelta(hours=6)
#: A run unfinished after this long was stopped from outside.
ABANDONED_AFTER = dt.timedelta(hours=3)


def _installed_at() -> dt.datetime | None:
    from django.db.migrations.recorder import MigrationRecorder

    row = (
        MigrationRecorder.Migration.objects.filter(
            app="register_watch", name="0004_topic_candidates"
        )
        .only("applied")
        .first()
    )
    return row.applied if row is not None else None


def _first_run_due(since: dt.datetime) -> dt.datetime:
    """The sweep's finish-by in the first nightly cycle at or after ``since``."""
    from app.core import nightly_schedule

    return nightly_schedule.step_due("register-sweep", since)


def sweep_health(now: dt.datetime | None = None) -> Any:
    """Did the sweep run, finish and read anything? For `production_status` (ADR 0218 §1).

    Off (the sweep or fetching switched off) is green ``off``. Red when the newest
    run stopped, when no run finished in 30 hours, or when the last run read no
    register. With no run yet it is green until the first scheduled run after
    the release was due, then red ``never run`` (as ADR 0217 §9).
    """
    from app.register_watch.watch import Health, run_summary

    if not enabled() or not getattr(settings, "REGISTER_WATCH_FETCH", False):
        return Health(True, "off")
    now = now or timezone.now()
    latest = SweepRun.objects.order_by("-started_at").first()
    if latest is not None:
        stopped = any(isinstance(e, dict) and e.get("katkes") for e in latest.errors) or (
            latest.finished_at is None and latest.started_at < now - ABANDONED_AFTER
        )
        if stopped:
            return Health(False, "last run stopped before its end", "Viimane otsing katkes.")
    finished = SweepRun.objects.filter(finished_at__isnull=False).order_by("-finished_at").first()
    if finished is None:
        installed = _installed_at()
        if installed is not None and now < _first_run_due(installed):
            return Health(True, "first run in progress" if latest else "not run yet")
        return Health(False, "never run", "Uute eelnõude otsing pole veel käinud.")
    if finished.finished_at is None or finished.finished_at < now - STALE_AFTER:
        return Health(False, "no finished run in 30 h", "Üle 30 tunni pole otsing lõpuni jõudnud.")
    if finished.sources_read == 0 and finished.errors:
        return Health(
            False,
            f"last run read no source ({len(finished.errors)} errors)",
            "Viimane otsing ei saanud lugeda ühtki registrit.",
        )
    return Health(True, run_summary(list(finished.errors or []), int(finished.ai_failures or 0)))


def run_problem(run: SweepRun | None, now: dt.datetime | None = None) -> str:
    """What the «Uued eelnõud» page says beside the newest run's time, or ``""``.

    A stopped run, a run that read no register, registers that could not be read
    and registers read only in part are named, so an empty list after such a
    night is not taken for a clean one (audit INTB-03). The model's own failures
    are left to Haldus: they do not change what the registers gave.
    """
    if run is None:
        return ""
    now = now or timezone.now()
    errors = [e for e in run.errors or [] if isinstance(e, dict)]
    if any(e.get("katkes") for e in errors) or (
        run.finished_at is None and run.started_at < now - ABANDONED_AFTER
    ):
        return "Viimane otsing katkes; registrid võisid jääda lugemata."
    if run.finished_at is None:
        return "Otsing käib."
    sources = [e for e in errors if e.get("allikas") and e.get("allikas") != "Claude"]
    # Named, not only counted (owner, 29.12.2026), each once and in the order it was read.
    failed = list(dict.fromkeys(str(e["allikas"]) for e in sources if not e.get("osaline")))
    partial = list(dict.fromkeys(str(e["allikas"]) for e in sources if e.get("osaline")))
    if run.sources_read == 0 and (failed or errors):
        return "Viimane otsing ei saanud lugeda ühtki registrit."
    said = []
    if failed:
        said.append(
            f"{len(failed)} {'register' if len(failed) == 1 else 'registrit'} jäi lugemata "
            f"({', '.join(failed)})"
        )
    if partial:
        said.append(
            f"{len(partial)} registri "
            + ("vastus jäi" if len(partial) == 1 else "vastused jäid")
            + f" poolikuks ({', '.join(partial)})"
        )
    if any(e.get("ajapiir") for e in errors):
        said.append("otsing peatus ajapiiril")
    if not said:
        return ""
    return "Viimane otsing jäi poolikuks: " + ", ".join(said) + "."
