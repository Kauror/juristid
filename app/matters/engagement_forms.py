"""The forms of a `Kaasamine`: recording one, correcting it, the wait for answers,
the feedback that came and the files it keeps, with the fields only they use.

Forms parse and validate input and never change state: the rule in full is in
`app/matters/form_fields.py`.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from django import forms
from django.utils import timezone

from app.core.dates import format_estonian_date
from app.core.errors import DomainError
from app.core.required_fields import marks_required
from app.core.widgets import EstonianDateField, EstonianDateInput
from app.matters.enums import WebsiteOverviewKind
from app.matters.form_fields import (
    DATE_WIDGET,
    RecordEvidenceForm,
    completes_current_action_field,
    provider_link_field,
    workspace_attachments,
)
from app.matters.publication_kind import ENGAGEMENT_OVERVIEW_LINK_IS_NEWS, classify_publication_url
from app.workflow.enums import DatePrecision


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
    from app.matters.service_support import normalize_engagement_url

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
    (`app.matters.engagement_services.feedback_deadline_precedes_engagement`, ENG-043). This
    asks the same function earlier, so a person reads the refusal beside
    `Tagasisidet ootame kuni` — the box they would correct — rather than above
    the form, and so the form can never be stricter or laxer than the service.

    **Read from `occurred_on_value` and `occurred_on_precision`, the resolved
    period rather than the day box.** Since docs/adr/0082 the engagement date
    may be a month, a quarter or a year, and those leave the day box empty — a
    rule reading it directly would simply stop firing for three of the four
    precisions.
    """
    from app.matters.engagement_services import (
        DEADLINE_BEFORE_ENGAGEMENT,
        feedback_deadline_precedes_engagement,
    )

    if feedback_deadline_precedes_engagement(
        cleaned.get("occurred_on_value"),
        cleaned.get("occurred_on_precision"),
        cleaned.get("feedback_deadline"),
    ):
        form.add_error("feedback_deadline", DEADLINE_BEFORE_ENGAGEMENT)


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
          besides (`app.matters.service_support._normalised_precision`).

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


class EngagementEvidenceForm(RecordEvidenceForm):
    """`+ Lisa fail` on a `Kaasamine` still collecting answers.

    A survey export or a member's letter arrives while the round is open, and
    the round could take files only when it was created or finished. Adding one
    finishes nothing (historical regression, UX-006 / F-017).
    """

    slug = "kaasamine"
