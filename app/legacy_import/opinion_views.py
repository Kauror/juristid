"""The opinion-archive reconciliation queue.

An operator surface under `/haldus/`, not a lawyer's. Roughly two thirds of the
archive cannot be filed deterministically, and several hundred pending migration
decisions in the middle of a lawyer's navigation is not a feature (Stage-2H
brief 62).

**The queue ties a letter to its Matter, and nothing more.** The archive's
load, which turned a confirmed sending into a Submission, is gone (docs/adr/0019,
amendment 2026-12-27), so the queue no longer offers to confirm one.

Every decision is idempotent. A reviewer who clicks twice, or whose browser
retries a POST, changes the same row to the same state.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe

from app.core.errors import DomainError
from app.legacy_import import opinion_links
from app.legacy_import.opinion_access import (
    may_read_archive,
    require_opinion_queue_operator,
)
from app.legacy_import.opinion_archive import OpinionMatchCandidate
from app.legacy_import.opinion_enums import (
    IRREVERSIBLE_CANDIDATE_STATES,
    ArchiveLinkBasis,
    OpinionCandidateState,
    OpinionMatchClass,
)


def _require_administrator(request: HttpRequest) -> None:
    """Reconciliation is migration work, and migration work is administrative.

    Technical administration does not on its own open ordinary restricted
    business content; what it opens is this queue, whose rows deliberately show
    filenames, dates and references rather than document text (AGENTS.md,
    brief 62, 71).

    Delegated to `may_use_opinion_queue` rather than compared here, so that the
    browse page deciding whether to *offer* this queue and this view deciding
    whether to *serve* it read the same rule. P3.3 widened who may read the
    archive without widening this, and two copies of "who works the queue" that
    agree today are two copies that can stop agreeing (docs/adr/0028).
    """
    require_opinion_queue_operator(request.user)


@require_safe
@login_required
def opinion_queue(request: HttpRequest) -> HttpResponse:
    """What the reconciliation could not settle, with its evidence beside it."""
    _require_administrator(request)
    state = request.GET.get("olek") or OpinionCandidateState.PENDING
    match_class = request.GET.get("klass") or ""

    candidates = OpinionMatchCandidate.objects.select_related(
        # `decided_by` is rendered beside every decided row. Without it here the
        # page issues one query per row the moment anything but PENDING is
        # selected — 200 of them, on a surface whose whole point is working
        # through a backlog.
        "item",
        "matter",
        "decided_by",
    ).prefetch_related("item__metadata_rows")
    if state:
        candidates = candidates.filter(state=state)
    if match_class:
        candidates = candidates.filter(match_class=match_class)

    counts = _pending_counts_by_class()
    shown = list(candidates[:200])
    return render(
        request,
        "legacy_import/opinion_queue.html",
        {
            "rows": queue_rows(shown, request.user),
            "total": candidates.count(),
            "counts": counts,
            "state": state,
            "match_class": match_class,
            "classes": OpinionMatchClass.choices,
            "states": OpinionCandidateState.choices,
            # The archive is business content (docs/adr/0181): an administrator
            # reads it only through a break-glass grant, so the link is offered
            # only to somebody it would open for, never as a door to a 403.
            "can_read_archive": may_read_archive(request.user),
            "nav_active": "haldus",
        },
    )


@dataclass(frozen=True)
class QueueRow:
    """One candidate, and the Matter it proposes as this reviewer may see it.

    ``matter`` is ``None`` both where no Matter is proposed and where the one
    proposed is not readable by this reviewer; ``hidden`` tells the two apart
    without naming anything. Technical administration is not business access
    (docs/adr/0005): a queue row pointing at a RESTRICTED Matter used to print its
    title and link its id (ENG-067). The same shape `archive_detail` uses
    (`MatterView`), so the template is never trusted to check a flag beside a
    live object.
    """

    candidate: Any
    matter: Any
    hidden: bool


def queue_rows(candidates: list[Any], user: Any) -> list[QueueRow]:
    """Wrap each candidate with its Matter as ``user`` may see it. One query."""
    from app.legacy_import.archive_views import _visible_matter_ids

    visible = _visible_matter_ids(user, [candidate.matter_id for candidate in candidates])
    return [
        QueueRow(
            candidate=candidate,
            matter=candidate.matter if candidate.matter_id in visible else None,
            hidden=candidate.matter_id is not None and candidate.matter_id not in visible,
        )
        for candidate in candidates
    ]


def _pending_counts_by_class() -> dict[str, int]:
    """How much unreviewed work each class still holds. One query, not seven.

    Every class is present in the result whether or not it has rows, because
    the filter row above reads these counts and a class that vanished from the
    strip would look like a class that does not exist rather than one that is
    finished.
    """
    tally: dict[str, int] = dict.fromkeys(OpinionMatchClass.values, 0)
    rows = (
        OpinionMatchCandidate.objects.filter(state=OpinionCandidateState.PENDING)
        .order_by()
        .values("match_class")
        .annotate(total=Count("id"))
    )
    for row in rows:
        if row["match_class"] in tally:
            tally[row["match_class"]] = row["total"]
    return tally


@login_required
@require_http_methods(["POST"])
def opinion_decide(request: HttpRequest, pk: Any) -> HttpResponse:
    """Record one decision, exactly once."""
    _require_administrator(request)
    candidate = get_object_or_404(
        OpinionMatchCandidate.objects.select_related("item__binary", "matter"), pk=pk
    )
    if candidate.state in IRREVERSIBLE_CANDIDATE_STATES:
        # The queue only renders decision controls on a PENDING row, so this is
        # a crafted or stale post rather than a click — and "not offered in the
        # interface" is not a guard. An APPLIED row is named by a canonical
        # Submission as its justification and a SUPERSEDED one is the record of
        # a belief that was replaced; a decision written over either leaves the
        # provenance chain describing something that is no longer true.
        messages.error(
            request,
            f"Kandidaat on olekus „{candidate.get_state_display()}“ ja seda ei saa uuesti "
            "otsustada. Vajadusel tuleb kanooniline kirje eraldi tagasi võtta.",
        )
        return redirect("legacy_import:opinion_queue")

    handlers = {
        "link": _link_to_matter,
        "reject": lambda c, r: _mark(c, r, OpinionCandidateState.REJECTED),
        "duplicate": lambda c, r: _mark(c, r, OpinionCandidateState.DUPLICATE),
        "not-opinion": lambda c, r: _mark(c, r, OpinionCandidateState.NOT_AN_OPINION),
    }
    handler = handlers.get(request.POST.get("decision", ""))
    if handler is None:
        messages.error(request, "Tundmatu otsus.")
        return redirect("legacy_import:opinion_queue")

    try:
        message = handler(candidate, request)
    except (ValueError, DomainError) as error:
        messages.error(request, str(error))
        return redirect("legacy_import:opinion_queue")

    messages.success(request, message)
    return redirect("legacy_import:opinion_queue")


def _reviewer(request: HttpRequest) -> Any:
    """The signed-in person, as the model wants them.

    Every view here is ``@login_required``, so ``request.user`` is a real User —
    but the type checker sees the ``AnonymousUser`` union that the decorator
    cannot narrow, and a cast at each call site is worse than one helper that
    says why.
    """
    return request.user


#: The one answer for a Matter this reviewer cannot link to — absent, deleted,
#: malformed, or restricted beyond what they may read. One sentence for all of
#: them, so the queue is not a way to learn which (ENG-067).
MATTER_NOT_FOUND = "Valitud teemat ei leitud."

#: Why an archive file cannot be settled on a TEST Matter (QA-STATS-04).
TEST_MATTER_REFUSED = "Arhiivifaili ei saa siduda testandmete teemaga."


def _chosen_matter(candidate: OpinionMatchCandidate, request: HttpRequest) -> Any:
    """The Matter a decision names, resolved only among those this reviewer may read.

    Through `visible_to`, like every other Matter read: a crafted post naming a
    RESTRICTED Matter used to link the letter to it and answer with its
    reference (ENG-067), and a malformed id reached the ORM as a 500.
    """
    from app.matters.enums import MatterDataClass
    from app.matters.models import Matter

    raw = request.POST.get("matter") or candidate.matter_id
    if not raw:
        raise ValueError("Tuleb valida teema.")
    try:
        matter_id = uuid.UUID(str(raw))
    except ValueError as error:
        raise ValueError(MATTER_NOT_FOUND) from error
    matter = Matter.objects.visible_to(request.user).filter(pk=matter_id).first()
    if matter is None:
        raise ValueError(MATTER_NOT_FOUND)
    if matter.data_class == MatterDataClass.TEST:
        # The archive is Koda's real correspondence. Settling a letter on a
        # TEST Matter would put real evidence on a development record and count
        # a test as archive coverage (QA-STATS-04, docs/adr/0024).
        raise ValueError(TEST_MATTER_REFUSED)
    return matter


@transaction.atomic
def _link_to_matter(candidate: OpinionMatchCandidate, request: HttpRequest) -> str:
    """Tie the letter to the Matter without claiming it was sent.

    The useful middle answer. "This file belongs to this matter" and "Koda sent
    this on this date" are different claims, and a reviewer who can make the
    first should not have to make the second in order to record it (brief 26).

    The tie is the archive's own link, as «Seo teemaga» on the letter's page makes it, so
    the letter reads on the Teema at once. A catalogue row whose file was never loaded has
    nothing to tie and keeps the decision alone.
    """
    matter = _chosen_matter(candidate, request)
    candidate.review_approves_submission = False
    _mark(candidate, request, OpinionCandidateState.LINKED, matter=matter)
    if candidate.item.binary is not None:
        opinion_links.link_matter(
            binary=candidate.item.binary,
            matter=matter,
            basis=ArchiveLinkBasis.REVIEWED,
            actor=_reviewer(request),
            item=candidate.item,
            candidate=candidate,
            note=candidate.decision_note,
        )
    return f"Fail märgiti teema {matter.display_reference or matter.title[:40]} juurde."


def _mark(
    candidate: OpinionMatchCandidate,
    request: HttpRequest,
    state: str,
    *,
    matter: Any = None,
) -> str:
    candidate.state = state
    candidate.decided_by = _reviewer(request)
    candidate.decided_at = timezone.now()
    candidate.decision_note = (request.POST.get("note") or "")[:2000]
    if matter is not None:
        candidate.matter = matter
    candidate.save(
        update_fields=[
            "state",
            "decided_by",
            "decided_at",
            "decision_note",
            "matter",
            "review_approves_submission",
            "reviewed_sent_date",
            "updated_at",
        ]
    )
    return f"Märgitud: {candidate.get_state_display()}."
