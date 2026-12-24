"""Haldus → Versiooni uuendamine (docs/adr/0275).

For a verified administrator who administers accounts, on a server whose updater reports.
The page shows what the updater offers and writes a request down; the updater on the host
does the rest (`app/version_update/requests.py`). Starting asks for a fresh proof.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from app.accounts import admin_session
from app.core.client_ip import client_ip
from app.haldus.views import NOT_HERE, _context, _require
from app.version_update import publishing, reports, requests
from app.version_update.models import Kind, State, UpdateRequest

SECTION = "versioon"
FRESH_TO_UPDATE = "Kinnita enne uuendamist uuesti oma isik."
FRESH_TO_PUBLISH = "Kinnita enne avaldamist uuesti oma isik."
#: How long the updater watches a version it opened (`watch_version` in juristid-update.sh).
WATCHED_FOR = dt.timedelta(minutes=30)
HISTORY = 20
LOOK = {State.INSTALLED: "statechip--ok", State.CANCELLED: ""}


def _back() -> str:
    return reverse("haldus:version_update")


def _actor(request: HttpRequest) -> Any:
    user = admin_session.verified_administrator(request)
    if admin_session.administrator_actor(request) is None or user is None:
        raise Http404(NOT_HERE)
    return user


def _facts(request: HttpRequest) -> dict[str, Any]:
    return {
        "ip_address": client_ip(request),
        "user_agent": request.META.get("HTTP_USER_AGENT", ""),
    }


def _closed_for(item: UpdateRequest) -> int | None:
    """Minutes the site was closed, where that is known.

    A version that went back after it had opened closed the site twice; only the first
    opening was written down.
    """
    until = item.opened_at
    if item.state == State.WENT_BACK:
        until = None if item.opened_at else item.finished_at
    if item.started_at is None or until is None:
        return None
    return max(1, round((until - item.started_at).total_seconds() / 60))


def _publishing(request: HttpRequest, urgent: bool) -> Any:
    """What the page says about publishing; None on a server that publishes nothing.

    The passphrase is asked for only once the proof is fresh: typed before, it would have to
    be thrown away.
    """
    word = publishing.latest()
    offer, published = word.offer, word.published
    if offer is None and published is None:
        return None
    waiting = publishing.under_way()
    before = publishing.failed(offer, Kind.PUBLISH) if offer else None
    return {
        "offer": offer,
        "published": published,
        "publisher": publishing.publisher(published) if published else None,
        "waiting": waiting,
        # The host looks every minute; its timer or the server itself has stopped.
        "silent": bool(waiting and waiting.not_after <= timezone.now()),
        "failed": before,
        "not_withdrawn": publishing.failed(published, Kind.WITHDRAW) if published else None,
        "ask_passphrase": not admin_session.needs_fresh_proof(request),
        "urgent": urgent or bool(before and before.urgent),
        "longest": publishing.LONGEST,
    }


def _page(request: HttpRequest, *, when: str = "", urgent: bool = False) -> HttpResponse:
    report = reports.latest()
    offer = report.offer if report else None
    running = requests.open_request()
    past = list(requests.finished()[:HISTORY])
    last = past[0] if past else None
    refused = None
    if last and last.state == State.NOT_STARTED and offer and offer.sequence == last.sequence:
        refused = last
    night = bool(offer and offer.night_allowed)
    if when not in ("NIGHT", "NOW") or not night:
        when = "NIGHT" if night and offer and not offer.urgent else "NOW"
    return render(
        request,
        "haldus/version_update.html",
        _context(
            request,
            SECTION,
            report=report,
            offer=offer,
            open=running,
            watched_until=running.opened_at + WATCHED_FOR
            if running and running.opened_at
            else None,
            failed=requests.failure(report) if report else None,
            refused=refused,
            when=when,
            publishing=_publishing(request, urgent),
            history=[
                (item, _closed_for(item), LOOK.get(State(item.state), "statechip--problem"))
                for item in past
            ],
        ),
    )


@never_cache
@require_http_methods(["GET", "POST"])
def version_update_page(request: HttpRequest) -> HttpResponse:
    """The page; a POST asks for the version it showed.

    When that is not the version offered any more, or somebody else was first, nothing is
    written and the page shows how things stand.
    """
    from app.accounts.admin_views import ask_for_fresh_proof, take_unsaved_change

    _require(request, SECTION)
    if request.method == "GET":
        kept = take_unsaved_change(request) or {}
        return _page(request, when=kept.get("when", ""), urgent="urgent" in kept)
    if admin_session.needs_fresh_proof(request):
        return ask_for_fresh_proof(request, _back(), message=FRESH_TO_UPDATE, keep=["when"])
    sequence = request.POST.get("sequence", "")
    if sequence.isascii() and sequence.isdecimal():
        requests.ask(
            actor=_actor(request),
            sequence=int(sequence[:9]),
            fingerprint=request.POST.get("fingerprint", ""),
            when=request.POST.get("when", ""),
            **_facts(request),
        )
    return HttpResponseRedirect(_back())


@require_http_methods(["POST"])
def cancel(request: HttpRequest, pk: Any) -> HttpResponse:
    """Call it off, until the updater has taken it. That needs no fresh proof."""
    _require(request, SECTION)
    item = get_object_or_404(UpdateRequest, pk=pk)
    requests.cancel(item, actor=_actor(request), **_facts(request))
    return HttpResponseRedirect(_back())


def _named(request: HttpRequest) -> dict[str, Any]:
    """The release the page showed. A number that is none names nothing."""
    sequence = request.POST.get("sequence", "")
    return {
        "sequence": int(sequence[:9]) if sequence.isascii() and sequence.isdecimal() else 0,
        "fingerprint": request.POST.get("fingerprint", ""),
    }


@sensitive_post_parameters("passphrase")
@never_cache
@require_http_methods(["POST"])
def publish(request: HttpRequest) -> HttpResponse:
    """Ask the host to publish the version that runs here to the live servers."""
    from app.accounts.admin_views import ask_for_fresh_proof

    _require(request, SECTION)
    if admin_session.needs_fresh_proof(request):
        return ask_for_fresh_proof(request, _back(), message=FRESH_TO_PUBLISH, keep=["urgent"])
    publishing.publish(
        actor=_actor(request),
        urgent="urgent" in request.POST,
        passphrase=request.POST.get("passphrase", ""),
        **_named(request),
        **_facts(request),
    )
    return HttpResponseRedirect(_back())


@require_http_methods(["POST"])
def withdraw(request: HttpRequest) -> HttpResponse:
    """Take it back. Like calling an update off, that needs no fresh proof."""
    _require(request, SECTION)
    publishing.withdraw(actor=_actor(request), **_named(request), **_facts(request))
    return HttpResponseRedirect(_back())
