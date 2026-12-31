"""The write surfaces for the three structured Matter facts.

There were three generated department views here as well — Olulised tähtajad,
Jõustuvad aktid and Töövõidud — and they are gone as destinations. A Teema is
found in one place now: `Töövõit` and `Jõustumine` are structured filters on the
register, and an `Oluline tähtaeg` is the Matter owner's own upcoming work in
Minu asjad. Nothing about the facts themselves changed — same models, same rows,
same history, same forms below — only where a reader consumes them
(docs/adr/0071). ``app.intelligence.urls`` answers every old address.

Writes are ``@login_required`` **and** check a business role, because the
shared-gate sentinel is not a person and must never become an audit actor
(Stage-2D auth brief 6, Stage-2G brief 29).

Every Matter lookup goes through :func:`_matter_for` and raises 404 rather than
403 for a Matter the reader may not see, following the convention
``app.matters.views`` established: a 403 would confirm that a restricted record
with that id exists.

The routes that add a `Jõustumine` or a `Töövõit` answer two shapes: an ordinary
request gets a standalone page, and an HTMX request gets :func:`_facts_fragment`
— this app's own fact block, built from this app's own selector
(docs/adr/0065). **The Teema page uses neither**: it records both facts through
`+ Lisa` and no longer includes the block. The routes were kept on purpose when
the page stopped linking to them (docs/adr/0074, Consequences).

Correcting and cancelling an existing record are still full-page POSTs that
redirect back to the section anchor.
"""

from __future__ import annotations

from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from app.core.authorization import may_review_work_victory
from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.intelligence import services
from app.intelligence.forms import (
    EffectiveDateForm,
    ImportantDateForm,
    ReasonForm,
    WorkVictoryForm,
)
from app.intelligence.models import (
    MatterEffectiveDate,
    MatterImportantDate,
    MatterWorkVictory,
)
from app.matters.models import Matter


def _matter_for(request: HttpRequest, matter_id: Any) -> Matter:
    return get_object_or_404(Matter.objects.visible_to(request.user), pk=matter_id)


def _matter_anchor(matter: Matter, anchor: str) -> str:
    return f"{reverse('matters:matter_detail', kwargs={'pk': matter.pk})}#{anchor}"


# ---------------------------------------------------------------------------
# Writing, from the Matter page
# ---------------------------------------------------------------------------


def _render_form(
    request: HttpRequest,
    matter: Matter,
    form: Any,
    *,
    heading: str,
    action: str,
    submit: str,
    back: str = "Tühista",
    status: int = 200,
    help_text: str = "",
) -> HttpResponse:
    return render(
        request,
        "intelligence/fact_form.html",
        {
            "matter": matter,
            "form": form,
            "heading": heading,
            "form_action": action,
            "submit_label": submit,
            "back_label": back,
            "help_text": help_text,
            "nav_active": "teemad",
        },
        status=status,
    )


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def add_important_date(request: HttpRequest, matter_id: Any) -> HttpResponse:
    matter = _matter_for(request, matter_id)
    action = reverse("intelligence:add_important_date", kwargs={"matter_id": matter.pk})

    if request.method == "POST":
        form = ImportantDateForm(request.POST)
        if form.is_valid():
            try:
                services.add_important_date(
                    matter=matter, actor=request.user, **form.as_service_kwargs()
                )
            except DomainError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Oluline tähtaeg lisatud.")
                return redirect(_matter_anchor(matter, "olulised-tahtajad"))
        return _render_form(
            request,
            matter,
            form,
            heading="Lisa oluline tähtaeg",
            action=action,
            submit="Salvesta",
            status=400,
        )

    return _render_form(
        request,
        matter,
        ImportantDateForm(),
        heading="Lisa oluline tähtaeg",
        action=action,
        submit="Salvesta",
        help_text=(
            "Oodatav sündmus, mida osakond jälgib. Kui täpne kuupäev ei ole teada, "
            "vali kvartal, poolaasta või aasta — süsteem ei tekita päeva juurde."
        ),
    )


def _retry_form(form: Any, request: HttpRequest, conflict: Any) -> Any:
    """The refused form again: the person's values, the stored revision, the reason."""
    retry = request.POST.copy()
    retry["revision"] = services.fact_revision(conflict.current)
    # The stored address the form was checked against travels with it, so an
    # untouched historical link is not refused on the way back (owner decision D10).
    extra = (
        {"stored_source_url": form.stored_source_url} if hasattr(form, "stored_source_url") else {}
    )
    again = type(form)(retry, **extra)
    again.is_valid()
    again.add_error(None, str(conflict))
    return again


#: What an unchanged `Muuda` is told: nothing was saved, so nothing «muudetud».
NOTHING_CHANGED = "Muudatusi ei olnud."


def _say_saved(request: HttpRequest, saved: Any, form: Any, changed: str) -> None:
    """«…muudetud» only when the save changed the record.

    A correction that changes nothing writes nothing and keeps the record's
    version (`services._unchanged`), so the version the form was drawn from is
    still the stored one — and the page must not claim a change either.
    """
    if services.fact_revision(saved) == (form.cleaned_data.get("revision") or ""):
        messages.info(request, NOTHING_CHANGED)
    else:
        messages.success(request, changed)


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def edit_important_date(request: HttpRequest, matter_id: Any, pk: Any) -> HttpResponse:
    matter = _matter_for(request, matter_id)
    record = get_object_or_404(
        MatterImportantDate.objects.visible_to(request.user), pk=pk, matter=matter
    )
    action = reverse(
        "intelligence:edit_important_date", kwargs={"matter_id": matter.pk, "pk": record.pk}
    )

    if request.method == "POST":
        form = ImportantDateForm(request.POST)
        if form.is_valid():
            try:
                saved = services.update_important_date(
                    record=record,
                    actor=request.user,
                    expected_revision=form.cleaned_data.get("revision") or "",
                    **form.as_service_kwargs(),
                )
            except services.FactEditConflict as conflict:
                # Somebody changed this record after the form was opened. What
                # this person typed comes back, the token moves to the stored
                # version so a second press is a decision rather than another
                # refusal, and nothing was overwritten (ENG-028).
                return _render_form(
                    request,
                    matter,
                    _retry_form(form, request, conflict),
                    heading="Muuda olulist tähtaega",
                    action=action,
                    submit="Salvesta",
                    status=409,
                )
            except DomainError as error:
                form.add_error(None, str(error))
            else:
                _say_saved(request, saved, form, "Oluline tähtaeg muudetud.")
                return redirect(_matter_anchor(matter, "olulised-tahtajad"))
        return _render_form(
            request,
            matter,
            form,
            heading="Muuda olulist tähtaega",
            action=action,
            submit="Salvesta",
            status=400,
        )

    return _render_form(
        request,
        matter,
        ImportantDateForm.from_record(record),
        heading="Muuda olulist tähtaega",
        action=action,
        submit="Salvesta",
        help_text="Varasem väärtus jääb muudatuste ajalukku.",
    )


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def cancel_important_date(request: HttpRequest, matter_id: Any, pk: Any) -> HttpResponse:
    matter = _matter_for(request, matter_id)
    record = get_object_or_404(
        MatterImportantDate.objects.visible_to(request.user), pk=pk, matter=matter
    )
    action = reverse(
        "intelligence:cancel_important_date", kwargs={"matter_id": matter.pk, "pk": record.pk}
    )

    if request.method == "POST":
        form = ReasonForm(request.POST)
        if form.is_valid():
            try:
                services.cancel_important_date(
                    record=record,
                    actor=request.user,
                    reason=form.cleaned_data.get("reason") or "",
                )
            except DomainError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Oluline tähtaeg märgitud tühistatuks.")
                return redirect(_matter_anchor(matter, "olulised-tahtajad"))
        return _render_form(
            request,
            matter,
            form,
            heading=f"Tühista tähtaeg: {record.display_date}",
            action=action,
            submit="Tühista tähtaeg",
            back="Tagasi",
            status=400,
        )

    return _render_form(
        request,
        matter,
        ReasonForm(),
        heading=f"Tühista tähtaeg: {record.display_date}",
        action=action,
        submit="Tühista tähtaeg",
        back="Tagasi",
        help_text=(
            "Kirje ei kustu. See jääb teemale nähtavaks tühistatuna, sest ka ärajäänud "
            "ootus on osa teema ajaloost."
        ),
    )


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def edit_effective_date(request: HttpRequest, matter_id: Any, pk: Any) -> HttpResponse:
    matter = _matter_for(request, matter_id)
    record = get_object_or_404(
        MatterEffectiveDate.objects.visible_to(request.user), pk=pk, matter=matter
    )
    action = reverse(
        "intelligence:edit_effective_date", kwargs={"matter_id": matter.pk, "pk": record.pk}
    )

    if request.method == "POST":
        form = EffectiveDateForm(request.POST, stored_source_url=record.source_url)
        if form.is_valid():
            try:
                saved = services.update_effective_date(
                    record=record,
                    actor=request.user,
                    expected_revision=form.cleaned_data.get("revision") or "",
                    **form.as_service_kwargs(),
                )
            except services.FactEditConflict as conflict:
                # Somebody changed this record after the form was opened. What
                # this person typed comes back, the token moves to the stored
                # version so a second press is a decision rather than another
                # refusal, and nothing was overwritten (ENG-028).
                return _render_form(
                    request,
                    matter,
                    _retry_form(form, request, conflict),
                    heading="Muuda jõustumist",
                    action=action,
                    submit="Salvesta",
                    status=409,
                )
            except DomainError as error:
                form.add_error(None, str(error))
            else:
                _say_saved(request, saved, form, "Jõustumine muudetud.")
                return redirect(_matter_anchor(matter, "joustumine"))
        return _render_form(
            request,
            matter,
            form,
            heading="Muuda jõustumist",
            action=action,
            submit="Salvesta",
            status=400,
        )

    return _render_form(
        request,
        matter,
        EffectiveDateForm.from_record(record),
        heading="Muuda jõustumist",
        action=action,
        submit="Salvesta",
    )


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def cancel_effective_date(request: HttpRequest, matter_id: Any, pk: Any) -> HttpResponse:
    matter = _matter_for(request, matter_id)
    record = get_object_or_404(
        MatterEffectiveDate.objects.visible_to(request.user), pk=pk, matter=matter
    )
    action = reverse(
        "intelligence:cancel_effective_date", kwargs={"matter_id": matter.pk, "pk": record.pk}
    )

    if request.method == "POST":
        form = ReasonForm(request.POST)
        if form.is_valid():
            try:
                services.cancel_effective_date(
                    record=record,
                    actor=request.user,
                    reason=form.cleaned_data.get("reason") or "",
                )
            except DomainError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Jõustumine märgitud tühistatuks.")
                return redirect(_matter_anchor(matter, "joustumine"))
        return _render_form(
            request,
            matter,
            form,
            heading=f"Tühista jõustumine: {record.display_when}",
            action=action,
            submit="Tühista jõustumine",
            back="Tagasi",
            status=400,
        )

    return _render_form(
        request,
        matter,
        ReasonForm(),
        heading=f"Tühista jõustumine: {record.display_when}",
        action=action,
        submit="Tühista jõustumine",
        back="Tagasi",
        help_text="Kirje jääb teemale nähtavaks tühistatuna.",
    )


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def edit_work_victory(request: HttpRequest, matter_id: Any, pk: Any) -> HttpResponse:
    matter = _matter_for(request, matter_id)
    record = get_object_or_404(
        MatterWorkVictory.objects.visible_to(request.user), pk=pk, matter=matter
    )
    action = reverse(
        "intelligence:edit_work_victory", kwargs={"matter_id": matter.pk, "pk": record.pk}
    )

    if request.method == "POST":
        form = WorkVictoryForm(request.POST, stored_source_url=record.source_url)
        if form.is_valid():
            try:
                saved = services.update_work_victory(
                    record=record,
                    actor=request.user,
                    expected_revision=form.cleaned_data.get("revision") or "",
                    **form.as_service_kwargs(),
                )
            except services.FactEditConflict as conflict:
                # Somebody changed this record after the form was opened. What
                # this person typed comes back, the token moves to the stored
                # version so a second press is a decision rather than another
                # refusal, and nothing was overwritten (ENG-028).
                return _render_form(
                    request,
                    matter,
                    _retry_form(form, request, conflict),
                    heading="Muuda töövõidu kirjet",
                    action=action,
                    submit="Salvesta",
                    status=409,
                )
            except DomainError as error:
                form.add_error(None, str(error))
            else:
                _say_saved(request, saved, form, "Töövõidu kirje muudetud.")
                return redirect(_matter_anchor(matter, "toovoidud"))
        return _render_form(
            request,
            matter,
            form,
            heading="Muuda töövõidu kirjet",
            action=action,
            submit="Salvesta",
            status=400,
        )

    return _render_form(
        request,
        matter,
        WorkVictoryForm.from_record(record),
        heading="Muuda töövõidu kirjet",
        action=action,
        submit="Salvesta",
        help_text="Sõnastuse muutmine ei muuda kirje seisu.",
    )


@login_required
@require_http_methods(["GET", "POST"])
def confirm_work_victory(request: HttpRequest, matter_id: Any, pk: Any) -> HttpResponse:
    """Deliberate, and department-head only.

    A confirmed work victory is the Chamber's own claim about its influence, so
    the decision belongs with the person answerable for it — and it is a
    separate act from editing the wording, never a side effect of one
    (Stage-2G brief 25, 53).
    """
    matter = _matter_for(request, matter_id)
    if not may_review_work_victory(request.user):
        raise PermissionDenied("Töövõitu saab kinnitada ainult osakonnajuhataja.")
    record = get_object_or_404(
        MatterWorkVictory.objects.visible_to(request.user), pk=pk, matter=matter
    )

    if request.method == "POST":
        try:
            services.confirm_work_victory(record=record, actor=request.user)
        except DomainError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, "Töövõit kinnitatud.")
        return redirect(_matter_anchor(matter, "toovoidud"))

    return render(
        request,
        "intelligence/confirm_work_victory.html",
        {
            "matter": matter,
            "record": record,
            "nav_active": "teemad",
            "form_action": reverse(
                "intelligence:confirm_work_victory",
                kwargs={"matter_id": matter.pk, "pk": record.pk},
            ),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def reject_work_victory(request: HttpRequest, matter_id: Any, pk: Any) -> HttpResponse:
    matter = _matter_for(request, matter_id)
    if not may_review_work_victory(request.user):
        raise PermissionDenied("Töövõidu otsuse saab teha ainult osakonnajuhataja.")
    record = get_object_or_404(
        MatterWorkVictory.objects.visible_to(request.user), pk=pk, matter=matter
    )
    action = reverse(
        "intelligence:reject_work_victory", kwargs={"matter_id": matter.pk, "pk": record.pk}
    )

    if request.method == "POST":
        form = ReasonForm(request.POST)
        if form.is_valid():
            try:
                services.reject_work_victory(
                    record=record,
                    actor=request.user,
                    reason=form.cleaned_data.get("reason") or "",
                )
            except DomainError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Märgitud mitterealiseerunuks.")
                return redirect(_matter_anchor(matter, "toovoidud"))
        return _render_form(
            request,
            matter,
            form,
            heading="Märgi mitterealiseerunuks",
            action=action,
            submit="Märgi mitterealiseerunuks",
            status=400,
        )

    return _render_form(
        request,
        matter,
        ReasonForm(),
        heading="Märgi mitterealiseerunuks",
        action=action,
        submit="Märgi mitterealiseerunuks",
        help_text="Kirje jääb alles. Osakond näeb, mida loodeti ja mis ei õnnestunud.",
    )
