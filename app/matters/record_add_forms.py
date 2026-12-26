"""The small forms under `Lisa teemale`: a planned step, a response deadline, an
important or effective date, a meeting, a work victory, an overview or news link,
and anything else.

Forms parse and validate input and never change state: the rule in full is in
`app/matters/form_fields.py`.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from django import forms
from django.utils import timezone

from app.core.errors import DomainError
from app.core.required_fields import marks_required
from app.core.richtext import plain_text
from app.core.widgets import EstonianDateField, EstonianDateInput
from app.matters.date_order import DEADLINE_TOO_FAR, deadline_too_far
from app.matters.enums import WebsiteOverviewKind
from app.matters.form_fields import (
    DATE_WIDGET,
    StepTextField,
    provider_link_field,
    workspace_attachments,
)
from app.matters.models import WEBSITE_OVERVIEW_TITLE_MAX_LENGTH, WEBSITE_OVERVIEW_URL_MAX_LENGTH
from app.matters.period_fields import (
    _period_anchor,
    _precision_chips,
    _precision_fields,
    precision_choices,
)
from app.matters.publication_kind import classify_publication_url
from app.workflow.enums import DatePrecision

#: Which control a precision's own answer lives in, after the prefix. A refusal
#: has to land on the field the reader was asked to fill, not on the date box
#: they deliberately left alone.
_PRECISION_FIELD_SUFFIX: dict[str, str] = {
    DatePrecision.MONTH.value: "month",
    DatePrecision.QUARTER.value: "quarter",
    DatePrecision.HALF_YEAR.value: "half",
    DatePrecision.YEAR.value: "year",
}


def _precision_answer_field(prefix: str, precision: str) -> str:
    """The control whose emptiness is the reason a period could not be built."""
    suffix = _PRECISION_FIELD_SUFFIX.get(precision)
    return f"{prefix}_date" if suffix is None else f"{prefix}_{suffix}"


# ---------------------------------------------------------------------------
# The Teema workspace: one intention, one form, one save
# ---------------------------------------------------------------------------
#
# Eight small forms where there was one large one. Each asks only what its own
# operation needs, refuses on its own fields and posts to its own endpoint, so a
# save can no longer mean six things at once and there is no longer a single
# `Salvesta` whose meaning depends on which boxes happened to be filled in
# (docs/adr/0075 §2, brief §12, §28).
#
# They reuse the composer's own helpers rather than restating them: the chip
# vocabularies, `_period_anchor`, `EstonianDateField`. The composer itself is
# unchanged and still serves its endpoint (docs/adr/0075 §11).


class StartPlanStepForm(forms.Form):
    """`Alusta` — start `Soovitatud järgmisena` as the Matter's current action.

    The step's own words are the action unless the person changes them, and the
    day is optional and never filled in for them (docs/adr/0133 §4). An exact
    day only; a period is given afterwards through `Muuda`, which is where the
    precision control is. One-click from a plan row posts neither box.
    """

    use_required_attribute = False

    text = StepTextField(
        label="Mida on vaja teha?",
        required=False,
        widget=forms.TextInput(attrs={"class": "field__input"}),
    )
    target_date = EstonianDateField(label="Millal?", required=False, widget=DATE_WIDGET)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("auto_id", "id_alusta_%s")
        super().__init__(*args, **kwargs)


#: Refused when `+ Lisa → Arvamuse tähtaeg` is saved without a date.
RESPONSE_DEADLINE_NEEDS_A_DATE = "Sisesta arvamuse tähtaeg."


class CompactResponseDeadlineForm(forms.Form):
    """`+ Lisa → Arvamuse tähtaeg` — a new request for Koda's opinion.

    One date, and the deadline revision the panel was drawn with, so a tab that
    is behind a change made elsewhere is refused rather than acting on a
    deadline it never showed. The structured deadline, not a note: the save is
    `request_response_deadline`, which starts a request with its own request
    time and never overwrites a current one (app/matters/response_deadlines.py).
    """

    use_required_attribute = False

    response_deadline_date = marks_required(
        EstonianDateField(label="Arvamuse tähtaeg", required=False, widget=EstonianDateInput())
    )
    revision = forms.CharField(required=False, widget=forms.HiddenInput)

    def clean_response_deadline_date(self) -> Any:
        value = self.cleaned_data.get("response_deadline_date")
        if value is None:
            raise forms.ValidationError(RESPONSE_DEADLINE_NEEDS_A_DATE)
        if deadline_too_far(value, timezone.localdate()):
            raise forms.ValidationError(DEADLINE_TOO_FAR)
        return value


class CompactImportantDateForm(forms.Form):
    """`+ Oluline tähtaeg` — a milestone somebody announced, and its letter.

    The canonical `MatterImportantDate` semantics, unchanged: `Täpne päev` /
    `Kuu` / `Kvartal` / `Aasta`, normalised through `app.workflow.dates` so a
    quarter recorded here is the same stored anchor as a quarter recorded on
    `Olulised tähtajad`. `HALF_YEAR` remains a stored precision and still
    renders on the rows that carry it (docs/adr/0074 §11, docs/adr/0079 §1).

    **`Aasta` was the missing fourth**, and its absence was the reason the
    panel had to guess: a consultation somebody was told about *«järgmisel
    aastal»* had no chip, so the person picked a day and the form derived a
    quarter from it. The control now asks for the year outright and the
    derivation is gone (`_period_anchor`).

    Creates no `NextAction`, then or ever: a date the file has to live with is
    not an instruction to a person.
    """

    use_required_attribute = False

    deadline_title = marks_required(
        forms.CharField(
            label="Mis tähtaeg",
            required=False,
            max_length=2000,
            widget=forms.TextInput(
                attrs={
                    "class": "field__input field__input--compact",
                    "placeholder": "nt kooskõlastusringi lõpp",
                }
            ),
        )
    )
    attachments = workspace_attachments("id_tahtaeg_failid")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.precision_choices = precision_choices()
        self.fields.update(_precision_fields("deadline", date_label="Kuupäev"))

    @property
    def precision_chips(self) -> list[dict[str, Any]]:
        return _precision_chips(self, "deadline_precision")

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        title = (cleaned.get("deadline_title") or "").strip()
        if not title:
            self.add_error("deadline_title", "Kirjuta, mis tähtaeg see on.")
        anchor, end, precision = _period_anchor(self, "deadline")
        if anchor is None or end is None:
            if not self.errors:
                self.add_error(
                    _precision_answer_field("deadline", precision),
                    "Oluline tähtaeg vajab kuupäeva või perioodi.",
                )
            return cleaned
        cleaned["important_date_kwargs"] = {
            "title": title,
            "date_value": anchor,
            "period_end": end,
            "date_precision": precision,
        }
        return cleaned


class CompactEffectiveDateForm(forms.Form):
    """`+ Jõustumine` — what commences and when.

    A door onto the canonical `MatterEffectiveDate`, not a second commencement
    model and not an `Entry` pretending to be one. Both halves or neither,
    refused on whichever is missing: a commencement with no date is a sentence,
    and a date with nothing commencing on it is a number (brief §18).

    **A commencement is frequently known to a month or a year**, which is why
    the model has carried `date_precision` and `period_end` since Stage 2G and
    why `EffectiveDateKind` has a *kuupäev täpsustamisel* value beside them.
    This panel took a day and stored `EXACT`; somebody told the act commences
    *«2027»* had to either name 1 January or record nothing. It now asks with
    the same four chips as everything else (docs/adr/0079 §1).

    The period is stored in full. A `QUARTER` row whose `period_end` equalled
    its anchor would claim, to every reader of the table, that a three-month
    commencement was over on its first day.
    """

    use_required_attribute = False

    effective_title = marks_required(
        forms.CharField(
            label="Mis jõustub",
            required=False,
            max_length=2000,
            widget=forms.TextInput(
                attrs={
                    "class": "field__input field__input--compact",
                    "placeholder": "nt pakendiseaduse muudatused",
                }
            ),
        )
    )
    attachments = workspace_attachments("id_joustumine_failid")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.precision_choices = precision_choices()
        group = _precision_fields("effective", date_label="Jõustub")
        # The date box keeps the name it has had since this panel existed. A
        # tidier `effective_date` would read better and would rename a control
        # that a browser test, a process-strip test and anybody's muscle memory
        # already know, for no behaviour at all.
        group["effective_on"] = group.pop("effective_date")
        self.fields.update(group)

    @property
    def precision_chips(self) -> list[dict[str, Any]]:
        return _precision_chips(self, "effective_precision")

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        title = (cleaned.get("effective_title") or "").strip()
        if not title:
            self.add_error("effective_title", "Kirjuta, mis jõustub.")
        anchor, end, precision = _period_anchor(self, "effective", date_field="effective_on")
        if anchor is None or end is None:
            if not self.errors:
                field = _precision_answer_field("effective", precision)
                self.add_error(
                    "effective_on" if field == "effective_date" else field,
                    "Märgi, millal see jõustub.",
                )
            return cleaned
        cleaned["effective_date_kwargs"] = {
            "description": title,
            "date_value": anchor,
            "period_end": end,
            "date_precision": precision,
        }
        return cleaned


class CompactOtherForm(forms.Form):
    """`+ Lisa · Muu` — supporting material that fits no structured kind.

    Four fields and nothing else (docs/adr/0097, amendment of 2026-10-15):

    * `Kirjeldus` — **required**. What is being added, why it matters and how it
      relates to the Teema. It is the record's body: an `Entry` cannot be stored
      without one, and a link or a file with no word on why it is on the file is
      the unexplained attachment this form exists to avoid.
    * `Millal?` — **required**, one day, **today by default** (owner,
      2026-10-19). When the material or event occurred: `Entry.occurred_at`
      means when the work happened, not when it was typed, so the chronology
      places the row on this day. `Muu` almost always records something that
      happened or is happening now, so a fresh form says today's Tallinn day
      and the person changes it for an earlier one; the page renews it when
      the panel is opened on a later day than it was drawn
      (`data-today-default`, `static/js/app.js`). A redisplayed refusal keeps
      what was typed. An empty box is still refused, and so is a day after
      today — what is planned is not yet material on the file.
    * `Link` — optional, the shared web-address rule (`normalize_entry_url`).
    * `Failid` — optional, the canonical evidence pipeline.

    No title, organisation, status or follow-up.
    """

    # The server's Estonian refusals, not the browser's own bubble, as on every
    # other `LISA TEEMALE` panel; the marks still say what is required.
    use_required_attribute = False

    description = forms.CharField(
        label="Kirjeldus",
        required=True,
        widget=forms.Textarea(
            attrs={
                "class": "field__input",
                "rows": "3",
                "placeholder": "Kirjelda, mida lisad ja miks see on teema jaoks oluline.",
            }
        ),
        error_messages={"required": "Kirjelda, mida lisad."},
    )
    occurred_on = EstonianDateField(
        label="Millal?",
        required=True,
        widget=EstonianDateInput(),
        error_messages={"required": "Sisesta, millal see toimus."},
    )
    url = provider_link_field("Link", "https://…")
    attachments = workspace_attachments("id_muu_failid")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # Its own ids: `+ Ülevaade / uudis` already draws `id_url` on this page.
        kwargs.setdefault("auto_id", "id_muu_%s")
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            # A fresh form only: a bound one is a refusal redisplayed, and what
            # the person typed — an earlier day — is theirs to correct.
            self.initial.setdefault("occurred_on", timezone.localdate())
            self.fields["occurred_on"].widget.attrs["data-today-default"] = "true"

    def clean_description(self) -> str:
        from app.core.richtext import sanitize_entry_html

        description = (self.cleaned_data.get("description") or "").strip()
        # Measured after the sanitising `add_entry` applies, so markup with no
        # words is refused under this box rather than as a panel-level error.
        if not plain_text(sanitize_entry_html(description)).strip():
            raise forms.ValidationError("Kirjelda, mida lisad.")
        return description

    def clean_occurred_on(self) -> Any:
        """Material met or an event that happened: never after today (JQA-001).

        The Tallinn business day, as `clean_sent_on` reads a send's. The
        service refuses the same day in the same words for every other caller.
        """
        from app.matters.workspace import OTHER_ENTRY_DAY_AHEAD

        value = self.cleaned_data.get("occurred_on")
        if value is not None and value > timezone.localdate():
            raise forms.ValidationError(OTHER_ENTRY_DAY_AHEAD)
        return value

    def clean_url(self) -> str:
        from app.matters.service_support import normalize_entry_url

        try:
            return normalize_entry_url(self.cleaned_data.get("url"))
        except DomainError as error:
            raise forms.ValidationError(str(error)) from error


#: What `Kohtumine / arutelu` says under an empty (or empty-after-sanitising)
#: `Lühikokkuvõte`.
MEETING_SUMMARY_REQUIRED = "Kirjuta kohtumise lühikokkuvõte."


class CompactMeetingForm(forms.Form):
    """`+ Koja arvamus / kohtumine · Kohtumine / arutelu` — a meeting held.

    Three fields and nothing else (docs/adr/0097, amendment of 2026-10-17):

    * `Kuupäev` — **required**, one day, **no default**: the day the meeting
      took place, stored as the start of that local day in `Entry.occurred_at`
      exactly as `+ Lisa · Muu` does. Nothing is pre-filled or inferred, and a
      day after today is refused: a meeting not yet held is a plan.
    * `Lühikokkuvõte` — **required**: what was discussed and agreed, and who
      took part. It is the entry's body and goes through the same sanitising
      every entry body does; a summary that is empty once sanitised (markup
      only, a `<script>`) is refused here, under the field, rather than by
      `add_entry` with a sentence pinned to nothing.
    * `Failid` — optional, the canonical evidence pipeline.

    No organisation and no participants field: `Entry.organisation` is shown
    and searched but cannot be corrected through `Muuda`, so a wrong one could
    not be fixed — participants are named in the summary instead.
    """

    # The server's Estonian refusals, not the browser's own bubble, as on every
    # other `LISA TEEMALE` panel; the marks still say what is required.
    use_required_attribute = False

    occurred_on = EstonianDateField(
        label="Kuupäev",
        required=True,
        widget=EstonianDateInput(),
        error_messages={"required": "Sisesta kohtumise kuupäev."},
    )
    summary = forms.CharField(
        label="Lühikokkuvõte",
        required=True,
        widget=forms.Textarea(
            attrs={
                "class": "field__input",
                "rows": "3",
                "placeholder": "Kellega kohtusite, mida arutasite ja milles leppisite kokku.",
            }
        ),
        error_messages={"required": MEETING_SUMMARY_REQUIRED},
    )
    attachments = workspace_attachments("id_kohtumine_failid")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # Its own ids: `Muu` and `Koja arvamus` draw theirs on the same page.
        kwargs.setdefault("auto_id", "id_kohtumine_%s")
        super().__init__(*args, **kwargs)

    def clean_occurred_on(self) -> Any:
        """A meeting held: never after today (JQA-001), as `CompactOtherForm`."""
        from app.matters.workspace import MEETING_ENTRY_DAY_AHEAD

        value = self.cleaned_data.get("occurred_on")
        if value is not None and value > timezone.localdate():
            raise forms.ValidationError(MEETING_ENTRY_DAY_AHEAD)
        return value

    def clean_summary(self) -> str:
        from app.core.richtext import sanitize_entry_html

        summary = (self.cleaned_data.get("summary") or "").strip()
        # Measured after the same sanitising `add_entry` applies, so what is
        # refused here is exactly what the service would have refused.
        if not plain_text(sanitize_entry_html(summary)).strip():
            raise forms.ValidationError(MEETING_SUMMARY_REQUIRED)
        return summary


class CompactWorkVictoryForm(forms.Form):
    """`+ Töövõit` — what changed, and the evidence that it did.

    One sentence, its period and its files. A win closes nothing, completes
    nothing and is recorded against the period it belongs to rather than the day
    the file finishes (brief §19).

    **The period is asked for, and nothing is invented when it is missing.**
    This panel used to send none at all, so every win recorded through it
    reached the database as `period_date = NULL` — invisible to
    `?toovoit=<aasta>`, absent from the reporting rail, and indistinguishable
    from an imported row whose period genuinely is unknown. The obvious repairs
    are both worse than the gap: today's date files a 2019 win in the year
    somebody typed it up, and the current year does the same thing less
    visibly. So the person says when (docs/adr/0079 §10, Stage-2G brief 22).

    **One day, and no `Täpsus` control — this panel only.**

    The four-way precision group was here on the reading that a win might be
    remembered as «kevad 2024». The owner decided otherwise, and gave the
    reason: a töövõit is something Koda *achieved*, and the organisation should
    be able to say when it happened. A win somebody cannot date to a day is a
    win somebody has not finished establishing (docs/adr/0097 §7).

    So `Millal` is one clearable box holding today, which is the ordinary
    answer — a win is written up when it lands — and which reads, changes and
    empties in place (docs/adr/0078 §2). It is still **required**: an empty box
    is refused rather than stored as `NULL`, which is the gap this panel was
    fixed to close.

    **Historical rows are untouched.** `MONTH`, `QUARTER` and `YEAR` work
    victories keep the precision they were filed under, the column still stores
    all four values, `?toovoit=<aasta>` still reads periods rather than days,
    and `DatePrecision` loses nothing — the Kaasamine, Jõustumine and
    Oluline-tähtaeg panels beside this one are unchanged. What went is this one
    form's question, not the domain's ability to answer it.
    """

    use_required_attribute = False

    victory_change = marks_required(
        forms.CharField(
            label="Mis muutus",
            required=False,
            max_length=2000,
            widget=forms.TextInput(
                attrs={
                    "class": "field__input field__input--compact",
                    "placeholder": "nt üleminekuaeg väiketootjatele pikendati 2028. aastani",
                }
            ),
        )
    )
    #: The day it was won. Filled with today, clearable, and the only date
    #: question this panel asks — see the class docstring for why the precision
    #: group went.
    victory_date = EstonianDateField(
        label="Millal",
        required=False,
        widget=EstonianDateInput(),
        initial=timezone.localdate,
    )
    attachments = workspace_attachments("id_toovoit_failid")

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        change = (cleaned.get("victory_change") or "").strip()
        if not change:
            self.add_error("victory_change", WORK_VICTORY_NEEDS_TEXT)
        won_on = cleaned.get("victory_date")
        if won_on is None:
            # `required=False` on the field and refused here, so an emptied box
            # is answered in this panel's own words rather than by Django's
            # generic «This field is required.» — and so a badly formatted date
            # keeps its own more useful message instead of this one.
            if not self.has_error("victory_date"):
                self.add_error("victory_date", "Märgi, millal see töövõit saavutati.")
            return cleaned
        if change:
            cleaned["work_victory_kwargs"] = work_victory_kwargs(change, won_on)
        return cleaned


#: What a `Töövõit` with no description is told — by `+ Märge → Töövõit` and by
#: `Lõpeta teema → Märgi töövõiduks`, which record the same fact through the same
#: service and so refuse it with the same sentence (docs/adr/0121 §9).
WORK_VICTORY_NEEDS_TEXT = "Kirjuta, mis muutus."

#: The longest description either form takes, the column's own bound.
WORK_VICTORY_TEXT_MAX_LENGTH = 2000


def work_victory_kwargs(change: str, won_on: date) -> dict[str, Any]:
    """What a person's `Töövõit` becomes, for `add_matter_work_victory`.

    A single day, stated as the period it is: `period_date` and `period_end`
    are the same date and the precision is `EXACT`. The reporting reads periods
    and goes on reading periods; what narrowed is what the forms can produce,
    not what the column can hold. One function, so the win recorded from
    `+ Märge` and the one recorded while closing a file cannot be stored two
    different ways (docs/adr/0121 §9).
    """
    return {
        "title": change[:WORK_VICTORY_TEXT_MAX_LENGTH],
        "period_date": won_on,
        "period_end": won_on,
        "date_precision": DatePrecision.EXACT.value,
    }


def overview_title_field() -> forms.CharField:
    """`Pealkiri` on an `Ülevaade / uudis`, the same box on every form that asks it."""
    return forms.CharField(
        label="Pealkiri",
        required=False,
        max_length=WEBSITE_OVERVIEW_TITLE_MAX_LENGTH,
        widget=forms.TextInput(
            attrs={
                "class": "field__input field__input--compact",
                "autocomplete": "off",
                "placeholder": "nt Koja seisukoht eelnõu kohta",
            }
        ),
    )


def _clean_overview_title(value: Any) -> str:
    """The service's own rule, reported under the box it was typed into."""
    from app.matters.website_overview_services import normalize_overview_title

    try:
        return normalize_overview_title(value)
    except DomainError as error:
        raise forms.ValidationError(str(error)) from error


#: Refused when an address does not say whether it is an overview or news.
WEBSITE_OVERVIEW_KIND_REQUIRED = "Vali, kas see on ülevaade või uudis."


class CompactWebsiteOverviewForm(forms.Form):
    """`+ Ülevaade / uudis` — the day, the address, and a published page.

    Two boxes, both answered, and one meaning. This panel records an overview or
    a news item that exists.

    **What it stopped being, and why.** docs/adr/0081 §1 shaped it as one button
    and no fields, on the reasoning that at the moment somebody decides a Matter
    should be written up there is no address and no date. docs/adr/0083 added the
    two boxes as optional, so that a lawyer recording a page already published
    did not have to file a plan and then publish it from a second control. What
    that left was a panel with three answers, one of which — *neither box* — was
    reached by pressing `Salvesta` on a form that looked untouched.

    A save whose meaning depends on what somebody did *not* type is the one shape
    a composer may not have. So the address is required, the day opens on today,
    and a valid save is a publication (docs/adr/0095 §5).

    **`PLANNED` and `CANCELLED` are untouched.** Every stored plan still reads on
    the file, still carries `Avalda` and `Tühista`, and `plan_website_overview` is
    still the service that writes one. What is gone is a *silent* way to create
    one from this panel.

    **The date opens on today, and clearing it is a real answer.** That narrows
    docs/adr/0089 §8, which refused a default here — but what it refused
    specifically was the withdrawn `data-publication-default` island: a date
    appearing in the box the instant somebody pasted a link, which is a date they
    accept without reading. This one is in the box before anything is typed, is
    readable and changeable, and an emptied box still stores `NULL` and still
    reads «kuupäev teadmata», because a page whose publication day nobody knows
    is a record this column has been able to hold since that decision and still
    can (docs/adr/0078 §2).

    **And an optional `Pealkiri`** since docs/adr/0127 §1, which narrows the
    «no title» of docs/adr/0081 §2 and docs/adr/0085 §1: a file written up twice
    read as two identical lines in `Teema käik`. Still no description and no
    attachment. `Liik` (docs/adr/0142 §C) is read from a koda.ee address and
    asked only otherwise; since 2026-10-07 the page also previews it, with the
    koda.ee title, before the save — and this form decides again on its own.
    """

    use_required_attribute = False

    #: The same `CharField`-not-`URLField` shape as `WebsiteOverviewLinkForm`,
    #: and for the same reason: the rule is `normalize_overview_news_url`'s, and
    #: letting Django's validator answer first would give a refused address a
    #: different sentence depending on which layer caught it.
    #: `Link`, and required.
    #:
    #: The label is the whole question now. «Avaldatud ülevaate või uudise link»
    #: was a heading explaining a conditional the panel no longer has
    #: (docs/adr/0095 §5).
    url = marks_required(
        forms.CharField(
            label="Link",
            required=False,
            max_length=WEBSITE_OVERVIEW_URL_MAX_LENGTH,
            widget=forms.TextInput(
                attrs={
                    "class": "field__input field__input--compact",
                    "inputmode": "url",
                    "autocomplete": "off",
                    "placeholder": "https://…",
                }
            ),
        )
    )
    #: `Kuupäev`, opening on today.
    #:
    #: **A reversal of docs/adr/0089 §8 for this box, and for nothing else.**
    #: That decision refused a default because the commonest save was an address
    #: pasted with no known publication date, and a date appearing the instant
    #: somebody pasted a link was one they accepted without reading. What this
    #: panel now records is an overview or a news item that exists, which a lawyer
    #: writes up on or near the day it goes up — so the day is usually today and
    #: is usually known.
    #:
    #: The default is **visible in the box** before anything is saved, readable
    #: and changeable, which is what separates it from the withdrawn
    #: `data-publication-default` island: that one wrote a date in response to a
    #: paste, and this one is a suggestion in a form somebody is already reading
    #: (docs/adr/0078 §2, docs/adr/0095 §5).
    #:
    #: **It applies to this box and to no stored row.** Nothing stamps today on a
    #: record whose date is unknown, no import gains one, and `NULL` remains what
    #: an unknown publication day is stored as.
    published_on = EstonianDateField(
        label="Kuupäev",
        required=False,
        widget=EstonianDateInput(),
        initial=timezone.localdate,
    )
    #: `Pealkiri`, optional (docs/adr/0127 §1). The page's own name, so the
    #: `Teema käik` line can tell two write-ups of one file apart. Named
    #: `overview_title` rather than `title` for `deadline_title`'s reason: this
    #: panel keeps Django's default ids on a page holding several forms.
    overview_title = overview_title_field()
    #: `Ülevaade` or `Uudis` (docs/adr/0142 §C). Read from a koda.ee address
    #: whose path says which; asked — and required — only when it does not.
    kind = forms.ChoiceField(
        label="Liik",
        required=False,
        choices=WebsiteOverviewKind.choices,
        widget=forms.RadioSelect(attrs={"class": "chip__input"}),
    )

    def clean_overview_title(self) -> str:
        return _clean_overview_title(self.cleaned_data.get("overview_title"))

    def clean(self) -> dict[str, Any]:
        """Nothing, an address, or a refusal naming the address that is missing.

        The address is validated through the service's own door so that a
        refused address is refused here in the words it is refused in
        everywhere, and under the box it was typed into.

        A date without an address is still refused, and that half has not
        changed: a publication date is a fact *about a page*, so one filed with
        nothing to open is a claim about nothing. The other half — an address
        without a date — is now an ordinary publication (docs/adr/0089 §8).
        """
        from app.matters.website_overview_services import (
            WEBSITE_OVERVIEW_NEEDS_LINK,
            normalize_overview_news_url,
        )

        cleaned = super().clean() or {}
        raw_url = (cleaned.get("url") or "").strip()
        published_on = cleaned.get("published_on")

        url = ""
        if raw_url:
            try:
                url = normalize_overview_news_url(raw_url)
            except DomainError as error:
                self.add_error("url", str(error))
                return cleaned

        # **An address, always.** An empty box used to be a third answer — the
        # plan — reached by pressing `Salvesta` on a panel that looked like it
        # had not been filled in. A save with a silent meaning is the one shape a
        # composer may not have, so the refusal now names the missing address
        # whether or not a date was given, and `WEBSITE_OVERVIEW_NEEDS_LINK` is
        # the sentence it has always been (docs/adr/0095 §5).
        if not url:
            self.add_error("url", WEBSITE_OVERVIEW_NEEDS_LINK)

        # Any day is a publication day — past, today or one it is scheduled
        # for (docs/adr/0121 §3). ENG-004's «ei saa olla tulevikus» is gone.

        # What the view acts on: an address and the day, which is a publication.
        # The second member may still be `None` — somebody who clears the box is
        # recording a page whose publication day they do not know, which is a
        # fact this record has been able to hold since docs/adr/0089 §8 and still
        # can.
        cleaned["publication"] = (url, published_on) if url else None
        # The address says which, where it is a koda.ee page in a section the
        # site itself names; otherwise the person says, and nothing is guessed.
        known = classify_publication_url(url)
        if known:
            cleaned["kind"] = known
        elif url and not cleaned.get("kind"):
            self.add_error("kind", WEBSITE_OVERVIEW_KIND_REQUIRED)
        return cleaned


class WebsiteOverviewLinkForm(forms.Form):
    """The address and the day, for a publication or for a correction to one.

    One form for both because they ask exactly the same two questions and must
    enforce exactly the same two rules — a second class would be a second place
    for the address rule to be written out, and the day it disagreed with the
    first would be the day a correction accepted an address a publication would
    have refused. *Which* of the two operations a POST is answering is decided
    by the route it arrived on and by the record's own state under a lock, never
    by the form (docs/adr/0081 §3).

    ``revision`` is the version the form was filled from, carried through the
    round trip so the service can refuse a save whose record has moved on. The
    same hidden field `EntryEditForm` carries, for the same reason.
    """

    use_required_attribute = False

    #: A `CharField` rather than a `URLField`, exactly as `provider_link_field`
    #: is one: the rule belongs to `normalize_overview_news_url`, which is what
    #: the service enforces, and running Django's own validator first would
    #: answer a refused address with a different sentence depending on which
    #: layer happened to catch it.
    url = marks_required(
        forms.CharField(
            label="Avaldatud ülevaate või uudise link",
            required=False,
            max_length=WEBSITE_OVERVIEW_URL_MAX_LENGTH,
            widget=forms.TextInput(
                attrs={
                    "class": "field__input field__input--compact",
                    "inputmode": "url",
                    "autocomplete": "off",
                    "placeholder": "https://…",
                }
            ),
        )
    )
    #: Optional, empty, and **no longer pre-filled with today**.
    #:
    #: docs/adr/0083 §2 gave this box `initial=timezone.localdate` on the
    #: reasoning that somebody who opens a publish form has chosen the published
    #: path, so today is a helpful suggestion they can change. Lawyer testing in
    #: September 2026 measured what that actually produces: a date is in the box
    #: before anybody has thought about it, it is already correct-looking, and
    #: it is accepted. The file then holds a publication date the application
    #: proposed and nobody verified — which is indistinguishable, afterwards,
    #: from one somebody knew (docs/adr/0089 §8).
    #:
    #: So the box opens empty, and empty means *unknown*. It is also the box a
    #: correction uses to **clear** a date that turned out to be a guess, which
    #: is the gesture the lawyer feedback asked for by name: the value goes to
    #: the service as `None`, is stored as `NULL`, and nothing puts today back.
    published_on = EstonianDateField(
        label="Avaldamise kuupäev",
        required=False,
        widget=EstonianDateInput(),
        help_text="Kui kuupäev ei ole teada, jäta tühjaks.",
    )
    #: `Pealkiri`, optional, on publication and on correction alike — the
    #: `Muuda` that opens on a published row offers what `+ Ülevaade / uudis`
    #: asked (docs/adr/0127 §1). An emptied box clears the name.
    title = overview_title_field()
    revision = forms.CharField(required=False, widget=forms.HiddenInput())

    def clean_title(self) -> str:
        return _clean_overview_title(self.cleaned_data.get("title"))

    def clean_url(self) -> str:
        """The service's own rule, reported under the box somebody typed it in.

        Empty is refused *here* rather than left to the service, because this
        form is only ever used for an operation that requires an address — and a
        refusal that lands on the field is a refusal the person can see beside
        what they typed.
        """
        from app.matters.website_overview_services import (
            WEBSITE_OVERVIEW_NEEDS_LINK,
            normalize_overview_news_url,
        )

        try:
            url = normalize_overview_news_url(self.cleaned_data.get("url"))
        except DomainError as error:
            raise forms.ValidationError(str(error)) from error
        if not url:
            raise forms.ValidationError(WEBSITE_OVERVIEW_NEEDS_LINK)
        return url

    # No future-date rule on `Avaldamise kuupäev` (docs/adr/0121 §3): any day is
    # accepted, and an empty box is still *unknown* (docs/adr/0089 §8).
