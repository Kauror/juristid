"""«Koja ettepanekute arvestamine» on Statistika's opinions tab (docs/adr/0264; owner, 19.12.2026).

The ledger (`ai_helpers.KodaProposal`) holds koda's concrete proposals of the opinions sent
in 2026 and later; `ProposalOutcome` what became of each at a stage. This module counts
them for the department, never for one person: the block is not drawn while the page is
narrowed to a lawyer, it has no breakdown by vastutaja, and «Minu statistika» never reads it.

What counts is exactly `outcomes.counted`: an official outcome at once unless a person set it
aside, any other only once a lawyer confirmed it. A proposal's result is its counted outcome of
the latest stage (`outcomes.final`). Beside the result the block always shows how many
proposals there are and how many have no counted outcome yet.

The block is drawn only while the helper is on for the whole department (its switch lists no
Teemad and no vastutajad: a hand-checked test run over a few Teemad is never shown as the
department's figures) and the period holds at least one proposal. With the helper off the page
costs one switch lookup and nothing else.

Deliberately not exposed elsewhere: it is not in the metric catalogue (`get_metric`), not in
`query_data`, not in `get_opinion_statistics` (which reads `opinion_views.figures_for`, not this
module), and so not in «Küsi andmetelt» either.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.db.models import QuerySet

from app.ai_helpers import outcomes, switches
from app.ai_helpers.enums import EvidenceLevel, Helper, Outcome, ProposalStatus
from app.ai_helpers.models import KodaProposal, ProposalOutcome
from app.reporting import opinion_stats as stats

TITLE = Helper.OUTCOMES.label
#: The list's filter (`naita`): every proposal, those with a counted outcome, those without.
ALL, WITH, WITHOUT = "koik", "tulemusega", "tulemuseta"
LABELS = {ALL: "Ettepanekud", WITH: "Tulemusega", WITHOUT: "Tulemuseta"}
#: The outcomes in the order the block lists them, each with a chart colour slot.
OUTCOME_ORDER = (
    Outcome.REFLECTED,
    Outcome.PARTIAL,
    Outcome.NOT_REFLECTED,
    Outcome.REVERSED,
    Outcome.INSUFFICIENT,
)
LEVEL_ORDER = (
    EvidenceLevel.DIRECT,
    EvidenceLevel.SHARED,
    EvidenceLevel.ALIGNMENT,
    EvidenceLevel.INSUFFICIENT,
)


def department_wide() -> bool:
    """The helper is on and its scope is the whole department (no Teemad, no vastutajad listed).

    One query while it is off; the two scope lookups only while it is on.
    """
    switch = switches.switch_for(Helper.OUTCOMES)
    if not switch.enabled or switch.pk is None:
        return False
    return not switch.matters.exists() and not switch.owners.exists()


def _ledger(user: Any, period: stats.Period) -> QuerySet[KodaProposal]:
    """The period's accepted proposals of the Teemad the reader may see, real data only."""
    from app.matters.models import Matter

    rows = KodaProposal.objects.filter(
        status=ProposalStatus.ACCEPTED,
        matter__in=Matter.objects.visible_to(user).real_data().values("pk"),
        submission__sent_at__date__gte=period.start,
        submission__sent_at__date__lte=period.end,
    )
    if getattr(settings, "APPLICATION_ENVIRONMENT", "") == "production":
        rows = rows.filter(mocked=False)
    return rows


@dataclass(frozen=True)
class Row:
    """One proposal of the list, with its result (None: no counted outcome yet)."""

    proposal: KodaProposal
    final: ProposalOutcome | None

    @property
    def outcome_label(self) -> str:
        return Outcome(self.final.outcome).label if self.final else ""

    @property
    def evidence_label(self) -> str:
        return EvidenceLevel(self.final.evidence_level).label if self.final else ""


def rows(user: Any, period: stats.Period) -> list[Row]:
    """Every proposal of the period with its final counted outcome, newest opinion first."""
    ledger = list(
        _ledger(user, period)
        .select_related("submission", "matter")
        .order_by("-submission__sent_at", "submission_id", "position")
    )
    held: dict[Any, list[ProposalOutcome]] = {}
    found = outcomes.counted(ProposalOutcome.objects.filter(proposal_id__in=[p.pk for p in ledger]))
    for outcome in found:
        held.setdefault(outcome.proposal_id, []).append(outcome)
    return [Row(p, outcomes.final(held.get(p.pk, []))) for p in ledger]


def matches(row: Row, show: str, outcome: str, level: str) -> bool:
    """Whether ``row`` is behind the number the list's filter names."""
    if outcome or level:
        return (
            row.final is not None
            and (not outcome or row.final.outcome == outcome)
            and (not level or row.final.evidence_level == level)
        )
    if show == WITH:
        return row.final is not None
    if show == WITHOUT:
        return row.final is None
    return True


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
    levels: list[Line]

    @property
    def title(self) -> str:
        return TITLE


def _share(count: int, base: int) -> int | None:
    return round(100 * count / base) if base else None


def block(user: Any, period: stats.Period, url: Callable[..., str]) -> Block | None:
    """The block for ``period``, or None when it is not drawn (see the module's docstring).

    ``url(**params)`` is the list behind a number: ``naita``, ``tulemus`` or ``toend``.
    """
    if not department_wide():
        return None
    found = rows(user, period)
    if not found:
        return None
    total = len(found)
    with_outcome = [r for r in found if r.final is not None]
    counted = len(with_outcome)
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
    outcome_counts = {
        value: sum(1 for r in with_outcome if r.final and r.final.outcome == value)
        for value in OUTCOME_ORDER
    }
    level_counts = {
        value: sum(1 for r in with_outcome if r.final and r.final.evidence_level == value)
        for value in LEVEL_ORDER
    }
    by_outcome = [
        Line(
            str(value),
            str(value.label),
            outcome_counts[value],
            _share(outcome_counts[value], counted),
            url(tulemus=str(value)),
            slot=str(place),
            width=100 * outcome_counts[value] / counted if counted else 0.0,
        )
        for place, value in enumerate(OUTCOME_ORDER)
    ]
    by_level = [
        Line(
            str(value),
            str(value.label),
            level_counts[value],
            _share(level_counts[value], counted),
            url(toend=str(value)),
        )
        for value in LEVEL_ORDER
    ]
    return Block(total, counted, coverage, by_outcome, by_level)
