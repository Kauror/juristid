"""The Teema page's «AI» tab: what the switched-on helpers prepared for one Teema (ADR 0255).

Owner, 16.12.2026: a helper's findings belong on the Teema they are about, next to
«Teema», «Dokumendid» and «Registritest», with the same «Kinnita» / «Jäta kõrvale» as
Haldus → AI abilised (which stays as it is). The tab is drawn only while at least one
helper is switched on and has something for this Teema.

«Mida koda ütles» is not here (owner, 16.12.2026): its line goes straight into the
opinion's own Kokkuvõte, where opinions are read, and has nothing to decide.

Everybody who may open the Teema reads the tab; only a business writer is offered the
decisions, and accepting writes as that person through the same services an edit by
hand uses (`valdkond.accept`, `survey_match.accept`), so every
permission and source-ownership rule those services hold still applies.

Cost on an ordinary Teema page: one query (which helpers are on). The counts are asked
only when a helper is on.

A helper added after the first three brings its own section (ADR 0264): its module
registers what the tab shows (`section`), what waits (`badge`) and how a decision on one
of its findings is taken (`decider`), and the tab's template includes the section's own
partial. Nothing here names such a helper beyond its place in `ON_TEEMA`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.ai_helpers.enums import Helper, ProposalStatus
from app.ai_helpers.models import HelperSwitch, SurveyMatch, ValdkondProposal

#: The helpers with something to show on a Teema, in the tab's order.
ON_TEEMA = (
    Helper.VALDKOND,
    Helper.BILL_CHANGES,
    Helper.OUTCOMES,
    Helper.POSITIONS,
    Helper.PAST_POSITIONS,
    Helper.SURVEY_MATCH,
)

#: The helpers that bring their own section (`SECTIONS`, `BADGES`), in the tab's order.
OWN_SECTIONS = (Helper.OUTCOMES, Helper.POSITIONS, Helper.PAST_POSITIONS)

#: ``helper → section(user, matter) -> dict``: the helper's part of the tab. The dict names
#: its partial under ``template``; the partial reads it as ``section``.
Section = Callable[[Any, Any], dict[str, Any]]
SECTIONS: dict[str, Section] = {}
#: ``helper → badge(user, matter) -> (waiting, anything)``: how many of its findings wait
#: for a decision on this Teema, and whether it has anything to show at all.
Badge = Callable[[Any, Any], tuple[int, bool]]
BADGES: dict[str, Badge] = {}
#: ``slug → (helper, decide(user, matter, key, decision, post) -> message)``: a decision
#: posted to `matters:matter_ai_decide_key`. ``key`` is the finding as the section's form
#: named it (``leid``), ``decision`` the pressed button (``otsus``). The function raises
#: `Http404` for a finding that is not this Teema's and `DomainError` for a refusal.
Decider = Callable[[Any, Any, str, str, Any], str]
DECIDERS: dict[str, tuple[str, Decider]] = {}


def section(helper: str) -> Callable[[Section], Section]:
    def wrap(function: Section) -> Section:
        SECTIONS[helper] = function
        return function

    return wrap


def badge(helper: str) -> Callable[[Badge], Badge]:
    def wrap(function: Badge) -> Badge:
        BADGES[helper] = function
        return function

    return wrap


def decider(slug: str, helper: str) -> Callable[[Decider], Decider]:
    def wrap(function: Decider) -> Decider:
        DECIDERS[slug] = (helper, function)
        return function

    return wrap


def load() -> None:
    """Import the helpers' modules, so the ones that register a section have."""
    from app.ai_helpers import runner

    runner._load()


def helpers_on(request: Any = None) -> list[str]:
    """Every helper switched on now: one query, asked once per ``request``."""
    held = getattr(request, "_ai_helpers_on", None)
    if held is not None:
        return list(held)
    on = list(HelperSwitch.objects.filter(enabled=True).values_list("helper", flat=True))
    if request is not None:
        request._ai_helpers_on = on
    return on


def switched_on(request: Any = None) -> list[str]:
    """The helpers with a section on the tab that are switched on now."""
    return [h for h in helpers_on(request) if h in ON_TEEMA]


def _engagements(user: Any, matter: Any) -> Any:
    from app.matters.models import MatterEngagement

    return MatterEngagement.objects.visible_to(user).filter(matter=matter)


def _bills(matter: Any) -> list[Any]:
    """The Riigikogu bills this Teema follows (BILL_CHANGES compares every one of them)."""
    from app.register_watch.models import WatchSource, WatchTarget
    from app.riigikogu.models import Bill

    followed = WatchTarget.objects.filter(
        matter=matter, source=WatchSource.RIIGIKOGU, active=True
    ).values_list("identifier", flat=True)
    return list(Bill.objects.filter(uuid__in=[str(i) for i in followed]))


def tab_badge(user: Any, matter: Any, on: list[str] | None = None) -> int | None:
    """None: no tab. Otherwise the number of findings waiting for a decision (0 or more).

    The tab shows when a switched-on helper has anything for this Teema, waiting or
    decided; the number is what still waits.
    """
    helpers = switched_on() if on is None else on
    if not helpers:
        return None
    waiting = 0
    anything = False
    rows: Any
    if Helper.VALDKOND in helpers:
        from app.ai_helpers import valdkond

        rows = ValdkondProposal.objects.filter(matter=matter)
        asks = valdkond.waiting(rows).count()
        waiting += asks
        # One the Teema no longer needs is nothing to show.
        anything = (
            bool(asks)
            or rows.filter(status__in=[ProposalStatus.ACCEPTED, ProposalStatus.DISMISSED]).exists()
        )
    if Helper.SURVEY_MATCH in helpers:
        rows = SurveyMatch.objects.filter(engagement__in=_engagements(user, matter)).exclude(
            status=ProposalStatus.REJECTED
        )
        waiting += rows.filter(status=ProposalStatus.PENDING).count()
        anything = anything or rows.exists()
    if Helper.BILL_CHANGES in helpers and not anything:
        from app.ai_helpers import register_drafts

        anything = bool(_bills(matter)) or bool(register_drafts.for_matter(matter))
    if any(h in helpers for h in OWN_SECTIONS):
        load()
        for helper, count in BADGES.items():
            if helper in helpers:
                more, has = count(user, matter)
                waiting += more
                anything = anything or has
    return waiting if anything else None


def panels(user: Any, matter: Any) -> list[dict[str, Any]]:
    """One section per switched-on helper, with this Teema's own findings."""
    from app.ai_helpers import bill_changes, register_drafts, survey_match, valdkond
    from app.taxonomy.vocabulary import selectable_policy_areas

    out: list[dict[str, Any]] = []
    on = switched_on()
    rows: Any
    if any(h in on for h in OWN_SECTIONS):
        load()
    if Helper.VALDKOND in on:
        areas = {a.key: a.name_et for a in selectable_policy_areas()}
        rows = ValdkondProposal.objects.filter(matter=matter)
        out.append(
            {
                "key": Helper.VALDKOND,
                "label": Helper(Helper.VALDKOND).label,
                "pending": [valdkond.row_for(p, areas) for p in valdkond.waiting(rows)],
            }
        )
    if Helper.BILL_CHANGES in on:
        out.append(
            {
                "key": Helper.BILL_CHANGES,
                "label": Helper(Helper.BILL_CHANGES).label,
                "bills": [
                    {"bill": bill, "analysis": bill_changes.latest(bill)} for bill in _bills(matter)
                ],
                "drafts": register_drafts.for_matter(matter),
            }
        )
    for helper in OWN_SECTIONS:
        build = SECTIONS.get(helper)
        if helper in on and build is not None:
            out.append({"key": helper, "label": Helper(helper).label, **build(user, matter)})
    if Helper.SURVEY_MATCH in on:
        rows = SurveyMatch.objects.filter(engagement__in=_engagements(user, matter)).select_related(
            "engagement", "decided_by"
        )
        out.append(
            {
                "key": Helper.SURVEY_MATCH,
                "label": Helper(Helper.SURVEY_MATCH).label,
                "pending": [
                    {
                        "match": m,
                        "url": survey_match.survey_url(m),
                        "confidence": survey_match.CONFIDENCE.get(m.confidence, ""),
                    }
                    for m in rows.filter(status=ProposalStatus.PENDING)
                ],
                "decided": list(
                    rows.filter(status=ProposalStatus.ACCEPTED).order_by("-decided_at")[:5]
                ),
            }
        )
    for part in out:
        # What the blue dot by the section's name says: something in it waits for a decision
        # (owner, 28.12.2026). «Eelnõu muudatused» has nothing to decide.
        part.setdefault("waiting", len(part.get("pending", ())))
    return out


def opened(parts: list[dict[str, Any]]) -> None:
    """The tab was shown with these ``panels``: a section whose dot says «new to you» remembers
    what this person has now seen. Called once the page is drawn, so this visit shows the dot."""
    for part in parts:
        if "opened" in part:
            part["opened"]()
