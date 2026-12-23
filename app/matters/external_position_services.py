"""A `Väline seisukoht`: recording and correcting what somebody other than Koda thinks.

The rules for all services are at the top of `app/matters/service_support.py`.
"""

from __future__ import annotations

from typing import Any

from django.db import transaction

from app.audit.enums import ChangeEventType
from app.audit.services import record_change_event
from app.core.derived_visibility import restriction_inherited_from
from app.core.enums import Visibility
from app.core.errors import DomainError
from app.matters.enums import (
    SELECTABLE_EXTERNAL_POSITION_PROVENANCE,
    ExternalPositionProvenance,
)
from app.matters.locks import (
    lock_open_matter_for_business_write,
)
from app.matters.models import (
    EXTERNAL_POSITION_LAWYER_NOTE_MAX_LENGTH,
    EXTERNAL_POSITION_SOURCE_LABEL_MAX_LENGTH,
    EXTERNAL_POSITION_SUMMARY_MAX_LENGTH,
    Matter,
    MatterEngagement,
    MatterExternalPosition,
)
from app.matters.position_sources import live_source_document_count
from app.matters.service_support import (
    _normalised_precision,
    normalize_external_position_url,
)
from app.workflow.enums import DatePrecision

# ---------------------------------------------------------------------------
# `Väline seisukoht`
# ---------------------------------------------------------------------------
#
# What another organisation said about this Matter, recorded as factual
# reference material: who said it, where a colleague can read it, and — when it
# is known — when they said it. Every rule is in this module rather than on a
# form, because a form is what one browser was shown and a POST is what arrives
# (docs/adr/0084).

#: What a position carrying nothing at all is told. Named because the form, the
#: view and the tests all print or assert on it, and a sentence spelled twice
#: drifts.
#:
#: It names all three answers, in the order the panel asks them, because a
#: refusal that named only two would send somebody looking for a file they do
#: not have (docs/adr/0084 §3, amended 2026-09-16).
EXTERNAL_POSITION_NEEDS_SOURCE = (
    "Kirjuta seisukoht või lisa link või fail — vähemalt üks neist on vajalik."
)
EXTERNAL_POSITION_NEEDS_ORGANISATION = "Vali organisatsioon, kelle seisukoht see on."
#: **Retired.** Received feedback with no author at all is no longer refused.
#:
#: The sentence asked for a name for the collection of answers where there was
#: no single author — «Liikmete küsitlus» for a survey of 234 companies. It was
#: still one answer too many: a lawyer writing down what a member said on the
#: telephone has neither a catalogue row nor a collection to name, and a form
#: that will not save without one is what makes people invent one (OWNER-01,
#: docs/adr/0101).
#:
#: Kept as a name rather than deleted, because tests and release notes cite it
#: and a reader meeting the constant should find out what happened to it rather
#: than only that it is gone. Nothing raises it.
EXTERNAL_POSITION_NEEDS_AUTHOR_OR_LABEL = (
    "Vali organisatsioon või kirjuta, millisest allikast tagasiside tuli."
)
#: What a discovered position with no organisation is told, and why it may not
#: borrow the label.
#:
#: `Allikas` is a received-feedback column. «MKM arvamus» found on a ministry's
#: website has an author by definition, and a record naming one through a free
#: text box instead of the shared catalogue would be the ninth way of naming an
#: institution docs/adr/0073 exists to prevent.
EXTERNAL_POSITION_LABEL_IS_RECEIVED_ONLY = (
    "Allikas käib ainult meile saadetud tagasiside juurde. "
    "Teiste arvamuse puhul vali organisatsioon."
)
#: What a caller marking a position as a member's is told when the record is not
#: feedback somebody sent to Koda.
#:
#: «This came from a member» is an answer to *who wrote to us*. A position Koda
#: found published somewhere was not written to Koda at all, so there is no
#: question for the box to answer and a `True` arriving on one is a value that did
#: not come off a page (docs/adr/0095 §4).
EXTERNAL_POSITION_MEMBER_IS_RECEIVED_ONLY = (
    "Liikme märget saab teha ainult meile saadetud tagasiside juures."
)
#: What a caller naming a provenance nobody may choose is told.
#:
#: `LEGACY` is what history says, not an answer a person gives, so it is refused
#: here as well as being absent from both forms' vocabularies: a panel that does
#: not draw a chip is not an endpoint that refuses one (docs/adr/0091 §3.4).
EXTERNAL_POSITION_PROVENANCE_NOT_SELECTABLE = (
    "Vali, kas tagasiside saadeti meile või on see kellegi teise arvamus."
)
#: A `Seotud kaasamine` naming a round on somebody else's file. The same
#: refusal, for the same reason, as `link_document_to_record`'s cross-Matter
#: one: a relation written across two files is a disclosure, and quietly
#: dropping the half that does not fit would be the application deciding which
#: of the two the person meant.
EXTERNAL_POSITION_ENGAGEMENT_ELSEWHERE = "Seotud kaasamine peab olema sama teema oma."

#: What a stale correction is told. The sibling of `ENGAGEMENT_EDIT_CONFLICT`
#: and deliberately the same shape of sentence.
EXTERNAL_POSITION_EDIT_CONFLICT = "Välist seisukohta on vahepeal mujal muudetud."

#: A position's date may be in the past, today or the future (docs/adr/0121
#: §3) — feedback promised for a day, an opinion due to be published. ENG-004's
#: refusal is gone; Teema käik marks such a row `Eesolev` until its day.


class ExternalPositionConflict(DomainError):
    """The position changed elsewhere between rendering a form and saving it.

    Carries the row as it now stands, because a conflict a person cannot see
    the other side of is a conflict they cannot resolve — the same reasoning,
    and deliberately the same shape, as :class:`EngagementEditConflict`.
    """

    def __init__(self, current: MatterExternalPosition) -> None:
        super().__init__(EXTERNAL_POSITION_EDIT_CONFLICT)
        self.current = current


def external_position_revision(position: MatterExternalPosition) -> str:
    """Which version of a position a rendered correction form was filled from.

    ``updated_at``, for the reasons `engagement_revision_token` gives: `auto_now`
    sets it on every write, PostgreSQL stores it to the microsecond so two saves
    cannot share one, and having it costs no extra column.
    """
    return position.updated_at.isoformat()


#: Refused when a published position («Teiste arvamus») would be tied to one of
#: Koda's own consultation rounds (docs/adr/0170 §3).
EXTERNAL_POSITION_ROUND_ANSWER_IS_RECEIVED = (
    "Avaldatud seisukohta ei seota kaasamisega: kaasamisele vastati Kojale."
)


def _external_position_round_answer(
    kind: str, related: Any, *, kept_id: Any = None, kept_kind: str | None = None
) -> None:
    """A position tied to a round answers Koda's consultation, so it was sent to Koda.

    ``DISCOVERED`` with a round is refused — on creation always, and on a
    correction whenever the round is newly set or changed, or the provenance is
    moved. A historical ``DISCOVERED`` row that already holds the round
    (``kept_id``) and stays ``DISCOVERED`` (``kept_kind``) is left as it is, so
    it stays correctable without being rewritten (docs/adr/0170 §3, §6). The
    exemption keeps a link; it never moves a provenance: a ``RECEIVED`` answer
    to a round cannot be corrected into «Avaldatud mujal» by keeping the round
    it answers (JDATA-002). ``LEGACY`` rows predate the question and are not
    judged here (docs/adr/0091 §3.4).
    """
    if related is None or kind != ExternalPositionProvenance.DISCOVERED.value:
        return
    if kept_id is not None and related.pk == kept_id and kept_kind == kind:
        return
    raise DomainError(EXTERNAL_POSITION_ROUND_ANSWER_IS_RECEIVED)


def _external_position_engagement(matter: Matter, engagement: Any) -> MatterEngagement | None:
    """The `Kaasamine` this position answers, proved to be on the same Matter.

    A `CHECK` constraint sees one row and cannot follow a foreign key, so the
    invariant that both ends of this relation belong to one file is stated
    here — the same division of labour, and the same refusal rather than a
    repair, as :func:`app.documents.services.link_document_to_record`.

    ``None`` passes straight through, and that is the ordinary case: most
    external positions are unsolicited, and a required relation would make the
    commonest kind of position unrecordable (docs/adr/0084 §4).
    """
    if engagement is None:
        return None
    if engagement.matter_id != matter.pk:
        raise DomainError(EXTERNAL_POSITION_ENGAGEMENT_ELSEWHERE)
    return engagement


def _external_position_source(
    url: str, *, attachments: int, documents: int = 0, summary: str = ""
) -> None:
    """Refuse a position that records nothing at all.

    **One of three is required and any one alone is enough**: the written
    position — what the organisation said, typed into `Seisukoht` — a public
    address, or a document captured through the ordinary evidence pipeline. Any
    combination is ordinary too: a ministry that publishes a page, sends the
    paper *and* summarises it in a covering mail is one position with three
    sources, not three positions.

    Text alone is the case this rule was widened for. The commonest feedback a
    department receives is two sentences in an e-mail from a member
    association, or something an official said on the telephone that is worth
    keeping against the file; neither has a file and neither has a published
    address. Refusing them did not make the record better sourced — it made
    people invent a source, which is the one failure this record exists to
    prevent (docs/adr/0084 §3, amended 2026-09-16).

    It still cannot be a database constraint: two of the three are columns on
    this row and the third is a row in `documents_documentlink`, and a `CHECK`
    sees one row and cannot count another table. So it is stated here, at the
    two doors a person's save comes through, and it is stated *before* anything
    is written so that a refusal leaves nothing behind.

    ``summary`` is the already-stripped text the caller is about to store, not
    the raw box: a `Seisukoht` of three spaces is not a written position, and
    deciding that here rather than at each call site is what stops the two
    doors from disagreeing about it.
    """
    if url or attachments or documents or summary:
        return
    raise DomainError(EXTERNAL_POSITION_NEEDS_SOURCE)


def _external_position_authorship(
    *, provenance: Any, organisation: Any, source_label: str, source_is_member: bool = False
) -> tuple[str, str]:
    """Which provenance this save states, and who it names as the author.

    Three rules, all of them about the same thing — **a position says whose it
    is** — and all of them decided here rather than at the two call sites, so
    that creating a record and correcting one cannot disagree about what a
    complete answer looks like (docs/adr/0091 §3.3).

    1. **The provenance is one a person may choose.** `RECEIVED` or `DISCOVERED`,
       never `LEGACY`: that value is what rows written before the question
       existed say, and a save that could state it would let somebody file a new
       record as unspecified rather than answering. Refused here as well as being
       absent from both forms, because a panel that draws no chip is not an
       endpoint that refuses one.
    2. **Received feedback names an organisation or a source.** A survey of 234
       industrial companies has no single author, and the two answers this rule
       used to force were an invented organisation and one arbitrary respondent
       standing for the rest. Either column satisfies it and both together are
       ordinary.
    3. **A discovered position names an organisation**, and may not name a
       source label instead. `Allikas` is a free text box, and letting it answer
       *whose position is this* would make it a ninth way of naming an
       institution beside the one shared catalogue (docs/adr/0073).

    Returns the normalised provenance and the trimmed label, because the caller
    stores both and trimming at each site is how two doors come to disagree about
    whether three spaces are a source name. The database states rules 2 and 3 as
    `CHECK`s too — all three columns are on one row, so it can — and this is
    what turns them into an Estonian sentence under the right control rather than
    an `IntegrityError` from inside a transaction that has already read a file.
    """
    value = getattr(provenance, "value", provenance) or ""
    if value not in SELECTABLE_EXTERNAL_POSITION_PROVENANCE:
        raise DomainError(EXTERNAL_POSITION_PROVENANCE_NOT_SELECTABLE)
    label = (source_label or "").strip()[:EXTERNAL_POSITION_SOURCE_LABEL_MAX_LENGTH]
    # 4. The member marker is a received-feedback answer, exactly as `Allikas`
    #    is. Refused before the provenance branches below, so that one sentence
    #    covers `DISCOVERED` and anything else a future caller passes rather than
    #    only the branch somebody remembered to guard (docs/adr/0095 §4).
    if source_is_member and value != ExternalPositionProvenance.RECEIVED.value:
        raise DomainError(EXTERNAL_POSITION_MEMBER_IS_RECEIVED_ONLY)
    if value == ExternalPositionProvenance.DISCOVERED.value:
        if organisation is None:
            raise DomainError(EXTERNAL_POSITION_NEEDS_ORGANISATION)
        if label:
            raise DomainError(EXTERNAL_POSITION_LABEL_IS_RECEIVED_ONLY)
        return value, ""
    # 5. Received feedback may name nobody.
    #
    #    It used to require an organisation or an `Allikas`, and the refusal was
    #    `EXTERNAL_POSITION_NEEDS_AUTHOR_OR_LABEL`. The rule was meant to stop a
    #    file carrying an anonymous claim, and for `DISCOVERED` it still does
    #    (above). For feedback somebody sent *to this office* it did the
    #    opposite of what it intended: a lawyer writing down what a member said
    #    on the telephone has neither a catalogue row nor a name for a
    #    collection, and a form that will not save until one of them exists is
    #    what makes people invent one (OWNER-01, docs/adr/0101).
    #
    #    The record is still never empty — `EXTERNAL_POSITION_NEEDS_SOURCE`
    #    means a position, a link or a file is always present. What may be
    #    absent is whose it was, and that absence is itself the honest record.
    return value, label


@transaction.atomic
def record_external_position(
    *,
    matter: Matter,
    organisation: Any,
    provenance: Any = ExternalPositionProvenance.DISCOVERED.value,
    source_label: str = "",
    url: str = "",
    stated_on: Any = None,
    stated_on_precision: str = DatePrecision.EXACT.value,
    summary: str = "",
    lawyer_note: str = "",
    source_is_member: bool = False,
    engagement: Any = None,
    attachment_count: int = 0,
    actor: Any = None,
) -> MatterExternalPosition:
    """Record one other organisation's stated position on this Matter.

    Writes no `Entry`. One act must not become two records — a structured
    position and a narrative note saying the same thing — because the day they
    disagree there is no way to tell which was meant (the rule `add_engagement`
    states for the same reason).

    Writes no `Submission`, no `NextAction`, no `MatterImportantDate` and no
    work item, and moves no `Matter.response_deadline`. What somebody else
    published is a fact about the world; what is owed by this office is work,
    and only the second is modelled as work (docs/adr/0084 §5).

    ``provenance`` is the distinction the lawyers asked for — whether somebody
    gave this to Koda or Koda found it somewhere — and it is **required in
    substance**: the parameter defaults to `DISCOVERED` for the historical callers
    that have no better answer, and `LEGACY` is refused, so no person's save can
    file a record as unspecified. With `RECEIVED`, ``source_label`` may answer
    *whose feedback this is* in place of an organisation, which is the one thing
    an aggregate survey result needs and the only place the authorship rule bends
    (`_external_position_authorship`, docs/adr/0091 §3).

    ``lawyer_note`` is this office's own reading of the position, and it is **not
    a source**. Nothing in :func:`_external_position_source` counts it: a record
    whose only content is Koda's comment on something nobody can read is a record
    of nothing. It is stored, rendered and audited separately from ``summary`` at
    every step, because a file that attributes this office's criticism to the
    body being criticised is a file that lies about a professional record
    (docs/adr/0091 §4).

    ``attachment_count`` is how many files the caller is about to capture
    against this record. It is a count rather than the documents themselves
    because the `DocumentLink` cannot exist until this row does, so the source
    rule has to be decided from what the caller *holds* — and deciding it here,
    before the insert, is what makes a save that records nothing leave nothing
    behind. It is one of three answers: ``summary`` and ``url`` are the other
    two, and a position carrying only the first is an ordinary complete record.
    The caller then captures the files in the same transaction, so «promised a
    file and captured none» unwinds the position with it
    (`app.matters.workspace.add_matter_external_position`).

    ``stated_on_precision`` says how exactly ``stated_on`` is known, and
    ``stated_on`` is then the **anchor** of that period — normalised through
    the same `app.workflow.dates.bounds_for` as every other period on this
    product, so a quarter stated here is the same stored value as a quarter
    stated anywhere else. An unknown date is normalised back to `EXACT`:
    absence has no precision (docs/adr/0079 §2).

    **Takes no closed-Matter lock of its own.** The person's door is
    `app.matters.workspace.add_matter_external_position`, which locks the Matter
    and refuses a closed one before it calls this — the shape `add_engagement`
    and `add_matter_engagement` already have, and the reason is the same one
    R2-02 states: a page is not a boundary.
    """
    kind, clean_label = _external_position_authorship(
        provenance=provenance,
        organisation=organisation,
        source_label=source_label,
        source_is_member=bool(source_is_member),
    )
    clean_url = normalize_external_position_url(url)
    # Trimmed *before* the source rule reads it, so a `Seisukoht` of three
    # spaces cannot be the thing that makes an otherwise empty record savable.
    clean_summary = (summary or "").strip()[:EXTERNAL_POSITION_SUMMARY_MAX_LENGTH]
    # **Not passed to the source rule, and that is the point.** A `Juristi
    # märkus` is this office's reading of a position, so a record whose only
    # content is Koda's opinion of something nobody can read is a record of
    # nothing. The three sources stay the three sources (docs/adr/0091 §4).
    clean_note = (lawyer_note or "").strip()[:EXTERNAL_POSITION_LAWYER_NOTE_MAX_LENGTH]
    _external_position_source(clean_url, attachments=attachment_count, summary=clean_summary)
    related = _external_position_engagement(matter, engagement)
    _external_position_round_answer(kind, related)
    precision = _normalised_precision(stated_on, stated_on_precision)

    position = MatterExternalPosition.objects.create(
        matter=matter,
        organisation=organisation,
        provenance=kind,
        source_label=clean_label,
        url=clean_url,
        stated_on=stated_on,
        stated_on_precision=precision,
        summary=clean_summary,
        lawyer_note=clean_note,
        source_is_member=bool(source_is_member),
        engagement=related,
        # A reply is never less restricted than the round it answers; its files
        # then inherit it through the capture (docs/adr/0162 §1, 0137).
        visibility_override=restriction_inherited_from(related),
        created_by=actor,
    )
    record_change_event(
        event_type=ChangeEventType.EXTERNAL_POSITION_RECORDED,
        matter=matter,
        actor=actor,
        obj=position,
        summary=position.author_label[:200],
        payload={
            "provenance": position.provenance,
            "organisation": str(organisation.pk) if organisation is not None else None,
            # Whether the answers were named by a label, not what the label says:
            # the label is on the record where a reader can correct it, and an
            # audit row holding a second copy is a worse copy nobody maintains
            # (the rule `ENGAGEMENT_FEEDBACK_CLOSED` keeps for its prose).
            "has_source_label": bool(position.source_label),
            # The date and its precision together, never the anchor on its own:
            # a payload carrying `2026-10-01` and nothing else says «1 October»
            # to whoever reads it back, which is the invention docs/adr/0079 §2
            # exists to refuse.
            "stated_on": position.stated_on.isoformat() if position.stated_on else None,
            "stated_on_precision": position.stated_on_precision,
            # Whether there is an address, not what it is. The address is on the
            # record where a reader can open and correct it; the source events
            # below are what say where it points and when that moved.
            "has_url": bool(position.url),
            "has_summary": bool(position.summary),
            # **That the lawyer wrote a note, never the note.** An audit payload
            # carrying this office's comment beside the organisation's identifier
            # is the one place the two could be read back as one statement, which
            # is exactly what the column exists to prevent (docs/adr/0091 §4).
            "has_lawyer_note": bool(position.lawyer_note),
            # The member marker itself, because unlike the two above it *is* the
            # whole fact rather than a stand-in for a body of text — there is
            # nothing substantive to withhold, and «who recorded this as a
            # member's» is exactly the question an audit trail is asked
            # (docs/adr/0095 §4).
            "source_is_member": position.source_is_member,
            "engagement": str(related.pk) if related is not None else None,
        },
    )
    if position.url:
        # The source, on its own event, from the first moment it exists. A
        # history whose only «where does this point» rows were corrections
        # could not answer the question for a record nobody ever corrected.
        record_change_event(
            event_type=ChangeEventType.EXTERNAL_POSITION_SOURCE_CHANGED,
            matter=matter,
            actor=actor,
            obj=position,
            summary=position.link_label[:200],
            payload={"url_from": None, "url_to": position.url},
        )
    return position


def record_external_position_document(
    *, position: MatterExternalPosition, document: Any, actor: Any = None
) -> None:
    """Record that one captured file is the evidence for this position.

    `DOCUMENT_CREATED` and `EVIDENCE_VERSION_ADDED` already say that bytes
    arrived on the Matter; neither of them says *what they are the evidence
    for*, which is the fact the `DocumentLink` row carries and the reason this
    event exists (docs/adr/0084 §7).

    The filename is the summary because it is what a reader recognises the file
    by and it is already in the two events above; the payload carries
    identifiers, as everything here does.
    """
    record_change_event(
        event_type=ChangeEventType.EXTERNAL_POSITION_DOCUMENT_LINKED,
        matter=position.matter,
        actor=actor,
        obj=position,
        summary=document.title[:200],
        payload={
            "document": str(document.pk),
            "organisation": (
                str(position.organisation_id) if position.organisation_id is not None else None
            ),
            "provenance": position.provenance,
        },
    )


@transaction.atomic
def correct_external_position(
    *,
    position: MatterExternalPosition,
    organisation: Any,
    url: Any,
    stated_on: Any,
    stated_on_precision: Any,
    summary: Any,
    engagement: Any,
    provenance: Any = None,
    source_label: str = "",
    source_is_member: Any = None,
    lawyer_note: Any = "",
    actor: Any = None,
    expected_revision: str | None = None,
) -> MatterExternalPosition:
    """`Muuda` on a `Väline seisukoht`, by a person, on a Matter that is open.

    **Correcting a position is normal interactive business work, and a closed
    Matter refuses it.** This is deliberately the rule `correct_engagement`
    keeps and deliberately *not* the one `edit_entry` keeps: an entry
    correction rewrites the wording of a narrative somebody authored and touches
    no canonical fact, while this moves the organisation, the date, the source
    and the relation of a structured record that the chronology reads. If that
    has to change on a finished file, the file is reopened, the work is done and
    it is closed again — which leaves somebody's name on both decisions
    (docs/adr/0075 §12, docs/adr/0076 §2, docs/adr/0084 §8).

    It is deliberately *not* `correct_website_overview_link`'s narrow exception
    either. That one may run on a closed Matter because the transition it
    performs cannot create anything: it moves an address on a row that is
    already published and refuses every other state. Here every field is
    substantive and there is no such guarded half to carve out.

    **Optimistic concurrency, and a stale save writes nothing at all.** The row
    is locked, the token is compared against the *locked* row — so the version
    compared against is the committed one — and the comparison happens before
    any value is decided, so a refusal cannot have half-applied the metadata and
    left the source behind. ``None`` means «no opinion» and is what a caller
    holding no earlier version passes (`update_engagement`, QA-09).

    Every field is named on every save, unlike `update_engagement`'s `_UNSET`
    sentinel: this function has exactly one caller, a correction form that
    renders every box, so «not mentioned» is not a state it can be in — and an
    emptied box has to be able to clear a column. That claim is a test
    (`tests/test_invariant_claims_are_tested.py`): a second caller fails it and
    has to revisit this contract first (JARCH-008).

    ``provenance`` is the one exception, and it is a sentinel rather than a value:
    `None` means «this form did not ask». It exists for the historical corpus —
    a `LEGACY` row whose link needs fixing must not be forced to claim a
    provenance nobody established, and `_external_position_authorship` refuses
    `LEGACY` as an answer precisely so that no *new* record can be filed as
    unspecified. A correction form that renders the control posts a real value and
    moves the column like any other field (docs/adr/0091 §3.4).
    """
    locked_matter = lock_open_matter_for_business_write(position.matter_id)
    try:
        current = MatterExternalPosition.objects.select_for_update(no_key=True).get(
            pk=position.pk, matter=locked_matter
        )
    except MatterExternalPosition.DoesNotExist:
        raise DomainError("Seda välist seisukohta ei ole sellel teemal.") from None

    if expected_revision is not None and external_position_revision(current) != expected_revision:
        raise ExternalPositionConflict(current)

    # **The provenance a correction does not mention is the one the record has.**
    # `None` means «not asked», which is what the historical corpus needs: a
    # `LEGACY` row corrected for a typo in its link must not be forced to claim a
    # provenance nobody established, and `_external_position_authorship` refuses
    # `LEGACY` as an *answer*. A form that renders the control posts a real value
    # and moves the column like any other field (docs/adr/0091 §3.4).
    if provenance is None and current.provenance == ExternalPositionProvenance.LEGACY:
        # A historical row keeps its unspecified provenance, and the two rules
        # `LEGACY` can still break are asked anyway: it must name an organisation
        # — every one of them does, because the column was `NOT NULL` when they
        # were written — and it may not acquire a received-feedback `Allikas`.
        kind = ExternalPositionProvenance.LEGACY.value
        clean_label = ""
        if organisation is None:
            raise DomainError(EXTERNAL_POSITION_NEEDS_ORGANISATION)
        if (source_label or "").strip():
            raise DomainError(EXTERNAL_POSITION_LABEL_IS_RECEIVED_ONLY)
    else:
        kind, clean_label = _external_position_authorship(
            provenance=provenance if provenance is not None else current.provenance,
            organisation=organisation,
            source_label=source_label,
            # **The mark this correction is not changing, checked against the
            # provenance it might.** `source_is_member` is absent from
            # `proposed` below, so a correction never moves it — but a caller
            # that moves the *provenance* off `RECEIVED` on a row carrying one
            # would leave the pair invalid, and the `CHECK` would answer with an
            # `IntegrityError` from inside a transaction that has already taken
            # two row locks. Asked here instead, it is an Estonian sentence on
            # the way in, which is the same reason the authorship rules are
            # stated in this helper as well as in the database
            # (docs/adr/0095 §4).
            #
            # The mark as this save would leave it: the corrected value where
            # the caller stated one, and the stored one where it did not.
            # `Muuda` states one now — the box was saveable and never
            # correctable, so a tick made by mistake was permanent and a tick
            # made on purpose was invisible (QA-014) — and the import paths
            # still pass nothing.
            source_is_member=(
                current.source_is_member if source_is_member is None else bool(source_is_member)
            ),
        )
    # The address as this row holds it is kept even when it carries userinfo —
    # a `LEGACY` row out of the historical register is not rewritten — and only
    # a newly typed or changed one is refused (owner decision D10).
    clean_url = normalize_external_position_url(url, stored=current.url)
    clean_summary = (summary or "").strip()[:EXTERNAL_POSITION_SUMMARY_MAX_LENGTH]
    clean_note = (lawyer_note or "").strip()[:EXTERNAL_POSITION_LAWYER_NOTE_MAX_LENGTH]
    # The source rule, asked again and against what this save would *result*
    # in — not against what the record holds now. A correction that empties the
    # address of a position whose `Seisukoht` says what the ministry wrote is
    # an ordinary correction; one that empties the last of the three leaves a
    # record holding nothing, which is the one state this record may never be
    # in. The document half is counted from the link table rather than assumed,
    # because the files were captured by a different operation than this one
    # and this form does not render them. Only **live** files count: a link to
    # a document somebody removed through `Eemalda dokument` stays in the table
    # and is no longer anything a reader can open (QA-SUBDOCS-02,
    # docs/adr/0167 §1).
    _external_position_source(
        clean_url,
        attachments=0,
        documents=live_source_document_count(current),
        summary=clean_summary,
    )
    related = _external_position_engagement(locked_matter, engagement)
    _external_position_round_answer(
        kind, related, kept_id=current.engagement_id, kept_kind=current.provenance
    )
    precision = _normalised_precision(stated_on, stated_on_precision)

    proposed: dict[str, Any] = {
        "organisation_id": organisation.pk if organisation is not None else None,
        "provenance": kind,
        "source_label": clean_label,
        "url": clean_url,
        "stated_on": stated_on,
        "stated_on_precision": precision,
        "summary": clean_summary,
        "lawyer_note": clean_note,
        "engagement_id": related.pk if related is not None else None,
    }
    if source_is_member is not None:
        # Absent unless the caller asked, so a path that does not render the
        # box cannot clear a mark somebody set. `_external_position_authorship`
        # above has already refused the combination this could otherwise make
        # invalid — a member's mark on anything but received feedback.
        proposed["source_is_member"] = bool(source_is_member)
    changed = [field for field, value in proposed.items() if getattr(current, field) != value]
    if not changed:
        # Nothing moved, so nothing is recorded. An audit row for a save that
        # changed no value would be a history of somebody pressing a button
        # (`update_engagement`).
        return current
    if (
        "engagement_id" in changed
        and restriction_inherited_from(related) == Visibility.RESTRICTED
        and current.visibility_override != Visibility.RESTRICTED
    ):
        # Re-pointed at a restricted round, the reply takes the round's
        # restriction; never relaxed here (docs/adr/0162 §1).
        proposed["visibility_override"] = Visibility.RESTRICTED.value
        changed.append("visibility_override")
    payload: dict[str, Any] = {"fields": sorted(changed)}
    if "organisation_id" in changed:
        payload["organisation_from"] = (
            str(current.organisation_id) if current.organisation_id is not None else None
        )
        payload["organisation_to"] = str(organisation.pk) if organisation is not None else None
    if "provenance" in changed:
        # Both values in full. A row that moved from «meile saadetud» to «teiste
        # arvamus» changed what the file claims about how it learned something,
        # which is a change a reader auditing provenance has to be able to see.
        payload["provenance_from"] = current.provenance
        payload["provenance_to"] = kind
    if "stated_on" in changed:
        payload["stated_on_from"] = current.stated_on.isoformat() if current.stated_on else None
        payload["stated_on_to"] = stated_on.isoformat() if stated_on else None
    if "stated_on_precision" in changed:
        # Recorded whenever it moves, including when the anchor did not:
        # *oktoober 2026* corrected to *IV kvartal 2026* keeps `2026-10-01` and
        # changes what that number means, so a payload carrying only the date
        # would say nothing had happened.
        payload["stated_on_precision_from"] = current.stated_on_precision
        payload["stated_on_precision_to"] = precision
    if "engagement_id" in changed:
        payload["engagement_from"] = (
            str(current.engagement_id) if current.engagement_id is not None else None
        )
        payload["engagement_to"] = str(related.pk) if related is not None else None

    url_from = current.url
    engagement_from_id = current.engagement_id
    # `Allikas` and `Juristi märkus` are in `fields` by name and nowhere else in
    # this payload, deliberately. The first is short enough to copy and is still
    # the record's to correct; the second is this office's own words, and an
    # audit table holding them beside the organisation's identifier is the one
    # place a reader could take them for the organisation's
    # (docs/adr/0091 §4, §3.3).
    for field, value in proposed.items():
        setattr(current, field, value)
        setattr(position, field, value)
    current.save(update_fields=[*changed, "updated_at"])

    record_change_event(
        event_type=ChangeEventType.EXTERNAL_POSITION_CORRECTED,
        matter=locked_matter,
        actor=actor,
        obj=current,
        summary=current.author_label[:200],
        payload=payload,
    )
    if "url" in changed:
        # Its own event beside the correction, carrying both addresses in full.
        # Where a position points is the change a reader is most likely to be
        # auditing — an address that quietly became a different page is the one
        # way this record can lie — and a history that buried it in a list of
        # moved field names could not answer it.
        record_change_event(
            event_type=ChangeEventType.EXTERNAL_POSITION_SOURCE_CHANGED,
            matter=locked_matter,
            actor=actor,
            obj=current,
            summary=current.link_label[:200],
            payload={"url_from": url_from or None, "url_to": current.url or None},
        )
    if "engagement_id" in changed:
        # **An answer moved between rounds takes its effect on the waits with
        # it** (bug-bounty R2-02, docs/adr/0167 §2 and its 2026-10-23
        # amendment). The round it left is reopened exactly as `Kustuta` would
        # reopen it — only if this answer (or one that left earlier) finished
        # it and no live answer is left there. The round it now answers is
        # treated as `Lisa tagasiside` treats it: the first answer to an open
        # round finishes its wait; a finished one keeps its closure. Under the
        # Matter's lock taken above, then the round rows: the removal's order.
        from app.matters import engagement_replies

        engagement_replies.reopen_wait_after_reply_moved(
            position=current,
            from_engagement_id=engagement_from_id,
            matter=locked_matter,
            actor=actor,
        )
        if related is not None and current.removed_at is None:
            engagement_replies.finish_wait_on_reply(engagement=related, actor=actor, reply=current)
    return current
