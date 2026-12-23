"""The forms of a `Menetluse link`: correcting one, and adding one on `Uus teema`
and on `Muuda teemat`.

Forms parse and validate input and never change state: the rule in full is in
`app/matters/form_fields.py`.
"""

from __future__ import annotations

from typing import Any

from django import forms

from app.core.errors import DomainError
from app.core.required_fields import marks_required
from app.matters.enums import ProceduralLinkKind
from app.matters.models import PROCEDURAL_LINK_LABEL_MAX_LENGTH, PROCEDURAL_LINK_URL_MAX_LENGTH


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
    `app.matters.procedural_link_services.normalize_procedural_link_url`, which is what the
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
        from app.matters.procedural_link_services import normalize_procedural_link_url

        try:
            return normalize_procedural_link_url(self.cleaned_data.get("url"))  # type: ignore[attr-defined]
        except DomainError as error:
            raise forms.ValidationError(str(error)) from error

    def clean_kind(self) -> str:
        from app.matters.procedural_link_services import normalize_procedural_link_kind

        try:
            return normalize_procedural_link_kind(self.cleaned_data.get("kind"))  # type: ignore[attr-defined]
        except DomainError as error:
            raise forms.ValidationError(str(error)) from error

    def clean_label(self) -> str:
        from app.matters.procedural_link_services import normalize_procedural_link_label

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
