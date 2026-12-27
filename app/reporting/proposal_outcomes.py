"""«Koja ettepanekute arvestamine» on Statistika's opinions tab (docs/adr/0264; owner, 19.12.2026).

The ledger (`ai_helpers.KodaProposal`) holds koda's concrete proposals of its sent opinions;
`ProposalOutcome` what became of each at a stage. This module counts them for the department,
never for one person: the block is not drawn while the page is narrowed to a lawyer, it has no
breakdown by vastutaja, and «Minu statistika» never reads it.

The opinions sent in `COUNTED_SINCE` or later count, whatever the period (owner, 27.12.2026: every
year whose proposals have been read). That is the page's own year. `outcomes.SINCE_YEAR` is
another: which opinions the nightly helper sends to the paid model, and raising the one never
moves the other.

Every proposal is in one of three groups (`app.ai_helpers.results`): a lawyer has answered «Jah»,
«Osaliselt» or «Ei»; or nobody has and the model's reading points to an answer; or neither, which
is «Tulemus teadmata». The first two are shown side by side and never added together, and while
the period holds a result nobody has confirmed the block says so (`DISCLAIMER`; owner,
27.12.2026). A merged or removed proposal is out of the ledger and counts once, as the proposal
it was merged into.

«Koja arvamuste arvestamine» beside it (owner, 25.12.2026) counts the same marks two ways: the
opinions sent, and the Teemad they were sent on (`success`). The opinions are the page's own
sent opinions (`opinions.opinion_facts`), so its total is the page's «Välja saadetud arvamused»
wherever the period starts in `COUNTED_SINCE` or later. An opinion or a Teema is confirmed on
lawyers' answers alone; only where those leave it open may the model's reading place it, among
the AI's.

The block is drawn only while the helper is on for the whole department (its switch lists no
Teemad and no vastutajad: a hand-checked test run over a few Teemad is never shown as the
department's figures) and the period holds at least one proposal. With the helper off the page
costs one switch lookup and nothing else.

«Küsi andmetelt» reads the same numbers through `block` and `success` with a tool of its own
(`app.stats_chat.outcome_tool`). `get_koda_proposals`, which ChatGPT has too, reads the single
proposals of the same groups (`app.mcp_server.koda_proposals`). The figures are not in the metric
catalogue (`get_metric`), `query_data` or `get_opinion_statistics`.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from django.db.models import Q, QuerySet

from app.ai_helpers import results, switches
from app.ai_helpers.enums import (
    VERDICT_ORDER,
    EvidenceLevel,
    Helper,
    ListingState,
    ProposalStatus,
    Verdict,
)
from app.ai_helpers.models import KodaProposal, OpinionListing, ProposalOutcome
from app.reporting import opinion_stats as stats
from app.reporting.opinions import OpinionFact
from app.reporting.rounding import percent

TITLE = Helper.OUTCOMES.label
#: The first year whose opinions count: the first whose proposals have been read.
COUNTED_SINCE = 2016
#: Said wherever a figure holds a result no lawyer has confirmed (owner, 27.12.2026).
DISCLAIMER = (
    "Kinnitatud tulemused on jurist üle vaadanud. AI tulemused ootavad veel juristi kinnitust."
)
#: The list's filter (`naita`): every proposal, those a lawyer answered, those only the model
#: has a reading of, those with neither. The addresses are older than the words.
ALL, WITH, GUESSED, WITHOUT = "koik", "tulemusega", "ai", "tulemuseta"
LABELS = {
    ALL: "Ettepanekud",
    WITH: "Juristi kinnitatud",
    GUESSED: "AI: kinnitamata",
    WITHOUT: "Tulemus teadmata",
}


def ai_label(label: str) -> str:
    """A result as the model reads it: «AI: Jah»."""
    return f"AI: {label}"


def standing(*, confirmed: int, by_ai: int, unknown: int) -> str:
    """The line an answer ends with: how much a person has confirmed (owner, 27.12.2026).

    It names the proposals: the question may have been about opinions. The words live here only."""
    return (
        f"Ettepanekud: juristi kinnitatud {confirmed}, AI hinnang ootab juristi kinnitust {by_ai}, "
        f"tulemus teadmata {unknown}."
    )


def department_wide() -> bool:
    """The helper is on and its scope is the whole department (no Teemad, no vastutajad listed).

    One query while it is off; the two scope lookups only while it is on.
    """
    switch = switches.switch_for(Helper.OUTCOMES)
    if not switch.enabled or switch.pk is None:
        return False
    return not switch.matters.exists() and not switch.owners.exists()


def ledger(user: Any, period: stats.Period) -> QuerySet[KodaProposal]:
    """The period's proposals this reader may see, of opinions sent in `COUNTED_SINCE` or later."""
    return results.ledger(user).filter(
        submission__sent_at__date__gte=max(period.start, dt.date(COUNTED_SINCE, 1, 1)),
        submission__sent_at__date__lte=period.end,
    )


@dataclass(frozen=True)
class Row:
    """One proposal of the list, with its result."""

    proposal: KodaProposal
    answer: results.Answer
    #: The place the answer rests on: the lawyer's proof, or the one the model's guess is from.
    place: ProposalOutcome | None

    @property
    def outcome_label(self) -> str:
        if not self.answer.said:
            return ""
        label = str(Verdict(self.answer.said).label)
        return ai_label(label) if self.answer.basis == results.BY_AI else label

    @property
    def evidence_label(self) -> str:
        return str(EvidenceLevel(self.place.evidence_level).label) if self.place else ""


def answers(
    user: Any, period: stats.Period, show: str = ALL, verdict: str = "", guess: str = ""
) -> list[results.Answer]:
    """The proposals behind the number the list's filter names, newest opinion first."""
    keyed = (
        ledger(user, period)
        .order_by("-submission__sent_at", "submission_id", "position")
        .values_list("pk", "verdict")
    )
    found = results.Readings(user).answers(keyed)
    if verdict:
        return [answer for answer in found if answer.verdict == verdict]
    if guess:
        return [answer for answer in found if answer.guess == guess]
    wanted = {WITH: results.CONFIRMED, GUESSED: results.BY_AI, WITHOUT: results.UNKNOWN}.get(show)
    return [answer for answer in found if wanted is None or answer.basis == wanted]


def rows(found: Iterable[results.Answer]) -> list[Row]:
    """What the list shows of ``found`` (one page of `answers`), in the same order."""
    asked = list(found)
    proposals = KodaProposal.objects.select_related(
        "submission", "matter", "chosen_outcome"
    ).in_bulk([answer.pk for answer in asked])
    places = ProposalOutcome.objects.in_bulk([a.place.pk for a in asked if a.place is not None])
    return [
        Row(
            proposals[answer.pk],
            answer,
            places.get(answer.place.pk)
            if answer.place is not None
            else proposals[answer.pk].chosen_outcome,
        )
        for answer in asked
        if answer.pk in proposals
    ]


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
class Group:
    """The proposals whose result has one kind of ground: a lawyer's answer, or the model's."""

    key: str
    label: str
    count: int
    url: str
    lines: list[Line]

    @property
    def by_ai(self) -> bool:
        return self.key == GUESSED


@dataclass(frozen=True)
class Block:
    """``total`` is ``confirmed.count`` + ``ai.count`` + ``unknown``, always."""

    total: int
    unknown: int
    coverage: list[Line]
    confirmed: Group
    ai: Group

    @property
    def title(self) -> str:
        return TITLE

    @property
    def groups(self) -> list[Group]:
        return [self.confirmed, self.ai] if self.ai.count else [self.confirmed]

    @property
    def disclaimer(self) -> str:
        return DISCLAIMER if self.ai.count else ""

    @property
    def standing(self) -> str:
        return standing(confirmed=self.confirmed.count, by_ai=self.ai.count, unknown=self.unknown)


def _share(count: int, base: int) -> int | None:
    return percent(count, base) if base else None


def _group(show: str, found: list[str], url: Callable[..., str]) -> Group:
    """``found``: the answer of each proposal in the group."""
    by_ai = show == GUESSED
    lines = []
    for value in VERDICT_ORDER:
        count = found.count(value)
        lines.append(
            Line(
                str(value),
                ai_label(value.label) if by_ai else str(value.label),
                count,
                _share(count, len(found)),
                url(ai=str(value)) if by_ai else url(tulemus=str(value)),
                slot=SLOTS[value],
                width=100 * count / len(found) if found else 0.0,
            )
        )
    return Group(show, LABELS[show], len(found), url(naita=show), lines)


def block(
    user: Any,
    period: stats.Period,
    url: Callable[..., str],
    readings: results.Readings | None = None,
) -> Block | None:
    """The block for ``period``, or None when it is not drawn (see the module's docstring).

    ``url(**params)`` is the list behind a number: ``naita``, ``tulemus`` (a lawyer's answer)
    or ``ai`` (the model's). ``readings``: the page's, shared with `success`.
    """
    if not department_wide():
        return None
    readings = readings or results.Readings(user)
    found = readings.answers(ledger(user, period).values_list("pk", "verdict"))
    if not found:
        return None
    answered = [answer.said for answer in found if answer.basis == results.CONFIRMED]
    read = [answer.said for answer in found if answer.basis == results.BY_AI]
    total, unknown = len(found), len(found) - len(answered) - len(read)
    return Block(
        total=total,
        unknown=unknown,
        coverage=[
            Line(ALL, LABELS[ALL], total, None, url(naita=ALL)),
            Line(WITHOUT, LABELS[WITHOUT], unknown, _share(unknown, total), url(naita=WITHOUT)),
        ],
        confirmed=_group(WITH, answered, url),
        ai=_group(GUESSED, read, url),
    )


# -- «Koja arvamuste arvestamine»: opinions and Teemad (owner, 25.12.2026) -------------

SUCCESS_TITLE = "Koja arvamuste arvestamine"
#: What became of an opinion, or of a Teema's opinions together, in the order shown.
TAKEN, NOT_TAKEN, UNKNOWN, NO_PROPOSALS = "arvestati", "ei", "teadmata", "ettepanekuta"
#: The same two as the model reads them, where lawyers' answers leave the result open.
AI_TAKEN, AI_NOT_TAKEN = "ai-arvestati", "ai-ei"
_BY_AI = {TAKEN: AI_TAKEN, NOT_TAKEN: AI_NOT_TAKEN}
_FROM_AI = {theirs: own for own, theirs in _BY_AI.items()}
#: Each with its words and the colour of its part of the bar (`.statseries--…`).
SUCCESS_PARTS = (
    (TAKEN, "Arvestati", "yes"),
    (NOT_TAKEN, "Ei arvestatud", "no"),
    (AI_TAKEN, ai_label("arvestati"), "yes"),
    (AI_NOT_TAKEN, ai_label("ei arvestatud"), "no"),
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

    @property
    def by_ai(self) -> bool:
        return self.key in _FROM_AI


@dataclass(frozen=True)
class Tally:
    """How many there are, how many were taken into account, and the rest by what is known."""

    label: str
    total: int
    parts: list[Part]

    def count(self, key: str) -> int:
        return next((part.count for part in self.parts if part.key == key), 0)

    @property
    def taken(self) -> int:
        return self.count(TAKEN)

    @property
    def ai_taken(self) -> int:
        return self.count(AI_TAKEN)

    @property
    def has_ai(self) -> bool:
        return any(part.by_ai for part in self.parts)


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

    @property
    def disclaimer(self) -> str:
        return DISCLAIMER if self.opinions.has_ai else ""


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


def _with_ai(verdicts: list[tuple[str, str]] | None, *, listed: bool) -> str:
    """One opinion's result from each proposal's (answer, guess).

    The lawyers' answers first. Only where they leave it open are the unanswered proposals read
    as the model reads them, and what that gives is the AI's result, never a confirmed one."""
    if not verdicts:
        return _opinion_result(None, listed=listed)
    confirmed = _opinion_result([answer for answer, _ in verdicts], listed=listed)
    if confirmed != UNKNOWN:
        return confirmed
    read = _opinion_result([answer or guess for answer, guess in verdicts], listed=listed)
    return _BY_AI.get(read, UNKNOWN)


def _best(found: set[str]) -> str:
    return next(result for result in (TAKEN, UNKNOWN, NOT_TAKEN, NO_PROPOSALS) if result in found)


def _matter_result(results_: Iterable[str]) -> str:
    """A Teema's result from its opinions': one success is enough, and one unknown keeps it open.

    An AI's result is unknown as far as the lawyers go; it decides only what they leave open."""
    found = set(results_)
    confirmed = _best({UNKNOWN if result in _FROM_AI else result for result in found})
    if confirmed != UNKNOWN:
        return confirmed
    return _BY_AI.get(_best({_FROM_AI.get(result, result) for result in found}), UNKNOWN)


def _tally(label: str, found: list[str], *, with_ai: bool) -> Tally:
    total = len(found)
    return Tally(
        label,
        total,
        [
            Part(key, words, slot, found.count(key), 100 * found.count(key) / total)
            for key, words, slot in SUCCESS_PARTS
            if with_ai or key not in _FROM_AI
        ],
    )


def success(
    user: Any,
    facts: Iterable[OpinionFact],
    period: stats.Period,
    readings: results.Readings | None = None,
) -> Success | None:
    """The period's sent opinions and their Teemad by what became of them, or None (not drawn).

    ``facts`` are the page's own sent opinions, already narrowed to what the reader may see.
    Only those sent in `COUNTED_SINCE` or later. An opinion known only from the register's
    history has no text here, so what became of it is not known. A proposal merged into another
    is the same ask, so its opinion takes the result of the one it was merged into.
    """
    if not department_wide():
        return None
    sent = [
        fact for fact in facts if period.holds(fact.sent_on) and fact.sent_on.year >= COUNTED_SINCE
    ]
    if not sent:
        return None
    ids = [fact.submission_id for fact in sent if fact.submission_id]
    proposals = KodaProposal.objects.filter(submission_id__in=ids).filter(
        Q(status=ProposalStatus.ACCEPTED) | Q(merged_into__status=ProposalStatus.ACCEPTED)
    )
    listings = OpinionListing.objects.filter(submission_id__in=ids, state=ListingState.DONE)
    if results.in_production():
        proposals = proposals.filter(mocked=False)
        listings = listings.filter(mocked=False)
    asks = [
        (str(submission_id), merged_into_id or pk, str((target if merged_into_id else own) or ""))
        for pk, submission_id, own, merged_into_id, target in proposals.values_list(
            "pk", "submission_id", "verdict", "merged_into_id", "merged_into__verdict"
        )
    ]
    readings = readings or results.Readings(user)
    verdicts: dict[str, list[tuple[str, str]]] = {}
    for (submission_id, _pk, _own), answer in zip(
        asks, readings.answers((pk, verdict) for _opinion, pk, verdict in asks), strict=True
    ):
        verdicts.setdefault(submission_id, []).append((answer.verdict, answer.guess))
    listed = {str(pk) for pk in listings.values_list("submission_id", flat=True)}
    by_matter: dict[Any, list[str]] = {}
    for fact in sent:
        by_matter.setdefault(fact.matter.matter_id, []).append(
            _with_ai(verdicts.get(fact.submission_id), listed=fact.submission_id in listed)
        )
    opinions = [result for found in by_matter.values() for result in found]
    with_ai = any(result in _FROM_AI for result in opinions)
    return Success(
        opinions=_tally("Saadetud arvamused", opinions, with_ai=with_ai),
        matters=_tally(
            "Teemad, mille kohta arvamus saadeti",
            [_matter_result(found) for found in by_matter.values()],
            with_ai=with_ai,
        ),
    )
