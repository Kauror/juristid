"""Haldus → Süsteem ja õigused → Tarkvara versioonid (docs/adr/0256).

For a verified technical administrator (`may_open_system`), like Süsteemi seis. The page calls no
outside service: it lays out the last hand-over and what this process runs. The two POSTs switch
the optional model assessment and ask for a new one; the model itself is asked only by
`manage.py assess_software_updates`, which the host runs with the model's key.
"""

from __future__ import annotations

from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app.accounts import admin_session
from app.haldus.views import NOT_HERE, _context, _require
from app.software_updates import assess, reading

SECTION = "tarkvara"


@never_cache
@require_http_methods(["GET"])
def software(request: HttpRequest) -> HttpResponse:
    _require(request, SECTION)
    found = reading.overview()
    switch = assess.setting()
    latest = assess.latest_for(found.reading)
    return render(
        request,
        "haldus/software.html",
        _context(
            request,
            SECTION,
            overview=found,
            status_labels=reading.STATUS_LABELS,
            assessment_switch=switch,
            assessment=latest,
            assessment_current=bool(
                latest and found.reading and latest.fingerprint == found.reading.fingerprint
            ),
            verdicts=assess.VERDICTS,
            risks=assess.RISKS,
        ),
    )


def _actor(request: HttpRequest) -> object:
    if admin_session.administrator_actor(request) is None:
        raise Http404(NOT_HERE)
    user = admin_session.verified_administrator(request)
    if user is None:
        raise Http404(NOT_HERE)
    return user


def _back() -> HttpResponseRedirect:
    return HttpResponseRedirect(reverse("haldus:software") + "#claude-hinnang")


@require_http_methods(["POST"])
def assessment_switch(request: HttpRequest) -> HttpResponse:
    """Switch the model assessment on or off (`sees` = 1 or 0)."""
    _require(request, SECTION)
    actor = _actor(request)
    enabled = request.POST.get("sees") == "1"
    assess.switch(enabled, actor)
    messages.success(
        request,
        "Claude'i hinnang on sees: järgmine igapäevane kontroll küsib hinnangut."
        if enabled
        else "Claude'i hinnang on väljas: mudelilt enam ei küsita.",
    )
    return _back()


@require_http_methods(["POST"])
def assessment_request(request: HttpRequest) -> HttpResponse:
    """«Küsi uus hinnang»: the next run assesses even an unchanged reading."""
    _require(request, SECTION)
    actor = _actor(request)
    if not assess.setting().enabled:
        messages.error(request, "Claude'i hinnang on väljas; lülita see enne sisse.")
        return _back()
    assess.request_new(actor)
    messages.success(request, "Uus hinnang küsitakse järgmisel igapäevasel kontrollil.")
    return _back()
