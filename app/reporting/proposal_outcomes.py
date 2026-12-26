"""«Koja ettepanekute arvestamine» on Statistika's opinions tab (docs/adr/0264; owner, 19.12.2026).

The ledger (`ai_helpers.KodaProposal`) holds koda's concrete proposals of its sent opinions;
`ProposalOutcome` what became of each at a stage. This module counts them for the department,
never for one person: the block is not drawn while the page is narrowed to a lawyer, it has no
breakdown by vastutaja, and «Minu statistika» never reads it.

Only the opinions sent in `outcomes.SINCE_YEAR` or later count, whatever the period (owner,
25.12.2026). The ledger may hold older opinions' proposals too, for the Teema's «AI» tab, but
the helper never looks up what became of those, so counted here they would read as «Vastamata».

What counts is a lawyer's mark (owner, 20.12.2026): a proposal counts once a lawyer has marked it
«Jah», «Osaliselt» or «Ei» on the Teema's «AI» tab; what the model found is only a pointer
and counts for nothing on its own, official or not. A merged or removed proposal is out of the
ledger and counts once, as the proposal it was merged into. Beside the marks the block always
shows how many proposals there are and how many are not marked yet.

«Koja arvamuste arvestamine» beside it (owner, 25.12.2026) counts the same marks two ways: the
opinions sent, and the Teemad they were sent on (`success`). The opinions are the page's own
sent opinions (`opinions.opinion_facts`), so its total is the page's «Välja saadetud arvamused»
wherever the period starts in 2026 or later.

The block is drawn only while the helper is on for the whole department (its switch lists no
Teemad and no vastutajad: a hand-checked test run over a few Teemad is never shown as the
department's figures) and the period holds at least one proposal. With the helper off the page
costs one switch lookup and nothing else.

«Küsi andmetelt» reads the same numbers through `block` and `success` with a tool of its own
(`app.stats_chat.outcome_tool`; docs/adr/0264, amendment 25.12.2026). The MCP server has none of
it: it is not in the metric catalogue (`get_metric`), not in `query_data`, and not in
`get_opinion_statistics` (which reads `opinion_views.figures_for`, not this module).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.db.models import Q, QuerySet

from app.ai_helpers import outcomes, switches
from app.ai_helpers.enums import (
    VERDICT_ORDER,
    EvidenceLevel,
    Helper,
    ListingState,
    ProposalStatus,
    Verdict,
)
from app.ai_helpers.models import KodaProposal, OpinionListing
from app.reporting import opinion_stats as stats
from app.reporting.opinions import OpinionFact
from app.reporting.rounding import percent

TITLE = Helper.OUTCOMES.label
#: The list's filter (`naita`): every proposal, those a lawyer marked, those not marked yet.
ALL, WITH, WITHOUT = "koik", "tulemusega", "tulemuseta"
LABELS = {ALL: "Ettepanekud", WITH: "Tulemusega", WITHOUT: "Vastamata"}


def department_wide() -> bool:
    """The helper is on and its scope is the whole department (no Teemad, no vastutajad listed).

    One query while it is off; the two scope lookups only while it is on.
    """
    switch = switches.switch_for(Helper.OUTCOMES)
    if not switch.enabled or switch.pk is None:
        return False
    return not switch.matters.exists() and not switch.owners.exists()


def _ledger(user: Any, period: stats.Period) -> QuerySet[KodaProposal]:
    """The period's accepted proposals of the Teemad the reader may see, real data only.

    Never of an opinion sent before `outcomes.SINCE_YEAR`."""
    from app.matters.models import Matter

    rows = KodaProposal.objects.filter(
        status=ProposalStatus.ACCEPTED,
        matter__in=Matter.objects.visible_to(user).real_data().values("pk"),
        submission__sent_at__date__gte=period.start,
        submission__sent_at__date__lte=period.end,
        submission__sent_at__year__gte=outcomes.SINCE_YEAR,
    )
    if getattr(settings, "APPLICATION_ENVIRONMENT", "") == "production":
        rows = rows.filter(mocked=False)
    return rows


@dataclass(frozen=True)
class Row:
    """One proposal of the list with the lawyer's mark ("" while not marked)."""

    proposal: KodaProposal

    @property
    def verdict(self) -> str:
        return str(self.proposal.verdict or "")

    @property
    def outcome_label(self) -> str:
        return Verdict(self.verdict).label if self.verdict else ""

    @property
    def evidence_label(self) -> str:
        chosen = self.proposal.chosen_outcome
        return EvidenceLevel(chosen.evidence_level).label if chosen is not None else ""


def rows(user: Any, period: stats.Period) -> list[Row]:
    """Every proposal of the period with its mark, newest opinion first."""
    ledger = (
        _ledger(user, period)
        .select_related("submission", "matter", "chosen_outcome")
        .order_by("-submission__sent_at", "submission_id", "position")
    )
    return [Row(p) for p in ledger]


def matches(row: Row, show: str, verdict: str) -> bool:
    """Whether ``row`` is behind the number the list's filter names."""
    if verdict:
        return row.verdict == verdict
    if show == WITH:
        return bool(row.verdict)
    if show == WITHOUT:
        return not row.verdict
    return True


#: Each mark's colour: green and red as in «Koja arvamuste arvestamine», amber between them
#: (owner, 25.12.2026).
SLOTS = {Verdict.YES: "yes", Verdict.PARTLY: "3", Verdict.NO: "no"}


@dataclass(frozen=True)
class Line:
    key: str
    label: str
    count: int
    share: int | None
    url: str
    slot: str = ""
    width: float = 0.0


@dataclass(frozen=True)
class Block:
    total: int
    counted: int
    coverage: list[Line]
    outcomes: list[Line]

    @property
    def title(self) -> str:
        return TITLE


def _share(count: int, base: int) -> int | None:
    return percent(count, base) if base else None


def block(user: Any, period: stats.Period, url: Callable[..., str]) -> Block | None:
    """The block for ``period``, or None when it is not drawn (see the module's docstring).

    ``url(**params)`` is the list behind a number: ``naita`` or ``tulemus`` (a mark).
    """
    if not department_wide():
        return None
    found = rows(user, period)
    if not found:
        return None
    total = len(found)
    counts = {value: sum(1 for r in found if r.verdict == value) for value in VERDICT_ORDER}
    counted = sum(counts.values())
    coverage = [
        Line(ALL, LABELS[ALL], total, None, url(naita=ALL)),
        Line(WITH, LABELS[WITH], counted, _share(counted, total), url(naita=WITH)),
        Line(
            WITHOUT,
            LABELS[WITHOUT],
            total - counted,
            _share(total - counted, total),
            url(naita=WITHOUT),
        ),
    ]
    by_verdict = [
        Line(
            str(value),
            str(value.label),
            counts[value],
            _share(counts[value], counted),
            url(tulemus=str(value)),
            slot=SLOTS[value],
            width=100 * counts[value] / counted if counted else 0.0,
        )
        for value in VERDICT_ORDER
    ]
    return Block(total, counted, coverage, by_verdict)


# -- «Koja arvamuste arvestamine»: opinions and Teemad (owner, 25.12.2026) -------------

SUCCESS_TITLE = "Koja arvamuste arvestamine"
#: What became of an opinion, or of a Teema's opinions together, in the order shown.
TAKEN, NOT_TAKEN, UNKNOWN, NO_PROPOSALS = "arvestati", "ei", "teadmata", "ettepanekuta"
#: Each with its words and the colour of its part of the bar (`.statseries--…`).
SUCCESS_PARTS = (
    (TAKEN, "Arvestati", "yes"),
    (NOT_TAKEN, "Ei arvestatud", "no"),
    (UNKNOWN, "Tulemus teadmata", "muted"),
    (NO_PROPOSALS, "Ettepanekuta", "faint"),
)


@dataclass(frozen=True)
class Part:
    key: str
    label: str
    slot: str
    count: int
    width: float


@dataclass(frozen=True)
class Tally:
    """How many there are, how many were taken into account, and the rest by what is known."""

    label: str
    total: int
    parts: list[Part]

    @property
    def taken(self) -> int:
        return next(part.count for part in self.parts if part.key == TAKEN)


@dataclass(frozen=True)
class Success:
    opinions: Tally
    matters: Tally

    @property
    def title(self) -> str:
        return SUCCESS_TITLE

    @property
    def tallies(self) -> list[Tally]:
        return [self.opinions, self.matters]


def _opinion_result(verdicts: list[str] | None, *, listed: bool) -> str:
    """One opinion's result from its proposals' marks (None: it has no proposal).

    Not known yet is never a failure: «Ei arvestatud» only when every proposal is marked «Ei»,
    and «Ettepanekuta» only when the opinion was read and nothing was found in it.
    """
    if not verdicts:
        return NO_PROPOSALS if listed else UNKNOWN
    if any(verdict in (Verdict.YES, Verdict.PARTLY) for verdict in verdicts):
        return TAKEN
    return NOT_TAKEN if all(verdict == Verdict.NO for verdict in verdicts) else UNKNOWN


def _matter_result(results: Iterable[str]) -> str:
    """A Teema's result from its opinions': one success is enough, and one unknown keeps it open."""
    found = set(results)
    return next(result for result in (TAKEN, UNKNOWN, NOT_TAKEN, NO_PROPOSALS) if result in found)


def _tally(label: str, results: list[str]) -> Tally:
    total = len(results)
    return Tally(
        label,
        total,
        [
            Part(key, words, slot, results.count(key), 100 * results.count(key) / total)
            for key, words, slot in SUCCESS_PARTS
        ],
    )


def success(facts: Iterable[OpinionFact], period: stats.Period) -> Success | None:
    """The period's sent opinions and their Teemad by what became of them, or None (not drawn).

    ``facts`` are the page's own sent opinions, already narrowed to what the reader may see.
    Only those sent in `outcomes.SINCE_YEAR` or later. An opinion known only from the register's
    history has no text here, so what became of it is not known. A proposal merged into another
    is the same ask, so its opinion takes the mark of the one it was merged into.
    """
    if not department_wide():
        return None
    sent = [
        fact
        for fact in facts
        if period.holds(fact.sent_on) and fact.sent_on.year >= outcomes.SINCE_YEAR
    ]
    if not sent:
        return None
    ids = [fact.submission_id for fact in sent if fact.submission_id]
    proposals = KodaProposal.objects.filter(submission_id__in=ids).filter(
        Q(status=ProposalStatus.ACCEPTED) | Q(merged_into__status=ProposalStatus.ACCEPTED)
    )
    listings = OpinionListing.objects.filter(submission_id__in=ids, state=ListingState.DONE)
    if getattr(settings, "APPLICATION_ENVIRONMENT", "") == "production":
        proposals = proposals.filter(mocked=False)
        listings = listings.filter(mocked=False)
    verdicts: dict[str, list[str]] = {}
    for submission_id, own, merged_into_id, target in proposals.values_list(
        "submission_id", "verdict", "merged_into_id", "merged_into__verdict"
    ):
        mark = target if merged_into_id else own
        verdicts.setdefault(str(submission_id), []).append(str(mark or ""))
    listed = {str(pk) for pk in listings.values_list("submission_id", flat=True)}
    by_matter: dict[Any, list[str]] = {}
    for fact in sent:
        by_matter.setdefault(fact.matter.matter_id, []).append(
            _opinion_result(verdicts.get(fact.submission_id), listed=fact.submission_id in listed)
        )
    return Success(
        opinions=_tally("Saadetud arvamused", [r for found in by_matter.values() for r in found]),
        matters=_tally(
            "Teemad, mille kohta arvamus saadeti",
            [_matter_result(found) for found in by_matter.values()],
        ),
    )
