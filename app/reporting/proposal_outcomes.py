"""«Koja ettepanekute arvestamine» on Statistika's opinions tab (docs/adr/0264; owner, 19.12.2026).

The ledger (`ai_helpers.KodaProposal`) holds koda's concrete proposals of its sent opinions;
`ProposalOutcome` what became of each at a stage. This module counts them for the department,
never for one person: the block is not drawn while the page is narrowed to a lawyer, it has no
breakdown by vastutaja, and «Minu statistika» never reads it.

Only the opinions sent in `outcomes.SINCE_YEAR` or later count, whatever the period (owner,
25.12.2026). The ledger may hold older opinions' proposals too, for the Teema's «AI» tab, but
the helper never looks up what became of those, so counted here they would read as «Tulemuseta».

What counts is a lawyer's mark (owner, 20.12.2026): a proposal counts once a lawyer has marked it
«Jah», «Osaliselt» or «Ei» on the Teema's «AI» tab; what the model found is only a pointer
and counts for nothing on its own, official or not. A merged or removed proposal is out of the
ledger and counts once, as the proposal it was merged into. Beside the marks the block always
shows how many proposals there are and how many are not marked yet.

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
from app.ai_helpers.enums import VERDICT_ORDER, EvidenceLevel, Helper, ProposalStatus, Verdict
from app.ai_helpers.models import KodaProposal
from app.reporting import opinion_stats as stats

TITLE = Helper.OUTCOMES.label
#: The list's filter (`naita`): every proposal, those a lawyer marked, those not marked yet.
ALL, WITH, WITHOUT = "koik", "tulemusega", "tulemuseta"
LABELS = {ALL: "Ettepanekud", WITH: "Tulemusega", WITHOUT: "Tulemuseta"}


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
    return round(100 * count / base) if base else None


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
            slot=str(place),
            width=100 * counts[value] / counted if counted else 0.0,
        )
        for place, value in enumerate(VERDICT_ORDER)
    ]
    return Block(total, counted, coverage, by_verdict)
