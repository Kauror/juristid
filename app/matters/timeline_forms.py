"""The forms that correct one row of `Teema käik`.

Forms parse and validate input and never change state: the rule in full is in
`app/matters/form_fields.py`.
"""

from __future__ import annotations

from typing import Any

from django import forms

from app.core.errors import DomainError
from app.core.required_fields import marks_required
from app.core.widgets import EstonianDateField, EstonianDateInput
from app.matters.form_fields import provider_link_field, require_written_body


class EntryEditForm(forms.Form):
    """`Muuda` — correcting the wording of a Sissekanne that is already filed.

    **The body and nothing else.** Not the author, not `Toimus`, not the kind,
    not the files and not the visibility: a correction says what happened was
    written down wrongly, and every one of those other fields would be saying
    that something *different* happened. A form with no field for them is the
    surest way to guarantee it
    (tests/test_entry_correction.py, `test_a_correction_changes_only_the_body`).

    **The box is filled from the stored value exactly, markup and all.** A note
    typed into the composer is stored as the plain sentence it was — the
    sanitiser wraps nothing that arrived unwrapped — so the ordinary correction
    shows a lawyer their own words and no tags. An entry pasted out of Word
    carries real structure: paragraphs, lists, a table. Showing that as plain
    text would be friendlier to look at and would destroy the structure on the
    next save, which is the one thing a *correction* may not do
    (app/core/richtext.py).

    `revision` is the version the box was filled from, carried through the
    round trip so `edit_entry` can refuse a stale save rather than let it
    overwrite somebody else's. `required=False`, because an absent token must
    reach the service as an empty string and be refused there against a real
    row — a required field would answer a stale form with a field error that
    says nothing about what actually went wrong.
    """

    use_required_attribute = False

    body = marks_required(
        forms.CharField(
            label="Sissekande sisu",
            required=False,
            widget=forms.Textarea(
                attrs={
                    # The ordinary field style rather than `composer__body`. The
                    # composer's box is one line at rest and grows only inside
                    # `.composer:focus-within`, which this is not in — it would open
                    # forty pixels tall on an entry somebody wrote three paragraphs
                    # of (static/css/app.css).
                    "class": "field__input",
                    "rows": "4",
                    "data-richtext": "true",
                }
            ),
        )
    )
    revision = forms.CharField(required=False, widget=forms.HiddenInput())

    def clean_body(self) -> str:
        return require_written_body(self.cleaned_data.get("body"), "Sissekanne vajab sisu.")


class DatedEntryEditForm(EntryEditForm):
    """`Muuda` on an entry dated by the day a person stated — `Kohtumine /
    arutelu` and `Muu`: its wording **and the day it happened** (QA-04, R4-01).

    The day was not correctable, and a meeting saved on the wrong day had to be
    removed and entered again (docs/adr/0097, amendment of 2026-10-17, point 4).
    It is now a correction like a corrected word: `edit_entry` keeps the earlier
    day in the revision. The box opens on the stored day; an emptied box is
    refused rather than read as «unknown» — the entry happened on some day.
    """

    occurred_on = EstonianDateField(
        label="Toimumise kuupäev", required=False, widget=EstonianDateInput()
    )

    def clean_occurred_on(self) -> Any:
        # A post without the box at all — a form opened before this release, or
        # a client that only corrects the wording — leaves the day as it is.
        # A box that was there and emptied is refused.
        if self.prefix is None and "occurred_on" not in self.data:
            return None
        value = self.cleaned_data.get("occurred_on")
        if value is None:
            raise forms.ValidationError("Sisesta toimumise kuupäev.")
        return value


class OtherEntryEditForm(DatedEntryEditForm):
    """`Muuda` on a `+ Lisa · Muu` entry: its description **and its link**.

    The link is part of what such an entry says — it is the material the entry
    is about — so correcting a wrong address is a correction like correcting a
    typo, and `edit_entry` keeps the earlier address in `EntryRevision.url` as it
    keeps the earlier wording. Every other entry kind keeps the body-only form
    (docs/adr/0097, amendment of 2026-10-15).

    An emptied box removes the link (stored as empty); the earlier value is still
    the revision's.
    """

    url = provider_link_field("Link", "https://…")

    def clean_url(self) -> str:
        from app.matters.service_support import normalize_entry_url

        try:
            return normalize_entry_url(self.cleaned_data.get("url"))
        except DomainError as error:
            raise forms.ValidationError(str(error)) from error
