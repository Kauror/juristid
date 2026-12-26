"""Shared form controls.

One entry so far, and it is here rather than in ``app/matters/form_fields.py`` because
five modules render a date and a sixth will: a date control defined next to the
Matter forms is a date control the intelligence forms copy rather than import,
and the copy is where ``mm/dd/yyyy`` came back last time.
"""

from __future__ import annotations

from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator

from app.core.dates import (
    ESTONIAN_DATE_ERROR,
    ESTONIAN_DATE_INPUT_FORMATS,
    ESTONIAN_DATE_PLACEHOLDER,
    format_estonian_date,
    impossible_date_message,
    read_flexible_date,
)
from app.workflow.dates import DAY_OUT_OF_RANGE, EARLIEST_DAY, LATEST_DAY


class EstonianDateInput(forms.DateInput):
    """A date box that renders and reads Estonian, in every browser.

    ``type="text"``, deliberately. A native date input takes its format from the
    *browser's* locale rather than the page's, so a US-English Chrome showed
    ``mm/dd/yyyy`` on an Estonian form and read ``7.9.2026`` as the 9th of July.
    No server setting reaches inside that control; the only fix is not to use it
    (app/core/dates.py).

    ``data-datepicker`` is what the calendar in ``static/js/app.js`` binds to.
    Progressive enhancement only: with scripting off this is a text box that
    accepts the same three formats the field does, which is more than the native
    control offered a keyboard user anyway.

    ``inputmode="numeric"`` puts a phone or a tablet on the number pad without
    claiming the value is a number — ``type="number"`` would let a browser
    render spinners and strip the dots.
    """

    def __init__(self, attrs: dict[str, Any] | None = None) -> None:
        defaults: dict[str, Any] = {
            "type": "text",
            "class": "field__input dateinput",
            "inputmode": "numeric",
            "autocomplete": "off",
            "placeholder": ESTONIAN_DATE_PLACEHOLDER,
            "data-datepicker": "true",
        }
        defaults.update(attrs or {})
        super().__init__(attrs=defaults)

    def format_value(self, value: Any) -> str:
        """Render the stored date the one way this application writes dates.

        Overridden rather than passed as ``format=``: Django formats through
        ``strftime``, whose no-leading-zero directive differs between the
        platform this is developed on and the one it is deployed on.

        A *string* value is returned untouched. That is a redisplayed POST — the
        text somebody typed and the server refused — and replacing it with a
        blank box loses the input while the error message says to correct it.
        """
        if value in (None, ""):
            return ""
        if isinstance(value, str):
            return value
        return format_estonian_date(value)


class EstonianDateField(forms.DateField):
    """``forms.DateField`` that reads what an Estonian writes.

    ISO stays in the accepted set. Every link, bookmark and test written before
    this field existed carries ``2026-09-07``, and refusing them would turn a
    presentation change into a data-entry outage.

    **A day outside 1.1.1990–31.12.2100 is refused** (CORR-02, JQA-008), on
    every form that uses this field, with ``DAY_OUT_OF_RANGE``. The range is the
    one `app.workflow.dates` already owned for a typed year; without it here
    ``01.01.0001`` became Tallinn midnight in year 0 UTC and a 500 on six
    doors. No day box in the application records anything older: the register
    starts in 2011, and an imported row dated earlier is read by the importer,
    which does not use this field.
    """

    widget = EstonianDateInput

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("input_formats", list(ESTONIAN_DATE_INPUT_FORMATS))
        errors = {"invalid": ESTONIAN_DATE_ERROR}
        errors.update(kwargs.pop("error_messages", None) or {})
        kwargs["error_messages"] = errors
        super().__init__(**kwargs)
        self.validators.extend(
            (
                MinValueValidator(EARLIEST_DAY, message=DAY_OUT_OF_RANGE),
                MaxValueValidator(LATEST_DAY, message=DAY_OUT_OF_RANGE),
            )
        )

    def to_python(self, value: Any) -> Any:
        """A typed day through `read_flexible_date`, the one reader URLs use too.

        ``1.1.99`` is 1.1.2099 here as it is in the datepicker, the URL filters
        and the period preview (QA26-DUP-06), and a string is a day in this box
        exactly when it is a day in a ``?saabus_alates=`` link (FUNA-10): the
        form used to take ``7.9.926`` through ``strptime`` as the year 926, and a
        URL took ``20260907`` through ``fromisoformat``. A date object, or
        nothing, goes the way ``forms.DateField`` takes it.
        """
        if isinstance(value, str):
            reading = read_flexible_date(value)
            if reading.invalid:
                # QA-03 / F-05: «31.11.2026» is in the right form and not a day.
                impossible = impossible_date_message(value)
                raise ValidationError(impossible or self.error_messages["invalid"], code="invalid")
            # Nothing typed, a lone space included, is no date.
            return reading.value
        return super().to_python(value)


class DescribedRadioSelect(forms.RadioSelect):
    """Radios that point at the explanation rendered beside them.

    The `Hetkeseis` chips on `Uus teema` carry a tooltip saying from which event
    until which event a file sits in that stage. Sighted readers get it from
    hover or from focus; a screen reader gets it from `aria-describedby`, and
    nothing else on the page can supply that — the description belongs to *this
    radio*, not to the group.

    ``descriptions`` is a ``{value: text}`` mapping the form fills in, and the id
    is derived from the option's own id, so the template that renders the bubble
    and the attribute that points at it cannot disagree about the name. An
    option with no description is left exactly as it was, which is what keeps
    the named blank option ("Määramata") free of a dangling reference.
    """

    #: Set per form instance. Django deep-copies `base_fields` — widgets
    #: included — so assigning this in `__init__` cannot leak between requests.
    descriptions: dict[str, str]

    #: How the bubble's id is built from the option's. One rule, used by the
    #: widget and by the template.
    DESCRIPTION_SUFFIX = "-selgitus"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.descriptions = {}

    def create_option(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        option = super().create_option(*args, **kwargs)
        text = self.descriptions.get(str(option["value"]), "")
        option_id = option["attrs"].get("id")
        if text and option_id:
            option["attrs"]["aria-describedby"] = f"{option_id}{self.DESCRIPTION_SUFFIX}"
        return option
