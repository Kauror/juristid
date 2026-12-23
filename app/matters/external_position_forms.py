"""The forms of a position: an outside body's, recorded, corrected and given its
files, and Koda's own opinion; with the organisation picker they are filled from.

Forms parse and validate input and never change state: the rule in full is in
`app/matters/form_fields.py`.
"""

from __future__ import annotations

from datetime import date
from typing import Any, cast

from django import forms
from django.utils import timezone

from app.core.errors import DomainError
from app.core.required_fields import marks_required
from app.core.widgets import EstonianDateField, EstonianDateInput
from app.matters.enums import ExternalPositionProvenance
from app.matters.form_fields import (
    SELECT_WIDGET,
    MultipleFileField,
    MultipleFileInput,
    NextStageChoiceField,
    RecordEvidenceForm,
    StageSelect,
    active_stages,
    completes_current_action_field,
    follow_up_closure_field,
    set_choices,
    workspace_attachments,
)
from app.matters.models import (
    EXTERNAL_POSITION_LAWYER_NOTE_MAX_LENGTH,
    EXTERNAL_POSITION_SOURCE_LABEL_MAX_LENGTH,
    EXTERNAL_POSITION_SUMMARY_MAX_LENGTH,
    EXTERNAL_POSITION_URL_MAX_LENGTH,
    MatterEngagement,
)
from app.matters.organisation_fields import (
    OrganisationCheckboxSelect,
    OrganisationChoices,
    OrganisationSpellings,
    _typed_organisation_field,
    clean_typed_organisation_name,
    read_organisation_choices,
)
from app.matters.period_fields import (
    _period_anchor,
    _precision_chips,
    _precision_fields,
    kept_precision_choice,
    period_initial,
    precision_choices,
)
from app.organisations.models import Organisation
from app.workflow.enums import DatePrecision
from app.workflow.models import StageVocabulary


class OrganisationRadioSelect(OrganisationSpellings, forms.RadioSelect):
    """Adressaat's chips, which are 0..1."""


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
    `app.matters.service_support.normalize_external_position_url`, which is what the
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

        Stated here as well as in `app.matters.external_position_services` and not *instead* of
        it. A form is what one browser was shown and a POST is what arrives, so
        the service is the boundary; this is where a person sees the refusal
        under the control that caused it, with everything they typed still in
        the other ones (docs/adr/0084 §3).
        """
        from app.matters.external_position_services import (
            EXTERNAL_POSITION_NEEDS_ORGANISATION,
            EXTERNAL_POSITION_NEEDS_SOURCE,
        )
        from app.matters.service_support import normalize_external_position_url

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
        from app.matters.external_position_services import EXTERNAL_POSITION_MEMBER_IS_RECEIVED_ONLY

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
    record and is refused. `app.matters.external_position_services.correct_external_position`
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
            from app.matters.external_position_services import (
                EXTERNAL_POSITION_ROUND_ANSWER_IS_RECEIVED,
            )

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

        `app.matters.matter_edit_services.resolve_addressee` decides what it means, inside
        the save's own transaction — the same rule `Saatja`, `Adressaat` and both
        feedback panels use.
        """
        return clean_typed_organisation_name(self.cleaned_data.get("recipient_name"))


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
