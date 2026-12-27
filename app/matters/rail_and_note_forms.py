"""The forms of `Menetluse kulg` and of a `Märge`: the steps the rail shows and
their dates, a `Menetluse areng` and its files, and the note itself.

Forms parse and validate input and never change state: the rule in full is in
`app/matters/form_fields.py`.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any, cast

from django import forms
from django.core import signing
from django.utils import timezone

from app.core.dates import format_estonian_date
from app.core.widgets import EstonianDateField, EstonianDateInput
from app.matters.form_fields import (
    NextStageChoiceField,
    RecordEvidenceForm,
    StageSelect,
    active_stages,
    clean_next_step_sentence,
    follow_up_closure_field,
    set_choices,
    workspace_attachments,
)
from app.matters.models import DEVELOPMENT_TITLE_MAX_LENGTH
from app.matters.period_fields import (
    _DAY_PRECISIONS,
    _period_anchor,
    _precision_chips,
    _precision_fields,
    kept_precision_choice,
    period_initial,
    precision_choices,
)
from app.workflow.enums import DatePrecision
from app.workflow.models import StageVocabulary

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


#: Signs what `Muuda kulgu` held when it was opened (`TimelineStepsForm.merged_post`).
STEPS_BASE_SALT = "matters.timeline_steps.base"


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

    **Every phase has a date box, and it holds the roadmap's own date.** A
    recorded commencement is a different fact with its own editor: it is listed
    beside the box (`records`), which then says it is the estimate and not the
    record (QA-04). A phase holding a recorded date, and the one the file stands
    on, cannot be taken off the rail (`_protection`).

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
    #: What every control held when the panel was opened, signed (`merge`).
    base = forms.CharField(required=False, widget=forms.HiddenInput())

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
        #: The answers changed both here and by somebody else (`merge`).
        self.both_changed: frozenset[str] = frozenset()
        self.initial["base"] = signing.dumps(self._held(), salt=STEPS_BASE_SALT, compress=True)

    def _held(self) -> dict[str, str]:
        """Every control's stored value, spelled as an untouched page posts it."""
        held: dict[str, str] = {}
        for name, field in self.fields.items():
            if name in ("revision", "base") or field.disabled:
                continue
            value = self.get_initial_for_field(field, name)
            if isinstance(field, forms.BooleanField):
                held[name] = "on" if value else ""
            elif isinstance(field, EstonianDateField):
                widget: Any = field.widget
                held[name] = str(widget.format_value(value) or "")
            else:
                held[name] = str(value or "")
        return held

    def merged_post(self, post: Any) -> tuple[Any, frozenset[str]]:
        """``post`` with everybody else's changes taken over, and what both changed.

        Called on an unbound panel read from the rail as it is now. An answer
        this person left as it was opened takes the present value; one they
        changed stays as typed, and is named when somebody else changed it too,
        so the panel can show the other value beside it. A page without a
        readable `base` keeps everything it posted.
        """
        merged = post.copy()
        merged["base"] = self.initial["base"]
        try:
            base = signing.loads(post.get("base") or "", salt=STEPS_BASE_SALT)
        except signing.BadSignature:
            return merged, frozenset()
        both: set[str] = set()
        held = self._held()
        for names in self._answers(held):
            now = [held[name] for name in names]
            was = [base.get(name) for name in names]
            posted = [str(post.get(name) or "").strip() for name in names]
            if now == was or posted == now:
                continue
            if None in was or posted == was:
                for name, value in zip(names, now, strict=True):
                    merged[name] = value
                    if not value:
                        del merged[name]
            else:
                both.update(names)
        # A step somebody else has just renamed or dated is not removed unseen:
        # it comes back with their answer beside it, to be removed again or kept.
        for row in self.added:
            prefix = self._prefix_for(row)
            seen = [name for name in held if name in (f"{prefix}__title", *self._period_of(prefix))]
            if merged.get(f"{prefix}__remove") and any(
                name in base and base[name] != held[name] for name in seen
            ):
                del merged[f"{prefix}__remove"]
                both.update(name for name in seen if base.get(name) != held[name])
        return merged, frozenset(both)

    @staticmethod
    def _period_of(prefix: str) -> tuple[str, ...]:
        return tuple(
            f"{prefix}_{part}" for part in ("precision", "date", "month", "quarter", "year")
        )

    def _their_answers(self, row: Any) -> list[str]:
        """What a step holds now, for each answer somebody else changed too.

        In the words the controls and the phases' own note already use.
        """
        prefix = self._prefix_for(row)
        notes: list[str] = []
        if f"{prefix}__title" in self.both_changed:
            notes.append(f"{self.fields[f'{prefix}__title'].label}: {row.title}")
        if self.both_changed.intersection(self._period_of(prefix)):
            notes.append(f"Eeldatav: {row.display_date if row.occurs_on else '—'}")
        if f"{prefix}__after" in self.both_changed:
            place = self.fields[f"{prefix}__after"]
            drawn = dict(self._position_choices())
            where = drawn.get(self.placed_after.get(row.rail_key, row.after_key), "—")
            notes.append(f"{place.label}: {where}")
        return notes

    def _answers(self, held: dict[str, str]) -> list[list[str]]:
        """The controls by answer: the five boxes of one `Täpsus` are one date."""
        groups: dict[str, list[str]] = {}
        for name in held:
            prefix, _, part = name.rpartition("_")
            period = part in ("precision", "date", "month", "quarter", "year")
            whole = period and f"{prefix}_precision" in held
            groups.setdefault(f"{prefix}_period" if whole else name, []).append(name)
        return list(groups.values())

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
                    "their_answers": self._their_answers(row),
                    "has_errors": any(
                        name.startswith(prefix)
                        for name in (*(self.errors if self.is_bound else ()), *self.both_changed)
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
            "open": self.is_bound
            and (
                bool((self[f"{new}__title"].value() or "").strip())
                or any(name.startswith(new) for name in self.errors)
            ),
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
        """*II kvartal 2027* for a phase stored as a period; ``""`` for a day.

        A date somebody else changed while this panel was open is stated
        whatever its precision: the box holds this person's own.
        """
        from app.workflow.dates import is_approximate

        row = self._stored_rows.get(key)
        if f"{key}__date" in self.both_changed:
            return row.display_date if row is not None and row.occurs_on else "—"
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


class DevelopmentEvidenceForm(RecordEvidenceForm):
    """`+ Lisa fail` on a recorded `Menetluse areng`."""

    slug = "menetluse_areng"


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
        from app.matters.procedural_development_services import (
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
