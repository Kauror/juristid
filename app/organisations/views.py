"""Inline institution creation.

One endpoint, reused by every field that names a counterparty: the Matter's
sender and addressee, the intake form's sender, and a Submission's recipients,
information copies and joint submitters. They are different *relationships* to
the same entity, so they share one Organisation table and one create path —
separate incoming and outgoing tables would make "did we ever write to the body
that wrote to us" unanswerable.
"""

from __future__ import annotations

import json
import re
from typing import Any

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.organisations.forms import OrganisationQuickCreateForm
from app.organisations.models import Organisation
from app.organisations.services import get_or_create_organisation

#: `target` is the picker's form field name. It becomes an element id, a CSS
#: selector (`hx-target`), a query value and a JSON value, so only a plain field
#: name is accepted (audit SEC-09 / WEB-05: a quote in it extended hx-vals).
TARGET = re.compile(r"[a-z][a-z0-9_]{0,39}")
UNKNOWN_TARGET = "Tundmatu väli."
#: The picker's visible label, echoed back; longer is cut, never echoed whole.
LABEL_MAX = 80


def _hx_vals(target: str, label: str, multiple: bool) -> str:
    """The Salvesta button's hx-vals: real JSON, so a label is one value whatever
    it holds; the template's autoescape then makes it a safe attribute (SEC-09)."""
    return json.dumps({"target": target, "label": label, "multiple": "1" if multiple else "0"})


def _form_context(form: Any, target: str, label: str, multiple: bool) -> dict[str, Any]:
    return {
        "form": form,
        "target": target,
        "label": label,
        "multiple": multiple,
        "hx_vals": _hx_vals(target, label, multiple),
    }


def _options_context(target: str, selected: Organisation | None, **extra: Any) -> dict[str, Any]:
    return {
        "target": target,
        "organisations": Organisation.objects.order_by("name"),
        "selected": selected,
        "form": OrganisationQuickCreateForm(),
        **extra,
    }


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def quick_create(request: HttpRequest) -> HttpResponse:
    """Create an institution without leaving the form that needed it.

    Returns the refreshed picker with the new row already selected, so the user
    carries on rather than losing what they had typed.
    """
    target = request.GET.get("target") or request.POST.get("target") or "organisation"
    if not TARGET.fullmatch(target):
        return HttpResponseBadRequest(UNKNOWN_TARGET)
    field_label = request.GET.get("label") or request.POST.get("label") or "Organisatsioon"
    field_label = field_label[:LABEL_MAX]
    multiple = (request.GET.get("multiple") or request.POST.get("multiple") or "") == "1"

    if request.method == "GET":
        # `cancel` hands the picker straight back, so backing out of the
        # create panel restores the field rather than leaving the user stuck
        # inside a form they no longer want.
        if request.GET.get("cancel"):
            return render(
                request,
                "organisations/partials/picker.html",
                _options_context(target, None, label=field_label, multiple=multiple),
            )
        return render(
            request,
            "organisations/partials/quick_create_form.html",
            _form_context(OrganisationQuickCreateForm(), target, field_label, multiple),
        )

    form = OrganisationQuickCreateForm(request.POST)
    if not form.is_valid():
        return render(
            request,
            "organisations/partials/quick_create_form.html",
            _form_context(form, target, field_label, multiple),
            status=400,
        )

    # The one resolver, the same one every typed counterparty name goes
    # through: an exact match is reused, a name two rows already carry is
    # refused here as a validation answer rather than made into a third row,
    # and a new name is created under the lock that keeps two simultaneous
    # clicks from creating it twice (ENG-045). The refusal quotes only what was
    # typed, so it cannot say anything about a Teema the institution is on.
    try:
        result = get_or_create_organisation(
            name=form.cleaned_data["name"],
            organisation_type=form.cleaned_data["organisation_type"],
            registry_code=form.cleaned_data["registry_code"],
        )
    except DomainError as error:
        form.add_error("name", str(error))
        return render(
            request,
            "organisations/partials/quick_create_form.html",
            _form_context(form, target, field_label, multiple),
            status=400,
        )

    return render(
        request,
        "organisations/partials/picker.html",
        _options_context(
            target,
            result.organisation,
            label=field_label,
            multiple=multiple,
            # Say so when an existing row was reused. Silently selecting a
            # different institution than the one somebody thought they typed is
            # how a Matter ends up filed against the wrong ministry.
            reused=not result.created,
        ),
    )
