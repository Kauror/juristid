"""Forms parse and validate input. They never change state.

Every form here hands its cleaned values to a service function in
``app.matters.services`` or ``app.workflow.services``. Nothing in this module
writes a model field, so the audit trail and the invariants cannot be bypassed
by adding another view (master specification 12.4, 23.4).
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, cast

from django import forms
from django.db.models import QuerySet
from django.forms.models import ModelChoiceIterator
from django.utils import timezone

from app.accounts.models import User
from app.accounts.naming import disambiguated_names
from app.accounts.selectors import assignable_business_users, assignable_including
from app.core.authorization import scoped_count
from app.core.dates import format_estonian_date
from app.core.errors import DomainError
from app.core.required_fields import marks_required
from app.core.richtext import plain_text
from app.core.widgets import DescribedRadioSelect, EstonianDateField, EstonianDateInput
from app.documents.limits import WORKING_DOCUMENT_URL_MAX_LENGTH
from app.documents.uploads import UPLOAD_ACCEPT
from app.matters.date_order import (
    CONFIRM_LABEL,
    DEADLINE_BEFORE_RECEIVED,
    DEADLINE_TOO_FAR,
    RECEIVED_IN_FUTURE,
    deadline_precedes_received,
    deadline_too_far,
    received_in_future,
)
from app.matters.enums import (
    ExternalPositionProvenance,
    MatterDataClass,
    ProceduralLinkKind,
    ResponseAnswerKind,
    ResponseDeadlineChange,
    ResponseDeadlineOutcome,
    WebsiteOverviewKind,
)
from app.matters.initiative import (
    initiative_after_edit,
    initiative_on_create,
    names_koda_proposal,
)
from app.matters.models import (
    DEVELOPMENT_TITLE_MAX_LENGTH,
    EXTERNAL_POSITION_LAWYER_NOTE_MAX_LENGTH,
    EXTERNAL_POSITION_SOURCE_LABEL_MAX_LENGTH,
    EXTERNAL_POSITION_SUMMARY_MAX_LENGTH,
    EXTERNAL_POSITION_URL_MAX_LENGTH,
    PROCEDURAL_LINK_LABEL_MAX_LENGTH,
    PROCEDURAL_LINK_URL_MAX_LENGTH,
    WEBSITE_OVERVIEW_TITLE_MAX_LENGTH,
    WEBSITE_OVERVIEW_URL_MAX_LENGTH,
    Matter,
    MatterEngagement,
)
from app.matters.publication_kind import (
    ENGAGEMENT_OVERVIEW_LINK_IS_NEWS,
    classify_publication_url,
)
from app.matters.stage_episodes import stage_choice_label
from app.organisations.models import Organisation, OrganisationAlias
from app.taxonomy.legal_instruments import OTHER_LEGAL_INSTRUMENT_KEYS
from app.taxonomy.models import LegalInstrumentType, PolicyArea
from app.taxonomy.vocabulary import (
    selectable_legal_instrument_types,
    selectable_policy_areas,
)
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
from app.workflow.enums import (
    CLOSURE_REASON_LABELS,
    DIRECT_CLOSURE_DISPOSITIONS,
    ActionKind,
    DatePrecision,
    DateSemantics,
    Disposition,
    FollowUpOutcome,
    Track,
)
from app.workflow.models import StageVocabulary
from app.workflow.selectors import selectable_stages, stage_help_texts, stages_including
from app.workflow.services import NEXT_STEP_NEEDS_SENTENCE
from app.workflow.stage_flow import TERMINAL_STAGE_KEYS


class _WholeTextField(forms.CharField):
    """A bounded text whose box never cuts what is pasted into it.

    Django writes ``max_length`` into the box as ``maxlength``, and a browser
    then drops the rest without a word: a pasted 5,000-character title was saved
    as its first 1,000 (UI test 22.12.2026, P6-016, P6-024). The bound stays;
    going over it is refused in words, with the text still in the box.
    """

    def widget_attrs(self, widget: forms.Widget) -> dict[str, Any]:
        attrs: dict[str, Any] = super().widget_attrs(widget)
        attrs.pop("maxlength", None)
        return attrs


class MatterTitleField(_WholeTextField):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            max_length=1000,
            error_messages={
                "required": "Kirjuta pealkiri.",
                "max_length": "Pealkiri võib olla kuni 1000 tähemärki.",
            },
            **kwargs,
        )


class StepTextField(_WholeTextField):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            max_length=2000,
            error_messages={"max_length": "Tegevuse tekst võib olla kuni 2000 tähemärki."},
            **kwargs,
        )


class UserChoiceField(forms.ModelChoiceField):
    """Show what a colleague is called, not "Name (upn@example)".

    ``User.__str__`` includes the UPN because that is what makes a user
    unambiguous in the admin and in logs. In a list of half a dozen colleagues
    it is noise, and so is the surname: this department addresses each other by
    first name, and a row of chips reading *Ireen · Ann · Marko · Sandra* is
    read at a glance where full names are read one at a time.

    **Unless two of them are called the same thing.** Two `Sandra` rows in a
    Vastutaja picker are two identical answers to a question with one right
    answer, and picking the wrong one moves a file onto the wrong desk and sends
    the notice there too. So the label is computed over *this field's own
    queryset* — the people actually being offered — and only the names that
    genuinely collide grow (``app.accounts.naming``, pilot QA F-03).

    The value is the user's id throughout. Nothing here changes what is
    submitted, validated or stored; a label is a label.
    """

    #: The population the cached labels were computed from, held by identity.
    #:
    #: `ModelChoiceField.queryset` is a property whose setter stores
    #: `queryset.all()` — a *new* object each time it is assigned. So comparing
    #: identity invalidates the cache exactly when the field is pointed at a
    #: different population, and never otherwise. Overriding the setter itself
    #: would not work: Django binds the property to its own functions at class
    #: definition, so a subclass's `_set_queryset` is simply not called.
    _labels_for: Any = None
    _labels: dict[Any, str] | None = None

    def label_from_instance(self, obj: Any) -> str:
        queryset = self.queryset
        if self._labels is None or self._labels_for is not queryset:
            self._labels = disambiguated_names(list(queryset) if queryset is not None else [])
            self._labels_for = queryset
        return self._labels.get(obj.pk) or obj.get_short_name() or obj.upn


def default_owner_to_creator(form: Any, viewer: Any) -> None:
    """`Uus teema` opens with the person filing it as Vastutaja (owner's R1, 2026-10-09).

    **Server-side, on the unbound form only.** The page is rendered with the
    chip already chosen, so it is visible the moment the form opens and works
    without scripting. A bound form — a refused save, a re-render — shows what
    was posted and nothing else, so a colleague chosen before a refusal is
    still chosen after it, and nothing here ever overrides a choice.

    Only when the creator is someone this form may name: a department worker
    (`assignable_users`), narrowed to oneself without `work.assign`
    (`restrict_owner_to_self`). An administrator who files a Teema without
    doing the department's work is not made its owner; the field stays empty,
    as it was for everybody before.
    """
    if form.is_bound or viewer is None or getattr(viewer, "pk", None) is None:
        return
    if "owner" in form.initial:
        return
    if form.fields["owner"].queryset.filter(pk=viewer.pk).exists():
        form.initial["owner"] = viewer.pk


def creator_if_nameable(form: Any, viewer: Any) -> Any:
    """The person filing, when this form may name them as Vastutaja; else None.

    The bound form's half of `default_owner_to_creator` (docs/adr/0166 §3): the
    same population decides, so an administrator outside the department's work
    is still not made an owner by a save that named nobody.
    """
    if viewer is None or getattr(viewer, "pk", None) is None:
        return None
    return form.fields["owner"].queryset.filter(pk=viewer.pk).first()


def restrict_owner_to_self(form: Any, viewer: Any) -> None:
    """Without `work.assign`, the only Vastutaja new work may name is oneself.

    Naming a colleague as the owner of a Teema one is creating is assigning
    them work, and the capability for that can be withdrawn per person
    (docs/adr/0145 §3). The choices themselves narrow, so the GET offers only
    what the POST accepts and a crafted identifier is refused as an invalid
    choice — the same shape as every other population in this module.
    """
    from app.core.authorization import may_assign_work

    if viewer is None or getattr(viewer, "pk", None) is None or may_assign_work(viewer):
        return
    set_choices(form, "owner", assignable_users().filter(pk=viewer.pk))


def set_choices(form: forms.Form, name: str, queryset: QuerySet) -> None:
    """Point a choice field at its queryset.

    Deferred to __init__ rather than declared on the class so the query runs per
    request instead of at import time, which is what keeps reference data fresh
    and migrations importable.
    """
    field = cast(forms.ModelChoiceField, form.fields[name])
    field.queryset = queryset


#: One date control for the whole application. `type="text"`, because a native
#: date input renders in the *browser's* locale and showed `mm/dd/yyyy` on an
#: otherwise Estonian form (app/core/widgets.py).
DATE_WIDGET = EstonianDateInput()


#: The confirmation a closure asks for when the Matter still has a planned or
#: current `Arvamuse järelkontroll` (docs/adr/0146 §8). The field name every
#: stage-moving form posts it under.
FOLLOW_UP_CLOSURE_FIELD = "confirm_follow_up_closure"
FOLLOW_UP_CLOSURE_LABEL = "Sulge teema ja lõpeta ka järelkontroll"


def follow_up_closure_field() -> forms.CharField:
    """`Sulge teema ja lõpeta ka järelkontroll` — never ticked for the person.

    Drawn only after a save was refused for it (`form.follow_up_closure_refused`)
    — beside the owner's warning, «Sellel teemal on pooleli Koja arvamuse
    järelkontroll …» — so the ordinary save of a stage that closes nothing never
    shows it. The service asks again under the Matter's lock; this box is the
    person's answer and decides nothing on its own.

    **A checkbox whose value is the digest of the work the warning counted**
    (docs/adr/0152 §7), not ``on``: ticked, it posts exactly what it confirms,
    and the service refuses it again if the live work has changed since. Hence a
    `CharField` — the empty string is «not ticked».
    """
    return forms.CharField(label=FOLLOW_UP_CLOSURE_LABEL, required=False, max_length=64)


SELECT_WIDGET = forms.Select(attrs={"class": "field__input"})


def provider_link_field(label: str, placeholder: str) -> forms.CharField:
    """One optional external pointer, validated exactly like `Kaasamine.url`.

    A `CharField` rather than a `URLField`: the scheme allow-list belongs to
    `normalize_engagement_url`, which is what the service enforces, and running
    Django's own validator first would answer a refused `javascript:` link with
    a different sentence depending on which layer caught it.
    """
    return forms.CharField(
        label=label,
        required=False,
        max_length=1000,
        widget=forms.TextInput(
            attrs={
                "class": "field__input field__input--compact",
                "inputmode": "url",
                "autocomplete": "off",
                "placeholder": placeholder,
            }
        ),
    )


def engagement_response_count_field() -> forms.IntegerField:
    """`Vastuseid` — one optional count, asked in the same words on both surfaces.

    `+ Kaasamine` writes it and `Muuda` corrects it, and the two must not be
    allowed to drift: a maximum enforced on one surface and not the other is a
    record creatable in a shape it cannot be corrected into, which is the rule
    docs/adr/0086 §1 states in both directions. One definition, so there is
    nothing to keep in step.

    `required=False` and `min_value=0`, because the column holds three facts and
    all three have to be enterable: a number, an explicit zero, and nothing at
    all. `None` is «keegi ei lugenud» and `0` is «keegi ei vastanud», and no
    surface collapses them — the chronology prints a count only for a row that
    carries one (`app/matters/timeline.py`).
    """
    return forms.IntegerField(
        label="Vastuseid",
        required=False,
        min_value=0,
        max_value=1_000_000,
        widget=forms.TextInput(
            attrs={
                "class": "field__input field__input--compact",
                "inputmode": "numeric",
                "autocomplete": "off",
                "placeholder": "14",
            }
        ),
    )


def engagement_feedback_deadline_field() -> EstonianDateField:
    """`Tagasisidet ootame kuni` — one optional day, the same on both surfaces.

    `+ Kaasamine` writes it and `Muuda` corrects it (docs/adr/0120), so like
    `Vastuseid` above it has one definition and nothing to keep in step. No
    `initial`, on either: a default is a date nobody chose sitting one `Salvesta`
    away from opening a wait. Any day is valid input — the only rule about it is
    the date order `refuse_deadline_before_engagement` states.
    """
    return EstonianDateField(label="Tagasisidet ootame kuni", required=False, widget=DATE_WIDGET)


def clean_provider_link(form: forms.Form, field: str) -> str:
    """The service's own rule, reported under the box somebody typed it in.

    A correction form carries the engagement it opened on as ``record``, and the
    column's stored value is handed on as ``stored``: an address with a user
    name or a password that the row already holds — a historical one, written
    before owner decision D10 — comes back unchanged and is not refused, while
    the same shape newly typed is. A creating form has no record and so no
    exemption. The box is named after its column on both correction forms.
    """
    from app.matters.services import normalize_engagement_url

    record = getattr(form, "record", None)
    stored = getattr(record, field, None) if record is not None else None
    try:
        return normalize_engagement_url(form.cleaned_data.get(field), stored=stored)
    except DomainError as error:
        raise forms.ValidationError(str(error)) from error


def engagement_website_field() -> forms.CharField:
    """`Veebileht` — the public page of the round, stored in `MatterEngagement.url`.

    The Chamber's own «Hetkel käsil» page on koda.ee, or wherever else the
    consultation is published. **A third pointer, not a reuse of the two
    provider ones**: a Smaily link says a newsletter went out and an Alchemer
    link says there is a survey, so a koda.ee page in either box would claim a
    channel the round did not use (JUR-CASE-08, docs/adr/0127 §2).

    The column is the one docs/adr/0027 always had and docs/adr/0121 §4 took off
    the editor; this puts it back on both surfaces under its real name, through
    the same `normalize_engagement_url` the provider links use — so
    `www.koda.ee/...` gains its `https://` the same way.
    """
    # `Ülevaate link` since the owner's round of 2026-10-07: the page is the
    # round's `Hetkel käsil` overview (docs/adr/0142 §C), on both surfaces.
    return provider_link_field(
        "Ülevaate link", "nt https://www.koda.ee/et/meie-moju/hetkel-kasil/…"
    )


def engagement_note_field() -> forms.CharField:
    """`Märkus` — what the person recording the round wants said *about* it.

    `MatterEngagement.note`, whose purpose has always been this: where the list
    came from, why it was sent late, what an attached file does and does not
    prove. **Not** `Saadud tagasiside`, which is what the people asked said
    back, and not `Keda kaasati`, which names the audience and is what every
    work list reads (JUR-CASE-09, docs/adr/0127 §2).
    """
    return forms.CharField(
        label="Märkus",
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "field__input field__input--compact",
                "rows": "2",
                "placeholder": "nt Fail on sihtrühma tööloend, mitte saajate nimekiri.",
            }
        ),
    )


def refuse_deadline_before_engagement(form: forms.Form, cleaned: dict[str, Any]) -> None:
    """The service's date-order rule, reported under the box it is about.

    **The rule is not this form's.** `add_engagement`, `update_engagement` (and
    so `correct_engagement`) and `open_engagement_feedback_wait` refuse a reply-by
    date before the round's whole period began, with the same sentence
    (`app.matters.services.feedback_deadline_precedes_engagement`, ENG-043). This
    asks the same function earlier, so a person reads the refusal beside
    `Tagasisidet ootame kuni` — the box they would correct — rather than above
    the form, and so the form can never be stricter or laxer than the service.

    **Read from `occurred_on_value` and `occurred_on_precision`, the resolved
    period rather than the day box.** Since docs/adr/0082 the engagement date
    may be a month, a quarter or a year, and those leave the day box empty — a
    rule reading it directly would simply stop firing for three of the four
    precisions.
    """
    from app.matters.services import (
        DEADLINE_BEFORE_ENGAGEMENT,
        feedback_deadline_precedes_engagement,
    )

    if feedback_deadline_precedes_engagement(
        cleaned.get("occurred_on_value"),
        cleaned.get("occurred_on_precision"),
        cleaned.get("feedback_deadline"),
    ):
        form.add_error("feedback_deadline", DEADLINE_BEFORE_ENGAGEMENT)


def assignable_users() -> Any:
    """Who a person may be handed work on this form.

    One line, for the reason `active_stages` and `offered_policy_areas` below
    are one line: the population is `app.accounts.selectors`, and a form that
    assembled its own would drift from the rule the persona list already obeys.

    It replaces an `is_active=True` filter over the whole user table. Being able
    to sign in is not the same thing as doing the department's work — the
    administrator account could not be *become*, but could still be handed a
    file — and the two answers are now the one answer (docs/adr/0036).

    For a form editing a record that already names somebody, use
    `assignable_including(...)` instead: this list is about new work, and an
    edit page must not refuse the owner already on the Matter.
    """
    return assignable_business_users()


def active_stages() -> Any:
    """The offered Hetkeseis vocabulary, from the module that governs it.

    One line, for the reason `offered_policy_areas` below is one line: the list
    and its order are `app.workflow.selectors.selectable_stages`, and a form
    that assembled its own would drift from the tooltip that explains it
    (Uus teema redesign §8).
    """
    return selectable_stages()


def stages_including_held(matter: Matter | None) -> Any:
    """The offered Hetkeseis vocabulary **plus** the one this Matter holds.

    One line, for the reason `active_stages` above is one line: the rule is
    `app.workflow.selectors.stages_including`, and the two forms that edit an
    existing Matter must not each decide separately what a retired stage means.

    `active_stages` is what `Uus teema` uses and stays that way. This is the
    *edit* answer: a Matter holding a since-retired stage is offered it back and
    may keep it, exactly as it may keep a retired Valdkond or Õigusakt, and no
    other Matter gains it as a choice (docs/adr/0032 §Amendment).
    """
    return stages_including(matter.stage if matter else None)


def offered_policy_areas() -> list[PolicyArea]:
    """The Valdkonnad a person may choose, in the department's reviewed order.

    One line, because the decision is not this function's to make: the governed
    vocabulary is `app.taxonomy.vocabulary.selectable_policy_areas` and every
    surface that offers a choice reads it, so Uus teema, the Teema header, the
    register filter and the reporting filters cannot drift apart
    (Teema redesign §7.1).

    It replaces an ordering by usage frequency. That existed because nine broad
    headings sorted by an admin's `sort_order` made people hunt; with the
    twenty-three working labels the department itself sequenced, a stable order
    is learnable and a self-rearranging one is not.
    """
    return list(selectable_policy_areas())


class StageRadioSelect(DescribedRadioSelect):
    """`Hetkeseis` radios, each carrying its stage's stable key as `data-stage-key`.

    The key is what `Uus teema`'s `Õigusakt -> Hetkeseis` guidance reads
    (`app.workflow.stage_guidance`, docs/adr/0130) — never the label, which the
    department may reword. Read off the instance the choice iterator already
    holds, as `StageSelect` does, so it costs no query. `Määramata` has no
    instance and therefore no key, which is exactly how the guidance knows it is
    never dimmed.
    """

    def create_option(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        option = super().create_option(*args, **kwargs)
        instance = getattr(option.get("value"), "instance", None)
        if instance is not None:
            option["attrs"]["data-stage-key"] = instance.key
        return option


#: What a person reads when a request names more than one `Õigusakt` — which
#: the page's own control cannot send, so in practice a crafted or stale POST.
#: The service says the same thing (`ONE_LEGAL_INSTRUMENT_REFUSAL`).
ONE_LEGAL_INSTRUMENT_ERROR = "Vali üks õigusakt."

#: The value of the one extra choice `Muuda teemat` offers on a Matter that
#: already holds several instruments: «leave them as they are». Not a primary
#: key, so it can never collide with a vocabulary row.
HELD_LEGAL_INSTRUMENTS_VALUE = "jata-alles"


class LegalInstrumentRadioSelect(forms.RadioSelect):
    """`Õigusakt` radios, each carrying its type's stable key as `data-instrument-key`.

    **Radios, because a Teema has one Õigusakt** (the owner's decision of
    2026-10-09, docs/adr/0070's amendment of that date). «Määramata» is a real
    chip, as on `Hetkeseis`, so the answer can be taken back without scripting.

    **The request is read as a list.** A radio group posts one value, so a
    second one can only come from a crafted or stale request — and reading the
    group the way `RadioSelect` does, with `QueryDict.get`, would silently keep
    the *last* of them. `SingleLegalInstrumentField` refuses the list instead.

    The rendered choices are plain ``(pk, label)`` pairs (see
    `LegalInstrumentChoicesMixin.offer_legal_instruments` for why), so the keys
    are handed over by that method rather than read off an instance. The held
    choice on a legacy Matter carries every key it stands for, space-separated
    in `data-instrument-keys`, which is what the `Hetkeseis` guidance reads for
    it (app/workflow/stage_guidance.py).
    """

    #: ``{rendered value: key}`` and ``{rendered value: "key key"}``, set per
    #: form instance. Django deep-copies widgets with `base_fields`, so neither
    #: can leak between requests.
    option_keys: dict[str, str]
    option_key_sets: dict[str, str]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.option_keys = {}
        self.option_key_sets = {}

    def value_from_datadict(self, data: Any, files: Any, name: str) -> Any:
        getter = getattr(data, "getlist", None)
        if getter is None:
            value = data.get(name)
            return None if value is None else (value if isinstance(value, list) else [value])
        values = getter(name)
        return values if values else None

    def format_value(self, value: Any) -> Any:
        if value is None:
            return [""]
        values = value if isinstance(value, (list, tuple)) else [value]
        rendered = [str(item) for item in values if item not in (None, "")]
        return rendered or [""]

    def create_option(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        option = super().create_option(*args, **kwargs)
        value = str(option.get("value"))
        key = self.option_keys.get(value)
        if key:
            option["attrs"]["data-instrument-key"] = key
        keys = self.option_key_sets.get(value)
        if keys:
            option["attrs"]["data-instrument-keys"] = keys
        return option


class SingleLegalInstrumentField(forms.ModelMultipleChoiceField):
    """At most one `Õigusakt`, read from a request that could carry several.

    A `ModelMultipleChoiceField` underneath, so `cleaned_data` keeps the shape
    every consumer already reads — a list of `LegalInstrumentType` — and the
    relation stays many-to-many: Matters that already hold several keep them
    (docs/adr/0070's amendment of 2026-10-09).

    Three answers are possible:

    * **none** — «Määramata», or nothing posted;
    * **one** row;
    * **the held set**, on `Muuda teemat` only, when the Matter already holds
      several and the person left them as they are (`held` is that set).

    Two or more rows are refused with :data:`ONE_LEGAL_INSTRUMENT_ERROR`, never
    trimmed to one: which of them was meant is not this field's to guess.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        #: The instruments a legacy Matter holds, when it holds several.
        self.held: list[LegalInstrumentType] = []

    def clean(self, value: Any) -> Any:
        values = [str(item).strip() for item in (value or []) if str(item).strip()]
        if HELD_LEGAL_INSTRUMENTS_VALUE in values:
            if values == [HELD_LEGAL_INSTRUMENTS_VALUE] and self.held:
                return list(self.held)
            raise forms.ValidationError(
                self.error_messages["invalid_choice"],
                code="invalid_choice",
                params={"value": HELD_LEGAL_INSTRUMENTS_VALUE},
            )
        if len(set(values)) > 1:
            raise forms.ValidationError(ONE_LEGAL_INSTRUMENT_ERROR, code="one_instrument")
        return super().clean(values[:1])


def held_legal_instruments_label(held: Sequence[LegalInstrumentType]) -> str:
    """«Jäta alles: VTK + Seadus» — the held choice, in the vocabulary's words."""
    return "Jäta alles: " + " + ".join(item.label_et for item in held)


def track_field() -> forms.ChoiceField:
    """`Menetlusliik` — one of seven, as chips, or «Määramata» (docs/adr/0254).

    On `Uus teema` and `Muuda teemat` alike, from this one definition. Optional:
    an empty answer is «Määramata», a real chip, so an answer can be taken back.
    The form resolves it against `Õigusakt` «Koja ettepanek või pöördumine»
    (:func:`resolve_track`) and hands the view the final value as ``track``.
    """
    return forms.ChoiceField(
        label="Menetlusliik",
        choices=[("", "Määramata"), *Track.choices],
        required=False,
        widget=forms.RadioSelect(attrs={"class": "chip__input"}),
    )


def resolve_track(*, chosen: str, initiative_rule: bool | None) -> str:
    """The `Menetlusliik` a save writes (docs/adr/0254 §2).

    ``initiative_rule`` is what `Õigusakt` alone says about `Koja algatus`:
    ``True`` or ``False`` when the instrument moved it in this save, ``None``
    when it did not. The instrument wins when it moved: choosing «Koja
    ettepanek või pöördumine» is a Chamber initiative whatever chip is ticked,
    and changing away from it ends one. Otherwise the person's chip is the
    answer.
    """
    if initiative_rule is True:
        return Track.KODA_INITIATIVE
    if initiative_rule is False and chosen == Track.KODA_INITIATIVE:
        return ""
    return chosen or ""


def legal_instruments_field() -> SingleLegalInstrumentField:
    """The `Õigusakt` control, defined once for the two forms that carry it.

    **One answer** since the owner's decision of 2026-10-09: radios, with
    «Määramata». It replaced checkboxes, which were chosen because the
    relation holds several (OIGUSAKT_UUS_TEEMA_DESIGN §4, ADR 0025) — the
    relation still does, for the Matters that already hold several, and the
    control no longer offers to create more (docs/adr/0070, amendment of
    2026-10-09).

    The queryset is empty here and filled per form: `Uus teema` offers the
    active vocabulary, `Muuda teemat` validates against all of it so a Matter
    carrying a since-retired type does not lose it to an unrelated correction.
    """
    return SingleLegalInstrumentField(
        label="Õigusakt",
        queryset=LegalInstrumentType.objects.none(),
        required=False,
        widget=LegalInstrumentRadioSelect(attrs={"class": "chip__input"}),
    )


def legal_instrument_other_field() -> forms.CharField:
    """The box `Muu` reveals. Label exactly «Õigusakti liik» (design §16).

    `required=False` at the field level and required by `clean` when `Muu` is
    among the chosen instruments — the same shape `policy_area_other` has,
    because "required, but only in one state" is a fact about the form and not
    about the field.
    """
    return forms.CharField(
        label="Õigusakti liik",
        max_length=400,
        required=False,
        widget=forms.TextInput(attrs={"class": "field__input field__input--compact"}),
    )


def clean_legal_instrument_answer(form: forms.Form, cleaned: dict[str, Any]) -> None:
    """Settle `Õigusakt` and the text beside it, for whichever form asks.

    One implementation, because `Uus teema` and `Muuda teemat` must agree about
    what `Muu` means: a rule that is true on the page somebody files from and
    false on the page they correct from is a rule people learn twice.

    Two things happen here and both are decisions rather than tidying:

    * **Free text belongs to the chip that reveals it.** Unticking `Muu` and
      leaving the box full must not quietly save the text — the same rule
      `policy_area_other` follows. Nothing "hidden" survives a save.
    * **`Muu` without the text is refused**, on the box that is empty. `Muu`
      alone records that the instrument was none of the listed kinds and says
      nothing about which, which is less than the blank field it replaced.

    **`Muu` is a set of rows, not one row.** The reviewed vocabulary splits it
    along the one axis it cares about — `Muu siseriiklik` and `Muu ELi
    dokument` — and version 1.0's `Muu` is still held by Matters filed before
    that. All three reveal the same box and are refused empty by the same rule,
    because the thing that makes the rule true is what the answer *records*,
    not which of the three said it (`OTHER_LEGAL_INSTRUMENT_KEYS`).
    """
    chosen = list(cleaned.get("legal_instruments") or [])
    other_selected = any(item.key in OTHER_LEGAL_INSTRUMENT_KEYS for item in chosen)
    cleaned["legal_instrument_other"] = (cleaned.get("legal_instrument_other") or "").strip()
    if not other_selected:
        cleaned["legal_instrument_other"] = ""
    elif not cleaned["legal_instrument_other"]:
        form.add_error("legal_instrument_other", "Kirjuta, millise õigusaktiga on tegemist.")


def policy_areas_field() -> forms.ModelMultipleChoiceField:
    """The `Valdkond` control, defined once for the two forms that carry it.

    **«Valdkond», in the singular, on every surface that asks or shows it**
    (docs/adr/0131 §14). `Uus teema` took the owner's word on 2026-10-02 and
    `Muuda teemat` kept «Valdkonnad» until the two pages were decided together;
    one fact now reads one way on both, and on the Teema page. A label and
    nothing else: the field is still `policy_areas`, still several values.

    Checkboxes because a Matter really can belong to several areas, and a
    multi-select hides that behind a modifier key nobody uses (brief 19).

    The queryset is empty here and filled per form, exactly as
    `legal_instruments_field` is: `Uus teema` offers the active vocabulary,
    `Muuda teemat` validates against all of it so a Matter filed under a
    since-retired area does not lose it to an unrelated correction.
    """
    return forms.ModelMultipleChoiceField(
        label="Valdkond",
        queryset=PolicyArea.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "chip__input"}),
    )


def policy_area_other_selected_field() -> forms.BooleanField:
    """`Muu`, the chip that reveals the free-text box beside the vocabulary."""
    return forms.BooleanField(
        label="Muu",
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "chip__input"}),
    )


def policy_area_other_field() -> forms.CharField:
    """The box `Muu` reveals, with the master's own placeholder."""
    return forms.CharField(
        label="Muu valdkond",
        max_length=400,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "field__input", "placeholder": "Millisesse valdkonda see kuulub?"}
        ),
    )


def clean_policy_area_answer(form: forms.Form, cleaned: dict[str, Any]) -> None:
    """Settle `Valdkonnad · Muu` and the text beside it, for whichever form asks.

    One implementation, for the reason `clean_legal_instrument_answer` above is
    one: `Uus teema` and `Muuda teemat` must agree about what `Muu` means, and a
    rule that is true on the page somebody files from and false on the page they
    correct from is a rule people have to learn twice (docs/adr/0096 §2).

    Free text belongs to the chip that reveals it — unticking `Muu` and leaving
    the box full must not quietly save the text — and `Muu` without the text is
    refused on the box that is empty, because `Muu` alone records less than the
    blank field it replaced.
    """
    if not cleaned.get("policy_area_other_selected"):
        cleaned["policy_area_other"] = ""
    cleaned["policy_area_other"] = (cleaned.get("policy_area_other") or "").strip()
    if cleaned.get("policy_area_other_selected") and not cleaned["policy_area_other"]:
        form.add_error("policy_area_other", "Kirjuta, millise valdkonnaga on tegemist.")


class PolicyAreaChoicesMixin:
    """What the `Valdkonnad` partial needs, on both forms that draw it.

    The block is one shared partial now, so what it reads has to exist on both
    forms rather than on whichever page happened to grow the property first
    (docs/adr/0096 §1).

    `retired_area_ids` and `retired_stage_ids` default to empty and are replaced
    by `MatterEditForm`, which is the only form that can hold a withdrawn
    vocabulary row: a Matter being created cannot already carry one.
    """

    #: Withdrawn rows this form is offering back, marked «kasutusest väljas».
    retired_area_ids: set[Any] = set()
    retired_stage_ids: set[Any] = set()

    @property
    def policy_area_other_open(self) -> bool:
        """Whether the free-text box renders visible without any scripting.

        True when `Muu` is ticked in whatever this form is about to render — the
        POST on a refused save, the Matter's own values on an unbound edit.
        `BoundField.value()` answers both without the caller having to know
        which it is looking at, which is what makes a refusal legible with
        scripting off and what makes a stored `Muu valdkond` visible the moment
        `Muuda teemat` opens (`other_instrument_open` does the same job for
        Õigusakt).
        """
        return bool(cast(Any, self)["policy_area_other_selected"].value())


class LegalInstrumentChoicesMixin:
    """What the template needs to draw the row, on both forms that draw it.

    `Muu` is a real vocabulary row here rather than a checkbox beside one, so
    the template cannot tell it apart by field name the way the Valdkonnad block
    does. It compares against these instead — one property saying which rendered
    values are the `Muu` rows, one saying whether their box renders open.

    **Several rows, not one.** The reviewed vocabulary offers `Muu siseriiklik`
    and `Muu ELi dokument`, and a Matter filed before it may hold version 1.0's
    `Muu`; all three reveal the same free-text box
    (`OTHER_LEGAL_INSTRUMENT_KEYS`, docs/adr/0090 §3).
    """

    fields: dict[str, forms.Field]
    errors: Any

    #: Set by `offer_legal_instruments`. Declared here so a form that somehow
    #: never called it renders a plain chip row instead of raising.
    _other_instrument_values: tuple[str, ...] = ()

    def offer_legal_instruments(self, offered: Sequence[Any]) -> None:
        """Render these types, in this order, and remember which one is `Muu`.

        Both forms narrow the *rendered* list without narrowing the validating
        queryset — the edit form so a Matter carrying a since-retired type keeps
        it — so the choices are assigned rather than left to Django's iterator,
        and the `Muu` row's rendered value has to be captured while the objects
        are still in hand. Reading it back off `choices` afterwards would mean
        either a query per render or a dependence on Django keeping the
        model instance attached to the value it yields.
        """
        field = cast(Any, self.fields["legal_instruments"])
        held = list(field.held)
        # «Määramata» first, as on `Hetkeseis`: one answer means the answer can
        # be taken back, and a radio cannot be unticked by clicking it again.
        # On a Matter that already holds several, «leave them as they are»
        # comes before it and is what the page arrives with.
        choices: list[tuple[Any, str]] = []
        if held:
            choices.append((HELD_LEGAL_INSTRUMENTS_VALUE, held_legal_instruments_label(held)))
        choices.append(("", "Määramata"))
        choices += [(item.pk, item.label_et) for item in offered]
        field.choices = choices
        self._other_instrument_values = tuple(
            str(item.pk) for item in offered if item.key in OTHER_LEGAL_INSTRUMENT_KEYS
        )
        # The stable key per rendered chip, for the Hetkeseis guidance
        # (`app.workflow.stage_guidance`, docs/adr/0130). Written onto the
        # widget, so the attribute lands on the input that is the chip.
        widget = cast(Any, field.widget)
        widget.option_keys = {str(item.pk): item.key for item in offered}
        widget.option_key_sets = (
            {HELD_LEGAL_INSTRUMENTS_VALUE: " ".join(item.key for item in held)} if held else {}
        )

    @property
    def other_instrument_values(self) -> tuple[str, ...]:
        """The rendered values of the `Muu` chips, as the template sees them.

        `Muu` is a real vocabulary row here rather than a checkbox beside one —
        see docs/adr/0070 §8 for why — so the template cannot tell it apart by
        field name the way the Valdkonnad block does, and compares against this.

        Several, because the reviewed vocabulary splits the answer in two
        (`Muu siseriiklik`, `Muu ELi dokument`) and an older Matter may hold
        version 1.0's `Muu` besides. In *rendered* order, so the template's
        `in` test is over whatever this form is actually drawing.

        Empty when the offered vocabulary carries no such row. That is a real
        state, not an error: a database seeded before this vocabulary existed
        renders a plain chip row and no reveal.
        """
        return self._other_instrument_values

    @property
    def other_instrument_open(self) -> bool:
        """Whether the free-text box renders visible without any scripting.

        True when `Muu` is ticked in whatever this form is about to render —
        the POST on a refused save, the Matter's own values on an unbound edit.
        `BoundField.value()` is what answers both without the caller having to
        know which it is looking at.

        This is what makes the refusal in design §9 legible: the box comes back
        open, holding what was typed, with the error inside it. A reveal only
        JavaScript can open would hide a refusal behind a click (§16, §10).
        """
        others = set(self.other_instrument_values)
        if not others:
            return False
        raw = cast(Any, self)["legal_instruments"].value()
        if raw is None:
            return False
        values = [str(item) for item in (raw if isinstance(raw, (list, tuple)) else [raw])]
        if HELD_LEGAL_INSTRUMENTS_VALUE in values:
            # «Leave them as they are» keeps whatever `Muu` the held set has,
            # and with it the text that says which.
            values += [str(item.pk) for item in self.held_legal_instruments]
        return any(value in others for value in values)

    @property
    def held_legal_instruments_value(self) -> str:
        """The rendered value of «Jäta alles», for the template's comparison."""
        return HELD_LEGAL_INSTRUMENTS_VALUE

    @property
    def held_includes_other(self) -> bool:
        """Whether «Jäta alles» keeps a `Muu` — and so opens the box that says which."""
        return any(item.key in OTHER_LEGAL_INSTRUMENT_KEYS for item in self.held_legal_instruments)

    @property
    def held_legal_instruments(self) -> list[LegalInstrumentType]:
        """The instruments a Matter holds when it holds several — `[]` otherwise.

        Only `Muuda teemat` ever sets it, and only for a Matter filed before the
        owner's one-instrument rule (2026-10-09) or imported holding several.
        The template states them, and offers keeping them as one choice.
        """
        return list(cast(Any, self.fields["legal_instruments"]).held)


#: Saatja's two checkbox fields — the shortlist and the searchable rest — named
#: once, because every sender form declares, feeds and unions exactly these two.
SENDER_FIELDS = ("source_organisations", "source_organisations_other")


class OrganisationPickerChoicesMixin:
    """What `organisation_picker.html` needs, on every form that draws Saatja.

    `organisation_picker.html` renders one control wherever a counterparty is
    asked for, and it offers the same two things every time: a handful of
    institutions as visible chips, and the rest of the catalogue as entries the
    search can reach. Saatja is two checkbox *fields* underneath, because one
    group cannot be rendered in two places without becoming two, and that
    difference does not belong in a template that is supposed to be the same
    control everywhere.

    So the slicing is done here, in Python, and the partial receives two plain
    lists of subwidgets (task §23, docs/adr/0073).

    **The Adressaat half is gone**, with the Matter-level `Kellele` question it
    fed. `addressee_split`, `addressee_chip_choices` and `addressee_tail_choices`
    sliced a radio group that no form on the ordinary Teema product declares any
    more, and three properties reaching for a field that does not exist are how
    a withdrawn question survives its own removal. `Koja arvamus` keeps its
    recipients and asks them with its own control (docs/adr/0097 §4).

    **Shared rather than copied, and that is the point of R2-12.** These four
    properties were `MatterCreateForm`'s alone while `Muuda teemat` rendered the
    older three-control shape — popular chips, `Vali nimekirjast`, `Uus saatja`,
    and no search at all over the catalogue. Same concept, same interaction: a
    person who learns one Organisation control filing a Teema must not find a
    different one on the page they correct it from. A second picker built for
    the edit page would be a second set of these rules to keep in step
    (post-QA R2-12).

    The forms remain two forms. What they now share is how the one control is
    *fed*, never what either of them writes: creating a Matter and correcting one
    are different transactions with different services and different rules about
    defaults, and §11 of the same brief turns on their staying that way.

    **Three forms since 2026-10-10, and the feeding moved in here too.**
    `Saabunud` was the third sender surface and the one left out: a plain
    `CheckboxSelectMultiple` and the older `sender_control.html` (now removed),
    so «MKM» found the ministry on `Uus teema` and `Muuda teemat` and nothing on
    the page where a ministry's letter actually lands. Each of the three forms also carried its
    own copy of the shortlist/tail slicing in `__init__` and of the sender union
    in `clean`, which is how the third copy stopped being kept in step. They are
    written once now — `attach_sender_choices`, `clean_senders` and
    `clean_sender_name` — over the one ranking `read_organisation_choices`
    produces (AUD-011, product decision D-4, docs/adr/0073 amendment of
    2026-10-10).
    """

    fields: dict[str, forms.Field]
    #: The chips, best first: the ranked shortlist plus whatever ``extra`` the
    #: form insisted on. What the template draws visibly.
    frequent_senders: list[Any]
    #: How many institutions are behind the search rather than on the row.
    sender_tail_count: int

    def attach_sender_choices(self, viewer: Any, *, extra: Iterable[Any] = ()) -> None:
        """Feed Saatja: the validating queryset, the chips, the tail, the spellings.

        * **Validation runs against the whole catalogue.** Every institution is
          a valid sender, so narrowing the queryset to what is on screen would
          refuse a correct answer given through the search — and on an edit page
          the value the record already carries.
        * **The order is the one ranking**, read once: the catalogue, the two
          usage passes (scoped by `visible_to`) and the spellings, sliced in
          Python. The catalogue used to be read two or three times per form
          (AUD-011).
        * ``extra`` are bodies that must be chips whatever the ranking says —
          `Muuda teemat` passes the Matter's current senders and the document
          analysis's suggested ones, because an edit page that hides the current
          value in the tail looks like it cleared it, and a pre-filled tick in
          the tail is invisible. Offered, never chosen: this decides which chips
          render, not which are ticked.
        * **The spellings go onto both widgets**, so «MKM» finds
          `Majandus- ja Kommunikatsiooniministeerium` whichever half holds it,
          on whichever of the three pages is asking (docs/adr/0073 task §13).

        With no viewer there is nothing to rank by, so there is no tail and the
        whole catalogue is chips — `OrganisationChoices.shortlist_and_tail`'s
        rule, the same one `attach_organisation_picker` follows.
        """
        reading = read_organisation_choices(viewer)
        # A lazy queryset: it validates the POST and is never iterated here,
        # because the rendered choices below replace it.
        validating = Organisation.objects.order_by("name")
        for field_name in SENDER_FIELDS:
            set_choices(cast(Any, self), field_name, validating)

        shortlist, tail = reading.shortlist_and_tail()
        offered = {organisation.pk for organisation in shortlist}
        for organisation in extra:
            if organisation.pk not in offered:
                shortlist.append(organisation)
                offered.add(organisation.pk)
        tail = [organisation for organisation in tail if organisation.pk not in offered]

        self.frequent_senders = shortlist
        self.sender_tail_count = len(tail)
        #: Kept for a second picker on the same page — `Uus teema`'s
        #: «Adressaat» under «Märgi saadetud Koja arvamuseks» — so the
        #: catalogue is still read once per form (AUD-011).
        self.organisation_reading = reading
        cast(Any, self.fields["source_organisations"]).choices = [
            (organisation.pk, organisation.name) for organisation in shortlist
        ]
        cast(Any, self.fields["source_organisations_other"]).choices = [
            (organisation.pk, organisation.name) for organisation in tail
        ]
        for field_name in SENDER_FIELDS:
            cast(Any, self.fields[field_name].widget).alias_terms = reading.alias_terms

    def clean_senders(self, cleaned: dict[str, Any]) -> None:
        """The two sender controls are two ways into one set; keep their union.

        Nothing is privileged for having been on the shortlist, an organisation
        ticked in both places appears once, and the answer is in name order
        (Agent-E brief 31). The typed `sender_name` is not merged here: what a
        typed name *means* is decided by `resolve_source_organisations` inside
        the save's own transaction, never by a form (docs/adr/0063).
        """
        senders: dict[Any, Organisation] = {}
        for source in SENDER_FIELDS:
            for organisation in cleaned.get(source) or []:
                senders.setdefault(organisation.pk, organisation)
        cleaned["source_organisations"] = sorted(senders.values(), key=lambda o: o.name)

    def clean_sender_name(self) -> str:
        return clean_typed_organisation_name(cast(Any, self).cleaned_data.get("sender_name"))

    @property
    def sender_chip_choices(self) -> list[Any]:
        """The senders offered without being asked."""
        return list(cast(Any, self)["source_organisations"])

    @property
    def sender_tail_choices(self) -> list[Any]:
        """Every other institution, searchable rather than on screen."""
        return list(cast(Any, self)["source_organisations_other"])


def _typed_organisation_field(label: str, *, hook: str = "") -> forms.CharField:
    """A box for naming an institution the catalogue may not hold yet.

    One definition, two counterparty fields. `Adressaat` has had this since the
    typed-addressee round; `Saatja` gained it when the rule that no institution
    may be created from a Teema form was withdrawn — see
    `resolve_source_organisations` for what that decision was and what replaced
    it. The two remain *different questions* about the same catalogue, so they
    are two fields with two labels and one implementation.

    ``hook`` names the control for the browser. `Uus teema` answers Adressaat
    with a sender somebody is typing before either exists, and the script needs
    to find the two boxes without depending on the auto-generated `id_` that a
    renamed field would change under it. It is an attribute and nothing more: no
    behaviour here reads it, and with scripting off the same default is reached
    on the server instead (`_default_addressee`, static/js/app.js
    `bindAddresseeDefault`).
    """
    attrs = {
        "class": "field__input field__input--compact",
        "autocomplete": "off",
        "placeholder": "Kirjuta asutuse nimi",
    }
    if hook:
        attrs[hook] = ""
    return forms.CharField(
        label=label,
        # `Organisation.name` is 300, so a name this field accepted and the
        # service could not store is not a state either of them can reach.
        max_length=300,
        required=False,
        strip=True,
        widget=forms.TextInput(attrs=attrs),
    )


def sender_name_field() -> forms.CharField:
    """`Saatja`'s typed half, on every surface that captures a sender.

    New, and it replaces a rule rather than a control: this field is what the
    sentence «Kui saatjat siin ei ole, tuleb asutus enne lisada asutuste alla»
    used to stand in for. Leaving a half-filled Teema, navigating to Asutused,
    creating a body and coming back to find it again is not a workflow anybody
    used; they filed the Teema with no sender.

    **It is no longer a visible box on any sender page.** `Uus teema`, `Muuda
    teemat` and (since 2026-10-10) `Saabunud` ask one question — «Otsi või lisa
    asutus…» — and this field is what the `+` beside it writes into, so the
    distinction between *finding* an institution and *naming* one survives in
    the posted data without being two controls on the screen. Only the
    `<noscript>` fallback renders it as an ordinary text box (docs/adr/0073 and
    its amendment of 2026-10-10, task §2, §22).

    What has not changed is the rule underneath, and it is the reason the field
    still exists at all: the search box posts nothing. Somebody who types
    «Kliima», watches the list narrow to `Kliimaministeerium` and chooses it has
    answered with a row; only pressing `+` says «this is a body you do not
    have», and only that writes here.

    Nothing is created here either way.
    `app.matters.services.resolve_source_organisations` decides what the typed
    name means, inside the save's own transaction.
    """
    return _typed_organisation_field("Uus saatja", hook="data-sender-name")


def clean_typed_organisation_name(value: str | None) -> str:
    """Collapse a typed institution name. Resolve nothing.

    Whitespace is collapsed the way `app.core.text.normalize_for_matching`
    collapses it, so «Majandus-  ja   Kommunikatsiooniministeerium» and the
    canonical spelling reach the resolver as one string and reuse one row.

    Whether that string names an institution that already exists, a new one, or
    two at once is a question about stored state, and a form does not touch
    stored state (§5).
    """
    return " ".join((value or "").split())


#: How many bodies the sender control offers without being asked. Eight is what
#: fits the row at the widths this form is used at, and it is a *target* rather
#: than a maximum on relevance: see `organisations_by_usage`, which fills the
#: eight rather than offering however many happen to have sender history.
SENDER_SHORTLIST_SIZE = 8


def _usage_order(viewer: Any, field: str, limit: int) -> list[Any]:
    """Primary keys of the organisations most used in one direction, best first.

    Scoped by `visible_to`, which is the whole authorization story: a Matter
    this reader may not see contributes nothing to the order they are shown, so
    no ranking can disclose that a restricted file exists or who sent it.
    """
    from app.matters.models import Matter

    usage = (
        Matter.objects.visible_to(viewer)
        .filter(**{f"{field}__isnull": False})
        # Cleared first, then re-ordered by the aggregate. The default ordering
        # would otherwise join the GROUP BY and give every organisation a count
        # of one (see `policy_areas_by_usage`).
        .order_by()
        .values(field)
        # Distinct *Matters* per organisation, which is what makes the plural
        # relation count correctly in both directions. A Matter sent by two
        # bodies contributes one to each of them, and a Matter with three
        # collaborators still contributes one — the sender join and the
        # visibility join both fan out, and `Count(...)` would have counted the
        # rows either of them produced.
        .annotate(total=scoped_count())
        .order_by("-total")[:limit]
    )
    return [row[field] for row in usage]


@dataclass(frozen=True)
class OrganisationChoices:
    """One reading of the institution catalogue, for every control on one page.

    **Three controls on the Teema page ask the same question**, and until this
    existed each of them answered it with its own queries: the catalogue, two
    usage passes and the recorded spellings, four reads apiece. That was the
    right trade while `+ Väline seisukoht` was the only such panel — it is a
    closed panel most visits never open, so one extra read was cheap. It stopped
    being cheap the moment there were three of them: the Teema page went from 38
    queries to 49 and blew the budget `tests/test_teema_redesign.py` holds
    (docs/adr/0091 §3.5).

    So the reading is hoisted to the page. `workspace_forms` builds one of these
    and hands it to every control; each control still slices its own shortlist
    and tail out of it in Python, which is where that work always happened.

    **It is a reading, not a cache.** It is built per request and never stored,
    memoised or shared between them: the catalogue changes when somebody adds an
    institution, and a stale shortlist is a control offering a body that is not
    there. Nothing here is scoped by viewer except ``ranked``, which is — inside
    `_usage_order`, by `visible_to`, so no restricted Matter can move a chip.
    """

    #: Every institution, in name order. The validating queryset is separate and
    #: stays the whole catalogue, because every institution is a valid answer.
    catalogue: list[Any]
    #: The primary keys this reader's own Matters involve most, best first.
    #:
    #: Empty both for a caller with no viewer **and** for a reader whose visible
    #: Matters involve nobody yet — which is why :attr:`ranked_for_a_reader`
    #: exists rather than this being tested for truth. Those two states look the
    #: same here and are completely different on the page: the first has no
    #: shortlist at all and renders every institution as a chip, the second has a
    #: shortlist topped up alphabetically so two readers with no history see the
    #: same eight. Collapsing them put every catalogue behind the search on a
    #: fresh database (`test_every_institution_is_offered_even_when_it_is_not_a_chip`).
    ranked: list[Any]
    #: Whether this reading was made for somebody, as opposed to for a form with
    #: no viewer at all.
    ranked_for_a_reader: bool
    #: Recorded spellings by primary key, so «MKM» finds the ministry through an
    #: alias rather than through a similarity score.
    alias_terms: dict[str, str]

    def shortlist_and_tail(self) -> tuple[list[Any], list[Any]]:
        """The chips and the searchable rest, sliced out of one reading.

        The one ranking every sender and organisation control offers — usage
        first, topped up alphabetically so two readers with no history see the
        same eight and neither sees none. `organisations_by_usage` is this
        method's first half, not a second implementation of it (AUD-011).
        Pure Python over :attr:`catalogue`; no query.

        **A reading with no reader has no shortlist**, and returns the whole
        catalogue as chips with an empty tail — which is what a form built without
        a viewer has always rendered. That is decided from
        :attr:`ranked_for_a_reader` and never from `ranked` being empty: a reader
        whose visible Matters involve nobody yet still gets the alphabetical eight.
        """
        if not self.ranked_for_a_reader:
            return list(self.catalogue), []
        by_pk = {organisation.pk: organisation for organisation in self.catalogue}
        shortlist = [by_pk[pk] for pk in self.ranked[:SENDER_SHORTLIST_SIZE] if pk in by_pk]
        if len(shortlist) < SENDER_SHORTLIST_SIZE:
            chosen = {organisation.pk for organisation in shortlist}
            shortlist.extend(
                organisation for organisation in self.catalogue if organisation.pk not in chosen
            )
            shortlist = shortlist[:SENDER_SHORTLIST_SIZE]
        chosen = {organisation.pk for organisation in shortlist}
        tail = [organisation for organisation in self.catalogue if organisation.pk not in chosen]
        return shortlist, tail


def read_organisation_choices(viewer: Any, *, spellings: bool = True) -> OrganisationChoices:
    """Read the catalogue, the usage ranking and the spellings, once.

    Four queries at most, and the same four every control used to make for
    itself. The two usage passes are scoped by `visible_to` inside
    `_usage_order`; the second runs only when the sender history did not fill
    the row.

    **This is the one ranking.** `organisations_by_usage` used to be a second
    implementation of «eight chips, topped up alphabetically, the rest is the
    tail» — its own two passes, its own fetch of the ranked rows and its own
    alphabetical top-up query — and the three sender forms each sliced their
    tail out of yet another read of the catalogue. Two implementations of one
    order are two orders the day one of them is touched, so it now delegates
    here (AUD-011, docs/adr/0073 amendment of 2026-10-10).

    ``spellings=False`` skips the alias read for a caller that renders no
    picker and only wants the order (`organisations_by_usage`).
    """
    from app.organisations.models import Organisation

    catalogue = list(Organisation.objects.order_by("name"))
    ranked: list[Any] = []
    if viewer is not None:
        seen: set[Any] = set()
        for field_name in ("source_organisations", "addressee_organisation"):
            if len(ranked) >= SENDER_SHORTLIST_SIZE:
                break
            for pk in _usage_order(viewer, field_name, SENDER_SHORTLIST_SIZE):
                if pk not in seen:
                    seen.add(pk)
                    ranked.append(pk)
    return OrganisationChoices(
        catalogue=catalogue,
        ranked=ranked,
        ranked_for_a_reader=viewer is not None,
        alias_terms=organisation_alias_terms() if spellings else {},
    )


def organisations_by_usage(viewer: Any) -> list[Organisation]:
    """The bodies to offer as senders without being asked, best first.

    Three sources, in descending order of how much they actually say about this
    reader's work, and the later ones exist only to *fill* what the earlier ones
    left empty:

    1. **used as a sender on Matters this reader can see**, most often first.
       The real signal, and the only one that is about senders at all.
    2. **used as an addressee on Matters this reader can see.** A weaker signal
       and deliberately a different fact — who writes to Koda and who Koda
       writes to are not the same list — but a ministry this department
       corresponds with is a better guess than the alphabet.
    3. **the catalogue, alphabetically.** Deterministic, so two readers with no
       history see the same eight and neither sees one.

    The layering is the fix for what this used to do. It ranked senders and
    stopped: a department whose new-system records happened to name one sender
    got a "quick choice" row holding exactly one chip, with every other body —
    including the nine it writes to every week — behind a disclosure. Falling
    back only when there was *nothing* at all meant the empty case was handled
    and the nearly-empty case, which is the one a young dataset is actually in,
    was not.

    This is presentation ordering and nothing else. Which bodies are valid
    senders is unchanged (all of them), what a sender *means* is unchanged, and
    no Matter's stored relations are read for anything but the count.

    Authorization is `visible_to` on both usage passes, so a restricted Matter
    cannot move a chip and cannot put a body on this row that the reader would
    otherwise have no reason to see there.

    **One ranking, not two.** This is the shortlist half of
    `read_organisation_choices(...).shortlist_and_tail()`, read without the
    spellings because nothing here renders a picker. It used to be a second
    implementation of the same order beside that one, and every sender form now
    reads the order through `OrganisationPickerChoicesMixin.attach_sender_choices`
    instead of calling this (AUD-011, docs/adr/0073 amendment of 2026-10-10).
    """
    shortlist, _tail = read_organisation_choices(viewer, spellings=False).shortlist_and_tail()
    return shortlist


class OrganisationSpellings:
    """A choice widget that writes each institution's other spellings onto it.

    The unified picker searches the catalogue in the browser, and «MKM» has to
    find `Majandus- ja Kommunikatsiooniministeerium` the way
    `app.organisations.services.find_matches` does — through a recorded alias,
    which is somebody's decision that the two name one body rather than a
    similarity score (`app/organisations/services.py` module docstring).

    Aliases are not in the rendered label, so without this they are simply not
    on the page and no amount of client-side cleverness can find them. They
    arrive as ``data-aliases`` on the option's own control, already normalised
    by `OrganisationAlias.save`, so the browser compares normalised text to
    normalised text and never re-implements the normaliser.

    **Presentation only, and deliberately so.** What a typed name *means* —
    reuse, create, or refuse as ambiguous — stays in
    `app.organisations.services.resolve_organisation_name`, inside the save's
    own transaction. This makes a spelling findable; it decides nothing
    (docs/adr/0073, task §21).
    """

    #: Normalised spellings per option value, joined by ``|``. Per form
    #: instance: Django deep-copies fields — and their widgets — in
    #: `BaseForm.__init__`, so assigning this never reaches another request.
    alias_terms: dict[str, str]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.alias_terms = {}

    def create_option(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        option = cast(dict[str, Any], super().create_option(*args, **kwargs))  # type: ignore[misc]
        # `value` is the second positional argument and may arrive either way.
        value = kwargs["value"] if "value" in kwargs else args[1]
        terms = self.alias_terms.get(str(value))
        if terms:
            option["attrs"]["data-aliases"] = terms
        return option


class OrganisationCheckboxSelect(OrganisationSpellings, forms.CheckboxSelectMultiple):
    """Saatja's chips, which are 0..N."""


class OrganisationRadioSelect(OrganisationSpellings, forms.RadioSelect):
    """Adressaat's chips, which are 0..1."""


def organisation_alias_terms() -> dict[str, str]:
    """Every institution's recorded spellings, by primary key, already normalised.

    One query for the whole catalogue rather than one per chip. The picker
    renders every institution — the shortlist visibly, the rest as searchable
    entries — so there is no narrower set to ask for, and `normalized_alias` is
    the column `find_matches` itself searches.

    Nothing here is scoped by viewer and nothing needs to be: an alias is
    reference data about an institution, the same class of fact as its name,
    and every name in this catalogue is already on the page. No Matter is read,
    so no restricted file can reach it (task §28).
    """
    terms: dict[str, list[str]] = {}
    rows = OrganisationAlias.objects.values_list("organisation_id", "normalized_alias")
    for organisation_id, normalized in rows:
        if normalized:
            terms.setdefault(str(organisation_id), []).append(normalized)
    return {key: "|".join(sorted(set(values))) for key, values in terms.items()}


def clean_date_sanity(form: Any, cleaned: dict[str, Any], *, matter: Any = None) -> None:
    """A received date still to come, or an opinion deadline years away: refused.

    Given ``matter`` (Muuda teemat), only a value that differs from the stored
    one is judged, so a stored oddity never blocks an unrelated correction.
    """
    today = timezone.localdate()
    received = cleaned.get("received_date")
    deadline = cleaned.get("response_deadline")
    received_changed = matter is None or received != matter.received_date
    deadline_changed = matter is None or deadline != matter.response_deadline
    if received_changed and received_in_future(received, today):
        form.add_error("received_date", RECEIVED_IN_FUTURE)
    if deadline_changed and deadline_too_far(deadline, today):
        form.add_error("response_deadline", DEADLINE_TOO_FAR)


#: Characters that reorder or hide text: the bidirectional controls (U+202A–E,
#: U+2066–9), the marks (U+200E–F, U+061C) and zero-width ones. A title holding
#: U+202E reads backwards on every page and can disguise a file name (L-191).
_INVISIBLE_CONTROLS = dict.fromkeys(
    [
        *range(0x202A, 0x202F),
        *range(0x2066, 0x206A),
        0x200E,
        0x200F,
        0x061C,
        0x200B,
        0x200C,
        0x200D,
        0x2060,
        0xFEFF,
    ]
)


def strip_invisible_controls(value: str) -> str:
    """``value`` without direction or zero-width control characters."""
    return value.translate(_INVISIBLE_CONTROLS)


def clean_title_text(value: str) -> str:
    """A title as stored: controls removed, then trimmed (L-191)."""
    return strip_invisible_controls(value).strip()


class MatterCreateForm(
    PolicyAreaChoicesMixin, LegalInstrumentChoicesMixin, OrganisationPickerChoicesMixin, forms.Form
):
    """Creating a Teema requires a title and nothing else.

    Everything else is optional and disclosed under a details panel. Demanding
    metadata at capture time is precisely what makes people keep a spreadsheet
    open instead (master specification 3.8, 9.1).

    What changed in Stage 2E.1 is *which* optional fields are in front of you.
    A new matter arrives as a title, a file, a person, a sender and a date, and
    those now use visible controls rather than five dropdowns — for a department
    of four, a select is a click to find out what the options even are.

    What changed with the approved Uus teema design is that nothing is behind a
    disclosure any more, and that the form finally carries the two texts a
    lawyer writes while the file is still in front of them: `Lühikokkuvõte` and
    the private `Märkmed`. The height that bought it came from pairing rows and
    from the chip control, not from hiding fields — every field on the page
    before this round is still on it, still posting the same name and the same
    value (Uus teema redesign §2, §3).
    """

    title = MatterTitleField(
        label="Pealkiri",
        widget=forms.TextInput(
            attrs={
                "class": "field__input field__input--prominent",
                "autofocus": "autofocus",
                "placeholder": "Näiteks: Pakendiseaduse muutmise eelnõu",
            }
        ),
    )
    #: `Millest teema räägib` is deliberately absent from this form.
    #:
    #: `Matter.brief_summary` is untouched — the column, its audit events,
    #: `Muuda teemat`, the Teema page's own summary editor, search and the
    #: similar-matters engine all read and write it as before. What is gone is
    #: the question on the capture screen: the lawyers asked for intake to be
    #: lighter, and a summary written before the file has been read is worse
    #: than none. «Create the dossier first; describe it later» (docs/adr/0130
    #: §2). A Teema filed here stores it blank, and a forged `brief_summary=` in
    #: the POST binds to nothing because there is no field to bind it to.
    #:
    #: The private scratch pad, on the capture screen because that is where the
    #: half-formed thought occurs. Written to `MatterPersonalNote`, which is
    #: scoped by author and read by nobody else — not a second Matter column
    #: (app/matters/models.py, Teema redesign §22.4).
    #:
    #: No placeholder, deliberately: a prompt in a box nobody else will ever
    #: read is the page telling somebody what to think about privately.
    notes = forms.CharField(
        label="Märkmed",
        required=False,
        # No help line under the box: the owner removed it (2026-12-11). Where the
        # note lands (L-010) is decided in intake.py, not explained on the page.
        widget=forms.Textarea(
            attrs={"class": "railnote__area railnote__area--create", "rows": "3"}
        ),
    )
    owner = UserChoiceField(
        label="Vastutaja",
        queryset=User.objects.none(),
        required=False,
        # Radios, not checkboxes, and the styling makes them look like chips.
        # `Matter.owner` is one person; a control that lets you tick two would be
        # promising something the model cannot keep (brief 16).
        #
        # Deliberately without `blank=True`, unlike `stage` below, and therefore
        # with no *Määramata* chip: a chosen owner cannot be un-chosen on this
        # form without reloading it. That is how the control has behaved since
        # Stage 2E.1 and is left alone here rather than redesigned in a round
        # about other things — but it is the same gap `stage` had, so if anybody
        # is asked to fix it, this is the line (Agent-UI brief 5.1).
        #
        # Since 2026-10-09 the page opens with the person filing it already
        # chosen (`default_owner_to_creator`, docs/adr/0150 §1), so the form no
        # longer arrives empty either; somebody else is one click away.
        widget=forms.RadioSelect(attrs={"class": "chip__input"}),
    )
    #: Radios, rendered as chips. Both fields hold exactly one value, and a
    #: control that let you tick two would promise something the model cannot
    #: keep — the same rule that keeps Vastutaja radios and Valdkonnad
    #: checkboxes (brief 16, Agent-UI brief 5.1).
    #:
    #: **Behind a menu, and the radios are what is inside it.** Eleven stages do
    #: fit on two lines, which is the argument this comment used to make for
    #: drawing them permanently; what it left out is that a lawyer answers this
    #: once and then reads past it on every future visit. Two lines of chips
    #: spent on an answered question, directly above two more for `Õigusakt`, is
    #: what the lawyers reported as the page being a survey — so the row is one
    #: pill carrying the answer, and the vocabulary is one click away
    #: (docs/adr/0094 §2).
    #:
    #: A *menu*, emphatically not a `<select>` and not a fold. A select is still a
    #: click spent finding out what the options are, and the department's own
    #: explanation per stage has nowhere to live inside one; a fold would push
    #: `Õigusakt` and everything under it down the page on the way to answering
    #: this. The panel is taken out of flow and overlays instead
    #: (`.chipmenu__panel`, `bindChipMenus`).
    #:
    #: The field itself is untouched: same queryset, same `blank=True`
    #: «Määramata», same one value, same `DescribedRadioSelect` pointing each
    #: chip at its own explanation. `Rohkem ei tegele` is still a disposition and
    #: not a stage, nothing is inferred and `Matter.track` is not written from
    #: here (docs/adr/0090 §4).
    stage = forms.ModelChoiceField(
        label="Hetkeseis",
        queryset=StageVocabulary.objects.none(),
        required=False,
        # The blank option is named rather than left as Django's row of dashes:
        # "not decided yet" is a real answer here and should read like one.
        empty_label="Määramata",
        # `blank=True` is what makes that label survive. Django drops the empty
        # choice entirely for a `ModelChoiceField` rendered as radios unless it
        # is set (django/forms/models.py, `ModelChoiceField.__init__`) — so
        # without it the row had no Määramata chip at all, and a stage picked by
        # mistake could not be unpicked. Caught by CI, not by reading.
        blank=True,
        # The one control on the page whose options need explaining. Which of
        # `Kooskõlastusringil` and `Valitsuses` a file is in depends on an event
        # that has or has not happened, and the department wrote a sentence per
        # stage saying which. The sentence is on the row; this is what points a
        # screen reader at the one belonging to *this* chip
        # (app/workflow/selectors.py, Uus teema redesign §8).
        widget=StageRadioSelect(attrs={"class": "chip__input"}),
    )
    #: `Menetlusliik`, asked again (owner's decision of 2026-12-11,
    #: docs/adr/0254, superseding docs/adr/0090 §4 on this point). The text
    #: below is why it was taken off; it stays as the record of that reasoning.
    #: It is still never *derived* from the instrument, apart from `Koja
    #: algatus` (`resolve_track`).
    track = track_field()
    #:
    #:
    #: It asked the lawyer to classify the same file a second time. The reviewed
    #: `Õigusakt` vocabulary names *siseriiklik* or *ELi* in the label, so the
    #: distinction the lawyers wanted to keep is readable from the type a Matter
    #: already carries — but that is a reading, not a source. `Matter.track`
    #: says what kind of *procedure* a file is on; it has seven values rather
    #: than two, and no instrument type entails one. A `Seadus` transposing a
    #: directive is a domestic instrument on a `NATIONAL_TRANSPOSITION` track,
    #: so a rule writing `DOMESTIC` from `seadus` would be wrong about precisely
    #: the files the distinction exists for (docs/adr/0090 §4).
    #:
    #: `Matter.track` itself is untouched: the column, the seven values, the
    #: register filter, the reporting projection, the audit events and
    #: `StageVocabulary.applicable_tracks` all stand, and `Muuda teemat` and the
    #: Teema rail still offer the whole vocabulary to somebody correcting a
    #: file. It is answered where it is known, by a person.
    #: `Õigusakt`, directly after `Hetkeseis` and answered independently of
    #: it. Checkboxes rather than the radios above, and the asymmetry is the
    #: whole answer to "do not let these two read as one question split in two":
    #: the count beside the legend and the `×` on each chosen chip appear here
    #: and nowhere on Menetlusliik, so the two rows are visibly different kinds
    #: of control (OIGUSAKT_UUS_TEEMA_DESIGN §4, docs/adr/0070).
    legal_instruments = legal_instruments_field()
    legal_instrument_other = legal_instrument_other_field()
    source_organisations = forms.ModelMultipleChoiceField(
        label="Saatja",
        queryset=Organisation.objects.none(),
        required=False,
        # Checkboxes, because a Matter really can arrive from several bodies at
        # once. This was radios while the model held one sender, and the control
        # was right for the model it had; both moved together (Agent-E brief 28).
        widget=OrganisationCheckboxSelect(attrs={"class": "chip__input"}),
    )
    #: The rest of the catalogue, rendered beside the shortlist rather than
    #: behind a disclosure. The rendered choices exclude the chips above, so the
    #: same body is never offered twice.
    #:
    #: It stopped being a `<details>` when the sender control was reworked: a
    #: door reading «Vali nimekirjast (15)» is a door somebody has to guess is
    #: worth opening, and the search that narrows the catalogue was behind it.
    #: The search is on the page now and this is what it filters — bounded and
    #: scrollable, so a catalogue that grows does not become a wall
    #: (static/css/app.css `.chiplist`).
    #:
    #: The queryset stays the whole catalogue. Validation must accept an
    #: organisation this reader's shortlist happens to contain, or a POST from a
    #: colleague with a different history would be refused as invalid.
    source_organisations_other = forms.ModelMultipleChoiceField(
        label="Muu saatja",
        queryset=Organisation.objects.none(),
        required=False,
        widget=OrganisationCheckboxSelect(attrs={"class": "chip__input"}),
    )
    #: Saatja's typed half. The same contract Adressaat has had since the typed
    #: addressee round, on the field that was explicitly denied it — see
    #: `app.matters.services.resolve_source_organisations` for the decision that
    #: replaced «teema vormilt uut asutust ei teki».
    sender_name = sender_name_field()
    #: `Adressaat` is deliberately absent from this form, and so is everything
    #: that used to answer it.
    #:
    #: A file arriving is one counterparty question, not two. The lawyers
    #: reported being asked who to answer before anybody had decided to answer
    #: anything — and the field arrived pre-filled with the sender, which is the
    #: same body under a second label (docs/adr/0069, now superseded on this
    #: surface). `addressee_organisation`, `addressee_name` and the
    #: `addressee_is_manual` hidden field that made the default overridable are
    #: all gone from `Uus teema` together, because a default with nothing to
    #: default and a manual-override marker with nothing to override are the
    #: kind of remainder that looks like a feature (docs/adr/0090 §5).
    #:
    #: **`Adressaat` itself is untouched.** It is a different fact from Saatja
    #: and the two are never merged: Koda answers a ministry, the Riigikogu or
    #: an EU institution, and which of them is not derivable from who wrote in.
    #: The column, the relation, the audit events, the `update_field` endpoint,
    #: the Teema rail's `Kellele` row, `Muuda teemat`, the submission workflow
    #: and every Matter already carrying one are all as they were. What is gone
    #: is the question on the capture screen.
    #: **No «Koja ettepanek või pöördumine» checkbox** (owner's decision of
    #: 2026-10-12, docs/adr/0151 amendment). It asked again what `Õigusakt`
    #: already asks: choosing the instrument «Koja ettepanek või pöördumine» is
    #: what makes the new Teema a Chamber initiative (`Matter.track` «Koja
    #: algatus», `initiative_on_create`), and `clean` sets `Saabus` aside for
    #: it — `Arvamuse tähtaeg` stays, optional (amendment of 2026-10-13). A
    #: forged `koda_initiative=on` binds to nothing.
    received_date = EstonianDateField(
        label="Saabus",
        required=False,
        widget=DATE_WIDGET,
        # Today, because that is when nearly everything arrives. `initial` only
        # ever fills an *unbound* form, so a POSTed value always wins and
        # nothing here can overwrite what somebody typed (brief 18).
        initial=timezone.localdate,
    )
    #: Deliberately no `initial`, unlike Saabus directly above it.
    #:
    #: The two dates are not the same kind of fact. Saabus is an *observation* —
    #: the day the file arrived — and nearly everything arrives on the day it is
    #: entered, so today is a useful capture default and a wrong one is
    #: harmless. `Arvamuse tähtaeg` is a *commitment*, usually somebody else's:
    #: the day Koda's opinion is due. Defaulting it to today invents a
    #: commitment nobody stated, and since the field became work
    #: (app/matters/work_items.py) the invention is no longer inert — a Matter
    #: created and left alone would be due on its creation day and overdue the
    #: next morning, on every deadline surface in the product.
    #:
    #: The edit form and `IncomingIntakeForm` already read it this way
    #: (Teema QA §5.2); this is that decision applied to the one form that had
    #: been missed.
    #:
    #: **And it is the one date `Uus teema` asks for.** There were three. Two of
    #: them asked the same question under two names: this field, beside `Saabus`
    #: in the file row, and a second box at the bottom of the page labelled
    #: `Koostan arvamuse` whose job was to establish the opinion-preparation step
    #: (`InitialOpinionActionForm`, retired). A lawyer filing a consultation has
    #: one date in front of them and was asked for it twice, in two places, by two
    #: forms — which is the double entry this product exists to remove, appearing
    #: inside the product (docs/adr/0094 §5).
    #:
    #: So this field moved to the bottom of the form, where it is the last
    #: question asked, and a date entered here did both things: it recorded the
    #: obligation on `Matter.response_deadline`, and it established the
    #: canonical `Koostan arvamuse` step through
    #: `establish_opinion_preparation_action`.
    #:
    #: **Since docs/adr/0133 §8 it does the first only.** The deadline is a
    #: long-term obligation, not the current task: a new Teema gets the faint
    #: standard `Tööplaan` instead of a step from this date, so a deadline
    #: three months away no longer occupies `PRAEGUNE TEGEVUS` while the real
    #: work before it happens. Steps written before that are untouched.
    #:
    #: **Still no `initial`.** A blank box records no obligation: an undated
    #: commitment is not the answer (docs/adr/0078 §2, docs/adr/0091 §1.2).
    response_deadline = EstonianDateField(
        label="Arvamuse tähtaeg",
        required=False,
        widget=DATE_WIDGET,
    )
    #: The three controls the `Valdkonnad` block is made of, defined once for
    #: both forms that draw it — the shape `Õigusakt` already had. What made
    #: them one definition is that the block is one shared partial now, and two
    #: declarations of one control are what let the two pages drift apart in the
    #: first place (docs/adr/0096 §1).
    policy_areas = policy_areas_field()
    policy_area_other_selected = policy_area_other_selected_field()
    policy_area_other = policy_area_other_field()
    #: `Nähtavus` is deliberately absent from this form.
    #:
    #: Restricting a Matter is a rare, deliberate act, and putting it on the
    #: creation screen made it a field to skim past. The model, the enum, the
    #: authorization and every existing restricted record are untouched; what is
    #: gone is the control. New Matters are NORMAL, decided server-side rather
    #: than inferred from a field somebody could omit (brief 21).
    #:
    #: **«Märgi saadetud Koja arvamuseks» — the already-sent Chamber proposal,
    #: recorded in the same save** (owner's decision of 2026-10-12, docs/adr/0151
    #: amendment). Offered by the page only for `Õigusakt` «Koja ettepanek või
    #: pöördumine» with at least one file in `Failid`; ticked, the whole file
    #: package is one sent `Koja ettepanek või pöördumine` through the canonical
    #: send (`workspace.record_sent_proposal_on_new_matter`). Unticked — the
    #: default — the files are ordinary documents and nothing is sent.
    #:
    #: Only what a real send needs: the day it went (`Saadetud`, today's
    #: Europe/Tallinn date until corrected — the person has just said it went,
    #: so today is a statement they can see and change, never a guess made
    #: behind them) and who it went to (`Adressaat`, the same organisation
    #: picker and resolution `+ Koja arvamus` uses, with **no default from
    #: `Saatja`**: the sender of a file and the addressee of a proposal are two
    #: facts). `required=False` on each and the refusals in `clean`, so a box
    #: nobody was offered never says «See lahter on nõutav.».
    koda_sent = forms.BooleanField(
        label="Märgi saadetud Koja arvamuseks",
        required=False,
        widget=forms.CheckboxInput(attrs={"data-sent-fast-toggle": "true"}),
    )
    sent_on = EstonianDateField(
        label="Saadetud",
        required=False,
        widget=EstonianDateInput(),
        initial=timezone.localdate,
    )
    sent_recipients = forms.ModelMultipleChoiceField(
        label="Adressaat",
        queryset=Organisation.objects.none(),
        required=False,
        widget=OrganisationCheckboxSelect(attrs={"class": "chip__input"}),
    )
    sent_recipient_name = _typed_organisation_field("Uus adressaat")
    sent_recipients_split: int | None = None
    #: «Kuupäevad on õiged, salvesta siiski» — drawn only beside the warning
    #: that `Arvamuse tähtaeg` precedes `Saabus` (docs/adr/0166 §4).
    kinnita_kuupaevad = forms.BooleanField(label=CONFIRM_LABEL, required=False)
    #: Set by `clean` when the date pair needs the confirmation, for the page.
    date_order_warning = False

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}

        # **The person filing is the Vastutaja unless they chose somebody**,
        # on the POST as well as on the GET (docs/adr/0150 §1, amended
        # 2026-10-14 by docs/adr/0166 §3). The page offers no «Määramata» chip,
        # so a save naming nobody did not come from it; a crafted POST used to
        # file an unowned Teema (QA D-UUS). Same eligibility as the GET default.
        if cleaned.get("owner") is None and not self.errors.get("owner"):
            creator = creator_if_nameable(self, self.viewer)
            if creator is not None:
                cleaned["owner"] = creator

        # The union of the two sender controls, by the rule all three sender
        # forms share (`OrganisationPickerChoicesMixin.clean_senders`).
        self.clean_senders(cleaned)

        clean_policy_area_answer(self, cleaned)
        clean_legal_instrument_answer(self, cleaned)

        # **`Õigusakt` «Koja ettepanek või pöördumine» is a Chamber initiative**
        # (docs/adr/0151, amendment of 2026-10-12): derived here, once, and
        # handed to the view as `koda_initiative` — the stored fact is still
        # `Matter.track` «Koja algatus» and nothing else.
        # `Menetlusliik` is asked again (docs/adr/0254): the instrument still
        # makes the Teema `Koja algatus`, and a lawyer may answer it directly.
        names_proposal = initiative_on_create(cleaned.get("legal_instruments"))
        cleaned["track"] = resolve_track(
            chosen=cleaned.get("track") or "",
            initiative_rule=True if names_proposal else None,
        )
        initiative = cleaned["track"] == Track.KODA_INITIATIVE
        cleaned["koda_initiative"] = initiative

        # **A Chamber initiative records no `Saabus`** (docs/adr/0151 §2). Not
        # refused: the box arrives pre-filled with today and is hidden the
        # moment the instrument is chosen, so the only honest reading of
        # whatever is still in it is «not applicable».
        #
        # **`Arvamuse tähtaeg` is kept** (owner's decision of 2026-10-13,
        # docs/adr/0151 amendment): it stays on the page, starts empty, and a
        # date the lawyer gives is the Teema's own deadline. Empty is no
        # deadline; nothing is derived from the creation day.
        if initiative:
            cleaned["received_date"] = None

        # `Arvamuse tähtaeg` before `Saabus`: warned once, saved when confirmed
        # (docs/adr/0166 §4). After the initiative rule above, which sets the
        # received date aside and with it the comparison.
        if deadline_precedes_received(
            received=cleaned.get("received_date"), deadline=cleaned.get("response_deadline")
        ) and not cleaned.get("kinnita_kuupaevad"):
            self.date_order_warning = True
            self.add_error("response_deadline", DEADLINE_BEFORE_RECEIVED)
        clean_date_sanity(self, cleaned)

        clean_sent_proposal(self, cleaned, initiative=initiative)
        return cleaned

    def clean_title(self) -> str:
        """Direction and zero-width controls removed (live user test L-191)."""
        value = clean_title_text(self.cleaned_data.get("title") or "")
        if not value:
            raise forms.ValidationError("See lahter on nõutav.")
        return value

    def clean_sent_recipient_name(self) -> str:
        """Collapse the typed name. Resolve nothing, create nothing — the
        save's own transaction does, through `resolve_addressee`."""
        return clean_typed_organisation_name(self.cleaned_data.get("sent_recipient_name"))

    @property
    def sent_recipients_chip_choices(self) -> list[Any]:
        """The addressees offered on screen without being searched for."""
        offered = list(cast(Any, self)["sent_recipients"])
        split = self.sent_recipients_split
        return offered if split is None else offered[:split]

    @property
    def sent_recipients_tail_choices(self) -> list[Any]:
        """Every other institution, reachable through the search."""
        split = self.sent_recipients_split
        return [] if split is None else list(cast(Any, self)["sent_recipients"])[split:]

    @property
    def data_class(self) -> str:
        """Ordinary `Uus teema` creates real work. There is no other answer.

        There used to be a «Testandmed» checkbox here and this read it. Both are
        gone, and the removal is the point rather than a side effect: the field
        existed so that somebody generating demonstration records could mark
        them, and it was standing on the one page a lawyer uses every day, where
        the only thing it could do was be ticked by mistake.

        **A forged POST cannot bring it back.** This is a constant, not a hidden
        input and not a default that a stray `is_test_data=on` could override —
        the form has no such field to bind, so the parameter is simply not part
        of the request as far as this form is concerned, and the value written
        is the same either way. A test asserts exactly that (task §16).

        Nothing downstream changed. `Matter.data_class` still exists, the enum
        still has both values, the historical TEST records still carry theirs,
        REAL/TEST reporting filters still split on it and the purge tooling
        still finds them. What no longer exists is a way to *create* TEST work
        from the ordinary capture path — which is where synthetic fixtures and
        the seeding commands write it directly, as they always have
        (app/matters/services.py `set_matter_data_class`, docs/adr/0067).

        **The one exception: the department head and a verified administrator**
        (owner's decision of 2026-11-30, docs/adr/0241). The owner creates
        explicitly classified test records, so the form built with
        ``offer_test_data`` (`matter_create_views._may_create_test_data`) has a «Testandmed»
        box, unticked.
        Nobody else's form has the field, so the forged POST above still
        creates REAL work.
        """
        if "is_test_data" in self.fields and getattr(self, "cleaned_data", {}).get("is_test_data"):
            return MatterDataClass.TEST
        return MatterDataClass.REAL

    def __init__(
        self, *args: Any, viewer: Any = None, offer_test_data: bool = False, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self.viewer = viewer
        if offer_test_data:
            self.fields["is_test_data"] = forms.BooleanField(
                required=False,
                label="Testandmed",
                help_text="ei lähe päris aruandlusse ega statistikasse",
            )

        # Nothing reads the senders before validation any more. They were read
        # here so that Adressaat could be answered from them and its shortlist
        # ordered by them; `Uus teema` no longer asks the question, so the read,
        # the default and the hidden override marker went with it
        # (docs/adr/0090 §5).

        # New work, and only new work: this form has no existing owner to
        # preserve, so the population is the current department workers with no
        # union (app/accounts/selectors.py).
        set_choices(self, "owner", assignable_users())
        restrict_owner_to_self(self, viewer)
        default_owner_to_creator(self, viewer)
        set_choices(self, "stage", active_stages())

        # The explanations the Hetkeseis chips carry, read once. Handed to the
        # widget so each radio can point at its own, and exposed on the form so
        # the template can render the bubble the radio points at — one mapping,
        # two consumers, no sentence written twice
        # (app/workflow/selectors.py, Uus teema redesign §8).
        self.stage_help = stage_help_texts()
        cast(Any, self.fields["stage"].widget).descriptions = self.stage_help

        # Saatja: every organisation is a *valid* sender and only the ranked
        # shortlist is drawn as chips; the rest is the searchable tail, and the
        # recorded spellings ride on both halves. One call, shared with
        # `Muuda teemat` and `Saabunud`, reading the catalogue once (AUD-011).
        self.attach_sender_choices(viewer)

        set_choices(self, "policy_areas", selectable_policy_areas())
        # «Valdkond» is the shared field's own label since docs/adr/0131 §14,
        # so this page no longer sets it for itself (docs/adr/0130's amendment
        # of 2026-10-02 set it here first).
        # The active vocabulary, in the department's reviewed order. New work is
        # filed under what is offered today; the edit form is the one that also
        # has to accept what a Matter already carries.
        set_choices(self, "legal_instruments", selectable_legal_instrument_types())
        self.offer_legal_instruments(list(selectable_legal_instrument_types()))

        # «Adressaat» under «Märgi saadetud Koja arvamuseks»: the whole
        # catalogue validates, the shortlist is drawn, the rest is searched —
        # the same offer `+ Koja arvamus` makes (`KodaOpinionForm`), from the
        # reading Saatja has just made. Nothing is ticked for anybody.
        self.sent_recipients_split = offer_addressees(
            self, "sent_recipients", self.organisation_reading
        )


#: What the fast path is refused with, each on its own control.
SENT_PROPOSAL_NEEDS_THE_INSTRUMENT = (
    "Saadetud Koja arvamuseks saab märkida ainult õigusakti «Koja ettepanek või pöördumine» teema."
)
SENT_PROPOSAL_NEEDS_A_DAY = "Märgi, mil kuupäeval see välja saadeti."
SENT_PROPOSAL_NEEDS_AN_ADDRESSEE = "Vali vähemalt üks adressaat."
SENT_PROPOSAL_CANNOT_CLOSE = (
    "Saadetud Koja arvamusega teemat ei saa luua lõpetava hetkeseisuga — selle "
    "järelkontroll jääks kohe pooleli. Vali teine hetkeseis."
)


def clean_sent_proposal(form: Any, cleaned: dict[str, Any], *, initiative: bool) -> None:
    """Settle «Märgi saadetud Koja arvamuseks» and the two answers it reveals.

    **Unticked, nothing of it survives**: the date, the addressees and a typed
    name are set aside, so a box the page hid can never send anything. Ticked,
    it is refused unless it can be a real send — the instrument is «Koja
    ettepanek või pöördumine», a day not in the future, at least one addressee
    — and a `Hetkeseis` that would close the new Teema is refused too, because
    the check this send schedules would end the moment it began. Whether there
    is a file is the view's to know (the staged, held and chosen files are not
    this form's), and the send itself refuses a package with none.
    """
    from app.submissions.services import SENT_DATE_IN_THE_FUTURE

    if not cleaned.get("koda_sent"):
        cleaned["koda_sent"] = False
        cleaned["sent_on"] = None
        cleaned["sent_recipients"] = []
        cleaned["sent_recipient_name"] = ""
        return
    if not initiative:
        form.add_error("koda_sent", SENT_PROPOSAL_NEEDS_THE_INSTRUMENT)
        return
    sent_on = cleaned.get("sent_on")
    if sent_on is None:
        if not form.errors.get("sent_on"):
            form.add_error("sent_on", SENT_PROPOSAL_NEEDS_A_DAY)
    elif sent_on > timezone.localdate():
        form.add_error("sent_on", SENT_DATE_IN_THE_FUTURE)
    if not cleaned.get("sent_recipients") and not (cleaned.get("sent_recipient_name") or ""):
        form.add_error("sent_recipients", SENT_PROPOSAL_NEEDS_AN_ADDRESSEE)
    stage = cleaned.get("stage")
    if stage is not None and getattr(stage, "key", None) in TERMINAL_STAGE_KEYS:
        form.add_error("stage", SENT_PROPOSAL_CANNOT_CLOSE)


def offer_addressees(form: Any, field_name: str, reading: Any) -> int | None:
    """Feed an addressee picker: validate against the catalogue, draw the
    shortlist, keep the rest searchable, carry the recorded spellings.

    Returns where the drawn chips end, or ``None`` when nothing ranks them and
    the whole catalogue is chips (`OrganisationChoices.shortlist_and_tail`).
    The offer `KodaOpinionForm` makes for `+ Koja arvamus`, for `Uus teema`'s
    sent proposal, which asks the same question of the same catalogue.
    """
    set_choices(form, field_name, Organisation.objects.order_by("name"))
    field = cast(Any, form.fields[field_name])
    shortlist, tail = reading.shortlist_and_tail()
    offered = [*shortlist, *tail]
    field.choices = [(organisation.pk, organisation.name) for organisation in offered]
    cast(Any, field.widget).alias_terms = reading.alias_terms
    return len(shortlist) if reading.ranked_for_a_reader else None


class AliasListField(forms.CharField):
    """«Tuntud ka kui»: one name per line in a box, a list of names in Python.

    The box shows the list the Teema holds, a line each; what comes back is
    normalised by the rule every writer shares (`app.matters.aliases`) and
    refused, in the page's words, past its caps.
    """

    def prepare_value(self, value: Any) -> Any:
        if isinstance(value, (list, tuple)):
            return "\n".join(str(item) for item in value)
        return value

    def to_python(self, value: Any) -> list[str]:  # type: ignore[override]
        from app.matters.aliases import split_alias_text

        if isinstance(value, (list, tuple)):
            value = "\n".join(str(item) for item in value)
        return split_alias_text(str(value or ""))

    def validate(self, value: Any) -> None:
        from app.matters.aliases import alias_problem

        problem = alias_problem(list(value or []))
        if problem is not None:
            raise forms.ValidationError(problem)

    def run_validators(self, value: Any) -> None:
        # The CharField length validators would measure the list, not a name.
        return


class MatterEditForm(
    PolicyAreaChoicesMixin, LegalInstrumentChoicesMixin, OrganisationPickerChoicesMixin, forms.Form
):
    """`Muuda teemat` — the whole record on one page.

    The redesign replaced the edit page with inline controls in the header and
    the rail, on the argument that changing an owner should not mean
    re-submitting every other value. That argument still holds for changing one
    field, and the inline controls stay.

    It does not hold for the case hands-on QA found: correcting a Matter that
    was filed wrongly. Then somebody is looking at five wrong facts at once, and
    clicking five separate controls in two different regions of the page — each
    with its own save, each re-rendering something — is not five small edits. It
    is one job the page refused to admit was one job. This form is that job:
    read the record, fix it, save once.

    **Only the fields a person may decide.** Deliberately absent: the Matter's
    reference and register identity, its origin, the imported source reference,
    every provenance and audit field, and the data class. Some of those are
    immutable facts about where the record came from; the rest have their own
    deliberate surface. A field is not editable here merely because the column
    exists (Teema QA §2.2).

    **Nothing here writes.** Each value goes to the named service that already
    owns it — `set_matter_title`, `set_brief_summary`, `assign_matter`,
    `set_policy_areas`, `set_organisations`, `set_matter_dates`, `set_tags` and
    the rest — so one page cannot become a second way to change a Matter that
    the audit trail does not know about (this module's opening rule).
    """

    #: Which version of the record this page was filled from, carried through
    #: the round trip so the save can refuse a copy that is behind
    #: (`matter_revision_token`). `required=False` for the reason every other
    #: revision field on this module gives: an absent token means «no opinion»
    #: — a form posted by a test or by an older cached page — and the guard
    #: treats it as such rather than as a conflict.
    revision = forms.CharField(required=False, widget=forms.HiddenInput())

    #: What the record held when this page was opened, signed: a save changes
    #: only what its person changed (`app.matters.edit_merge`, owner 22.12.2026).
    base = forms.CharField(required=False, widget=forms.HiddenInput())

    title = MatterTitleField(
        label="Pealkiri",
        widget=forms.TextInput(attrs={"class": "field__input field__input--prominent"}),
    )
    #: «Tuntud ka kui» — the Teema's popular names, one per line. Only here,
    #: never on `Uus teema`: the names are normally filled by an AI data step
    #: (`import_teema_aliases`), and this is where a person sees them and adds
    #: or removes one. A POST without the field leaves them as they are.
    aliases = AliasListField(
        label="Tuntud ka kui",
        required=False,
        widget=forms.Textarea(attrs={"class": "field__input", "rows": "3"}),
    )
    #: The master's own question, in the master's own words.
    #:
    #: One column, `Matter.brief_summary`, had two labels and two explanations:
    #: `Uus teema` asked «Millest teema räägib» with «Mida see eelnõu muudab ja
    #: keda puudutab?» in the box, and this page asked «Lühikokkuvõte» with a
    #: help line about what a teema means for affected companies. A person who
    #: learns one of them finds the other on the next screen and has to work out
    #: that they are the same box (docs/adr/0096 §1).
    brief_summary = forms.CharField(
        label="Millest teema räägib",
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "field__input field__input--prose",
                "rows": "3",
                "placeholder": "Mida see eelnõu muudab ja keda puudutab?",
            }
        ),
    )
    #: Chips, not selects — the same controls `Uus teema` uses, because the two
    #: pages are one job seen twice and were drifting apart as two designs
    #: (02-EKRAANID §C). The cardinality is unchanged: radios where the model
    #: holds one value, checkboxes where it holds several (ADR 0025, ADR 0032).
    #:
    #: `blank=True` on every `ModelChoiceField` rendered as radios, because
    #: Django drops the empty choice for one unless it is set — and an edit page
    #: whose «Määramata» chip is missing is a page that cannot take a value
    #: *off* a record, which is the whole reason somebody opens it.
    owner = UserChoiceField(
        label="Vastutaja",
        queryset=User.objects.none(),
        required=False,
        empty_label="Määramata",
        blank=True,
        widget=forms.RadioSelect(attrs={"class": "chip__input"}),
    )
    stage = forms.ModelChoiceField(
        label="Hetkeseis",
        queryset=StageVocabulary.objects.none(),
        required=False,
        empty_label="Määramata",
        blank=True,
        widget=StageRadioSelect(attrs={"class": "chip__input"}),
    )
    #: `Sulge teema ja lõpeta ka järelkontroll`, drawn after a refused closure (docs/adr/0146 §8).
    confirm_follow_up_closure = follow_up_closure_field()
    #: `Menetlusliik`, asked again here as on `Uus teema` (owner's decision of
    #: 2026-12-11, docs/adr/0254, superseding docs/adr/0097 §3 on this point).
    #: The reasoning below is the record of why it had been taken off.
    track = track_field()
    #:
    #:
    #: `Uus teema` is the master and `Uus teema` never asked it, so this page
    #: asking it was the drift itself: a lawyer files a Teema without ever
    #: meeting the question and then finds it waiting on the correction screen,
    #: where the only thing it can be is answered by somebody guessing. The
    #: distinction it draws — which procedural track a file runs on — is one the
    #: register's own importers state from the source, not one a person
    #: reconstructs from memory months later (docs/adr/0097 §3).
    #:
    #: **The field is gone, not hidden**, so a crafted `track=` in a POST to
    #: `matters:matter_edit` binds to nothing. `Matter.track`, `Track`,
    #: `change_track` and `MATTER_TRACK_CHANGED` are untouched and every stored
    #: value survives every save of this form: the view does not pass the
    #: field, so the service is never called and the column is never written.
    #: The same control `Uus teema` carries, because a canonical Matter fact
    #: that could only be answered at creation time would be a fact nobody could
    #: correct — and the two pages are one job seen twice (task §18).
    legal_instruments = legal_instruments_field()
    legal_instrument_other = legal_instrument_other_field()
    #: The same three controls `Uus teema` carries, from the same definitions —
    #: including `Muu`, which this page did not have.
    #:
    #: It answered `Muu valdkond` with an always-visible box instead, on the
    #: argument that a value hidden behind a chip is a value a reader cannot
    #: check. That argument was about a *menu*: while the vocabulary was folded
    #: away, the chip that reveals the box was folded away with it. The
    #: vocabulary is drawn at rest again on both pages, the chip renders ticked
    #: when this Matter holds a `Muu valdkond`, and the box renders open beside
    #: it — server-side, so it is visible with scripting off — so nothing is
    #: hidden and the two pages ask one question one way (docs/adr/0096 §2).
    policy_areas = policy_areas_field()
    policy_area_other_selected = policy_area_other_selected_field()
    policy_area_other = policy_area_other_field()
    #: `OrganisationCheckboxSelect`, not a plain one: the widget is what writes
    #: each institution's recorded spellings onto its own control, and without
    #: them «MKM» finds nothing on this page while finding the ministry on `Uus
    #: teema`. One control means one search behaviour (post-QA R2-12).
    #:
    #: **`Saatja`, not `Kellelt`.** One fact had two names: `Uus teema` asked
    #: for `Saatja` and this page and the Teema rail answered with `Kellelt`, so
    #: «kes selle meile saatis?» read as two questions on three screens. The
    #: field, the relation, the widget and the search are unchanged; the word
    #: is now the one word (docs/adr/0090 §6).
    source_organisations = forms.ModelMultipleChoiceField(
        label="Saatja",
        queryset=Organisation.objects.none(),
        required=False,
        widget=OrganisationCheckboxSelect(attrs={"class": "chip__input"}),
    )
    #: The rest of the catalogue, exactly as `Uus teema` splits it. Two fields
    #: rather than one because a checkbox group cannot be split without
    #: splitting the field; `clean` unions them back into one answer.
    source_organisations_other = forms.ModelMultipleChoiceField(
        label="Muu saatja",
        queryset=Organisation.objects.none(),
        required=False,
        widget=OrganisationCheckboxSelect(attrs={"class": "chip__input"}),
    )
    #: And Saatja's typed half, so correcting a Teema offers what filing one
    #: does. A person who learns one sender workflow must not find a different
    #: one on the next screen (§2E).
    sender_name = sender_name_field()
    #: `Kellele` is deliberately absent, for `Menetlusliik`'s reason and one of
    #: its own.
    #:
    #: `Uus teema` does not ask it either, and the Matter-level addressee had
    #: become the more confusing of the two: `Saatja` is who sent this file to
    #: Koda, and a lawyer reading `Kellele` beside it reasonably takes it to
    #: mean who Koda's opinion went to — which is a different fact, held on the
    #: `Submission`, and the one that actually matters when an opinion is sent
    #: (docs/adr/0097 §4).
    #:
    #: **This is about the ordinary Matter UI and nothing else.** `Koja
    #: arvamus` keeps its recipients: still first-class, still several, still
    #: defaulted from the Matter's `Saatja` and still saved without touching it.
    #: `Matter.addressee_organisation` keeps every stored value — the view
    #: passes no `addressee_organisation` to `set_organisations` at all, and
    #: that parameter's `_UNSET` default means «leave this alone» where `None`
    #: would have cleared a fact nobody was asked about.
    #: No `initial=timezone.localdate` on either date, unlike every other date
    #: box in the product. This form is always opened on a Matter that already
    #: exists and its `initial` dict carries that Matter's real values, so a
    #: field-level default would only ever apply where a date is genuinely
    #: empty — and there, pre-filling today would invent a fact nobody stated
    #: (Teema QA §5.2).
    #: **No «Koja ettepanek või pöördumine» checkbox here either** (owner's
    #: decision of 2026-10-12, docs/adr/0151 amendment). `Koja algatus` moves
    #: only with a change of `Õigusakt` to or from that instrument in the same
    #: save (`initiative_after_edit`); every other save leaves the track as it
    #: is, a historical initiative on another instrument included. `clean`
    #: refuses to establish an incoming date on the answer the save gives.
    received_date = EstonianDateField(label="Saabus", required=False, widget=DATE_WIDGET)
    response_deadline = EstonianDateField(
        label="Arvamuse tähtaeg", required=False, widget=DATE_WIDGET
    )
    #: `Sildid` is deliberately absent, and this is the field whose removal
    #: most needs saying out loud, because none of the data is going anywhere.
    #:
    #: It was edit-only metadata: `Uus teema` never asked for a tag, so the only
    #: way to put one on a Matter was to open the correction screen of a file
    #: that was already right. A vocabulary nobody is offered while filing is a
    #: vocabulary used by whoever happens to open the edit page, which is how a
    #: governed taxonomy turns into personal shorthand (docs/adr/0097 §2).
    #:
    #: **Nothing about tags is deleted.** `Tag`, `MatterTag`, `set_tags`,
    #: the audit event and every stored assignment are untouched
    #: (`TagAssignmentForm` itself went later, having no caller). What is gone
    #: is this page's claim to have an answer: the field does not exist, so a
    #: crafted `tags=` POST binds to nothing, the view calls no service, and a
    #: Matter carrying historical tags keeps every one of them through every
    #: save here.
    #: `Nähtavus` is deliberately absent from this form, as it is from
    #: `MatterCreateForm` and from `IncomingIntakeForm`.
    #:
    #: The ordinary lawyer-facing Teema product does not ask who may see a
    #: Matter. It is a rare, deliberate act that kept reappearing as a chip row
    #: beside `Sildid`, where the only thing it could do was be answered by
    #: mistake — and answering it wrongly is the one mistake on this page that
    #: takes a file away from a colleague rather than mis-describing it
    #: (docs/adr/0096 §3).
    #:
    #: **The field is gone, not hidden.** There is no control, no hidden input
    #: and no `clean_visibility`, so a crafted `visibility=RESTRICTED` in a POST
    #: to `matters:matter_edit` binds to nothing: the form never cleans it and
    #: the view has nothing to pass on. `Matter.visibility`, the enum, every
    #: stored restricted record, the child-visibility rules, the authorization
    #: filtering and `set_matter_visibility` itself are all untouched — what is
    #: gone is the business UI's way of writing it.

    def __init__(
        self,
        *args: Any,
        matter: Matter | None = None,
        viewer: Any = None,
        suggested_senders: Sequence[Organisation] = (),
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.matter = matter
        self.viewer = viewer

        # The current workers *plus* whoever this Matter already names.
        #
        # Exactly the shape `policy_areas` uses a few lines down, and for the
        # same reason: a Matter owned by a departed colleague must survive
        # having its title corrected. Narrowing this to the current workers
        # alone would make the unchanged owner an invalid choice, and the field
        # being optional that would not even fail loudly — it would clear an
        # owner nobody asked to remove (app/accounts/selectors.py).
        set_choices(self, "owner", assignable_including(matter.owner if matter else None))
        # Without `work.assign` the Vastutaja is shown and kept, never changed:
        # a disabled field ignores what the POST says and keeps the owner the
        # Matter already has (docs/adr/0145 §3). `assign_matter` refuses the
        # change as well, for any route that reaches it some other way.
        from app.core.authorization import may_assign_work

        if viewer is not None and getattr(viewer, "pk", None) is not None:
            if not may_assign_work(viewer):
                self.fields["owner"].disabled = True
                self.initial["owner"] = matter.owner_id if matter else None

        # The offered vocabulary *plus* the stage this Matter already holds —
        # the shape `owner` uses one line up and `policy_areas` uses below, for
        # the same reason. `Hetkeseis` is optional, so narrowing this to the
        # active rows would not even fail loudly on a Matter left holding a
        # retired stage: the unchanged value would simply be refused, and a
        # title correction would clear a stage nobody asked to remove
        # (app/workflow/selectors.py, docs/adr/0032 §Amendment).
        offered_stages = stages_including_held(matter)
        set_choices(self, "stage", offered_stages)

        # The same per-stage explanations `Uus teema` shows, on the same
        # control. One mapping, two forms: a sentence written twice is a
        # sentence that stops matching (app/workflow/selectors.py).
        #
        # Read over the *offered* list rather than the active one, so the
        # retired chip below keeps the department's sentence about it.
        self.stage_help = stage_help_texts(offered_stages)
        cast(Any, self.fields["stage"].widget).descriptions = self.stage_help

        # **A closed file's stage is stated, not offered** (RULE-03). It stays in
        # the period it was closed in until `Ava uuesti`, so the page shows it
        # read-only and posts it back unchanged — the one value the service
        # accepts on a closed Matter. The field stays bound rather than
        # `disabled`: a crafted or stale stage must reach the service and refuse
        # the whole save, not be dropped while the title beside it is written.
        from app.matters.services import CLOSED_MATTER_STAGE_REFUSAL

        self.stage_held = matter is not None and not matter.is_open
        self.stage_held_note = CLOSED_MATTER_STAGE_REFUSAL

        # Saatja, fed exactly as `Uus teema` and `Saabunud` feed it: the whole
        # catalogue validates, the ranked shortlist is the chips, the rest is
        # the searchable tail, and «MKM» finds the same ministry on all three
        # pages (`attach_sender_choices`, AUD-011). Plus, always, whatever this
        # Matter already names — an edit page that hides the current value in
        # the tail is an edit page that looks like it cleared it — and whatever
        # the document analysis proposes, so a pre-filled tick is a visible
        # chip rather than one lost in the tail (app/matters/intake_suggestions).
        current_senders = list(matter.source_organisations.all()) if matter else []
        self.attach_sender_choices(viewer, extra=(*current_senders, *suggested_senders))

        # Validation accepts the whole vocabulary; only the *offered* list is
        # narrowed. A Matter filed years ago under a since-retired area keeps
        # it, and correcting this Matter's title must not silently drop its
        # filing — which is exactly what a queryset limited to the current 23
        # would do on save (Teema redesign §7.2).
        set_choices(self, "policy_areas", PolicyArea.objects.all())
        offered = list(offered_policy_areas())
        if matter is not None:
            known = {area.pk for area in offered}
            offered += [area for area in matter.policy_areas.all() if area.pk not in known]
        areas = cast(Any, self.fields["policy_areas"])
        areas.choices = [(area.pk, area.name_et) for area in offered]

        # Õigusakt, the same way and for the same reason: validation accepts the
        # whole vocabulary so a Matter carrying a since-retired type does not
        # lose it to an unrelated correction, and the *offered* list is the
        # active one plus whatever this Matter already holds.
        set_choices(self, "legal_instruments", LegalInstrumentType.objects.all())
        instruments = list(selectable_legal_instrument_types())
        if matter is not None:
            held = list(matter.legal_instruments.all())
            seen = {item.pk for item in instruments}
            instruments += [item for item in held if item.pk not in seen]
            # **A Matter that already holds several keeps them** until somebody
            # chooses one (docs/adr/0070, amendment of 2026-10-09). They are
            # offered back as one choice, «Jäta alles», which the page arrives
            # with — so a save about anything else posts it and moves nothing.
            if len(held) > 1:
                cast(Any, self.fields["legal_instruments"]).held = held
        self.offer_legal_instruments(instruments)
        #: The retired areas this Matter carries. The template says so rather
        #: than showing a ticked box that looks like every other one.
        self.retired_area_ids = {
            area.pk for area in offered if not getattr(area, "is_active", True)
        }
        #: And the same for `Hetkeseis`, which is one value rather than a set.
        #: A retired stage is offered back — that is the whole point — but it is
        #: not an ordinary chip, and a control that presented it as one would be
        #: inviting a second Matter's worth of new work into a stage the
        #: department has stopped using.
        #:
        #: Read off the Matter rather than by filtering the offered list, which
        #: would be a second query over the same eleven rows: `stages_including`
        #: adds exactly one row to the active vocabulary, so the only stage that
        #: can be retired *and* offered here is the one this Matter holds.
        #: A set of at most one, because that is the shape the template's `in`
        #: test takes for the areas beside it.
        held_stage = matter.stage if matter else None
        self.retired_stage_ids = (
            {held_stage.pk} if held_stage is not None and not held_stage.is_active else set()
        )

        # **What Lovable owns is shown and kept, never changed**, on a
        # synchronised Teema (audit 2026-11-11 TL-01): disabled, so the POST
        # cannot move it and the save writes the value the Teema holds — the
        # shape `owner` takes above without `work.assign`. The services refuse
        # a change anyway (`app.matters.source_ownership`).
        from app.matters.source_ownership import NOT_OWNED, ownership

        own = ownership(matter) if matter is not None else NOT_OWNED
        self.source_owned = own.active
        #: Per guard key: what is locked now — a field under an open hold is not.
        self.source_locked = own.locked
        if own.active and matter is not None:
            current = edit_initial(matter)
            for name, key in SOURCE_OWNED_EDIT_FIELDS.items():
                if own.locks(key):
                    self.fields[name].disabled = True
                    self.initial[name] = current[name]

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        # A POST that does not carry «Tuntud ka kui» at all — a page opened
        # before the box existed, a test — says nothing about the names, and
        # the save leaves them alone; only a posted empty box clears them.
        if "aliases" in cleaned and "aliases" not in self.data:
            cleaned["aliases"] = None
        # The sender union, by the rule all three sender forms share.
        self.clean_senders(cleaned)
        # One rule about what `Muu` means, shared with `Uus teema`, on both
        # classifications. A rule that is true on the page somebody files from
        # and false on the page they correct from is a rule people learn twice.
        clean_policy_area_answer(self, cleaned)
        clean_legal_instrument_answer(self, cleaned)
        matter = getattr(self, "matter", None)
        if matter is not None:
            held = list(matter.legal_instruments.all())
            chosen = list(cleaned.get("legal_instruments") or [])
            was, now = names_koda_proposal(held), names_koda_proposal(chosen)
            # The instrument moves `Koja algatus` only when it changed to or
            # from «Koja ettepanek või pöördumine» in this save; otherwise the
            # `Menetlusliik` chip is the answer (docs/adr/0254 §2).
            rule = True if now and not was else (False if was and not now else None)
            if "track" in self.fields:
                # A POST without the field at all (a page opened before the
                # control existed) leaves the stored answer as it is; only a
                # posted «Määramata» clears it.
                chosen_track = (
                    cleaned.get("track") or "" if "track" in self.data else matter.track or ""
                )
                cleaned["track"] = resolve_track(chosen=chosen_track, initiative_rule=rule)
                cleaned["koda_initiative"] = cleaned["track"] == Track.KODA_INITIATIVE
            else:
                cleaned["koda_initiative"] = initiative_after_edit(
                    matter=matter, held=held, chosen=chosen
                )
        clean_initiative_dates(self, cleaned)
        # The checks `Uus teema` and the header editors make, here too (live
        # user test L-274): a future arrival, a deadline years away, and a
        # deadline before the arrival — the last a warning confirmed once.
        if matter is not None:
            clean_date_sanity(self, cleaned, matter=matter)
            moved = (cleaned.get("received_date"), cleaned.get("response_deadline")) != (
                matter.received_date,
                matter.response_deadline,
            )
            if (
                moved
                and deadline_precedes_received(
                    received=cleaned.get("received_date"),
                    deadline=cleaned.get("response_deadline"),
                )
                and not cleaned.get("kinnita_kuupaevad")
            ):
                self.date_order_warning = True
                self.add_error("response_deadline", DEADLINE_BEFORE_RECEIVED)
        return cleaned

    #: «Kuupäevad on õiged, salvesta siiski», as on `Uus teema` (docs/adr/0166 §4).
    kinnita_kuupaevad = forms.BooleanField(label=CONFIRM_LABEL, required=False)
    date_order_warning = False

    def clean_title(self) -> str:
        value = clean_title_text(self.cleaned_data.get("title") or "")
        if not value:
            raise forms.ValidationError("Teemal peab olema pealkiri.")
        return value


#: `MatterEditForm` fields Lovable owns on a synchronised Teema → their guard
#: key (audit 2026-11-11 TL-01, `source_ownership.POLICY_SURFACES`).
SOURCE_OWNED_EDIT_FIELDS = {
    "title": "title",
    "owner": "owner",
    "stage": "stage",
    "received_date": "received",
    "response_deadline": "opinion_deadline",
    "legal_instruments": "legal_act",
    "legal_instrument_other": "legal_act",
}


def held_legal_instruments_initial(matter: Matter) -> list[Any]:
    """What `Muuda teemat` arrives with for `Õigusakt`, in the field's own terms."""
    held = [item.pk for item in matter.legal_instruments.all()]
    return [HELD_LEGAL_INSTRUMENTS_VALUE] if len(held) > 1 else held


def edit_initial(matter: Matter) -> dict[str, Any]:
    """The Matter's current values, in the shape `MatterEditForm` reads."""
    from app.matters.services import matter_revision_token

    return {
        "revision": matter_revision_token(matter),
        "title": matter.title,
        "aliases": list(matter.aliases or []),
        "brief_summary": matter.brief_summary,
        "owner": matter.owner_id,
        "track": matter.track or "",
        "stage": matter.stage_id,
        "policy_areas": [area.pk for area in matter.policy_areas.all()],
        # The chip renders ticked whenever this Matter holds a free-text area,
        # which is what makes the box beside it render open on arrival. Derived
        # from the text rather than stored: `Muu` is not a column, it is the
        # statement that `policy_area_other` is answered (docs/adr/0096 §2).
        "policy_area_other_selected": bool(matter.policy_area_other),
        "policy_area_other": matter.policy_area_other,
        # One instrument as itself; several — a Matter filed before the
        # one-instrument rule, or imported holding several — as «Jäta alles»,
        # the choice that keeps them (docs/adr/0070, amendment of 2026-10-09).
        "legal_instruments": held_legal_instruments_initial(matter),
        "legal_instrument_other": matter.legal_instrument_other,
        "source_organisations": [
            organisation.pk for organisation in matter.source_organisations.all()
        ],
        "received_date": matter.received_date,
        "response_deadline": matter.response_deadline,
    }


def clean_initiative_dates(form: Any, cleaned: dict[str, Any]) -> None:
    """`Muuda teemat`: a Chamber initiative is never *given* a `Saabus`.

    A date the Teema already holds stays — kept, moved or cleared through the
    ordinary audited correction — because marking a Teema as an initiative is
    not a reason to erase what was recorded about it (docs/adr/0151 §2). What
    is refused is establishing one where there is none, on the box that holds
    it, with the same sentence the services say.

    `Arvamuse tähtaeg` is not refused: since the amendment of 2026-10-13 an
    initiative may be given one, and it is corrected like any other.
    """
    from app.matters.initiative import INITIATIVE_HAS_NO_RECEIVED_DATE

    matter = getattr(form, "matter", None)
    if matter is None or not cleaned.get("koda_initiative"):
        return
    if cleaned.get("received_date") and matter.received_date is None:
        form.add_error("received_date", INITIATIVE_HAS_NO_RECEIVED_DATE)


#: The «Muu» boxes, and the answer each is half of (`app.matters.edit_merge.ANSWERS`).
OTHER_BOX_OF = {
    "policy_area_other": "policy_areas",
    "legal_instrument_other": "legal_instruments",
}


def matter_edit_conflict_changes(
    *, current: Matter, submitted: dict[str, Any], only: Collection[str] | None = None
) -> list[dict[str, str]]:
    """What moved under a refused `Muuda teemat`, in the page's own words.

    A conflict somebody cannot see the other side of is a conflict they cannot
    resolve. The refusal keeps every value this person typed — that is the
    whole point of refusing rather than overwriting — but a page still showing
    `Vastutaja: Sandra` after a colleague set it to Martin invites exactly one
    action, and it is the silent revert the guard exists to stop. So the
    refusal states the difference.

    **Compared, never guessed.** This reads the record as it now stands against
    the values this POST is actually carrying, both in the shape `edit_initial`
    produces, and reports only where they differ. It does not try to work out
    which of them the person meant to change — nothing here has that
    information, and a merge built on assuming it would be a quieter version of
    the same defect.

    Fields the form does not carry are not compared, because a page cannot be
    stale about something it never held.

    ``only`` — the answers both people changed, where the page said what it was
    opened on (`app.matters.edit_merge`): nothing else is a decision to make.
    """
    labels = {
        "title": "Pealkiri",
        "aliases": "Tuntud ka kui",
        "brief_summary": "Lühikokkuvõte",
        "owner": "Vastutaja",
        "track": "Menetlusliik",
        "stage": "Hetkeseis",
        "received_date": "Saabus",
        "response_deadline": "Arvamuse tähtaeg",
        "policy_areas": "Valdkond",
        "policy_area_other": "Valdkond — muu",
        "legal_instruments": "Õigusakt",
        "legal_instrument_other": "Õigusakt — muu",
        "source_organisations": "Saatja",
    }
    names = {
        "aliases": lambda value: ", ".join(value or []) or "—",
        "owner": lambda value: _display_owner(current, value),
        "stage": lambda value: _display_stage(value),
        "track": lambda value: Track(value).label if value else "Määramata",
        "policy_areas": lambda value: _display_many(PolicyArea, value),
        "legal_instruments": lambda value: _display_many(LegalInstrumentType, value),
        "source_organisations": lambda value: _display_many(Organisation, value),
    }
    stored = edit_initial(current)
    # The instruments as the record holds them, not as the page offers them:
    # `submitted` is cleaned data, where «Jäta alles» has already become the
    # held set, so the comparison is set against set.
    stored["legal_instruments"] = [item.pk for item in current.legal_instruments.all()]
    changes: list[dict[str, str]] = []
    for field, label in labels.items():
        if (field == "track") if only is None else (OTHER_BOX_OF.get(field, field) not in only):
            continue
        mine = submitted.get(field)
        if field == "aliases" and mine is None:
            # A POST without the box says nothing about the names.
            continue
        theirs = stored.get(field)
        if _comparable(mine) == _comparable(theirs):
            continue
        render = names.get(field, _display_scalar)
        shown_theirs, shown_mine = render(theirs), render(mine)
        # QA-03 / R6-02: two values a reader cannot tell apart are not a
        # difference to decide — «Keskkond» against «Keskkond» was listed.
        if shown_theirs == shown_mine:
            continue
        changes.append({"label": label, "current": shown_theirs, "submitted": shown_mine})
    return changes


def _comparable(value: Any) -> Any:
    """One shape for «the same answer», across a pk, a model and a list of them."""
    if value is None or value == "" or value is False:
        return None
    # A cleaned multiple choice is a QuerySet, not a list (QA-03 / R6-02): it
    # compared as its repr and every unchanged Valdkond read as changed.
    if isinstance(value, (list, tuple, set)) or hasattr(value, "model"):
        found = frozenset(str(getattr(item, "pk", item)) for item in value)
        return found or None
    if isinstance(value, str):
        text = value.replace("\r\n", "\n").strip()
        return text or None
    return str(getattr(value, "pk", value))


def _display_scalar(value: Any) -> str:
    if value is None or value == "":
        return "—"
    return str(value)


def _display_owner(matter: Matter, value: Any) -> str:
    from app.accounts.models import User

    if not value:
        return "Määramata"
    person = User.objects.filter(pk=getattr(value, "pk", value)).first()
    return person.get_short_name() if person else "—"


def _display_stage(value: Any) -> str:
    from app.workflow.models import StageVocabulary

    if not value:
        return "Määramata"
    found = StageVocabulary.objects.filter(pk=getattr(value, "pk", value)).first()
    return found.label_et if found else "—"


def _display_many(model: Any, value: Any) -> str:
    if not value:
        return "—"
    pks = [getattr(item, "pk", item) for item in value]
    rows = model.objects.filter(pk__in=pks)
    # One helper for three vocabularies that spell their display name three
    # ways: `PolicyArea.name_et`, `LegalInstrumentType.label_et` and
    # `Organisation.name`. Asking each row rather than each model keeps the
    # caller from having to know which is which.
    names = sorted(
        str(
            getattr(row, "name_et", None)
            or getattr(row, "label_et", None)
            or getattr(row, "name", "")
        )
        for row in rows
    )
    return ", ".join(name for name in names if name) or "—"


def clean_next_step_sentence(
    form: forms.Form,
    cleaned: dict[str, Any],
    *,
    text_field: str,
    has_date: bool,
    required: bool = False,
) -> str:
    """The next-step rule the panels share, and nothing they do not (ENG-127).

    **A step is its sentence.** A date with no sentence is refused, and the
    refusal is put on the sentence, because somebody who chose a day did ask for
    a step and is told which half is missing (docs/adr/0106). The sentence
    without a day is a whole step and is never refused for that.

    ``required`` is the one legitimate difference, stated by the caller rather
    than copied into it: `NextActionForm` *is* the step, so a missing sentence is
    refused even with no date; the composer and `+ Märge` carry a step as an
    extra, so both boxes empty means «no step». Returns the stripped sentence.
    """
    text = (cleaned.get(text_field) or "").strip()
    if not text and (required or has_date):
        form.add_error(text_field, NEXT_STEP_NEEDS_SENTENCE)
    return text


class NextActionForm(forms.Form):
    """`Järgmiseks` and `Millal?`, and nothing else asked about the next step.

    Two questions, in the words a lawyer already uses: what they will do, and
    the day they will do it. There is no action kind and no date meaning on
    this form, because a next step recorded natively is always `DO` /
    `DEADLINE` / `EXACT` — the date means *the day this gets done*, which is
    exactly what that combination already says (ADR 0052 §3). Editing an
    existing step through `Muuda` keeps the kind and the date meaning that
    step already has (`as_service_kwargs`, ENG-021).

    **The classification left the contract, rather than hiding in the
    template.** `kind` and `date_semantics` are not fields, so a crafted POST
    naming `WAIT` or `EXPECTED_AROUND` arrives as an unknown key and changes
    nothing. Hiding two inputs while still reading them would have left the
    page teaching a vocabulary the workflow retired *and* the endpoint
    accepting it.

    `ActionKind` and `DateSemantics` keep every value they had. Historical and
    imported `WAIT` and `MONITOR` rows are untouched, the register's parser
    still records the pairs its sources name, and `Minu töö`, the register and
    the timeline still say which kind a step is. This form simply stopped
    asking a person to pick one (ADR 0052 §1).

    `use_required_attribute` is off, and that is not cosmetic. Setting a next
    action is optional — the view binds this form only when somebody wrote
    something — and with the HTML `required` attribute present a browser
    refuses to submit a form containing an invalid control, reports nothing,
    and the "Loo teema" button silently does nothing (Stage-2E.1 brief 26).

    The server-side requirement is unchanged in substance: a partly filled next
    action is still refused, and it is refused on the half that is empty.
    """

    use_required_attribute = False

    #: What happens next, in the lawyer's own words, stored exactly as typed.
    #:
    #: The label is the column's own name. It used to be "Mida järgmisena teed
    #: või ootad?", a question that existed to explain `Järgmiseks` to a reader
    #: who had never met it — and which carried the retired classification back
    #: into the UI through the word *ootad*. `Järgmiseks` over a concrete
    #: placeholder says the same thing without naming a mode nobody chooses any
    #: more (ADR 0052 §2).
    #:
    #: Optional at the field, refused in `clean`. Whether a next action was
    #: requested at all is a question about the whole block, and answering it
    #: field by field is how "See lahter on nõutav." ends up under a control
    #: nobody touched.
    text = marks_required(
        StepTextField(
            label="Järgmiseks",
            required=False,
            widget=forms.TextInput(
                attrs={
                    "class": "field__input uxcomp__next",
                    "placeholder": "Näiteks: Vaadata uus eelnõu versioon üle",
                }
            ),
        )
    )
    #: **The day the work will be done**, and nothing more subtle than that.
    #:
    #: No `initial` on the field. It used to default to today, on the reasoning
    #: that today is the answer nearly every time — but a blank new-Teema form
    #: silently holding today is a factual claim the person never made, and it
    #: turned "you forgot the date" into a date nobody chose (ADR 0052 §5).
    #: That still holds on Uus teema. On the Teema page's `+ Lisa tegevus` the
    #: owner reversed it (ADR 0052, addendum of 2026-10-28): a new step opens
    #: on today, *visibly* — `Täpne päev` chosen and `Täna` lit — and clearing
    #: the box still saves a step with no date. See `__init__`.
    #:
    #: There **is** a precision group behind it, added in this round.
    #:
    #: ADR 0052 §4 deleted one, on the reasoning that «a lawyer's own working
    #: day is a day». That is right about the common case, and `Täpne päev` is
    #: still the default with the quick spans untouched in front of it. It is
    #: wrong about the case that brought the control back: a step that genuinely
    #: belongs *in October* left the person choosing between inventing the 1st
    #: and leaving the field empty, and the 1st is a claim they never made
    #: (docs/adr/0079 §1).
    #:
    #: The field keeps its name. Four quick spans write into `target_date` by
    #: name, and renaming it to `next_date` for tidiness would unhook them in a
    #: way that still looked right on the page.
    target_date = EstonianDateField(label="Millal?", required=False, widget=DATE_WIDGET)
    #: Kept, and still not rendered on Uus teema.
    #:
    #: The step inherits the Vastutaja chosen a few rows up, which the view
    #: hands to the service as a default; naming the same colleague twice on one
    #: form is a question whose answer is already on the screen. Re-assigning a
    #: step to somebody else is a real thing that happens — on the Teema page,
    #: where the step and the person are both in front of you
    #: (app/workflow/services.py `set_next_action`, Uus teema redesign §6).
    #:
    #: The field stays, because a POST that names somebody explicitly must
    #: still win over the default, and because deleting it would move that rule
    #: out of the form and into the view.
    responsible = UserChoiceField(
        label="Kes selle eest vastutab?",
        queryset=User.objects.none(),
        required=False,
        widget=SELECT_WIDGET,
        help_text="Tühjaks jättes vastutab teema vastutaja.",
    )
    #: The open step `Muuda` was drawn beside, when it is `Muuda`.
    #:
    #: Hidden and optional. Present, it makes the save an *edit of that step*:
    #: the replacement keeps the step's `Tööplaan` relation, and a step that is
    #: no longer the open one refuses with nothing written — the stale-tab rule
    #: `Mida tegid?` has always kept (`workspace.change_current_action`,
    #: docs/adr/0133 §4). Absent — `+ Määra järgmine tegevus`, or a caller
    #: that never sent one — the save is new work, exactly as before.
    action_id = forms.UUIDField(required=False, widget=forms.HiddenInput())

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        #: The open step this save replaces, when there is one.
        #:
        #: Read for exactly one thing: whether it carries a precision this
        #: control cannot offer, so that editing its sentence does not rewrite
        #: *II poolaasta 2027* into a day (docs/adr/0079 §9). Uus teema passes
        #: nothing, because there is no step yet and no Matter either.
        self.current = kwargs.pop("current", None)
        #: Whether this host renders the `Täpsus` control.
        #:
        #: Default **off**, and the two Teema-page call sites turn it on. The
        #: rule is ADR 0052 §4's and it is why the retired group was deleted
        #: rather than hidden: a control the page does not have must not be
        #: reachable through a crafted POST either. Uus teema asks for a title,
        #: an owner and a first step on one screen and does not offer four
        #: precision chips inside that; adding the fields anyway would make
        #: `next-next_precision=MONTH` work on a form with no such control
        #: (docs/adr/0079 §1).
        self.periods = kwargs.pop("periods", False)
        super().__init__(*args, **kwargs)
        # No template renders this select — it is a field the POST may carry,
        # which is exactly why the population matters. A control hidden from the
        # page is not a control an endpoint refuses, and until this line the
        # endpoint accepted any signed-in account's identifier. New work only,
        # so no union: an existing step is superseded and replaced rather than
        # edited, and the person named on the replacement is a new assignment
        # (app/workflow/services.py `set_next_action_for_new_work`, ADR 0036).
        #
        # Leaving it blank still means *the Matter owner* — but only while that
        # owner is somebody the department still gives work to. The native
        # service refuses the rest rather than filing a new step in a departed
        # colleague's queue; the wording is in `responsible_for_new_work`, and
        # the reason it is enforced there rather than here is that the composer
        # reaches the same fallback without going through this form at all
        # (ADR 0036 §5).
        set_choices(self, "responsible", assignable_users())
        # The precision group, minus the date box: `target_date` above is the
        # exact-day control and keeps its name for the quick spans' sake.
        if self.periods:
            kept = kept_precision_choice(
                getattr(self.current, "target_date", None),
                getattr(self.current, "date_precision", "") or "",
            )
            self.precision_choices = precision_choices(kept)
            group = _precision_fields("next", date_label="Millal?", kept=kept)
            # The date box is `target_date` above, which keeps its name for the
            # quick spans' sake.
            del group["next_date"]
            self.fields.update(group)
            # **A new step opens on today** (ADR 0052, addendum of 2026-10-28):
            # `Täpne päev`, today's date in Europe/Tallinn, and so `Täna` lit
            # beside it (`quick_date_text`). Only on the Teema page's `+ Lisa
            # tegevus` — `periods` and no step being edited — and only on an
            # unbound render: an edit opens on the step's own date and
            # precision (`period_initial`), and a refused save shows what was
            # posted, an emptied box included. Nothing is decided on the
            # server: the default is a value in a box the person can see and
            # clear, and the POST is read exactly as before.
            if self.current is None and not self.is_bound:
                self.initial.setdefault("target_date", timezone.localdate())
                self.initial.setdefault("next_precision", DatePrecision.EXACT.value)
                # A Teema page left open overnight still opens the panel on
                # *today*: the box the server drew yesterday is renewed in
                # Tallinn time while it still holds what it was drawn with
                # (`data-today-default`, static/js/app.js — `+ Lisa · Muu`'s).
                self.fields["target_date"].widget.attrs["data-today-default"] = "true"

    @property
    def quick_date_text(self) -> str:
        """The date box's value as it is drawn, for the quick span that matches it.

        The chips carry the same spelling (`matter_page_support.quick_date_choices` writes
        `format_estonian_date`, which is what the widget renders), so the one
        whose value equals this is drawn pressed in the HTML itself — before
        any script runs, and with none (`period_composer.html`).
        """
        bound = self["target_date"]
        return str(bound.field.widget.format_value(bound.value()) or "")

    @property
    def precision_chips(self) -> list[dict[str, Any]]:
        """The `Täpsus` radios, as the template renders every other chip row."""
        return _precision_chips(self, "next_precision")

    def clean(self) -> dict[str, Any]:
        """`Järgmiseks` is required. `Millal?` is not (docs/adr/0106).

        **The sentence and the day are two facts.** A lawyer routinely knows
        «vaatan ministeeriumi vastuse üle» before knowing when, and this form
        refused that pair until docs/adr/0106 — so the only way to record the
        sentence was to type a day nobody had chosen. An invented day is a false
        statement, and the work queue then reports on it.

        The refusal that stays is the other direction: a date with no sentence,
        pinned **to the sentence**, because somebody who pressed `Homme` and
        then wrote nothing did ask for a next action and gets told which half is
        missing rather than getting a Teema with no step in it.

        A malformed period — `Kuu` chosen with a month nobody picked — is still
        refused, and `_period_anchor` has already put that error on the control
        it belongs to. What is no longer refused is the control being *left
        alone*, which is the person saying «I do not know yet».

        Nothing is defaulted, in either direction. An undated step is never
        quietly filed for today, and the precision travelling with a missing
        date is the field's own `EXACT` — a value nothing renders, because
        `display_date` answers `""` and `date_label` answers `""` on a `None`.
        """
        cleaned = super().clean() or {}
        text = clean_next_step_sentence(
            self, cleaned, text_field="text", has_date=False, required=True
        )
        if not text:
            return cleaned

        anchor, precision = self._chosen_period()
        if anchor is None:
            # Two different situations reach here and only one is a mistake.
            #
            # `self.errors` already carries something when the chosen precision
            # *was* answered and the answer was malformed — a `Kuu` with no month
            # picked, say — and that error is on the control it belongs to. The
            # remaining case is an untouched date control, which is now an
            # ordinary answer: no deadline recorded yet.
            return cleaned
        cleaned["next_anchor"] = anchor
        cleaned["next_precision_value"] = precision
        return cleaned

    def _chosen_period(self) -> tuple[date | None, str]:
        """The anchor and precision this save means, from what was chosen.

        Two answers, and the second one is the whole of docs/adr/0079 §9.

        **The «Muutmata» chip keeps the record's own values.** Nothing is
        recomputed and nothing was displayed: a step imported as *II poolaasta
        2027* has no `Poolaasta` control to read, so the honest way to keep it
        is to keep it — read the anchor off the record, not off a form that was
        never shown the period. Choosing one of the four offered chips instead
        replaces it, which is the only way it changes.

        The chip is only in `choices` when the record being replaced actually
        carries that precision, so this cannot be reached by a POST naming
        `HALF_YEAR` on a record that never had one.
        """
        if not self.periods:
            # A host with no `Täpsus` control states an exact day, which is what
            # this form always did (ADR 0052 §3).
            return self.cleaned_data.get("target_date"), DatePrecision.EXACT.value
        precision = self.cleaned_data.get("next_precision") or DatePrecision.EXACT.value
        if precision not in _OFFERED_PRECISIONS:
            kept = getattr(self.current, "target_date", None)
            return kept, precision
        anchor, _, precision = _period_anchor(self, "next", date_field="target_date")
        return anchor, precision

    def as_service_kwargs(self, *, default_responsible: Any = None) -> dict[str, Any]:
        """What ``set_next_action`` needs.

        The kind and the date meaning are never read from the POST. For **new
        work** they are the canonical compatibility values, `DO` / `DEADLINE`:
        on this surface the date is the day the work gets done, and a lawyer who
        has to remember to chase a ministry writes that as an action —
        «Kontrollida, kas ministeerium vastas» — rather than as a workflow
        classification (ADR 0052 §1, §3).

        **An edit keeps the step's own.** With a step open this form is
        `Muuda`, and `Muuda` changes what the step says or when — it does not
        re-classify it. Writing `DO` / `DEADLINE` here turned an imported
        «ootame ministeeriumi vastust» into a deadline on a typo fix, and a
        review date that had come round into a step `2 p` late on Osakond, in
        the register's «Üle aja» and on the red rail (ENG-021). So the replaced
        step's kind and date meaning travel with the edit exactly as its
        precision does, and for the same reason: an unrelated edit never
        coerces a value nobody touched (docs/adr/0079 §9). Whether choosing a
        *different date* in `Muuda` should nonetheless make a review into a
        plan is not settled by the ADRs; until it is, it does not
        (OWNER DECISION REQUIRED, ENG-021).

        ``self.current`` is the step this reader can see — the one `Muuda` was
        drawn beside. A step restricted below the Matter is not one they are
        editing, so a save that supersedes it is new work and stays `DO`.

        **The precision now comes from the person**, which is the half of §3
        docs/adr/0079 supersedes. The stored date is the anchor `bounds_for`
        computed — the first day of whatever period they named — and the
        precision travels with it so that nothing ever prints the anchor as a
        day somebody chose.

        ``default_responsible`` is for the one caller that has an owner the
        service cannot see yet: Uus teema chooses the Matter's owner on the same
        form as the next action, and the Matter does not exist when this is
        read. Everywhere else the service's own fallback to ``matter.owner``
        already does this, and passing nothing keeps that behaviour exactly.
        """
        replaced = self.current
        return {
            "text": self.cleaned_data["text"].strip()[:2000],
            "kind": replaced.kind if replaced is not None else ActionKind.DO,
            "date_semantics": (
                replaced.date_semantics if replaced is not None else DateSemantics.DEADLINE
            ),
            "target_date": self.cleaned_data.get("next_anchor"),
            "date_precision": self.cleaned_data.get("next_precision_value")
            or DatePrecision.EXACT.value,
            "responsible": self.cleaned_data.get("responsible") or default_responsible,
        }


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


#: The closure reasons the composer offers, in the order they are read.
#:
#: A subset of `Disposition`, chosen so that every option is a sentence
#: somebody would actually say about a finished file. `DUPLICATE` is deliberately
#: absent: merging two records is data management and belongs to whoever is
#: cleaning up, not to the lawyer finishing the work (Teema redesign §15.1).
#: What `Põhjus` offers when a Matter is closed with `Lõpeta teema`.
#:
#: **`SUPERSEDED` is deliberately absent, and no domain capability was removed
#: to achieve that.** `Jätkub teise teema all` is the one disposition whose
#: truth depends on a second record — the `Järglane` it continues under — and
#: the simplified closing flow does not ask for one. Offering it anyway would
#: mean posting a null successor: a closure asserting a continuation that names
#: nothing, which is worse than not offering the choice.
#:
#: `Matter.superseded_by`, `close_matter(successor=…)` and
#: `Disposition.SUPERSEDED` are all untouched and still enforce their invariant,
#: ready for the dedicated "work continues under another Matter" operation that
#: would ask the question properly (Teema closing redesign §3).
CLOSURE_CHOICES: tuple[tuple[str, str], ...] = tuple(
    # The list and why each absent reason is absent: `DIRECT_CLOSURE_DISPOSITIONS`.
    (value, CLOSURE_REASON_LABELS[value])
    for value in DIRECT_CLOSURE_DISPOSITIONS
)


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


#: The prefix the two `Kaasamine` forms carry their precision group under.
#:
#: One name, because the panel that creates a consultation and the form that
#: corrects one must read the same POST keys — a person who states *oktoober
#: 2026* in `+ Kaasamine` and then opens `Muuda` has to find the same control
#: holding the same answer.
#: **`Tagasisidet ootame kuni` has no default any more**, which is why nothing
#: here computes one.
#:
#: docs/adr/0086 §2 opened the box on today + 7 and this module held the seven.
#: docs/adr/0091 §2 empties the box: recording that Koda asked somebody something
#: is a completed act, and a pre-filled reply-by date turned every such act into a
#: managed wait with a work item and a second act to end it — work the application
#: was assigning rather than work a lawyer had taken on (lawyer feedback 11).
#:
#: The spans beside the box are unchanged and are where the week now lives:
#: `FEEDBACK_DEADLINE_SPANS` in `app/matters/matter_page_support.py` resolves `1 nädal`,
#: `2 nädalat` and `1 kuu` on the server in Europe/Tallinn, so asking for a wait
#: still costs one click. What went is the value nobody chose.


#: The prefix both `Väline seisukoht` forms carry their precision group under.
#:
#: One name, because the panel that records a position and the form that
#: corrects one must read the same POST keys — a person who states *oktoober
#: 2026* in `+ Väline seisukoht` and then opens `Muuda` has to find the same
#: control holding the same answer. `ENGAGEMENT_PREFIX` exists for the same
#: reason, and the two are deliberately different strings: both forms can be on
#: one page at once, and one prefix would be one POST key for two dates.
EXTERNAL_POSITION_PREFIX = "position"


def attach_external_position_precision(form: forms.Form, *, record: Any = None) -> None:
    """Give a `Väline seisukoht` form the shared `Täpsus` control, and its day box.

    `Seisukoha kuupäev` is a statement about *somebody else's* timetable, which
    is precisely the category docs/adr/0079 §11's exact-only list excludes — a
    ministry's paper remembered as «kevadel 2019» had an invented day or an
    empty field before this, and both are worse than the one the person has.

    **The existing composer, not a second one.** `_precision_fields` builds the
    group `+ Oluline tähtaeg`, `+ Jõustumine`, `+ Töövõit`, `Järgmine tegevus`
    and `+ Kaasamine` all carry, normalised through the same
    `app.workflow.dates.bounds_for` and rendered by the same
    `matters/partials/period_composer.html`. A quarter stated on a position is
    the same stored anchor as a quarter stated anywhere else, or the same period
    would sort into two places (Stage-2G brief 49, docs/adr/0079 §1).

    **The day box keeps the name `stated_on`**, exactly as the engagement's
    keeps `occurred_on` and `NextActionForm` keeps `target_date`: the view, the
    service and the tests read that name, and renaming a control for tidiness is
    how several things stop being wired up while still looking right.

    ``record`` is the position being corrected, when there is one. It earns the
    «Muutmata» chip of docs/adr/0079 §9 for a row carrying a precision the
    control does not otherwise offer — and, because the choices are built per
    instance, it is also what refuses a crafted `HALF_YEAR` on a record that
    never had one.
    """
    kept = kept_precision_choice(
        getattr(record, "stated_on", None),
        getattr(record, "stated_on_precision", "") or "",
    )
    form.precision_choices = precision_choices(kept)  # type: ignore[attr-defined]
    group = _precision_fields(EXTERNAL_POSITION_PREFIX, date_label="Seisukoha kuupäev", kept=kept)
    del group[f"{EXTERNAL_POSITION_PREFIX}_date"]
    form.fields.update(group)


def external_position_period(form: forms.Form) -> tuple[date | None, str]:
    """What a `Väline seisukoht` form's date control says: an anchor and a precision.

    The three answers `engagement_period` documents, for the same reasons: a
    period the person stated, **nothing at all** — which is «kuupäev teadmata»
    and is a fact the column has to be able to hold — or a period somebody began
    stating and did not finish, which `_period_anchor` has already refused on
    the control it belongs to.

    The precision returned beside a `None` anchor is always `EXACT`, which is
    what the column stores for a row with no date. Here the database says so as
    well (`matters_external_position_undated_is_exact`).
    """
    anchor, _end, precision = _period_anchor(form, EXTERNAL_POSITION_PREFIX, date_field="stated_on")
    if anchor is None:
        return None, DatePrecision.EXACT.value
    return anchor, precision


#: The prefix both `Menetluse areng` surfaces carry their precision group under.
#:
#: One name, because the panel that records a development and the form that
#: corrects one must read the same POST keys — a person who states *oktoober
#: 2026* in `+ Menetluse areng` and then opens `Muuda` has to find the same
#: control holding the same answer. Deliberately its own string: several of these
#: forms can be on one page at once, and a shared prefix would be one POST key
#: for two dates (`EXTERNAL_POSITION_PREFIX`, `ENGAGEMENT_PREFIX`).
DEVELOPMENT_PREFIX = "areng"


#: What `Etapp` reads on a correction when the stored phase is being cleared.
#:
#: «Määramata» would name a defect. This names an ordinary answer: the step is
#: recorded, it is readable, and nothing asks anybody to come back and fix it.
PHASE_UNSET_LABEL = "Etapp määramata"


def attach_phase_choices(form: forms.Form, *, phases: Any = None, keep: str = "") -> None:
    """Give a correction form the `Etapp` select for a stored phase, or no control.

    **Only a record that already stores a phase is offered one** (docs/adr/0105,
    amended 2026-09-27). A `Märge` is no longer filed under a phase when it is
    written, so an `Etapp` select on the correction of one that has none would be
    the question the owner removed, asked a second time — and it used to arrive
    pre-selected on the phase `Hetkeseis` proposed, so correcting the *title* of
    a new `Märge` would have placed it on a phase nobody chose. With no stored
    phase the field is removed, the view passes ``None``, and the column is left
    exactly as it is (`correct_procedural_development`).

    **The pattern's own phases and no others.** A `Määrus` is not offered
    `Riigikogus`, because a regulation is not adopted by Parliament and a select
    offering it invites somebody to record a phase the procedure does not have.

    **No pattern, no control.** A file whose `Õigusakt` and `Menetlusliik` choose
    no procedure has no vocabulary to answer from. The field is removed rather
    than rendered empty, so a crafted `process_phase=riigikogu` on such a Matter
    reaches a form that never cleaned it and is discarded
    (`app/matters/process_phases.py`).

    ``keep`` is the phase the record stores. It is offered even when the pattern
    no longer contains it — a file reclassified from `Seadus` to `Määrus` keeps a
    stored `Riigikogus` — because a select that silently dropped the stored value
    would turn the next correction of the title into a silent clearing of the
    phase. The correction form opens on it: the caller passes the same value as
    `initial`.
    """
    from app.matters.process_phases import phase_choices, phase_label

    if not keep or phases is None or getattr(phases, "pattern", None) is None:
        form.fields.pop("process_phase", None)
        return
    choices = [("", PHASE_UNSET_LABEL), *phase_choices(phases.pattern)]
    if keep not in {value for value, _label in choices}:
        label = phase_label(keep)
        if label:
            choices.append((keep, label))
    field = form.fields["process_phase"]
    field.choices = choices  # type: ignore[attr-defined]


def attach_development_precision(form: forms.Form, *, record: Any = None) -> None:
    """Give a `Menetluse areng` form the shared `Täpsus` control, and its day box.

    `Kuupäev` here is a statement about **somebody else's** timetable — when a
    ministry sent a draft, when a government sat — which is precisely the
    category docs/adr/0079 §11's exact-only list excludes. A step learned about
    from a third party and remembered as «oktoobris» had an invented day or an
    empty field before this, and both are worse than the one the person has.

    **The existing composer, not a second one.** `_precision_fields` builds the
    group `+ Oluline tähtaeg`, `+ Jõustumine`, `+ Töövõit`, `Järgmine tegevus`,
    `+ Kaasamine` and `+ Teiste arvamus` all carry, normalised through the same
    `app.workflow.dates.bounds_for` and rendered by the same
    `matters/partials/period_composer.html`.

    **The day box keeps the name `occurred_on`**, exactly as the engagement's
    does: the view, the service and the tests read that name, and renaming a
    control for tidiness is how several things stop being wired up while still
    looking right.

    ``record`` is the development being corrected, when there is one. It earns the
    «Muutmata» chip of docs/adr/0079 §9 for a row carrying a precision the control
    does not otherwise offer — and, because the choices are built per instance, it
    is also what refuses a crafted `HALF_YEAR` on a record that never had one.
    """
    kept = kept_precision_choice(
        getattr(record, "occurred_on", None),
        getattr(record, "occurred_on_precision", "") or "",
    )
    form.precision_choices = precision_choices(kept)  # type: ignore[attr-defined]
    group = _precision_fields(DEVELOPMENT_PREFIX, date_label="Kuupäev", kept=kept)
    del group[f"{DEVELOPMENT_PREFIX}_date"]
    form.fields.update(group)


def development_period(form: forms.Form) -> tuple[date | None, str]:
    """What a `Menetluse areng` form's date control says: an anchor and a precision.

    The three answers `engagement_period` documents, for the same reasons: a
    period the person stated, **nothing at all** — which is «kuupäev teadmata»
    and is the fact that made this record a record rather than an `Entry` — or a
    period somebody began stating and did not finish, which `_period_anchor` has
    already refused on the control it belongs to.

    The precision returned beside a `None` anchor is always `EXACT`, which is what
    the column stores for a row with no date, and what the database enforces
    (`matters_development_undated_is_exact`).
    """
    anchor, _end, precision = _period_anchor(form, DEVELOPMENT_PREFIX, date_field="occurred_on")
    if anchor is None:
        return None, DatePrecision.EXACT.value
    return anchor, precision


def development_period_initial(record: Any) -> dict[str, Any]:
    """One stored `Kuupäev`, as the boxes its composer reopens on.

    `period_initial` under this form's prefix. For an approximate record it fills
    the year and the month or quarter and deliberately leaves the day box empty,
    so the anchor never reaches a screen as `01.10.2026` (docs/adr/0079 §2, §3).
    """
    return period_initial(
        DEVELOPMENT_PREFIX,
        getattr(record, "occurred_on", None),
        getattr(record, "occurred_on_precision", "") or "",
        date_field="occurred_on",
    )


def external_position_period_initial(record: Any) -> dict[str, Any]:
    """One stored `Seisukoha kuupäev`, as the boxes its composer reopens on.

    `period_initial` under this form's prefix. For an approximate record it
    fills the year and the month or quarter and deliberately leaves the day box
    empty, so the anchor never reaches a screen as `01.10.2026`
    (docs/adr/0079 §2).

    An explicit ``stated_on=None`` underneath, exactly as
    `engagement_period_initial` carries one and for the same reason.
    `+ Väline seisukoht`'s day box declares ``initial=timezone.localdate``, and
    a record with no date at all makes `period_initial` return ``{}`` — so
    without this line a form that inherited that default would open an undated
    position showing today, one `Salvesta` away from being saved as a date the
    other organisation never gave. `ExternalPositionEditForm` declares its own
    field without the default, and this says so a second time rather than
    trusting two declarations to stay apart (docs/adr/0084 §2).
    """
    return {
        "stated_on": None,
        **period_initial(
            EXTERNAL_POSITION_PREFIX,
            getattr(record, "stated_on", None),
            getattr(record, "stated_on_precision", "") or DatePrecision.EXACT.value,
            date_field="stated_on",
        ),
    }


def attach_organisation_picker(
    form: forms.Form, *, viewer: Any, choices: OrganisationChoices | None = None
) -> None:
    """Point one single-answer organisation control at the shared catalogue.

    The compact `Väline seisukoht` panel asks the same question `Saatja` and
    `Adressaat` ask — *which institution?* — over the same one catalogue, so it
    is answered with the same control rather than a ninth way of naming a body
    (docs/adr/0063, docs/adr/0073). What this function does is exactly what
    `MatterCreateForm.__init__` does for `addressee_organisation`, and no more:

    * validation runs against the **whole** catalogue, because every institution
      is a valid answer and narrowing it to what is on screen would refuse a
      correct answer given through the search;
    * the *rendered* order is presentation — the bodies this reader's own
      Matters actually involve first, then the rest alphabetically — and it is
      scoped by `visible_to` inside `_usage_order`, so no restricted Matter
      can move a chip;
    * `organisation_split` is where the shortlist ends and the searchable tail
      begins, computed here because a template cannot slice on a primary key;
    * the recorded spellings go onto the widget, so «MKM» finds
      `Majandus- ja Kommunikatsiooniministeerium` through a recorded alias
      rather than through a similarity score.

    **No blank option**, unlike `Adressaat`. «Määramata» is a real answer to
    *who was this addressed to* and is not a real answer to *whose position is
    this*: a position with no author is an anonymous claim on a professional
    file, so the refusal is `EXTERNAL_POSITION_NEEDS_ORGANISATION` rather than a
    chip.

    A form with no viewer gets the plain catalogue and no split, which is the
    same fallback `MatterCreateForm` takes: no usage to rank by means no
    shortlist, and everything is a chip.
    """
    from app.organisations.models import Organisation

    # **The catalogue is read once**, and both halves are sliced out of that one
    # reading in Python — the same reading and the same slicing the sender
    # forms use (`OrganisationPickerChoicesMixin.attach_sender_choices`), so one
    # institution is offered in one order on every picker (AUD-011).
    #
    # ``choices`` hoists the reading one level further, to the *page*. A caller
    # rendering three of these controls — which the Teema page now does — reads
    # the catalogue, the ranking and the spellings once and hands the result to
    # each of them; a caller rendering one passes nothing and reads it here, as
    # every caller used to (`read_organisation_choices`, docs/adr/0091 §3.5,
    # `tests/test_teema_redesign.py` holds the page's query budget).
    reading = choices if choices is not None else read_organisation_choices(viewer)
    set_choices(form, "organisation", Organisation.objects.order_by("name"))
    field = cast(Any, form.fields["organisation"])

    shortlist, tail = reading.shortlist_and_tail()
    if not reading.ranked_for_a_reader:
        # No *viewer* means no usage to rank by, so there is no shortlist and no
        # long tail, and the template renders everything inline — the same
        # fallback `MatterCreateForm` takes. A split of zero would hide the whole
        # catalogue behind a disclosure that is not rendered either.
        form.organisation_offered = shortlist  # type: ignore[attr-defined]
        form.organisation_split = None  # type: ignore[attr-defined]
    else:
        form.organisation_offered = [*shortlist, *tail]  # type: ignore[attr-defined]
        form.organisation_split = len(shortlist)  # type: ignore[attr-defined]

    field.choices = [
        (organisation.pk, organisation.name)
        for organisation in cast(Any, form).organisation_offered
    ]
    cast(Any, field.widget).alias_terms = reading.alias_terms
    # Kept on the form, so a caller that rebuilds this control for the same page
    # — `step_launch.apply_open_request` opening `Lisa tagasiside` on a named
    # round — hands the page's one reading on rather than reading it again
    # (2026-10-17 audit, JPERF-001).
    form.organisation_choices = reading  # type: ignore[attr-defined]


#: `InitialOpinionActionForm` stood here, and `Arvamuse tähtaeg` is what became
#: of it.
#:
#: It was a second date box at the bottom of `Uus teema` labelled `Koostan
#: arvamuse`, with its own prefix and its own partial, whose job was to establish
#: the opinion-preparation step. The page also asked `Arvamuse tähtaeg` —
#: `MatterCreateForm.response_deadline`, eight rows further up — and the lawyers
#: read the two as one question asked twice. They are one question now: one box,
#: named `Arvamuse tähtaeg` because that is what the date is called everywhere
#: else in the product (docs/adr/0094 §5).
#:
#: Since docs/adr/0133 §8 that box records the obligation and nothing else: a
#: new Teema's first work comes from its faint `Tööplaan`, started when the
#: lawyer starts it. `establish_opinion_preparation_action` is untouched and no
#: longer called by `Uus teema`; every step it wrote stays exactly as it is.


class MatterFieldForm(forms.Form):
    """Inline edits from the Matter header.

    One small form per field rather than one large Edit Matter page: changing
    an owner should not mean re-submitting every other value on the record.
    """

    owner = UserChoiceField(queryset=User.objects.none(), required=False)
    stage = forms.ModelChoiceField(queryset=StageVocabulary.objects.none(), required=False)
    #: The header's `Sulge teema ja lõpeta ka järelkontroll` (docs/adr/0146 §8).
    confirm_follow_up_closure = follow_up_closure_field()
    # Plural, and a multiple field even though the surface it posts from is a
    # checkbox list: an inline edit of the sender set replaces the whole set, so
    # an empty POST is how somebody clears it rather than a validation error
    # (Agent-E brief 34).
    source_organisations = forms.ModelMultipleChoiceField(
        queryset=Organisation.objects.none(), required=False
    )
    #: `track` and `addressee_organisation` are deliberately absent beside
    #: `visibility`, one step further on for the same reason: the rail rows that
    #: posted to them are gone with the questions, so a field left here would be
    #: an accepted POST parameter behind a control nobody draws. `update_field`
    #: no longer names either, so neither address is a route at all
    #: (docs/adr/0097 §3, §4).
    #: Saatja's typed half on the rail's own editor, so the fourth place a
    #: sender can be set is not the one place a body cannot be named
    #: (docs/adr/0063, `resolve_source_organisations`).
    sender_name = sender_name_field()
    # Estonian-reading, like every other date box. These post from the header's
    # inline edits, which submitted ISO from a native control and now submit
    # `7.9.2026` from a text one; ISO stays accepted so nothing that already
    # posts it breaks (app/core/dates.py).
    received_date = EstonianDateField(required=False)
    response_deadline = EstonianDateField(required=False)
    #: `visibility` is deliberately absent, as it is from every other form the
    #: ordinary Teema product renders. It was the one field on this form with
    #: no control anywhere on the page it serves — the header's ⋯ menu carried
    #: the only one, and that went with it (docs/adr/0096 §3).
    # Editable after creation like every other fact on the record. Blank is a
    # legitimate value here — it is how somebody clears a note that turned out
    # to belong under a real PolicyArea after all (Stage-2E.1 brief 20).
    policy_area_other = forms.CharField(max_length=400, required=False)
    # The governed vocabulary, edited in the header where the value is shown.
    # A multiple field for the same reason `source_organisations` is one: the
    # control replaces the whole set, and an untouched checkbox posts nothing.
    policy_areas = forms.ModelMultipleChoiceField(
        queryset=PolicyArea.objects.none(), required=False
    )

    def __init__(self, *args: Any, matter: Matter | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # `matter` is what makes the inline owner control survive a Matter whose
        # owner is no longer a department worker: the current workers plus that
        # one person, so re-submitting the value already on the record is a
        # save and naming any *other* non-assignable account is a refusal
        # (app/accounts/selectors.py, docs/adr/0036).
        set_choices(self, "owner", assignable_including(matter.owner if matter else None))
        # The offered vocabulary *plus* this Matter's own stage, for exactly the
        # reason the owner field is widened one line up: re-submitting the value
        # already on the record has to be a save, and naming any *other* retired
        # stage has to stay a refusal. Without it the header's Hetkeseis control
        # answers "Vigane väärtus." to the value it is displaying
        # (app/workflow/selectors.py, docs/adr/0032 §Amendment).
        set_choices(self, "stage", stages_including_held(matter))
        set_choices(self, "source_organisations", Organisation.objects.order_by("name"))
        # The offered vocabulary *plus* whatever this Matter already carries.
        # Validation would otherwise refuse a save that merely left a retired
        # area ticked, which would make correcting one field on an old Matter
        # impossible without silently dropping its filing (Teema redesign §7.2).
        set_choices(self, "policy_areas", PolicyArea.objects.all())

    def clean_sender_name(self) -> str:
        return clean_typed_organisation_name(self.cleaned_data.get("sender_name"))


class EngagementForm(forms.Form):
    """`Kaasamine`, as it is **corrected** — every stored field, and its version.

    Required: a human-readable title. Everything else is optional because the
    commonest real record is incomplete: a mailing with no durable link, a
    consultation somebody is entering months later without the exact date to
    hand. A form that demanded them would simply not be used (Agent-F brief 39).

    **This is the correction contract, and it has to name every column a person
    can have filled in.** A correction form missing a field does not leave that
    field alone — it leaves the person with a record they can read on the
    chronology and cannot fix. The fields here are therefore the stored ones a
    person answers: `title`, `Vastuseid`, `Veebileht`, the two provider links,
    both dates, `Saadud tagasiside` and `Märkus` — **exactly the fields
    `+ Kaasamine` asks**.

    **`Veebileht` and `Märkus` are back, on both surfaces** (docs/adr/0127 §2,
    reversing docs/adr/0121 §4). docs/adr/0121 §4 took the generic `Link` and
    `Märkus` off this editor because `+ Kaasamine` never asked them and nothing
    on the chronology printed them. The living-dossier QA showed what they are
    for — the public koda.ee page of the round, and a caveat about what an
    attached list proves — so the panel now asks both, the chronology prints
    both, and this editor offers them again under those names. The columns are
    the ones docs/adr/0027 always had; no stored value was ever lost.

    **`Vastuseid` is here because `+ Kaasamine` asks for it.** It was left off
    this form while the creating panel did not offer it either, and the
    reasoning held exactly as long as that was true: docs/adr/0086 §2 kept the
    count on the panel, so a lawyer could type `7` where they meant `8` and then
    find no box anywhere that would take the correction — a number stated on the
    chronology with no route back out of it (QA-03). The rule this form keeps is
    that it offers what the panel can write, and that is now this field too, from
    the one definition both use (`engagement_response_count_field`).

    **`Liik` is not among them either, and that is this round's one deliberate
    subtraction.** The panel stopped asking which channel a round used, so the
    editor stops offering to change it: a correction form that could write a
    value the creating panel cannot is a record correctable into a shape it
    could never have been created in, which is the rule this form has always
    kept — read the other way round. Every stored kind is left exactly as it is,
    historical rows keep printing theirs, and nothing in the database refuses
    one (docs/adr/0086 §1).

    Creating a `Kaasamine` is `CompactEngagementForm` and the `+ Kaasamine`
    panel. The two forms stay separate — a creator may default a box and an
    editor may not — and share the one rule that relates the two dates
    (`refuse_deadline_before_engagement`).
    """

    title = forms.CharField(
        label="Keda kaasati",
        max_length=500,
        widget=forms.TextInput(
            attrs={
                "class": "field__input",
                "placeholder": "nt liikmed, kaubandusvaldkonna töögrupp",
            }
        ),
    )
    #: `Vastuseid`, corrected the way every other optional box on this form is:
    #: **an empty control clears the column.**
    #:
    #: That is the ordinary rule here — an emptied provider link, `Saadud
    #: tagasiside` or `Tagasisidet ootame kuni` all clear what is stored — and it is what makes
    #: both of this column's facts reachable. `0` is «keegi ei vastanud» and is
    #: saved, displayed and corrected as the number it is; blank is «keegi ei
    #: lugenud», which is a different fact and the only honest answer for
    #: somebody who no longer stands behind a count they typed. Nothing collapses
    #: the two, and no clear-checkbox is needed: unlike an approximate
    #: `Kaasamise kuupäev`, a stored count is always something this box can show,
    #: so an empty box is never ambiguous about what it was opened holding
    #: (docs/adr/0086 §1, QA-03).
    response_count = engagement_response_count_field()
    #: The same two provider pointers the workspace panel asks for, so a
    #: correction made through this form round-trips them rather than dropping
    #: what `+ Kaasamine` stored (docs/adr/0027, amended 2026-09-12).
    #: `Veebileht`, into `url` — the round's public page (docs/adr/0127 §2). An
    #: emptied box clears the column, like every other link here.
    url = engagement_website_field()
    smaily_url = provider_link_field("Smaily link", "https://sendsmaily.net/…")
    alchemer_url = provider_link_field("Küsimustiku link", "https://koda.limesurvey.net/…")
    #: `Märkus`, into `note` (docs/adr/0127 §2). An emptied box clears it.
    note = engagement_note_field()
    #: `Kaasamise kuupäev`, as an exact day — the one precision the simplified
    #: panel writes and therefore the one this editor offers (docs/adr/0086 §1).
    #:
    #: An emptied control stores `NULL`, which is «kuupäev teadmata» and is what
    #: the chronology then prints (`app/matters/timeline.py`,
    #: `ENGAGEMENT_DATE_UNKNOWN`). That is the whole point of it being
    #: correctable: a row the old panel stamped with today can now be told the
    #: truth, including the truth that nobody knows.
    #:
    #: **A record dated to a period opens with this box empty, and an empty box
    #: then means «leave the period alone».** The stored anchor of *oktoober
    #: 2025* is `2025-10-01`, which is not a day anybody named and must never be
    #: handed back in a date box (docs/adr/0079 §2) — and clearing the column
    #: because the box the anchor could not be shown in came back empty would
    #: destroy what somebody actually recorded. Typing a day replaces the period
    #: with that day; :attr:`clear_occurred_on` is how the period is removed on
    #: purpose (:meth:`clean`, docs/adr/0086 §1).
    #:
    #: **`initial` is today, and it belonged to the add route rather than to the
    #: editor.** `matters:add_engagement` posted this form until ENG-050A retired
    #: it — a new `Kaasamine` is `CompactEngagementForm` — and every date box the
    #: product opens for a *new* record starts on today. It reaches no
    #: correction, because `_engagement_edit_form` builds its `initial` from the
    #: stored record.
    occurred_on = EstonianDateField(
        label="Kaasamise kuupäev",
        required=False,
        widget=DATE_WIDGET,
        initial=timezone.localdate,
    )
    #: The one way to remove a date recorded as a month, a quarter or a year.
    #:
    #: Rendered **only** for a record that carries one (`shows_clear_occurred_on`),
    #: because for every other row the day box already does this job: emptying it
    #: clears the column. An approximate row cannot use that path — its box is
    #: empty to begin with, and «empty» there has to mean «unchanged» or the
    #: period would be lost by simply pressing `Salvesta`.
    #:
    #: A checkbox rather than a fifth precision chip. The question it asks is
    #: «remove this», not «at what precision is it known», and the control that
    #: asked the second question is exactly what this round retired
    #: (docs/adr/0086 §1).
    clear_occurred_on = forms.BooleanField(
        label="Kustuta salvestatud kuupäev",
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "field__check"}),
    )
    #: `Tagasisidet ootame kuni`, and the box that opens or closes a waiting
    #: activity on this file.
    #:
    #: **No `initial` here, unlike the box beside it and unlike the creating
    #: panel.** A correction is filled from the stored value by
    #: `_engagement_edit_form`, which overrides this on every instance; a
    #: default on an *editor* would be a date nobody chose sitting one
    #: `Salvesta` away from being saved. Emptying it means the round is no
    #: longer waiting for anything, which also ends a wait somebody had already
    #: finished — the closure has nothing left to be a closure *of*
    #: (`update_engagement`, docs/adr/0086 §6).
    feedback_deadline = engagement_feedback_deadline_field()
    #: `Saadud tagasiside / arvamused`, correctable like everything else.
    #:
    #: Editable after the wait is closed, and deliberately: a lawyer who typed
    #: the answers in a hurry has to be able to fix them, and the correction goes
    #: through `correct_engagement` with the Matter's lock, the revision token
    #: and its own audit row, exactly as every other field on this form does
    #: (docs/adr/0086 §6).
    feedback_received = forms.CharField(
        label="Saadud tagasiside / arvamused",
        required=False,
        widget=forms.Textarea(attrs={"class": "field__input", "rows": "3"}),
    )
    #: The half of optimistic concurrency the browser owns, exactly as
    #: `EntryEditForm` carries it: the version the boxes were filled from,
    #: returned unchanged so `correct_engagement` can refuse a stale save
    #: rather than let it overwrite somebody else's correction.
    #:
    #: `required=False`, because an absent token must reach the service as an
    #: empty string and be refused *there* against a real row — a required
    #: field would answer a stale form with a field error that says nothing
    #: about what actually went wrong.
    revision = forms.CharField(required=False, widget=forms.HiddenInput())

    def __init__(self, *args: Any, record: Any = None, **kwargs: Any) -> None:
        """``record`` is the engagement being corrected, when there is one.

        Passed by `_engagement_edit_form` and by nothing else: the add route
        posts this form with no record behind it, and a new record has no stored
        period to protect. It is what :meth:`clean` consults before deciding
        whether an empty day box means «unchanged» or «cleared», so a crafted
        POST arriving without it is held to the ordinary rule and can clear
        nothing it was not shown.
        """
        super().__init__(*args, **kwargs)
        self.record = record

    @property
    def shows_clear_occurred_on(self) -> bool:
        """Whether this instance renders `Kustuta salvestatud kuupäev`.

        Only for a record dated to a period. On every other row the day box
        already clears the column, and a second control saying the same thing is
        a second way to mean one act.
        """
        return bool(getattr(self.record, "has_approximate_date", False))

    @property
    def stored_period_display(self) -> str:
        """The period this record is dated to, for the sentence above the empty
        day box. Empty for every row the box itself can show."""
        return getattr(self.record, "display_date", "") if self.shows_clear_occurred_on else ""

    def clean(self) -> dict[str, Any]:
        """The date the save results in, then the one rule relating the two dates.

        Three answers, and the middle one is why this form takes a ``record``:

        * **a day in the box** — that day, at `EXACT`. This is how a period is
          corrected into the day somebody has since established.
        * **an empty box on a record dated to a period** — the stored anchor and
          the stored precision, unchanged. The box was empty when the form
          opened, because an anchor is not a day and may not be printed as one,
          so an empty box here is the person not touching the date rather than
          the person clearing it (docs/adr/0079 §2, docs/adr/0086 §1).
        * **an empty box anywhere else, or `Kustuta salvestatud kuupäev`** —
          `None` at `EXACT`, which is «kuupäev teadmata». An unknown date has no
          precision, and the service normalises it back to `EXACT` on every path
          besides (`app.matters.services._normalised_precision`).

        The order matters: the deadline rule compares against the *resolved*
        date, which for a preserved period is not in the day box at all
        (`refuse_deadline_before_engagement`).
        """
        cleaned = super().clean() or {}
        typed = cleaned.get("occurred_on")
        if typed is not None:
            cleaned["occurred_on_value"] = typed
            cleaned["occurred_on_precision"] = DatePrecision.EXACT.value
        elif self.shows_clear_occurred_on and not cleaned.get("clear_occurred_on"):
            cleaned["occurred_on_value"] = self.record.occurred_on
            cleaned["occurred_on_precision"] = self.record.occurred_on_precision
        else:
            cleaned["occurred_on_value"] = None
            cleaned["occurred_on_precision"] = DatePrecision.EXACT.value
        refuse_deadline_before_engagement(self, cleaned)
        return cleaned

    def clean_url(self) -> str:
        return clean_provider_link(self, "url")

    def clean_note(self) -> str:
        return (self.cleaned_data.get("note") or "").strip()

    def clean_smaily_url(self) -> str:
        return clean_provider_link(self, "smaily_url")

    def clean_alchemer_url(self) -> str:
        return clean_provider_link(self, "alchemer_url")

    def clean_title(self) -> str:
        title = (self.cleaned_data.get("title") or "").strip()
        if not title:
            raise forms.ValidationError("Kaasamisel peab olema pealkiri.")
        return title


class BriefSummaryForm(forms.Form):
    """`Lühikokkuvõte`, edited where it is read.

    One field, no heading, no page. Blank is a legitimate submission: a summary
    somebody wrote before understanding the file is one they may want to remove
    rather than replace (Teema redesign §6, §26.1).
    """

    brief_summary = forms.CharField(
        label="Lühikokkuvõte",
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "field__input inlineedit__area",
                "rows": "3",
                "placeholder": "Mida see teema ettevõtjatele tähendab?",
            }
        ),
    )


class PersonalNoteForm(forms.Form):
    """`Märkmed` — the private scratch pad, autosaved.

    Plain text and nothing else: no sanitiser, no rich text, no formatting
    toolbar. It is never rendered as HTML, never indexed, never exported, and
    never shown to anybody but its author (Teema redesign §22.4).
    """

    body = forms.CharField(
        label="Märkmed",
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "railnote__area",
                "rows": "6",
                "placeholder": "Vabad märkmed…",
            }
        ),
    )
    #: Which stored version this box was filled from.
    #:
    #: The half of optimistic concurrency the browser owns. A hidden field rather
    #: than a header, because it has to travel with the textarea it describes and
    #: an autosave posts the form — and `required=False` because a note that has
    #: never been saved has no version, which is a real state and not a missing
    #: value (docs/adr/0077, QA-09).
    revision = forms.CharField(required=False, widget=forms.HiddenInput())


class WorkingDocumentForm(forms.Form):
    """A living SharePoint file, referenced and never captured.

    Deliberately not an upload. What this records is *where the working file
    lives*, which is the opposite of evidence: the bytes keep changing, nobody
    checksums them, and presenting the link as proof of what Koda sent is the
    one confusion the documents workspace exists to prevent
    (master specification 8.6; Teema redesign §23.3).
    """

    title = forms.CharField(
        label="Nimi",
        max_length=400,
        widget=forms.TextInput(
            attrs={"class": "field__input", "placeholder": "Näiteks: Arvamuse töödokument.docx"}
        ),
    )
    #: The same bound the service enforces, read from the same name.
    #:
    #: Stated here as well so an over-long address is a field error on the form
    #: the person is looking at rather than a message banner after the POST —
    #: and stated *only* as a bound. `link_working_document` is what actually
    #: decides, and it refuses rather than shortening; the number they share is
    #: in `app/documents/limits.py` so the two cannot drift apart again.
    web_url = forms.CharField(
        label="SharePointi aadress",
        max_length=WORKING_DOCUMENT_URL_MAX_LENGTH,
        error_messages={
            "max_length": (
                f"Viide on liiga pikk: lubatud on {WORKING_DOCUMENT_URL_MAX_LENGTH} märki."
            )
        },
        widget=forms.TextInput(
            attrs={"class": "field__input", "placeholder": "https://…sharepoint.com/…"}
        ),
    )
    site_path = forms.CharField(
        label="Asukoht",
        max_length=200,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "field__input", "placeholder": "Näiteks: Õigusosakond / KMS 2026"}
        ),
        help_text="Aitab lugejal aru saada, kus fail SharePointis asub.",
    )


class IncomingIntakeForm(OrganisationPickerChoicesMixin, forms.Form):
    """Filing material that has just arrived.

    The file-first counterpart to `Uus teema`. Only the files are required:
    everything else can be filled in once the material is safely captured, and
    demanding a stage or an owner at the moment a ministry's PDF lands is how
    people go back to saving attachments on a desktop.

    Deliberately absent: Hetkeseis and Menetlusliik. A file arriving means
    something was received, not that the external process has reached a
    particular stage — and the v2 form says so in its own footer: the rest of
    the record is filled in on the Matter page (02-EKRAANID §F).

    **Nähtavus stays.** It is not "the rest of the record": filing a restricted
    letter as NORMAL and correcting it afterwards means it was department-wide
    in between, and this round does not widen access anywhere
    (docs/design-v2-compatibility.md, DS-15).
    """

    title = MatterTitleField(
        label="Pealkiri",
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "field__input field__input--prominent",
                "placeholder": "Jäta tühjaks, et kasutada esimese faili nime",
            }
        ),
    )

    def clean_title(self) -> str:
        """Direction and zero-width controls removed (live user test L-191)."""
        return clean_title_text(self.cleaned_data.get("title") or "")

    brief_summary = forms.CharField(
        label="Lühikokkuvõte",
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "field__input",
                "rows": "3",
                "placeholder": "Mida see teema ettevõtjatele tähendab?",
            }
        ),
    )
    #: The shortlist chips and the searchable rest, exactly as `Uus teema` and
    #: `Muuda teemat` split them. Two fields rather than one because a checkbox
    #: group cannot be split without splitting the field; `clean` unions them
    #: back into one answer, so nothing is privileged for having been on the
    #: shortlist (ADR 0025).
    #:
    #: `OrganisationCheckboxSelect` since 2026-10-10, not a plain one. The
    #: widget is what writes each institution's recorded spellings onto its
    #: control, and without it «MKM» found the ministry on the other two sender
    #: pages and nothing here — on the page where a ministry's letter actually
    #: lands (product decision D-4, AUD-011, docs/adr/0073 amendment of
    #: 2026-10-10).
    source_organisations = forms.ModelMultipleChoiceField(
        label="Saatja või algataja",
        queryset=Organisation.objects.none(),
        required=False,
        widget=OrganisationCheckboxSelect(attrs={"class": "chip__input"}),
    )
    source_organisations_other = forms.ModelMultipleChoiceField(
        label="Muu saatja",
        queryset=Organisation.objects.none(),
        required=False,
        widget=OrganisationCheckboxSelect(attrs={"class": "chip__input"}),
    )
    #: Saatja's typed half, here too. Saabunud is where a letter from a body
    #: nobody has filed before is most likely to land, so of the three capture
    #: surfaces this is the one that needed it most (§2E).
    sender_name = sender_name_field()
    handover_note = forms.CharField(
        label="Märkmed vastutajale",
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "field__input",
                "rows": "2",
                "placeholder": "Mida vastutaja peaks teadma — kellega rääkida, mis on siin oluline",
            }
        ),
    )
    received_date = EstonianDateField(
        label="Saabus", required=False, widget=DATE_WIDGET, initial=timezone.localdate
    )
    response_deadline = EstonianDateField(
        label="Arvamuse tähtaeg", required=False, widget=DATE_WIDGET
    )
    owner = UserChoiceField(
        label="Vastutaja",
        queryset=User.objects.none(),
        required=False,
        # The blank option is named rather than left as Django's row of dashes,
        # and `blank=True` is what makes that name survive: Django drops the
        # empty choice for a `ModelChoiceField` rendered as radios unless it is
        # set, and without it there is no «Määramata» chip and an owner picked
        # by mistake cannot be unpicked.
        empty_label="Määramata",
        blank=True,
        widget=forms.RadioSelect(attrs={"class": "chip__input"}),
    )
    #: `Nähtavus` is deliberately absent, as it is from `MatterCreateForm` and
    #: from `MatterEditForm`.
    #:
    #: This was the last creation control that asked it, on the argument that
    #: intake is where a restricted letter is *first* filed. That argument
    #: survives the removal — a letter that has to be restricted still can be,
    #: by somebody who decides it deliberately rather than by everybody who
    #: files anything — but not here, because the ordinary business UI no longer
    #: asks the question anywhere. Material filed through intake arrives NORMAL,
    #: decided server-side, exactly as a Matter filed through `Uus teema` does
    #: (docs/adr/0096 §3).

    def __init__(self, *args: Any, viewer: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # A Matter that does not exist yet, so there is nothing to preserve:
        # the current department workers and nobody else. Intake is the second
        # way into a Matter and must not be the way around `Uus teema`'s rule
        # (app/accounts/selectors.py).
        set_choices(self, "owner", assignable_users())
        restrict_owner_to_self(self, viewer)

        # Saatja, fed and unioned by the same mixin `Uus teema` and `Muuda
        # teemat` use, so the chips, the tail, the order and the alias search
        # are the same on all three sender pages (AUD-011).
        self.attach_sender_choices(viewer)

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        self.clean_senders(cleaned)
        return cleaned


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


class MultipleFileInput(forms.FileInput):
    """A file input that accepts more than one file.

    Django refuses `multiple` on the stock widget on purpose — the base field
    would silently keep the last file and drop the rest — so the opt-in is a
    subclass and the field below is what makes the list safe to clean. Not
    `ClearableFileInput`: the clear checkbox describes an existing stored value,
    and every control here is a fresh upload onto a record being created.
    """

    allow_multiple_selected = True

    def __init__(self, attrs: dict[str, Any] | None = None) -> None:
        # The chooser offers what `read_upload` accepts, from the same list,
        # on every panel that renders one of these (docs/adr/0125).
        super().__init__({"accept": UPLOAD_ACCEPT, **(attrs or {})})


class MultipleFileField(forms.FileField):
    """Every file the person chose, each validated like a single upload.

    The brief's requirement is that a note, a consultation, a commencement, a
    deadline and a win can each carry *several* files; the alternative — one
    control repeated, or one file per save — is the surface telling somebody to
    save five times for one act (brief §21).

    ``clean`` runs the ordinary ``FileField`` validation over each item, so the
    size and emptiness checks that guard a single upload guard all of them. The
    evidence-format and content-signature checks are ``read_upload``'s and run
    in the service, where a refusal unwinds the whole operation (brief §24).
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("widget", MultipleFileInput(attrs={"class": "visually-hidden"}))
        super().__init__(*args, **kwargs)

    def clean(self, data: Any, initial: Any = None) -> list[Any]:
        single = super().clean
        if isinstance(data, (list, tuple)):
            return [single(item, initial) for item in data if item not in (None, "", False)]
        if data in (None, "", False):
            return []
        return [single(data, initial)]


def require_written_body(raw: Any, message: str) -> str:
    """A rich-text box that a person actually wrote something into.

    ``.strip()`` is not enough here. The editor posts markup, so an untouched
    box arrives as `<p></p>` or `<br>` — non-empty as a string, empty as a
    sentence — and a form that accepted it would create an `Entry` with no
    content and then be refused by `add_entry` with a message pinned to nothing.
    Measured against the plain text, which is what a reader would see.
    """
    body = str(raw or "")
    if not plain_text(body).strip():
        raise forms.ValidationError(message)
    return body


def workspace_attachments(field_id: str) -> MultipleFileField:
    """`Lisa failid` — the same control on every operation that takes evidence.

    One factory rather than six declarations: the label is what a screen reader
    announces for a visually hidden input inside a drop zone, and six copies of
    it are six chances for one of them to say something else.

    **`field_id` is required, and it is not decoration.** Six of these render on
    one page and Django would give every one of them `id_attachments`, which is
    six duplicate ids in one document — invalid, and enough to make
    `getElementById` and a `<label for>` reach the wrong control. The browser
    lane caught the same collision on `id_body` between the current-action box
    and `+ Märge` (docs/adr/0075 §2).
    """
    return MultipleFileField(
        label="Lisa failid",
        required=False,
        widget=MultipleFileInput(attrs={"class": "visually-hidden", "id": field_id}),
    )


class CompleteCurrentActionForm(forms.Form):
    """`PRAEGUNE TEGEVUS` — what I did, and the step it finishes.

    **`Mida tegid?` is required.** Completing a task means describing what was
    done about it: a step marked done with nothing said about it leaves the file
    saying only that somebody pressed a button. A file is supplementary and
    never a substitute — the form will not fabricate a body from a filename, the
    action's own text or the word "Tehtud" (brief §5).

    **`action_id` identifies the exact step the form was rendered against**, and
    it is the whole of the stale-tab protection. Hidden, not derived: if this
    form asked the service for "whatever is open", a tab showing a superseded
    step would complete its replacement — a task somebody else set, marked done
    by a person who never saw it. The service re-reads under a lock and refuses
    anything else (brief §6, app/matters/workspace.py).
    """

    use_required_attribute = False

    #: `Sulge teema ja lõpeta ka järelkontroll`, drawn after a refused closure (docs/adr/0146 §8).
    confirm_follow_up_closure = follow_up_closure_field()

    action_id = forms.UUIDField(widget=forms.HiddenInput())
    #: Declared optional and marked required: `clean_body` refuses an empty
    #: answer with a sentence of its own rather than Django's.
    body = marks_required(
        forms.CharField(
            label="Mida tegid?",
            required=False,
            widget=forms.Textarea(
                attrs={
                    "class": "composer__body",
                    "rows": "3",
                    "placeholder": "Kirjelda, mida sa selle ülesandega tegid…",
                    "data-richtext": "true",
                    # Explicit, because `+ Lisa` asks its own question into its
                    # own box and both fields are called `body`.
                    "id": "id_praegune_body",
                }
            ),
        )
    )
    attachments = workspace_attachments("id_praegune_failid")
    #: `Järgmine tegevus` — what comes next, in the person's own words, in the
    #: same save. Optional: left empty, no step is opened. **No plan step is
    #: offered or chosen here** — the `Tööplaan` is guidance, and the person
    #: writes the next action directly (docs/adr/0140 §2).
    next_text = StepTextField(
        label="Järgmine tegevus",
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "field__input",
                "id": "id_praegune_jargmine_tekst",
                "placeholder": "Näiteks: Kohtun ministeeriumiga",
            }
        ),
    )
    #: The next step's day, if it is known. Optional and an exact day: a step
    #: that belongs *in October* is given its period through `Muuda`
    #: afterwards, which is where the precision control lives (docs/adr/0106,
    #: docs/adr/0079). `+1 päev`, `+1 nädal` and `+1 kuu` beside it only write
    #: into this box (`next_step_date_choices`). Opens on today, like `+ Lisa
    #: tegevus` (ADR 0052, addendum of 2026-10-28); with `Järgmine tegevus`
    #: left empty `clean` drops it, so the default never opens a step on its own.
    next_date = EstonianDateField(
        label="Millal?",
        required=False,
        widget=EstonianDateInput(attrs={"id": "id_praegune_jargmine_kuupaev"}),
    )

    def __init__(self, *args: Any, next_stages: list[Any] | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        #: `Uus hetkeseis` — the same control `+ Lisa · Tavaline` and
        #: `+ Koja arvamus` offer, in the same order, validated over the same
        #: vocabulary (docs/adr/0131 §7). `Jätan muutmata` arrives chosen:
        #: finishing a step moves the file only when the person says so.
        #: Declared here rather than on the class because the field type is
        #: defined further down this module.
        self.fields["stage"] = NextStageChoiceField(
            label="Uus hetkeseis",
            queryset=StageVocabulary.objects.none(),
            required=False,
            empty_label="Jätan muutmata",
            blank=True,
            widget=StageSelect(
                attrs={"class": "field__input field__input--compact", "id": "id_praegune_hetkeseis"}
            ),
        )
        set_choices(self, "stage", active_stages())
        cast(NextStageChoiceField, self.fields["stage"]).offer(next_stages)
        if not self.is_bound:
            # The new next step's day starts on today, in the box, where the
            # person can see it, change it or clear it. A refused save redraws
            # what was posted instead (ADR 0052, addendum of 2026-10-28).
            self.initial.setdefault("next_date", timezone.localdate())
            self.fields["next_date"].widget.attrs["data-today-default"] = "true"

    def clean_body(self) -> str:
        return require_written_body(self.cleaned_data.get("body"), "Kirjelda, mida tegid.")

    def clean(self) -> dict[str, Any]:
        """A day with no next action is dropped: it would be a date for nothing.

        An empty `Järgmine tegevus` is the ordinary answer — the step is done
        and nothing new is opened — so it is never refused (docs/adr/0140 §2).
        """
        cleaned = super().clean() or {}
        cleaned["next_text"] = (cleaned.get("next_text") or "").strip()
        if not cleaned["next_text"]:
            cleaned["next_date"] = None
        return cleaned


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


class PlannedActionForm(forms.Form):
    """A planned future action: what, and on which day (docs/adr/0143).

    `+ Määra järgmine tegevus` beside a current action, and `Muuda` on a planned
    row. Both answers are required — planning several activities is planning
    them on days — and the day is an exact one; a period is not offered here.
    ``auto_id`` keeps the add form and each row's editor apart on one page.
    """

    use_required_attribute = False

    text = marks_required(
        StepTextField(
            label="Mida on vaja teha?",
            required=False,
            widget=forms.TextInput(attrs={"class": "field__input"}),
        )
    )
    target_date = marks_required(
        EstonianDateField(label="Millal?", required=False, widget=DATE_WIDGET)
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("auto_id", "id_planeeritud_%s")
        super().__init__(*args, **kwargs)

    def clean_text(self) -> str:
        text = (self.cleaned_data.get("text") or "").strip()
        if not text:
            raise forms.ValidationError("Kirjuta, mida on vaja teha.")
        return text

    def clean_target_date(self) -> Any:
        value = self.cleaned_data.get("target_date")
        if value is None:
            raise forms.ValidationError("Planeeritud tegevusel peab olema kuupäev.")
        return value


class CompletePlannedActionForm(forms.Form):
    """`✓ Tehtud` on a planned row — what happened (docs/adr/0144 §1).

    Compact on purpose: one sentence and optional files. `Mida tegid?` is
    required for the reason `CompleteCurrentActionForm` gives, and «Kohtumist ei
    toimunud» is as good an answer as «Kohtusin ministeeriumiga». Each row's form
    carries its own ids (``auto_id`` and the files box), because every planned
    row draws one on the same page.
    """

    use_required_attribute = False

    body = marks_required(
        forms.CharField(
            label="Mida tegid?",
            required=False,
            widget=forms.Textarea(
                attrs={
                    "class": "field__input",
                    "rows": "2",
                    "placeholder": "Mis juhtus? Nt «Kohtumist ei toimunud».",
                }
            ),
        )
    )
    attachments = workspace_attachments("id_planeeritud_tehtud_failid")

    def __init__(self, *args: Any, action_id: Any = None, **kwargs: Any) -> None:
        if action_id is not None:
            kwargs.setdefault("auto_id", f"id_planeeritud_{action_id}_tehtud_%s")
        super().__init__(*args, **kwargs)
        if action_id is not None:
            self.fields["attachments"].widget.attrs["id"] = (
                f"id_planeeritud_{action_id}_tehtud_failid"
            )

    def clean_body(self) -> str:
        body = (self.cleaned_data.get("body") or "").strip()
        if not body:
            raise forms.ValidationError("Kirjelda, mida tegid.")
        return body


class FollowUpCheckForm(forms.Form):
    """`✓ Tehtud` on an `Arvamuse järelkontroll` — what the check found (docs/adr/0146 §5).

    The outcome is the one required answer, and it is typed, never read out of
    prose: `Vastus saabunud`, `Vastust ei ole — kontrollin uuesti` (then the
    next check's day, chosen here and never an automatic 30 days) or
    `Lõpetan jälgimise` (then why, in `Selgitus`). `Selgitus` is otherwise the
    answer's summary, and files carry the answer itself. Each check's form has
    its own ids: a planned and a current check can be on one page.
    """

    use_required_attribute = False

    outcome = marks_required(
        forms.ChoiceField(
            label="Mis selgus?",
            required=False,
            choices=FollowUpOutcome.choices,
            widget=forms.RadioSelect,
        )
    )
    next_check_on = EstonianDateField(
        label="Järgmine kontroll",
        required=False,
        widget=DATE_WIDGET,
        help_text="Kui vastust ei ole.",
    )
    body = forms.CharField(
        label="Selgitus",
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "field__input",
                "rows": "2",
                "placeholder": "Mis vastati? Või miks jälgimine lõpeb.",
            }
        ),
    )
    attachments = workspace_attachments("id_jarelkontroll_failid")

    def __init__(self, *args: Any, action_id: Any = None, **kwargs: Any) -> None:
        if action_id is not None:
            kwargs.setdefault("auto_id", f"id_jarelkontroll_{action_id}_%s")
        super().__init__(*args, **kwargs)
        if action_id is not None:
            self.fields["attachments"].widget.attrs["id"] = f"id_jarelkontroll_{action_id}_failid"

    def clean(self) -> dict[str, Any]:
        from app.workflow.follow_ups import (
            FOLLOW_UP_DATE_IN_THE_PAST,
            FOLLOW_UP_NEEDS_OUTCOME,
            MONITORING_END_NEEDS_REASON,
            NEXT_CHECK_NEEDS_DATE,
        )

        cleaned = super().clean() or {}
        outcome = cleaned.get("outcome") or ""
        cleaned["body"] = (cleaned.get("body") or "").strip()
        if outcome not in FollowUpOutcome.values:
            self.add_error("outcome", FOLLOW_UP_NEEDS_OUTCOME)
            return cleaned
        if outcome == FollowUpOutcome.NO_RESPONSE:
            day = cleaned.get("next_check_on")
            if day is None:
                self.add_error("next_check_on", NEXT_CHECK_NEEDS_DATE)
            elif day < timezone.localdate():
                self.add_error("next_check_on", FOLLOW_UP_DATE_IN_THE_PAST)
        else:
            # A day typed beside another answer schedules nothing.
            cleaned["next_check_on"] = None
        if outcome == FollowUpOutcome.MONITORING_ENDED and not cleaned["body"]:
            self.add_error("body", MONITORING_END_NEEDS_REASON)
        return cleaned


class FollowUpDateForm(forms.Form):
    """`Muuda` on an `Arvamuse järelkontroll` — its day, and only its day (docs/adr/0146 §6).

    Earlier or later, before it is due or after; the check stays the same check.
    """

    use_required_attribute = False

    target_date = marks_required(
        EstonianDateField(label="Kontrolli kuupäev", required=False, widget=DATE_WIDGET)
    )

    def __init__(self, *args: Any, action_id: Any = None, **kwargs: Any) -> None:
        if action_id is not None:
            kwargs.setdefault("auto_id", f"id_jarelkontroll_{action_id}_kuupaev_%s")
        super().__init__(*args, **kwargs)

    def clean_target_date(self) -> Any:
        from app.workflow.follow_ups import FOLLOW_UP_DATE_IN_THE_PAST, FOLLOW_UP_NEEDS_DATE

        value = self.cleaned_data.get("target_date")
        if value is None:
            raise forms.ValidationError(FOLLOW_UP_NEEDS_DATE)
        if value < timezone.localdate():
            raise forms.ValidationError(FOLLOW_UP_DATE_IN_THE_PAST)
        return value


class FollowUpRestartForm(FollowUpDateForm):
    """«Planeeri järelkontroll» — the day a check the closure ended is planned again on.

    On a reopened Teema only (owner decision D9, docs/adr/0146 §8 amended). The
    same one question as `Muuda` on a check — a day, required, not in the past —
    under ids of its own, one form per follow-up.
    """

    def __init__(self, *args: Any, follow_up_id: Any = None, **kwargs: Any) -> None:
        if follow_up_id is not None:
            kwargs.setdefault("auto_id", f"id_jarelkontroll_uuesti_{follow_up_id}_%s")
        super().__init__(*args, **kwargs)


class PlanRevisionForm(forms.Form):
    """The question `×` beside `Soovitatud järgmisena` asks: which sequence was this drawn from.

    Optional at the field so that a POST without it reaches the service and is
    refused there with the sentence a person can act on, rather than with a
    form error under a control they cannot see.
    """

    use_required_attribute = False

    revision = forms.CharField(required=False, max_length=64, widget=forms.HiddenInput())

    @property
    def expected_revision(self) -> str:
        return self.cleaned_data.get("revision") or ""


#: The label of the box that finishes the current step from a substantive save.
#: One sentence for every form that offers it, so a lawyer meets one control
#: wherever the act that finishes their step is recorded (docs/adr/0126 §2).
COMPLETES_CURRENT_ACTION_LABEL = "Märgi praegune tegevus tehtuks"


def completes_current_action_field() -> forms.UUIDField:
    """`Märgi praegune tegevus tehtuks` — the save that did the step, finishing it.

    **The step's own identifier, posted only when ticked.** The box carries the
    primary key of the open step it was drawn beside, exactly as `Mida tegid?`
    carries its hidden `action_id`: unticked in HTML is *absent*, so a POST
    without the key changes no step, and a ticked box names one step rather
    than asking the service for «whatever is open» (docs/adr/0075 §4). Whether
    the named step is still the open one is the use case's question, under the
    Matter's lock (`workspace._named_open_action`).

    **Never ticked for the person.** A Koja arvamus or a finished Kaasamine may
    or may not be what the step asked for, and nothing on either record says
    which — no text, date or kind is compared. The template draws the box
    unticked and names the step beside it; the person decides
    (docs/adr/0126 §2).

    A factory rather than a mixin, because the two forms that carry it already
    have their own bases, and a field declared on a non-`Form` mixin is not
    collected by Django's metaclass. The template renders the box itself
    (`matters/partials/complete_current_action_option.html`), because its label
    has to carry the step's text and its id has to be unique per row.
    """
    return forms.UUIDField(
        label=COMPLETES_CURRENT_ACTION_LABEL,
        required=False,
        widget=forms.HiddenInput(),
    )


class ReviewActionForm(forms.Form):
    """`Vaatasin üle` — I looked, and this is when I look again.

    The act a step that waits on somebody else actually needs. Completing it
    would say the wait is over, and `Muuda` would say the plan changed; a lawyer
    who checked whether the ministry has answered and found it has not did
    neither. They looked, and the step stays what it was with a later date on
    it (`app.workflow.services.acknowledge_review`, ENG-021).

    **One question, and it may be left empty.** An empty box is «no next review
    date yet», which is the answer the service has always accepted and the one
    `Muuda` accepts too (docs/adr/0106); nothing is defaulted to today or to a
    week from now. A value that is not a day is refused on the box rather than
    read as empty — read as empty, `31.02.2026` used to *clear* the date somebody
    was trying to set (ENG-046).

    The POST field keeps the name the route has always read, so a link or a
    test written against `next_review_date` still works. The *ids* are this
    panel's own (`auto_id`), so the `…_helptext` and `…_error` paragraphs
    Django's `aria-describedby` points at cannot collide with another form's on
    the same page.
    """

    use_required_attribute = False

    next_review_date = EstonianDateField(
        label="Järgmine ülevaatus",
        required=False,
        widget=DATE_WIDGET,
        help_text="Tühjaks jättes jääb järgmise ülevaatuse aeg määramata.",
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("auto_id", "id_ulevaatus_%s")
        super().__init__(*args, **kwargs)


class CompactEngagementForm(forms.Form):
    """`+ Kaasamine · Alusta kaasamist` — who was asked, when, and by when.

    **The start of a round and nothing that came back** (docs/adr/0142):

    * `Keda kaasati` — required, and the one thing that identifies the record;
    * `Kaasamise kuupäev` — optional, visibly pre-filled with today, clearable;
    * `Tagasisidet ootame kuni`, `Veebileht`, the two provider links and
      `Märkus` — optional.

    `Vastuseid`, `Saadud tagasiside / arvamused` and the reply files left this
    panel: what came back is `Lisa tagasiside` (`FeedbackForm`), and
    a round's count is still corrected through `Muuda` on its row
    (`EngagementForm`). A POST still carrying them reaches a form that does not
    declare them, so nothing of theirs is written here.

    **`Tagasisidet ootame kuni` is back on this panel, optional and empty**
    (docs/adr/0120, UQ-10). docs/adr/0091 §2 took it off, so the one fact that
    decides whether a round is waiting — until when — could only be given by
    saving the round and then opening `Muuda` on it: a second edit for the
    ordinary case. It is the *same* field `EngagementForm` corrects it with, the
    same date-order rule and the same service parameter, so creating and
    correcting cannot disagree. What 0091 §2 feared is still kept out: the box
    has **no default** — an untouched panel opens no wait, draws no work item
    and invents no deadline — which was the whole of the harm the pre-filled
    today + 7 did. Any day is accepted, past, today or future; a reply-by date
    that has already passed is simply a wait that reads «Tagasiside tähtaeg
    möödus» from the start. `Ootan tagasisidet` on the row stays for a round
    recorded without one.

    **`Liik` is gone from this panel and no longer a chip question.**
    `Küsitlus` / `Koosolek` / `Kirjade voor` was a classification the department
    never read back: the chronology printed it, no surface filtered on it and no
    statistic counted it, so the panel's first control was a decision with no
    consequence — the failure ADR 0054 named for `NextAction.kind`. Every row
    written here is `EngagementKind.OTHER`, the value the column has always
    defaulted to, and the chronology prints no channel for it rather than
    printing «Muu». Historical rows keep the kind they were given and keep
    printing it (docs/adr/0086 §1, `app/matters/timeline.py`).

    **And `Täpsus` is gone with it.** `Kaasamise kuupäev` is an exact day here,
    which is what a round somebody is recording as it happens always has. What
    docs/adr/0082 bought — an engagement remembered as «oktoobris» — is kept
    where it was actually earned: existing approximate rows render and sort
    exactly as they did, and `EngagementForm` refuses to overwrite one with an
    empty day box (docs/adr/0086 §1).
    """

    use_required_attribute = False

    audience = marks_required(
        forms.CharField(
            label="Keda kaasati",
            required=False,
            max_length=500,
            widget=forms.TextInput(
                attrs={
                    "class": "field__input field__input--compact",
                    "placeholder": "nt liikmed, kaubandusvaldkonna töögrupp",
                }
            ),
        )
    )
    #: `Veebileht` and `Märkus` (docs/adr/0127 §2), the same definitions
    #: `EngagementForm` corrects them with. Named `website_url` and
    #: `engagement_note` rather than `url` and `note` because this panel keeps
    #: Django's default ids on a page whose `+ Ülevaade / uudis` panel already
    #: draws `id_url`.
    #: `Ülevaate link` — the round's `Hetkel käsil` overview, which is the page
    #: the consultation points members at (docs/adr/0142 §C). Prefilled with
    #: the newest Ülevaade the Matter has; a save records the Ülevaade too when
    #: the Matter does not have it yet. A news address is refused.
    website_url = engagement_website_field()
    smaily_url = provider_link_field("Smaily link", "https://sendsmaily.net/…")
    alchemer_url = provider_link_field("Küsimustiku link", "https://koda.limesurvey.net/…")
    engagement_note = engagement_note_field()
    #: **The date the panel never asked for**, and now an exact day.
    #:
    #: The view used to stamp `timezone.localdate()` on every row it wrote, so a
    #: consultation from March, recorded in September, was filed as having
    #: happened in September — a false fact, written behind the person's back,
    #: with no box on the screen to contradict it.
    #:
    #: Pre-filled with today because the overwhelming case is recording
    #: something that just happened, and re-typing today's date every time is
    #: friction people complain about. What matters is that the default is
    #: *visible*: it can be read, changed, and emptied. A cleared box stores
    #: `NULL` — «kuupäev teadmata» is a fact `MatterEngagement` has always been
    #: able to hold, and **nothing downstream puts today back**: the value the
    #: service receives is what this control says, and the service invents
    #: nothing (docs/adr/0078 §2, docs/adr/0086 §2).
    occurred_on = EstonianDateField(
        label="Kaasamise kuupäev",
        required=False,
        widget=EstonianDateInput(),
        initial=timezone.localdate,
    )
    #: `Tagasisidet ootame kuni` — optional, and **no `initial`**: an empty box
    #: is no wait at all, and a date nobody chose one `Salvesta` away from being
    #: stored is what docs/adr/0091 §2 removed. One definition with
    #: `EngagementForm`'s, so the correction form reads back exactly what this
    #: one wrote (docs/adr/0120).
    feedback_deadline = engagement_feedback_deadline_field()

    #: The words the calendar puts beside the marked day.
    OPINION_DEADLINE_MARK_LABEL = "Arvamuse tähtaeg"

    def __init__(self, *args: Any, opinion_deadline: date | None = None, **kwargs: Any) -> None:
        """``opinion_deadline``: the Matter's `Arvamuse tähtaeg`, if it has one.

        Shown in `Tagasisidet ootame kuni`'s calendar as one marked day, so the
        person choosing when feedback is due can see the date the Chamber's own
        opinion is due. **Information only**: it is not an initial value and not
        a limit — a feedback date after the opinion deadline is still valid.
        """
        super().__init__(*args, **kwargs)
        if opinion_deadline is not None:
            self.fields["feedback_deadline"].widget.attrs.update(
                {
                    "data-datepicker-mark": format_estonian_date(opinion_deadline),
                    "data-datepicker-mark-label": self.OPINION_DEADLINE_MARK_LABEL,
                }
            )

    def clean_audience(self) -> str:
        audience = (self.cleaned_data.get("audience") or "").strip()
        if not audience:
            raise forms.ValidationError("Kirjuta, keda kaasad.")
        return audience

    #: Files that belong to the round being started — the invitation, the
    #: draft sent out — not received feedback, which `Lisa tagasiside` takes.
    attachments = workspace_attachments("id_kaasamise_alusta_failid")

    def clean_website_url(self) -> str:
        url = clean_provider_link(self, "website_url")
        if classify_publication_url(url) == WebsiteOverviewKind.NEWS:
            raise forms.ValidationError(ENGAGEMENT_OVERVIEW_LINK_IS_NEWS)
        return url

    def clean_engagement_note(self) -> str:
        return (self.cleaned_data.get("engagement_note") or "").strip()

    def clean_smaily_url(self) -> str:
        return clean_provider_link(self, "smaily_url")

    def clean_alchemer_url(self) -> str:
        return clean_provider_link(self, "alchemer_url")

    def clean(self) -> dict[str, Any]:
        """The exact-day answer, then the one rule relating the two dates.

        `occurred_on_value` and `occurred_on_precision` are still the names the
        view and the service read, and they still travel together — the column
        pair is unchanged and every row written here is `EXACT`. What went is
        the control that could say anything else (docs/adr/0086 §1).
        """
        cleaned = super().clean() or {}
        cleaned["occurred_on_value"] = cleaned.get("occurred_on")
        cleaned["occurred_on_precision"] = DatePrecision.EXACT.value
        # The one rule relating the two dates, under the box it is about — the
        # service's own, asked the way `EngagementForm` asks it (docs/adr/0120).
        refuse_deadline_before_engagement(self, cleaned)
        return cleaned


class EngagementWaitForm(forms.Form):
    """`Ootan tagasisidet` — open a round that was filed as history.

    Every round recorded through `+ Kaasamine` is open from the moment it is
    saved (docs/adr/0132), so this form is offered only on a consultation the
    register importer filed as history, where it starts the lifecycle: the round
    then reads on the work surfaces and on `PRAEGUNE TEGEVUS`, and is ended by
    `Lõpeta kaasamine` (docs/adr/0086 §3, §6).

    **The date is optional here, as it is everywhere it is asked**
    (docs/adr/0132, reversing docs/adr/0091 §2's «required here»). An empty box
    opens the round with no due date — open, never overdue, until somebody
    finishes it.

    The three quick spans stay with it, so asking for the commonest wait is still
    one click. They write into the box beside them and store nothing of their own,
    which is what makes the control work with scripting off.

    ``revision`` is the version the row was rendered from, carried through the
    round trip so the service can refuse a save whose record has moved on — the
    same hidden field `EngagementFeedbackForm` carries, for the same reason.
    """

    use_required_attribute = False

    feedback_deadline = EstonianDateField(
        label="Tagasisidet ootame kuni",
        required=False,
        widget=EstonianDateInput(),
    )
    revision = forms.CharField(required=False, widget=forms.HiddenInput())

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        #: Its own ids, because a chronology may hold several historical rounds
        #: and each renders this form. Two of them sharing `id_feedback_deadline`
        #: would put duplicate ids in the document and make a `<label for>` reach
        #: the wrong row's box (docs/adr/0086 §6, `attach_feedback_form`).
        self.row_id = kwargs.pop("row_id", "")
        kwargs.setdefault("auto_id", f"id_ootus{self.row_id}_%s")
        super().__init__(*args, **kwargs)


class EngagementFeedbackForm(forms.Form):
    """`Lõpeta kaasamine` — what came back, and the decision that the round is over.

    One textarea, the ordinary file control and a revision token. It is
    deliberately not `EngagementForm` with fewer fields: the two answer different
    questions, and a completion form carrying the audience, the links and both
    dates would invite somebody finishing a round to change what the round *was*
    (docs/adr/0086 §6).

    **Nothing is required.** Pressing the button with an empty box records that
    the wait is over and nothing came back, which is a real and common outcome —
    a completion that demanded prose would make «keegi ei vastanud» the one
    result a lawyer could not file. What the button promises is therefore the
    decision, not the prose.
    """

    #: Pre-filled from the record by the view, because a round may already carry
    #: feedback somebody typed when they created it: an empty box there would
    #: invite them to overwrite their own text with nothing.
    feedback_received = forms.CharField(
        label="Saadud tagasiside / arvamused",
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "field__input field__input--compact",
                "rows": "3",
                "placeholder": "Mis tagasisidet saabus? Jäta tühjaks, kui vastuseid ei tulnud.",
            }
        ),
    )
    attachments = workspace_attachments("id_kaasamine_tagasiside_failid")
    #: The version the box was filled from. Same contract as `EngagementForm`'s,
    #: and `required=False` for the same reason: an absent token has to be
    #: refused by the service against a real row rather than by a field error
    #: that says nothing about what went wrong.
    revision = forms.CharField(required=False, widget=forms.HiddenInput())
    #: `Märgi praegune tegevus tehtuks`, offered while the Matter has an open
    #: step the reader can see. The wait this form ends is not a `NextAction`,
    #: so ending it finishes none unless the person ticks this (docs/adr/0126 §2).
    complete_action = completes_current_action_field()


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
        from app.matters.services import normalize_entry_url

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
    from app.matters.services import normalize_overview_title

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
        from app.matters.services import (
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
        from app.matters.services import (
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


def _external_position_organisation_field() -> forms.ModelChoiceField:
    """`Organisatsioon` — one institution, from the one catalogue, required.

    The `Adressaat` control's shape with one difference, and the difference is
    the whole product rule: there is no named blank option, because «Määramata»
    is not an answer to *whose position is this* (`attach_organisation_picker`).

    ``required=False`` at field level and refused in `clean` instead, so the
    sentence a person reads is `EXTERNAL_POSITION_NEEDS_ORGANISATION` rather
    than Django's generic one — and so that a panel answered only through the
    typed box, which is the «this body is not in your catalogue» case, is not
    refused before the two halves have been read together.
    """
    from app.organisations.models import Organisation

    return forms.ModelChoiceField(
        label="Organisatsioon",
        queryset=Organisation.objects.none(),
        required=False,
        widget=OrganisationRadioSelect(attrs={"class": "chip__input"}),
    )


def _external_position_link_field() -> forms.CharField:
    """`Link` — where the position was published, if it was published anywhere.

    A `CharField` rather than a `URLField`, exactly as `provider_link_field` is
    one: the rule belongs to
    `app.matters.services.normalize_external_position_url`, which is what the
    service enforces, and letting Django's own validator answer first would give
    one refused address two different sentences depending on which layer caught
    it.
    """
    return forms.CharField(
        label="Link",
        required=False,
        max_length=EXTERNAL_POSITION_URL_MAX_LENGTH,
        widget=forms.TextInput(
            attrs={
                "class": "field__input field__input--compact",
                "inputmode": "url",
                "autocomplete": "off",
                "placeholder": "https://…",
            }
        ),
    )


def _external_position_summary_field() -> forms.CharField:
    """`Seisukoht` — what the other organisation actually said, in writing.

    Optional on its own and **one of the three answers to the source rule**: a
    member association's two-sentence reply, or what an official said on the
    telephone, is a complete record with no file and no published address
    behind it. It was `Selgitus` and a caption under a link before this, which
    is what made ordinary written feedback unrecordable (docs/adr/0084 §2, §3,
    amended 2026-09-16).

    Three rows rather than two, because the question changed: a caption under a
    link is one line, and a position somebody received is a short paragraph. It
    is still bounded at `EXTERNAL_POSITION_SUMMARY_MAX_LENGTH` — a box that
    invited pages would make this record a second, worse copy of the document
    that belongs beside it.
    """
    return forms.CharField(
        label="Seisukoht",
        required=False,
        max_length=EXTERNAL_POSITION_SUMMARY_MAX_LENGTH,
        widget=forms.Textarea(
            attrs={
                "class": "field__input field__input--compact",
                # Four rather than three. `Seisukoht` is now the only substantive
                # box on both creation panels — what `Juristi märkus` used to
                # take a share of is written here — so the box is the height of a
                # short paragraph rather than of a caption (docs/adr/0095 §3).
                "rows": 4,
                "placeholder": "nt toetab eelnõu, kuid soovib pikemat üleminekuaega",
            }
        ),
    )


def _external_position_lawyer_note_field() -> forms.CharField:
    """`Juristi märkus` — this office's own reading of what somebody else said.

    Optional, bounded, and **structurally separate from `Seisukoht`** rather than
    a second paragraph inside it. Before this column a lawyer's assessment had
    two homes: appended to the position, where the file recorded the ministry as
    having said it, or a `Märge` that then said nothing about which position it
    was about. The first is the serious one — a professional record that
    attributes this office's criticism to the body being criticised is a record
    that lies (docs/adr/0091 §4).

    **It satisfies nothing.** The source rule counts the position, the address
    and the file; a save whose only content is this is refused exactly as an
    empty one is, because a record of Koda's opinion of something nobody can read
    is a record of nothing.
    """
    return forms.CharField(
        label="Juristi märkus",
        required=False,
        max_length=EXTERNAL_POSITION_LAWYER_NOTE_MAX_LENGTH,
        widget=forms.Textarea(
            attrs={
                "class": "field__input field__input--compact",
                "rows": 2,
                "placeholder": "nt nende põhjendus ei arvesta liikmete kulumõjuga",
            }
        ),
    )


def _external_position_source_label_field() -> forms.CharField:
    """`Allikas` — what to call a collection of answers with no single author.

    «Tööstusettevõtete küsitlus», «Liikmete kirjavastused». Offered on the
    received-feedback panel only, because it is the only kind of record that may
    carry one, and it exists so that a survey of 234 companies does not have to
    be filed under an invented organisation or under one arbitrary respondent
    standing for the rest (docs/adr/0091 §3.3).

    It is not a title and not a summary: it names *where the answers came from*,
    so the chronology row has an author to print. A record that needs more than a
    short name needs an organisation or a file.
    """
    return forms.CharField(
        label="Allikas",
        required=False,
        max_length=EXTERNAL_POSITION_SOURCE_LABEL_MAX_LENGTH,
        widget=forms.TextInput(
            attrs={
                "class": "field__input field__input--compact",
                "autocomplete": "off",
                "placeholder": "nt Tööstusettevõtete küsitlus",
            }
        ),
    )


#: What `Seotud kaasamine` posts when it is left on «jääb samaks» — the option a
#: correction form offers only when the position answers a round this reader
#: may not see (restricted below the Matter, or taken off the file). The form
#: cannot name that round, and without this a correction of the date or the text
#: would post the empty choice and clear a relation the person never touched
#: (ENG-047).
ENGAGEMENT_UNCHANGED = "jaab-samaks"


class _EngagementChoiceField(forms.ModelChoiceField):
    """A `Kaasamine` from the reader's own list, or «leave the stored one alone».

    The second answer exists only where a form says so: `accepts_unchanged` is
    off by default and switched on per instance by the correction form, and only
    when the record's stored round is hidden from this reader. Anywhere else —
    `Lisa tagasiside` above all, which records a new position and has no stored
    round to keep — `jaab-samaks` is an id the list does not hold and is refused
    as an invalid choice: a 400 with a field error, not a value that reached a
    query (JSEC-001, ENG-046).
    """

    accepts_unchanged = False

    def to_python(self, value: Any) -> Any:
        if value == ENGAGEMENT_UNCHANGED and self.accepts_unchanged:
            return ENGAGEMENT_UNCHANGED
        # Otherwise the queryset lookup refuses it like any unknown id.
        return super().to_python(value)

    def validate(self, value: Any) -> None:
        if value == ENGAGEMENT_UNCHANGED and self.accepts_unchanged:
            return
        super().validate(value)


def _external_position_engagement_field() -> forms.ModelChoiceField:
    """`Seotud kaasamine` — the round this position answered, where it answered one.

    Optional and empty by default, and the empty label says so in words rather
    than with a dash: the commonest external position is unsolicited, and a
    control whose blank option read «—» would look like a question somebody
    forgot to answer (docs/adr/0084 §4).

    The queryset is narrowed per instance, in `__init__`, to this Matter's
    engagements as *this reader* may see them. It is the field's own queryset
    and not only its rendered choices, because that is what validates a posted
    id: a crafted POST naming a consultation on another file, or one restricted
    below the Matter, is refused by the field before the service's own
    cross-Matter check ever runs (AUTH-003).
    """
    from app.matters.models import MatterEngagement

    return _EngagementChoiceField(
        label="Seotud kaasamine",
        queryset=MatterEngagement.objects.none(),
        required=False,
        empty_label="Ei ole seotud kaasamisega",
        widget=SELECT_WIDGET,
    )


class ExternalPositionFieldsMixin:
    """What both `Väline seisukoht` forms share: the catalogue, the date, the source.

    Two forms, because recording a position and correcting one are different
    transactions with different services — and one set of questions, because a
    record must be correctable into exactly the shapes it could have been
    created in. A second spelling of the source rule is a second place for it to
    drift, and the day the two disagreed would be the day a correction accepted
    a position the panel would have refused (docs/adr/0084 §2).

    The source is **one of three** — the written `Seisukoht`, a public address,
    or an attached file — and the two forms differ only in where the third one
    is counted from: an upload control the person is holding, or the link table
    the record already carries (docs/adr/0084 §3, amended 2026-09-16).
    """

    fields: dict[str, forms.Field]
    cleaned_data: dict[str, Any]
    add_error: Any
    errors: Any
    is_bound: bool

    #: Whether this surface may ask for an `Allikas` — true only on `Muuda` of
    #: a received row (`ExternalPositionEditForm`), false everywhere else.
    #:
    #: A property of the *form*, not of a posted value: `Lisa tagasiside`
    #: (`FeedbackForm`) has no such box (docs/adr/0095 §4), so a POST carrying
    #: `source_label` to it is a value that did not come off a page. The
    #: service refuses an `Allikas` off `RECEIVED` again under the row lock,
    #: because a form is not a boundary (docs/adr/0091 §3.3).
    allows_source_label: bool = False
    #: Whether this surface records feedback somebody sent **to this office**,
    #: and may therefore name nobody.
    #:
    #: Deliberately not `allows_source_label`. That flag answers «does this
    #: form offer an `Allikas` box», which docs/adr/0095 §4 turned off on
    #: creation — and reading it as «may the author be absent» is what made the
    #: received-feedback panel go on demanding an organisation after the rule
    #: changed. Two questions, two flags (OWNER-01, docs/adr/0101). On
    #: `Lisa tagasiside` it is decided per save, from the stated provenance.
    author_is_optional: bool = False

    #: Whether this surface asks the date at a precision, or asks for one day.
    #:
    #: `Muuda` keeps the four chips, because a record stated as «kevadel 2019» has
    #: to be correctable back into exactly what it is; the creation form
    #: (`Lisa tagasiside`, two panels before docs/adr/0170) dropped them,
    #: because a lawyer writing up feedback that arrived this week is answering
    #: a day and was being asked to classify it first
    #: (docs/adr/0095 §3).
    #:
    #: It is read where the period is *resolved*, not only where it is drawn: a
    #: form that offers no precision control has no precision fields at all, so a
    #: crafted `..._precision=QUARTER` reaches a form that cannot see it and the
    #: record stores `EXACT` (docs/adr/0095 §5).
    offers_precision: bool = True

    #: Where the organisation radio group stops being chips and starts being
    #: searchable tail. `None` on a form with no viewer — no usage to rank by
    #: means no shortlist, and everything is a chip.
    organisation_split: int | None = None
    organisation_offered: list[Any] = []

    @property
    def organisation_chip_choices(self) -> list[Any]:
        offered = list(cast(Any, self)["organisation"])
        return offered if self.organisation_split is None else offered[: self.organisation_split]

    @property
    def organisation_tail_choices(self) -> list[Any]:
        if self.organisation_split is None:
            return []
        return list(cast(Any, self)["organisation"])[self.organisation_split :]

    @property
    def member_mark(self) -> Any:
        """`Liige`'s bound field where the panel has one, and `None` where it does not.

        A property rather than `{% if form.source_is_member %}` in the template,
        because a declared field is not an attribute on the form — the metaclass
        moves it into `base_fields` — so that test would be an `AttributeError`
        silenced into «false» and the checkbox would simply never render.
        """
        return cast(Any, self)["source_is_member"] if "source_is_member" in self.fields else None

    @property
    def precision_chips(self) -> list[dict[str, Any]]:
        return _precision_chips(cast(Any, self), f"{EXTERNAL_POSITION_PREFIX}_precision")

    def clean_organisation_name(self) -> str:
        return clean_typed_organisation_name(self.cleaned_data.get("organisation_name"))

    def _clean_external_position(self, *, has_file: bool) -> dict[str, Any]:
        """The three rules the service will enforce, reported beside the boxes.

        Stated here as well as in `app.matters.services` and not *instead* of
        it. A form is what one browser was shown and a POST is what arrives, so
        the service is the boundary; this is where a person sees the refusal
        under the control that caused it, with everything they typed still in
        the other ones (docs/adr/0084 §3).
        """
        from app.matters.services import (
            EXTERNAL_POSITION_NEEDS_ORGANISATION,
            EXTERNAL_POSITION_NEEDS_SOURCE,
            normalize_external_position_url,
        )

        cleaned = self.cleaned_data

        # 1. Whose position it is. An organisation, from either half of the
        #    picker — or, on received feedback only, the `Allikas` naming the
        #    collection of answers it came from. Which of the two sentences a
        #    person reads depends on which answers are actually available to
        #    them, because «vali organisatsioon» on a survey of 234 companies is
        #    the refusal that made somebody invent one (docs/adr/0091 §3.3).
        named = bool(cleaned.get("organisation")) or bool(
            (cleaned.get("organisation_name") or "").strip()
        )
        label = (cleaned.get("source_label") or "").strip()
        cleaned["source_label"] = label
        # Received feedback may name nobody at all: neither an organisation nor
        # an `Allikas`. A lawyer writing down what a member said on the phone
        # has neither, and a form that refuses to save until one of them exists
        # is what puts invented names on files (OWNER-01, docs/adr/0101). A
        # *discovered* position still needs an author, because an unattributed
        # published opinion is an anonymous claim (docs/adr/0091 §3.3).
        if not self.author_is_optional and not named:
            self.add_error("organisation_name", EXTERNAL_POSITION_NEEDS_ORGANISATION)

        # The lawyer's own note, trimmed the way the service trims it — and
        # deliberately **not** read by rule 4 below. A record holding only this
        # office's comment about a position nobody can read is refused exactly as
        # an empty one is (docs/adr/0091 §4).
        cleaned["lawyer_note"] = (cleaned.get("lawyer_note") or "").strip()

        # 2. The address, through the service's own door, so a hostile scheme is
        #    refused here in the words it is refused in everywhere.
        raw_url = (cleaned.get("url") or "").strip()
        url = ""
        if raw_url:
            # On `Muuda`, the address the record holds is not refused for
            # carrying userinfo — a historical row is not rewritten — while a
            # newly typed or changed one is (owner decision D10).
            record = getattr(self, "record", None)
            try:
                url = normalize_external_position_url(raw_url, stored=getattr(record, "url", None))
            except DomainError as error:
                self.add_error("url", str(error))
            else:
                cleaned["url"] = url

        # 3. The written position, trimmed the way the service trims it, so the
        #    two cannot disagree about whether three spaces are a position.
        summary = (cleaned.get("summary") or "").strip()
        cleaned["summary"] = summary

        # 4. A source — the text, the address, or the file. Reported on
        #    `summary` because that is the first of the three on the screen and
        #    the one a person most often meant to have filled; the other two are
        #    named in the sentence itself, which is how one refusal points at
        #    three controls without being printed three times. Suppressed while
        #    the address is already refused on its own field, so a hostile URL
        #    gets one sentence about what is wrong with it rather than two.
        if not summary and not url and not has_file and not self.errors.get("url"):
            self.add_error("summary", EXTERNAL_POSITION_NEEDS_SOURCE)

        # The date control's answer, resolved to an anchor and a precision.
        #
        # **Or, on a panel with no precision control, the day itself.** The four
        # period fields are not on such a form, so there is nothing for
        # `external_position_period` to read and nothing a POST can put there:
        # a save carrying `..._precision=QUARTER` is answered by a form that
        # never declared the field, and `EXACT` is what the record stores. An
        # emptied box is still `None`, still `EXACT`, and still reads «kuupäev
        # teadmata» — the one thing the simplified control did not give up
        # (docs/adr/0095 §3, `matters_external_position_undated_is_exact`).
        if self.offers_precision:
            anchor, precision = external_position_period(cast(Any, self))
        else:
            anchor, precision = cleaned.get("stated_on"), DatePrecision.EXACT.value
        # Any period is accepted — past, today or ahead (docs/adr/0121 §3).
        cleaned["stated_on_value"] = anchor
        cleaned["stated_on_precision"] = precision
        return cleaned


#: The two answers to *how did this reach us*, as `+ Kaasamine · Lisa tagasiside`
#: asks them (docs/adr/0091 amendment of 2026-10-15). The stored values are the
#: existing provenances; only the question's wording is new.
FEEDBACK_PROVENANCE_CHOICES = [
    (ExternalPositionProvenance.RECEIVED.value, "Saadeti Kojale"),
    (ExternalPositionProvenance.DISCOVERED.value, "Avaldatud mujal"),
]
#: Refused when `Lisa tagasiside` does not say how the position reached Koda.
FEEDBACK_NEEDS_PROVENANCE = "Vali, kas seisukoht saadeti Kojale või avaldati mujal."
#: Refused when a position linked to Koda's own round claims «Avaldatud mujal».
FEEDBACK_LINKED_ROUND_IS_RECEIVED = (
    "Kaasamisele saadud tagasiside on Kojale saadetud. Vali «Saadeti Kojale» "
    "või kustuta seotud kaasamine."
)
FEEDBACK_POSITION_HELP = (
    "Siia saad lisada nii koja liikmete tagasisidet kui ka teiste liitude, "
    "organisatsioonide ja asutuste seisukohti, ettepanekuid ja tähelepanekuid."
)
# Deliberately no sentence about the three-source rule here: docs/adr/0095 §3
# took it off the panel, and the refusal names all three when it applies.


class FeedbackForm(ExternalPositionFieldsMixin, forms.Form):
    """`+ Kaasamine · Lisa tagasiside` — every position recorded on a Teema.

    **One door, the same record.** It replaces three doors — `Meile saadetud
    tagasiside` and `Teiste arvamus` under `+ Arvamus / tagasiside`, and the
    round-only `Lisa tagasiside` — and writes the same `MatterExternalPosition`
    through the same `_record_external_position` and `record_external_position`
    (docs/adr/0091 and 0167, amendments of 2026-10-15). Files, correction
    history, visibility and search are the record's own and did not move.

    * `Organisatsioon` — the shared «otsi või lisa asutus» picker. **Optional
      for «Saadeti Kojale»**: received feedback may name nobody — a caller who
      gave no name is not an invented organisation (docs/adr/0101). **Required
      for «Avaldatud mujal»**: an unattributed published opinion is an
      anonymous claim (docs/adr/0091 §3.3);
    * `Kuidas seisukoht meieni jõudis?` — **required, no default**: «Saadeti Kojale»
      (`RECEIVED`) or «Avaldatud mujal» (`DISCOVERED`). The person states the
      provenance; it is never inferred (docs/adr/0091 §3.2). The radio replaces
      the chip that used to state it;
    * `Liige` — only with «Saadeti Kojale» (the page hides it otherwise). This
      form refuses it on the other provenance, and so do the service and the
      `CHECK` — the three defences of docs/adr/0095 §4;
    * `Seotud kaasamine` — optional, this Matter's rounds as this reader may see
      them, open ones first and finished ones marked «lõpetatud». **Never
      preselected by guess**: only an explicit `Tehtud` on a wait names one
      (`step_launch`). A linked round fixes the provenance at «Saadeti Kojale»
      — an answer to Koda's own consultation was sent to Koda — and the first
      answer to an open round finishes its wait; later answers are recorded
      against it and an identical repeat is refused (docs/adr/0167 §2). A
      position with no round touches no wait;
    * `Seisukoht`, `Link`, files — **at least one of the three**, any
      combination (docs/adr/0084 §3, amended 2026-09-16): a published position
      may be only its address, a position paper only its PDF. `Seisukoht`
      carries help text saying it may hold a member's feedback or another
      organisation's published view;
    * `Kuupäev` — opening on today, clearable.

    **No `Märkus`** (owner's review, 2026-10-12): the field is not declared, so
    a crafted `lawyer_note=` has nowhere to go. Rows that already carry one keep
    it and are corrected through `Muuda`, which still asks.
    """

    use_required_attribute = False

    allows_source_label = False
    #: Decided per save in `clean`, from the stated provenance: received
    #: feedback may name nobody (docs/adr/0101), a published opinion may not.
    author_is_optional = True
    offers_precision = False
    panel_slug = "kaasamise_tagasiside"

    organisation = _external_position_organisation_field()
    organisation_name = _typed_organisation_field("Uus organisatsioon")
    provenance = marks_required(
        forms.ChoiceField(
            label="Kuidas seisukoht meieni jõudis?",
            choices=FEEDBACK_PROVENANCE_CHOICES,
            required=False,
            widget=forms.RadioSelect(attrs={"class": "chip__input"}),
        )
    )
    source_is_member = forms.BooleanField(
        label="Liige",
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "chip__input"}),
    )
    engagement = _EngagementChoiceField(
        label="Seotud kaasamine",
        queryset=MatterEngagement.objects.none(),
        required=False,
        empty_label="Ei ole seotud kaasamisega",
        widget=SELECT_WIDGET,
    )
    summary = _external_position_summary_field()
    stated_on = EstonianDateField(
        label="Kuupäev",
        required=False,
        widget=EstonianDateInput(),
        initial=timezone.localdate,
    )
    url = _external_position_link_field()
    attachments = workspace_attachments("id_kaasamise_tagasiside_failid")

    def __init__(
        self,
        *args: Any,
        matter: Any = None,
        viewer: Any = None,
        open_rounds: list[Any] | None = None,
        choices: OrganisationChoices | None = None,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("auto_id", f"id_{self.panel_slug}_%s")
        super().__init__(*args, **kwargs)
        self.fields["summary"].help_text = FEEDBACK_POSITION_HELP
        attach_organisation_picker(self, viewer=viewer, choices=choices)
        field = cast(Any, self.fields["engagement"])
        #: How many open rounds this reader may attach feedback to.
        self.open_round_count = 0
        #: How many rounds in all — open, or finished and still taking later
        #: answers (docs/adr/0167 §2). With none the round field is not drawn.
        self.round_count = 0
        if matter is not None:
            from app.matters.engagement_replies import answerable_rounds

            # The field's own queryset is what validates a posted id: this
            # Matter's tracked rounds that this reader may see, open or
            # finished. Nothing else is accepted.
            field.queryset = answerable_rounds(viewer, matter).order_by("-created_at")
            if open_rounds is None:
                rows = list(field.queryset)
                rounds = [round_ for round_ in rows if round_.feedback_closed_at is None]
                finished = [round_ for round_ in rows if round_.feedback_closed_at is not None]
            else:
                rounds = list(open_rounds)
                finished = list(field.queryset.filter(feedback_closed_at__isnull=False))
            self.open_round_count = len(rounds)
            self.round_count = len(rounds) + len(finished)

            def label(round_: Any, *, done: bool) -> str:
                text = (
                    f"{round_.title} · {round_.display_date}"
                    if round_.display_date
                    else round_.title
                )
                return f"{text} · lõpetatud" if done else text

            field.choices = [
                ("", "Ei ole seotud kaasamisega"),
                *((str(round_.pk), label(round_, done=False)) for round_ in rounds),
                *((str(round_.pk), label(round_, done=True)) for round_ in finished),
            ]
        # A round named on arrival (`Tehtud` on a wait) fixes the provenance.
        if not self.is_bound and self.initial.get("engagement"):
            self.initial["provenance"] = ExternalPositionProvenance.RECEIVED.value

    @property
    def round_is_linked(self) -> bool:
        """Whether the form names a valid round now — the provenance is then fixed.

        Bound, it is the *cleaned* round, so a foreign or removed id that the
        field refused does not lock the provenance on the re-rendered form.
        """
        if self.is_bound:
            return getattr(self, "cleaned_data", {}).get("engagement") is not None
        return bool(self["engagement"].value())

    @property
    def provenance_is_implied(self) -> bool:
        """Whether a drawn «Saadeti Kojale» came from the round, not from the person.

        The page clears an implied answer again when the round is cleared, and
        keeps one the person chose (docs/adr/0170 §3). Unbound, a linked round
        was named by `Tehtud`, so the answer is implied. Bound, it is implied
        unless the person posted «Saadeti Kojale» themselves: the page posts
        `provenance_implied=1` while the radio holds an answer only the round
        gave (static/js/ux.js), and a round saved with no answer or with the
        refused «Avaldatud mujal» is drawn as «Saadeti Kojale» by this form,
        not by the person (2026-10-17 audit, JQA-004).
        """
        if not self.round_is_linked:
            return False
        if not self.is_bound:
            return True
        received = ExternalPositionProvenance.RECEIVED.value
        posted = self.data.get(self.add_prefix("provenance"))
        return posted != received or self.data.get("provenance_implied") == "1"

    @property
    def round_choices_state(self) -> str:
        """The rounds this form offers, as the panel's `data-draft-state`.

        An unsaved draft is carried across another panel's save only into a
        form that offers the same rounds (static/js/app.js `keepDrafts`). A
        draft typed before the first round existed has no `Seotud kaasamine`,
        so carried onto a Teema that now has one it could not link the answer
        `Tehtud` asks it to; it is shown as «Salvestamata sisu» instead
        (2026-10-17 audit, JQA-002).
        """
        field = cast(Any, self.fields["engagement"])
        return " ".join(sorted(str(value) for value, _label in field.choices if value))

    @property
    def shown_provenance(self) -> str:
        """The provenance the radio is drawn with — never a checked, disabled radio.

        With a round linked it is «Saadeti Kojale», whatever was posted: the
        other answer is drawn disabled and must not also be drawn checked,
        because a disabled input posts nothing and the next `Salvesta` would
        save an answer nobody could see (independent review of #455, P2-2).
        """
        if self.round_is_linked:
            return ExternalPositionProvenance.RECEIVED.value
        return str(self["provenance"].value() or "")

    @property
    def member_is_checked(self) -> bool:
        """`Liige` drawn ticked only beside a shown «Saadeti Kojale».

        The stylesheet hides the box otherwise, so a ticked-but-hidden box on a
        refused form would post a mark the person cannot see.
        """
        received = ExternalPositionProvenance.RECEIVED.value
        return bool(self["source_is_member"].value()) and self.shown_provenance == received

    def clean(self) -> dict[str, Any]:
        from app.matters.services import EXTERNAL_POSITION_MEMBER_IS_RECEIVED_ONLY

        super().clean()
        cleaned = self.cleaned_data
        received = ExternalPositionProvenance.RECEIVED.value
        discovered = ExternalPositionProvenance.DISCOVERED.value
        # 1. How it reached Koda — stated, never inferred (docs/adr/0091 §3.2).
        #    A linked round is Koda's own consultation, so its answer was sent
        #    to Koda; «Avaldatud mujal» with a round is refused, not rewritten.
        if cleaned.get("engagement") is not None:
            if cleaned.get("provenance") not in ("", None, received):
                self.add_error("provenance", FEEDBACK_LINKED_ROUND_IS_RECEIVED)
            else:
                cleaned["provenance"] = received
        elif not cleaned.get("provenance"):
            self.add_error("provenance", FEEDBACK_NEEDS_PROVENANCE)
        # 2. Whose position, by provenance: only a published opinion must name
        #    its author (docs/adr/0091 §3.3, docs/adr/0101). With no answer yet
        #    the provenance refusal above is the one sentence shown.
        self.author_is_optional = cleaned.get("provenance") != discovered
        # 3. The organisation, the address and the three-source rule — the
        #    sibling panels' own checks, unchanged (docs/adr/0084 §3).
        cleaned = self._clean_external_position(
            has_file=bool(cleaned.get("attachments")),
        )
        # 4. `Liige` belongs to received feedback alone (docs/adr/0095 §4).
        if cleaned.get("source_is_member") and cleaned.get("provenance") != received:
            self.add_error("source_is_member", EXTERNAL_POSITION_MEMBER_IS_RECEIVED_ONLY)
        return cleaned


class ExternalPositionEditForm(ExternalPositionFieldsMixin, forms.Form):
    """`Muuda` on a recorded `Väline seisukoht`. The same questions, no files.

    **No upload control, deliberately.** Correcting the metadata of a position
    and adding a second piece of evidence to it are different acts with
    different audit trails, and a correction form that also captured bytes would
    make «what changed» unanswerable from one event. The files a position
    already carries are read on its chronology row through the ordinary
    `DocumentLink` projection and are not re-posted here — so a correction can
    never silently detach one either (docs/adr/0084 §8).

    That is also why the source rule reads the link table rather than a box: a
    position whose source is an attached document may have its address emptied
    and stay sourced, and so may one whose `Seisukoht` says what the ministry
    wrote — but a correction that empties the last of the three unsources the
    record and is refused. `app.matters.services.correct_external_position`
    decides that under the row lock; this form only needs to know whether to
    print the sentence.

    ``revision`` is the version the form was filled from, carried through the
    round trip so the service can refuse a save whose record has moved on. The
    same hidden field `EntryEditForm` and `WebsiteOverviewLinkForm` carry, for
    the same reason.
    """

    use_required_attribute = False

    organisation = _external_position_organisation_field()
    organisation_name = _typed_organisation_field("Uus organisatsioon")
    url = _external_position_link_field()
    summary = _external_position_summary_field()
    lawyer_note = _external_position_lawyer_note_field()
    source_label = _external_position_source_label_field()
    #: `Liige`, correctable where it is answerable.
    #:
    #: The box was on the capture form and on no other surface: a tick was
    #: saved, never displayed and never editable, so one made by mistake was
    #: permanent and one made on purpose could not be confirmed. It is shown on
    #: the row now and it is corrected here (QA-014).
    #:
    #: Removed below on anything that is not received feedback, for the reason
    #: `source_label` is: «this came from a member» answers *who wrote to us*,
    #: and a position found published somewhere was not written to us at all
    #: (docs/adr/0095 §4).
    source_is_member = forms.BooleanField(
        label="Liige",
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "chip__input"}),
    )
    engagement = _external_position_engagement_field()
    stated_on = EstonianDateField(
        label="Seisukoha kuupäev",
        required=False,
        widget=EstonianDateInput(),
    )
    revision = forms.CharField(required=False, widget=forms.HiddenInput())

    def __init__(
        self,
        *args: Any,
        record: Any = None,
        viewer: Any = None,
        choices: OrganisationChoices | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.record = record
        # **What this record may be corrected into is what it already is.**
        #
        # `Allikas` is offered exactly when the row is received feedback, and
        # `provenance` is not on this form at all. A correction form that could
        # move it would let one press turn feedback a member sent us into an
        # opinion we found somewhere — a change to *how the file learned
        # something*, made silently, on a record whose whole point is provenance.
        # Correcting a mis-filing is recording the position again under the right
        # chip; there is no delete, so both rows stay, which is the honest history
        # of one (docs/adr/0091 §3.5).
        #
        # The rule is `EngagementForm`'s, read the other way round: an editor must
        # not be able to write a shape its creating surface cannot.
        self.allows_source_label = bool(record is not None and record.is_received)
        # Per record, like the label: a correction may leave received feedback
        # naming nobody, and may not do that to a discovered position.
        self.author_is_optional = self.allows_source_label
        if not self.allows_source_label:
            del self.fields["source_label"]
            del self.fields["source_is_member"]
        attach_external_position_precision(self, record=record)
        attach_organisation_picker(self, viewer=viewer, choices=choices)
        set_external_position_engagements(
            self, matter=getattr(record, "matter", None), viewer=viewer
        )
        self._offer_the_unseen_engagement(record)

    def _offer_the_unseen_engagement(self, record: Any) -> None:
        """Keep a stored round this reader cannot see, unless they choose otherwise.

        The list holds the rounds this reader may see. A position answering one
        they may not — restricted below the Matter, or taken off the file — would
        open on «Ei ole seotud kaasamisega», and saving a corrected date would
        clear the relation as a side effect. So such a form opens on one more
        option, «jääb samaks», which names nothing about the round and keeps it;
        choosing «Ei ole seotud» or a visible round is still a real choice
        (ENG-047).
        """
        stored = getattr(record, "engagement_id", None)
        field = cast(Any, self.fields["engagement"])
        self.keeps_unseen_engagement = bool(
            stored and not field.queryset.filter(pk=stored).exists()
        )
        if not self.keeps_unseen_engagement:
            return
        field.accepts_unchanged = True
        field.choices = [
            (ENGAGEMENT_UNCHANGED, "Seotud kaasamine jääb samaks (seda siin ei kuvata)"),
            *list(field.choices),
        ]
        if not self.is_bound:
            self.initial["engagement"] = ENGAGEMENT_UNCHANGED

    def clean_engagement(self) -> Any:
        value = self.cleaned_data.get("engagement")
        if value == ENGAGEMENT_UNCHANGED and not self.keeps_unseen_engagement:
            # Offered only where a stored round is hidden from this reader; a
            # crafted post of the word anywhere else is not a choice the form made.
            raise forms.ValidationError("Valige korrektne väärtus.")
        # **A published position does not answer a round** (docs/adr/0170 §3).
        # `correct_external_position` refuses a `DISCOVERED` row a round it did
        # not already hold; asked here too, so the person reads the refusal under
        # `Seotud kaasamine` rather than above the form (JUX-012). The round the
        # row already carries stays choosable, as the service keeps it.
        if (
            value is not None
            and value != ENGAGEMENT_UNCHANGED
            and self.record is not None
            and self.record.provenance == ExternalPositionProvenance.DISCOVERED
            and value.pk != self.record.engagement_id
        ):
            from app.matters.services import EXTERNAL_POSITION_ROUND_ANSWER_IS_RECEIVED

            raise forms.ValidationError(EXTERNAL_POSITION_ROUND_ANSWER_IS_RECEIVED)
        return value

    @property
    def shows_source_label(self) -> bool:
        """Whether the template draws the `Allikas` box.

        A property rather than the template testing for the field, because a
        template that reached for a deleted field would render an empty label and
        no control — which reads as a box that failed to load rather than as a
        question this record is not asked.
        """
        return "source_label" in self.fields

    def clean(self) -> dict[str, Any]:
        super().clean()
        # Whether this record is *already* sourced by a document, read from the
        # link table rather than from a control. A correction that empties the
        # address of a position carrying a file is an ordinary correction; one
        # that empties the address of a position carrying nothing else is the
        # record being unsourced, and is refused.
        has_file = self.record is not None and self.record.document_links.exists()
        return self._clean_external_position(has_file=has_file)


def set_external_position_engagements(
    form: forms.Form, *, matter: Any, viewer: Any, engagements: list[Any] | None = None
) -> None:
    """Point `Seotud kaasamine` at this Matter's consultations, as this reader sees them.

    The field's **queryset**, not only its rendered choices: that is what
    validates a posted id, so a crafted POST naming a `Kaasamine` on another
    Matter — or one restricted below the Matter this reader may open — is
    refused by the field itself. The service's own cross-Matter check stays
    where it is, because a form is not a boundary (AUTH-003, docs/adr/0038).

    ``engagements`` is the page's one reading of that same set, where a caller has
    it. It fills the *rendered choices* only; the queryset above is untouched and
    is still what validates, so sharing the list costs nothing in authorization
    and saves one identical read per extra control. A caller passing nothing gets
    the lazy queryset it always got (docs/adr/0091 §3.5).

    A form built without a Matter keeps the empty queryset the field declares,
    which is «no round to relate this to» and is the correct answer for a form
    that does not know which file it is on.
    """
    from app.matters.models import MatterEngagement

    field = cast(Any, form.fields["engagement"])
    if matter is None:
        return
    field.queryset = (
        MatterEngagement.objects.filter(matter=matter).visible_to(viewer).order_by("-created_at")
    )
    if engagements is not None:
        # The named blank option, restated. Assigning `choices` replaces Django's
        # iterator, and the iterator is what would otherwise have put
        # `empty_label` in front — so «Ei ole seotud» has to be written here or an
        # unrelated record would read as a question somebody forgot to answer
        # (`MatterCreateForm.__init__` states the same rule for `Adressaat`).
        field.choices = [
            ("", field.empty_label),
            *((engagement.pk, str(engagement)) for engagement in engagements),
        ]


class StageSelect(forms.Select):
    """The `Uus hetkeseis` select, with each option's stage *key* on the option.

    The option's value is the row's primary key, which is what the form posts;
    the key is what `Märgi ka menetluse kulgu` is offered by
    (`MatterProgressForm.phase_offers_json`, docs/adr/0128 §1). Read off the
    instance the choice iterator already holds, so drawing it costs no query.
    """

    def create_option(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        option = super().create_option(*args, **kwargs)
        instance = getattr(option.get("value"), "instance", None)
        if instance is not None:
            option["attrs"]["data-stage-key"] = instance.key
        return option


class _OfferedStageIterator(ModelChoiceIterator):
    """The field's offered stages, in the order offered — or the queryset when none was given."""

    def __iter__(self) -> Iterator[Any]:
        offered = getattr(self.field, "offered", None)
        if offered is None:
            yield from super().__iter__()
            return
        if self.field.empty_label is not None:
            yield ("", self.field.empty_label)
        for stage in offered:
            yield self.choice(stage)

    def __len__(self) -> int:
        offered = getattr(self.field, "offered", None)
        if offered is None:
            return super().__len__()
        return len(offered) + (1 if self.field.empty_label is not None else 0)


class NextStageChoiceField(forms.ModelChoiceField):
    """`Uus hetkeseis` — offered in the file's likely order, accepted from the whole vocabulary.

    The order is `app.matters.stage_episodes.offered_next_stages`: where the
    file is heading first, the road back last (docs/adr/0131 §7). It is an
    order and nothing more. Validation is over every active stage, so a list
    drawn before a colleague moved the file can never refuse a correct answer,
    and an unusual move is still one save rather than a trip to `Muuda teemat`.

    A stage that ends the Matter says so in its own option — «Jõustunud —
    lõpetab teema» — because pressing `Salvesta` on it closes the file
    (docs/adr/0131 §10). No dialog, no second confirmation.
    """

    iterator = _OfferedStageIterator

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.offered: list[Any] | None = None

    def offer(self, stages: list[Any] | None) -> None:
        self.offered = None if stages is None else list(stages)
        self.widget.choices = self.choices

    def label_from_instance(self, obj: Any) -> str:
        return stage_choice_label(obj)


class ReopenForm(forms.Form):
    """«Ava uuesti» — which `Hetkeseis` the reopened Matter is in (docs/adr/0131 §12).

    **Required, and never `Määramata`**: a reopened file is current work, and a
    current period always names its stage. Offered in the order
    `offered_reopening_stages` gives — the file's own procedure from its start —
    and a stage that would close the Matter again is neither offered nor
    accepted; the service refuses it as well, because a form is not a boundary.
    """

    stage = NextStageChoiceField(
        label="Uus hetkeseis",
        queryset=StageVocabulary.objects.none(),
        required=True,
        empty_label="Vali hetkeseis",
        error_messages={"required": "Vali hetkeseis, millega teema uuesti avatakse."},
        widget=forms.Select(attrs={"class": "field__input field__input--compact"}),
    )
    #: Whether the `Arvamuse tähtaeg` the file closed with is current work again.
    #: Unticked by default: closing answered nothing, and reopening must not
    #: quietly make an old deadline late again. Unticked, it ends as «lõppes
    #: teema sulgemisega» and stays in the deadline's history
    #: (`app/matters/response_deadlines.py`).
    keep_response_deadline = forms.BooleanField(required=False)

    def __init__(self, *args: Any, offered: list[Any] | None = None, **kwargs: Any) -> None:
        kwargs.setdefault("auto_id", "id_taasava_%s")
        super().__init__(*args, **kwargs)
        set_choices(
            self,
            "stage",
            active_stages().exclude(key__in=TERMINAL_STAGE_KEYS),
        )
        cast(NextStageChoiceField, self.fields["stage"]).offer(offered)


class KodaOpinionForm(forms.Form):
    """`+ Koja arvamus` — the Chamber's own opinion went out, and here it is.

    **A second door onto `Submission`, never a second record of one.** Koda's own
    opinion has been `Submission` since the foundational schema — the canonical
    record of what was sent, to whom, when, with which exact bytes — and ADR 0061
    put the surface that manages it on `Dokumendid`. What the first lawyer test
    found is that a lawyer working a file on the Teema page could not see the
    step at all: sending the opinion is the centre of the workflow, and the way to
    record it was a filtered document list on another tab, behind a collapsed
    block, in two acts (upload the file, then register the send). So this panel
    asks the four questions that act has and posts to
    `register_sent_opinion_on_open_matter`, which is the same service the
    `Dokumendid` form already posts to. No `KodaOpinion` model, no second
    statistic, no second withdrawal path (lawyer feedback 13, docs/adr/0091 §6).

    **Four questions, and each of them is a fact a send really has.**

    `Kuupäev` — required, never in the future, and never inferred. Recording a
    send that already happened is not the same act as pressing send, and the
    blank that used to mean *now* produced `Arvamus välja <today>` about letters
    whose date nobody supplied (R2-01, ADR 0061's 2026-09-11 amendment).

    `Fail` — required, and exactly one. What was sent is the point; a Submission
    marked SENT with no final evidence is a claim the database itself refuses.
    The bytes go through the ordinary upload / `Document` / immutable
    `DocumentVersion` pipeline under `DocumentRole.KODA_SUBMISSION_FINAL`, and
    **uploading a file here is not what asserts the send** — pressing this button
    is, which is why the two are one transaction rather than one act
    (docs/adr/0091 §6.2).

    `Adressaadid` — required, at least one, and **opening on the Matter's
    `Saatja`.** docs/adr/0091 §6.3 refused a default on the ground that an
    opinion at second reading goes to a committee rather than to the ministry
    that sent the draft. That is true, and it is an argument against a default
    the save applies silently rather than against one somebody can see: what it
    produced in use was a panel whose commonest answer had to be hunted out of a
    catalogue every single time. The senders are ticked in the control before
    anything is saved, where they read as a suggestion that can be removed,
    replaced and added to (docs/adr/0078 §2, docs/adr/0095 §1).

    **The default never writes anything.** `Matter.source_organisations` is not
    touched by this save and is not read back from it. `SubmissionRecipient` and
    `Saatja` are two facts about two different acts, and an opinion sent to three
    committees leaves the Teema's senders exactly as they were.

    **And it is applied to an unbound form only.** Re-rendering a refused save
    means showing what somebody posted; reapplying the default there would
    resurrect a recipient they had just removed.

    `Kokkuvõte` — optional, and **in place of `Pealkiri`.** The box that asked
    for a name got the file's name, nothing, or a sentence trimmed to fit a
    heading, while what a colleague opening the file next year wants is what the
    Chamber argued. So this asks for that instead, and it lands in
    `Submission.summary` rather than in `title`.

    **The record still has an identity and nothing invents one.**
    `Submission.title` is the uploaded file's own name — which is where
    `add_matter_koda_opinion` has taken it from whenever the old title box was
    left blank, so nothing about the derivation is new. Nothing is read out of
    the file's *contents*, nothing is generated, and no headline is cut from the
    first characters of the summary (docs/adr/0095 §2).

    **No `Liik` and no `Kanal` here.** `SubmissionKind` keeps every value and
    `Dokumendid` keeps offering them; what this panel writes is
    `FORMAL_OPINION`, which is what «Koja arvamus» means. A channel is
    bookkeeping a lawyer can add on the submission's own surface, and asking for
    it here would put two optional text boxes in front of the four required
    answers — the friction this panel exists to remove.

    **Several per Matter is the ordinary case**, and nothing here is unique: an
    opinion on the VTK, one on the draft, one during Riigikogu proceedings and one
    on the revised text are four sends and four Submissions. There is no
    `Matter.final_opinion` and this panel does not invent one (ADR 0061,
    docs/adr/0091 §6.4).
    """

    use_required_attribute = False

    #: `Saadetud failid` — every file that went out with this opinion.
    #:
    #: One or more (docs/adr/0144 §5): a signed container, a container and an
    #: explanatory annex, several files sent together. All of them belong to the
    #: one `Submission` — the first is its `final_version`, the rest its further
    #: sent files — and never to one opinion each.
    #:
    #: **A signed container is an ordinary answer**, and `accept` offers it:
    #: what went out of the Chamber is often the `.asice` itself, and that
    #: container — not a PDF taken out of it — is the record of what was sent
    #: (docs/adr/0125).
    #:
    #: There is no `Töödokumendid` box any more: working documents are added
    #: where the lawyer keeps them, and on a sent opinion's row afterwards
    #: (docs/adr/0129 §7, docs/adr/0144 §5).
    upload = marks_required(
        MultipleFileField(
            label="Saadetud failid",
            required=False,
            widget=MultipleFileInput(
                attrs={"class": "visually-hidden", "id": "id_koja_arvamus_fail"}
            ),
        )
    )
    #: `Kokkuvõte` — what this opinion says, in the lawyer's own words.
    #:
    #: **It replaces `Pealkiri` and it is not a headline.** A lawyer who has just
    #: sent an opinion knows what the Chamber argued and does not know what to
    #: call it, and the box that asked for a name was answered with the file's
    #: name, with nothing, or with a sentence trimmed to fit a heading. A
    #: colleague opening the file next year wants the first of those least
    #: (docs/adr/0095 §2).
    #:
    #: **The record still has an identity, and it is a fact rather than a guess.**
    #: `Submission.title` is untouched, still `NOT NULL`, and is the uploaded
    #: file's own name — `add_matter_koda_opinion` has taken it from there
    #: whenever this box was left blank since the panel was written, so nothing
    #: about how the identity is derived is new. Nothing is read out of the
    #: file's contents, nothing is generated, and no headline is cut from the
    #: first characters of this box.
    #:
    #: Optional, because an opinion that went out is a fact worth recording
    #: whether or not somebody has time to summarise it, and a required box here
    #: would be the friction this panel exists to remove.
    summary = forms.CharField(
        label="Kokkuvõte",
        required=False,
        max_length=EXTERNAL_POSITION_SUMMARY_MAX_LENGTH,
        widget=forms.Textarea(
            attrs={
                "class": "field__input field__input--compact",
                "rows": 4,
                "placeholder": "nt toetame eelnõu, kuid palume pikemat üleminekuaega",
            }
        ),
    )
    #: Where the `Adressaadid` shortlist stops and the searchable tail begins.
    #: `None` on a form with no viewer — no usage to rank by means no shortlist,
    #: and everything is a chip.
    recipients_split: int | None = None

    #: `+`'s half of the `Adressaadid` control: a body the catalogue does not
    #: hold yet, named rather than found.
    #:
    #: Same field, same rule and the same resolver as `Saatja` and `Adressaat`
    #: (`_typed_organisation_field`, `resolve_addressee`): typing is a query, `+`
    #: is a proposal, and only the save creates — inside its own transaction, so
    #: a refusal further down leaves no institution behind (docs/adr/0073).
    recipient_name = _typed_organisation_field("Uus adressaat")
    #: `Adressaadid` — who it was sent to, from the one shared catalogue.
    #:
    #: Checkboxes and a multiple field, because one letter really does go to two
    #: bodies at once — a ministry and the committee that asked for it — which is
    #: what `SubmissionRecipient` has always been able to hold.
    #:
    #: The queryset is the whole catalogue: every institution is a valid
    #: recipient, and narrowing it to a shortlist would refuse a correct answer
    #: given through the search control.
    recipients = marks_required(
        forms.ModelMultipleChoiceField(
            label="Adressaadid",
            queryset=Organisation.objects.none(),
            required=False,
            widget=OrganisationCheckboxSelect(attrs={"class": "chip__input"}),
        )
    )
    #: `Märgi praegune tegevus tehtuks` — when sending this opinion was the open
    #: step, the save finishes it (COMPLETED, never superseded) rather than
    #: leaving the lawyer to write a second `Mida tegid?` about the same act.
    #: Unticked unless the person ticks it (docs/adr/0126 §2).
    complete_action = completes_current_action_field()
    #: `Uus hetkeseis` — the file moves on once the opinion is out (docs/adr/0131 §5).
    #:
    #: Optional, and the same control `+ Märge` offers, in the same order. The
    #: opinion was written in the period the file was in, so it reads there in
    #: `Teema käik` and the new period begins after it — an opinion on the idea
    #: is not an opinion «in» the consultation it triggered.
    stage = NextStageChoiceField(
        label="Uus hetkeseis",
        queryset=StageVocabulary.objects.none(),
        required=False,
        empty_label="Jätan muutmata",
        blank=True,
        widget=StageSelect(attrs={"class": "field__input field__input--compact"}),
    )
    #: `Sulge teema ja lõpeta ka järelkontroll`, drawn after a refused closure (docs/adr/0146 §8).
    confirm_follow_up_closure = follow_up_closure_field()
    sent_on = marks_required(
        EstonianDateField(
            label="Saatmise kuupäev",
            required=False,
            widget=EstonianDateInput(),
            #: Today, and visibly. An opinion is written up on the day it goes out
            #: far more often than not, and the default is in the box where it can be
            #: read and changed — which is the one shape docs/adr/0078 §2 allows a
            #: date default to take. What is refused is the *server* supplying one:
            #: an emptied box is a refusal naming the missing day, never a stamp
            #: (`clean_sent_on`, R2-01).
            initial=timezone.localdate,
        )
    )

    def __init__(
        self,
        *args: Any,
        matter: Any = None,
        viewer: Any = None,
        choices: OrganisationChoices | None = None,
        next_stages: list[Any] | None = None,
        ai_will_write: bool = False,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("auto_id", "id_koja_arvamus_%s")
        super().__init__(*args, **kwargs)
        self.matter = matter
        # While «Mida koda ütles» is on, a Kokkuvõte left empty is written by AI
        # once the opinion is sent and read (owner, 16.12.2026). The caller knows
        # which helpers are on, so the form asks nothing.
        if ai_will_write:
            from app.ai_helpers import koda_said

            widget = self.fields["summary"].widget
            widget.attrs = {
                **widget.attrs,
                "placeholder": f"{widget.attrs['placeholder']} {koda_said.AI_WILL_WRITE}",
            }
        set_choices(self, "stage", active_stages())
        cast(NextStageChoiceField, self.fields["stage"]).offer(next_stages)
        # Validation against the whole catalogue; the rendered order is the
        # **page's own** reading, which is the same usage ranking the `Saatja`
        # and `Adressaat` controls already use — so a ministry this reader writes
        # to weekly is a chip rather than a search.
        #
        # It shares `read_organisation_choices` with the two feedback panels
        # rather than calling `addressees_by_usage` for itself. That helper ranks
        # the *addressee* direction alone, which is marginally apter for a
        # recipient shortlist and costs two more queries on a page that is
        # already reading the same catalogue; the shared ranking is «bodies this
        # reader's own Matters involve», which is as good an answer to «who does
        # this office write to» and is already in hand (docs/adr/0091 §3.5).
        reading = choices if choices is not None else read_organisation_choices(viewer)
        set_choices(self, "recipients", Organisation.objects.order_by("name"))
        field = cast(Any, self.fields["recipients"])
        shortlist, tail = reading.shortlist_and_tail()
        self.recipients_offered = [*shortlist, *tail]
        field.choices = [
            (organisation.pk, organisation.name) for organisation in self.recipients_offered
        ]
        # The recorded spellings, so «MKM» finds the ministry through an alias
        # rather than through a similarity score — now read by the picker's own
        # search box rather than only by the browser's in-page find
        # (docs/adr/0073, `OrganisationSpellings`).
        cast(Any, field.widget).alias_terms = reading.alias_terms
        # Where the shortlist stops and the searchable tail begins, computed here
        # because a template cannot slice on a primary key. The same two
        # properties the feedback panels feed the picker with, over a checkbox
        # group instead of a radio group — which the control never has to be told,
        # because a checkbox and a radio already behave as «several» and «one».
        self.recipients_split = len(shortlist) if reading.ranked_for_a_reader else None
        # **`Adressaadid` opens holding the Teema's `Saatja`**, and only opens
        # holding it.
        #
        # docs/adr/0091 §6.3 refused a default here, on the ground that an opinion
        # at second reading goes to a committee rather than to the ministry that
        # sent the draft — which is true, and is an argument against a *silent*
        # default rather than against a visible one. What it produced in use was a
        # panel whose commonest answer, by a distance, had to be found in a
        # catalogue and ticked every single time. The suggestion is now in the
        # control before anything is saved, where it can be read, removed and
        # replaced, which is the one shape docs/adr/0078 §2 allows a default to
        # take (docs/adr/0095 §1).
        #
        # **Unbound only.** A bound form is re-rendering what somebody posted,
        # and reapplying the default there would resurrect a recipient they had
        # just removed and then watched a refusal take them back to. What was
        # submitted is what comes back.
        #
        # **And it is a form default, never a write.** Nothing here touches
        # `Matter.source_organisations`; `SubmissionRecipient` and `Saatja`
        # remain two facts, and saving an opinion to three bodies leaves the
        # Teema's senders exactly as they were (docs/adr/0095 §1).
        if not self.is_bound and matter is not None and "recipients" not in self.initial:
            field.initial = [organisation.pk for organisation in matter.source_organisations.all()]

    @property
    def recipients_chip_choices(self) -> list[Any]:
        """The addressees offered on screen without being searched for."""
        offered = list(cast(Any, self)["recipients"])
        return offered if self.recipients_split is None else offered[: self.recipients_split]

    @property
    def recipients_tail_choices(self) -> list[Any]:
        """Every other institution, reachable through the search rather than drawn."""
        if self.recipients_split is None:
            return []
        return list(cast(Any, self)["recipients"])[self.recipients_split :]

    def clean_sent_on(self) -> Any:
        """A send is never in the future. The record says what happened.

        The same rule and deliberately the same sentence as
        `RegisterSentOpinionForm`'s, because it is the same act asked on a
        different page — two wordings for one refusal is two things to learn.
        """
        from app.submissions.services import SENT_DATE_IN_THE_FUTURE

        value = self.cleaned_data.get("sent_on")
        if value is not None and value > timezone.localdate():
            raise forms.ValidationError(SENT_DATE_IN_THE_FUTURE)
        return value

    def clean(self) -> dict[str, Any]:
        """The three required answers, each refused on its own control.

        `required=False` on every field and the refusals here, for the reason
        `NextActionForm` gives: with the HTML `required` attribute present a
        browser refuses to submit and reports nothing, so the button silently
        does nothing. The server states which answer is missing instead, beside
        the box that is missing it.
        """
        cleaned = super().clean() or {}
        if not cleaned.get("upload"):
            self.add_error("upload", "Lisa fail, mis välja saadeti.")
        if cleaned.get("sent_on") is None and not self.errors.get("sent_on"):
            self.add_error("sent_on", "Märgi, mil kuupäeval arvamus välja saadeti.")
        # At least one addressee, **counting one somebody is naming for the first
        # time**. `+` writes into `recipient_name` rather than into the checkbox
        # group, so reading only the group would refuse a save whose single
        # answer is a body the catalogue does not hold yet — which is the case
        # the control was added for (docs/adr/0073, docs/adr/0095 §1).
        if not cleaned.get("recipients") and not (cleaned.get("recipient_name") or "").strip():
            self.add_error("recipients", "Vali vähemalt üks adressaat.")
        return cleaned

    def clean_recipient_name(self) -> str:
        """Collapse the typed name. Resolve nothing, create nothing.

        `app.matters.services.resolve_addressee` decides what it means, inside
        the save's own transaction — the same rule `Saatja`, `Adressaat` and both
        feedback panels use.
        """
        return clean_typed_organisation_name(self.cleaned_data.get("recipient_name"))


class _AnchorField(forms.ChoiceField):
    """`Asukoht` — a select of what is drawn now, accepting any rail key back.

    The options are the rail as the panel saw it, and the rail can move before
    the save arrives: a `Koja arvamus` recorded meanwhile adds an item, one
    corrected changes its key. Refusing the save for that would lose what the
    person typed over something they did not do. An anchor that names nothing
    drawn is not an error anywhere — the rail places such a step by its date
    (`app/matters/legal_process.py` `_place_added_steps`) — so any short key is
    accepted, and the length is the column's.
    """

    widget = forms.Select(attrs={"class": "field__input"})

    def valid_value(self, value: Any) -> bool:
        return isinstance(value, str) and len(value) <= 80


class TimelineStepsForm(forms.Form):
    """`Muuda kulgu` — which phases this file's rail shows, and when.

    **Not a Django formset, and deliberately.** A formset brings management
    fields, prefixes, ordering, deletion and an `empty_form`, and what this panel
    is is a short fixed list of checkboxes and date boxes over a vocabulary the
    *server* chose. The phases come from the pattern, not from the POST, so there
    is nothing for a management form to manage — and a crafted extra row has
    nowhere to land rather than needing to be refused.

    **The pattern's phases and no others.** A `Määrus` is not offered
    `Riigikogus`, for the same reason `+ Märge`'s `Etapp` select is not: a
    control offering it invites somebody to record a phase the procedure does not
    have (`app/matters/process_phases.py`).

    **A phase that actually happened is not given a date box.** Where the file
    records a `Menetluse areng` in a phase, that record dates it — so the panel
    shows the day and says where it comes from rather than offering a second
    place to type it. That is the whole of «reuse rather than duplicate»: the box
    exists only where there is nothing to reuse.

    **And the steps the pattern did not draw** (docs/adr/0119). Each step a
    person added carries its own name, `Täpsus` composer, place and `Eemalda`,
    under a prefix of its own id; `+ Lisa samm` is one more such group under
    ``uus``. These rows *are* per-record, unlike the phases — but they are the
    Matter's own rows read through `visible_to`, so a crafted id still has
    nowhere to land: a field that was never built is never cleaned.
    """

    use_required_attribute = False

    #: Which version of the stored steps this panel was opened on, carried
    #: through the round trip so a save filled from an older one is refused
    #: rather than posted over somebody else's (`timeline_steps_revision_token`).
    #: `required=False` for the reason every other revision field here gives.
    revision = forms.CharField(required=False, widget=forms.HiddenInput())

    #: The prefix of `+ Lisa samm`'s own fields.
    NEW_PREFIX = "uus"
    #: The prefix of one added step's fields, before its id.
    ADDED_PREFIX = "samm"
    #: What the position select calls the start of the rail.
    START_LABEL = "Algusesse"

    def __init__(
        self,
        *args: Any,
        phases: Any = None,
        rows: Any = None,
        current_phase: str = "",
        anchored: Any = None,
        revision: str = "",
        added: Any = None,
        positions: Any = None,
        placed_after: Any = None,
        records: Any = None,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("auto_id", "id_kulg_%s")
        #: QA-04: the recorded facts that date a phase, per phase key, as dicts
        #: ``{"display", "description", "edit_url"}`` — shown beside the phase's
        #: own date box so the panel says which of the two a person is editing.
        self.records = dict(records or {})
        if revision:
            kwargs.setdefault("initial", {})
            kwargs["initial"] = {**kwargs["initial"], "revision": revision}
        super().__init__(*args, **kwargs)
        #: The steps a person added to this file's rail, in the order the
        #: rail reads them (docs/adr/0119).
        self.added = list(added or ())
        #: Every item drawn on the rail now, as ``(key, label)`` in its order —
        #: what `Asukoht` offers to place a step after.
        self.positions = list(positions or ())
        #: Which item each added step follows *as drawn*, by its rail key. The
        #: stored anchor can name something no longer drawn; the select opens
        #: on what the person sees, and a save that leaves it alone keeps the
        #: stored one (`added_steps`).
        self.placed_after = dict(placed_after or {})
        self._add_step_fields()
        #: The pattern's nodes, in its own order. Empty when the file is read
        #: against no procedure, and the panel then has nothing to offer.
        self.nodes = list(phases.pattern.nodes) if phases and phases.pattern else []
        #: The phase the file's `Hetkeseis` places it on. It cannot be taken
        #: off the rail: the header would go on saying `Kooskõlastusringil`
        #: while the rail no longer drew that phase at all, and the unanchored
        #: deadline — which reads *beside the current phase* — would fall back
        #: to sorting after every undated future one (QA-009).
        self.current_phase = current_phase or ""
        #: Phases pinned by a canonical dated fact (`anchored_phase_keys`).
        self.anchored = frozenset(anchored or ())
        stored = dict(rows or {})
        #: What each phase row holds now, so a save that leaves a date box as
        #: it was keeps the period it states (`steps`).
        self._stored_rows = stored
        for node in self.nodes:
            key = node.phase_key
            row = stored.get(key)
            # **The box means «show», because that is how it reads.** A ticked
            # box that *removes* a step is the one shape of this control
            # somebody gets backwards, and the cost of getting it backwards is
            # a phase silently off the rail. The column stores `hidden` — the
            # absence of a row is the default — and `steps()` inverts once,
            # here, where both spellings are visible together.
            protected = self._protection(key)
            field = forms.BooleanField(
                label=node.label,
                required=False,
                initial=True if protected else (not row.hidden if row is not None else True),
            )
            if protected:
                # Disabled rather than merely unticked: a disabled field takes
                # its value from `initial` and ignores the POST entirely, so a
                # crafted one cannot remove it either. The panel says why in a
                # word beside the chip rather than in a dialog.
                field.disabled = True
                field.help_text = protected
            self.fields[f"{key}__shown"] = field
            self.fields[f"{key}__date"] = EstonianDateField(
                label="Kuupäev",
                required=False,
                widget=EstonianDateInput(),
                initial=row.occurs_on if row is not None else None,
            )

    def _position_choices(self, *, without: str = "") -> list[tuple[str, str]]:
        """`Asukoht`'s options: the start, then «pärast» every drawn item."""
        return [
            ("", self.START_LABEL),
            *((key, f"Pärast: {label}") for key, label in self.positions if key != without),
        ]

    def _add_step_fields(self) -> None:
        """The fields for each added step, and for `+ Lisa samm`.

        **The shared `Täpsus` composer, one per step** — `_precision_fields`
        under the step's own prefix, so a quarter stated here is the same
        stored period as a quarter stated anywhere else (docs/adr/0079 §1).
        """
        from app.matters.models import TIMELINE_STEP_TITLE_MAX_LENGTH

        for row in self.added:
            prefix = self._prefix_for(row)
            self.fields[f"{prefix}__title"] = forms.CharField(
                label="Nimetus",
                max_length=TIMELINE_STEP_TITLE_MAX_LENGTH,
                required=False,
                initial=row.title,
                widget=forms.TextInput(
                    attrs={"class": "field__input", "list": "kulg-sammud", "autocomplete": "off"}
                ),
            )
            group = _precision_fields(prefix, date_label="Kuupäev")
            for name, value in period_initial(
                prefix, row.occurs_on, row.occurs_on_precision
            ).items():
                group[name].initial = value
            self.fields.update(group)
            self.fields[f"{prefix}__after"] = _AnchorField(
                label="Asukoht",
                required=False,
                choices=self._position_choices(without=row.rail_key),
                initial=self.placed_after.get(row.rail_key, row.after_key),
            )
            self.fields[f"{prefix}__remove"] = forms.BooleanField(label="Kustuta", required=False)

        new = self.NEW_PREFIX
        self.fields[f"{new}__title"] = forms.CharField(
            label="Nimetus",
            max_length=TIMELINE_STEP_TITLE_MAX_LENGTH,
            required=False,
            widget=forms.TextInput(
                attrs={"class": "field__input", "list": "kulg-sammud", "autocomplete": "off"}
            ),
        )
        self.fields.update(_precision_fields(new, date_label="Kuupäev"))
        # At the end of the rail unless somebody says otherwise: the one place
        # that is never between two things the person did not mean to separate.
        self.fields[f"{new}__after"] = _AnchorField(
            label="Asukoht",
            required=False,
            choices=self._position_choices(),
            initial=self.positions[-1][0] if self.positions else "",
        )

    def _prefix_for(self, row: Any) -> str:
        return f"{self.ADDED_PREFIX}{row.pk.hex}"

    @property
    def added_rows(self) -> list[dict[str, Any]]:
        """What the template draws for each added step."""
        drawn: list[dict[str, Any]] = []
        for row in self.added:
            prefix = self._prefix_for(row)
            drawn.append(
                self._composer(prefix)
                | {
                    "row": row,
                    "title": row.title,
                    "display_date": row.display_date,
                    "title_field": self[f"{prefix}__title"],
                    "after_field": self[f"{prefix}__after"],
                    "remove_field": self[f"{prefix}__remove"],
                    "has_errors": any(
                        name.startswith(prefix) for name in (self.errors if self.is_bound else {})
                    ),
                }
            )
        return drawn

    @property
    def new_step(self) -> dict[str, Any]:
        """What the template draws for `+ Lisa samm`."""
        new = self.NEW_PREFIX
        return self._composer(new) | {
            "title_field": self[f"{new}__title"],
            "after_field": self[f"{new}__after"],
            "open": self.is_bound and any(name.startswith(new) for name in self.errors),
        }

    def _composer(self, prefix: str) -> dict[str, Any]:
        return {
            "chips": _precision_chips(self, f"{prefix}_precision"),
            "date_field": self[f"{prefix}_date"],
            "month_field": self[f"{prefix}_month"],
            "quarter_field": self[f"{prefix}_quarter"],
            "year_field": self[f"{prefix}_year"],
        }

    @property
    def title_suggestions(self) -> list[str]:
        """The phase vocabulary, offered as a datalist and never enforced.

        A standard step is typed the standard way when somebody wants it — `VTK`
        on a `Määrus` file whose pattern has none — and anything else is
        accepted as typed: `Komisjoni istung`, a second `Kooskõlastusring`
        (docs/adr/0119 §1).
        """
        from app.matters.process_phases import PHASES

        return [phase.label for phase in PHASES]

    #: Why a phase cannot be taken off this file's rail, in the panel's words.
    CURRENT_PHASE_REASON = "praegune etapp"
    ANCHORED_PHASE_REASON = "kirjas olev kuupäev"
    #: The same reason on `Jõustumine`, where the anchor is a commencement record
    #: and the box below is the roadmap's estimate (QA-04 review, B5): «kirjas
    #: olev kuupäev» right above «Eeldatav jõustumine» read as two dates for one box.
    ANCHORED_COMMENCEMENT_REASON = "jõustumise kirje on olemas"

    def _protection(self, key: str) -> str:
        """Why this phase may not be removed, or "" when it may."""
        from app.matters.process_phases import PHASE_JOUSTUMINE

        if key and key == self.current_phase:
            return self.CURRENT_PHASE_REASON
        if key in self.anchored:
            if key == PHASE_JOUSTUMINE:
                return self.ANCHORED_COMMENCEMENT_REASON
            return self.ANCHORED_PHASE_REASON
        return ""

    @property
    def rows(self) -> list[dict[str, Any]]:
        """What the template draws: one entry per phase, in the pattern's order."""
        drawn: list[dict[str, Any]] = []
        for node in self.nodes:
            key = node.phase_key
            drawn.append(
                {
                    "key": key,
                    "label": node.label,
                    "shown_field": self[f"{key}__shown"],
                    "date_field": self[f"{key}__date"],
                    "protected": self._protection(key),
                    # A period set on the rail, in its own words — the box
                    # beside it can only show the period's first day.
                    "period": self._period_note(key),
                    # QA-04 (R4-11, R4-12): what is recorded for this phase. The
                    # box beside them is the roadmap's estimate and nothing else;
                    # a record is corrected in its own editor, at its precision.
                    "records": self.records.get(key, ()),
                }
            )
        return drawn

    def clean(self) -> dict[str, Any]:
        """Explicit roadmap dates must run in the procedure's own order.

        A lawyer could set `Kooskõlastusring 01.12` and `Valitsuses 25.09` and
        get a left-to-right time rail reading December before September. The
        rail does not reorder the phases — a legal process has the order it has
        — so the drawing was simply false, and nothing said so (QA-010).

        Only *explicit* dates are compared, and only against each other. A
        phase somebody has not dated makes no claim, and a file that went back
        to an earlier phase is not describing its roadmap out of order: that is
        history, it belongs in `Teema käik`, and these boxes are not where it is
        recorded.

        The error lands on the box that is out of order and the rest of the
        panel comes back as it was typed, so nothing has to be re-entered.
        """
        from app.workflow.lateness import period_end_for

        cleaned = super().clean() or self.cleaned_data
        # Each phase's **period**: a box left at its stored anchor keeps the
        # stored precision (`steps`), so *2027* is compared as the whole year
        # and never as its first day (docs/adr/0100, amendment of 2026-10-26).
        seen: list[tuple[str, Any]] = []
        for node in self.nodes:
            key = node.phase_key
            when = cleaned.get(f"{key}__date")
            if when is None:
                continue
            start = when
            end = period_end_for(when, self._precision_kept(key, when))
            for earlier_label, earlier_start in seen:
                if end < earlier_start:
                    self.add_error(
                        f"{key}__date",
                        f"{node.label} ei saa olla varem kui {earlier_label}.",
                    )
                    break
            else:
                seen.append((node.label, start))
        self._clean_added_steps(cleaned)
        return cleaned

    def _clean_added_steps(self, cleaned: dict[str, Any]) -> None:
        """Each added step needs a name, and a period it can build.

        A new step with nothing typed is no step at all and adds nothing. One
        with a date but no name is refused on the name, because a rail column
        with a date under no label says nothing a reader can use.

        The periods are built here, once, through `_period_anchor` — the same
        normalisation every other composer on the product goes through — and
        a half-stated one is refused on the control it belongs to.
        """
        self._periods: dict[str, tuple[Any, str]] = {}
        anchors: dict[str, str] = {}
        for row in self.added:
            prefix = self._prefix_for(row)
            if cleaned.get(f"{prefix}__remove"):
                continue
            if not (cleaned.get(f"{prefix}__title") or "").strip():
                self.add_error(f"{prefix}__title", "Sammul peab olema nimetus.")
            self._periods[prefix] = self._period(prefix)
            anchors[row.rail_key] = cleaned.get(f"{prefix}__after") or ""

        new = self.NEW_PREFIX
        title = (cleaned.get(f"{new}__title") or "").strip()
        period = self._period(new)
        if title:
            self._periods[new] = period
        elif period[0] is not None:
            self.add_error(f"{new}__title", "Sammul peab olema nimetus.")

        # **A step cannot follow itself**, however many steps round. Two
        # added steps each placed after the other would draw wherever the
        # fallback put them, which is neither place anybody chose.
        for key in anchors:
            seen = {key}
            anchor = anchors[key]
            while anchor in anchors:
                if anchor in seen:
                    row = next(one for one in self.added if one.rail_key == key)
                    self.add_error(
                        f"{self._prefix_for(row)}__after",
                        "Samm ei saa asuda iseenda järel.",
                    )
                    break
                seen.add(anchor)
                anchor = anchors[anchor]

    def _period(self, prefix: str) -> tuple[Any, str]:
        anchor, _end, precision = _period_anchor(self, prefix)
        if anchor is None:
            return None, DatePrecision.EXACT.value
        return anchor, precision

    def added_steps(self) -> list[tuple[Any, str, Any, str, str, bool]]:
        """The cleaned added steps, as `set_timeline_steps` takes them.

        ``(step_id, title, occurs_on, precision, after_key, remove)`` — one per
        added step the panel showed, and one more with ``step_id=None`` when
        `+ Lisa samm` was filled in.

        **An untouched `Asukoht` keeps the stored anchor.** The select opens on
        the item the step follows *as drawn*, which differs from the stored one
        when that anchor is no longer on the rail; saving the panel for some
        other reason must not quietly re-anchor the step.
        """
        answers: list[tuple[Any, str, Any, str, str, bool]] = []
        for row in self.added:
            prefix = self._prefix_for(row)
            if self.cleaned_data.get(f"{prefix}__remove"):
                answers.append((row.pk, row.title, None, DatePrecision.EXACT.value, "", True))
                continue
            after = self.cleaned_data.get(f"{prefix}__after") or ""
            if after == self.placed_after.get(row.rail_key, row.after_key):
                after = row.after_key
            when, precision = self._periods[prefix]
            title = (self.cleaned_data.get(f"{prefix}__title") or "").strip()
            answers.append((row.pk, title, when, precision, after, False))
        new = self.NEW_PREFIX
        if new in self._periods:
            when, precision = self._periods[new]
            answers.append(
                (
                    None,
                    (self.cleaned_data.get(f"{new}__title") or "").strip(),
                    when,
                    precision,
                    self.cleaned_data.get(f"{new}__after") or "",
                    False,
                )
            )
        return answers

    def steps(self) -> list[tuple[str, bool, Any, str]]:
        """The cleaned answers, as `set_timeline_steps` takes them.

        A phase dated by a record still takes the box's date: it is the
        roadmap's *estimate* (`MatterTimelineStep`), never the record, and the
        panel says so beside it (QA-04). The record is corrected in its own
        editor; nothing here writes or hides it.
        """

        answers: list[tuple[str, bool, Any, str]] = []
        for node in self.nodes:
            key = node.phase_key
            # A protected phase is shown whatever arrived. The disabled field
            # already ignores the POST; this says it a second time at the one
            # seam that builds the service call, because «the control was not
            # rendered» is never how a rule is kept here.
            hidden = not self._protection(key) and not self.cleaned_data.get(f"{key}__shown")
            when = self.cleaned_data.get(f"{key}__date")
            # **A period set on the rail survives this panel** (a click on the
            # step, `RailStepDateForm`). The box shows its anchor; saved
            # unchanged, the phase keeps *IV kvartal 2026* rather than turning
            # into the first of October. A day typed here is a day.
            answers.append((key, hidden, when, self._precision_kept(key, when)))
        return answers

    def _period_note(self, key: str) -> str:
        """*II kvartal 2027* for a phase stored as a period; ``""`` for a day."""
        from app.workflow.dates import is_approximate

        row = self._stored_rows.get(key)
        if row is None or row.occurs_on is None or not is_approximate(row.occurs_on_precision):
            return ""
        return row.display_date

    def _precision_kept(self, key: str, when: Any) -> str:
        """The stored precision when the box still holds the stored anchor, else a day."""
        from app.workflow.enums import DatePrecision

        row = self._stored_rows.get(key)
        if row is not None and when is not None and when == row.occurs_on:
            return str(row.occurs_on_precision)
        return DatePrecision.EXACT.value


def rail_date_prefill(
    prefix: str, occurs_on: date | None, precision: str, today: date | None
) -> dict[str, Any]:
    """What the four `Täpsus` controls of a rail step's date editor open on.

    Owner's UX review of 2026-10-26 (docs/adr/0100, amendment of that day):
    clicking a step on `Menetluse kulg` usually records *now*, so an undated
    step opens on today in Europe/Tallinn — `Täpne päev` on today's day, and
    the `Kuu`, `Kvartal` and `Aasta` controls on today's month, quarter and
    year, so switching the chip shows the period already filled in.

    **A recorded date wins.** The controls are filled from it — a day fills
    every control, a month its quarter and year, a quarter its year — and
    never from today; a control the record cannot answer (the day of a month)
    stays empty rather than invented. `period_initial` is applied over this, so
    the chosen chip and the record's own control are exactly what they were.

    Only this editor reads it. The shared composer opens other forms —
    deadlines, commencements, opinions — on whatever *they* pass, unchanged.
    Initial values only: an emptied box posts empty and clears the date, and a
    refused POST re-renders what was posted, never these.
    """
    if occurs_on is None:
        day = today or timezone.localdate()
        source, source_precision = day, DatePrecision.EXACT.value
    else:
        source, source_precision = occurs_on, precision or DatePrecision.EXACT.value
    quarter = str((source.month - 1) // 3 + 1)
    if source_precision in _DAY_PRECISIONS:
        initial: dict[str, Any] = {
            f"{prefix}_date": source,
            f"{prefix}_month": str(source.month),
            f"{prefix}_quarter": quarter,
            f"{prefix}_year": source.year,
        }
    elif source_precision == DatePrecision.MONTH.value:
        initial = {
            f"{prefix}_month": str(source.month),
            f"{prefix}_quarter": quarter,
            f"{prefix}_year": source.year,
        }
    elif source_precision == DatePrecision.QUARTER.value:
        initial = {f"{prefix}_quarter": quarter, f"{prefix}_year": source.year}
    else:
        initial = {f"{prefix}_year": source.year}
    if occurs_on is None:
        initial[f"{prefix}_precision"] = DatePrecision.EXACT.value
    return initial


class RailStepDateForm(forms.Form):
    """A click on one `Menetluse kulg` step: when is it expected?

    **One question, through the one `Täpsus` composer** — a day, or a month,
    quarter or year when that is all anybody knows, stored as the same period
    every other composer on the product stores (`_precision_fields`,
    docs/adr/0079 §1). Empty clears the date. Opened on what the row holds, so
    a step recorded as *IV kvartal 2026* reopens as that quarter and never as an
    invented first of October (`period_initial`); a stored precision the chips
    do not offer keeps its own chip (`kept_precision_choice`).

    ``revision`` is the panel's own token, so this and an open `Muuda kulgu`
    cannot post over each other (`timeline_steps_revision_token`).
    """

    use_required_attribute = False

    PREFIX = "kp"

    revision = forms.CharField(required=False, widget=forms.HiddenInput())

    def __init__(
        self,
        *args: Any,
        occurs_on: date | None = None,
        precision: str = "",
        revision: str = "",
        today: date | None = None,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("auto_id", "id_kulg_%s")
        if revision:
            kwargs.setdefault("initial", {})
            kwargs["initial"] = {**kwargs["initial"], "revision": revision}
        super().__init__(*args, **kwargs)
        #: The stored period, kept as it is while its own «Muutmata» chip stays
        #: chosen: there is no control to rebuild a half-year from.
        self._stored = (occurs_on, precision or DatePrecision.EXACT.value)
        self._kept = kept_precision_choice(*self._stored)
        #: What `_precision_chips` draws: the four, plus the record's own.
        self.precision_choices = precision_choices(self._kept)
        group = _precision_fields(self.PREFIX, date_label="Kuupäev", kept=self._kept)
        initial = {
            **rail_date_prefill(self.PREFIX, occurs_on, precision, today),
            **period_initial(self.PREFIX, occurs_on, precision or DatePrecision.EXACT.value),
        }
        for name, value in initial.items():
            group[name].initial = value
        self.fields.update(group)

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or self.cleaned_data
        if self._kept is not None and cleaned.get(f"{self.PREFIX}_precision") == self._kept[0]:
            self.period = self._stored
            return cleaned
        anchor, _end, precision = _period_anchor(self, self.PREFIX)
        self.period = (anchor, precision if anchor is not None else DatePrecision.EXACT.value)
        return cleaned

    @property
    def composer(self) -> dict[str, Any]:
        prefix = self.PREFIX
        return {
            "chips": _precision_chips(self, f"{prefix}_precision"),
            "date_field": self[f"{prefix}_date"],
            "month_field": self[f"{prefix}_month"],
            "quarter_field": self[f"{prefix}_quarter"],
            "year_field": self[f"{prefix}_year"],
        }


class ProceduralDevelopmentEditForm(forms.Form):
    """`Muuda` on a recorded `Menetluse areng`. What the record says, and nothing else.

    **Four questions, and they are the record's own four.** `Sündmus`, the
    period, and `Juristi märkus` — the whole of what a
    `MatterProceduralDevelopment` stores that a person may correct, and exactly
    what `correct_procedural_development` accepts.

    **Deliberately not `MatterProgressForm` reopened.** That panel asks
    three further questions — `Uus hetkeseis`, `Järgmiseks` / `Millal?` and the
    attachments — and every one of them writes something that is *not* this row.
    A save through it moves `Matter.stage`, supersedes a `NextAction` and
    captures evidence, which is right when a step is being recorded and wrong
    when its sentence is being corrected: a lawyer fixing «Eelnõu jõudis
    Riigikokku» to «Komisjon arutas eelnõu» is not asking for the file's
    `Hetkeseis` to be rewound, and a form that carried the control would let one
    press do it. Those are separately correctable facts with their own surfaces
    and their own audit trails, and the correction of this row leaves them
    exactly as the original operation left them (docs/adr/0091 §5.4,
    docs/adr/0092 §6).

    **No upload control either**, for the reason `ExternalPositionEditForm`
    states: correcting what a development says and adding a second piece of
    evidence to it are different acts with different audit trails, and a
    correction form that also captured bytes would make «what changed»
    unanswerable from one event. The files a development already carries are
    read on its chronology row through the ordinary `DocumentLink` projection and
    are not re-posted here — so a correction can never silently detach one
    either (docs/adr/0084 §8).

    **The day box carries no `initial`, which is the whole difference from the
    panel.** `+ Menetluse areng` opens on today because the common case is
    writing up something just learned, and docs/adr/0078 §2 allows a default
    exactly in that visible, clearable shape. An *editor* inheriting it would
    open an undated development showing today — one `Salvesta` away from storing
    a day nobody ever knew — so the field is declared here without one and
    `development_period_initial` fills the boxes from the record. A row stored as
    `2026-10-01` + `MONTH` reopens on its `Kuu` chip with the day box empty,
    never as `01.10.2026` (docs/adr/0079 §2, §9, `ExternalPositionEditForm`).

    ``revision`` is the version the form was filled from, carried through the
    round trip so the service can refuse a save whose record has moved on. The
    same hidden field `EntryEditForm`, `WebsiteOverviewLinkForm` and
    `ExternalPositionEditForm` all carry, for the same reason.
    """

    use_required_attribute = False

    #: `Tegevus`, and it may be emptied.
    #:
    #: **The label is the panel's own**, so somebody correcting what they typed
    #: reads the same word they answered. It said `Mis menetluses juhtus`,
    #: which is the narrower wording `+ Märge` stopped using in docs/adr/0097 §6,
    #: and then `Mis juhtus?` until `+ Märge` asked `Tegevus` (docs/adr/0124) —
    #: a correction form asking a different question from the capture form is
    #: two vocabularies for one column.
    #:
    #: **Only the label follows.** This editor offers no `Märgi järgmiseks
    #: tegevuseks`: a step the save once wrote is a `NextAction` of its own,
    #: corrected through `Muuda` in `PRAEGUNE TEGEVUS`, and correcting the
    #: sentence here never moves it (docs/adr/0124 §4).
    #:
    #: Optional since docs/adr/0105 §4, and that is what makes this a correction
    #: rather than a one-way door: `+ Märge` writes titleless records, a record
    #: must be correctable into every shape it could have been created in, and a
    #: sentence somebody decides was only restating the file under it has to have
    #: a way out. The row then reads `Märge` and the day, exactly as a titleless
    #: capture does.
    title = forms.CharField(
        label="Tegevus",
        required=False,
        max_length=DEVELOPMENT_TITLE_MAX_LENGTH,
        widget=forms.TextInput(attrs={"class": "field__input field__input--compact"}),
    )
    #: The day it happened, optional, and **without the panel's `initial`**.
    #:
    #: See the class docstring: a default of today on an editor is a stored
    #: «kuupäev teadmata» one press away from becoming a day this application
    #: invented.
    occurred_on = EstonianDateField(
        label="Kuupäev",
        required=False,
        widget=EstonianDateInput(),
    )
    note = forms.CharField(
        label="Juristi märkus",
        required=False,
        widget=forms.Textarea(attrs={"class": "field__input field__input--compact", "rows": "2"}),
    )
    #: `Muuda etappi` — the correction affordance for a phase an older record
    #: already stores, through the edit pattern every other correction uses.
    #:
    #: A `Märge` stopped being filed under a phase when it is written
    #: (docs/adr/0105, amended 2026-09-27), so this is offered only on a record
    #: that carries one: a step filed under the wrong round is moved, or the
    #: phase is cleared. A record with none is offered no control
    #: (`attach_phase_choices`).
    process_phase = forms.ChoiceField(
        label="Etapp",
        required=False,
        choices=(),
        widget=forms.Select(attrs={"class": "field__input field__input--compact"}),
    )
    revision = forms.CharField(required=False, widget=forms.HiddenInput())

    def __init__(self, *args: Any, record: Any = None, phases: Any = None, **kwargs: Any) -> None:
        #: The development being corrected.
        #:
        #: Read for the same one thing the panel reads it for: whether it carries
        #: a precision the control does not otherwise offer, so that correcting
        #: the sentence of a development recorded as *oktoober 2026* does not
        #: rewrite it into a day — and so that a crafted `HALF_YEAR` on a record
        #: that never had one is refused by the field's own choices
        #: (docs/adr/0079 §9).
        self.record = record
        self.phases = phases
        super().__init__(*args, **kwargs)
        attach_development_precision(self, record=record)
        # **The record's own stored phase is always offered, even when the
        # pattern no longer contains it.** A file whose `Õigusakt` was corrected
        # from `Seadus` to `Määrus` has a stored `Riigikogus` that the new pattern
        # does not list, and a select silently dropping it would turn the next
        # ordinary correction of the *title* into a silent clearing of the phase.
        attach_phase_choices(self, phases=phases, keep=getattr(record, "process_phase", ""))

    @property
    def precision_chips(self) -> list[dict[str, Any]]:
        """The `Täpsus` radios, as the template renders every other chip row."""
        return _precision_chips(self, f"{DEVELOPMENT_PREFIX}_precision")

    def clean_title(self) -> str:
        return (self.cleaned_data.get("title") or "").strip()

    def clean(self) -> dict[str, Any]:
        """The period this correction results in.

        **Any period is accepted — past, today or ahead** (docs/adr/0121 §3). A
        correction used to be refused for moving the date past today (ENG-004);
        a `Märge` may now record something planned, and what its date *means*
        is read where it is used (`app.matters.timeline`, `legal_process`).
        """
        cleaned = super().clean() or {}
        anchor, precision = development_period(cast(Any, self))
        cleaned["occurred_on_value"] = anchor
        cleaned["occurred_on_precision"] = precision
        return cleaned


class RecordEvidenceForm(forms.Form):
    """`+ Lisa fail` on a record the file already holds. Files, and nothing else.

    **One question, because only one thing is being added.** A ministry sends the
    revised draft a fortnight after the step was written up, and the file learns
    about another paper that supports a development it already records correctly.
    Nothing about the record is in question, so nothing about the record is on
    this form: no `Sündmus`, no period, no `Juristi märkus`, and no `Hetkeseis` —
    every one of those is a different act with a different audit trail, and the
    surface that corrects them is `Muuda` (`ProceduralDevelopmentEditForm`).

    **Deliberately not a field on that correction form either**, which is the
    rule `ExternalPositionEditForm` states and this is the other half of: a
    correction form that also captured bytes would make «what changed»
    unanswerable from one event, and a correction that re-posted the files could
    silently detach one. Keeping them apart is what lets the audit say which act
    happened (docs/adr/0084 §8).

    **At least one file, and the refusal says so.** `workspace_attachments` is
    `required=False` because on every other panel the files are optional beside a
    record being written. Here they *are* the record being written, and a save
    with an empty picker is a person who meant to choose something — an operation
    that quietly wrote nothing and answered 200 would be the page telling them it
    worked.

    ``record`` is the development this form belongs to, read for one thing: a
    chronology may show a dozen of these and Django would give every picker the
    same `id`, which is enough to make a `<label for>` reach the wrong control —
    the collision `workspace_attachments` exists to warn about.
    """

    use_required_attribute = False

    #: Which record family this picker belongs to, for the control's `id` only.
    #: A class attribute rather than an argument, so the two subclasses below
    #: are the whole list of surfaces that offer this act and a third is a
    #: deliberate line of code.
    slug = "kirje"

    attachments = marks_required(workspace_attachments("id_kirje_toend_failid"))

    def __init__(self, *args: Any, record: Any = None, **kwargs: Any) -> None:
        self.record = record
        if record is not None:
            # Per record, so the refusal's `…_error` paragraph that Django's
            # `aria-describedby` points at is as unique as the control is.
            kwargs.setdefault("auto_id", f"id_{self.slug}_{record.pk}_%s")
        super().__init__(*args, **kwargs)
        if record is not None:
            # `workspace_attachments` puts its id on the *widget*, so that is
            # where the per-record one has to go too — `auto_id` would not reach
            # it (`ExternalPositionEditForm`).
            cast(Any, self.fields["attachments"].widget).attrs["id"] = (
                f"id_{self.slug}_{record.pk}_toend_failid"
            )

    def clean_attachments(self) -> list[Any]:
        files = self.cleaned_data.get("attachments") or []
        if not files:
            raise forms.ValidationError("Vali vähemalt üks fail.")
        return list(files)


class DevelopmentEvidenceForm(RecordEvidenceForm):
    """`+ Lisa fail` on a recorded `Menetluse areng`."""

    slug = "menetluse_areng"


class ExternalPositionEvidenceForm(RecordEvidenceForm):
    """`+ Lisa fail` on a recorded `Väline seisukoht`.

    The position panel captured files only at the moment of capture, so an
    association that sends its position paper a week after somebody wrote down
    what it said on the telephone had nowhere on the file to put it: `Muuda`
    deliberately does not take bytes, and there was no second act. This is that
    act, and it is the same one `Menetluse areng` has had since docs/adr/0091
    §5.4 (QA-021).
    """

    slug = "valine_seisukoht"


class EngagementEvidenceForm(RecordEvidenceForm):
    """`+ Lisa fail` on a `Kaasamine` still collecting answers.

    A survey export or a member's letter arrives while the round is open, and
    the round could take files only when it was created or finished. Adding one
    finishes nothing (historical regression, UX-006 / F-017).
    """

    slug = "kaasamine"


#: The longest `Selgitus` a closure takes: a short account, not a document.
CLOSURE_EXPLANATION_MAX_LENGTH = 2000


class CompactClosureForm(forms.Form):
    """`Lõpeta teema` — why Koda is finished with this file, and optionally what happened.

    **Restored by docs/adr/0131's amendment of 2026-10-25**, after §11 retired
    it: a Matter is Koda's work on an issue, and that work can end while the
    external process stands anywhere — a ministry dropping its draft after
    meetings, an informal discussion that needs nothing more, no common
    position. A terminal `Hetkeseis` still closes too; this is the direct door.

    Two questions and the confirmation every closing door asks:

    * `Põhjus` — **required, and chosen already**: «Koda ei tegele edasi», so a
      straightforward file closes with one press. Only the dispositions a
      lawyer finishing a file would say (`CLOSURE_CHOICES`).
    * `Selgitus` — optional, plain text: what happened and why Koda is done.
      It is `Matter.disposition_reason`, and `Teema käik` reads it in full.
    * `Lisa failid` — optional, any number: the evidence for *this* closure —
      the ministry's letter saying the draft was dropped. Validated, stored
      and tied to the closing act together with it (docs/adr/0131, closure
      files amendment; `workspace.close_matter_from_workspace`).
    * `confirm_follow_up_closure` — drawn only after a refusal that names the
      live work this closure would end (docs/adr/0152).

    **No date, participant, institution, stage or opinion field**, and no
    `Märgi töövõiduks`: closing records that Koda stopped, never that an
    opinion went out, that a win was won or who caused what. A ministry's
    withdrawal is the lawyer's sentence in `Selgitus` and the letter it sent,
    not a claim this form derives from the reason chosen.
    """

    use_required_attribute = False

    disposition = forms.ChoiceField(
        label="Põhjus",
        choices=CLOSURE_CHOICES,
        initial=Disposition.MONITORING_STOPPED.value,
        widget=forms.RadioSelect(attrs={"class": "chip__input"}),
        error_messages={
            "required": "Vali, miks teema lõpetatakse.",
            "invalid_choice": "Vali, miks teema lõpetatakse.",
        },
    )
    explanation = forms.CharField(
        label="Selgitus",
        required=False,
        max_length=CLOSURE_EXPLANATION_MAX_LENGTH,
        widget=forms.Textarea(
            attrs={
                "class": "field__input",
                "rows": "3",
                "placeholder": "Mis juhtus ja miks Koda selle teemaga edasi ei tegele.",
            }
        ),
        error_messages={
            "max_length": (
                f"Selgitus võib olla kuni {CLOSURE_EXPLANATION_MAX_LENGTH} tähemärki. "
                "Pikema käigu kirjelda märkena enne lõpetamist."
            ),
        },
    )
    attachments = workspace_attachments("id_lopeta_failid")
    #: `Sulge teema ja lõpeta pooleli töö`, drawn after a refused closure (docs/adr/0152).
    confirm_follow_up_closure = follow_up_closure_field()

    def clean_explanation(self) -> str:
        return (self.cleaned_data.get("explanation") or "").strip()

    @property
    def shown_disposition(self) -> str:
        """The chip drawn chosen: what was posted, or «Koda ei tegele edasi»."""
        if self.is_bound:
            return str(self.data.get(self.add_prefix("disposition")) or "")
        return str(self.fields["disposition"].initial)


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
        from app.matters.services import normalize_entry_url

        try:
            return normalize_entry_url(self.cleaned_data.get("url"))
        except DomainError as error:
            raise forms.ValidationError(str(error)) from error


def _procedural_link_kind_field(*, initial: Any = None) -> forms.ChoiceField:
    """`Millise menetlusega on tegemist` — one of five, as chips.

    A radio group rather than a `<select>`, for the reason `Menetlusliik` and
    `Hetkeseis` are chip rows on `Uus teema`: for a vocabulary of five, a select
    is a click spent finding out what the options even are.

    ``required=False`` at field level and refused in the service instead, so the
    sentence a person reads is `PROCEDURAL_LINK_NEEDS_KIND` rather than Django's
    generic one — the shape `_external_position_organisation_field` uses for the
    same reason.
    """
    return forms.ChoiceField(
        label="Menetluse allikas",
        choices=ProceduralLinkKind.choices,
        required=False,
        initial=initial,
        widget=forms.RadioSelect(attrs={"class": "chip__input"}),
    )


def _procedural_link_url_field() -> forms.CharField:
    """`Link` — the address the proceeding actually lives at.

    A `CharField` rather than a `URLField`, exactly as every other public-link
    box on a Teema page is one: the rule belongs to
    `app.matters.services.normalize_procedural_link_url`, which is what the
    service enforces, and letting Django's own validator answer first would give
    one refused address two different sentences depending on which layer caught
    it.
    """
    return marks_required(
        forms.CharField(
            label="Link",
            required=False,
            max_length=PROCEDURAL_LINK_URL_MAX_LENGTH,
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


def _procedural_link_label_field() -> forms.CharField:
    """`Nimetus` — a few words naming *which* proceeding, where that is not obvious.

    Genuinely optional. A Matter with one EIS link needs nothing here, because
    the kind beside the address already says what it is; a Matter carrying three
    links from one ministry's register needs something, or the card reads as
    three identical rows.
    """
    return forms.CharField(
        label="Nimetus",
        required=False,
        max_length=PROCEDURAL_LINK_LABEL_MAX_LENGTH,
        widget=forms.TextInput(
            attrs={
                "class": "field__input field__input--compact",
                "autocomplete": "off",
                "placeholder": "Näiteks: Eelnõu 123 SE",
            }
        ),
    )


class ProceduralLinkFieldsMixin:
    """The three questions a `Menetluse link` asks, and the one door they go through.

    Shared by the panel that records one and the form that corrects one, because
    the two ask exactly the same three questions and must enforce exactly the
    same rules. A second class would be a second place for the address rule to
    be written out, and the day it disagreed with the first would be the day a
    correction accepted an address a recording would have refused
    (`WebsiteOverviewLinkForm` makes the identical argument).

    Each value is cleaned through the *service's* own normaliser so that a
    refusal reads in the words it reads in everywhere, and lands under the box
    it was typed into rather than at the top of the panel.
    """

    def clean_url(self) -> str:
        from app.matters.services import normalize_procedural_link_url

        try:
            return normalize_procedural_link_url(self.cleaned_data.get("url"))  # type: ignore[attr-defined]
        except DomainError as error:
            raise forms.ValidationError(str(error)) from error

    def clean_kind(self) -> str:
        from app.matters.services import normalize_procedural_link_kind

        try:
            return normalize_procedural_link_kind(self.cleaned_data.get("kind"))  # type: ignore[attr-defined]
        except DomainError as error:
            raise forms.ValidationError(str(error)) from error

    def clean_label(self) -> str:
        from app.matters.services import normalize_procedural_link_label

        try:
            return normalize_procedural_link_label(self.cleaned_data.get("label"))  # type: ignore[attr-defined]
        except DomainError as error:
            raise forms.ValidationError(str(error)) from error


class ProceduralLinkEditForm(ProceduralLinkFieldsMixin, forms.Form):
    """`Paranda` — the kind, the name or the address on a recorded link was wrong.

    The same three questions, filled from the row, plus the version they were
    filled from. There is deliberately no delete control and no «eemalda» field:
    a mistaken row is corrected, because what the file recorded and who recorded
    it is part of the file (docs/adr/0084 §8, docs/adr/0089 §6).

    ``revision`` is `required=False` for `EntryEditForm`'s reason: an absent
    token must reach the service as an empty string and be refused there against
    a real row, rather than answered by a field error that says nothing about
    what actually went wrong.
    """

    use_required_attribute = False

    kind = _procedural_link_kind_field()
    url = _procedural_link_url_field()
    label = _procedural_link_label_field()
    revision = forms.CharField(required=False, widget=forms.HiddenInput())

    def __init__(self, *args: Any, link: Any = None, **kwargs: Any) -> None:
        """One correction form per row, with ids that name the row.

        Several of these render on one page — a Matter may carry four
        procedural links — so the `auto_id` carries the row's own primary key.
        Without it every disclosure on the card would contain `id_kind`, and a
        `<label for>` would reach the first one whichever row somebody opened.
        """
        if link is not None:
            kwargs.setdefault("auto_id", f"id_menetluse_link_{link.pk}_%s")
            kwargs.setdefault(
                "initial",
                {
                    "kind": link.kind,
                    "url": link.url,
                    "label": link.label,
                    "revision": link.revision_token,
                },
            )
        else:
            kwargs.setdefault("auto_id", "id_menetluse_link_muuda_%s")
        super().__init__(*args, **kwargs)


class ProceduralLinkCreateForm(ProceduralLinkFieldsMixin, forms.Form):
    """One `Menetluse link` box — today the base of `MatterLinkForm` only.

    **`Uus teema` no longer asks it** (owner's decision of 2026-10-12,
    docs/adr/0130 amendment): a lawyer does not need to answer it while filing a
    Teema, and adds it on the Teema page or `Muuda teemat`, which this class
    still serves through `MatterLinkForm`. What follows is why it was asked at
    creation, kept as the record of that decision.

    The lawyer feedback that produced docs/adr/0089 asked for this by name:
    a Matter frequently arrives *from* a proceeding — an EIS notification, a
    ministry's covering letter naming its register — and the address is on
    screen at the moment the file is being opened. Making somebody create the
    Teema and then go and find that address again is how it ends up in a
    browser history instead of on the file.

    **One row, not a formset.** A Matter being created has one proceeding
    behind it in the overwhelming majority of cases, and the second and third
    addresses turn up later, as the file moves — which is what the Teema page's
    own `+ Menetluse link` is for. A repeating control here would put an empty
    table on a form whose whole design is that nothing on it is required
    (docs/adr/0089 §7).

    **Two questions, and neither of them is «what kind of link is this».** The
    lawyer types the address and, where one link is not self-evident, a name for
    it. The source was a five-chip row above them and is not asked any more — see
    :attr:`STORED_KIND` for what a row is filed under instead, and why nothing
    guesses it from the address (docs/adr/0094 §3).

    **Wholly optional, and silent when untouched.** Both boxes empty is the
    ordinary submit and writes nothing at all — no row, no event, no empty
    record. That is the same rule the private `Märkmed` box on this form
    follows: an empty answer creates no record saying somebody wrote nothing.

    **A `prefix`, not an `auto_id`.** This form shares a `<form>` element with
    `MatterCreateForm`. The prefix namespaces the POST keys as well as the ids,
    so `MatterCreateForm` cannot be changed in a way that silently collides with
    a field name here — which matters because the two are edited by different
    people at different times (docs/adr/0089 §13). `NextActionForm` used to be
    the third form on that element under `prefix="next"`; `Järgmiseks` is off
    this page altogether now (docs/adr/0094 §6).
    """

    use_required_attribute = False

    #: What the row is stored under, and **not** a question on the form.
    #:
    #: The five sources were a chip row here — `EIS`, `Ministeeriumi
    #: dokumendiregister`, `ELi menetlus`, `Riigikogu`, `Muu menetluslink`, with
    #: `EIS` pre-selected. The lawyers asked for it to go: filing a Teema, they
    #: have an address in front of them and classifying where that address lives
    #: is work the form was making them do before it would accept the thing they
    #: came to record (docs/adr/0094 §3).
    #:
    #: `OTHER` because it is the enum's own honest answer for a link nobody has
    #: classified — «Muu menetluslink», the value `ProceduralLinkKind` already
    #: documents as «a real answer rather than a gap». Nothing new was added and
    #: no migration was needed; the other four values are untouched, still
    #: offered by `ProceduralLinkForm` and `ProceduralLinkEditForm`, and every
    #: historical row keeps the kind it was filed under.
    #:
    #: **A constant, not a hidden input.** The kind is not the lawyer's statement
    #: on this surface, so it is not part of the request either: a forged POST
    #: carrying `menetlus-kind=EIS` is read by nothing, because there is no field
    #: to bind it to. And nothing infers it from the address — no hostname rule,
    #: no fetch, no guess. `ProceduralLinkKind` says at length why: a ministry
    #: runs several registers, an EU file is read on EUR-Lex one month and a
    #: consultation page the next, and a register that moved domain would
    #: silently reclassify every row stored under a host rule (docs/adr/0089
    #: §2). A corrected kind is recorded where a person can state it, on the
    #: Teema page's own panel.
    STORED_KIND = ProceduralLinkKind.OTHER.value

    url = _procedural_link_url_field()
    #: `Nimetus` is deliberately absent — the address is the whole answer.
    #:
    #: The owner's decision after lawyer feedback is that a separate name for a
    #: link is not a normal product concept any more (docs/adr/0130 §3). So this
    #: block — on `Uus teema` and, through `MatterLinkForm`, on `Muuda teemat` —
    #: asks for the address only, and a forged `menetlus-label=` binds to
    #: nothing. **Storage is untouched:** `ProceduralLink.label` keeps every
    #: historical value, the Teema page still shows one where it exists, a
    #: correction through `MatterLinkForm` carries the stored name across
    #: unchanged, and the per-row `Paranda` (`ProceduralLinkEditForm`) remains
    #: the one place a historical name can still be corrected. Dropping the
    #: column is a later, separate schema decision.

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Bound whatever happens, and **empty-permitted** — an untouched block is valid.

        The two halves are both load-bearing and they pull in opposite
        directions, which is why this is stated here rather than decided in the
        view.

        *Bound*, because the block has to come back holding what was typed into
        it when the save is refused for a reason somewhere else. Leaving it
        unbound on those attempts would be the easy way to stop it refusing
        anything, and it would silently empty the address box of somebody who
        had filled it.

        *Empty-permitted*, because a bound form validates, and this one has
        nothing to validate until somebody answers it. `empty_permitted` is
        Django's own name for exactly this — a sub-form that may legitimately
        be left alone — and with :meth:`has_changed` below it makes
        `full_clean` return with no errors and no `cleaned_data` on precisely
        the attempts where :attr:`wants_link` is false.

        The mixin's rules are untouched, which is the point: `ProceduralLinkEditForm`
        behind `+ Menetluse link` on a Teema page was opened deliberately, so an
        empty address there is an unfinished answer and stays refused. Only
        *this* form — the optional block nobody has to use — is a no-op when
        nobody used it (QA-01, docs/adr/0089 §13).
        """
        kwargs.setdefault("empty_permitted", True)
        super().__init__(*args, **kwargs)

    def has_changed(self) -> bool:
        """Did anybody answer this block? — :attr:`wants_link`, and nothing else.

        This is the hook `empty_permitted` consults, so it is where the one
        definition of «somebody used this block» has to be, rather than beside
        a second list of field checks that could drift away from it.

        Django's own answer would be `changed_data`, and it was the wrong one
        while this block still asked for a `label`: a name on its own is a name
        for a link that does not exist, and treating it as a request to record
        something put «Menetluse link vajab veebiaadressi.» under an address box
        nobody had typed in. The address is the only field now; the rule that
        it alone decides stays, so the answer cannot drift if a field returns.

        It used to be wrong for a second reason as well — `kind` arrived with
        `EIS` selected, so a browser posted `menetlus-kind=EIS` on every save
        from this page while an omitted key read as a change *away* from the
        initial, both of them noise about a chip nobody clicked. The chip is gone
        (:attr:`STORED_KIND`); the rule it forced is right on its own merits and
        stays.
        """
        return self.wants_link

    @property
    def wants_link(self) -> bool:
        """Whether anybody actually answered this block.

        The address alone decides it. A `kind` on its own is the chip that
        arrives pre-selected and means nothing, and a `label` on its own is a
        name for a link that does not exist — neither is a request to record
        anything, and treating either as one would file a refusal at somebody
        who had simply not used this part of the form.

        Read from the **raw** data rather than from `cleaned_data`, because it
        is what decides whether there is any cleaning to do: :meth:`has_changed`
        asks it before `full_clean` runs, and the view asks the same property
        again before calling the service, so the page and the write agree by
        construction rather than by two lists of field checks matching.
        """
        if not self.is_bound:
            return False
        return bool((self.data.get(self.add_prefix("url")) or "").strip())

    #: No `clean` of its own, and the absence is the change.
    #:
    #: It used to refuse a save whose address carried no kind, with
    #: `PROCEDURAL_LINK_NEEDS_KIND` on the chip row. There is no chip row and no
    #: kind to omit: every link recorded here is stored under
    #: :attr:`STORED_KIND`, so the only rule left is the address rule, and that
    #: one lives in `ProceduralLinkFieldsMixin` where the correction form reads it
    #: too (docs/adr/0094 §3). `PROCEDURAL_LINK_NEEDS_KIND` itself stays — the
    #: Teema page's panel and the edit form both still ask the question and both
    #: still refuse an unanswered one.


class MatterLinkForm(ProceduralLinkCreateForm):
    """`Menetluse link` on `Muuda teemat` — the same two boxes, on a record.

    `Menetluse link` is a fact about the Matter and not something that happened
    to it, which is docs/adr/0097 §5: it says *where the proceeding this file is
    about is happening*, it is normally known at the moment the Teema is filed,
    and it was being asked for under `LISA TEEMALE` beside notes, consultations
    and opinions — which is a list of events. So it moved to where the Matter's
    other facts are answered, and that means both pages that answer them.

    **The same question `Uus teema` asks**, from the same class, so the two
    pages cannot drift apart between the page somebody files from and the page
    they correct from. Neither asks `Nimetus` any more; a stored one is carried
    across a correction unchanged (`_save_procedural_link`, docs/adr/0130 §3).
    Nothing here classifies the address: every row this form writes is filed
    under :attr:`~ProceduralLinkCreateForm.STORED_KIND`, exactly as creation
    does, and no hostname is inspected.

    **Bound to the Matter's first link, when it has one.** A Matter usually has
    one proceeding behind it, so the ordinary case is one address in a box that
    can be corrected. A Matter carrying several keeps every one of them: the
    rest are listed and corrected on the Teema page's own `Menetluse lingid`
    card, which already holds a `Paranda` for each row and is where a second and
    third address were always managed (`procedural_links.html`).

    **Emptying the box removes the link** (22.12.2026), the same audited removal
    the rail's × makes (`app.matters.removal`). Only a box that was posted and
    is empty says so: a POST that does not carry it at all is refused by the
    mixin's «Menetluse link vajab veebiaadressi.», so an incomplete request
    never takes a link off the file.
    """

    #: The copy of the row this form was filled from, so a correction cannot
    #: overwrite a newer one. `required=False` for `EntryEditForm`'s reason: an
    #: absent token must reach the service as an empty string and be refused
    #: there against a real row, rather than answered by a field error that says
    #: nothing about what actually went wrong.
    revision = forms.CharField(required=False, widget=forms.HiddenInput())

    def __init__(self, *args: Any, link: Any = None, **kwargs: Any) -> None:
        """One optional block, which is a correction when the Matter has a link."""
        self.link = link
        if link is not None:
            kwargs.setdefault(
                "initial",
                {"url": link.url, "revision": link.revision_token},
            )
        super().__init__(*args, **kwargs)

    def has_changed(self) -> bool:
        """`empty_permitted` is for the *add* case only.

        With no link on the Matter this block is exactly what it is on
        `Uus teema` — optional, and a no-op when nobody answered it. With a link
        it is a correction or a removal of a real row, so the form validates on
        every submit rather than being skipped as «nobody used this block».
        """
        if self.link is not None:
            return True
        return super().has_changed()

    def clean_url(self) -> str:
        """An emptied box is an answer when there is a link to remove."""
        posted = self.data.get(self.add_prefix("url"))
        if self.link is not None and posted is not None and not posted.strip():
            return ""
        return super().clean_url()


class MatterProgressForm(forms.Form):
    """`+ Märge · Tavaline` — one activity on this file, done or planned.

    The ordinary note, and the one control a lawyer reaches for most. **One
    sentence and one day** (docs/adr/0124): `Tegevus` says what was done or
    what is to be done — «Saatsin ministeeriumile kirja», «Saadan ministeeriumile
    kirja» — and `Kuupäev` says when. There is no second pair of boxes asking
    for the next step: it asked for the same activity again, in other words and
    with another date, and a lawyer describing one piece of work had to split it
    across two concepts to be understood.

    **The day says which of the two it is, and the person confirms it.** Past
    or today, the save is the record of something done and nothing else. A day
    after today offers `Märgi järgmiseks tegevuseks`, ticked, and a save with it
    ticked also makes this sentence and this day the Matter's `Järgmiseks`
    through the one service every step goes through. Unticked, a future `Märge`
    is information — «Ministeerium avaldab tulemused 15.10» — and moves no step.
    The day is never read as the answer on its own: the box is the answer
    (`as_next_step`).

    **Every control is optional, and any one of them is a whole save**
    (docs/adr/0105 §4). The sentence was required, so a lawyer whose whole
    answer was the paper that had just arrived — or the file reaching the
    Riigikogu — was refused until they wrote a sentence restating it. Each of
    those is a complete record of something and none of them needs a headline
    over it, so a `Märge` saves with a sentence, or a file, or a stage, or any
    combination.

    What is still refused is a press carrying **nothing at all**, and it is
    refused as one sentence naming the ways to answer rather than as «this
    field is required» under a box nobody touched. The rule itself belongs to
    `app.matters.workspace.add_procedural_development`, where the effects can be
    seen together; this form repeats it so a person reads it beside the controls
    (`DEVELOPMENT_NEEDS_SOMETHING`).

    **`Kuupäev` is optional too.** It clears to «kuupäev teadmata», and an
    undated `Märge` is never a step — a step made from this panel is always
    dated, because the day is what said it was ahead. An undated step is still
    written where a step is edited (`Muuda` in `PRAEGUNE TEGEVUS`,
    docs/adr/0106).

    Why this is a `MatterProceduralDevelopment` and not an `Entry`
    -------------------------------------------------------------
    This form replaces two launcher chips: `+ Märge`, which wrote an `Entry`,
    and `+ Menetluse areng`, which wrote a `MatterProceduralDevelopment`. One
    visible control now writes one record type, and the record type it writes is
    the structured one (docs/adr/0097 §6).

    That is the opposite of the obvious reading — `Menetluse areng` is the term
    the owner asked to retire, so retiring the record with it looks like the
    tidy answer. It is not, and `MatterProceduralDevelopment`'s own class
    docstring is why. That record exists because an `Entry` could not hold three
    things the fact needs, and only two of the three were about the control:

    * the date had to be allowed to be unknown — `Entry.occurred_at` is
      `NOT NULL`. This form defaults the box to today and lets it be cleared, so
      «kuupäev teadmata» is still sayable;
    * the lawyer's own note had to be a second field. This form drops `Juristi
      märkus` on the owner's instruction, so that need is withdrawn rather than
      unmet;
    * **a projection needs a title it did not have to parse.** That one is
      untouched by anything in this round. `title` is «what happened», stated;
      `Entry.body` is prose, and deriving «what happened» from its first
      sentence is exactly the guessing this repository refuses everywhere else.

    So the toolbar loses a concept and the database keeps a record. That is the
    round's own rule — one visible family, truthful backend types underneath,
    and no structured model replaced merely to shorten a row of chips.

    **What widens, stated rather than discovered.** «Rääkisin
    Justiitsministeeriumiga» is now filed as a `MatterProceduralDevelopment`,
    and under the old reading of that record — *one step the external procedure
    took* — a phone call is not one. The category is wider than it was: it is
    now «what happened on this file», which is what the one visible control asks
    and what the chronology has always rendered it as. Nobody sees the word
    «areng» anywhere; it is not on this panel, not on the timeline row and not
    in the audit summary a reader sees.

    **What retires with it.** There is no UI path left that creates a bare
    `Entry` from the launcher. Entries are still written — `PRAEGUNE TEGEVUS`
    writes one on every completed step, which is the majority of them — still
    read, still corrected through `Muuda` and still carry their append-only
    `EntryRevision` history. Nothing was migrated and no historical row moved
    between tables.
    """

    use_required_attribute = False

    #: The day it happened. Exact, and **the only precision this panel offers**.
    #:
    #: `+ Menetluse areng` asked `Täpsus` first — `Täpne päev`, `Kuu`,
    #: `Kvartal`, `Aasta` — because a step learned of from a third party months
    #: later frequently has no day anybody could defend. That is true, and it is
    #: the wrong first question to put in front of somebody writing up what
    #: happened this morning, which is what nearly every save here is
    #: (docs/adr/0097 §6.1).
    #:
    #: So the group is **deleted from this form**, not hidden: there is no
    #: `areng_precision` field to bind, so a crafted `areng_precision=QUARTER`
    #: reaches a form that never cleaned it and the service is called with
    #: `EXACT`. The column still stores all four values, every historical row
    #: keeps the precision it was filed under, and `ProceduralDevelopmentEditForm`
    #: still offers the whole control when one of those rows is being corrected
    #: — it decides per *record*, which is where a statement about how well a
    #: date is known belongs.
    #:
    #: Clearable, and an emptied box stores `NULL` and reads «Kuupäev teadmata».
    #: The default is visible in the box where it can be read, changed and
    #: emptied, which is the one shape docs/adr/0078 §2 allows a date default to
    #: take.
    occurred_on = EstonianDateField(
        label="Kuupäev",
        required=False,
        widget=EstonianDateInput(),
        initial=timezone.localdate,
    )
    #: **One box, and it is the only text this panel asks for.**
    #:
    #: `+ Menetluse areng` had two — `Mis menetluses juhtus` and `Juristi
    #: märkus` — on the argument that «Ministeerium saatis uue versiooni» is a
    #: fact about the world and «uus versioon ei arvesta meie ettepanekut» is a
    #: professional judgement, and one box carrying both is a box whose meaning
    #: depends on who wrote the sentence (docs/adr/0091 §4, §5).
    #:
    #: The distinction is real and the owner withdrew the question anyway: two
    #: text areas on the control a lawyer uses every day, where the second is
    #: left empty on nearly every save, is a form asking somebody to classify
    #: their own sentence before it will take it. `note` is deleted from this
    #: form; `MatterProceduralDevelopment.note` keeps every stored value and
    #: `ProceduralDevelopmentEditForm` still offers the box on a record that has
    #: one (docs/adr/0097 §6.2).
    #:
    #: The label is `Tegevus` (docs/adr/0124). It was `Mis menetluses juhtus`,
    #: then `Mis juhtus?` — and «what happened» is a question about the past,
    #: which made «Saadan ministeeriumile kirja» a sentence the box seemed to
    #: refuse. One word that holds both tenses, and the placeholder says so.
    #:
    #: **Optional, and genuinely so since docs/adr/0105 §4.** It was declared
    #: `required=False` and then refused in `clean_title`, which is how a field
    #: ends up optional in the contract and required in the product; the refusal
    #: is gone and `MatterProceduralDevelopment.title` takes the empty string.
    #: The one time it is asked for is when the save is also the next step:
    #: a step is its sentence (`clean`, `NEXT_STEP_NEEDS_SENTENCE`).
    title = forms.CharField(
        label="Tegevus",
        required=False,
        max_length=DEVELOPMENT_TITLE_MAX_LENGTH,
        widget=forms.TextInput(
            attrs={
                "class": "field__input field__input--compact",
                "placeholder": "Kirjuta, mida tegid või mis on järgmine tegevus",
                # What the `L` shortcut focuses once it has opened this panel.
                # Named on the box rather than found by type: the date control
                # is above this one and arrives already filled, so «the first
                # input» would put the cursor in the wrong place
                # (static/js/ux.js, `openComposer`).
                "data-composer-focus": "",
            }
        ),
    )
    #: `Hetkeseis`, optional, and moved in the **same transaction** as the note.
    #:
    #: «Eelnõu saadeti Riigikokku» and `Hetkeseis → Riigikogus` are one act, and
    #: a product that made them two saves would be a product where the stage and
    #: the sentence explaining it can disagree. A select rather than the create
    #: form's chip row: eleven stages as chips is two lines inside a panel that
    #: already holds five controls, and most saves leave it alone.
    #:
    #: **Nothing is inferred.** An empty answer changes no stage. No text is
    #: read, no keyword is matched, and there is no model anywhere near this —
    #: «Riigikogu võttis seaduse vastu» moves nothing unless somebody says so.
    #:
    #: **Offered in the file's likely order** (docs/adr/0131 §7,
    #: `NextStageChoiceField`): where it is heading first, `Määramata` never —
    #: «Jätan muutmata» is not a stage. «Jõustunud» and «Rohkem ei tegele» say
    #: in their own option that the save ends the Matter.
    stage = NextStageChoiceField(
        label="Uus hetkeseis",
        queryset=StageVocabulary.objects.none(),
        required=False,
        empty_label="Jätan muutmata",
        blank=True,
        widget=StageSelect(attrs={"class": "field__input field__input--compact"}),
    )
    #: `Sulge teema ja lõpeta ka järelkontroll`, after a refused closure (docs/adr/0146 §8).
    confirm_follow_up_closure = follow_up_closure_field()
    #: `Märgi ka menetluse kulgu: <faas> <päev>` — the stage move is also the day
    #: that phase began (docs/adr/0128 §1).
    #:
    #: **Offered only where the move means one phase and that phase is still
    #: undated**, ticked when it appears, and never inferred: the box is the
    #: person's statement, and unticked the stage moves and no phase is dated.
    #: Which moves qualify is `confirmable_phase`'s, and which are still open on
    #: this file is `phase_date_offers` (handed in as ``phase_offers``); the day
    #: must have come and keep the roadmap in order (`PhaseDateOffer.allows`).
    #: `clean` drops it otherwise and the use case asks again on the locked row,
    #: so a tick left from a moment it applied, or put in a POST by hand, writes
    #: nothing — the shape `as_next_step` has.
    date_phase = forms.BooleanField(
        label="Märgi ka menetluse kulgu",
        required=False,
        initial=True,
    )
    #: `Märgi järgmiseks tegevuseks` — this activity is also what happens next.
    #:
    #: **Offered only for a day after today, and ticked when it is offered.**
    #: The common save of a planned activity is «write what I intend to do, pick
    #: the day, save», and the step should follow from that without a second
    #: sentence and a second date saying the same thing (docs/adr/0124 §2). It
    #: replaces `Järgmine tegevus` and `Millal?`, which asked exactly that.
    #:
    #: **A box, not an inference.** A future day alone makes no step: «Minister
    #: avaldab tulemused 15.10» is worth recording and is nobody's task, and
    #: unticking says so. And the box counts only beside a future day — `clean`
    #: drops it otherwise, and the use case asks again on its own clock — so a
    #: value left over from a moment when the date was ahead, or put in a POST
    #: by hand, writes nothing. The template hides and disables it on any other
    #: day, which keeps a browser from sending it; the server is what enforces.
    #:
    #: Unticked in HTML is *absent*, so a POST without the key is «no step»,
    #: never the default; `initial=True` is only what the box shows when it
    #: first appears.
    as_next_step = forms.BooleanField(
        label="Märgi järgmiseks tegevuseks",
        required=False,
        initial=True,
    )
    #: **No `Etapp`.** A `Märge` is a record of what happened, and the owner
    #: decided it is not filed under a phase of somebody else's procedure: the
    #: control is gone from the form, not hidden, so a crafted `process_phase`
    #: reaches a form that never cleans it and a use case that has no parameter
    #: for it (`workspace.add_procedural_development`). Nothing is inferred in its
    #: place. A phase an older row already stores is corrected on the row
    #: (`ProceduralDevelopmentEditForm`), and the procedure's position is
    #: `Hetkeseis` (docs/adr/0105, amended 2026-09-27).
    attachments = workspace_attachments("id_marge_failid")

    def __init__(
        self,
        *args: Any,
        phases: Any = None,
        phase_offers: Any = None,
        next_stages: list[Any] | None = None,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("auto_id", "id_marge_%s")
        #: The file's current stage as the page drew it, resolved by the view that
        #: draws this panel. Read for one thing: whether a chosen `Uus hetkeseis`
        #: moves the file at all (`clean`).
        self.phases = phases
        #: Stage key → `PhaseDateOffer`: the moves that may also date a phase on
        #: this file now (`legal_process.phase_date_offers`). Empty means none is
        #: offered — the box is never drawn on a guess.
        self.phase_offers = dict(phase_offers or {})
        #: Today on the application's clock (`TIME_ZONE`, Europe/Tallinn) — the
        #: one day `clean` and the template compare `Kuupäev` against, so the
        #: box the page shows and the rule the save applies cannot disagree
        #: about where «ahead» starts. Never the browser's own date.
        self.today = timezone.localdate()
        super().__init__(*args, **kwargs)
        # The active vocabulary, read through the canonical selector rather than
        # from a list in this module, is what a save may choose
        # (`app/workflow/selectors.py`, docs/adr/0091 §8); `next_stages` is the
        # order the panel draws it in (docs/adr/0131 §7).
        set_choices(self, "stage", active_stages())
        cast(NextStageChoiceField, self.fields["stage"]).offer(next_stages)
        # Not offered, not sent: a hidden box is drawn disabled so a browser
        # leaves it out of the POST (the template hides its row). A widget
        # attribute and not `Field.disabled`, which would make the form ignore
        # the POST even on a day ahead.
        if not self.next_step_offered:
            self.fields["as_next_step"].widget.attrs["disabled"] = True
        # The same for `Märgi ka menetluse kulgu`: hidden is disabled. The
        # script enables it when the chosen stage and day call for it.
        if self.phase_offer is None:
            self.fields["date_phase"].widget.attrs["disabled"] = True

    def _drawn_stage_key(self) -> str:
        """The stage key the panel is drawn holding — only ever on a refused save."""
        if not self.is_bound:
            return ""
        stage = getattr(self, "cleaned_data", {}).get("stage")
        return getattr(stage, "key", "") or ""

    def _drawn_day(self) -> Any:
        value = self["occurred_on"].value()
        try:
            return self.fields["occurred_on"].to_python(value)
        except forms.ValidationError:
            return None

    @property
    def phase_offer(self) -> Any:
        """The offer `Märgi ka menetluse kulgu` is drawn with, or ``None``.

        For the stage and the day the panel holds as it is drawn: none on a fresh
        panel, whose select says «Jätan muutmata». No script re-decides it: no
        template draws the controls the retired `bindPhaseDateOffers` drove.
        """
        offer = self.phase_offers.get(self._drawn_stage_key())
        if offer is None or not offer.allows(self._drawn_day(), self.today):
            return None
        return offer

    @property
    def phase_offer_text(self) -> str:
        """«Kooskõlastusring 15.9.2026» — what the box's label names, as drawn."""
        offer = self.phase_offer
        if offer is None:
            return ""
        return f"{offer.phase_label} {format_estonian_date(self._drawn_day())}"

    @property
    def phase_offers_json(self) -> str:
        """The offers for the script, by stage key, as one JSON attribute value."""
        return json.dumps(
            {
                key: {
                    "label": offer.phase_label,
                    "earliest": offer.earliest.isoformat() if offer.earliest else "",
                    "latest": offer.latest.isoformat() if offer.latest else "",
                }
                for key, offer in self.phase_offers.items()
            },
            ensure_ascii=False,
            sort_keys=True,
        )

    @property
    def next_step_offered(self) -> bool:
        """Whether `Märgi järgmiseks tegevuseks` is shown as the panel is drawn.

        True when the day in the box — the default on a fresh panel, the typed
        value on a refused one — is after `today`. A value that does not read
        as a date is not ahead. No script re-decides it: no template draws the
        row the retired `bindNextStepOffers` drove.
        """
        value = self["occurred_on"].value()
        try:
            when = self.fields["occurred_on"].to_python(value)
        except forms.ValidationError:
            return False
        return when is not None and when > self.today

    def clean_title(self) -> str:
        return (self.cleaned_data.get("title") or "").strip()

    def clean(self) -> dict[str, Any]:
        """Something has to be answered, and a step made from it is whole.

        **Something, and it may be any of three things.** A `Märge` is saved by
        a sentence, by a file, by a new `Hetkeseis`, and by any combination of
        them — so the refusal is one sentence naming them rather than «this
        field is required» under whichever box the form happened to check first.
        `add_procedural_development` raises the same sentence from the same
        constant, because a form is not a boundary (docs/adr/0105 §4,
        `DEVELOPMENT_NEEDS_SOMETHING`).

        **The day may be past, today or ahead** (docs/adr/0121 §3). A `Märge`
        dated after today used to be refused (ENG-004); it is accepted, and reads
        `Eesolev` in Teema käik until its day.

        **It is the next step only when the day is ahead and the box is ticked**
        (docs/adr/0124 §2). `as_next_step` is dropped for a past, today's or
        empty day, whatever the POST carried, so the cleaned value is the
        answer the use case receives. Kept, the step is this sentence on this
        day, and a step is its sentence: an empty `Tegevus` is refused on the
        box, with the refusal every other step control gives
        (`clean_next_step_sentence`, docs/adr/0106).
        """
        from app.matters.services import (
            DEVELOPMENT_NEEDS_SOMETHING,
            development_save_says_something,
        )

        cleaned = super().clean() or {}

        when = cleaned.get("occurred_on")
        # Named as the service names them, so the view hands the cleaned data
        # straight on rather than translating between two vocabularies.
        cleaned["occurred_on_value"] = when
        cleaned["occurred_on_precision"] = DatePrecision.EXACT.value

        as_next_step = bool(cleaned.get("as_next_step")) and when is not None and when > self.today
        cleaned["as_next_step"] = as_next_step
        text = ""
        if as_next_step and "title" not in self.errors:
            text = clean_next_step_sentence(self, cleaned, text_field="title", has_date=True)

        # **Answered last, and only when nothing else has failed.** A save that
        # already carries a field error has something in it, and adding «write
        # something» beside that error would be the panel telling somebody their
        # answer is both wrong and missing.
        #
        # `attachments` is read off `cleaned_data` rather than off `self.files`,
        # so a picker whose files the field itself refused does not count as
        # content and the person is told about the file rather than about this.
        #
        # **The operation's own rule, asked early** (ENG-060). A stage counts
        # only when it moves the file, and this form knows the stage the page
        # was drawn with — `phases.stage_key`, read by the same view that drew
        # the select. That can be stale by the time the save lands, so it is a
        # pre-check and nothing more: `add_procedural_development` asks again on
        # the locked Matter and its answer is the one that counts. Without a
        # `phases` there is no drawn stage to compare with, and any chosen stage
        # is left for the operation to judge.
        stage = cleaned.get("stage")
        drawn_at = getattr(self.phases, "stage_key", None) if self.phases is not None else None
        moves_stage = stage is not None and (drawn_at is None or stage.key != drawn_at)
        # `Märgi ka menetluse kulgu` counts only beside a move it was offered for
        # and a day that offer allows — dropped otherwise, whatever the POST
        # carried, so the cleaned value is the answer the use case receives
        # (docs/adr/0128 §1). The use case asks again on the locked Matter.
        offer = self.phase_offers.get(stage.key) if stage is not None else None
        cleaned["date_phase"] = bool(
            cleaned.get("date_phase")
            and moves_stage
            and offer is not None
            and offer.allows(when, self.today)
        )
        # A refused save is drawn again holding this stage and day, so the box
        # is enabled again exactly when it is drawn shown (`phase_offer`).
        if self.phase_offer is not None:
            self.fields["date_phase"].widget.attrs.pop("disabled", None)
        if not self.errors and not development_save_says_something(
            title=cleaned.get("title"),
            note="",
            has_files=bool(cleaned.get("attachments")),
            moves_stage=moves_stage,
            next_text=text,
        ):
            self.add_error(None, DEVELOPMENT_NEEDS_SOMETHING)
        return cleaned


class ResponseDeadlineForm(forms.Form):
    """`Arvamuse tähtaeg` in the header: set, move, replace, clear or resolve it.

    One form for both acts the header offers, told apart by ``tegevus``:
    ``muuda`` saves a date, ``lopeta`` ends the current deadline with an
    outcome. What a new date *means* is asked only when a deadline exists and
    the date changes, and an outcome for the replaced request is required by
    the service rather than defaulted here (`app/matters/response_deadlines.py`).

    The opinion an answer names is drawn from the sent opinions this reader may
    see on this Matter, so a crafted id reaches nothing else.
    """

    tegevus = forms.ChoiceField(choices=[("muuda", "muuda"), ("lopeta", "lopeta")])
    revision = forms.CharField(required=False)
    response_deadline = EstonianDateField(required=False)
    change = forms.ChoiceField(choices=[("", ""), *ResponseDeadlineChange.choices], required=False)
    previous_outcome = forms.ChoiceField(
        choices=[("", ""), *ResponseDeadlineOutcome.choices], required=False
    )
    previous_submission = forms.ModelChoiceField(queryset=Matter.objects.none(), required=False)
    previous_note = forms.CharField(required=False, max_length=2000)
    #: How and when a request answered without a named opinion was answered
    #: (owner decision J-05 / FUNB-01); required by the service only for that
    #: ending (`response_deadlines._answer_detail`).
    previous_answer_kind = forms.ChoiceField(
        choices=[("", ""), *ResponseAnswerKind.choices], required=False
    )
    previous_answered_on = EstonianDateField(required=False)

    def __init__(self, *args: Any, submissions: Any = (), **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        from app.submissions.models import Submission

        field = cast(forms.ModelChoiceField, self.fields["previous_submission"])
        field.queryset = Submission.objects.filter(pk__in=[item.pk for item in submissions])
