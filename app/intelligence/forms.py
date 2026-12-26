"""Forms parse and validate. They never write.

Every one of these hands cleaned values to a function in
``app.intelligence.services``; nothing here touches a model field, so the audit
trail and the constraints cannot be bypassed by adding another view
(master specification 12.4).

The interesting part is the period control. A lawyer knows "II kvartal 2027",
not "1 April 2027", and asking them to type an anchor date would be asking them
to invent a day. So the form asks for the precision first and then only for the
parts that precision needs, and ``app.workflow.dates`` turns the answer into the
anchor and period end the database stores. The user never sees or types the
anchor (Stage-2G brief 7, 49, 51).
"""

from __future__ import annotations

from datetime import date
from typing import Any, cast

from django import forms

from app.core.errors import DomainError
from app.core.web_addresses import normalize_web_address
from app.core.widgets import EstonianDateField, EstonianDateInput
from app.intelligence.enums import EffectiveDateKind
from app.workflow.dates import (
    HALF_CHOICES,
    MAX_YEAR,
    MIN_YEAR,
    MONTH_CHOICES,
    QUARTER_CHOICES,
    InvalidPeriod,
    bounds_for,
)
from app.workflow.enums import DatePrecision

SELECT_WIDGET = forms.Select(attrs={"class": "field__input field__input--compact"})
DATE_WIDGET = EstonianDateInput()

#: The precisions a person may choose. ``INFERRED`` is deliberately absent: it
#: records that a value was derived from free text by an importer, which is not
#: something anybody types into a form (app/workflow/enums.py).
#:
#: The wording is "Kvartali täpsusega" rather than "Kvartal" on purpose. The
#: control below has a *field* labelled "Kvartal" — the one that asks which
#: quarter — and two controls sharing a label is a form where a screen reader,
#: and a browser test, cannot say which one is meant.
PRECISION_CHOICES: tuple[tuple[str, str], ...] = (
    (DatePrecision.EXACT.value, "Täpne kuupäev"),
    (DatePrecision.MONTH.value, "Kuu täpsusega"),
    (DatePrecision.QUARTER.value, "Kvartali täpsusega"),
    (DatePrecision.HALF_YEAR.value, "Poolaasta täpsusega"),
    (DatePrecision.YEAR.value, "Aasta täpsusega"),
)

#: The same list plus "no period at all", for a work victory whose timing is
#: genuinely unknown. Unknown is data; it is not a field somebody forgot
#: (Stage-2G brief 21, 69).
NO_PERIOD = ""
VICTORY_PRECISION_CHOICES: tuple[tuple[str, str], ...] = (
    *PRECISION_CHOICES,
    (NO_PERIOD, "Teadmata periood"),
)


#: The longest `Ametlik allikas` / `Viide` the two fact tables store.
SOURCE_URL_MAX_LENGTH = 1000


class WebAddressField(forms.CharField):
    """A web address, typed with or without `https://` (docs/adr/0121 §5).

    A `forms.URLField` rendered `<input type="url">`, and the **browser** then
    refused `delfi.ee` before the server — whose own `assume_scheme` would have
    accepted it — ever saw the value. A text box with the URL keyboard, checked
    by the product's one rule (`app.core.web_addresses.normalize_web_address`):
    a bare host is stored with `https://`, a scheme somebody typed is kept, and
    anything that is not an http(s) host is refused under the box.

    **Userinfo is refused** (owner decision D10, 2026-10-17), except for the
    address the record already holds: ``stored`` is set by a correction form
    (`StoredSourceUrlMixin`), so an untouched historical address saves and a
    newly typed or changed one is refused.
    """

    #: The value the record being corrected holds; empty on an add form.
    stored: str = ""

    def __init__(self, *, label: str, max_length: int = SOURCE_URL_MAX_LENGTH) -> None:
        super().__init__(
            label=label,
            required=False,
            max_length=max_length,
            widget=forms.TextInput(
                attrs={"class": "field__input", "inputmode": "url", "autocomplete": "off"}
            ),
        )
        self.web_max_length = max_length

    def clean(self, value: Any) -> str:
        text = super().clean(value)
        try:
            return normalize_web_address(
                text,
                max_length=self.web_max_length,
                reject_credentials=True,
                stored=self.stored,
            )
        except DomainError as error:
            raise forms.ValidationError(str(error)) from error


class StoredSourceUrlMixin:
    """Hands `source_url`'s stored value to its field, on a correction form.

    ``stored_source_url`` is what the record holds, passed by the edit view. The
    field is the form's own deep copy, so setting it here touches no other
    instance.
    """

    def __init__(self, *args: Any, stored_source_url: str = "", **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.stored_source_url = stored_source_url or ""
        cast(Any, self).fields["source_url"].stored = self.stored_source_url


class PeriodForm(forms.Form):
    """The shared precision control.

    Subclasses declare their own business fields and call
    :meth:`cleaned_period`. Keeping the parsing here is what stops a quarter
    entered on the Matter page and a quarter entered anywhere else from
    normalising to two different anchors.
    """

    #: Overridden by the work-victory form, which also offers "no period".
    precision_choices = PRECISION_CHOICES
    #: Whether a period must be given at all.
    period_required = True

    precision = forms.ChoiceField(
        label="Täpsus",
        choices=PRECISION_CHOICES,
        initial=DatePrecision.EXACT,
        widget=forms.RadioSelect(attrs={"class": "precision__radio"}),
    )
    #: No `initial`. `EffectiveDateForm._period_was_filled` reads this field's
    #: emptiness to enforce the rule that a kind saying the date is *not known*
    #: must not carry one — so a default would make every `Jõustub üldises
    #: korras` save refuse itself. The precision control also offers a month, a
    #: quarter, a half-year and a year, and a day pre-filled in the exact box
    #: while somebody means "III kvartal" is noise in the one control whose
    #: whole job is to say how precisely the date is known (Teema QA §5.2).
    exact_date = EstonianDateField(label="Kuupäev", required=False, widget=DATE_WIDGET)
    month = forms.ChoiceField(
        label="Kuu", choices=(("", "—"), *MONTH_CHOICES), required=False, widget=SELECT_WIDGET
    )
    quarter = forms.ChoiceField(
        label="Kvartal", choices=(("", "—"), *QUARTER_CHOICES), required=False, widget=SELECT_WIDGET
    )
    half = forms.ChoiceField(
        label="Poolaasta", choices=(("", "—"), *HALF_CHOICES), required=False, widget=SELECT_WIDGET
    )
    year = forms.IntegerField(
        label="Aasta",
        required=False,
        min_value=MIN_YEAR,
        max_value=MAX_YEAR,
        widget=forms.NumberInput(attrs={"class": "field__input field__input--compact"}),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # Per instance, so a subclass can widen the vocabulary without the
        # class-level field being shared between forms.
        precision_field = cast(forms.ChoiceField, self.fields["precision"])
        precision_field.choices = list(self.precision_choices)
        if not self.period_required:
            precision_field.required = False

    def _int(self, name: str) -> int | None:
        value = self.cleaned_data.get(name)
        return int(value) if value not in (None, "") else None

    def cleaned_period(self) -> tuple[date | None, date | None, str]:
        """The anchor, the period end and the precision, or three empties.

        Raises nothing: a bad combination is reported through ``add_error`` on
        the field that is actually missing, so the page says *which* box to
        fill rather than "invalid input" (Stage-2G brief 50).
        """
        precision = self.cleaned_data.get("precision") or NO_PERIOD
        if precision == NO_PERIOD:
            return None, None, DatePrecision.YEAR.value

        field_for_precision = {
            DatePrecision.EXACT.value: "exact_date",
            DatePrecision.MONTH.value: "month",
            DatePrecision.QUARTER.value: "quarter",
            DatePrecision.HALF_YEAR.value: "half",
            DatePrecision.YEAR.value: "year",
        }
        try:
            start, end = bounds_for(
                precision,
                exact_date=self.cleaned_data.get("exact_date"),
                year=self._int("year"),
                month=self._int("month"),
                quarter=self._int("quarter"),
                half=self._int("half"),
            )
        except InvalidPeriod as error:
            name = field_for_precision.get(precision, "precision")
            # A box that was refused already says why; it is not missing as well.
            if name not in self.errors:
                self.add_error(name, str(error))
            return None, None, precision
        return start, end, precision

    @staticmethod
    def initial_for(value: date | None, precision: str) -> dict[str, Any]:
        """Reopen a stored period in the control that produced it.

        The stored anchor is never shown as a date: a QUARTER record comes back
        as the quarter and the year, which is what somebody chose.
        """
        if value is None:
            return {"precision": NO_PERIOD}
        if precision == DatePrecision.YEAR:
            return {"precision": precision, "year": value.year}
        if precision == DatePrecision.HALF_YEAR:
            return {
                "precision": precision,
                "half": "1" if value.month <= 6 else "2",
                "year": value.year,
            }
        if precision == DatePrecision.QUARTER:
            return {
                "precision": precision,
                "quarter": str((value.month - 1) // 3 + 1),
                "year": value.year,
            }
        if precision == DatePrecision.MONTH:
            return {"precision": precision, "month": str(value.month), "year": value.year}
        return {"precision": DatePrecision.EXACT.value, "exact_date": value}


class ImportantDateForm(PeriodForm):
    """`Oluline tähtaeg` — a description and when it is expected."""

    #: The version of the record an edit form was opened against, posted back
    #: and compared under a row lock (ENG-028). Empty on an add form.
    revision = forms.CharField(required=False, widget=forms.HiddenInput)

    title = forms.CharField(
        label="Mis on oodata",
        max_length=2000,
        widget=forms.TextInput(
            attrs={
                "class": "field__input field__input--prominent",
                "placeholder": "Näiteks: eelnõu kooskõlastusring",
            }
        ),
    )
    note = forms.CharField(
        label="Märkus",
        required=False,
        widget=forms.Textarea(attrs={"class": "field__input", "rows": "2"}),
    )

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        start, end, precision = self.cleaned_period()
        cleaned["date_value"] = start
        cleaned["period_end"] = end
        cleaned["date_precision"] = precision
        return cleaned

    def as_service_kwargs(self) -> dict[str, Any]:
        return {
            "title": self.cleaned_data["title"],
            "date_value": self.cleaned_data["date_value"],
            "period_end": self.cleaned_data["period_end"],
            "date_precision": self.cleaned_data["date_precision"],
            "note": self.cleaned_data.get("note") or "",
        }

    @classmethod
    def from_record(cls, record: Any) -> ImportantDateForm:
        return cls(
            initial={
                "revision": record.updated_at.isoformat(),
                "title": record.title,
                "note": record.note,
                **cls.initial_for(record.date_value, record.date_precision),
            }
        )


class EffectiveDateForm(StoredSourceUrlMixin, PeriodForm):
    """`Jõustumine` — what comes into force, and what is known about when."""

    #: The version of the record an edit form was opened against, posted back
    #: and compared under a row lock (ENG-028). Empty on an add form.
    revision = forms.CharField(required=False, widget=forms.HiddenInput)

    period_required = False

    kind = forms.ChoiceField(
        label="Jõustumine",
        choices=EffectiveDateKind.choices,
        initial=EffectiveDateKind.KNOWN_DATE,
        widget=forms.RadioSelect(attrs={"class": "precision__radio"}),
    )
    description = forms.CharField(
        label="Mis jõustub",
        required=False,
        max_length=2000,
        widget=forms.TextInput(
            attrs={"class": "field__input", "placeholder": "Näiteks: põhiosa või osad sätted"}
        ),
    )
    source_url = WebAddressField(label="Ametlik allikas")
    note = forms.CharField(
        label="Märkus",
        required=False,
        widget=forms.Textarea(attrs={"class": "field__input", "rows": "2"}),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # The precision control is only meaningful for a known date, so it is
        # not required on its own; `clean` decides.
        self.fields["precision"].required = False

    def _period_was_filled(self) -> bool:
        return any(
            self.cleaned_data.get(name) not in (None, "")
            for name in ("exact_date", "month", "quarter", "half", "year")
        )

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        kind = cleaned.get("kind")

        if kind == EffectiveDateKind.KNOWN_DATE:
            if not cleaned.get("precision"):
                cleaned["precision"] = DatePrecision.EXACT.value
                self.cleaned_data["precision"] = DatePrecision.EXACT.value
            start, end, precision = self.cleaned_period()
            if start is None and not self.errors:
                self.add_error("exact_date", "Teadaoleva jõustumise puhul on kuupäev kohustuslik.")
            cleaned["date_value"] = start
            cleaned["period_end"] = end
            cleaned["date_precision"] = precision
            return cleaned

        # A kind that says the date is not known must not carry one. Refused
        # rather than silently dropped: quietly discarding what somebody typed
        # is how a date they believed they had recorded disappears
        # (Stage-2G brief 50).
        if self._period_was_filled():
            self.add_error("kind", "Kuupäeva saab määrata ainult teadaoleva jõustumise puhul.")
        cleaned["date_value"] = None
        cleaned["period_end"] = None
        cleaned["date_precision"] = DatePrecision.EXACT.value
        return cleaned

    def as_service_kwargs(self) -> dict[str, Any]:
        return {
            "kind": self.cleaned_data["kind"],
            "date_value": self.cleaned_data["date_value"],
            "period_end": self.cleaned_data["period_end"],
            "date_precision": self.cleaned_data["date_precision"],
            "description": self.cleaned_data.get("description") or "",
            "source_url": self.cleaned_data.get("source_url") or "",
            "note": self.cleaned_data.get("note") or "",
        }

    @classmethod
    def from_record(cls, record: Any) -> EffectiveDateForm:
        return cls(
            initial={
                "revision": record.updated_at.isoformat(),
                "kind": record.kind,
                "description": record.description,
                "source_url": record.source_url,
                "note": record.note,
                **cls.initial_for(record.date_value, record.date_precision),
            }
        )


class WorkVictoryForm(StoredSourceUrlMixin, PeriodForm):
    """A `Töövõit` as somebody describes it: the words, the period, the source.

    The form carries no status. Which state the row is created in belongs to
    the service that receives it — confirmed when a person adds one from the
    Matter page, a candidate when a machine or an import proposes one — and a
    status field here would let a request choose (app/intelligence/services.py).
    """

    #: The version of the record an edit form was opened against, posted back
    #: and compared under a row lock (ENG-028). Empty on an add form.
    revision = forms.CharField(required=False, widget=forms.HiddenInput)

    precision_choices = VICTORY_PRECISION_CHOICES
    period_required = False

    title = forms.CharField(
        label="Töövõit",
        max_length=2000,
        widget=forms.TextInput(
            attrs={
                "class": "field__input field__input--prominent",
                "placeholder": "Näiteks: Koja ettepanek võeti eelnõusse üle",
            }
        ),
    )
    detail = forms.CharField(
        label="Selgitus",
        required=False,
        widget=forms.Textarea(attrs={"class": "field__input", "rows": "3"}),
    )
    source_url = WebAddressField(label="Viide")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["precision"].initial = DatePrecision.YEAR
        self.fields["precision"].label = "Periood"

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        start, end, precision = self.cleaned_period()
        cleaned["period_date"] = start
        cleaned["period_end"] = end
        cleaned["date_precision"] = precision
        return cleaned

    def as_service_kwargs(self) -> dict[str, Any]:
        return {
            "title": self.cleaned_data["title"],
            "detail": self.cleaned_data.get("detail") or "",
            "period_date": self.cleaned_data["period_date"],
            "period_end": self.cleaned_data["period_end"],
            "date_precision": self.cleaned_data["date_precision"],
            "source_url": self.cleaned_data.get("source_url") or "",
        }

    @classmethod
    def from_record(cls, record: Any) -> WorkVictoryForm:
        return cls(
            initial={
                "revision": record.updated_at.isoformat(),
                "title": record.title,
                "detail": record.detail,
                "source_url": record.source_url,
                **cls.initial_for(record.period_date, record.date_precision),
            }
        )


class ReasonForm(forms.Form):
    """The one field a cancellation or a rejection may carry.

    Optional on purpose. Requiring an explanation is how a status that should
    have been set stays unset (master specification 3.8).
    """

    reason = forms.CharField(
        label="Selgitus",
        required=False,
        max_length=500,
        widget=forms.Textarea(attrs={"class": "field__input", "rows": "2"}),
    )
