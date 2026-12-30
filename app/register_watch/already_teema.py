"""A draft on «Uued eelnõud» that a Teema already covers leaves the list (ADR 0218, 2026-12-28).

The sweep leaves out what belongs to a Teema when a paper first arrives. A Teema
made later, from Lovable or by a lawyer, was never compared with the list. This
compares them, every night and when «Uus teema» is saved, and acts only on a
**certain** match with exactly one open Teema:

* the same Riigikogu number («1122 SE») in both titles;
* a bill of the draft already tied to the Teema (`TargetOrigin.LINKED`);
* the same full name, the Teema received within `NAME_DAYS` of one of the draft's
  papers. Many drafts amend one act under one name, so for those the topic in
  brackets must agree as well.

Two different numbers are never one draft, a draft with a number is never matched
by name, and the model's suggestion (`related_matter`) counts for nothing.

Nothing is deleted: the draft is `ATTACHED` with `auto_match` saying why and what
was written, shown under «Juba teemana olemas», and «Too tagasi» (`bring_back`)
undoes all of it for good.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from app.core.errors import DomainError
from app.matters.models import Matter
from app.register_watch import auto_links, outbound
from app.register_watch.models import (
    CandidateStatus,
    TargetOrigin,
    TopicCandidate,
    WatchSource,
    WatchTarget,
)
from app.register_watch.sources import riigikogu

logger = logging.getLogger(__name__)

NUMBER, LINKED, NAME = "NUMBER", "LINKED", "NAME"
#: How far a Teema's received date may lie from the nearest of the draft's papers.
NAME_DAYS = 30
NOT_BROUGHT_BACK = "Seda eelnõu ei saa nimekirja tagasi tuua."

_NUMBER = re.compile(r"\b\d{1,4}\s*(?:SE|OE|AE|UA|EL)\b")
_BRACKETS = re.compile(r"\(([^)]*)\)")
_QUOTED = re.compile(r"[„“”\"«»]([^„“”\"«»]{6,})[„“”\"«»]")
_WORD = re.compile(r"[0-9a-zõäöüšž]+")
#: A title that amends a law, whose name alone does not say which draft it is.
_AMENDS_A_LAW = re.compile(r"seadus.*(muut|täiend)", re.IGNORECASE | re.DOTALL)
#: A title that changes or repeals an act: a quoted name in it is the act's, not the draft's.
_CHANGES = re.compile(r"muut|täiend|kehtetuks", re.IGNORECASE)
#: Words of the covering letter or the stage, never of the draft's own name.
_COVERING = frozenset(
    """
    eelnõu eelnõud eelnõule eelnõust eelnõuga vtk väljatöötamiskavatsus
    väljatöötamiskavatsuse väljatöötamiskavatsusele väljatöötamiskavatsust seadus seaduse
    kooskõlastamine kooskõlastamiseks kooskõlastamisele esitamine esitamise edastamine
    arvamus arvamuse avaldamiseks avaldamine menetlus menetlemine riigikogus riigikogu
    riigikantselei resolutsioon ettepanekud ettepanek seisukoht seisukohad ühisseisukoht
    tagasiside kohta märkustega parandatud versioon
    """.split()
)


def _words(text: str) -> list[str]:
    """The words of a name, without covering words and with one ending each."""
    found = []
    for word in _WORD.findall(text.casefold()):
        if word in _COVERING:
            continue
        if word in ("määruse", "määrusele"):
            word = "määrus"
        found.append(re.sub(r"mis(?:e|el|eks|ele|est)$", "mine", word))
    return found


def _plain(title: str) -> str:
    """The title without its bill number and without the sender ADR adds after «_»."""
    return _NUMBER.sub(" ", title or "").split("_")[0]


def names(title: str) -> set[str]:
    """What the title calls the draft, joined into one string each (spaces do not count)."""
    plain = _plain(title)
    found = {"".join(_words(_BRACKETS.sub(" ", plain)))}
    if not _CHANGES.search(_QUOTED.sub(" ", plain)):
        # «Taristuministri määruse „Nõuded ehitusprojektile“ eelnõu»: the quoted part.
        for quoted in _QUOTED.findall(plain):
            words = _words(quoted)
            if len(words) > 1:
                found.add("".join(words))
    return found - {""}


def _topics(title: str) -> set[str]:
    """The topics given in brackets: «(kaitseväekohustuse korralduse ajakohastamine)»."""
    found = [_words(part) for part in _BRACKETS.findall(_NUMBER.sub("", title or ""))]
    return {"".join(words) for words in found if len(words) > 1}


def same_name(one: str, other: str) -> bool:
    if not names(one) & names(other):
        return False
    a, b = _topics(one), _topics(other)
    if _AMENDS_A_LAW.search(one) or _AMENDS_A_LAW.search(other):
        return bool(a & b)
    return not (a and b) or bool(a & b)


@dataclass(frozen=True)
class Draft:
    """What a candidate says about its draft, read once."""

    titles: tuple[str, ...]
    marks: frozenset[tuple[int, str]]
    bills: frozenset[str]
    days: tuple[dt.date, ...]

    @classmethod
    def of(cls, candidate: TopicCandidate) -> Draft:
        items = list(candidate.items.all())
        titles = (candidate.title, *(item.title for item in items))
        return cls(
            titles=titles,
            marks=frozenset(m for t in titles if (m := riigikogu.bill_mark(t)) is not None),
            bills=frozenset(
                item.external_id.removeprefix("draft:")
                for item in items
                if item.source == WatchSource.RIIGIKOGU
            ),
            days=tuple(item.occurred_on for item in items if item.occurred_on is not None),
        )


def basis(draft: Draft, *, title: str, received: dt.date | None, tied: Iterable[str]) -> str:
    """Why the draft is certainly this Teema's, or ``""``."""
    mark = riigikogu.bill_mark(title)
    if mark is not None and mark in draft.marks:
        return NUMBER
    if draft.bills & set(tied):
        return LINKED
    if draft.marks or draft.bills or received is None:
        return ""
    if not any(abs((day - received).days) <= NAME_DAYS for day in draft.days):
        return ""
    return NAME if any(same_name(one, title) for one in draft.titles) else ""


def teemad() -> QuerySet[Matter]:
    """The Teemad a draft may be matched to: open, unrestricted, not TEST, not deleted."""
    return outbound.sendable_topics()


def _ties(matters: Iterable[Matter]) -> dict[Any, set[str]]:
    ties: dict[Any, set[str]] = {}
    for matter_id, identifier in WatchTarget.objects.filter(
        matter__in=[matter.pk for matter in matters],
        source=WatchSource.RIIGIKOGU,
        origin=TargetOrigin.LINKED,
        active=True,
    ).values_list("matter_id", "identifier"):
        ties.setdefault(matter_id, set()).add(identifier)
    return ties


def _fits(
    drafts: list[tuple[TopicCandidate, Draft]], matters: list[Matter]
) -> list[tuple[TopicCandidate, Draft, list[tuple[Matter, str]]]]:
    """Each draft at least one of ``matters`` fits, with those Teemad and why."""
    ties = _ties(matters)
    found = []
    for candidate, draft in drafts:
        fits = [
            (matter, why)
            for matter in matters
            if (
                why := basis(
                    draft,
                    title=matter.title,
                    received=matter.received_date,
                    tied=ties.get(matter.pk, ()),
                )
            )
        ]
        if fits:
            found.append((candidate, draft, fits))
    return found


def certain_matches(
    candidates: Iterable[TopicCandidate], matters: Iterable[Matter] | None = None
) -> list[tuple[TopicCandidate, Matter, str]]:
    """Each draft certainly covered by one open Teema, and why. Reads only.

    ``matters`` narrows what may be answered, never what is compared: a draft that two
    open Teemad fit is nobody's, whichever of them was asked about. The other Teemad are
    read only when one of ``matters`` fits a draft, so an ordinary «Uus teema» stays cheap.
    """
    drafts = [(candidate, Draft.of(candidate)) for candidate in candidates]
    wanted = None
    if drafts and matters is not None:
        wanted = {matter.pk for matter in matters}
        own = _fits(drafts, list(teemad().filter(pk__in=wanted)))
        drafts = [(candidate, draft) for candidate, draft, _fit in own]
    if not drafts:
        return []
    return [
        (candidate, *fits[0])
        for candidate, _draft, fits in _fits(drafts, list(teemad()))
        if len(fits) == 1 and (wanted is None or fits[0][0].pk in wanted)
    ]


def _open_to_matching() -> QuerySet[TopicCandidate]:
    from app.register_watch.candidates import waiting

    return waiting().filter(kept_apart_at__isnull=True).prefetch_related("items")


def _write_links(candidate: TopicCandidate, matter: Matter) -> list[str]:
    """The draft's register addresses on the Teema; never one it holds or a person removed."""
    from app.matters.enums import ProceduralLinkKind
    from app.matters.workspace import add_matter_procedural_link
    from app.register_watch.candidates import MAX_LINKS

    taken, live = auto_links._taken(matter)
    written: list[str] = []
    for item in candidate.items.exclude(url="").order_by("-occurred_on", "pk"):
        if live + len(written) >= MAX_LINKS:
            break
        if item.url in taken or not auto_links._register_link(item.url):
            continue
        taken.add(item.url)
        result = add_matter_procedural_link(
            matter=matter,
            author=None,
            kind=(
                ProceduralLinkKind.RIIGIKOGU
                if item.source == WatchSource.RIIGIKOGU
                else ProceduralLinkKind.MINISTRY_REGISTER
            ),
            url=item.url,
            label=auto_links._label(item.detail.split(" · ")[0] or item.title),
            automatic=True,
        )
        written.append(str(result.record.pk))
    return written


def _tie_bills(candidate: TopicCandidate, matter: Matter) -> list[str]:
    """The draft's bills the Teema was never tied to; a tie a person ended stays ended."""
    from app.register_watch.candidates import _tie_bills as tie

    def held() -> set[str]:
        return {
            str(pk)
            for pk in WatchTarget.objects.filter(
                matter=matter, source=WatchSource.RIIGIKOGU
            ).values_list("pk", flat=True)
        }

    bills = {
        external.removeprefix("draft:")
        for external in candidate.items.filter(source=WatchSource.RIIGIKOGU).values_list(
            "external_id", flat=True
        )
    }
    if (
        not bills
        or WatchTarget.objects.filter(
            matter=matter, source=WatchSource.RIIGIKOGU, identifier__in=bills
        ).exists()
    ):
        return []
    before = held()
    tie(candidate, matter, None)
    return sorted(held() - before)


@transaction.atomic
def _attach(candidate: TopicCandidate, matter: Matter, why: str) -> bool:
    from app.register_watch.candidates import _decide

    locked = TopicCandidate.objects.select_for_update().get(pk=candidate.pk)
    if locked.status != CandidateStatus.NEW or locked.kept_apart_at is not None:
        return False  # somebody decided it meanwhile
    locked.auto_match = {
        "basis": why,
        "links": _write_links(locked, matter),
        "ties": _tie_bills(locked, matter),
    }
    locked.save(update_fields=["auto_match", "updated_at"])
    _decide(locked, CandidateStatus.ATTACHED, None, matter)
    return True


def _release_orphans() -> int:
    """A matched draft whose Teema was deleted waits on the list again."""
    return (
        TopicCandidate.objects.filter(status=CandidateStatus.ATTACHED, auto_match__isnull=False)
        .filter(Q(matter__isnull=True) | Q(matter__deleted_at__isnull=False))
        .update(
            status=CandidateStatus.NEW,
            matter=None,
            auto_match=None,
            decided_at=None,
            updated_at=timezone.now(),
        )
    )


def reconcile() -> tuple[int, int]:
    """The nightly pass: ``(drafts taken off the list, drafts that failed)``.

    Each draft is its own transaction, so one failure leaves the others done.
    """
    _release_orphans()
    done = failed = 0
    for candidate, matter, why in certain_matches(_open_to_matching()):
        try:
            done += _attach(candidate, matter, why)
        except Exception:
            logger.exception("register sweep: matching candidate %s", candidate.pk)
            failed += 1
    return done, failed


def match_new_teema(matter: Matter, *, actor: Any) -> int:
    """After «Uus teema» was saved: the drafts it certainly covers, and its empty sender.

    All or nothing, and never the reason a Teema is not saved: what fails here is
    left to the nightly pass.
    """
    try:
        with transaction.atomic():
            return _match_new_teema(matter, actor=actor)
    except Exception:
        logger.exception("Uus teema: matching the waiting drafts with %s", matter.pk)
        return 0


def _match_new_teema(matter: Matter, *, actor: Any) -> int:
    from app.matters.matter_edit_services import set_organisations
    from app.organisations.models import Organisation
    from app.register_watch.candidates import sender_name

    done = 0
    senders: set[str] = set()
    for candidate, found, why in certain_matches(_open_to_matching(), [matter]):
        if _attach(candidate, found, why):
            done += 1
            senders.add(sender_name(candidate))
    senders.discard("")
    if len(senders) == 1 and not matter.source_organisations.exists():
        sender = Organisation.objects.filter(name=senders.pop()).first()
        if sender is not None:
            set_organisations(matter=matter, source_organisations=[sender], actor=actor)
    return done


def matched(user: Any) -> QuerySet[TopicCandidate]:
    """«Juba teemana olemas»: what the rule took off the list, while its Teema is open."""
    return (
        TopicCandidate.objects.filter(
            status=CandidateStatus.ATTACHED,
            auto_match__isnull=False,
            matter__in=Matter.objects.visible_to(user).filter(is_open=True, deleted_at=None),
        )
        .select_related("matter")
        .prefetch_related("items")
        .order_by("-decided_at", "pk")
    )


@transaction.atomic
def bring_back(candidate: TopicCandidate, *, actor: Any) -> TopicCandidate:
    """«Too tagasi»: the match was wrong. What it wrote on the Teema comes off, and the
    draft waits on the list again and is never matched by itself any more."""
    from app.matters.models import MatterProceduralLink
    from app.matters.removal import remove_matter_record
    from app.riigikogu import bills

    locked = TopicCandidate.objects.select_for_update().get(pk=candidate.pk)
    written, matter_id = locked.auto_match, locked.matter_id
    if locked.status != CandidateStatus.ATTACHED or written is None or matter_id is None:
        raise DomainError(NOT_BROUGHT_BACK)
    for link in MatterProceduralLink.objects.filter(
        pk__in=written.get("links", []), matter_id=matter_id, removed_at__isnull=True
    ):
        remove_matter_record(
            matter_id=matter_id, kind_key="menetluslink", record_id=link.pk, actor=actor
        )
    for target in WatchTarget.objects.filter(pk__in=written.get("ties", []), matter_id=matter_id):
        bills.unlink(target, actor=actor)
    locked.status = CandidateStatus.NEW
    locked.matter = None
    locked.auto_match = None
    locked.decided_by = None
    locked.decided_at = None
    locked.kept_apart_at = timezone.now()
    locked.kept_apart_by = actor
    locked.save()
    return locked
