"""The proposals behind a number of «Koja ettepanekute arvestamine» (docs/adr/0264).

`/statistika/ettepanekud/`: one row per proposal of the period, as the block counted it
(`proposal_outcomes.answers`), fifty a page, with the lawyer's answer or the model's reading,
each opening its Teema's «AI» tab. No column names a person: the block is the department's
(owner, 19.12.2026).
While the helper is not on for the whole department there is no block, and no list behind it.
"""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from app.ai_helpers.enums import Verdict
from app.reporting import opinion_stats as stats
from app.reporting import opinion_views, proposal_outcomes


@login_required
@require_GET
def proposal_rows(request: HttpRequest) -> HttpResponse:
    from app.reporting.views import PAGE_SIZE, TABS, _page_number

    if not proposal_outcomes.department_wide():
        raise Http404
    today = timezone.localdate()
    period = stats.parse_period(request.GET, today)
    show = str(request.GET.get("naita", "") or "")
    show = show if show in proposal_outcomes.LABELS else proposal_outcomes.ALL
    verdict = str(request.GET.get("tulemus", "") or "")
    verdict = verdict if verdict in Verdict.values else ""
    guess = str(request.GET.get("ai", "") or "")
    guess = guess if guess in Verdict.values else ""
    found = proposal_outcomes.answers(request.user, period, show, verdict, guess)
    paginator = Paginator(found, PAGE_SIZE)
    page = paginator.get_page(_page_number(request.GET.get("leht")))
    query = request.GET.copy()
    query.pop("leht", None)
    label = proposal_outcomes.LABELS[show]
    if verdict:
        label = str(Verdict(verdict).label)
    elif guess:
        label = proposal_outcomes.ai_label(Verdict(guess).label)
    return render(
        request,
        "reporting/proposal_rows.html",
        {
            "tabs": TABS,
            "active_tab": "arvamused",
            "nav_active": "statistika",
            "title": proposal_outcomes.TITLE,
            "label": label,
            "period": period,
            "period_refusal": stats.period_refusal(request.GET, today),
            "rows": proposal_outcomes.rows(page.object_list),
            "total": paginator.count,
            "page": page,
            "query_string": query.urlencode(),
            "back_url": opinion_views._url(
                "reporting:dashboard", **opinion_views._period_query(period)
            ),
        },
    )
