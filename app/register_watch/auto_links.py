"""`Menetluse link`s the nightly register watch adds by itself (docs/adr/0244).

The watch (ADR 0217) already finds, for each open Teema, the Riigikogu bill and
the register documents that carry the draft's own tähis («837 SE»). A lawyer
used to copy those addresses into the Teema's `Menetluse link` card by hand.
This adds them, and only these, under rules that keep it safe to leave running:

* **Exact match only.** The Teema's title names the bill's tähis, the watch's
  source for it is the one created *from the title* (`TargetOrigin.TITLE`), and
  a register document counts only when its own title carries the same tähis.
  A phrase match, a model's judgement or a lawyer's own search word never
  qualifies. The Riigikogu's own page counts because that target was resolved
  from the exact number and kind.
* **Open Teemad the watch may search** (`watch.watched_matters`): never a
  restricted or TEST Teema, never a closed one.
* **Add-only.** An address the Teema already holds is left alone, and so is one
  a lawyer *removed*: removal is a decision, and the watch does not reverse it.
  Nothing is corrected, reordered or deleted. A Teema with `MAX_LINKS` live
  links gets no more.
* **Said so.** The label ends «· lisatud automaatselt» and the history event
  says it was not a person.
* **Reads only what the watch already stored.** No register is opened and no
  model is called here, so a dry run costs nothing and touches nothing.

Off by default in the nightly run (`REGISTER_AUTO_LINKS`); the command
`auto_link_registers` always starts as a dry run.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass

from django.conf import settings

from app.core.errors import DomainError
from app.matters.enums import ProceduralLinkKind
from app.matters.models import (
    PROCEDURAL_LINK_LABEL_MAX_LENGTH,
    Matter,
    MatterProceduralLink,
)
from app.register_watch import watch
from app.register_watch.candidates import MAX_LINKS
from app.register_watch.models import (
    FindingStatus,
    Relevance,
    TargetOrigin,
    WatchFinding,
    WatchSource,
    WatchTarget,
)
from app.register_watch.sources import riigikogu
from app.register_watch.sources.http import ALLOWED_HOSTS

logger = logging.getLogger(__name__)

SUFFIX = " · lisatud automaatselt"
#: The registers' own hosts, plus the Riigikogu's public pages (the API host is not one).
LINK_HOSTS = ALLOWED_HOSTS | {"www.riigikogu.ee"}


def _register_link(url: str) -> bool:
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and parts.netloc in LINK_HOSTS and not parts.username


def enabled() -> bool:
    return bool(getattr(settings, "REGISTER_AUTO_LINKS", False))


@dataclass(frozen=True)
class Proposal:
    matter: Matter
    kind: str
    url: str
    label: str

    def __str__(self) -> str:
        return f"{self.matter.display_reference}  {self.kind}  {self.url}  ({self.label})"


def _label(text: str) -> str:
    room = PROCEDURAL_LINK_LABEL_MAX_LENGTH - len(SUFFIX)
    return text.strip()[:room].rstrip() + SUFFIX


def _taken(matter: Matter) -> tuple[set[str], int]:
    """Every address the Teema ever held (removed ones too) and how many are live."""
    rows = list(MatterProceduralLink.objects.filter(matter=matter).values_list("url", "removed_at"))
    return {url for url, _ in rows}, sum(1 for _, removed in rows if removed is None)


def proposals_for(matter: Matter) -> list[Proposal]:
    """What the watch's stored findings let this Teema gain, in a stable order."""
    mark = riigikogu.bill_mark(matter.title)
    if mark is None:
        return []
    label = f"{mark[0]} {mark[1]}"
    taken, live = _taken(matter)
    room = MAX_LINKS - live
    found: list[Proposal] = []

    def offer(kind: str, url: str, text: str) -> None:
        if len(found) >= room or url in taken or not _register_link(url):
            return
        taken.add(url)
        found.append(Proposal(matter, kind, url, _label(text)))

    for target in WatchTarget.objects.filter(
        matter=matter, origin=TargetOrigin.TITLE, active=True, source=WatchSource.RIIGIKOGU
    ).order_by("pk"):
        # Only the bill's own page: never a search or listing address, whatever a
        # target row happens to hold.
        if target.url and target.url == riigikogu.page_url(target.identifier):
            offer(ProceduralLinkKind.RIIGIKOGU, target.url, label)
    findings = (
        WatchFinding.objects.filter(matter=matter, target__origin=TargetOrigin.TITLE)
        .exclude(status=FindingStatus.DISMISSED)
        .exclude(relevance=Relevance.UNRELATED)
        .exclude(target__source=WatchSource.RIIGIKOGU)
        .exclude(url="")
        .order_by("-occurred_on", "pk")
    )
    for finding in findings:
        if riigikogu.bill_mark(finding.title) == mark:
            offer(ProceduralLinkKind.MINISTRY_REGISTER, finding.url, finding.detail or label)
    return found


def proposals(matters: Iterable[Matter] | None = None) -> list[Proposal]:
    chosen = matters if matters is not None else watch.watched_matters()
    result: list[Proposal] = []
    for matter in chosen:
        result.extend(proposals_for(matter))
    return result


def apply(found: list[Proposal]) -> int:
    """Write the proposals; the count written. One refusal never stops the rest."""
    from app.matters.workspace import add_matter_procedural_link

    written = 0
    for one in found:
        try:
            add_matter_procedural_link(
                matter=one.matter,
                author=None,
                kind=one.kind,
                url=one.url,
                label=one.label,
                automatic=True,
            )
        except DomainError as error:
            logger.info("auto link skipped on %s: %s", one.matter.display_reference, error)
            continue
        written += 1
    return written
