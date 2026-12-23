"""The organisation pickers more than one form file uses: Saatja's two lists and its
typed name, the typed-name box Adressaat shares, and the one reading of the
catalogue they are filled from.

Out of `app/matters/forms.py`, which was split by page. Nothing here
imports a form; what every form shares comes from `app/matters/form_fields.py`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, cast

from django import forms

from app.core.authorization import scoped_count
from app.matters.form_fields import set_choices
from app.organisations.models import Organisation, OrganisationAlias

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
    `app.matters.matter_edit_services.resolve_source_organisations` decides what the typed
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
