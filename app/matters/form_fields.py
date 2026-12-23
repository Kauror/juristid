"""Fields, widgets and checks more than one form file uses: the title, owner, stage,
policy area and legal instrument controls, the links and texts an engagement or an
entry carries, the file picker, and the checks that go with them.

Out of `app/matters/forms.py`, which is being split by page. A name is here
when the forms of two or more pages use it, or when one that does needs it.
Nothing here imports a form; `organisation_fields.py` and `period_fields.py`
may import from this file, and it imports neither.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any, cast

from django import forms
from django.db.models import QuerySet
from django.forms.models import ModelChoiceIterator
from django.utils import timezone

from app.accounts.naming import disambiguated_names
from app.accounts.selectors import assignable_business_users
from app.core.errors import DomainError
from app.core.required_fields import marks_required
from app.core.richtext import plain_text
from app.core.widgets import DescribedRadioSelect, EstonianDateField, EstonianDateInput
from app.documents.uploads import UPLOAD_ACCEPT
from app.matters.date_order import (
    DEADLINE_TOO_FAR,
    RECEIVED_IN_FUTURE,
    deadline_too_far,
    received_in_future,
)
from app.matters.stage_episodes import stage_choice_label
from app.taxonomy.legal_instruments import OTHER_LEGAL_INSTRUMENT_KEYS
from app.taxonomy.models import LegalInstrumentType, PolicyArea
from app.workflow.enums import Track
from app.workflow.selectors import selectable_stages
from app.workflow.services import NEXT_STEP_NEEDS_SENTENCE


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
