"""The forms that change the Teema itself: `Muuda teemat` and what a refused save
says moved under it, the header's one-field edits, the summary, the private note,
the working document, Koda's own deadline, and closing and reopening.

Forms parse and validate input and never change state: the rule in full is in
`app/matters/form_fields.py`.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Any, cast

from django import forms

from app.accounts.models import User
from app.accounts.selectors import assignable_including
from app.core.widgets import EstonianDateField
from app.documents.limits import WORKING_DOCUMENT_URL_MAX_LENGTH
from app.matters.date_order import (
    CONFIRM_LABEL,
    DEADLINE_BEFORE_RECEIVED,
    deadline_precedes_received,
)
from app.matters.enums import ResponseAnswerKind, ResponseDeadlineChange, ResponseDeadlineOutcome
from app.matters.form_fields import (
    DATE_WIDGET,
    HELD_LEGAL_INSTRUMENTS_VALUE,
    LegalInstrumentChoicesMixin,
    MatterTitleField,
    NextStageChoiceField,
    PolicyAreaChoicesMixin,
    StageRadioSelect,
    UserChoiceField,
    active_stages,
    clean_date_sanity,
    clean_legal_instrument_answer,
    clean_policy_area_answer,
    clean_title_text,
    follow_up_closure_field,
    legal_instrument_other_field,
    legal_instruments_field,
    policy_area_other_field,
    policy_area_other_selected_field,
    policy_areas_field,
    resolve_track,
    set_choices,
    track_field,
    workspace_attachments,
)
from app.matters.initiative import initiative_after_edit, names_koda_proposal
from app.matters.models import Matter
from app.matters.organisation_fields import (
    OrganisationCheckboxSelect,
    OrganisationPickerChoicesMixin,
    clean_typed_organisation_name,
    sender_name_field,
)
from app.organisations.models import Organisation
from app.taxonomy.models import LegalInstrumentType, PolicyArea
from app.taxonomy.vocabulary import selectable_legal_instrument_types, selectable_policy_areas
from app.workflow.enums import (
    CLOSURE_REASON_LABELS,
    DIRECT_CLOSURE_DISPOSITIONS,
    Disposition,
    Track,
)
from app.workflow.models import StageVocabulary
from app.workflow.selectors import stage_help_texts, stages_including
from app.workflow.stage_flow import TERMINAL_STAGE_KEYS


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
        from app.matters.stage_services import CLOSED_MATTER_STAGE_REFUSAL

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
    from app.matters.matter_edit_services import matter_revision_token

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
        self.matter = matter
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

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or self.cleaned_data
        clean_date_sanity(self, cleaned, matter=self.matter)
        return cleaned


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

    def __init__(
        self, *args: Any, matter: Matter | None = None, submissions: Any = (), **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self.matter = matter
        from app.submissions.models import Submission

        field = cast(forms.ModelChoiceField, self.fields["previous_submission"])
        field.queryset = Submission.objects.filter(pk__in=[item.pk for item in submissions])

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or self.cleaned_data
        # Only a date being saved is judged; `lopeta` saves none.
        if cleaned.get("tegevus") == "muuda":
            clean_date_sanity(self, cleaned, matter=self.matter)
        return cleaned
