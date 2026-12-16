"""The Teema page's «AI» tab: what the switched-on helpers prepared for one Teema (ADR 0255).

Owner, 16.12.2026: a helper's findings belong on the Teema they are about, next to
«Teema», «Dokumendid» and «Registritest», with the same «Kinnita» / «Jäta kõrvale» as
Haldus → AI abilised (which stays as it is). The tab is drawn only while at least one
helper is switched on and has something for this Teema.

Everybody who may open the Teema reads the tab; only a business writer is offered the
decisions, and accepting writes as that person through the same services an edit by
hand uses (`valdkond.accept`, `koda_said.accept`, `survey_match.accept`), so every
permission and source-ownership rule those services hold still applies.

Cost on an ordinary Teema page: one query (which helpers are on). The counts are asked
only when a helper is on.
"""

from __future__ import annotations

from typing import Any

from app.ai_helpers.enums import Helper, ProposalStatus
from app.ai_helpers.models import HelperSwitch, OpinionLine, SurveyMatch, ValdkondProposal

#: The helpers with something to show on a Teema, in the tab's order.
ON_TEEMA = (Helper.VALDKOND, Helper.KODA_SAID, Helper.BILL_CHANGES, Helper.SURVEY_MATCH)


def switched_on() -> list[str]:
    """The helpers switched on now, one query."""
    return list(
        HelperSwitch.objects.filter(enabled=True, helper__in=ON_TEEMA).values_list(
            "helper", flat=True
        )
    )


def _opinions(user: Any, matter: Any) -> Any:
    from app.submissions.models import Submission

    return Submission.objects.visible_to(user).filter(matter=matter)


def _engagements(user: Any, matter: Any) -> Any:
    from app.matters.models import MatterEngagement

    return MatterEngagement.objects.visible_to(user).filter(matter=matter)


def _bills(matter: Any) -> list[Any]:
    """The picked bills (BILL_CHANGES) this Teema follows in Riigikogu."""
    from app.ai_helpers import switches
    from app.register_watch.models import WatchSource, WatchTarget

    switch = switches.switch_for(Helper.BILL_CHANGES)
    if switch.pk is None:
        return []
    followed = WatchTarget.objects.filter(
        matter=matter, source=WatchSource.RIIGIKOGU, active=True
    ).values_list("identifier", flat=True)
    return list(switch.bills.filter(uuid__in=[str(i) for i in followed]))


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
        rows = ValdkondProposal.objects.filter(matter=matter).exclude(
            status=ProposalStatus.REJECTED
        )
        waiting += rows.filter(status=ProposalStatus.PENDING).count()
        anything = anything or rows.exists()
    if Helper.KODA_SAID in helpers:
        rows = OpinionLine.objects.filter(submission__in=_opinions(user, matter)).exclude(
            status=ProposalStatus.REJECTED
        )
        waiting += rows.filter(status=ProposalStatus.PENDING).count()
        anything = anything or rows.exists()
    if Helper.SURVEY_MATCH in helpers:
        rows = SurveyMatch.objects.filter(engagement__in=_engagements(user, matter)).exclude(
            status=ProposalStatus.REJECTED
        )
        waiting += rows.filter(status=ProposalStatus.PENDING).count()
        anything = anything or rows.exists()
    if Helper.BILL_CHANGES in helpers and not anything:
        anything = bool(_bills(matter))
    return waiting if anything else None


def panels(user: Any, matter: Any) -> list[dict[str, Any]]:
    """One section per switched-on helper, with this Teema's own findings."""
    from app.ai_helpers import bill_changes, survey_match, valdkond
    from app.taxonomy.vocabulary import selectable_policy_areas
    from app.workflow.enums import Track

    out: list[dict[str, Any]] = []
    on = switched_on()
    rows: Any
    if Helper.VALDKOND in on:
        areas = {a.key: a.name_et for a in selectable_policy_areas()}
        rows = ValdkondProposal.objects.filter(matter=matter).select_related("decided_by")
        out.append(
            {
                "key": Helper.VALDKOND,
                "label": Helper(Helper.VALDKOND).label,
                "pending": [
                    {
                        "proposal": p,
                        "areas": [areas.get(k, k) for k in p.policy_area_keys],
                        "track": Track(p.track).label if p.track in Track.values else "",
                        "confidence": valdkond.CONFIDENCE.get(p.confidence, p.confidence),
                    }
                    for p in rows.filter(status=ProposalStatus.PENDING)
                ],
                "decided": list(
                    rows.filter(
                        status__in=[ProposalStatus.ACCEPTED, ProposalStatus.DISMISSED]
                    ).order_by("-decided_at")[:5]
                ),
            }
        )
    if Helper.KODA_SAID in on:
        from app.ai_helpers.koda_said import LINE_MAX

        rows = OpinionLine.objects.filter(submission__in=_opinions(user, matter)).select_related(
            "submission", "decided_by"
        )
        out.append(
            {
                "key": Helper.KODA_SAID,
                "label": Helper(Helper.KODA_SAID).label,
                "pending": list(rows.filter(status=ProposalStatus.PENDING)),
                "decided": list(
                    rows.filter(status=ProposalStatus.ACCEPTED).order_by("-decided_at")[:20]
                ),
                "line_max": LINE_MAX,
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
            }
        )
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
    return out
