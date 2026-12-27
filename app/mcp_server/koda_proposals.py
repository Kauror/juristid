"""`get_koda_proposals`: what koda asked for in its sent opinions, and what came of each ask.

The single proposals behind Statistika's «Koja ettepanekute arvestamine» (docs/adr/0264, amendment
27.12.2026), for ChatGPT and «Küsi andmetelt» alike: each with its result, whether a lawyer has
confirmed that result, and the source it rests on. The groups are `app.ai_helpers.results`', so
the totals are Statistika's for the same reader and period.

Its limits: the department's figures only, with no lawyer named and no note of theirs; opinions
sent in `COUNTED_SINCE` or later; only while the helper is on for the whole department. A place
read from a document the reader may not open is not there, and for ChatGPT nothing «Piiratud» is
(docs/adr/0282). A confirmed result and an AI reading are never added together, and every answer
carries the line that says how much is confirmed (``disclaimer``).
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from django.utils import timezone

from app.ai_helpers import results
from app.ai_helpers.enums import (
    EvidenceLevel,
    ListingState,
    Outcome,
    ProposalStage,
    ProposalStatus,
    Verdict,
)
from app.ai_helpers.models import KodaProposal, OpinionListing, ProposalOutcome
from app.mcp_server import ids, links

PER_PAGE = 20
PASSAGE_CHARS = 600

COUNTED, NOT_COUNTED, NOT_AVAILABLE = "counted", "not_counted", "not_available"
RESULTS = {"yes": Verdict.YES, "partly": Verdict.PARTLY, "no": Verdict.NO}

SWITCHED_OFF = "Koda's proposals are not available at the moment. Say so, and never say 0."
NOTE = (
    "Covers only the sent opinions that have been read for proposals. A Teema or an opinion "
    "missing here has not been read: never say that koda asked for nothing in it. Keep the two "
    "kinds of result apart and never add them: basis «confirmed» is a lawyer's answer; basis «ai» "
    "is an AI reading that waits for a lawyer, so write it as «AI: …» or «AI hinnangul». Basis "
    "«unknown» is neither a success nor a refusal. A source whose evidence is «Sisuline "
    "kokkulangevus» shows that the text agrees with koda, not that koda caused it. End the answer "
    "with the disclaimer line, word for word."
)
NOTHING = (
    "No listed proposal matches. That does not mean koda asked for nothing: say that no proposal "
    "was found among the opinions read so far, and look for the opinion itself with "
    "search_records (SUBMISSION)."
)


def before(year: int) -> str:
    return (
        f"Koda's proposals are listed only from opinions sent in {year} or later. For this period "
        "they are not counted: say so, and never say 0."
    )


def _count(answers: list[str]) -> dict[str, int]:
    return {
        "total": len(answers),
        **{name: answers.count(str(value)) for name, value in RESULTS.items()},
    }


def _source(place: ProposalOutcome | None, clip: Any) -> dict[str, Any] | None:
    if place is None:
        return None
    url = str(place.source_url or "")
    return {
        "source_title": place.source_title or None,
        "stage": place.stage_label or str(ProposalStage(place.stage).label),
        "passage": clip(place.quote, PASSAGE_CHARS) or None,
        "explanation": place.explanation or None,
        "evidence": str(EvidenceLevel(place.evidence_level).label),
        "url": (links.absolute(url) if url.startswith("/") else url) or None,
    }


def _read_opinions(user: Any, matter: Any) -> dict[str, int]:
    """How many of one Teema's sent opinions have been read for proposals."""
    from app.submissions.enums import NOT_AN_OPINION_KINDS, SubmissionStatus
    from app.submissions.models import Submission

    sent = (
        Submission.objects.visible_to(user)
        .not_deleted()
        .filter(matter=matter, status=SubmissionStatus.SENT)
        .exclude(kind__in=NOT_AN_OPINION_KINDS)
    )
    listed = OpinionListing.objects.filter(submission__in=sent, state=ListingState.DONE)
    if results.in_production():
        listed = listed.filter(mocked=False)
    return {"opinions_sent": sent.count(), "opinions_read": listed.count()}


def _chosen(user: Any, page: list[KodaProposal]) -> dict[Any, ProposalOutcome]:
    """The place each lawyer chose as the proof, where this reader may open its source."""
    keys = {p.chosen_outcome_id: p.pk for p in page if p.verdict and p.chosen_outcome_id}
    rows = ProposalOutcome.objects.filter(pk__in=keys).exclude(status=ProposalStatus.DISMISSED)
    if results.in_production():
        rows = rows.filter(mocked=False)
    return {keys[row.pk]: row for row in results.readable(user, list(rows))}


def run(
    user: Any,
    *,
    words: str | None = None,
    matter: str | None = None,
    period: str | None = None,
    year: int | None = None,
    start: str | None = None,
    end: str | None = None,
    result: str | None = None,
    basis: str | None = None,
    page: int = 1,
) -> dict[str, Any]:
    from app.mcp_server import readers
    from app.reporting import opinion_stats as stats
    from app.reporting import proposal_outcomes

    params = readers.statistics_period_params(user, period=period, year=year, start=start, end=end)
    number = readers._page_number(page)
    if not proposal_outcomes.department_wide():
        return {"status": NOT_AVAILABLE, "note": SWITCHED_OFF}
    today = timezone.localdate()
    first = dt.date(proposal_outcomes.COUNTED_SINCE, 1, 1)
    if not params:
        # Unlike the figures' tools: what was asked in one law is looked for in every year.
        params = {"periood": "vali", "alates": first.isoformat(), "kuni": today.isoformat()}
    span = stats.parse_period(params, today)
    found_in = readers.resolve_matter(user, matter) if matter else None
    answer: dict[str, Any] = {
        "status": COUNTED,
        "period": {"from": max(span.start, first).isoformat(), "to": span.end.isoformat()},
    }
    if span.end < first:
        answer["period"]["from"] = span.start.isoformat()
        return {**answer, "status": NOT_COUNTED, "note": before(proposal_outcomes.COUNTED_SINCE)}

    rows = proposal_outcomes.ledger(user, span)
    if found_in is not None:
        rows = rows.filter(matter=found_in)
        answer["matter"] = readers._matter_ref(found_in)
        answer["opinions_of_the_matter"] = _read_opinions(user, found_in)
    if words and words.strip():
        asked = readers._words(words)
        if not asked.words:
            raise readers.InvalidArgument("words must hold a word of at least two letters.")
        rows = asked.narrow(rows, "text", "quote", "provision", "matter__title")
    keyed = list(
        rows.order_by("-submission__sent_at", "submission_id", "position").values_list(
            "pk", "verdict"
        )
    )
    places = results.places(user, [pk for pk, verdict in keyed if not verdict])
    standing: list[tuple[Any, str, str]] = []
    for pk, verdict in keyed:
        guess = "" if verdict else results.guessed(places.get(pk))[0]
        standing.append((pk, results.basis_of(verdict, guess), str(verdict or guess)))
    if basis:
        standing = [row for row in standing if row[1] == basis]
    if result:
        standing = [row for row in standing if row[2] == RESULTS[result]]
    confirmed = _count([said for _, by, said in standing if by == results.CONFIRMED])
    by_ai = _count([said for _, by, said in standing if by == results.BY_AI])
    unknown = sum(1 for _, by, _said in standing if by == results.UNKNOWN)

    shown = standing[(number - 1) * PER_PAGE : number * PER_PAGE]
    proposals = {
        p.pk: p
        for p in KodaProposal.objects.filter(pk__in=[pk for pk, _, _ in shown]).select_related(
            "submission", "matter"
        )
    }
    resting = {pk: results.guessed(places[pk])[1] for pk, by, _ in shown if by == results.BY_AI}
    sources = {
        row.pk: row
        for row in ProposalOutcome.objects.filter(
            pk__in=[place.pk for place in resting.values() if place is not None]
        )
    }
    chosen = _chosen(user, list(proposals.values()))

    items = []
    for pk, by, said in shown:
        proposal = proposals[pk]
        place = chosen.get(pk)
        guessed_at = resting.get(pk)
        if guessed_at is not None:
            place = sources.get(guessed_at.pk)
        label = (
            str(Verdict(said).label)
            if said
            else proposal_outcomes.LABELS[proposal_outcomes.WITHOUT]
        )
        sent = proposal.submission.sent_at
        items.append(
            {
                "proposal": proposal.text,
                "provision": proposal.provision or None,
                "koda_words": readers._clip(proposal.quote, PASSAGE_CHARS) or None,
                "result": proposal_outcomes.ai_label(label) if by == results.BY_AI else label,
                "basis": by,
                "later_reversed": bool(place and place.outcome == Outcome.REVERSED),
                "source": _source(place, readers._clip),
                "opinion": {
                    "id": ids.format_source_id(ids.SUBMISSION, proposal.submission_id),
                    "title": proposal.submission.title,
                    "sent": timezone.localtime(sent).date().isoformat() if sent else None,
                    "url": links.submissions_url(proposal.matter),
                },
                "matter": readers._matter_ref(proposal.matter),
            }
        )
    return {
        **answer,
        "totals": {
            "total": len(standing),
            "confirmed": confirmed,
            "ai_unconfirmed": by_ai,
            "result_unknown": unknown,
        },
        "disclaimer": proposal_outcomes.standing(
            confirmed=confirmed["total"], by_ai=by_ai["total"], unknown=unknown
        ),
        "proposals": items,
        "page": number,
        "per_page": PER_PAGE,
        "has_more": readers._has_more(number, PER_PAGE, len(standing)),
        "note": NOTE if standing else f"{NOTHING} {NOTE}",
    }
