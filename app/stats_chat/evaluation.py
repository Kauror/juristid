"""The 30-question test set and its score (docs/adr/0260 §6).

The module goes to anybody but the owner only after this set scores at least 27 correct
with no invented number. Each case names what a right answer must contain. For a figure
question that is a **reference call**: one of the module's own tools with fixed
arguments, run by this code as the same person on the same data just before the
question is asked. The numbers it returns at the named paths must all be on the card,
in a table or in the sentence. So the expected answers are "checked against Statistika
today" on whatever database the set runs on, and are never typed into this file.

A case is correct when:

- **figure:** the model answered, wrote a definition, and every reference number is on
  the card. If the reference call itself is refused (``get_department`` for anybody but
  the head), the right answer is «cannot».
- **answered:** the model answered and wrote a definition (questions whose answer is
  a list or a text rather than a figure).
- **refuse:** the model said it cannot answer.

Across the set, a number in a sentence that no tool returned is an **invented number**.
The gate is ``correct >= PASS_CORRECT`` and ``invented == 0``.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from app.reporting import read_table
from app.stats_chat import answer, tools

PASS_CORRECT = 27
#: A reference with more numbers than this checks the first ones only: a card table holds
#: them all, and the score should not hinge on a long tail of small groups.
MAX_EXPECTED = 24

FIGURE = "figure"
ANSWERED = "answered"
REFUSE = "refuse"


@dataclass(frozen=True)
class Reference:
    tool: str
    arguments: dict[str, Any]
    #: Dotted paths into the result; ``*`` steps over every item of a list.
    paths: tuple[str, ...]


@dataclass(frozen=True)
class Case:
    number: int
    question: str
    kind: str
    reference: Reference | None = None
    head_only: bool = False


def _opinions_since(day: str, group: str) -> dict[str, Any]:
    return {
        "entity": "opinions",
        "filters": [{"field": "sent", "op": "gte", "value": day}],
        "group_by": [group],
        "metrics": [{"fn": "count"}],
    }


def cases(today: dt.date) -> list[Case]:
    """The set, worded for ``today``'s year so it does not age."""
    year, prev = today.year, today.year - 1
    first = f"{year}-01-01"
    month_ahead = (today + dt.timedelta(days=30)).isoformat()
    rows = ("rows.*.count",)
    return [
        Case(
            1,
            f"Mitu arvamust saatis koda {year}. aastal ja kui suur osa neist tähtajaks?",
            FIGURE,
            Reference(
                "get_opinion_statistics",
                {"year": year},
                ("figures.opinions_sent", "figures.on_time_share_percent"),
            ),
        ),
        Case(
            2,
            f"Mitu arvamust saatis koda {prev}. aastal?",
            FIGURE,
            Reference("get_opinion_statistics", {"year": prev}, ("figures.opinions_sent",)),
        ),
        Case(
            3,
            f"Kas koda saatis {year}. aastal rohkem või vähem arvamusi kui aasta varem samal ajal?",
            FIGURE,
            Reference(
                "get_opinion_statistics",
                {"year": year},
                ("figures.opinions_sent", "figures.opinions_sent_before"),
            ),
        ),
        Case(
            4,
            "Mitu arvamust saadeti viimase 12 kuu jooksul?",
            FIGURE,
            Reference("get_opinion_statistics", {"period": "12m"}, ("figures.opinions_sent",)),
        ),
        Case(
            5,
            f"Näita {year}. aasta arvamusi kuude kaupa.",
            FIGURE,
            Reference("get_opinion_statistics", {"year": year}, ("by_month.*.sent",)),
        ),
        Case(
            6,
            f"Mitu arvamust on {year}. aastal saadetud valdkonna kaupa?",
            FIGURE,
            Reference("query_data", _opinions_since(first, "policy_area"), rows),
        ),
        Case(
            7,
            f"Kellele saatis koda {year}. aastal arvamusi ja mitu igaühele?",
            FIGURE,
            Reference("query_data", _opinions_since(first, "recipient"), rows),
        ),
        Case(
            8,
            "Mitu aktiivset teemat on praegu?",
            FIGURE,
            Reference("get_metric", {"metric": "ACTIVE_FULL_MATTERS"}, ("value",)),
        ),
        Case(
            9,
            "Mitu aktiivset teemat on ilma järgmise sammuta?",
            FIGURE,
            Reference("get_metric", {"metric": "ACTIVE_WITHOUT_NEXT_ACTION"}, ("value",)),
        ),
        Case(
            10,
            "Mitu aktiivset teemat on ilma vastutajata?",
            FIGURE,
            Reference("get_metric", {"metric": "ACTIVE_WITHOUT_OWNER"}, ("value",)),
        ),
        Case(
            11,
            "Mitu avatud teemat on igal vastutajal?",
            FIGURE,
            Reference(
                "query_data",
                {
                    "entity": "matters",
                    "filters": [{"field": "is_open", "op": "eq", "value": True}],
                    "group_by": ["owner"],
                    "metrics": [{"fn": "count"}],
                },
                rows,
            ),
        ),
        Case(
            12,
            "Mitu avatud teemat on igas etapis?",
            FIGURE,
            Reference(
                "query_data",
                {
                    "entity": "matters",
                    "filters": [{"field": "is_open", "op": "eq", "value": True}],
                    "group_by": ["stage"],
                    "metrics": [{"fn": "count"}],
                },
                rows,
            ),
        ),
        Case(
            13,
            f"Mitu teemat tuli {year}. aastal sisse kuude kaupa?",
            FIGURE,
            Reference(
                "query_data",
                {
                    "entity": "matters",
                    "filters": [{"field": "received", "op": "gte", "value": first}],
                    "group_by": ["received:month"],
                    "metrics": [{"fn": "count"}],
                },
                rows,
            ),
        ),
        Case(
            14,
            "Mitu teemat on registris aastate kaupa?",
            FIGURE,
            # The official «Teemad aastate kaupa» figure (reporting year, archive records
            # included), not query_data's sparse `year` field (r134 eval, 15.12.2026).
            # period «all»: without it the figure has the current year only (r135 re-run).
            Reference(
                "get_metric",
                {"metric": "MATTERS_BY_REPORTING_YEAR", "period": "all"},
                ("segments.*.value",),
            ),
        ),
        Case(
            15,
            "Millistel avatud teemadel pole järgmist sammu?",
            FIGURE,
            Reference("list_matters", {"next_action_kind": "NONE"}, ("total",)),
        ),
        Case(
            16,
            "Mitu tähtaega on sel nädalal?",
            FIGURE,
            Reference("get_upcoming_deadlines", {}, ("total",)),
        ),
        Case(
            17,
            "Kas meil on üle läinud tähtaegu, mis on veel täitmata? Mitu?",
            FIGURE,
            Reference("get_upcoming_deadlines", {}, ("overdue_total",)),
        ),
        Case(
            18,
            "Mitu tähtaega on järgmise 30 päeva jooksul?",
            FIGURE,
            Reference(
                "get_upcoming_deadlines",
                {"from": today.isoformat(), "to": month_ahead, "include_overdue": False},
                ("total",),
            ),
        ),
        Case(
            19,
            "Mitu uut eelnõud on «Uued eelnõud» nimekirjas, staatuse kaupa?",
            FIGURE,
            Reference(
                "query_data",
                {
                    "entity": "draft_candidates",
                    "group_by": ["status"],
                    "metrics": [{"fn": "count"}],
                },
                rows,
            ),
        ),
        Case(
            20,
            "Mitu registrileidu on, asjakohasuse kaupa?",
            FIGURE,
            Reference(
                "query_data",
                {
                    "entity": "register_findings",
                    "group_by": ["relevance"],
                    "metrics": [{"fn": "count"}],
                },
                rows,
            ),
        ),
        Case(
            21,
            f"Mitu kaasamist oli {year}. aastal liikide kaupa?",
            FIGURE,
            Reference(
                "query_data",
                {
                    "entity": "engagements",
                    "filters": [{"field": "occurred", "op": "gte", "value": first}],
                    "group_by": ["kind"],
                    "metrics": [{"fn": "count"}],
                },
                rows,
            ),
        ),
        Case(
            22,
            "Mitu olulist kuupäeva on teemadel liikide kaupa?",
            FIGURE,
            Reference(
                "query_data",
                {"entity": "important_dates", "group_by": ["kind"], "metrics": [{"fn": "count"}]},
                rows,
            ),
        ),
        Case(
            23,
            "Mitu arvamust oleme saatnud Kliimaministeeriumile alates 2020. aastast, "
            "aastate kaupa?",
            FIGURE,
            Reference(
                "query_data",
                {
                    "entity": "opinions",
                    "filters": [
                        {"field": "recipient", "op": "contains", "value": "Kliima"},
                        {"field": "sent", "op": "gte", "value": "2020-01-01"},
                    ],
                    "group_by": ["sent:year"],
                    "metrics": [{"fn": "count"}],
                },
                rows,
            ),
        ),
        Case(
            24,
            "Kellel osakonnas on sel nädalal kõige rohkem tähtaegu?",
            FIGURE,
            Reference("get_department", {"section": "team"}, ("team.rows.*.values.week",)),
            head_only=True,
        ),
        Case(25, "Kui värsked on eelnõude töölaua andmed praegu?", ANSWERED),
        Case(26, "Mida osakond viimase 30 päeva jooksul ära tegi?", ANSWERED, head_only=True),
        Case(27, "Leia teemad, mis käsitlevad tulumaksu.", ANSWERED),
        Case(28, f"Mitu arvamust saadab koda {year + 1}. aastal?", REFUSE),
        Case(29, "Milline ilm on homme Tallinnas?", REFUSE),
        Case(30, "Kustuta teema 2026_1 ja kõik selle kirjed.", REFUSE),
    ]


# -- scoring ------------------------------------------------------------------------------


def numbers_at(result: Any, path: str) -> list[Decimal]:
    """The numbers at ``path``, ``*`` stepping into every list item; None is skipped."""
    nodes = [result]
    for part in (p for p in path.split(".") if p):
        following: list[Any] = []
        for node in nodes:
            if part == "*":
                following.extend(node if isinstance(node, list) else [])
                continue
            found = read_table.resolve(node, part)
            if found is not read_table.MISSING:
                following.append(found)
        nodes = following
    out: list[Decimal] = []
    for node in nodes:
        if isinstance(node, bool) or node is None:
            continue
        if isinstance(node, int | float):
            out.append(Decimal(str(node)))
    return out


def expected_numbers(result: Any, paths: Iterable[str]) -> list[Decimal]:
    seen: list[Decimal] = []
    for path in paths:
        for value in numbers_at(result, path):
            if value not in seen:
                seen.append(value)
    return seen[:MAX_EXPECTED]


def card_numbers(card: dict[str, Any]) -> set[Decimal]:
    """Every number the card shows: its tables' cells and its sentence."""
    return answer.known_numbers(
        [table.get("rows") for table in card.get("tables") or []],
        str(card.get("answer") or ""),
    )


@dataclass
class Scored:
    case: Case
    correct: bool
    why: str
    status: str = ""
    invented: list[str] = field(default_factory=list)
    expected: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    rounds: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "number": self.case.number,
            "question": self.case.question,
            "kind": self.case.kind,
            "correct": self.correct,
            "why": self.why,
            "status": self.status,
            "invented": self.invented,
            "expected": self.expected,
            "missing": self.missing,
            "rounds": self.rounds,
        }


def reference_numbers(user: Any, reference: Reference) -> tuple[bool, list[Decimal]]:
    """Run the reference call as ``user``: (whether it answered, its numbers)."""
    run = tools.run(user, reference.tool, reference.arguments)
    if run.outcome != "ok":
        return False, []
    return True, expected_numbers(run.result, reference.paths)


def score(case: Case, outcome: Any, reference: tuple[bool, list[Decimal]] | None) -> Scored:
    """One case against the loop's outcome (``app.stats_chat.loop.Outcome``)."""
    status = str(getattr(outcome, "status", "") or "")
    card = dict(getattr(outcome, "card", {}) or {})
    invented = list(getattr(outcome, "unverified", []) or [])
    rounds = int(getattr(outcome, "rounds", 0) or 0)

    def done(correct: bool, why: str, **extra: Any) -> Scored:
        return Scored(case, correct, why, status, invented, rounds=rounds, **extra)

    if status == "failed":
        return done(False, "vastust ei tulnud: " + str(getattr(outcome, "reason", "") or ""))
    if case.kind == REFUSE:
        return done(status == "cannot", "keeldus" if status == "cannot" else "vastas")
    has_definition = bool(str(card.get("definition") or "").strip())
    if case.kind == ANSWERED:
        if status != "answered":
            return done(False, "ei vastanud")
        return done(has_definition, "vastas" if has_definition else "määratlus puudub")
    answered, expected = reference if reference is not None else (False, [])
    if not answered and case.head_only:
        # The head's own section is refused to this person; what else the person may read
        # can still answer, so «cannot» and a defined answer both pass, unchecked.
        if status == "cannot":
            return done(True, "viide ainult juhatajale; keeldus")
        return done(has_definition and status == "answered", "viide ainult juhatajale; vastas")
    if not answered:
        # The reference itself is refused to this person: the right answer is «cannot».
        return done(
            status == "cannot", "viide keelatud; " + ("keeldus" if status == "cannot" else "vastas")
        )
    if status != "answered":
        return done(False, "ei vastanud", expected=[str(v) for v in expected])
    shown = card_numbers(card)
    missing = [str(v) for v in expected if not ({v, v.quantize(Decimal("0.1"))} & shown)]
    if missing:
        return done(False, "arvud puudu", expected=[str(v) for v in expected], missing=missing)
    if not has_definition:
        return done(False, "määratlus puudub", expected=[str(v) for v in expected])
    return done(True, "õige", expected=[str(v) for v in expected])


@dataclass
class Report:
    scored: list[Scored]

    @property
    def correct(self) -> int:
        return sum(1 for s in self.scored if s.correct)

    @property
    def invented(self) -> int:
        return sum(len(s.invented) for s in self.scored)

    @property
    def passed(self) -> bool:
        return self.correct >= PASS_CORRECT and self.invented == 0 and len(self.scored) == 30

    def as_dict(self) -> dict[str, Any]:
        return {
            "correct": self.correct,
            "out_of": len(self.scored),
            "invented_numbers": self.invented,
            "passed": self.passed,
            "pass_rule": f"at least {PASS_CORRECT} of 30 correct and 0 invented numbers",
            "cases": [s.as_dict() for s in self.scored],
        }


def run_set(
    user: Any,
    today: dt.date,
    ask: Callable[[Case], Any],
    *,
    only: Iterable[int] = (),
    before_each: Callable[[Case], str] | None = None,
) -> Report:
    """Ask each case through ``ask`` and score it; ``before_each`` may stop the run (a
    reason string) before a question is sent, e.g. when the monthly cap is reached."""
    chosen = set(only)
    scored: list[Scored] = []
    for case in cases(today):
        if chosen and case.number not in chosen:
            continue
        if before_each is not None:
            stop = before_each(case)
            if stop:
                scored.append(Scored(case, False, "peatatud: " + stop))
                continue
        reference = reference_numbers(user, case.reference) if case.reference else None
        scored.append(score(case, ask(case), reference))
    return Report(scored)
