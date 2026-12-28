"""One subject under its several names, for `search_everything` (docs/adr/0247, 27.12.2026).

The index finds the words it is given. Beside its rows the answer therefore names the other
searches for the same subject (`other_words`) and koda's own sent opinions about it
(`opinions_named`): by the opinion's title, its Teema's title and its summary, and by the subject
words an AI gave it (`app.ai_helpers.subjects`). Those words only lead to an opinion.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from django.db.models import F, Q

from app.core.enums import Visibility
from app.mcp_server import ids

#: Words for one subject, everyday and official: the beginnings that show a search is about it,
#: and the searches that find it. Short on purpose, and only what is the same thing.
SAME_SUBJECT: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("alampal", "miinimumpal", "töötasu alammäär"),
        ("töötasu alammäär", "alampalga", "miinimumpalk"),
    ),
    (("automaks", "mootorsõidukimaks"), ("mootorsõidukimaks", "automaks")),
    (("suhkrumaks", "magustatud joo"), ("magustatud joogi maks", "suhkrumaks")),
    (("kliimaseadus", "kliimakindla"), ("kliimakindla majanduse seadus", "kliimaseadus")),
    (("palgalõhe", "palkade läbipaist", "palga läbipaist"), ("palkade läbipaistvus", "palgalõhe")),
    (("haigusraha", "haigushüvit", "töövõimetuse hüvit"), ("töövõimetuse hüvitis", "haigusraha")),
    (("teine sammas", "teise samba", "kogumispension"), ("kogumispension", "teine sammas")),
    (("gdpr", "isikuandmete kaits"), ("isikuandmete kaitse", "GDPR")),
)


def asked(answer: Mapping[str, Any]) -> str:
    return str(answer.get("relaxed_from") or answer.get("query") or "")


#: The sent opinions one search names, and how many make its words too common to be a subject.
NEWEST = 10
TOO_COMMON = 60


def sent_day(submission: Any) -> Any:
    from django.utils import timezone

    return timezone.localtime(submission.sent_at).date()


def _stems(query: str) -> list[str]:
    """What of each word an Estonian ending leaves: «alampalk» and «alampalga» are «alampal».

    One letter less of a word that ends in a consonant and two of one that ends in a vowel. Not
    more: «automa» would find «automaatne» for «automaks» (real titles, 27.12.2026).
    """
    words = [word.strip(".,;:!?()«»\"'") for word in query.split()]
    return [
        w if w.isdigit() else w[: max(4, len(w) - (2 if w[-1].lower() in "aeiouõäöü" else 1))]
        for w in words
        if len(w) > 2
    ]


def other_words(query: str) -> list[str]:
    """The searches that find the same subject under its other names."""
    said = " ".join(query.lower().split())
    for beginnings, searches in SAME_SUBJECT:
        if any(beginning in said for beginning in beginnings):
            return [words for words in searches if words.lower() != said]
    return []


def opinions_named(user: Any, queries: Iterable[str]) -> list[Any]:
    """Koda's sent opinions that are about one of these by name, newest first.

    By the words of the title, the Teema's title and the summary, and by the subject words an AI
    gave the opinion; every word of a query: an opinion whose text only mentions them is not
    «about» them. Where the subject words name too many, the opinion's own words decide alone.
    The person's own access, without «Piiratud».
    """
    from app.core.authorization import without_restricted
    from app.submissions.models import Submission

    own, wider = Q(), Q()
    for query in queries:
        stems = _stems(query)
        if not any(len(stem) > 3 or stem.isdigit() for stem in stems):
            continue
        every, every_wider = Q(), Q()
        for stem in stems:
            here = (
                Q(title__icontains=stem)
                | Q(matter__title__icontains=stem)
                | Q(summary__icontains=stem)
            )
            every &= here
            every_wider &= here | Q(
                ~Q(final_version__document__visibility_override=Visibility.RESTRICTED),
                subjects__words__icontains=stem,
                subjects__version=F("final_version"),
            )
        own |= every
        wider |= every_wider
    if not own:
        return []
    for wanted in (wider, own):
        with without_restricted():
            rows = list(
                Submission.objects.visible_to(user)
                .historically_sent()
                .filter(wanted, matter__deleted_at__isnull=True)
                .order_by("-sent_at", "pk")[: TOO_COMMON + 1]
            )
        if len(rows) <= TOO_COMMON:
            return rows
    return []


def beside(user: Any, answer: Mapping[str, Any]) -> dict[str, Any]:
    """What `search_everything` says beside its rows: ``search_also`` and ``sent_opinions``."""
    found: dict[str, Any] = {}
    query = asked(answer)
    others = other_words(query)
    if others:
        found["search_also"] = others
    named = opinions_named(user, [query, *others])
    if named:
        found["sent_opinions"] = {
            "about": (
                "Koda's sent opinions on this subject, by the title, the Teema, the summary or "
                "the subject words an AI gave them, whatever kinds and dates were asked for. "
                "Being listed says nothing of what an opinion says: fetch it."
            ),
            "total": len(named),
            "newest": [
                {
                    "id": ids.format_source_id(ids.SUBMISSION, row.pk),
                    "title": row.title,
                    "sent": sent_day(row).isoformat(),
                }
                for row in named[:NEWEST]
            ],
        }
    return found
