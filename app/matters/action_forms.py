"""The forms of the work on a Teema: its next step, the current step's completion,
planned steps, follow-up checks, and a plan's revision and review.

Forms parse and validate input and never change state: the rule in full is in
`app/matters/form_fields.py`.
"""

from __future__ import annotations

from datetime import date
from typing import Any, cast

from django import forms
from django.utils import timezone

from app.accounts.models import User
from app.core.required_fields import marks_required
from app.core.widgets import EstonianDateField, EstonianDateInput
from app.matters.form_fields import (
    DATE_WIDGET,
    SELECT_WIDGET,
    NextStageChoiceField,
    StageSelect,
    StepTextField,
    UserChoiceField,
    active_stages,
    assignable_users,
    clean_next_step_sentence,
    follow_up_closure_field,
    require_written_body,
    set_choices,
    workspace_attachments,
)
from app.matters.period_fields import (
    _OFFERED_PRECISIONS,
    _period_anchor,
    _precision_chips,
    _precision_fields,
    kept_precision_choice,
    precision_choices,
)
from app.workflow.enums import ActionKind, DatePrecision, DateSemantics, FollowUpOutcome
from app.workflow.models import StageVocabulary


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
        #: Declared here rather than on the class: the field type stood further
        #: down `forms.py` while that was one file.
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
