"""Statistika → «Küsi»: the question box and the conversation (docs/adr/0260 §3).

Every route is a 404 for anybody who may not ask, and for everybody while the module is
off (`access.require_ask`). A question is a POST that answers with a redirect to the
conversation (post/redirect/get), so a reload never asks again.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from app.core.errors import DomainError
from app.stats_chat import access, services
from app.stats_chat.models import QUESTION_MAX

PARAM_CONVERSATION = "vestlus"


def _conversation_url(conversation: Any) -> str:
    return reverse("stats_chat:ask") + "?" + urlencode({PARAM_CONVERSATION: str(conversation)})


def _statistika_tabs() -> list[dict[str, Any]]:
    from app.reporting.views import TABS

    links = [
        {"key": key, "label": label, "url": reverse(route), "active": False}
        for key, label, route in TABS
    ]
    links.append({"key": "kusi", "label": "Küsi", "url": reverse("stats_chat:ask"), "active": True})
    return links


@never_cache
@login_required
@require_GET
def ask_page(request: HttpRequest) -> HttpResponse:
    access.require_ask(request.user)
    turns = services.conversation_of(request.user, request.GET.get(PARAM_CONVERSATION))
    return render(
        request,
        "stats_chat/ask.html",
        {
            "turns": turns,
            "conversation": turns[0].conversation if turns else "",
            "question_max": QUESTION_MAX,
            "tab_links": _statistika_tabs(),
            "nav_active": "statistika",
        },
    )


@never_cache
@login_required
@require_POST
def ask_post(request: HttpRequest) -> HttpResponse:
    access.require_ask(request.user)
    try:
        question = services.ask(
            request.user,
            request.POST.get("kysimus", ""),
            request.POST.get(PARAM_CONVERSATION) or None,
        )
    except DomainError as error:
        messages.error(request, str(error))
        conversation = request.POST.get(PARAM_CONVERSATION)
        return HttpResponseRedirect(
            _conversation_url(conversation) if conversation else reverse("stats_chat:ask")
        )
    return HttpResponseRedirect(_conversation_url(question.conversation) + f"#k-{question.pk}")
