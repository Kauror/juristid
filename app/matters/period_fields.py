"""The `Täpsus` control more than one form file uses: which precisions are offered,
the fields and chips that ask for a day, month, quarter or year, and the day a
stated period is anchored to.

Out of `app/matters/forms.py`, which is being split by page. Nothing here
imports a form; what every form shares comes from `app/matters/form_fields.py`.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from django import forms

from app.core.widgets import EstonianDateField, EstonianDateInput
from app.matters.form_fields import SELECT_WIDGET
from app.workflow.dates import (
    HALF_CHOICES,
    MAX_YEAR,
    MIN_YEAR,
    MONTH_CHOICES,
    QUARTER_CHOICES,
    InvalidPeriod,
    bounds_for,
    format_at_precision,
)
from app.workflow.enums import DatePrecision

#: What a person may choose when stating a date they are recording now.
#:
#: Four, and the labels are the four things somebody actually knows: a day, a
#: month, a quarter, a year. `DatePrecision` keeps six values and every one of
#: them still stores, renders and compares correctly — this tuple decides what
#: is *offered*, which is a different question (docs/adr/0079 §1).
#:
#: `HALF_YEAR` is left out because the department does not plan in halves; the
#: register's own vocabulary does, so the value stays and historical rows keep
#: reading correctly. `INFERRED` is left out because it is provenance — *this
#: day was read out of a sentence* — and is not something a person choosing a
#: precision can truthfully assert about their own answer (§7, §8).
OFFERED_PRECISION_CHOICES: tuple[tuple[str, str], ...] = (
    (DatePrecision.EXACT.value, "Täpne päev"),
    (DatePrecision.MONTH.value, "Kuu"),
    (DatePrecision.QUARTER.value, "Kvartal"),
    (DatePrecision.YEAR.value, "Aasta"),
)

#: The precisions whose answer is a single day, and which therefore need the
#: date box rather than a period select.
_DAY_PRECISIONS: tuple[str, ...] = (DatePrecision.EXACT.value, DatePrecision.INFERRED.value)


_OFFERED_PRECISIONS: frozenset[str] = frozenset(value for value, _ in OFFERED_PRECISION_CHOICES)


def precision_choices(kept: tuple[str, str] | None = None) -> tuple[tuple[str, str], ...]:
    """The four offered precisions, plus a record's own where it has one."""
    return OFFERED_PRECISION_CHOICES if kept is None else (kept, *OFFERED_PRECISION_CHOICES)


def _precision_chips(form: forms.Form, name: str) -> list[dict[str, Any]]:
    """One `Täpsus` control's radios, ready to render as chips.

    **Real radios, not buttons writing into a hidden input.** The hidden-input
    pattern this replaces could not state a precision at all with scripting off:
    the buttons did the choosing, so a reader without JavaScript was locked to
    whatever the hidden field already held. A radio group is the browser's own
    answer to «one of these», it arrives in the POST on its own, it carries
    arrow-key navigation and a focus ring for free, and the panel around it
    already uses exactly this pattern for the same reason (docs/adr/0078).

    The choices come from ``form.precision_choices`` — the same tuple that built
    the field — rather than from the field's own ``choices``, because a form
    carrying the «Muutmata» chip has five and every other form has four, and a
    control whose chips and whose validation read two different lists is a
    control that can offer something it then refuses.

    Read through the bound field when bound rather than from ``cleaned_data``:
    the save that most needs its chips back is the one that did not validate.
    """
    choices = getattr(form, "precision_choices", OFFERED_PRECISION_CHOICES)
    bound = form[name]
    chosen = str(bound.value() or choices[0][0])
    return [
        {
            "value": value,
            "label": label,
            "selected": value == chosen,
            "id": f"{bound.auto_id}_{value.lower()}",
            "name": bound.html_name,
        }
        for value, label in choices
    ]


def period_initial(
    prefix: str, value: date | None, precision: str, *, date_field: str | None = None
) -> dict[str, Any]:
    """One stored period, as the initial values its composer renders.

    The inverse of `_period_anchor`: given what the database holds, reopen the
    control on the answer somebody actually gave. An editor that opened on
    `Täpne päev` showing `01.10.2026` for a step recorded as *oktoober 2026*
    would invite a person to save the invented day back — which is the defect
    this round exists to remove, arriving through the edit path instead of the
    create one (docs/adr/0079 §3).
    """
    if value is None:
        return {}
    initial: dict[str, Any] = {f"{prefix}_precision": precision}
    if precision not in _OFFERED_PRECISIONS:
        # Only the «Muutmata» chip, selected. No control is filled in and none
        # is shown: the record's period is kept from the record itself, and
        # putting its anchor into a date box would be this product writing
        # `01.07.2027` on a screen for a fact that says *II poolaasta 2027*
        # (docs/adr/0079 §2, §9).
        return initial
    if precision in _DAY_PRECISIONS:
        initial[date_field or f"{prefix}_date"] = value
        return initial
    initial[f"{prefix}_year"] = value.year
    if precision == DatePrecision.MONTH.value:
        initial[f"{prefix}_month"] = str(value.month)
    elif precision == DatePrecision.QUARTER.value:
        initial[f"{prefix}_quarter"] = str((value.month - 1) // 3 + 1)
    return initial


def kept_precision_choice(value: date | None, precision: str) -> tuple[str, str] | None:
    """The extra chip a record carrying an unoffered precision earns.

    ``None`` for everything the control already offers, which is every record a
    person created through this product. A row imported as *II poolaasta 2027*,
    or one whose day the register's parser read out of a sentence, gets a fifth
    chip naming what it holds — selected, so that editing the sentence beside it
    keeps the date exactly as it was (docs/adr/0079 §9).

    The reader can still choose one of the four and replace it. What they cannot
    do is replace it *by accident*, which is what a control that silently
    reported `EXACT` for a half-year would arrange.
    """
    if value is None or precision in _OFFERED_PRECISIONS:
        return None
    return (precision, f"Muutmata: {format_at_precision(value, precision)}")


def _precision_controls(prefix: str, exact_name: str) -> dict[str, str]:
    """Which control in a precision group answers each precision.

    So that a refusal lands on the box the person actually typed into: ADR 0052
    §5's rule, and the reason «vali kuupäev» pinned to a sentence box points at
    the wrong field. `_period_anchor` reports a half-stated period through this
    map, and `MatterProgressForm` reports a future one through the same
    one — two refusals about one control, aimed the same way.
    """
    return {
        DatePrecision.EXACT.value: exact_name,
        DatePrecision.INFERRED.value: exact_name,
        DatePrecision.MONTH.value: f"{prefix}_month",
        DatePrecision.QUARTER.value: f"{prefix}_quarter",
        DatePrecision.HALF_YEAR.value: f"{prefix}_half",
        DatePrecision.YEAR.value: f"{prefix}_year",
    }


def _period_anchor(
    form: forms.Form, prefix: str, *, date_field: str | None = None
) -> tuple[date | None, date | None, str]:
    """Turn one prefixed precision group into an anchor, an end and a precision.

    Four surfaces carry one of these groups — the next step, an important
    deadline, a commencement and a work victory — and the composer carries two
    at once, so they cannot each be a `PeriodForm`. What they share instead is
    `app.workflow.dates.bounds_for`, which is the thing that actually matters: a
    quarter entered on any of them must produce the same stored anchor, or the
    same period would sort into two places (Stage-2G brief 49).

    ``date_field`` names the exact-day control when it is not ``<prefix>_date``.
    `Järgmine tegevus` keeps its own `target_date`, because the quick spans
    (`Täna`, `Homme`, `+1 nädal`) write into that field by name and renaming it
    would silently unhook four controls that still looked right (ADR 0052 §4).

    **The person's own answer, and no other.** An earlier reading filled a
    missing month or quarter in from the day in the date box, because the
    compact `+ Oluline tähtaeg` panel offered no month select to fill in
    (docs/adr/0074 §11). Every surface now renders the control its chosen
    precision needs, so a blank one is a question the person did not answer, and
    guessing *III kvartal* from a day somebody typed and then stopped believing
    is exactly the invented certainty this round exists to remove
    (docs/adr/0079 §1).
    """
    exact_name = date_field or f"{prefix}_date"

    def value(name: str) -> int | None:
        raw = form.cleaned_data.get(f"{prefix}_{name}")
        return int(raw) if raw not in (None, "") else None

    precision = form.cleaned_data.get(f"{prefix}_precision") or DatePrecision.EXACT.value
    exact = form.cleaned_data.get(exact_name)
    if precision in _DAY_PRECISIONS and exact is None:
        return None, None, precision

    field_for_precision = _precision_controls(prefix, exact_name)
    derived_year = value("year")
    derived_month = value("month")
    derived_quarter = value("quarter")
    derived_half = value("half")
    try:
        start, end = bounds_for(
            precision,
            exact_date=exact,
            year=derived_year,
            month=derived_month,
            quarter=derived_quarter,
            half=derived_half,
        )
    except InvalidPeriod as error:
        form.add_error(field_for_precision.get(precision, exact_name), str(error))
        return None, None, precision
    return start, end, precision


def _precision_fields(
    prefix: str, *, date_label: str, kept: tuple[str, str] | None = None
) -> dict[str, forms.Field]:
    """One precision group, named for the thing it dates.

    Built rather than declared because four surfaces need the same group under
    four prefixes, and copying twenty lines is how the second copy stops
    matching the first.

    ``kept`` is the one-record exception of docs/adr/0079 §9: ``(value, label)``
    for a stored precision this control does not otherwise offer. A `Järgmiseks`
    imported as *II poolaasta 2027* must survive somebody fixing a typo in its
    sentence, and the honest way to do that is to show the reader what will be
    kept and let them replace it — not to carry the old value in a hidden input
    they cannot see, and certainly not to rewrite it to *juuli 2027* because
    another field on the form was edited.

    It is added **per instance, from the record being edited**, so the choice
    field refuses a crafted POST naming `HALF_YEAR` on a record that never had
    one.
    """
    choices = precision_choices(kept)
    return {
        #: **No `initial`**, unlike almost every other date box in the product,
        #: and the exception is deliberate.
        #:
        #: A TEEN with no date is the one combination the domain refuses — a
        #: deadline that cannot be met, missed or planned against. Pre-filling
        #: today turns that refusal into a silent assertion that the work is due
        #: today, which is not what the person said and is worse than being
        #: asked. The browser lane caught it: the save that used to be refused
        #: started succeeding with a date nobody chose
        #: (e2e/test_lawyer_workflow.py).
        #:
        #: The same control serves `Oluline tähtaeg`, where today is rarely the
        #: answer either, and where the person may mean a quarter rather than a
        #: day. One control, one rule.
        f"{prefix}_date": EstonianDateField(
            label=date_label, required=False, widget=EstonianDateInput()
        ),
        f"{prefix}_precision": forms.ChoiceField(
            label="Täpsus",
            choices=choices,
            initial=choices[0][0],
            required=False,
            widget=forms.RadioSelect(attrs={"class": "precision__radio"}),
        ),
        f"{prefix}_month": forms.ChoiceField(
            label="Kuu", choices=(("", "—"), *MONTH_CHOICES), required=False, widget=SELECT_WIDGET
        ),
        f"{prefix}_quarter": forms.ChoiceField(
            label="Kvartal",
            choices=(("", "—"), *QUARTER_CHOICES),
            required=False,
            widget=SELECT_WIDGET,
        ),
        f"{prefix}_half": forms.ChoiceField(
            label="Poolaasta",
            choices=(("", "—"), *HALF_CHOICES),
            required=False,
            widget=SELECT_WIDGET,
        ),
        f"{prefix}_year": forms.IntegerField(
            label="Aasta",
            required=False,
            min_value=MIN_YEAR,
            max_value=MAX_YEAR,
            widget=forms.NumberInput(attrs={"class": "field__input field__input--compact"}),
        ),
    }
