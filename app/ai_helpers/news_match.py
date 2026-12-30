"""Koda.ee news and overviews, and the Teemad they are about: the suggestions (docs/adr/0283
§9, §13).

A suggestion is loaded (`load`), waits on Haldus → «Ootab otsust», and on «Jah» becomes the
same `Ülevaade / uudis` record a lawyer adds by hand, filed as the person who said so. An
article already on any Teema is never suggested, and one a lawyer adds while the suggestion
waits stops waiting by itself (KO, 27.12.2026: «if not added by lawyer»).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from app.ai_helpers import suggestions
from app.ai_helpers.enums import ProposalStatus, SuggestionAction, SuggestionKind
from app.ai_helpers.models import NewsMatch
from app.core.errors import DomainError
from app.matters.enums import WebsiteOverviewKind, WebsiteOverviewStatus
from app.matters.locks import lock_matter_for_write
from app.matters.models import Matter, MatterWebsiteOverview
from app.matters.publication_kind import classify_publication_url
from app.matters.removal import remove_matter_record
from app.matters.website_overview_services import plan_website_overview, publish_website_overview

ALREADY = "See ettepanek on juba otsustatud."
NO_TEEMA = "Vali vähemalt üks teema."


def address_key(url: str) -> str:
    """The same page, however its address was written: no scheme, «www.», query, fragment or
    trailing slash, and koda.ee's older «/uudised/…» as today's «/et/uudised/…»."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return ""
    host = (parts.hostname or "").removeprefix("www.")
    path = parts.path.rstrip("/").lower()
    if host == "koda.ee" and path.startswith("/uudised/"):
        path = f"/et{path}"
    return f"{host}{path}"


def kind_of(match: NewsMatch) -> str:
    """`Ülevaade` or `Uudis`, as the page's address says."""
    return classify_publication_url(match.url) or WebsiteOverviewKind.NEWS


def filed() -> set[str]:
    """Every koda.ee page that is on some Teema now."""
    rows = MatterWebsiteOverview.objects.live().filter(
        status=WebsiteOverviewStatus.PUBLISHED,
        url__icontains="koda.ee",
        matter__deleted_at__isnull=True,
    )
    return {address_key(url) for url in rows.order_by().values_list("url", flat=True)}


def visible_to(user: Any) -> QuerySet[NewsMatch]:
    """The suggestions whose every Teema this reader may open: one naming a Teema they may
    not is left out whole, so that nothing on the page hints at it."""
    offered = NewsMatch.matters.through.objects.filter(matter__deleted_at__isnull=True)
    seen = Matter.objects.visible_to(user)
    return NewsMatch.objects.filter(pk__in=offered.values("newsmatch")).exclude(
        pk__in=offered.exclude(matter__in=seen.values("pk")).values("newsmatch")
    )


def waiting(rows: QuerySet[NewsMatch]) -> QuerySet[NewsMatch]:
    return rows.filter(status=ProposalStatus.PENDING).exclude(address__in=filed())


def lock(pk: Any) -> None:
    """The Teemad first, in one order, then the suggestion (`app/matters/locks.py`)."""
    offered = NewsMatch.matters.through.objects.filter(
        newsmatch=pk, matter__deleted_at__isnull=True
    )
    for matter_id in offered.order_by("matter").values_list("matter", flat=True):
        lock_matter_for_write(matter_id)
    NewsMatch.objects.select_for_update().filter(pk=pk).first()


def _undecided(match: NewsMatch) -> NewsMatch:
    locked = NewsMatch.objects.select_for_update().get(pk=match.pk)
    if locked.status != ProposalStatus.PENDING:
        raise DomainError(ALREADY)
    return locked


def _decide(match: NewsMatch, status: str, actor: Any) -> None:
    match.status = status
    match.decided_by = actor
    match.decided_at = timezone.now() if actor is not None else None
    match.save(update_fields=["status", "decided_by", "decided_at", "updated_at"])


@transaction.atomic
def accept(match: NewsMatch, *, actor: Any, matters: Iterable[Matter]) -> NewsMatch:
    """File the article on ``matters``, some or all of those suggested. A closed Teema too:
    most articles are about finished ones (docs/adr/0283 §9)."""
    locked = _undecided(match)
    if locked.address in filed():
        # Added by hand on some Teema since the page was drawn.
        raise DomainError(ALREADY)
    # The default manager leaves deleted Teemad out.
    offered = {matter.pk for matter in locked.matters.all()}
    chosen = [matter for matter in matters if matter.pk in offered]
    if not chosen:
        raise DomainError(NO_TEEMA)
    made = []
    for matter in chosen:
        overview = plan_website_overview(matter=matter, actor=actor, kind=kind_of(locked))
        publish_website_overview(
            overview=overview,
            url=locked.url,
            published_on=locked.published_on,
            title=locked.title,
            actor=actor,
        )
        made.append(str(overview.pk))
    _decide(locked, ProposalStatus.ACCEPTED, actor)
    suggestions.log(
        SuggestionKind.NEWS,
        locked.pk,
        chosen[0].pk,
        SuggestionAction.ACCEPT,
        actor,
        after={"overviews": made},
    )
    return locked


@transaction.atomic
def dismiss(match: NewsMatch, *, actor: Any) -> NewsMatch:
    locked = _undecided(match)
    _decide(locked, ProposalStatus.DISMISSED, actor)
    suggestions.log(SuggestionKind.NEWS, locked.pk, _first(locked), SuggestionAction.DISMISS, actor)
    return locked


@transaction.atomic
def edit(match: NewsMatch, *, actor: Any, matters: Iterable[Matter]) -> NewsMatch:
    """«Muuda»: other Teemad for the article; the suggestion keeps waiting."""
    locked = _undecided(match)
    chosen = list(matters)
    if not chosen:
        raise DomainError(NO_TEEMA)
    before = sorted(str(one.pk) for one in locked.matters.all())
    after = sorted({str(one.pk) for one in chosen})
    if before == after:
        return locked
    locked.matters.set(chosen)
    suggestions.log(
        SuggestionKind.NEWS,
        locked.pk,
        chosen[0].pk,
        SuggestionAction.EDIT,
        actor,
        {"matters": before},
        {"matters": after},
    )
    return locked


@transaction.atomic
def take_back(match: NewsMatch, *, actor: Any) -> NewsMatch:
    """«Võta tagasi»: the suggestion waits again; what it filed goes, while it is untouched."""
    locked = NewsMatch.objects.select_for_update().get(pk=match.pk)
    if locked.status not in (ProposalStatus.ACCEPTED, ProposalStatus.DISMISSED):
        raise DomainError(suggestions.NOT_DECIDED)
    was = locked.status
    if was == ProposalStatus.ACCEPTED:
        accepted = suggestions.last_acceptance(SuggestionKind.NEWS, locked.pk)
        made = accepted.after.get("overviews", []) if accepted is not None else []
        # What was filed on a Teema deleted for good since went with it: not a change here.
        made = MatterWebsiteOverview.objects.filter(pk__in=made).values_list("pk", flat=True)
        rows = list(
            MatterWebsiteOverview.objects.live().filter(
                pk__in=made,
                url=locked.url,
                title=locked.title,
                published_on=locked.published_on,
                kind=kind_of(locked),
            )
        )
        if not made or len(rows) != len(made):
            raise DomainError(suggestions.CHANGED_SINCE)
        for row in rows:
            remove_matter_record(
                matter_id=row.matter_id,
                kind_key="ulevaade",
                record_id=row.pk,
                actor=actor,
                closed_too=True,
            )
    _decide(locked, ProposalStatus.PENDING, None)
    suggestions.log(
        SuggestionKind.NEWS,
        locked.pk,
        _first(locked),
        SuggestionAction.UNDO,
        actor,
        before={"status": was},
    )
    return locked


def clear_reasons_of(matter_id: Any) -> int:
    """A Teema deleted for good: a suggestion left with no other Teema loses the words that
    said why it was made (docs/adr/0165 §5); how many. The article itself is public."""
    others = NewsMatch.matters.through.objects.filter(matter__deleted_at__isnull=True)
    return (
        NewsMatch.objects.filter(
            pk__in=NewsMatch.matters.through.objects.filter(matter=matter_id).values("newsmatch")
        )
        .exclude(pk__in=others.values("newsmatch"))
        .update(reason="", same_file="", updated_at=timezone.now())
    )


def _first(match: NewsMatch) -> Any:
    """The Teema a history row is kept under."""
    return match.matters.order_by("pk").values_list("pk", flat=True).first()


# -- loading -------------------------------------------------------------------------------


@dataclass
class Article:
    url: str
    title: str
    published_on: dt.date
    matters: list[Matter]
    reason: str = ""
    same_file: str = ""


@dataclass
class Loaded:
    added: int = 0
    #: On a Teema already.
    filed: int = 0
    #: Suggested before, whatever was answered.
    known: int = 0
    addresses: list[str] = field(default_factory=list)


@transaction.atomic
def load(articles: Iterable[Article]) -> Loaded:
    """Store the suggestions that are new. One already answered is never asked again."""
    done = Loaded()
    on_file = filed()
    known = set(NewsMatch.objects.values_list("address", flat=True))
    for article in articles:
        key = address_key(article.url)
        if key in on_file:
            done.filed += 1
        elif key in known:
            done.known += 1
        else:
            match = NewsMatch.objects.create(
                url=article.url,
                address=key,
                title=article.title,
                published_on=article.published_on,
                reason=article.reason,
                same_file=article.same_file,
            )
            match.matters.set(article.matters)
            known.add(key)
            done.added += 1
            done.addresses.append(key)
    return done
