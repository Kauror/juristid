"""Statistika → «Küsi»: the box, the conversation, the person's history, and the Haldus page
(docs/adr/0260 §2–§5).

Every route is a 404 for anybody who may not ask, and for everybody while the module is
off (`access.require_ask`). A question is a POST that answers with a redirect to the
conversation (post/redirect/get), so a reload never asks again. The Haldus page is the
technical administrator's, behind the same predicate as «AI kasutus», and exists only
while the module is on.
"""

from __future__ import annotations

import csv
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from app.core.errors import DomainError
from app.stats_chat import access, admin, chart, services
from app.stats_chat.enums import Audience, Feedback
from app.stats_chat.models import DAILY_LIMIT_MAX, NOTE_MAX, QUESTION_MAX, Question

PARAM_CONVERSATION = "vestlus"
SECTION = "kusi_andmetelt"
HISTORY_SIZE = 30


def _conversation_url(conversation: Any) -> str:
    return reverse("stats_chat:ask") + "?" + urlencode({PARAM_CONVERSATION: str(conversation)})


def _statistika_tabs() -> list[dict[str, Any]]:
    """Statistika's own tabs; «Küsi» itself is added by the strip's add-on hook."""
    from app.reporting.views import TABS

    return [
        {"key": key, "label": label, "url": reverse(route), "active": False}
        for key, label, route in TABS
    ]


def _asker(request: HttpRequest) -> Any:
    """The signed-in person (`require_ask` has already refused anybody else)."""
    return request.user


def _turn(question: Question) -> dict[str, Any]:
    """One question as the page draws it: the card, each table's picture, the steps."""
    card = dict(question.card or {})
    tables = []
    for index, table in enumerate(card.get("tables") or [], start=1):
        tables.append(
            {
                **table,
                "index": index,
                # chart_svg escapes every text and attribute it prints (tested with hostile
                # titles, headers and categories); its numbers are the table's.
                "svg": mark_safe(chart.svg(table)),  # noqa: S308
            }
        )
    steps = [
        {
            "number": number,
            "tool": step.get("tool"),
            "arguments": ", ".join(
                f"{key}={value}"
                for key, value in (step.get("arguments") or {}).items()
                if value not in (None, "", [], {})
            ),
            "outcome": step.get("outcome"),
            "error": step.get("error"),
            "duration_ms": step.get("duration_ms"),
        }
        for number, step in enumerate(question.steps or [], start=1)
    ]
    return {"question": question, "card": card, "tables": tables, "steps": steps}


@never_cache
@login_required
@require_GET
def ask_page(request: HttpRequest) -> HttpResponse:
    access.require_ask(request.user)
    turns = services.conversation_of(request.user, request.GET.get(PARAM_CONVERSATION))
    history = list(
        Question.objects.filter(user=_asker(request), turn=1)
        .exclude(conversation__in=[t.conversation for t in turns[:1]])
        .order_by("-created_at")[:HISTORY_SIZE]
    )
    return render(
        request,
        "stats_chat/ask.html",
        {
            "turns": [_turn(q) for q in turns],
            "conversation": turns[0].conversation if turns else "",
            "history": history,
            "question_max": QUESTION_MAX,
            "note_max": NOTE_MAX,
            "tab_links": _statistika_tabs(),
            "nav_active": "statistika",
            "feedback": Feedback,
        },
    )


@never_cache
@login_required
@require_POST
def ask_post(request: HttpRequest) -> HttpResponse:
    access.require_ask(request.user)
    conversation = request.POST.get(PARAM_CONVERSATION) or None
    try:
        question = services.ask(request.user, request.POST.get("kysimus", ""), conversation)
    except DomainError as error:
        messages.error(request, str(error))
        return HttpResponseRedirect(
            _conversation_url(conversation) if conversation else reverse("stats_chat:ask")
        )
    return HttpResponseRedirect(_conversation_url(question.conversation) + f"#k-{question.pk}")


@never_cache
@login_required
@require_POST
def feedback(request: HttpRequest, pk: Any) -> HttpResponse:
    access.require_ask(request.user)
    try:
        question = services.give_feedback(
            request.user, pk, request.POST.get("hinnang", ""), request.POST.get("markus", "")
        )
    except DomainError as error:
        messages.error(request, str(error))
        return HttpResponseRedirect(reverse("stats_chat:ask"))
    messages.success(request, "Aitäh, tagasiside on salvestatud.")
    return HttpResponseRedirect(_conversation_url(question.conversation) + f"#k-{question.pk}")


@never_cache
@login_required
@require_GET
def table_csv(request: HttpRequest, pk: Any, index: int) -> HttpResponse:
    """One card table as CSV: the person's own question only, the cells as stored."""
    from app.audit.access import record_export
    from app.core.csv_safety import csv_safe_row
    from app.core.http import content_disposition

    access.require_ask(request.user)
    question = Question.objects.filter(pk=pk, user=_asker(request)).first()
    tables = list((question.card or {}).get("tables") or []) if question else []
    if not 1 <= index <= len(tables):
        raise Http404(access.NOT_HERE)
    table = tables[index - 1]
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response.write("﻿")
    writer = csv.writer(response, delimiter=";")
    writer.writerow(csv_safe_row(list(table.get("headers") or [])))
    for row in table.get("rows") or []:
        writer.writerow(csv_safe_row(["" if cell is None else cell for cell in row]))
    response["Content-Disposition"] = content_disposition("attachment", f"kusi-{index}.csv")
    record_export(
        request,
        export="stats_chat.table",
        file_format="csv",
        rows=len(table.get("rows") or []),
        params=None,
    )
    return response


# -- Haldus ------------------------------------------------------------------------------


def _admin_actor(request: HttpRequest) -> Any:
    from app.accounts import admin_session

    if admin_session.administrator_actor(request) is None:
        raise Http404(access.NOT_HERE)
    user = admin_session.verified_administrator(request)
    if user is None:
        raise Http404(access.NOT_HERE)
    return user


@never_cache
@require_GET
def admin_page(request: HttpRequest) -> HttpResponse:
    from app.accounts.models import User
    from app.haldus.views import _context, _require

    _require(request, SECTION)
    return render(
        request,
        "stats_chat/admin.html",
        _context(
            request,
            SECTION,
            **admin.overview(),
            audiences=Audience.choices,
            users=list(User.objects.filter(is_active=True).order_by("display_name")),
            daily_max=DAILY_LIMIT_MAX,
            cap_max=admin.CAP_MAX,
        ),
    )


@never_cache
@require_http_methods(["POST"])
def admin_save(request: HttpRequest) -> HttpResponse:
    from app.accounts.models import User
    from app.haldus.views import _require

    _require(request, SECTION)
    actor = _admin_actor(request)
    try:
        try:
            daily = int(request.POST.get("paevas", "") or 0)
        except ValueError as error:
            raise DomainError(admin.BAD_DAILY) from error
        ids = [v for v in request.POST.getlist("inimesed") if v]
        people = list(User.objects.filter(pk__in=ids, is_active=True))
        if len(people) != len(set(ids)):
            raise DomainError("Mõnda valitud inimest ei leitud.")
        cap: Decimal = admin.parse_cap(request.POST.get("kulupiir", ""))
        admin.update(
            audience=request.POST.get("kes", ""),
            people=people,
            daily_limit=daily,
            monthly_cap_eur=cap,
            actor=actor,
        )
        messages.success(request, "«Küsi andmetelt» seaded salvestati.")
    except DomainError as refusal:
        messages.error(request, str(refusal))
    return HttpResponseRedirect(reverse("stats_chat:admin"))
