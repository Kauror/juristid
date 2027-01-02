from __future__ import annotations

from typing import Any

from django import forms
from django.utils import timezone

from app.accounts.selectors import assignable_including
from app.core.authorization import may_assign_work
from app.core.widgets import EstonianDateField, EstonianDateInput
from app.matters.form_fields import (
    MatterTitleField,
    MultipleFileField,
    MultipleFileInput,
    UserChoiceField,
    assignable_users,
    provider_link_field,
    set_choices,
)
from app.matters.matter_create_forms import default_owner_to_creator, restrict_owner_to_self
from app.matters.models import Matter
from app.other_work.models import (
    ROW_TEXT_MAX_LENGTH,
    YEAR_LABEL_MAX_LENGTH,
    OtherWorkRow,
    OtherWorkYear,
)


class WorkForm(forms.Form):
    """«Uus töö» and «Muuda»: the name and the Vastutaja."""

    use_required_attribute = False

    title = MatterTitleField(
        label="Pealkiri", widget=forms.TextInput(attrs={"class": "field__input"})
    )
    owner = UserChoiceField(
        label="Vastutaja",
        queryset=None,
        required=False,
        empty_label="—",
        widget=forms.Select(attrs={"class": "field__input"}),
    )

    def __init__(self, *args: Any, viewer: Any, work: Matter | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if work is None:
            set_choices(self, "owner", assignable_users())
            restrict_owner_to_self(self, viewer)
            default_owner_to_creator(self, viewer)
        elif may_assign_work(viewer):
            set_choices(self, "owner", assignable_including(work.owner))
        else:
            del self.fields["owner"]


class NewWorkForm(WorkForm):
    year = forms.CharField(
        label="Aasta",
        required=False,
        max_length=YEAR_LABEL_MAX_LENGTH,
        widget=forms.TextInput(attrs={"class": "field__input otherwork__yearbox"}),
    )


class YearForm(forms.Form):
    use_required_attribute = False

    label = forms.CharField(
        label="Aasta",
        max_length=YEAR_LABEL_MAX_LENGTH,
        error_messages={"required": "Kirjuta aasta."},
        widget=forms.TextInput(
            attrs={"class": "field__input field__input--compact otherwork__yearbox"}
        ),
    )


class YearChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj: Any) -> str:
        return str(obj.label)


class RowForm(forms.Form):
    """A day, what was done, files and a link. Used for a new row and for correcting one."""

    use_required_attribute = False

    happened_on = EstonianDateField(
        label="Kuupäev", required=False, widget=EstonianDateInput(attrs={"class": "field__input"})
    )
    text = forms.CharField(
        label="Mida tehti",
        required=False,
        max_length=ROW_TEXT_MAX_LENGTH,
        widget=forms.TextInput(attrs={"class": "field__input"}),
    )
    files = MultipleFileField(  # type: ignore[assignment]  # Django moves it to `fields`
        label="Failid",
        required=False,
        widget=MultipleFileInput(attrs={"class": "visually-hidden", "id": "id_files"}),
    )
    url = provider_link_field("Link", "https://…")
    url.widget.attrs["class"] = "field__input"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not self.is_bound and "happened_on" not in self.initial:
            self.initial["happened_on"] = timezone.localdate()


class NewYearRowForm(RowForm):
    """«+ Uus aasta»: the year's name over its first row, which may be left empty."""

    new_year = forms.CharField(
        label="Aasta",
        max_length=YEAR_LABEL_MAX_LENGTH,
        error_messages={"required": "Kirjuta aasta."},
        widget=forms.TextInput(attrs={"class": "field__input otherwork__yearbox"}),
    )
    field_order = ["new_year", "happened_on", "text", "files", "url"]


class EditRowForm(RowForm):
    year = YearChoiceField(
        label="Aasta",
        queryset=OtherWorkYear.objects.none(),
        required=False,
        empty_label="Kõik aastad",
        widget=forms.Select(attrs={"class": "field__input"}),
    )

    def __init__(self, *args: Any, row: OtherWorkRow, **kwargs: Any) -> None:
        super().__init__(
            *args,
            initial={
                "year": row.year_id,
                "happened_on": row.happened_on,
                "text": row.text,
                "url": row.url,
            },
            **kwargs,
        )
        years = OtherWorkYear.objects.filter(matter=row.matter_id)
        set_choices(self, "year", years)
        if not years.exists():
            del self.fields["year"]
