"""The forms a Teema is started from: `Uus teema`, with the «Ettepanek saadetud»
answers, and `Saabunud`, the letter that arrives.

Forms parse and validate input and never change state: the rule in full is in
`app/matters/form_fields.py`.
"""

from __future__ import annotations

from typing import Any, cast

from django import forms
from django.utils import timezone

from app.accounts.models import User
from app.core.widgets import EstonianDateField, EstonianDateInput
from app.matters.date_order import (
    CONFIRM_LABEL,
    DEADLINE_BEFORE_RECEIVED,
    deadline_precedes_received,
)
from app.matters.enums import MatterDataClass
from app.matters.form_fields import (
    DATE_WIDGET,
    LegalInstrumentChoicesMixin,
    MatterTitleField,
    PolicyAreaChoicesMixin,
    StageRadioSelect,
    UserChoiceField,
    active_stages,
    assignable_users,
    clean_date_sanity,
    clean_legal_instrument_answer,
    clean_policy_area_answer,
    clean_title_text,
    legal_instrument_other_field,
    legal_instruments_field,
    policy_area_other_field,
    policy_area_other_selected_field,
    policy_areas_field,
    resolve_track,
    set_choices,
    track_field,
)
from app.matters.initiative import initiative_on_create
from app.matters.organisation_fields import (
    OrganisationCheckboxSelect,
    OrganisationPickerChoicesMixin,
    _typed_organisation_field,
    clean_typed_organisation_name,
    sender_name_field,
)
from app.organisations.models import Organisation
from app.taxonomy.vocabulary import selectable_legal_instrument_types, selectable_policy_areas
from app.workflow.enums import Track
from app.workflow.models import StageVocabulary
from app.workflow.selectors import stage_help_texts
from app.workflow.stage_flow import TERMINAL_STAGE_KEYS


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
    #: `app.matters.matter_edit_services.resolve_source_organisations` for the decision that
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
        (app/matters/matter_create_services.py `set_matter_data_class`, docs/adr/0067).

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
        clean_date_sanity(self, cleaned)
        return cleaned
