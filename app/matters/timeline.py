"""The professional timeline.

One projection over two sources: authored ``Entry`` records and the selected
``ChangeEvent`` rows that a lawyer would actually want to see. There is no third
history model, and ``SecurityAuditEvent`` never appears here — access and
download traces are a compliance record, not professional chronology
(master specification 16.5).

One save, one line
------------------

A composer save is one thing a person did, and it can legitimately write five
canonical records: a note, a captured file, a superseded next action, a
consultation and a closure. Rendering five lines for it is what turned the
chronology into an audit log — "Järgmiseks määratud", "Tõendiversioon lisatud",
"Sissekanne lisatud", one under the other, for a single click.

So the events are *grouped*, never suppressed. Every underlying
``ChangeEvent`` still exists, still says exactly what it said, and is still
readable through the technical history; what changes is that the ones sharing an
``operation_id`` render as one item with one sentence describing what the person
did. Rows written outside a composer save carry no operation and stand alone,
which is what they have always been (Teema redesign §11.1).
"""

from __future__ import annotations

import html
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from typing import Any, cast

from django.db import models
from django.db.models.functions import Cast, Coalesce, TruncDate
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.audit.visibility import scope_change_events
from app.core.authorization import ROLES_WITH_BUSINESS_READ
from app.core.dates import format_estonian_date, start_of_local_day
from app.core.templatetags.counts import counted
from app.matters import selectors
from app.matters.entry_enums import EntryKind
from app.matters.enums import EngagementKind, WebsiteOverviewStatus
from app.matters.headlines import kind_and_title
from app.matters.models import (
    Entry,
    Matter,
    MatterEngagement,
    MatterExternalPosition,
    MatterProceduralDevelopment,
    MatterWebsiteOverview,
)
from app.submissions.enums import RecipientRole
from app.submissions.links import linked_submissions_by_overview
from app.submissions.models import Submission, SubmissionRecipient
from app.workflow.dates import format_at_precision, period_starts_after
from app.workflow.enums import closure_reason_label
from app.workflow.lateness import is_past_period

#: Events worth a line in the chronology. Field-level noise is deliberately
#: absent: a lawyer scrolling six months of work does not need to see that a
#: deadline was corrected by a day, and burying the meeting notes under that
#: kind of traffic is how a timeline stops being read. A deletion is absent too,
#: a deleted opinion's included (owner, 2026-12-22): «Muudatused» has it.
TIMELINE_EVENT_TYPES: tuple[str, ...] = (
    ChangeEventType.MATTER_CREATED,
    ChangeEventType.MATTER_ASSIGNED,
    ChangeEventType.MATTER_STAGE_CHANGED,
    ChangeEventType.NEXT_ACTION_SET,
    ChangeEventType.NEXT_ACTION_COMPLETED,
    ChangeEventType.SUBMISSION_WITHDRAWN,
    ChangeEventType.EVIDENCE_VERSION_ADDED,
    ChangeEventType.MATTER_CLOSED,
    ChangeEventType.MATTER_REOPENED,
)

#: **`SUBMISSION_SENT` is deliberately not on that list since docs/adr/0092.**
#:
#: A sent `Koja arvamus` is a canonical record — `Submission` — and it is read
#: as one by :func:`projected_milestones`, like every other structured fact on
#: this page. The event said the same thing from one step further away: its
#: `occurred_at` is the moment somebody pressed the button, which for an opinion
#: reconstructed from the historical register is a fact about the import and not
#: about the letter, and its addressees were a copy in a payload rather than the
#: `SubmissionRecipient` rows the record holds. Reading the record fixes both and
#: removes the last place a business date on this page came out of an audit row
#: (docs/adr/0092 §3).

#: Events that say **which operation wrote a projected record**, and are never
#: rendered themselves.
#:
#: One lawyer act can write several canonical records: `+ Menetluse areng` files
#: the development, moves `Hetkeseis` and sets `Järgmiseks` in one transaction
#: and one `composer_operation`. Three canonical writes, three audit rows, and
#: — until docs/adr/0092 — three chronology lines for one thing a person did.
#:
#: The record itself carries no operation column, deliberately: an operation is
#: an audit fact about how something was written, not a property of the fact
#: (`ChangeEvent.operation_id`). So the row that ties the development to the
#: stage change is its own `PROCEDURAL_DEVELOPMENT_RECORDED` event, read here and
#: rendered nowhere — exactly the role `ENTRY_ADDED` already plays for a note.
#:
#: **Only an explicit operation identifier groups anything.** Not a shared
#: minute, not a shared author, not a similar title, not the same organisation
#: and not a matching filename. There is no time window and no prose matching
#: here, and adding one would be manufacturing a relationship nobody recorded
#: (docs/adr/0092 §6).
#:
#: **Two more since docs/adr/0126 §4**, each the act that can finish the open
#: step: `SUBMISSION_SENT` ties a sent `Koja arvamus` to the save that sent it,
#: and `ENGAGEMENT_FEEDBACK_CLOSED` ties a `Kaasamine` to the save that ended its
#: wait. Neither has ever been a row — the send is read off its `Submission` and
#: the closure off its round — so being read and never rendered changes nothing
#: about either.
#:
#: **And two more since docs/adr/0133 §7**, each the record a `Tööplaan` step
#: started from `PRAEGUNE TEGEVUS` is finished by: `ENGAGEMENT_ADDED` ties a new
#: `Kaasamine` to the save that asked the members, and
#: `WEBSITE_OVERVIEW_PUBLISHED` ties a published `Ülevaade / uudis` to the save
#: that recorded it. Neither was ever a row; the round and the overview are
#: read off their records.
RECORD_OPERATION_EVENT_TYPES: tuple[str, ...] = (
    ChangeEventType.PROCEDURAL_DEVELOPMENT_RECORDED,
    ChangeEventType.SUBMISSION_SENT,
    ChangeEventType.ENGAGEMENT_FEEDBACK_CLOSED,
    ChangeEventType.ENGAGEMENT_ADDED,
    ChangeEventType.WEBSITE_OVERVIEW_PUBLISHED,
)

#: What a save decided **as a consequence of the record it was saved with**.
#:
#: A stage change and a next step written inside a `+ Menetluse areng` save are
#: not two further acts; they are what that one act did to the file, and they
#: read as two short lines under its row rather than as two rows of their own.
#:
#: Folded **only** onto a record this reader can actually see. A development
#: restricted below its Matter contributes no row, so its stage change stands
#: alone exactly as a stage change recorded from the header does — which is what
#: it is, and which says nothing about a record nobody may read
#: (AUTH-003, docs/adr/0092 §7).
#:
#: **And a step the save finished** (docs/adr/0126 §4). «Arvamus välja» saved
#: with `Märgi praegune tegevus tehtuks` finished the step it was, and the
#: completion is that act's consequence — the same reasoning, the same fold. Read
#: alone it was a muted «märkis eelmise sammu tehtuks» row beside the opinion:
#: a second line for one act, naming no step.
OPERATION_EFFECT_EVENT_TYPES: tuple[str, ...] = (
    ChangeEventType.MATTER_STAGE_CHANGED,
    ChangeEventType.NEXT_ACTION_SET,
    ChangeEventType.NEXT_ACTION_COMPLETED,
)

#: **Which effects fold onto which kind of row**, keyed by the event that ties
#: the row's record to its operation.
#:
#: A development keeps exactly the two it has always folded. A finished wait
#: folds the one thing it can do to the step — finish it — and nothing else: a
#: stage moved, or a step set, inside one would stand as its own row rather than
#: be quietly absorbed by a fold nobody decided (docs/adr/0126 §4). A send folds
#: that and the step it sets — its own `Arvamuse järelkontroll`, scheduled by the
#: send itself (docs/adr/0146 §1).
FOLDED_EFFECTS: dict[str, frozenset[str]] = {
    ChangeEventType.PROCEDURAL_DEVELOPMENT_RECORDED.value: frozenset(
        {ChangeEventType.MATTER_STAGE_CHANGED.value, ChangeEventType.NEXT_ACTION_SET.value}
    ),
    # A send finishes the step it was (docs/adr/0126 §4) and, since
    # docs/adr/0146, schedules the opinion's first `Arvamuse järelkontroll`:
    # «Arvamus välja» reads «→ Kontrolli, kas adressaat …» under it rather than
    # the check standing as a second row for the one act.
    ChangeEventType.SUBMISSION_SENT.value: frozenset(
        {ChangeEventType.NEXT_ACTION_COMPLETED.value, ChangeEventType.NEXT_ACTION_SET.value}
    ),
    ChangeEventType.ENGAGEMENT_FEEDBACK_CLOSED.value: frozenset(
        {ChangeEventType.NEXT_ACTION_COMPLETED.value}
    ),
    # A round asked from `Kaasa liikmeid` and an overview published from
    # `Koosta kodulehe ülevaade` each finish the step they were started from,
    # and nothing else (docs/adr/0133 §7).
    ChangeEventType.ENGAGEMENT_ADDED.value: frozenset(
        {ChangeEventType.NEXT_ACTION_COMPLETED.value}
    ),
    ChangeEventType.WEBSITE_OVERVIEW_PUBLISHED.value: frozenset(
        {ChangeEventType.NEXT_ACTION_COMPLETED.value}
    ),
}


#: An entry the composer just created also produces an ENTRY_ADDED change event.
#: The entry itself is the richer of the two, so the event is not rendered
#: again — otherwise every note would appear twice. It is still *read*, because
#: it is what says which operation the entry belongs to.
SUPPRESSED_WHEN_ENTRY_SHOWN: frozenset[str] = frozenset(
    {ChangeEventType.ENTRY_ADDED, ChangeEventType.ENTRY_EDITED}
)

#: How one composer save is described, in the order the clauses read. Estonian
#: third person, because the line begins with the person's name: "Marko lisas
#: märkuse ja määras järgmise tegevuse."
#: Two verbs went when the approved target gave those facts rows of their own.
#:
#: `lisas olulise tähtaja` and `lisas kaasamise` used to be clauses precisely
#: because the deadline and the consultation had standing sections showing them —
#: a row would have been the same fact twice. Those sections are gone, the
#: canonical records are projected into the chronology as milestones, and the
#: clause is now the duplicate: «Marko lisas märkuse ja lisas kaasamise» directly
#: above «Kaasamine: liikmed» says one act twice (docs/adr/0074 §14).
#:
#: `märkis arvamuse saadetuks` and `lõpetas teema` went for the same reason:
#: `SUBMISSION_SENT` and `MATTER_CLOSED` are milestone rows now.
#: The clause a step-setting save reads as when it cannot name the step
#: (`_verbs_for`, `TimelineItem.step_only`).
STEP_SET_CLAUSE = "määras järgmise tegevuse"

#: What adding a `Muu` or a `Kohtumine` is called, when the save did more than
#: that. A note needs no clause of its own — a note is what an authored row is —
#: but «Sandra KOHTUMINE lisas dokumendi» reads as the meeting adding a file;
#: «Sandra KOHTUMINE lisas kohtumise ja lisas dokumendi» says what the person
#: did, in the chronology's own «lisas …» clauses (JUX-011).
ENTRY_RECORD_CLAUSES: dict[str, str] = {
    EntryKind.MEETING.value: "lisas kohtumise",
    EntryKind.OTHER.value: "lisas materjali",
}

_CLAUSES: tuple[tuple[str, str], ...] = (
    (ChangeEventType.EVIDENCE_VERSION_ADDED, "lisas dokumendi"),
    (ChangeEventType.NEXT_ACTION_SET, STEP_SET_CLAUSE),
    (ChangeEventType.NEXT_ACTION_COMPLETED, "märkis eelmise sammu tehtuks"),
)

#: The events projected as milestones: things that happened *to the file*, as
#: opposed to work somebody did on it. Being a milestone decides what a row says
#: (a date, no clock time) and not how loudly it is drawn — that is
#: `TimelineItem.is_primary`, and of these only `MATTER_CLOSED` is primary.
#:
#: Each one takes a row of its own even when it shares a composer operation with
#: an entry, which is the one place this projection deliberately does not group.
#: A save that wrote a note and changed the stage did two separable things to the
#: record, and the target shows them as two rows — the note under its author, the
#: stage as a milestone — rather than as one line with a clause
#: (TEEMA_TARGET_SPEC §E, docs/adr/0074 §14).
MILESTONE_EVENT_TYPES: frozenset[str] = frozenset(
    {
        ChangeEventType.MATTER_CREATED,
        ChangeEventType.MATTER_STAGE_CHANGED,
        ChangeEventType.SUBMISSION_WITHDRAWN,
        ChangeEventType.MATTER_CLOSED,
        ChangeEventType.MATTER_REOPENED,
    }
)

#: What a milestone event is called on the chronology. The target's own words
#: where it has them — `Arvamus välja`, `Teema loodud` — and the audit
#: vocabulary's where it does not, because inventing a second name for an event
#: type is how two surfaces start describing one act differently.
_MILESTONE_LABELS: dict[str, str] = {
    ChangeEventType.MATTER_CREATED.value: "Teema loodud",
}

#: The origin whose creation row is not drawn at all (owner, 2026-12-28: «we do
#: not need to show the import from registry»): the day of the register import
#: says nothing about the file. The event itself stays, on «Muudatused» too.
_REGISTER_IMPORT_ORIGIN = "LEGACY_IMPORT"

#: QA-03 / F-04: the creation row of a record brought over from OneNote. Its day
#: is the import's — true, and audit — so it says «imported», never «loodud»:
#: «Teema loodud 10.11.2026» beside «Saabus 21.1.2011» read as if the 2011 file
#: were opened last month. The words are `MatterOrigin`'s own; the origin is the
#: one the creation event recorded.
_IMPORTED_ORIGIN_LABELS: dict[str, str] = {
    "LEGACY_ONENOTE": "Imporditud OneNote'ist",
}

#: **Imported historical files read on the day they were added to OneNote**
#: (docs/adr/0092 §6, amendment of 2026-10-20; supersedes the import-day row
#: of 2026-10-19).
#:
#: An import that brings a dossier's files over writes one
#: `EVIDENCE_VERSION_ADDED` per file, with no actor and no operation, stamped
#: with the moment of the import — which is true, and is audit, not history.
#: The history is when each file was added to the OneNote page: the source's
#: own `creationTime` of the element holding it, which the import stores as
#: `LegacySourceResource.source_added_at` (source provenance, never an audit
#: time and never a date read out of a filename).
#:
#: So the files an import brought read as **one row per Tallinn calendar day of
#: addition** — «Dokument lisatud OneNote'i · 30.8.2021», or «OneNote'i lisati 3
#: dokumenti» — keyed on the earliest addition that day, so the row sorts at its
#: real place among the Teema's work. Files whose source carries no time read
#: as **one** honest row, «… — lisamise kuupäev teadmata», with no date at all;
#: it sorts where the import put the files and claims nothing about when.
#:
#: Grouped only by what the import and the source recorded — the version is the
#: imported copy of a legacy source resource (`LegacySourceResourceImport`,
#: written by importers and nothing else), and the day is that resource's own
#: time. Never by a shared minute or a missing author. A person's upload has an
#: actor and keeps its own «lisas dokumendi» row, exactly as before; a file that
#: supports a record still reads on that record's row only
#: (`_versions_shown_on_their_record`), its own OneNote time on its document.
#: Every file under a row is linked to its exact bytes. Nothing is hidden, no
#: stored date or audit row changes.
HISTORICAL_IMPORT_ITEM = "HISTORICAL_DOCUMENTS_IMPORTED"
#: **The headline names the files, not the import** (2026-11-05): «EELNÕU.pdf ja
#: 3 muud faili» — the first file in page order and how many more
#: (`historical_notes.files_headline`). The row said «OneNote'i lisati 4
#: dokumenti», which is what the importer did; what the reader looks for is
#: which papers reached the file that day. The count stays on the row
#: (`TimelineItem.imported_documents`) and every file is listed under it
#: (`TimelineItem.historical_files`). The undated row keeps «kuupäev teadmata»
#: where the date would be, and claims no day.
#:
#: A historical note: a dated entry of a linked OneNote page, verbatim
#: (app/legacy_import/historical_notes.py), on `TimelineItem.historical_note`.
#: Projected from the page as it is stored; nothing is created. A file the
#: page's structure ties to the note reads under it and draws no document row.
HISTORICAL_NOTE_ITEM = "HISTORICAL_NOTE"
#: What stands in the date's place when the source has no time.
ONENOTE_UNDATED_DISPLAY = "kuupäev teadmata"
#: The subline of an undated document row, after its count and source.
ONENOTE_UNDATED_SUB = "lisamise kuupäev teadmata"
#: Said beside a file whose OneNote time is older than the page it is on now.
#: OneNote keeps an element's creation time when content is moved or copied in
#: from another page, so the day is when the file reached OneNote, not when it
#: reached *this* page — and the row says so rather than imply it.
ONENOTE_PREDATES_PAGE = "lisatud enne praeguse lehe loomist"
ONENOTE_PREDATES_PAGE_SOME = "{count} neist lisatud enne praeguse lehe loomist"

#: What a sent `Koja arvamus` is called on the chronology.
#:
#: `Arvamus välja` and not `Koja arvamus`: the strip above names the *thing*, and
#: the chronology names what happened to it — «välja» is what happened to the
#: letter. The two words were settled when the strip was built and are not
#: reopened here; what changed in docs/adr/0092 is where the row is read from,
#: not what it is called (app/matters/process_timeline.py `SENT_LABEL`).
SUBMISSION_MILESTONE = "Arvamus välja"
#: An official «no comments» answer is a send, not an opinion (docs/adr/0174).
NO_OBJECTION_MILESTONE = "Vastus välja"

#: What a published row prints where its publication date would go, when nobody
#: knows what that date is.
#:
#: The same three words a `Väline seisukoht` with no `stated_on` prints, and
#: deliberately the same: they are the same fact about the file — this happened,
#: and the day it happened is not recorded — and two spellings of it on one
#: chronology would read as two different situations. Since docs/adr/0089 §8 a
#: publication may legitimately be in this state.
#:
#: **Never `created_at` and never the day the row happens to sort on.** Printing
#: the day somebody typed the address in, beside «Ülevaade / uudis», would state
#: that the page went up that day — a fact about somebody else's website,
#: invented by this application (docs/adr/0089 §10).
WEBSITE_OVERVIEW_DATE_UNKNOWN = "Kuupäev teadmata"


def _join(verbs: Any) -> str:
    """ "lisas märkuse, lisas dokumendi ja määras järgmise tegevuse"."""
    parts = list(verbs)
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return f"{', '.join(parts[:-1])} ja {parts[-1]}"


#: Which dot the spine draws, and therefore what kind of thing this line is.
#: Four, because there are four answers a reader wants at a glance: somebody
#: wrote something, Koda sent something, somebody met somebody, or the
#: application recorded a change (design handoff 1b).
MARKER_ENTRY = "entry"
MARKER_SENT = "sent"
MARKER_MEETING = "meeting"
MARKER_SYSTEM = "sys"

#: Entry kinds that are a room with people in it. `Istung` and `Töörühm` are
#: meetings whatever the vocabulary calls them, and a spine that marked only
#: `Kohtumine` would draw the same file's three meetings three different ways.
_MEETING_KINDS: frozenset[str] = frozenset(
    {
        EntryKind.MEETING.value,
        EntryKind.HEARING.value,
        EntryKind.WORKING_GROUP.value,
    }
)


@dataclass(frozen=True)
class TimelineNextStep:
    """What one save decided, as its own strip under what the save said.

    The sentence and the date, and no stored kind. `mode` was carried here for
    one round after the chronology stopped printing it, on the reasoning that
    the register and the reporting surfaces still asked for the classification;
    neither does now, and a display read model holding a value with no reader is
    how one comes back (ADR 0052 §6, ADR 0054).

    Read off the `NextAction` the event points at rather than off the event's
    payload, so the date prints at the precision it was recorded to. The payload
    carries an anchor date and no precision, and rendering `01.09` for an
    action somebody recorded as *september 2026* would manufacture a day nobody
    named (master specification 3.5).
    """

    text: str
    date_label: str
    date_value: str
    #: What became of the step since (QA-03 / R9-03): `ActionStatus`'s own word —
    #: «Kehtiv», «Planeeritud», «Tehtud», «Tühistatud», «Asendatud» — and its key
    #: for the style. A planned row and the later row that completed it read as
    #: one activity; a step that was replaced is not mistaken for a live one.
    state: str = ""
    state_key: str = ""

    @property
    def date_line(self) -> str:
        """``21.08``, or empty when the step carries no date.

        The date, with no word in front of it saying which of three things it
        is. `date_label` is still read off the action for anything that wants
        it; this strip sits directly under the sentence it dates and does not
        (ADR 0052 §6).
        """
        return self.date_value


@dataclass(frozen=True)
class ChronologyLink:
    """One external address, named by what it is rather than by where it goes.

    `Smaily`, `Alchemer` — the provider, not the URL. A campaign address is
    mostly tracking parameters and a recipient token; printing it would push the
    row apart and put somebody's one-time key on the page in readable text. The
    label says which tool holds the material, and the address is where the link
    goes (docs/adr/0027, amended 2026-09-12).
    """

    label: str
    url: str


@dataclass(frozen=True)
class ChronologyMilestone:
    """A milestone row: something that happened to the file.

    Whether it is drawn with the 12 px accent dot is not decided here but by
    `TimelineItem.is_primary`; most milestones are supporting rows with the
    6 px muted dot (docs/adr/0074 §14, amended 2026-09-27).

    ``what`` is the headline — `Töövõit`, `Hetkeseis: Valitsuses`,
    `Kaasamine: liikmed`. ``sub`` is the optional second line.

    Milestones carry a **date, never a clock time**. A work entry says when
    somebody wrote it because two notes on one afternoon need separating; a
    commencement or a stage change happened on a day (TEEMA_TARGET_SPEC §E).

    ``links`` is empty for every milestone but a `Kaasamine` that was given one.
    A record whose working material lives in a mailing tool is only useful if a
    colleague can still reach it, and the chronology row is where that
    engagement is read.
    """

    what: str
    display_date: str
    sub: str = ""
    links: tuple[ChronologyLink, ...] = ()
    #: **Dated ahead of today** — a `Kaasamine`, a `Väline seisukoht`, a `Märge`
    #: or a publication recorded for a day that has not come (docs/adr/0121
    #: §3). Such a record used to be refused, and before that hidden until its
    #: day; it is a valid entry now, so the row is drawn and says `Eesolev`
    #: beside its date, the word an upcoming `Oluline tähtaeg` already carries
    #: (`UPCOMING_DATE_LABEL`), so the chronology is never read as claiming it
    #: already happened. Decided by the record's own period
    #: (`period_starts_after`): «september 2026» read in September is not ahead.
    ahead: bool = False
    #: **This office's own words, and never the source's.**
    #:
    #: Set by a `Väline seisukoht` and by a `Menetluse areng`, each carrying its
    #: own `Juristi märkus`. It is a
    #: field of its own rather than another clause appended to :attr:`sub`
    #: because the whole reason the column exists is that «MKM toetab varianti B»
    #: and «nende põhjendus ei arvesta liikmete kulumõjuga» must not become one
    #: sentence attributed to the ministry — and a `sub` that concatenated them
    #: would be exactly that, with a separator (docs/adr/0091 §4).
    #:
    #: The surface renders it under :attr:`own_note_label` on its own line.
    #: Nothing here decides how it looks; what is decided here is that it is not
    #: part of the source's statement.
    own_note: str = ""
    #: What that line is labelled — carried on the milestone rather than looked
    #: up by the template.
    #:
    #: Three templates render a milestone row: the generic chronology item, the
    #: `Väline seisukoht` partial and the `Kaasamine` one, each with a context of
    #: its own and the last two swap targets for their own corrections. A label
    #: in the page context would have to be added to every one of them, and the
    #: day somebody added a fourth the line would render with an empty label —
    #: which is the unattributed paragraph this field exists to prevent.
    #: Travelling with the value is the only shape in which it cannot go missing
    #: (docs/adr/0091 §4).
    own_note_label: str = ""


def document_info(document_id: Any) -> dict[str, str]:
    """A file's details from outside its list: the link, and the panel it opens.

    The link works without script and in a new tab: it leads to the file's row
    on Dokumendid with the same panel open (`app/documents/panel.py`).
    """
    kwargs = {"pk": document_id}
    return {
        "info_url": reverse("documents:document_detail", kwargs=kwargs) + "?paneel=andmed",
        "panel_url": reverse("documents:document_panel", kwargs=kwargs) + "?paneel=andmed",
    }


@dataclass(frozen=True)
class ChronologyFile:
    """One attachment under a work entry: its real name, and a link to its bytes.

    The link is to the ``DocumentVersion``, because `documents:download` is keyed
    on the exact bytes — which is what makes a link to evidence a link to
    evidence rather than to whatever the document holds today
    (templates/matters/partials/opinion_rail.html).
    """

    label: str
    url: str
    #: What tells this file from another with the same name under the same row.
    #:
    #: Empty on every file whose name is unique where it is printed, which is
    #: nearly all of them. Two different papers both called `lisa.pdf` attached
    #: to one step used to render as `lisa.pdf lisa.pdf` with nothing between
    #: them, while the stored bytes were correct and distinct all along —
    #: display ambiguity, fixed in the display (QA-016, `_disambiguate_files`).
    detail: str = ""
    #: What this file is **to the row's record**, where that is not obvious:
    #: on a sent opinion's row, the letter that went out
    #: (:data:`OPINION_SENT_FILE`) or one of the opinion's working documents
    #: (:data:`OPINION_WORKING_FILE`). Empty on every other file, whose row
    #: already says what it is (docs/adr/0129 §8).
    kind: str = ""
    #: Whether ``url`` renders the file in a new tab (`documents:open`) rather
    #: than saving it. Decided by `app.documents.inline.file_link` alone, so a
    #: file attached under any row — a step, a note, a closure — behaves the
    #: same way wherever it is printed.
    opens_inline: bool = False
    #: The attachment route, always: the explicit download beside a preview.
    download_url: str = ""
    #: What kind of file it is and how big — «PDF · 173 kB» — printed muted after
    #: the name in an open row, so twelve rows of one day can be compared
    #: without opening each file (owner 2026-12-18). Empty where neither is known.
    facts: str = ""
    #: The document's own address (`documents:document_detail`), for the ⓘ after
    #: the name — the name itself opens the file.
    info_url: str = ""
    #: The fragment that ⓘ opens in place (`documents:document_panel`).
    panel_url: str = ""

    @property
    def shown_detail(self) -> str:
        """The muted text after the name: the type and size, and the ordinal
        `_disambiguate_files` adds where two files share both name and size.

        `detail` is either the size (already the end of `facts`) or an ordinal
        («2.»); only the ordinal is added, and it is compared whole rather than
        looked for inside the size text."""
        if not self.facts:
            return self.detail
        if self.detail and not self.facts.endswith(self.detail):
            return f"{self.facts} · {self.detail}"
        return self.facts

    @classmethod
    def of_version(cls, version: Any, *, detail: str = "", kind: str = "") -> ChronologyFile:
        """The one way a timeline file is built from a `DocumentVersion`.

        Every caller goes through here, so the open-or-download decision is
        never made twice — and a new kind of row that attaches files inherits
        it without knowing it exists.
        """
        from app.documents.inline import file_link

        link = file_link(version)
        return cls(
            label=version.original_filename,
            url=link.href,
            detail=detail,
            kind=kind,
            opens_inline=link.opens_inline,
            download_url=link.download_url,
            facts=_file_facts(version),
            **(document_info(version.document_id) if getattr(version, "document_id", None) else {}),
        )


#: A sent opinion's own letter — `Submission.final_version`, the exact bytes.
OPINION_SENT_FILE = "saadetud"
#: One of a sent opinion's working documents — a `DocumentLink` to the send.
OPINION_WORKING_FILE = "toodokument"


@dataclass(frozen=True)
class TimelineItem:
    """One rendered line. ``occurred_at`` is what the reader sees.

    ``events`` carries every change event that belongs to the same professional
    action, including the one in ``event``. For a standalone row it holds that
    single event; for a composer save it holds all of them, and ``summary_verbs``
    is the sentence they add up to.
    """

    occurred_at: datetime
    created_at: datetime
    sort_key: str
    item_type: str
    entry: Entry | None = None
    event: ChangeEvent | None = None
    events: tuple[ChangeEvent, ...] = ()
    summary_verbs: tuple[str, ...] = ()
    #: What this save decided, when it decided anything. Attached after the
    #: page is assembled, in one query for the whole page.
    next_step: TimelineNextStep | None = None
    #: The step this act finished, when it was saved with `Märgi praegune
    #: tegevus tehtuks` — on a sent opinion's row or a finished round's, and on
    #: no other (docs/adr/0126 §4). Read off the `NextAction` like
    #: ``next_step``, in the same query.
    completed_step: TimelineNextStep | None = None
    #: Set on a milestone row and on nothing else. It decides what the row
    #: *says* — a headline and a date with no clock time, and the milestone's
    #: own correction element — and not how loudly it is drawn: the dot and the
    #: headline weight are both `is_primary` (docs/adr/0074 §14, amended
    #: 2026-09-27).
    milestone: ChronologyMilestone | None = None
    #: Files this save captured, attached after the page is assembled in one
    #: query, like ``next_step``.
    files: tuple[ChronologyFile, ...] = ()
    #: The canonical record a projected milestone stands for — the engagement,
    #: the deadline, the commencement, the win. Carried so the explicitly
    #: associated files can be read off it in one query for the whole page; a
    #: row projected from a `ChangeEvent` has none (docs/adr/0075 §10).
    record: Any = None
    #: `Hetkeseis → Kooskõlastusringil`, for a save that moved the file while it
    #: recorded something else.
    #:
    #: The stage label off the `MATTER_STAGE_CHANGED` event that shares this
    #: row's operation, and nothing else: no stage is read off the record, off
    #: the title or off the Matter, because the file's *current* stage is not
    #: what this row happened to do to it. Empty on every row whose operation
    #: moved no stage, which is nearly all of them (docs/adr/0092 §6).
    stage_effect: str = ""
    #: The rounds whose wait this sent opinion's save ended, by title — only
    #: rounds the save ended in its own operation and this reader may see. One
    #: act, one row: «Arvamus välja», and under it what it finished.
    closed_rounds: tuple[str, ...] = ()
    #: The `Arvamuse tähtaeg` this opinion was recorded as answering — read off
    #: `MatterResponseDeadline.submission`, the explicit link, never a date.
    answered_deadline: str = ""
    #: How many imported historical files this row stands for, on the one row
    #: per import (`HISTORICAL_IMPORT_ITEM`); 0 on every other row.
    imported_documents: int = 0
    #: Those files, in page order, as the expanded row lists them — on a
    #: `HISTORICAL_IMPORT_ITEM` row and no other (`historical_notes.HistoricalFile`).
    historical_files: tuple[Any, ...] = ()
    #: The row's moment is the source's own (a file's OneNote day), not the
    #: moment an import stored it: which period it reads in follows it
    #: (`app.matters.episode_timeline`).
    source_dated: bool = False
    #: The note a `HISTORICAL_NOTE_ITEM` row stands for
    #: (`historical_notes.HistoricalNoteRow`); ``None`` on every other row.
    historical_note: Any = None
    #: The files a `Lõpeta teema` brought, on its «Teema suletud» row and on no
    #: other: the `EVIDENCE_VERSION_ADDED` events written in the closing's own
    #: operation (`CLOSURE_FILES`). Apart from ``events`` on purpose — those
    #: say what a row *is* (grouped, its marker, its verbs), and a closure with
    #: a letter under it is still the closure.
    closure_evidence: tuple[ChangeEvent, ...] = ()
    #: The Tallinn day of a row that only filed documents — «lisas dokumendi»,
    #: «lisas 4 dokumenti» — and ``None`` on every other row. Every such row of
    #: one day is one row (`_one_row_per_day_of_files`, owner 2026-12-18).
    files_day: date | None = None
    #: The keys the rows merged into this one had, so a link copied from one of
    #: them before they were merged still finds it (`timeline_links`).
    row_aliases: tuple[str, ...] = ()
    #: More than one person added the files on this day's file row: the row
    #: names nobody.
    mixed_actors: bool = False

    @property
    def is_milestone(self) -> bool:
        return self.milestone is not None

    @property
    def is_historical_note(self) -> bool:
        """A dated note of a linked OneNote page (`HISTORICAL_NOTE_ITEM`)."""
        return self.historical_note is not None

    @property
    def website_overview(self) -> Any:
        """The `Ülevaade / uudis` this row stands for, when it stands for one.

        A named property rather than the template comparing `item_type` to a
        class name: the chronology offers `Paranda link` on exactly these rows,
        and a string comparison in a template is a rename away from silently
        offering it on none of them.
        """
        return self.record if isinstance(self.record, MatterWebsiteOverview) else None

    @property
    def is_entry(self) -> bool:
        return self.entry is not None

    @property
    def entry_gist(self) -> str:
        """What a `Muu` row's closed line says it is about (`entry_gist`)."""
        return entry_gist(self.entry)

    @property
    def entry_opening(self) -> str:
        """What any authored row's closed line says it is about (`entry_opening`)."""
        return entry_opening(self.entry)

    @property
    def external_position(self) -> Any:
        """The `Väline seisukoht` this row stands for, when it stands for one.

        A named property rather than the template comparing `item_type` to a
        class name: the chronology offers `Muuda` on exactly these rows, and a
        string comparison in a template is a rename away from silently offering
        it on none of them — the reasoning `website_overview` above states.
        """
        return self.record if isinstance(self.record, MatterExternalPosition) else None

    @property
    def submission(self) -> Any:
        """The sent `Koja arvamus` this row stands for, when it stands for one.

        A named property rather than a string comparison on `item_type`, for the
        reason `external_position` below states. Since docs/adr/0092 a sent
        opinion is projected from its own `Submission` rather than from the
        `SUBMISSION_SENT` audit event, so the row carries the record and the
        evidence it holds can be read off it.
        """
        from app.submissions.models import Submission

        return self.record if isinstance(self.record, Submission) else None

    @property
    def opinion_sent_files(self) -> tuple[ChronologyFile, ...]:
        """On a sent opinion's row: the letter that went out."""
        return tuple(file for file in self.files if file.kind == OPINION_SENT_FILE)

    @property
    def opinion_working_files(self) -> tuple[ChronologyFile, ...]:
        """On a sent opinion's row: its working documents, never the letter.

        The row groups its files under `Saadetud` and `Töödokumendid` exactly
        when this is not empty — so an opinion without working documents reads
        as it always has (docs/adr/0129 §8).
        """
        return tuple(file for file in self.files if file.kind == OPINION_WORKING_FILE)

    @property
    def procedural_development(self) -> Any:
        """The `Menetluse areng` this row stands for, when it stands for one.

        A named property rather than the template comparing `item_type` to a
        class name, for the reason `external_position` above states: the
        chronology offers `Muuda` on exactly these rows, and a string comparison
        in a template is a rename away from silently offering it on none of them.
        """
        return self.record if isinstance(self.record, MatterProceduralDevelopment) else None

    @property
    def is_engagement(self) -> bool:
        """Whether this milestone is a `Kaasamine`, and therefore correctable.

        Decided here rather than in the template, which cannot ask what kind of
        record it is holding without the question being spelled as a string
        comparison somebody renames a model out from under.
        """
        return isinstance(self.record, MatterEngagement)

    @property
    def is_primary(self) -> bool:
        """Whether this row is one of the few acts the chronology speaks up for.

        **Three, and the default is no.** A sent `Koja arvamus` — «Arvamus
        välja», the work this office exists to produce; a *published*
        `Ülevaade / uudis`, which is Koda saying something in public; and the
        Matter's closure, which ends the file. Each is an outcome Koda itself
        put out into the world, and a reader scanning six months of a file is
        looking for exactly those.

        Everything else is supporting: a `Märge`, feedback that reached us,
        somebody else's position, a consultation, a stage change, a deadline, a
        note. All of it still reads in full, in date order, with every control
        it had; it is only no longer drawn as loudly as the outcomes. Before
        this every milestone headline and every author's name was semibold, and
        a row saying «Märge» competed with one saying «Arvamus välja» (owner
        feedback, 2026-09-27).

        **Both halves of the row's prominence read this, and only this:** the
        12 px accent dot and the semibold headline for a primary row, the 6 px
        muted dot and the regular headline for every other. When the two weights
        were introduced the dot still followed `is_milestone`, so a `Märge` drew
        the big accent dot beside a regular headline (docs/adr/0074 §14,
        amended 2026-09-27).

        Decided on the record's type and the event's type, never on the words
        the row prints: a label is translated, renamed and shared between
        kinds, and a planned or cancelled `Ülevaade / uudis` carries the same
        headline as a published one.
        """
        if self.submission is not None:
            return True
        overview = self.website_overview
        if overview is not None:
            return bool(overview.is_published)
        return (
            self.milestone is not None
            and self.record is None
            and self.event is not None
            and self.event.event_type == ChangeEventType.MATTER_CLOSED
        )

    @property
    def row_key(self) -> str:
        """The row's own name on the page, stable across re-renders.

        `Teema käik` is an accordion (docs/adr/0074 §14, amended 2026-09-27):
        each row is one line until somebody opens it, and the toggle that opens
        it is named by that line. The line's id is built from this key, and so
        is the `data-kaik-rida` the script reads to reopen a row after the
        column is re-rendered around it — a `+ Lisa fail` that closed the row it
        was added to would hide the file it just attached.

        The record's own pk where the row stands for a record, because four of
        those rows draw their line inside their own correction element
        (`engagement_row.html` and its siblings), which knows the record and
        nothing about the item. `add()` sets `sort_key` to the same value, so
        the two spellings cannot disagree; an event-projected row or a work
        entry has no record and uses the key it was sorted by.
        """
        return str(self.record.pk) if self.record is not None else self.sort_key

    @property
    def removable(self) -> str:
        """The URL key for `Kustuta` on this row, or `""` where there is none.

        A named property rather than eight `isinstance` branches in the
        template, and resolved through `app.matters.removal`'s own table rather
        than through a second list here — so the families a lawyer may take off
        the file are written down exactly once, beside the models they name
        (OWNER-04, docs/adr/0102).

        **A grouped or system row is never removable through this.** Those are
        projected from `ChangeEvent`s, which are append-only by database
        trigger; there is no canonical business record under them to take off
        the file, and `Teema loodud` is not a mistake anybody made. An `Entry`
        row is removable and carries its record in `entry` rather than in
        `record`, which is why both are consulted.
        """
        from app.matters.removal import kind_of

        record = self.record if self.record is not None else self.entry
        if record is None:
            return ""
        kind = kind_of(record)
        return kind.key if kind is not None else ""

    @property
    def removable_label(self) -> str:
        """What kind of record this is, nominative, for the button's own name."""
        from app.matters.removal import kind_of

        record = self.record if self.record is not None else self.entry
        kind = kind_of(record) if record is not None else None
        return kind.label if kind is not None else ""

    @property
    def removable_genitive(self) -> str:
        """The same word in the case the confirmation sentence needs."""
        from app.matters.removal import kind_of

        record = self.record if self.record is not None else self.entry
        kind = kind_of(record) if record is not None else None
        return kind.genitive if kind is not None else ""

    @property
    def removal_revision(self) -> str:
        """The version of the record the drawn button is holding."""
        from app.matters.removal import record_revision

        record = self.record if self.record is not None else self.entry
        return record_revision(record) if record is not None else ""

    @property
    def marker(self) -> str:
        """Which dot the spine draws beside this line.

        Presentation only: nothing downstream decides authorization, membership
        or ordering from it. A grouped save with no note is still somebody's
        act and keeps the entry marker, which is the same distinction the muted
        system row exists to make (design handoff 1b).
        """
        if self.entry is not None:
            return MARKER_MEETING if self.entry.kind in _MEETING_KINDS else MARKER_ENTRY
        if self.submission is not None:
            return MARKER_SENT
        if self.imported_documents:
            # Several files, but nobody's act: the import's row.
            return MARKER_SYSTEM
        return MARKER_ENTRY if self.is_grouped else MARKER_SYSTEM

    @property
    def is_system(self) -> bool:
        """Something the application recorded, rather than something a person
        wrote. These are what collapse into one row when several sit together."""
        return self.marker == MARKER_SYSTEM

    @property
    def kind_label(self) -> str:
        """The badge beside the author. Empty where the sentence says it."""
        if self.entry is not None:
            return str(self.entry.get_kind_display())
        if self.submission is not None:
            return "Väljasaadetud · arvamus"
        return ""

    @property
    def actor(self) -> Any:
        """Whoever the line belongs to, from whichever record carries them."""
        if self.mixed_actors:
            return None
        if self.entry is not None and self.entry.author is not None:
            return self.entry.author
        if self.event is None and self.files_day is not None and self.events:
            # A day's merged file row: one person filed them all.
            return self.events[0].actor
        return self.event.actor if self.event is not None else None

    @property
    def actor_qualifier(self) -> str:
        """«valitud ühisparooliga» when this act was saved behind the shared gate.

        Read off the act's own audit rows — the one the line stands for, and
        every other its save wrote — because that is where the method is
        recorded. A line with no rows, or whose rows were written before the
        method was recorded, says nothing extra, exactly as before
        (docs/adr/0180 §4).
        """
        for event in (self.event, *self.events):
            if event is not None and event.actor_qualifier:
                return event.actor_qualifier
        return ""

    @property
    def closed_by(self) -> Any:
        """Who pressed `Lõpeta teema` (or chose the stage that closed the file),
        on the «Teema suletud» row — the files under it are theirs too."""
        if self.event is not None and self.event.event_type == ChangeEventType.MATTER_CLOSED:
            return self.event.actor
        return None

    @property
    def is_grouped(self) -> bool:
        """Whether this line stands for more than one canonical record."""
        return len(self.events) > 1 or bool(self.entry and self.events)

    @property
    def besides_the_note(self) -> str:
        """What one save did *apart from* writing the note it is showing.

        The line already carries the entry's kind badge and, underneath, the
        note itself — so repeating "lisas märkuse" beside them is the same fact
        three times. Everything else the save did is not visible anywhere else
        on the line and stays: "lisas dokumendi ja lisas kaasamise".

        Empty for a save that only wrote a note, which is the ordinary case
        (Teema redesign §11.1, design handoff 1b).

        **A `Muu` or a `Kohtumine` that brought a file names itself first**:
        «lisas kohtumise ja lisas dokumendi», «lisas materjali ja lisas
        dokumendi». Without it the line read «Sandra KOHTUMINE lisas dokumendi»,
        as if the meeting had added the file (JUX-011). One with no file still
        reads as its badge alone, like a note.
        """
        rest = [verb for verb in self.summary_verbs if verb != "lisas märkuse"]
        own = ENTRY_RECORD_CLAUSES.get(self.entry.kind) if self.entry is not None else None
        if rest and own:
            rest.insert(0, own)
        return _join(rest)

    @property
    def completion_text(self) -> str:
        """What was done, when this row is the note that finished a step.

        A `Mida tegid?` save writes the note and completes the current action in
        one operation, and the note *is* the result. So that row reads as the
        result — «✓ Lugesin VTK läbi …» — rather than as «märkis eelmise sammu
        tehtuks» with the result behind an expand (owner's UX round,
        2026-10-06). Plain text of the note; empty on every other row.
        """
        if self.entry is None or not any(
            event.event_type == ChangeEventType.NEXT_ACTION_COMPLETED for event in self.events
        ):
            return ""
        return entry_plain_text(self.entry)

    @property
    def besides_the_completion(self) -> str:
        """`besides_the_note`, without what the row already shows.

        The completion is the ✓ line, and a step this save set reads as its own
        «Järgmine tegevus – …» line under it.
        """
        shown = {"lisas märkuse", "märkis eelmise sammu tehtuks"}
        if self.next_step is not None:
            shown.add("määras järgmise tegevuse")
        return _join(verb for verb in self.summary_verbs if verb not in shown)

    @property
    def step_only(self) -> bool:
        """A row whose only act was setting a step, read as one line.

        «Järgmine tegevus – Kaasa liikmeid 4.10.2026», or a planned action's own
        words, and not that sentence plus the same words again in a strip under
        it (owner's UX round, 2026-10-06). The strip stays on every row that did
        something else too.

        **Read off the event, not the wording.** A planned action's line has no
        type label since 2026-10-07, so the test is what `_verbs_for` built the
        one verb from: a `NEXT_ACTION_SET` that named its step, rather than the
        bare «määras järgmise tegevuse» it falls back to when there are no words.
        """
        events = self.events or ((self.event,) if self.event is not None else ())
        return (
            self.entry is None
            and self.record is None
            and self.next_step is not None
            and len(self.summary_verbs) == 1
            and self.summary_verbs[0] != STEP_SET_CLAUSE
            and any(event.event_type == ChangeEventType.NEXT_ACTION_SET for event in events)
        )

    @property
    def event_line(self) -> str:
        """A lone event row's words: its type, and for an assignment its new owner.

        QA-03 / F-07: «Marko · Teema määratud» read as «assigned to Marko» — the
        actor — with the new owner only inside the expanded row. The names are
        the event's own, as recorded (`assignment_services.assign_matter`).
        """
        event = self.event
        if event is None:
            return ""
        if event.event_type == ChangeEventType.MATTER_ASSIGNED:
            payload = event.payload or {}
            to_name = str(payload.get("to_name") or event.summary or "").strip()
            if to_name:
                return f"Teema määratud: {to_name}"
            if "to_name" in payload:
                return "Vastutaja eemaldatud"
        return str(event.get_event_type_display())

    @property
    def summary_sentence(self) -> str:
        """ "lisas märkuse ja määras järgmise tegevuse", or an empty string.

        Built from the verbs rather than stored, so a save that wrote three
        records reads as one sentence and a save that wrote one reads as
        nothing at all — the entry card already says what it is.
        """
        return _join(self.summary_verbs)


def entry_plain_text(entry: Any) -> str:
    """An entry's note as one line of plain text, for a completion row's headline."""
    return " ".join(html.unescape(strip_tags(entry.body or "")).split())


#: How much of a `Muu` description its closed line carries.
ENTRY_GIST_LENGTH = 90


def entry_gist(entry: Any) -> str:
    """The first words of a `Muu`'s description, for the row's closed line.

    A closed row is its one line (docs/adr/0074 §14), and an authored note's
    line is its author and day because a note is what an authored row *is*.
    A `Muu` is not a note: «Kaur · MUU · 19.10.2026» said nothing about what was
    added, and the owner did not recognise the row as the entry just saved
    (2026-10-19). Its own words are what tell two of them apart. Plain text,
    autoescaped where it is printed; empty for every other kind.
    """
    if entry is None or entry.kind != EntryKind.OTHER.value:
        return ""
    return entry_opening(entry)


def entry_opening(entry: Any) -> str:
    """The first words of any entry, for its closed line (P7-018, 22.12.2026).

    A note's closed line used to be its author and day alone, so a Teema with
    one note read «Marko · 22.12.2026» and nothing else.
    """
    if entry is None:
        return ""
    text = entry_plain_text(entry)
    if len(text) <= ENTRY_GIST_LENGTH:
        return text
    return text[: ENTRY_GIST_LENGTH - 1].rstrip() + "…"


def entry_completes_a_step(entry: Any) -> bool:
    """Whether the save that wrote `entry` also completed the current action.

    Explicit only: the entry's own `ENTRY_ADDED` row and a `NEXT_ACTION_COMPLETED`
    row of the same operation — the same link the chronology groups by. A
    correction of such a note answers with its headline too, so the line above
    the note never shows the old words (`_entry_row`).
    """
    operations = (
        ChangeEvent.objects.filter(event_type=ChangeEventType.ENTRY_ADDED, object_id=entry.pk)
        .exclude(operation_id=None)
        .values("operation_id")
    )
    return ChangeEvent.objects.filter(
        event_type=ChangeEventType.NEXT_ACTION_COMPLETED, operation_id__in=operations
    ).exists()


def _local_day(value: datetime) -> date:
    """The calendar day a stored moment falls on *for the reader*.

    Timestamps are stored in UTC and this department works in Europe/Tallinn,
    so anything recorded between midnight and three in the morning belongs to
    the day before by the raw value and to the right day by the clock on the
    wall. Both dates the folded summary prints go through here, so the sentence
    and the span beside it can never name two different days for one event.
    """
    return timezone.localtime(value).date()


@dataclass
class _Group:
    """Accumulator for one operation while the page is being assembled."""

    entry: Entry | None = None
    events: list[ChangeEvent] = field(default_factory=list)


def documents_added_clause(count: int) -> str:
    """«lisas dokumendi» for one file, «lisas 7 dokumenti» for seven.

    One upload is one act however many files it carried (docs/adr/0121 §6), so
    the row says how many rather than repeating itself once per file.
    """
    return "lisas dokumendi" if count == 1 else f"lisas {count} dokumenti"


def _documents_added(events: list[ChangeEvent]) -> int:
    """How many documents this operation's visible upload events filed.

    Counted from the events already on the row, which `scope_change_events` has
    narrowed to documents this reader may see and from which a removed
    document's upload has already gone — so a restricted or removed file
    changes neither the rows nor the number (AUTH-003, docs/adr/0120 §5).
    Distinct documents, so a file stored in two versions by one act would count
    once.
    """
    return len(
        {
            str((event.payload or {}).get("document") or event.object_id)
            for event in events
            if event.event_type == ChangeEventType.EVIDENCE_VERSION_ADDED
        }
    )


#: How long a step's own words may run inside a row's sentence before they are
#: cut with «…». The whole sentence is one line on screen; the step's full text
#: is one click away under the row.
STEP_WORDS_IN_SENTENCE = 120


def _step_words(events: list[ChangeEvent], event_type: str) -> str:
    """The step's own words as this event recorded them, or ``""``.

    Read off the event's ``summary`` — written in the same transaction as the
    step, so it is what the step said **then**, not what a later `Muuda` made of
    it. An event recorded without one says nothing here, and nothing is
    reconstructed for it (historical regression, UX-011).
    """
    text = next(
        (
            (event.summary or "").strip()
            for event in reversed(events)
            if event.event_type == event_type and (event.summary or "").strip()
        ),
        "",
    )
    if len(text) > STEP_WORDS_IN_SENTENCE:
        text = text[: STEP_WORDS_IN_SENTENCE - 1].rstrip() + "…"
    return text


def _verbs_for(entry: Entry | None, events: list[ChangeEvent]) -> tuple[str, ...]:
    seen = {event.event_type for event in events}
    verbs: list[str] = []
    if entry is not None:
        verbs.append("lisas märkuse")
    for event_type, phrase in _CLAUSES:
        if event_type not in seen:
            continue
        if event_type == ChangeEventType.EVIDENCE_VERSION_ADDED:
            phrase = documents_added_clause(_documents_added(events))
        elif entry is None and event_type in (
            ChangeEventType.NEXT_ACTION_SET,
            ChangeEventType.NEXT_ACTION_COMPLETED,
        ):
            # **A row with no note of its own says which step** (UX-011).
            # «määras järgmise tegevuse» alone named nothing, and the step's
            # words were one expand or one `Kõik muudatused` away. A note's
            # row keeps the bare clause: its `→` strip already names the step.
            words = _step_words(events, event_type)
            if words and event_type == ChangeEventType.NEXT_ACTION_SET:
                # One readable line, not a sentence and a card (owner's UX
                # round, 2026-10-06): «Järgmine tegevus – …», or — for a dated
                # future one — the planned action's own words and nothing in
                # front of them: «Planeeritud tegevus –» said what the words
                # already say (owner's round, 2026-10-07; docs/adr/0143).
                planned = any(
                    event.event_type == event_type and (event.payload or {}).get("planned")
                    for event in events
                )
                phrase = words if planned else f"Järgmine tegevus – {words}"
            elif words:
                phrase = f"{phrase} «{words}»"
        verbs.append(phrase)
    return tuple(verbs)


#: What the chronology's `Kõik ▾` control offers.
#:
#: Two axes and nothing finer. "What did people write" and "what happened to the
#: file" are the two questions somebody scrolling six months of work actually
#: has; a filter per event type would be a filter nobody reads
#: (Teema redesign §21).
TIMELINE_FILTER_ALL = "koik"
TIMELINE_FILTER_ENTRIES = "sissekanded"
TIMELINE_FILTER_EVENTS = "sundmused"

TIMELINE_FILTERS: tuple[tuple[str, str], ...] = (
    (TIMELINE_FILTER_ALL, "Kõik"),
    (TIMELINE_FILTER_ENTRIES, "Sissekanded"),
    (TIMELINE_FILTER_EVENTS, "Sündmused"),
)


def _milestone_for_event(event: ChangeEvent) -> ChronologyMilestone:
    """What an event-derived milestone row says.

    `Hetkeseis: Valitsuses` is composed from the event's own summary, which
    `change_stage` records as the stage label. Everything else is named by the
    target where it has a name and by the audit vocabulary where it does not —
    a second, prettier name for an event type is how two surfaces start
    describing one act differently (TEEMA_TARGET_SPEC §E).
    """
    if event.event_type == ChangeEventType.MATTER_STAGE_CHANGED:
        what = f"Hetkeseis: {event.summary}" if event.summary else "Hetkeseis muudetud"
        sub = ""
    else:
        what = _MILESTONE_LABELS.get(event.event_type, str(event.get_event_type_display()))
        if event.event_type == ChangeEventType.MATTER_CREATED:
            origin = str((event.payload or {}).get("origin") or "")
            what = _IMPORTED_ORIGIN_LABELS.get(origin, what)
        # The summary of a created Matter is its own title, which is the <h1>
        # forty pixels up the page. Every other milestone's summary says
        # something the headline does not.
        sub = "" if event.event_type == ChangeEventType.MATTER_CREATED else (event.summary or "")
    # A withdrawal says why, in the withdrawer's own words, under its own label
    # (owner decision D7, 2026-10-14: the reason is required). Older withdrawals
    # recorded none and draw no line.
    reason = ""
    note_label = WITHDRAWAL_REASON_LABEL
    if event.event_type == ChangeEventType.SUBMISSION_WITHDRAWN:
        reason = str((event.payload or {}).get("reason") or "").strip()
    elif event.event_type == ChangeEventType.MATTER_CLOSED:
        # **Why Koda finished, and what the person said happened**
        # (docs/adr/0131, amendment of 2026-10-25): the reason in the words
        # `Lõpeta teema` offered, and the whole `Selgitus` under its own label.
        # The payload keeps the whole of it since that amendment; an older
        # closure's 200-character summary is all there is.
        payload = event.payload or {}
        sub = closure_reason_label(str(payload.get("disposition") or ""))
        reason = str(payload.get("reason") or event.summary or "").strip()
        note_label = CLOSURE_EXPLANATION_LABEL
    return ChronologyMilestone(
        what=what,
        display_date=format_estonian_date(_local_day(event.occurred_at)),
        sub=sub,
        own_note=reason,
        own_note_label=note_label if reason else "",
    )


#: The label of a withdrawal's reason on its `Teema käik` row.
WITHDRAWAL_REASON_LABEL = "Põhjus"

#: The label of a closure's `Selgitus` on its `Teema käik` row.
CLOSURE_EXPLANATION_LABEL = "Selgitus"

#: **The files a `Lõpeta teema` brought read on its «Teema suletud» row**
#: (docs/adr/0131, closure files amendment).
#:
#: A closure is not a record a `DocumentLink` can name — it is a state of the
#: Matter and the `MATTER_CLOSED` event that recorded it — so its evidence is
#: tied to it the way every act on this page is tied together: the
#: `operation_id` that `close_matter_from_workspace` stamped on the closing and
#: on each file's `EVIDENCE_VERSION_ADDED`, in one transaction. Never a time, a
#: filename, the Matter's current state or an order (docs/adr/0092 §6).
#:
#: A Matter closed, reopened and closed again has two closings and two
#: operations, so each row keeps exactly the files of its own closing. The
#: files are ordinary `Document`s: listed on `Dokumendid`, searchable, opened
#: through the usual authorized routes, and attached here through the same
#: `Document.visible_to` filter as every other file on this page (`_with_files`).
CLOSURE_FILES = "closure_evidence"


@dataclass(frozen=True)
class ImportedVersion:
    """One imported file version: when its source says it was added, and where from."""

    #: Its chronology group: `day:<Tallinn date of addition>`, or `undated`.
    group: str
    #: `Sektsioon → lehe pealkiri`, as the source called them.
    source: str
    #: When the file was added to OneNote (`LegacySourceResource.source_added_at`),
    #: or ``None`` when the source carries no time.
    added_at: datetime | None
    #: Where its row sorts: `added_at`, or — undated — when the import stored it.
    anchor: datetime
    #: Whether `added_at` is earlier than the creation of the page the file is
    #: on now (`LegacySourcePage.source_created_at`): content moved or copied in
    #: from an older page. ``False`` when either time is unknown — it claims
    #: nothing it cannot see.
    predates_page: bool = False
    #: The `MatterSourcePage` it was imported through, and its block on that page
    #: (`LegacySourceResource.resource_key`): what ties it to a historical note
    #: (app/legacy_import/historical_notes.py).
    link_id: Any = None
    resource_key: str = ""
    #: Where it reads in a document row's list and headline: page, then block.
    order: tuple[Any, ...] = ()
    #: The file as an expanded row prints it (`HistoricalFile`).
    file: Any = None
    #: A later capture's version of a file an earlier capture imported
    #: (`_onenote_later_versions`). It reads on its own OneNote modification day
    #: and never under a dated note: the note's day is the first version's.
    later: bool = False


def imported_document_versions(matter: Matter, user: Any = None) -> dict[Any, ImportedVersion]:
    """The file versions on this Matter that an import brought, by version.

    Read off `LegacySourceResourceImport` — the row an importer writes for
    every source file it stored, and nothing else writes — so a version is
    «imported» because the import said so, not because it has no author. One
    query for the Matter, like `_versions_shown_on_their_record`. With a
    ``user``, only files that reader may see: a restricted file neither dates
    nor counts a row they read.
    """
    from app.documents.models import Document
    from app.legacy_import.source_pages import LegacySourceResourceImport, ResourceImportState

    rows = LegacySourceResourceImport.objects.filter(
        matter_source_page__matter=matter,
        state=ResourceImportState.IMPORTED,
        document_version__isnull=False,
    )
    if user is not None:
        rows = rows.filter(document__in=Document.objects.visible_to(user))

    from app.documents.inline import file_link_for
    from app.legacy_import.historical_notes import (
        UNDATED_FILE_DISPLAY,
        HistoricalFile,
        day_display,
        structural_comment,
    )

    found: dict[Any, ImportedVersion] = {}
    for (
        version_id,
        added_at,
        stored_at,
        section,
        title,
        page_created,
        link_id,
        resource_key,
        block_ordinal,
        document_id,
        document_title,
        provenance_note,
        filename,
        mime_type,
    ) in rows.values_list(
        "document_version_id",
        "resource__source_added_at",
        "document_version__created_at",
        "matter_source_page__source_page__source_section",
        "matter_source_page__source_page__title",
        "matter_source_page__source_page__source_created_at",
        "matter_source_page_id",
        "resource__resource_key",
        "resource__source_block_ordinal",
        "document_id",
        "document__title",
        "document__provenance_note",
        "document_version__original_filename",
        "document_version__mime_type",
    ):
        source = " → ".join(
            part for part in ((section or "").strip(), (title or "").strip()) if part
        )
        group = f"day:{_local_day(added_at).isoformat()}" if added_at else "undated"
        predates = bool(added_at and page_created and added_at < page_created)
        added_display = day_display(_local_day(added_at)) if added_at else UNDATED_FILE_DISPLAY
        found[version_id] = ImportedVersion(
            group=group,
            source=source,
            added_at=added_at,
            anchor=added_at or stored_at,
            predates_page=predates,
            link_id=link_id,
            resource_key=resource_key or "",
            order=(source, str(link_id), block_ordinal or 0, filename or "", str(version_id)),
            file=HistoricalFile(
                title=document_title or "",
                original_filename=filename or "",
                document_url=document_info(document_id)["info_url"],
                panel_url=document_info(document_id)["panel_url"],
                open_url=file_link_for(
                    version_id=version_id, filename=filename or "", mime_type=mime_type or ""
                ).href,
                added_display=added_display,
                comment=structural_comment(provenance_note or ""),
                predates_page=predates,
                version_id=version_id,
            ),
        )
    if found:
        # A later version exists only beside a first capture's imported file
        # (a VERSIONED revision continues an imported Document), so a Teema with
        # no imported OneNote file costs no extra query (docs/adr/0092 §10).
        found.update(_onenote_later_versions(matter, user, found))
    return found


def _onenote_later_versions(
    matter: Matter, user: Any, earlier: dict[Any, ImportedVersion]
) -> dict[Any, ImportedVersion]:
    """File versions a later OneNote capture brought (docs/adr/0205, 2026-11-09
    amendment): the next `DocumentVersion` of a Document an earlier capture
    imported, recorded as a `VERSIONED` `OneNoteResourceRevision`.

    Dated by the block's modification time in OneNote — when the file's content
    was changed there — and said so («OneNote'is muudetud»), never as the day
    the file was added; without that time it is undated. Never the import day,
    so a new version never reads as an actorless «lisas dokumendi».

    **Only a plausible time dates it** (live-sync round 2): one earlier than the
    block's creation in the same capture, or later than the import that stored
    the version, is a clock the chronology does not repeat, and the version is
    undated (`source_page_versions.plausible_modification`, the source page's
    rule). A later version never reads under a dated note (`later`).
    """
    from django.db.models import FilteredRelation, Q
    from django.db.models.functions import Coalesce

    from app.documents.inline import file_link_for
    from app.documents.models import Document
    from app.legacy_import.historical_notes import UNDATED_FILE_DISPLAY, HistoricalFile, day_display
    from app.legacy_import.onenote_coverage_models import (
        HoldDecisionKind,
        OneNoteResourceRevision,
        RevisionState,
    )

    # A held reading an administrator accepted (`OneNoteHoldDecision`,
    # `ACCEPT_REVISION`) made the version the decision names: the same kind of
    # later version, read off the same row in the same query (one LEFT JOIN; an
    # item has at most one settling decision). Its day is the reading's, never
    # the decision's.
    rows = (
        OneNoteResourceRevision.objects.filter(matter_source_page__matter=matter)
        .annotate(
            accepted=FilteredRelation(
                "hold_decisions",
                # An accepted decision always names its version (a database
                # constraint), so the decision kind alone selects it.
                condition=Q(hold_decisions__decision=HoldDecisionKind.ACCEPT_REVISION),
            )
        )
        .annotate(
            later_version=Coalesce("document_version", "accepted__document_version"),
            later_document=Coalesce("document", "accepted__document"),
        )
        .filter(
            Q(state=RevisionState.VERSIONED, document_version__isnull=False)
            | Q(state=RevisionState.HELD, accepted__document_version__isnull=False)
        )
    )
    if user is not None:
        rows = rows.filter(later_document__in=Document.objects.visible_to(user).values("pk"))
    found: dict[Any, ImportedVersion] = {}
    for (
        version_id,
        modified_at,
        stored_at,
        block_created,
        imported_at,
        section,
        title,
        link_id,
        resource_key,
        block_ordinal,
        document_id,
        document_title,
        filename,
        mime_type,
    ) in rows.values_list(
        "later_version",
        "block_modified_at",
        # Where an undated version sorts: when its reading was imported — for an
        # accepted reading too, never the decision's time.
        "created_at",
        "source_added_at",
        "created_at",
        "matter_source_page__source_page__source_section",
        "matter_source_page__source_page__title",
        "matter_source_page_id",
        "resource__resource_key",
        "resource__source_block_ordinal",
        "later_document",
        Coalesce("document__title", "accepted__document__title"),
        Coalesce(
            "document_version__original_filename",
            "accepted__document_version__original_filename",
        ),
        Coalesce("document_version__mime_type", "accepted__document_version__mime_type"),
    ):
        if version_id in earlier or version_id in found:
            continue
        if modified_at is not None and (
            (block_created is not None and modified_at < block_created)
            or (imported_at is not None and modified_at > imported_at)
        ):
            modified_at = None
        source = " → ".join(
            part for part in ((section or "").strip(), (title or "").strip()) if part
        )
        group = f"day:{_local_day(modified_at).isoformat()}" if modified_at else "undated"
        shown = (
            f"OneNote'is muudetud {day_display(_local_day(modified_at))}"
            if modified_at
            else UNDATED_FILE_DISPLAY
        )
        found[version_id] = ImportedVersion(
            group=group,
            source=source,
            added_at=modified_at,
            anchor=modified_at or stored_at,
            predates_page=False,
            link_id=link_id,
            resource_key=resource_key or "",
            order=(source, str(link_id), block_ordinal or 0, filename or "", str(version_id)),
            file=HistoricalFile(
                title=document_title or "",
                original_filename=filename or "",
                document_url=document_info(document_id)["info_url"],
                panel_url=document_info(document_id)["panel_url"],
                open_url=file_link_for(
                    version_id=version_id, filename=filename or "", mime_type=mime_type or ""
                ).href,
                added_display=shown,
                comment="",
                predates_page=False,
                version_id=version_id,
            ),
            later=True,
        )
    return found


def imported_row_anchors(imported: dict[Any, ImportedVersion]) -> tuple[datetime, ...]:
    """Each OneNote row's sort key: the earliest member of its group.

    Exactly the keys `_historical_import_row` gives its rows, so the paging
    bound counts one anchor per row these files will draw.
    """
    anchors: dict[str, datetime] = {}
    for version in imported.values():
        held = anchors.get(version.group)
        anchors[version.group] = version.anchor if held is None else min(held, version.anchor)
    return tuple(anchors.values())


def _historical_import_row(
    events: list[ChangeEvent], versions: list[ImportedVersion]
) -> TimelineItem:
    """One day's OneNote additions — or the undated ones — as one row.

    Keyed on the earliest addition, so the row stands where the work happened;
    the undated row is keyed where the import stored the files and prints no
    date. The import's own events ride along unchanged as the row's files.

    The headline names the files — «EELNÕU.pdf ja 3 muud faili» — in page
    order (`ImportedVersion.order`), and every file is listed, with its OneNote
    day and its structural comment, on ``historical_files``.
    """
    from app.legacy_import.historical_notes import day_display, files_headline

    ordered = sorted(events, key=lambda event: (event.occurred_at, event.created_at, str(event.id)))
    count = len(ordered)
    anchor = min(version.anchor for version in versions)
    dated = versions[0].added_at is not None
    in_order = sorted(versions, key=lambda version: version.order)
    files = tuple(version.file for version in in_order if version.file is not None)
    where = sorted({version.source for version in versions if version.source})
    if len(where) == 1:
        origin = f"OneNote: {where[0]}"
    elif where:
        origin = f"{len(where)} OneNote'i lehelt"
    else:
        origin = "ajaloolisest materjalist"
    what = files_headline(files) or f"{count} {'fail' if count == 1 else 'faili'}"
    if dated:
        # Zero-padded like the note rows and the file days beside it (lead,
        # 2026-11-05), where every other chronology row prints «29.7.2026».
        display = day_display(_local_day(anchor))
        earlier = sum(1 for version in versions if version.predates_page)
        if earlier == len(versions):
            origin = f"{origin} · {ONENOTE_PREDATES_PAGE}"
        elif earlier:
            origin = f"{origin} · {ONENOTE_PREDATES_PAGE_SOME.format(count=earlier)}"
    else:
        display = ONENOTE_UNDATED_DISPLAY
        origin = f"{origin} · {ONENOTE_UNDATED_SUB}"
    return TimelineItem(
        occurred_at=anchor,
        created_at=anchor,
        sort_key=f"onenote:{versions[0].group}",
        item_type=HISTORICAL_IMPORT_ITEM,
        event=ordered[0],
        events=tuple(ordered),
        milestone=ChronologyMilestone(
            what=what,
            display_date=display,
            sub=f"{count} {'fail' if count == 1 else 'faili'} · {origin}",
        ),
        imported_documents=count,
        historical_files=files,
        source_dated=dated,
    )


def historical_note_rows(
    matter: Matter,
    user: Any,
    imported: dict[Any, ImportedVersion],
    *,
    withheld: frozenset[Any] = frozenset(),
    today: date | None = None,
) -> tuple[list[TimelineItem], frozenset[Any]]:
    """The dated notes of this Matter's OneNote pages, as rows, and the files under them.

    Read through the page view's own door (`historical_notes.matter_notes`), from
    the imported files this reader may see (``imported``, read once for the
    whole chronology). Returns the rows and the versions they carry, which draw
    no document row of their own: one file, one place.

    **Only a dated note is a row.** An undated block claims no day, and the
    chronology has no honest place for it among dated rows; it stays on its
    page, which every note row and every document row of that page links to,
    and which «Ajalooline OneNote» lists on the Teema page.

    **Placement.** A DAY note sorts as a dated milestone does, at the end of its
    day (`_end_of_day`), above the work written that day. A MONTH or YEAR note
    sorts on its period's first day, the anchor every approximate date in the
    chronology uses (docs/adr/0092 §4), and prints the period. Never the block's
    creation time, the capture or the import.
    """
    from app.legacy_import.historical_notes import PageFile, matter_notes

    by_link: dict[Any, list[PageFile]] = {}
    for version_id, version in imported.items():
        if version.file is None or not version.resource_key or version.later:
            continue
        by_link.setdefault(version.link_id, []).append(
            PageFile(
                resource_key=version.resource_key,
                file=version.file,
                version_id=version_id,
                filename=version.file.original_filename,
                added_at=version.added_at,
            )
        )
    for files in by_link.values():
        files.sort(key=lambda item: imported[item.version_id].order)
    notes = matter_notes(matter=matter, user=user, files=by_link, withheld=withheld)
    day = today or timezone.localdate()
    rows: list[TimelineItem] = []
    carried: set[Any] = set()
    for note in notes:
        if note.date is None:
            continue
        moment = _end_of_day(note.date.day)
        row = note.row
        rows.append(
            TimelineItem(
                occurred_at=moment,
                created_at=moment,
                sort_key=f"onenote-note:{note.link_id}:{note.start:06d}",
                item_type=HISTORICAL_NOTE_ITEM,
                milestone=ChronologyMilestone(
                    what=row.headline,
                    display_date=row.date_display,
                    sub=" → ".join(part for part in (row.section, row.page_title) if part),
                    ahead=note.date.day > day,
                ),
                historical_note=row,
            )
        )
        carried.update(note.direct_versions)
    return rows, frozenset(carried)


def _end_of_day(day: date) -> datetime:
    """Where a dated fact sorts among the timestamped ones.

    A milestone knows its day and not its hour, so it takes the last moment of
    that day and sits **above** the work entries written on it. That is the
    reading order the target shows: the day's headline first, then what was done
    around it (TEEMA_TARGET_SPEC §E).
    """
    return timezone.make_aware(datetime.combine(day, datetime.max.time()))


#: The entries whose `occurred_at` is a *day*: `+ Lisa · Muu` and `Kohtumine /
#: arutelu` store the start of the Tallinn day the person named
#: (`workspace._add_dated_entry_with_files`), because the form asks for a day
#: and no hour.
DAY_DATED_ENTRY_KINDS = frozenset({EntryKind.OTHER.value, EntryKind.MEETING.value})


def entry_chronology_moment(entry: Any) -> datetime:
    """Where an entry sorts in `Tegevused`.

    A day-dated entry — one of ``DAY_DATED_ENTRY_KINDS`` stored at local
    midnight — knows its day and not its hour, so it sorts where every other
    row dated by day does: at the end of that day (`_end_of_day`), with the
    moment it was saved breaking the tie. Keyed on its midnight it read below
    everything else done that day, even below «Teema loodud» on the Teema it was
    added to a minute later, and on its one closed line the owner did not find
    it (owner's acceptance walk, 2026-10-19). Nothing stored changes: the day it
    shows is the same day, and an entry with a real time keeps it.
    """
    if entry.kind in DAY_DATED_ENTRY_KINDS:
        local = timezone.localtime(entry.occurred_at)
        if local.time() == time.min:
            return _end_of_day(local.date())
    return entry.occurred_at


#: What the chronology prints where a `Kaasamine` has no date of its own.
#:
#: Named here because the row and its correction form are rendered from two
#: different places and a sentence spelled twice is a sentence that drifts.
ENGAGEMENT_DATE_UNKNOWN = "Kuupäev teadmata"


#: What an `ahead` row says beside its date.
AHEAD_LABEL = "Eesolev"


def dated_ahead(value: date | None, precision: str | None, today: date | None = None) -> bool:
    """Whether a record's whole period begins after today (docs/adr/0121 §3)."""
    return period_starts_after(
        value, precision or "EXACT", day=today if today is not None else timezone.localdate()
    )


def engagement_chronology_day(engagement: MatterEngagement) -> date:
    """Where an engagement's row sits in the chronology.

    Its own date when it has one; the day it was written down when it has not.

    **The fallback places the row and never describes it.** A `Kaasamine` with
    no `occurred_on` is «kuupäev teadmata» (docs/adr/0078 §2), and a row that
    cannot be placed cannot be read — so it goes where it was recorded, which
    is the only day this system knows anything about. What must not happen is
    the two answers being confused: :func:`engagement_milestone` prints
    :data:`ENGAGEMENT_DATE_UNKNOWN` for exactly these rows, because printing
    `created_at` beside «Kaasamine: liikmed» states that the consultation
    happened on the day somebody typed it in, which is the invention this
    release exists to remove.

    **An approximate date places the row on its anchor**, which is the first
    day of the period and is exactly what an anchor is for: a month has to sit
    somewhere in a chronology, and its own first day is the only honest choice
    that keeps *september* before *oktoober*. Here too the placement is not the
    description — :func:`engagement_milestone` prints *oktoober 2026*
    (docs/adr/0079 §2, docs/adr/0082 §4).
    """
    return engagement.occurred_on or _local_day(engagement.created_at)


def _survey_line(engagement: MatterEngagement) -> str:
    """«Küsimustikus 14 vastust, seisuga 07.12.2026 02:10», or nothing.

    Looked up only for a round that has a questionnaire address, so a round with
    none costs no query. A failed last read still shows the last good count.
    """
    if not engagement.alchemer_url:
        return ""
    from app.matters.limesurvey import survey_ref
    from app.matters.models import EngagementSurveyStat

    stat = EngagementSurveyStat.objects.filter(engagement=engagement).first()
    if stat is None or stat.completed is None or stat.read_at is None:
        return ""
    # A count belongs to the questionnaire it was read from: after the address is
    # changed there is none until the new one has been read.
    ref = survey_ref(engagement.alchemer_url)
    if ref is None or ref[1] != stat.survey_id:
        return ""
    moment = timezone.localtime(stat.read_at)
    read = f"{format_estonian_date(moment.date())} {moment:%H:%M}"
    return f"Küsimustikus {counted(stat.completed, 'vastus,vastust')}, seisuga {read}"


def engagement_milestone(engagement: MatterEngagement) -> ChronologyMilestone:
    """One `Kaasamine` as the chronology row a reader sees.

    Built here rather than inline in :func:`projected_milestones`, because the
    correction form swaps this one row back in place after a save and the two
    renderings have to be the same rendering — a second copy of the `sub`
    composition is a second place for `Vastuseid` to gain a separator or for
    the deadline to lose its label (`app/matters/engagement_views.py`, `_engagement_row`).
    """
    # The channel, **for the rows that were asked for one**.
    #
    # `+ Kaasamine` stopped asking which channel a round used, and every row it
    # writes now carries `OTHER` — the column's own default. Printing «Muu»
    # for those would be the chronology stating a classification nobody chose
    # and nothing reads, which is precisely what the panel stopped collecting;
    # printing nothing is the honest rendering of a question that was not put.
    #
    # A historical `Küsitlus`, `Koosolek`, `Kirjade voor` or `Kaasamiskutse
    # veebis` is a real answer somebody gave and still reads exactly as it did.
    # An older row stored as `OTHER` loses a word that carried no information
    # either way (docs/adr/0086 §1).
    parts = []
    if engagement.kind != EngagementKind.OTHER:
        parts.append(str(engagement.get_kind_display()))
    # `Vastuseid 14`, using the panel's own label rather than a sentence
    # composed here. `response_count` is nullable and NULL means «nobody
    # counted», which is not «nobody answered» — so an uncounted engagement
    # says nothing about responses at all (docs/adr/0074 §5).
    if engagement.response_count is not None:
        parts.append(f"Vastuseid {engagement.response_count}")
    # What the questionnaire's own tool reports, kept apart from the figure a
    # person wrote: «N vastust, seisuga …» (docs/adr/0246).
    survey_line = _survey_line(engagement)
    if survey_line:
        parts.append(survey_line)
    # **The reply-by date is deliberately not here.**
    #
    # docs/adr/0078 §3 put it in this string, after the kind and the response
    # count, and that was right while it was one more recorded fact about the
    # round. It is a *state* now — waiting, due, or finished — with three
    # wordings and a colour of its own, so it is rendered as its own line by
    # `matters/partials/engagement_row.html`. Saying it in both places would
    # state one fact twice on one row (docs/adr/0086 §3, §4).
    sub = " · ".join(parts)
    # Read off the row already in hand — no second query, and nothing here
    # for an engagement that carries no address, so a row that has no links
    # renders no empty container for them.
    #
    # **`Veebileht` first**: the round's public page, the one a reader outside
    # the mailing would follow, then the two tools (docs/adr/0127 §2). An
    # imported `Kirjade voor` stored its mailing's preview in the same column
    # (`RegisterEngagementImport`), and that is not a web page about the round,
    # so on that stored channel the link is the generic `Link` docs/adr/0027
    # always called it.
    links = tuple(
        ChronologyLink(label=label, url=url)
        for label, url in (
            (engagement_url_label(engagement), engagement.url),
            ("Smaily", engagement.smaily_url),
            ("Küsimustik", engagement.alchemer_url),
        )
        if url
    )
    return ChronologyMilestone(
        # The kind once: a round titled «Kaasamine: liikmed» reads «Kaasamine:
        # liikmed», not «Kaasamine: Kaasamine: liikmed» (app/matters/headlines.py).
        what=kind_and_title("Kaasamine", engagement.title, separator=": "),
        # The date as it was actually known, or the words «kuupäev teadmata» —
        # never the day the row happens to sit on, and never the anchor of a
        # period. `MatterEngagement.display_date` is `format_at_precision`, so a
        # round recorded as *oktoober 2026* reads that here and not `01.10.2026`
        # (docs/adr/0079 §3, docs/adr/0082 §3). See
        # :func:`engagement_chronology_day` for the other half of the rule.
        display_date=engagement.display_date or ENGAGEMENT_DATE_UNKNOWN,
        sub=sub,
        links=links,
        ahead=dated_ahead(engagement.occurred_on, engagement.occurred_on_precision),
        # `Märkus` — what the person recording the round said about it, on its
        # own labelled line and never folded into `sub` or the headline: the
        # headline is the audience and is what every work list reads
        # (docs/adr/0127 §2, the `own_note` contract above).
        own_note=engagement.note,
        own_note_label=ENGAGEMENT_NOTE_LABEL if engagement.note else "",
    )


#: The label `Märkus` reads under on a `Kaasamine` row (docs/adr/0127 §2).
ENGAGEMENT_NOTE_LABEL = "Märkus"
#: What a `Kaasamine`'s `url` reads as: the round's public page.
ENGAGEMENT_WEBSITE_LABEL = "Veebileht"
#: …except on an imported mailing, whose `url` holds the mailing's own preview.
ENGAGEMENT_MAILING_LINK_LABEL = "Link"


def engagement_url_label(engagement: MatterEngagement) -> str:
    """`Veebileht`, or `Link` on a stored `Kirjade voor` (see `engagement_milestone`)."""
    if engagement.kind == EngagementKind.EMAIL_CAMPAIGN:
        return ENGAGEMENT_MAILING_LINK_LABEL
    return ENGAGEMENT_WEBSITE_LABEL


#: What the chronology prints where a `Väline seisukoht` has no date of its own.
#:
#: Its own constant beside :data:`ENGAGEMENT_DATE_UNKNOWN` rather than a shared
#: one: the two happen to be the same four words and are answers to different
#: questions — «when did Koda ask» and «when did they say it» — so a single
#: name would make one record's wording change the other's the day either of
#: them is reworded.
EXTERNAL_POSITION_DATE_UNKNOWN = "Kuupäev teadmata"

#: What the chronology calls a `MatterProceduralDevelopment` row.
#:
#: Named here because the projection, the correction partial and a test all have
#: to agree about it — and because the headline is the *step*, with the record's
#: own title after the colon, so a reader scanning a proceeding sees what happened
#: rather than a label (docs/adr/0091 §5).
#:
#: It read «Menetluse areng» until docs/adr/0097 §6. The launcher stopped
#: offering that word and a lawyer who files a `Märge` has to get a `Märge` back
#: — a capture concept that is retired on the way in and printed on the way out
#: is the same two vocabularies with the seam moved one screen along. The
#: **record** is untouched: same table, same rows, same events, same historical
#: values, and every stored title reads exactly as it was written.
#:
#: **It is also the whole headline on a record with no title**, which `+ Märge`
#: has been able to write since docs/adr/0105 §4 — a file, a stage change or a
#: next step is a complete record of something and needs no sentence over it. The
#: fallback is here, in the presentation layer, and nothing is stored: a headline
#: derived from the note, the filename or the stage would be the guessing this
#: repository refuses (`MatterProceduralDevelopment.title`).
DEVELOPMENT_HEADLINE = "Märge"


#: What the chronology calls the line holding the lawyer's own comment.
#:
#: Named here because the template, the correction partial and a test all have to
#: agree about it, and because the label is what does the work: a paragraph of
#: this office's reading of a ministry's position, printed with no label under a
#: headline naming that ministry, is the attribution defect with better line
#: spacing (docs/adr/0091 §4).
LAWYER_NOTE_LABEL = "Juristi märkus"


def external_position_chronology_day(position: MatterExternalPosition) -> date:
    """Where an external position's row sits in the chronology.

    Its own date when it has one; the day it was written down when it has not —
    the rule :func:`engagement_chronology_day` states, for the same reason. A
    row that cannot be placed cannot be read, and the day it was recorded is the
    only day this system knows anything about.

    **The fallback places the row and never describes it.**
    :func:`external_position_milestone` prints
    :data:`EXTERNAL_POSITION_DATE_UNKNOWN` for exactly these rows, because
    printing `created_at` beside «Väline seisukoht: Rahandusministeerium» would
    state that the ministry said it on the day somebody typed it in — a fact
    about another organisation, invented by this application.

    An approximate date places the row on its anchor, which is the first day of
    the period and is exactly what an anchor is for (docs/adr/0079 §2).
    """
    return position.stated_on or _local_day(position.created_at)


def external_position_milestone(
    position: MatterExternalPosition, *, engagement: MatterEngagement | None
) -> ChronologyMilestone:
    """One `Väline seisukoht` as the chronology row a reader sees.

    ``engagement`` is the round this position answered **as this reader may see
    it** — resolved by the caller through `MatterEngagement.visible_to`, which
    also leaves out a removed round — or ``None``. It is a required argument
    rather than a read of ``position.engagement``, because that foreign-key hop
    ignores the round's own visibility and removal: a round taken off the file,
    or restricted below the Matter, was still named here by its title (ENG-047,
    docs/adr/0038, docs/adr/0102). The stored relation itself is untouched.

    Built here rather than inline in :func:`projected_milestones` because the
    correction form swaps this one row back in place after a save, and the two
    renderings have to be the same rendering — a second copy of the `sub`
    composition is a second place for the `Seisukoht` to gain a separator or for
    the linked consultation to lose its label (`app/matters/matter_page_support.py`,
    `_external_position_row`).

    **The headline names how this reached the file and whose it is, and nothing
    else.** «Meile saadetud tagasiside: Metallitööstuse Liit», «Teiste arvamus:
    Rahandusministeerium» — which is what a reader scanning six months is looking
    for, and the distinction the first lawyer test asked for by name. A row
    recorded before `provenance` existed keeps the heading it has always had,
    because nothing about it changed (docs/adr/0084 §6, docs/adr/0091 §3).

    Where the author is a `source_label` rather than an organisation — an
    aggregate answer with no single author — the label stands in the author's
    place, because that is exactly what it is for. Where a record somehow has
    neither, the separator goes with it rather than leaving a headline ending in a
    colon.

    **What the source said, and what this office thinks of it, are two lines.**
    `Seisukoht` is the `sub`; `Juristi märkus` is :attr:`own_note` and is
    rendered under its own label. They are never concatenated — a `sub` carrying
    both would state this office's criticism as part of the position it is
    criticising, which is the defect the column was added to fix
    (docs/adr/0091 §4).

    **A row with no link is an ordinary row.** Since docs/adr/0084's 2026-09-16
    amendment the written `Seisukoht` is a source in its own right, so a
    position recorded from an e-mail renders as a headline, a date and the text
    — no empty link control, no «allikas puudub», and nothing claiming the
    record is incomplete, because it is not.

    **The link is labelled by its host, never printed as an address.** A raw URL
    as a row's own text is a line a reader has to parse instead of read, and it
    is the one shape in which a look-alike address would be believed — the rule
    a published `Ülevaade / uudis` already follows. `link_label` falls back to
    `Ava seisukoht` where the address has no host to name, and the template
    gives every one of these `target="_blank"`, `rel="noopener noreferrer"` and
    a visually hidden «avaneb uues aknas» (docs/adr/0081 §4).
    """
    sub = position.summary
    if engagement is not None:
        # The round this answered, where it answered one and this reader may
        # read it. After the explanation rather than before it: what they said
        # is what a reader wants first, and «this came back from our
        # consultation» is the context for it.
        related = f"Vastus kaasamisele: {engagement.title}"
        sub = f"{sub} · {related}" if sub else related
    links = (ChronologyLink(label=position.link_label, url=position.url),) if position.url else ()
    # `Meile saadetud tagasiside: Metallitööstuse Liit`, `Teiste arvamus: MKM`,
    # or the unchanged `Väline seisukoht: …` for a row recorded before the
    # question existed. The author is the organisation, or the `Allikas` naming a
    # collection of answers that has none — and where a record has neither the
    # separator goes with it, so a headline never ends in a colon
    # (docs/adr/0091 §3.3, §3.4).
    author = position.author_label
    headline = f"{position.kind_label}: {author}" if author else position.kind_label
    # **`Liige` is stated, because a fact nobody can see is a fact nobody can
    # check.** The box has always been saved and has never been shown: a lawyer
    # who ticked it had no way to confirm it, and no way to notice one ticked by
    # mistake. Appended rather than given a line — «whose» is one question, and
    # «a member's» is the rest of that answer (QA-014).
    #
    # Stated on an unattributed row too, and especially there: since
    # docs/adr/0101 a received position may name nobody, and on such a row the
    # mark is the *only* thing known about the source. «Meile saadetud
    # tagasiside · Liige» — no empty punctuation where the author would have
    # been, because `headline` above already dropped the separator with it.
    if position.source_is_member:
        headline = f"{headline} · Liige"
    return ChronologyMilestone(
        what=headline,
        # The date as it was actually known, or the words «kuupäev teadmata» —
        # never the day the row happens to sit on, and never the anchor of a
        # period (docs/adr/0079 §3).
        display_date=position.display_date or EXTERNAL_POSITION_DATE_UNKNOWN,
        sub=sub,
        links=links,
        ahead=dated_ahead(position.stated_on, position.stated_on_precision),
        # Its own line under its own label, never a clause in `sub`. The
        # position, what it answered and where to read it are one thing; what
        # this office thinks of it is another, and the row says so
        # (docs/adr/0091 §4).
        own_note=position.lawyer_note,
        own_note_label=LAWYER_NOTE_LABEL,
    )


#: What the chronology prints for a development nobody could date.
#:
#: The same sentence an undated `Väline seisukoht` reads, and deliberately the
#: same one: both are records whose date may honestly be unknown, and two
#: spellings of «we do not know when» would be two things to learn.
DEVELOPMENT_DATE_UNKNOWN = EXTERNAL_POSITION_DATE_UNKNOWN


def development_chronology_day(development: MatterProceduralDevelopment) -> date:
    """Where a `Menetluse areng`'s row sits in the chronology.

    Its own date when it has one; the day it was written down when it has not —
    the rule `external_position_chronology_day` states, for the same reason. A row
    that cannot be placed cannot be read, and the day it was recorded is the only
    day this system knows anything about.

    **The fallback places the row and never describes it.**
    :func:`development_milestone` prints :data:`DEVELOPMENT_DATE_UNKNOWN` for
    exactly these rows, because printing `created_at` beside «Ministeerium saatis
    uue eelnõu versiooni» would state that the ministry did it on the day somebody
    typed it in — a fact about another organisation, invented by this application.

    An approximate date places the row on its anchor, which is the first day of
    the period and is exactly what an anchor is for (docs/adr/0079 §2).
    """
    return development.occurred_on or _local_day(development.created_at)


def development_milestone(development: MatterProceduralDevelopment) -> ChronologyMilestone:
    """One `Menetluse areng` as the chronology row a reader sees.

    Built here rather than inline in :func:`projected_milestones` so that one
    function decides what a development row says — a second copy is a second
    place for the note to gain a separator or lose its label.

    Its second caller is `rail_and_note_views._development_row`, which is what swaps this row
    back in place after a correction — so a corrected development cannot come
    back worded differently from the way it will read on the next page load.

    That function did not exist until QA-06, and this paragraph said so: a
    `Menetluse areng` was the one milestone with no correction route, and the
    chronology rendered it through the generic block. It has one now, spelled the
    way a `Kaasamine`'s and a `Väline seisukoht`'s are.

    **The headline is the step itself**, which is what the record's `title` holds
    and what Package D will project: «Märge: Ministeerium saatis uue
    eelnõu versiooni». A reader scanning a year of a proceeding is looking for the
    steps, and folding the lawyer's assessment into that line would make one line
    say two things with two authors.

    **A record with no title reads `Märge`, and nothing is invented to fill the
    line.** `+ Märge` may be a file, a stage change or a next step with no
    sentence over it (docs/adr/0105 §4), and the row is then the word, the day and
    whatever is under it. A headline derived from the note's first sentence or
    from a filename would be the prose-matching this repository refuses.

    **What happened and what this office makes of it are two lines.** The `note`
    is :attr:`own_note` and renders under its own label, exactly as a
    `Väline seisukoht`'s does — the same separation, for the same reason
    (docs/adr/0091 §4, §5).
    """
    return ChronologyMilestone(
        # The kind once, as every other kind (app/matters/headlines.py): a
        # title written «Märge: …» does not read «Märge: Märge: …».
        what=kind_and_title(DEVELOPMENT_HEADLINE, development.title or "", separator=": "),
        # The date as it was actually known, or the words «kuupäev teadmata» —
        # never the day the row happens to sit on, and never the anchor of a
        # period (docs/adr/0079 §3).
        display_date=development.display_date or DEVELOPMENT_DATE_UNKNOWN,
        own_note=development.note,
        own_note_label=LAWYER_NOTE_LABEL,
        ahead=dated_ahead(development.occurred_on, development.occurred_on_precision),
    )


#: What the chronology prints for a `Töövõit` whose business period nobody
#: recorded.
#:
#: Its own constant beside the three above, for the reason each of those gives:
#: they happen to be the same four words and they answer different questions —
#: «when did Koda ask», «when did they say it», «when did the procedure move»
#: and «when was this won».
WORK_VICTORY_DATE_UNKNOWN = "Kuupäev teadmata"

#: What a chronology row for a deadline that has not arrived yet says about
#: itself. `Eesolev` is the department page's own word for the same thing, so
#: the two surfaces name it alike rather than inventing a second vocabulary.
UPCOMING_DATE_LABEL = "Eesolev tähtaeg"

#: The same for a recorded commencement ahead (QA-04): `Eesolev`, and never
#: «tähtaeg» — a commencement is nobody's deadline (docs/adr/0158).
UPCOMING_COMMENCEMENT_LABEL = "Eesolev jõustumine"

#: What the chronology calls a confirmed advocacy win.
WORK_VICTORY_MILESTONE = "Töövõit"


def work_victory_chronology_day(victory: Any) -> date:
    """Where a `Töövõit`'s row sits in the chronology.

    Its own business period's anchor when it has one; the day it was written
    down when it has not — the rule `development_chronology_day` states, for the
    same reason.

    **Never `confirmed_at`, which is what this function exists to stop.** Until
    docs/adr/0092 the chronology placed *and described* a work victory by the
    moment somebody pressed `Kinnita`: a 2019 win reviewed in 2026 sat at the top
    of the file under `12.03.2026`, above the proceeding it belongs to and dated
    to a day on which nothing happened. `confirmed_at` is evidence that the
    record was confirmed; `period_date` + `date_precision` is when the victory
    belongs in the business history, and the model says so in as many words —
    «never `created_at`, never the Matter's reporting year and never a
    commencement date» (`MatterWorkVictory.period_date`, Stage-2G brief 22).

    An approximate period places the row on its **anchor**, which is the first
    day of the period and is exactly what an anchor is for. Here too the
    placement is not the description: :func:`work_victory_milestone` prints
    *2019* or *II kvartal 2026* through `display_period`, never the anchor
    (docs/adr/0079 §2, §3).
    """
    return victory.period_date or _local_day(victory.created_at)


def work_victory_milestone(victory: Any) -> ChronologyMilestone:
    """One confirmed `Töövõit` as the chronology row a reader sees.

    **The date is the business period, at the precision it was recorded to**, or
    the words «kuupäev teadmata» — and never the confirmation timestamp, which
    is a fact about this office's review rather than about the win
    (docs/adr/0092 §4).
    """
    return ChronologyMilestone(
        what=WORK_VICTORY_MILESTONE,
        display_date=victory.display_period or WORK_VICTORY_DATE_UNKNOWN,
        sub=victory.title,
    )


def submission_chronology_day(submission: Any) -> date:
    """Where a sent `Koja arvamus` sits in the chronology.

    `sent_at` is `NOT NULL` on a SENT `Submission` — the database refuses one
    without it, because a send with no date is an unverifiable claim about when
    Koda argued something (`submissions_sent_requires_timestamp_and_evidence`).
    So there is no fallback here and no «kuupäev teadmata» constant beside this
    function: the one record on this page whose business date cannot be missing
    is this one.

    A withdrawn or superseded opinion keeps that timestamp — nothing clears it,
    and the population `projected_milestones` reads is `historically_sent`,
    which requires it — so the row goes on sitting on the day the letter
    actually went rather than moving when the opinion's status later did.
    """
    return _local_day(submission.sent_at)


def submission_milestone(
    submission: Any, addressees: Sequence[str] = (), *, ai_summary: bool | None = None
) -> ChronologyMilestone:
    """One sent `Koja arvamus` as the chronology row a reader sees.

    **Read off the record, never off the send event.** `SUBMISSION_SENT` said the
    same thing one step further away: its `occurred_at` is the moment somebody
    pressed the button, which for an opinion reconstructed from the historical
    register is a fact about the import, and its addressees were a copy in a
    payload rather than the `SubmissionRecipient` rows that are canonical
    (docs/adr/0092 §3).

    **Several per Matter, each its own row.** A supplementary opinion months
    after the first is a second act, and a file that collapsed them into one
    «final opinion» would lose the act a reader came for. Nothing here elects a
    primary, and each row keeps its own date, its own recipients and its own
    evidence (docs/adr/0061, master specification 6.4).

    **The title is not the headline.** A `Submission` is titled after its Matter
    or after the file that was sent, so printing it here repeats the `<h1>` a few
    hundred pixels up the page or prints `arvamus_final_v3.docx` into the
    chronology. What tells two opinions on one file apart is the `Kokkuvõte`,
    the `Liik` — `Täiendav arvamus`, `Pöördumine Riigikogule` — and who it went
    to, which is what the sub-line carries. The default `Ametlik arvamus` says
    nothing the row does not, and is left off for the reason
    `engagement_milestone` leaves `Muu` off.

    **`Kokkuvõte` first**, as `external_position_milestone` puts `Seisukoht`
    first and for the same reason: what the letter argued is what a reader came
    for, and who it went to is the context for it. A row recorded before the
    column existed has none, prints exactly what it printed before, and gains
    nothing — no summary is derived from the title, from the file or from
    anywhere else (docs/adr/0095 §2).

    Only `ADDRESSEE` recipients. «Teadmiseks» is a copy, and a row that listed
    both would make «who did Koda actually write to» unanswerable — the
    distinction `RecipientRole` exists for.

    **A Kokkuvõte the AI helper wrote says so** (owner, 16.12.2026, amending
    docs/adr/0095 §2): «Mida koda ütles» fills an empty Kokkuvõte, and while it
    is still the helper's line, unchanged, `koda_said.AI_MARK` follows it.
    ``ai_summary`` is that answer when the caller asked it for many rows at once.
    """
    from app.ai_helpers import koda_said
    from app.submissions.enums import SubmissionKind, SubmissionStatus

    parts: list[str] = []
    # A send stays in the history after a withdrawal (docs/adr/0092 §3), but it
    # says so first, so it is not read as standing (live user test L-257).
    if submission.status == SubmissionStatus.WITHDRAWN:
        parts.append("hiljem tagasi võetud")
    if submission.summary:
        if ai_summary is None:
            ai_summary = submission.pk in koda_said.ai_written([submission])
        parts.append(
            f"{submission.summary} {koda_said.AI_MARK}" if ai_summary else submission.summary
        )
    if submission.kind != SubmissionKind.FORMAL_OPINION:
        parts.append(str(submission.get_kind_display()))
    if addressees:
        parts.append(", ".join(addressees))
    # Who registered it (live user test L-145, R22-01).
    registrar = getattr(submission, "sent_by", None)
    if registrar is not None:
        parts.append(f"registreeris {registrar.display_name}")
    from app.submissions.enums import NOT_AN_OPINION_KINDS

    return ChronologyMilestone(
        what=NO_OBJECTION_MILESTONE
        if submission.kind in NOT_AN_OPINION_KINDS
        else SUBMISSION_MILESTONE,
        display_date=format_estonian_date(submission_chronology_day(submission)),
        sub=" · ".join(parts),
    )


#: What `projected_milestones` reads instead of the intelligence facts when the
#: caller has already turned them into rows.
_NO_FACTS = type(
    "_NoFacts",
    (),
    {"work_victories": (), "past_dates": (), "upcoming_dates": (), "effective_dates": ()},
)()


def projected_milestones(
    *,
    matter: Matter,
    user: Any,
    intelligence: Any = None,
    today: date | None = None,
    since: date | None = None,
    include_facts: bool = True,
    include_records: bool = True,
) -> list[TimelineItem]:
    """The structured facts, as chronology rows, read from their own records.

    Older ADRs kept `Töövõit`, `Jõustumine`, `Oluline tähtaeg` and `Kaasamine`
    out of the professional timeline because each had a standing section on the
    Matter page showing it. Those sections are gone, so the reasoning is gone
    with them: a fact nobody can see anywhere is not a quieter chronology, it is
    a lost record (docs/adr/0065, superseded by docs/adr/0074 §15).

    **Projected, never duplicated.** Nothing here writes a `ChangeEvent` and
    nothing here reads one. The canonical record already exists and already
    carries the date, the wording and the visibility; this turns it into a row.
    That is also why the corresponding audit clauses left `_CLAUSES` — the
    alternative was rendering one act as a clause and a row (§36 of the brief).

    **Only what has happened.** A deadline in October is where the file is going,
    which is the `.tl-strip`'s question; the chronology answers what has already
    occurred. Projecting a future date here would put tomorrow above yesterday in
    a list that reads newest-first and means *past*.

    Scoped through `matter_intelligence` and `visible_to`, so a restricted child
    changes no row, no count and no ordering (AUTH-003).

    **Read from a day on, when a page only needs that much (ENG-125).** With
    ``since``, each record family — engagements, external positions, procedural
    developments, sent opinions, overviews — is read only where its chronology
    day is on or after ``since``, in SQL, by the same day rule the row is placed
    by (`_record_family_days`). A row's key is the end of its day, so every row
    keyed at or after the start of ``since`` is here, exactly; a few earlier ones
    may be too, and the caller does not trust those. ``include_facts`` and
    ``include_records`` let `matter_timeline` read the intelligence facts once
    and the record families once per bound.
    """
    from app.intelligence.selectors import matter_intelligence

    day = today or timezone.localdate()
    if include_facts:
        facts = intelligence if intelligence is not None else matter_intelligence(matter, user, day)
    else:
        facts = _NO_FACTS
    rows: list[TimelineItem] = []
    start = start_of_local_day(since) if since is not None else None

    def dated(queryset: Any, field_name: str) -> Any:
        """Rows whose chronology day — the date, else the recorded day — is ≥ since."""
        if start is None:
            return queryset
        return queryset.filter(
            models.Q(**{f"{field_name}__gte": since})
            | models.Q(**{f"{field_name}__isnull": True, "created_at__gte": start})
        )

    def add(record: Any, when: datetime, milestone: ChronologyMilestone) -> None:
        rows.append(
            TimelineItem(
                occurred_at=when,
                created_at=record.created_at,
                sort_key=str(record.pk),
                item_type=type(record).__name__,
                milestone=milestone,
                record=record,
            )
        )

    for victory in facts.work_victories:
        if victory.confirmed_at is None:
            # A machine's candidate is a proposal, not a professional fact. It
            # reads where candidates are reviewed, and it earns a chronology row
            # once somebody confirms it (Stage-2G).
            #
            # **Whether it is confirmed and when it happened are two questions**,
            # and this reads only the first. `confirmed_at` decides that the row
            # exists; `period_date` decides where it sits and `display_period`
            # what it says, because a 2019 win reviewed in 2026 belongs in 2019
            # (docs/adr/0092 §4, `work_victory_chronology_day`).
            continue
        # **No future filter, unlike every other record below, and that is the
        # rule stated rather than an omission.** `confirmed_at` is the whole
        # existence test: a person has judged this a Chamber win, and the record
        # exists because they did. The period is a *reporting* period — the
        # department records wins by year — so a row labelled 2030 is a label,
        # not a claim that something has not happened yet, and dropping it would
        # take a confirmed judgement off the file altogether. A fact nobody can
        # see anywhere is not a quieter chronology, it is a lost record
        # (docs/adr/0074 §15, docs/adr/0092 §4).
        add(
            victory,
            _end_of_day(work_victory_chronology_day(victory)),
            work_victory_milestone(victory),
        )

    for record in [*facts.past_dates, *facts.upcoming_dates]:
        # **A cancelled expectation is history, and it reads as history.**
        # Nothing is deleted when a plan changes: an expectation somebody called
        # off is part of the file, and quietly dropping it is how a reader
        # concludes nobody ever recorded anything (Stage-2G brief 5, 33). It is
        # marked rather than hidden, and it does not reach the process strip —
        # the strip says where the file is going, and a called-off milestone is
        # not on that path (docs/adr/0074 §12).
        if record.is_cancelled:
            add(
                record,
                _end_of_day(record.period_end),
                ChronologyMilestone(
                    what=record.title,
                    display_date=record.display_date,
                    sub=str(record.get_status_display()),
                ),
            )
            continue
        if not record.has_passed(day):
            # **An expectation still ahead reads here too, and says so.**
            #
            # It used not to. `Teema käik` projects what has happened, the
            # process strip had dropped `MatterImportantDate` altogether, and
            # `Minu asjad` shows a bounded horizon — so a deadline a lawyer
            # recorded through `+ Märge → Oluline tähtaeg` saved with a 200,
            # closed its panel, and then appeared on the Matter nowhere at all.
            # A date beyond the horizon appeared nowhere in the working UI, and
            # the only proof the save had worked was the technical audit log
            # (QA-001).
            #
            # It is marked rather than merged into the record of what happened:
            # `Eesolev tähtaeg` is the department's own word for a deadline
            # ahead, and the row states it so the chronology is not read as
            # claiming this already occurred. Since docs/adr/0121 §3 it also
            # carries `ahead`, so its closed line says `Eesolev` like every
            # other record dated ahead — a deadline is ahead until it is due.
            add(
                record,
                _end_of_day(record.period_end),
                ChronologyMilestone(
                    what=record.title,
                    display_date=record.display_date,
                    sub=UPCOMING_DATE_LABEL,
                    ahead=True,
                ),
            )
            continue
        add(
            record,
            _end_of_day(record.period_end),
            ChronologyMilestone(
                what=record.title,
                display_date=record.display_date,
            ),
        )

    for record in facts.effective_dates:
        if record.date_value is None:
            continue
        if record.is_cancelled:
            add(
                record,
                _end_of_day(record.date_value),
                ChronologyMilestone(
                    what=record.description or "Jõustumine",
                    display_date=format_at_precision(record.date_value, record.date_precision),
                    sub=str(record.get_status_display()),
                ),
            )
            continue
        # **Drawn once its period has begun, «Jõustus» only once it has ended**
        # (docs/adr/0123). «Jõustus» is a claim that the act is in force, and a
        # commencement known only to a month is known to be in force once the
        # month is over — the day `MatterEffectiveDate.has_passed` and
        # Statistika's «jõustunud» figure say so, and the day the strip's column
        # turns reached. Until then, from the period's first day, it reads
        # «Jõustub oktoober 2026»: it takes effect during the period, which is
        # all anybody said. A day is unchanged — «Jõustub» on the day,
        # «Jõustus» from the next. It used to read the anchor, so «oktoober
        # 2026» said «Jõustus» from 2 October.
        #
        # Still placed on its anchor like every other event in this list
        # (`engagement_chronology_day`).
        #
        # **A commencement ahead reads here too, and says so** (QA-04, R4-12,
        # R10-02): it used to be left to the strip, so a `+ Lisa → Jõustumine`
        # saved and then appeared nowhere in `Tegevused` — the gap QA-001 closed
        # for `Oluline tähtaeg`. It is marked `ahead` with the department's
        # `Eesolev`, never merged into what happened and never a deadline:
        # nobody is late for a commencement (docs/adr/0158).
        if period_starts_after(record.date_value, record.date_precision, day=day):
            add(
                record,
                _end_of_day(record.date_value),
                ChronologyMilestone(
                    what="Jõustub",
                    display_date=format_at_precision(record.date_value, record.date_precision),
                    sub=record.description or UPCOMING_COMMENCEMENT_LABEL,
                    ahead=True,
                ),
            )
            continue
        in_force = is_past_period(record.date_value, record.date_precision, day)
        add(
            record,
            _end_of_day(record.date_value),
            ChronologyMilestone(
                what="Jõustus" if in_force else "Jõustub",
                display_date=format_at_precision(record.date_value, record.date_precision),
                sub=record.description,
            ),
        )

    if not include_records:
        return rows

    positions = dated(
        MatterExternalPosition.objects.filter(matter=matter).visible_to(user), "stated_on"
    ).select_related("organisation")

    # Read once and kept: the positions below name the round they answered from
    # this same set rather than through their own foreign key (ENG-047). Read
    # from a day on, the set still holds every round a read position answered,
    # whatever its own day — in the same query, so no row costs one.
    answered: dict[Any, MatterEngagement] = {}
    engagements = MatterEngagement.objects.filter(matter=matter).visible_to(user)
    if start is not None:
        engagements = dated(engagements, "occurred_on") | engagements.filter(
            pk__in=positions.values("engagement_id")
        )
    for engagement in engagements:
        answered[engagement.pk] = engagement
        when = engagement_chronology_day(engagement)
        # A round dated ahead is drawn too, marked `Eesolev` by its milestone
        # (docs/adr/0121 §3) — it used to be skipped until its day.
        if since is not None and when < since:
            continue
        add(engagement, _end_of_day(when), engagement_milestone(engagement))

    # `Väline seisukoht`: what another organisation said about this file.
    #
    # Projected from the canonical record like every other structured fact, so
    # the four audit events this record writes contribute no row of their own
    # and one act takes one line (docs/adr/0074 §14, docs/adr/0084 §6).
    #
    # `select_related` on the organisation, whose name is the headline. The
    # consultation a position answered is *not* followed through its foreign
    # key: it has its own visibility and removal, so it comes from `answered`
    # above — read through its own `visible_to`, no extra query — and a round
    # this reader may not see, or one taken off the file, is simply absent
    # (ENG-047).
    for position in positions:
        # A position dated ahead is drawn too, marked `Eesolev` by its
        # milestone (docs/adr/0121 §3) — it used to be skipped until its day.
        when = external_position_chronology_day(position)
        add(
            position,
            _end_of_day(when),
            external_position_milestone(position, engagement=answered.get(position.engagement_id)),
        )

    # `Menetluse areng`: one step the external procedure took.
    #
    # Projected from the canonical record like every other structured fact, so the
    # three audit events this record writes contribute no row of their own and one
    # act takes one line (docs/adr/0074 §14, docs/adr/0091 §5).
    #
    # No `select_related`: the row renders the record's own two columns and
    # nothing across a foreign key — the stage it may have moved is on the Matter
    # and is deliberately not copied here (`MatterProceduralDevelopment`).
    for development in dated(
        MatterProceduralDevelopment.objects.filter(matter=matter).visible_to(user), "occurred_on"
    ):
        # A `Märge` dated ahead is drawn too, marked `Eesolev` by its milestone
        # (docs/adr/0121 §3). It used to be refused and, for rows filed before
        # the refusal, skipped until its day.
        when = development_chronology_day(development)
        add(development, _end_of_day(when), development_milestone(development))

    # `Koja arvamus`: what this office actually sent, read off the record.
    #
    # Projected like every other structured fact since docs/adr/0092, so the send
    # event contributes no row of its own and one act takes one line. Several per
    # Matter is ordinary and each draws its own row: nothing here elects a final
    # opinion (docs/adr/0061, master specification 6.4).
    #
    # **`historically_sent`, never `sent`.** The population is «was this actually
    # sent», answered by the canonical `sent_at`, and not «is this the opinion
    # that currently stands». Sending was a business act on a day; withdrawing
    # the opinion afterwards adds a second act and takes nothing away from the
    # first, and `SUBMISSION_WITHDRAWN` draws its own `Arvamus tagasi võetud`
    # line from the audit vocabulary directly above this one. Reading
    # `status=SENT` here made a sent opinion disappear from the file's own
    # history the moment it was withdrawn or superseded (docs/adr/0092 §3).
    #
    # `prefetch_related` on the addressee rows, so a Matter carrying four
    # opinions costs two queries to name their recipients rather than eight. The
    # prefetch is filtered to `ADDRESSEE` in SQL rather than in Python, because
    # «teadmiseks» is a copy and not somebody Koda wrote to.
    sent = Submission.objects.filter(matter=matter).visible_to(user).historically_sent()
    if start is not None:
        sent = sent.filter(sent_at__gte=start)
    from app.ai_helpers.koda_said import ai_written

    sent_rows = list(
        sent.select_related("sent_by").prefetch_related(
            models.Prefetch(
                "recipient_rows",
                queryset=SubmissionRecipient.objects.filter(
                    role=RecipientRole.ADDRESSEE
                ).select_related("organisation"),
                to_attr="chronology_addressees",
            )
        )
    )
    by_ai = ai_written(sent_rows)
    for submission in sent_rows:
        if submission.sent_at is None:  # pragma: no cover - refused by a CHECK constraint
            continue
        when = submission_chronology_day(submission)
        if when > day:
            continue
        add(
            submission,
            _end_of_day(when),
            submission_milestone(
                submission,
                [row.organisation.name for row in submission.chronology_addressees],
                ai_summary=submission.pk in by_ai,
            ),
        )

    # `Ülevaade / uudis`, and **only the two states that are milestones**.
    #
    # A published record and a cancelled plan are things that happened to the
    # file: the page went up, or the write-up was called off. A
    # *planned* one has not happened — it is work the file still owes — and it
    # reads in its own strip above, where it can be acted on. Projecting it here
    # would put an intention in a list that means «what has already occurred»
    # (docs/adr/0081 §4).
    # Which `Koja arvamused` each write-up covers, read once for the whole page
    # and scoped on the `Submission` side: a restricted opinion contributes no
    # name and no count to an overview row a reader may see (docs/adr/0093 §4).
    # Attached to the record the row already carries, so the chronology template
    # reads it off `item.website_overview` without a second context key.
    linked_opinions = linked_submissions_by_overview(matter, user=user)
    overviews = MatterWebsiteOverview.objects.filter(matter=matter).visible_to(user)
    if start is not None:
        # Placed on its publication day (else the day it was recorded), or on
        # the day a plan was cancelled: any of the three on or after `since`.
        overviews = dated(overviews, "published_on") | overviews.filter(cancelled_at__gte=start)
    for overview in overviews:
        overview.linked_opinions = linked_opinions.get(overview.pk, [])
        if overview.is_published:
            published_on = overview.published_on
            # A publication dated ahead is drawn too, marked `Eesolev`
            # (docs/adr/0121 §3) — it used to be skipped until its day.
            # **Where the row sits, and what it says, are two different
            # answers.** Since docs/adr/0089 §8 a published overview may have no
            # publication date, and it must still appear — dropping it would
            # hide a page that exists, which is a worse answer than placing it
            # approximately. So the row is placed on the day it was *recorded*,
            # which is the only day this system knows anything about, and it
            # prints «Kuupäev teadmata» rather than that day. The rule
            # `external_position_chronology_day` states, for the same reason:
            # the fallback places the row and never describes it
            # (docs/adr/0089 §10).
            sits_on = published_on if published_on is not None else _local_day(overview.created_at)
            add(
                overview,
                _end_of_day(sits_on),
                ChronologyMilestone(
                    # The kind and, where the record has one, the page's own
                    # name: a closed row shows only this line and its day, so
                    # two write-ups of one file are told apart here or nowhere
                    # (docs/adr/0127 §1).
                    what=overview.headline,
                    display_date=(
                        format_estonian_date(published_on)
                        if published_on is not None
                        else WEBSITE_OVERVIEW_DATE_UNKNOWN
                    ),
                    # **No `sub`, and `Avaldatud` is what it used to hold.** The
                    # chronology means «this has happened», so a published row
                    # saying so is a line restating its own section; the one state
                    # worth a word is the cancelled plan below, which says
                    # `Tühistatud` because nothing else on the row would
                    # (docs/adr/0105 §3).
                    #
                    # **The address, not a label.** The template gives it
                    # `target="_blank"`, `rel="noopener noreferrer"` and a
                    # visually-hidden «avaneb uues aknas»
                    # (`matters/partials/website_overview_link.html`).
                    links=(ChronologyLink(label=overview.link_label, url=overview.url),),
                    ahead=published_on is not None and published_on > day,
                ),
            )
            continue
        if overview.is_cancelled and overview.cancelled_at is not None:
            cancelled_on = _local_day(overview.cancelled_at)
            if cancelled_on > day:
                continue
            # A cancelled plan is marked, never hidden. Nothing is deleted when
            # a plan changes, and quietly dropping the row is how a reader
            # concludes nobody ever recorded anything — the same rule a cancelled
            # `Oluline tähtaeg` follows directly above (Stage-2G brief 5, 33).
            add(
                overview,
                _end_of_day(cancelled_on),
                ChronologyMilestone(
                    what=overview.headline,
                    display_date=format_estonian_date(cancelled_on),
                    sub=str(overview.get_status_display()),
                ),
            )

    return rows


#: Sentinel for "this caller has not answered the question", so that `None` can
#: keep meaning «this Matter has no open step» rather than «nobody said».
_UNREAD = object()


def matter_timeline(
    *,
    matter: Matter,
    user: Any,
    limit: int = 50,
    offset: int = 0,
    only: str = TIMELINE_FILTER_ALL,
    intelligence: Any = None,
    today: date | None = None,
    current_action: Any = _UNREAD,
) -> tuple[list[TimelineItem], bool]:
    """Return one page of the timeline — one list, newest first.

    **One chronological list, and no sections.** `Teema käik` grouped these rows
    into the phases the procedure recorded for one round, which put a heading
    above each run and `Etapiga sidumata` at the foot holding everything nobody
    had placed. Two costs, and the second is the one that decided it: the list
    stopped being chronological, so a reader scrolling for «what happened in
    September» met the newest phase, then an older one, then a group of rows
    filed under no phase at all — and the phases were already drawn, in order and
    with their dates, in `Menetluse kulg` inches above. Where the procedure
    stands is that section's question and this one answers «what happened», in
    the order it happened (docs/adr/0105 §1).

    The association itself is untouched where it is stored:
    `MatterProceduralDevelopment.process_phase` is still corrected on a row that
    carries one and is still what marks a node `Kirjas` on the rail
    (`app.matters.legal_process.recorded_phase_keys`). `+ Märge` no longer asks for
    it (docs/adr/0105, amended 2026-09-27).

    Entries are filtered through their own visibility so a restricted entry
    inside an otherwise visible Matter stays hidden. The change-event stream is
    scoped to this Matter, which the caller has already proven the user may
    read.

    ``only`` filters what is *shown*: a save that wrote a note and set the next
    step is one action, and the entry filter shows it with its facts rather than
    tearing it in half.

    ``current_action`` is the step this reader may see as open, passed in by the
    Matter page so that the history and `PRAEGUNE TEGEVUS` cannot ask two
    differently scoped questions about one file — the seam ``intelligence``
    already is. It is read here because **the open step is a current-work
    concept and not a history row**: a `Järgmiseks` printed prominently at the
    top of the page and again as «määras järgmise tegevuse» halfway down reads as
    two instructions, and a reader scrolling for what is owed finds the older
    copy first. The row comes back the moment the step is finished or
    superseded, because then it is history (docs/adr/0092 §8).

    Returns the page and whether more items exist.
    """
    # **One page is the first `offset + limit` rows of the whole chronology**, and
    # one more row says whether anything follows (ENG-018). Which rows those are
    # is decided on the merged population, never on a count of change events. An
    # event is not a row: the event saying which operation wrote a record, a file
    # already shown on its record, and a stage move or next step folded into the
    # Märge that caused it all consume a source slot and draw nothing. A cap on
    # events (three per row, for a while) therefore ran out before the rows did
    # on a file-heavy Matter: early history vanished with «Teema loodud» first,
    # folded clauses were lost, a split operation left a stray row, and pages
    # read under different caps repeated or skipped rows.
    #
    # So the sources are read up to a *time* bound instead, and every operation
    # they touch is read whole (`_ChronologySources.load`). Every row whose key
    # is at or after the bound is then exactly the row the unbounded chronology
    # has, because every source it is built from is at or after the bound or
    # belongs to an operation that was read whole. Rows older than the bound are
    # not trusted. The bound starts where a page's worth of possible row anchors
    # lies and moves back until the page and one more row are trusted — so a
    # page reads what it needs, and never the whole history merely to show 30
    # rows (master specification §13.4).
    window = offset + limit + 1

    entry_scope = (
        Entry.objects.filter(matter=matter).visible_to(user)
        if only != TIMELINE_FILTER_EVENTS
        else None
    )

    # ENTRY_ADDED is fetched and not rendered. It is the only thing that says
    # which operation an entry belongs to — the Entry table carries no such
    # column, because an entry is business content and an operation is an audit
    # fact about how it was written.
    # Scoped by the child each row is *about*, not only by the Matter it hangs
    # off. `EVIDENCE_VERSION_ADDED` carries a filename, `NEXT_ACTION_SET` the
    # step's text — and a restricted document properly hidden from Dokumendid
    # was still naming itself here, because the row describing it was selected
    # by the Matter alone (AUTH-003, app/audit/visibility.py).
    scoped_events = scope_change_events(ChangeEvent.objects.filter(matter=matter), user).filter(
        models.Q(event_type__in=TIMELINE_EVENT_TYPES)
        | models.Q(event_type__in=SUPPRESSED_WHEN_ENTRY_SHOWN)
        | models.Q(event_type__in=RECORD_OPERATION_EVENT_TYPES)
    )
    # Named by id rather than excluded on the payload directly: an event with no
    # `origin` compares as NULL, and would leave with the register's.
    scoped_events = scoped_events.exclude(
        pk__in=ChangeEvent.objects.filter(
            matter=matter,
            event_type=ChangeEventType.MATTER_CREATED,
            payload__origin=_REGISTER_IMPORT_ORIGIN,
        ).values("pk")
    )
    if matter.is_made_from_onenote_page:
        # Nor is the day a finished OneNote page was brought over: the Teema reads
        # as any other finished one (owner, 2.1.2027; docs/adr/0285 §8).
        scoped_events = scoped_events.exclude(event_type=ChangeEventType.MATTER_CREATED)
    # The «Kontrolli, kas adressaat on … vastanud» check a deleted opinion had
    # scheduled goes with it (owner, 22.12.2026). One somebody carried out stays:
    # that is their act.
    from app.submissions.enums import SubmissionStatus
    from app.workflow.enums import ActionStatus
    from app.workflow.models import NextAction

    scoped_events = scoped_events.exclude(
        event_type=ChangeEventType.NEXT_ACTION_SET,
        object_id__in=NextAction.objects.filter(
            matter=matter,
            status=ActionStatus.CANCELLED,
            follow_up__submission__status=SubmissionStatus.REGISTERED_IN_ERROR,
        ).values("pk"),
    )
    scoped_events = scoped_events.exclude(
        event_type=ChangeEventType.NEXT_ACTION_SET,
        object_id__in=_corrected_steps(matter),
    )
    # **Read once, then named by id, for a reader the rule narrows** (QRY-04).
    # The scope is one correlated `EXISTS` per child family, and `bound`, `load`
    # and every doubling round inlined it three or four times per statement —
    # 113 KB of SQL for a reader, planned at five times the cost of running it.
    # Which events such a reader may see on this one Matter is a set bounded by
    # the Matter's own history, so it is answered once and every later statement
    # filters on the ids. Same rows: the ids come from the same scoped queryset.
    #
    # Not for the business-read roles (docs/adr/0181), whose predicate is empty:
    # their statements stay small, and the same id list repeated through every
    # statement measured slower than the scope it replaced.
    event_scope = scoped_events
    if getattr(user, "role", "") not in ROLES_WITH_BUSINESS_READ:
        event_scope = ChangeEvent.objects.filter(
            matter=matter, pk__in=list(scoped_events.values_list("pk", flat=True))
        )

    # The structured facts, as their own rows, **before** the events are
    # assembled. Which effects fold onto which row depends on which records this
    # reader may actually see, so the projection — which is where `visible_to`
    # is applied — has to run first (AUTH-003, docs/adr/0092 §7).
    #
    # The intelligence facts are turned into rows once; the record families are
    # read per bound, from its day on (ENG-125).
    day = today or timezone.localdate()
    fact_rows: list[TimelineItem] = []
    if only != TIMELINE_FILTER_ENTRIES:
        fact_rows = projected_milestones(
            matter=matter, user=user, intelligence=intelligence, today=day, include_records=False
        )

    # A file that supports a structured fact reads on that fact's own row and
    # nowhere else. Its evidence event would otherwise become a row of its own —
    # the operation that wrote it has no `Entry` to be grouped onto — which is a
    # second line, and a second dot, for one act (brief §25). Asked of the whole
    # Matter, because it decides whether an event is a row at all.
    shown_on_their_record = _versions_shown_on_their_record(matter, user=user, day=day)
    # Files some record owns, which a closing's operation never takes from it
    # (`CLOSURE_FILES`).
    owned_versions = frozenset(_owned_versions(matter))
    # Files an import brought, read as one row per import rather than one
    # «lisas dokumendi» per file (`HISTORICAL_IMPORT_ITEM`).
    imported_versions = imported_document_versions(matter, user)
    # The dated notes of the linked OneNote pages, each its own row, and the files
    # the page's structure ties to them — which read under their note and draw no
    # document row (`HISTORICAL_NOTE_ITEM`). Read once, like the facts; a file on
    # a record of its own stays there (§5) and is not repeated under a note.
    note_rows: list[TimelineItem] = []
    on_notes: frozenset[Any] = frozenset()
    if only != TIMELINE_FILTER_ENTRIES:
        note_rows, on_notes = historical_note_rows(
            matter,
            user,
            imported_versions,
            withheld=frozenset(shown_on_their_record),
            today=day,
        )
    # The document rows those other files draw, one anchor each.
    document_row_versions = {
        version_id: version
        for version_id, version in imported_versions.items()
        if version_id not in on_notes
    }
    # The open step, which `_assemble_timeline` keeps off the chronology as a
    # row of its own (docs/adr/0092 §8).
    open_action = (
        current_action
        if current_action is not _UNREAD
        else selectors.current_action_of(matter, user)
    )
    open_action_pk = getattr(open_action, "pk", None)

    sources = _ChronologySources(
        matter=matter,
        user=user,
        day=day,
        entry_scope=entry_scope,
        event_scope=event_scope,
        # A note row is placed like a fact: read once, and every one of them
        # counted in the bound, so a page boundary never splits the notes.
        fact_rows=[*fact_rows, *note_rows],
        shown_on_their_record=frozenset(shown_on_their_record),
        only=only,
        imported_versions=frozenset(imported_versions),
        imported_anchors=imported_row_anchors(document_row_versions),
        owned_versions=owned_versions,
    )
    batch = window
    while True:
        bound = sources.bound(batch)
        entries, events, projected = sources.load(bound)
        items = _assemble_timeline(
            entries=entries,
            events=events,
            projected=projected,
            shown_on_their_record=shown_on_their_record,
            open_action_pk=open_action_pk,
            only=only,
            imported_versions=document_row_versions,
            owned_versions=owned_versions,
            on_notes=on_notes,
        )
        if bound is not None:
            # The page is a prefix of the whole history, never a sieve: rows
            # are read newest first, and the first row the bound cannot vouch
            # for ends what is trusted — a day's file row whose day began
            # before the bound (its earlier files are not read yet), or any row
            # older than the bound. Dropping one row and keeping older ones
            # would let offset paging repeat or skip rows (owner 2026-12-18).
            trusted: list[TimelineItem] = []
            for item in items:
                if item.occurred_at < bound or (
                    item.files_day is not None and start_of_local_day(item.files_day) < bound
                ):
                    break
                trusted.append(item)
            items = trusted
        if bound is None or len(items) >= window:
            break
        batch *= 2

    page = items[offset : offset + limit]
    has_more = len(items) > offset + limit
    return (
        _disambiguate_files(
            _with_answered_deadlines(
                _with_linked_files(_with_files(_with_next_steps(page, user), user), user)
            )
        ),
        has_more,
    )


def _local_date(field_name: str) -> Any:
    """A stored moment's calendar day for the reader, in SQL — `_local_day`'s twin."""
    return TruncDate(field_name, tzinfo=timezone.get_current_timezone())


def _dated_day(date_field: str) -> Any:
    """The chronology day of a record placed on a date, else on the day it was recorded."""
    return Coalesce(date_field, _local_date("created_at"), output_field=models.DateField())


@dataclass
class _ChronologySources:
    """Where one Matter's chronology rows come from, read from a day on.

    A row's key is the moment of the one source it is anchored on: an entry's
    `occurred_at`, the end of a projected record's day, a lone or milestone
    event's `occurred_at`, or the earliest event of an operation that has
    neither an entry nor a record. So a bound on days is a bound on rows — as
    long as everything a row is *assembled* from arrives with its anchor. `load`
    guarantees that by reading whole every operation it touches, plus the kinds
    of event that decide how a row is assembled without ever being one: the
    `ENTRY_ADDED` that ties an entry to its operation, and the
    `PROCEDURAL_DEVELOPMENT_RECORDED` that ties a record to its. What decides
    whether an event is a row at all — a file shown on its record, an effect
    folded onto a development — is asked of the whole Matter, never of the
    rows read so far.
    """

    matter: Matter
    user: Any
    day: date
    entry_scope: Any
    event_scope: Any
    fact_rows: list[TimelineItem]
    shown_on_their_record: frozenset[Any]
    only: str
    #: Versions an import brought (`imported_document_versions`): their events
    #: are read whole, so one import's row is never assembled from half of it.
    imported_versions: frozenset[Any]
    #: One sort key per OneNote row those files draw (`imported_row_anchors`).
    #: The import's own events are not anchors: their moment is the import's,
    #: and a row dated 2021 must not be bounded as if it happened today.
    imported_anchors: tuple[datetime, ...] = ()
    #: Versions some record owns (`_owned_versions`).
    owned_versions: frozenset[Any] = frozenset()
    anchor_q: models.Q = field(init=False)

    def __post_init__(self) -> None:
        # Events that can never anchor a row, left out of both the bound and the
        # seed. Each exclusion mirrors a rule `_assemble_timeline` applies
        # exactly, so nothing a row is anchored on is left out; an excluded
        # event a row still *needs* arrives with its operation.
        anchor = ~models.Q(event_type__in=SUPPRESSED_WHEN_ENTRY_SHOWN) & ~models.Q(
            event_type__in=RECORD_OPERATION_EVENT_TYPES
        )
        if self.shown_on_their_record:
            anchor &= ~models.Q(
                event_type=ChangeEventType.EVIDENCE_VERSION_ADDED,
                object_id__in=self.shown_on_their_record,
            )
        if self.imported_versions:
            anchor &= ~models.Q(
                event_type=ChangeEventType.EVIDENCE_VERSION_ADDED,
                operation_id=None,
                actor=None,
                object_id__in=self.imported_versions,
            )
        # A closure's own files read on its row (`CLOSURE_FILES`), exactly as
        # `_assemble_timeline` folds them: in a closing's operation, linked to
        # no note.
        closing_operations = list(
            self.event_scope.filter(event_type=ChangeEventType.MATTER_CLOSED)
            .exclude(operation_id=None)
            .values_list("operation_id", flat=True)
        )
        if closing_operations:
            closure_files = models.Q(
                event_type=ChangeEventType.EVIDENCE_VERSION_ADDED,
                operation_id__in=closing_operations,
            )
            if self.owned_versions:
                closure_files &= ~models.Q(object_id__in=self.owned_versions)
            anchor &= ~closure_files
        if self.only != TIMELINE_FILTER_ENTRIES:
            folded = self._folded_effects()
            if folded is not None:
                anchor &= ~folded
        self.anchor_q = anchor

    def _developments(self) -> Any:
        """The developments the chronology draws: visible, and not in the future."""
        return (
            MatterProceduralDevelopment.objects.filter(matter=self.matter)
            .visible_to(self.user)
            .annotate(chronology_day=_dated_day("occurred_on"))
            .filter(chronology_day__lte=self.day)
        )

    def _folding_records(self) -> tuple[tuple[str, Any], ...]:
        """Each kind of drawn record an effect can fold onto, by the event tying it to its save.

        Exactly the rows `projected_milestones` draws for these four families,
        each annotated with the `chronology_day` its row is placed by:
        developments not in the future; sends visible, historically sent and not
        after today, on the day they went; every visible `Kaasamine`, a round
        dated ahead included, on its own day or the day it was recorded — once
        by the save that ended its wait and once by the save that recorded it;
        and every visible published `Ülevaade / uudis`, on its publication day
        or the day it was recorded (docs/adr/0092 §6, docs/adr/0126 §4,
        docs/adr/0133 §7).
        """
        visible = {"matter": self.matter}
        engagements = (
            MatterEngagement.objects.filter(**visible)
            .visible_to(self.user)
            .annotate(chronology_day=_dated_day("occurred_on"))
        )
        return (
            (ChangeEventType.PROCEDURAL_DEVELOPMENT_RECORDED.value, self._developments()),
            (
                ChangeEventType.SUBMISSION_SENT.value,
                Submission.objects.filter(**visible)
                .visible_to(self.user)
                .historically_sent()
                .filter(sent_at__lt=start_of_local_day(self.day + timedelta(days=1)))
                .annotate(chronology_day=_local_date("sent_at")),
            ),
            (ChangeEventType.ENGAGEMENT_FEEDBACK_CLOSED.value, engagements),
            # The same rounds, by the save that recorded them (docs/adr/0133 §7).
            (ChangeEventType.ENGAGEMENT_ADDED.value, engagements),
            # Published overviews, on the day their row is placed by.
            (
                ChangeEventType.WEBSITE_OVERVIEW_PUBLISHED.value,
                MatterWebsiteOverview.objects.filter(
                    status=WebsiteOverviewStatus.PUBLISHED, **visible
                )
                .visible_to(self.user)
                .annotate(chronology_day=_dated_day("published_on")),
            ),
        )

    def _folded_effects(self, before: date | None = None) -> models.Q | None:
        """The effect events that fold onto a drawn record — before a day, if given.

        A stage move or next step saved with a development, and a step finished
        by a send or by the end of a wait, read on that record's row and are
        never rows of their own (docs/adr/0092 §6, docs/adr/0126 §4). Which
        effects each family folds is `FOLDED_EFFECTS`, so an event this does not
        name stays an anchor exactly as `_assemble_timeline` keeps it a row.
        ``None`` when nothing can fold at all.
        """
        condition: models.Q | None = None
        for record_type, records in self._folding_records():
            if before is not None:
                records = records.filter(chronology_day__lt=before)
            operations = (
                self.event_scope.filter(event_type=record_type, object_id__in=records.values("pk"))
                .exclude(operation_id=None)
                .values("operation_id")
            )
            clause = models.Q(
                event_type__in=FOLDED_EFFECTS[record_type], operation_id__in=operations
            )
            condition = clause if condition is None else condition | clause
        return condition

    def bound(self, batch: int) -> datetime | None:
        """The key of the `batch`-th newest possible row anchor, or ``None``.

        Every row is anchored on a distinct source, so there are at most as
        many rows at or after this moment as there are anchors — the bound is
        where a page *might* be complete, and the caller moves it back when it
        is not. ``None`` means fewer anchors exist than asked for: read
        everything.

        Exact moments where the anchor has one — an entry, an event — and the
        end of the day for a record family, which is the key its row is given
        (`_end_of_day`); a day-granular bound would read every note written on
        a busy day to show thirty of them. One query, whichever sources this
        view reads: the newest `batch` of each, as one UNION ALL of two
        columns, one of them empty per source.
        """
        moments: list[datetime] = []
        reads: list[Any] = []
        # Cast, not merely typed: under `SELECT DISTINCT` PostgreSQL resolves a
        # bare NULL to text, and the UNION then refuses to match the columns.
        no_moment = Cast(models.Value(None), output_field=models.DateTimeField())
        no_day = Cast(models.Value(None), output_field=models.DateField())

        columns = ("anchor_moment", "anchor_day", "anchor_source")

        def source() -> Any:
            # Which read a row came from, so completeness is known per source.
            return models.Value(len(reads), output_field=models.IntegerField())

        def newest_moment(queryset: Any, field_name: str) -> None:
            reads.append(
                queryset.annotate(
                    anchor_moment=models.F(field_name), anchor_day=no_day, anchor_source=source()
                )
                .order_by("-anchor_moment")
                .values_list(*columns)[:batch]
            )

        def newest_day(queryset: Any, expression: Any) -> None:
            reads.append(
                queryset.annotate(
                    anchor_moment=no_moment, anchor_day=expression, anchor_source=source()
                )
                .order_by("-anchor_day")
                .values_list(*columns)[:batch]
            )

        if self.only != TIMELINE_FILTER_ENTRIES:
            moments.extend(item.occurred_at for item in self.fact_rows)
            moments.extend(self.imported_anchors)
            newest_moment(self.event_scope.filter(self.anchor_q), "occurred_at")
            visible = {"matter": self.matter}
            for queryset, date_field in (
                (MatterEngagement.objects.filter(**visible).visible_to(self.user), "occurred_on"),
                (
                    MatterExternalPosition.objects.filter(**visible).visible_to(self.user),
                    "stated_on",
                ),
            ):
                newest_day(
                    queryset.annotate(chronology_day=_dated_day(date_field)).filter(
                        chronology_day__lte=self.day
                    ),
                    _dated_day(date_field),
                )
            newest_day(self._developments(), _dated_day("occurred_on"))
            newest_day(
                Submission.objects.filter(**visible)
                .visible_to(self.user)
                .historically_sent()
                .filter(sent_at__lt=start_of_local_day(self.day + timedelta(days=1))),
                _local_date("sent_at"),
            )
            overviews = MatterWebsiteOverview.objects.filter(**visible).visible_to(self.user)
            newest_day(
                overviews.filter(status=WebsiteOverviewStatus.PUBLISHED),
                _dated_day("published_on"),
            )
            newest_day(
                overviews.filter(
                    status=WebsiteOverviewStatus.CANCELLED, cancelled_at__isnull=False
                ),
                _local_date("cancelled_at"),
            )
        if self.entry_scope is not None:
            newest_moment(self.entry_scope, "occurred_at")

        per_source = [0] * len(reads)
        first, *rest = reads
        for moment, day, read in first.union(*rest, all=True) if rest else first:
            moments.append(moment if moment is not None else _end_of_day(day))
            per_source[read] += 1
        # **Every source answered in full**: nothing older exists anywhere, so
        # the whole chronology is what a bound would make the caller read anyway
        # — and reading it as such trusts every row at once, where a bound on
        # the oldest anchor would leave a page one row short whenever an anchor
        # draws no row (the open step, above all) and cost a second round.
        if len(moments) < batch or all(count < batch for count in per_source):
            return None
        moments.sort(reverse=True)
        return moments[batch - 1]

    def load(
        self, bound: datetime | None
    ) -> tuple[list[Entry], list[ChangeEvent], list[TimelineItem]]:
        order = ("-occurred_at", "-created_at", "-id")
        # A record's row is keyed at the end of its day, so its row is at or
        # after the bound exactly when its day is on or after the bound's day.
        since = _local_day(bound) if bound is not None else None
        records: list[TimelineItem] = []
        if self.only != TIMELINE_FILTER_ENTRIES:
            records = projected_milestones(
                matter=self.matter,
                user=self.user,
                today=self.day,
                since=since,
                include_facts=False,
            )
        projected = [*self.fact_rows, *records]
        record_pks = [item.record.pk for item in records if item.record is not None]

        if bound is None or since is None:
            everything = (
                list(self.entry_scope.select_related("author", "organisation").chronological())
                if self.entry_scope is not None
                else []
            )
            return (
                everything,
                list(self.event_scope.select_related("actor").order_by(*order)),
                projected,
            )

        start = bound
        # A day-dated entry's row is keyed at the end of its day
        # (`entry_chronology_moment`), so — like a record's — it is at or after
        # the bound exactly when its day is on or after the bound's day.
        in_window = models.Q(occurred_at__gte=start) | models.Q(
            kind__in=DAY_DATED_ENTRY_KINDS, occurred_at__gte=start_of_local_day(since)
        )
        # What the rows at or after the bound are anchored on or assembled from.
        seed = (self.anchor_q & models.Q(occurred_at__gte=start)) | models.Q(
            event_type__in=RECORD_OPERATION_EVENT_TYPES, object_id__in=record_pks
        )
        if self.entry_scope is not None:
            seed |= models.Q(
                event_type=ChangeEventType.ENTRY_ADDED,
                object_id__in=self.entry_scope.filter(in_window).values("pk"),
            )
        operations = self.event_scope.filter(seed).exclude(operation_id=None).values("operation_id")
        whole = (
            seed
            # Every operation touched, whole.
            | models.Q(operation_id__in=operations)
        )
        if self.imported_versions:
            # And every imported file, whole: a OneNote day is one row, keyed on
            # its earliest addition, so a bound falling between two of its files
            # must not leave a row counting half of them (`HISTORICAL_IMPORT_ITEM`).
            whole |= models.Q(
                event_type=ChangeEventType.EVIDENCE_VERSION_ADDED,
                operation_id=None,
                actor=None,
                object_id__in=self.imported_versions,
            )
        wanted = self.event_scope.filter(whole)
        if self.only != TIMELINE_FILTER_ENTRIES:
            # Except what folds onto a record read no further than here — a
            # development, a send, a finished wait: those effects belong to a
            # row before `since`, and read without their record they would
            # stand as rows of their own.
            folded = self._folded_effects(before=since)
            if folded is not None:
                wanted = wanted.exclude(folded)
        events = list(wanted.select_related("actor").order_by(*order))
        entries: list[Entry] = []
        if self.entry_scope is not None:
            entries = list(
                self.entry_scope.filter(
                    in_window
                    | models.Q(
                        pk__in=self.event_scope.filter(
                            event_type=ChangeEventType.ENTRY_ADDED, operation_id__in=operations
                        ).values("object_id")
                    )
                )
                .select_related("author", "organisation")
                .chronological()
            )
        return entries, events, projected


#: How many of one kind of record `records_dated_before_the_page` reads at once,
#: and how many more for each period when there are that many. An import may have
#: brought thousands with old dates; a period needs one to say it holds more.
_BACKDATED_READ = 50
_BACKDATED_PER_PERIOD = 5


def records_dated_before_the_page(
    *,
    matter: Matter,
    user: Any,
    items: list[TimelineItem],
    periods: list[tuple[datetime, datetime | None]],
    only: str = TIMELINE_FILTER_ALL,
    intelligence: Any = None,
) -> list[Any]:
    """Records written during ``periods`` whose own date put them below ``items``.

    A bounded read takes the newest rows by the date each record *states*, and a
    record saved today may state one from years ago: it is then not on the page,
    however recently it was written. The grouped chronology asks for these so
    that the period they were written in says it holds more
    (`app.matters.episode_timeline`). Only records this reader may see, and only
    those that would draw a row.

    **Some of them, not all**: enough to name every period that holds one. Their
    keys and dates only — a row read here is never drawn.
    """
    if not items or not periods:
        return []
    today = timezone.localdate()
    last_day = min(_local_day(items[-1].occurred_at), today)
    before = start_of_local_day(last_day + timedelta(days=1))
    drawn = {record.pk for item in items if (record := item.entry or item.record) is not None}
    since = min(start for start, _end in periods)
    sources: list[Any] = []
    if only != TIMELINE_FILTER_EVENTS:
        sources.append(
            Entry.objects.filter(matter=matter, occurred_at__lt=before)
            .visible_to(user)
            .only("created_at")
        )
    if only != TIMELINE_FILTER_ENTRIES:
        for model, date_field in (
            (MatterEngagement, "occurred_on"),
            (MatterExternalPosition, "stated_on"),
            (MatterProceduralDevelopment, "occurred_on"),
        ):
            sources.append(
                cast(Any, model)
                .objects.filter(matter=matter, **{f"{date_field}__lte": last_day})
                .visible_to(user)
                .only("created_at")
            )
        sources.append(
            MatterWebsiteOverview.objects.filter(
                matter=matter,
                status=WebsiteOverviewStatus.PUBLISHED,
                published_on__lte=last_day,
            )
            .visible_to(user)
            .only("created_at", "status")
        )
        sources.append(
            Submission.objects.filter(matter=matter, sent_at__lt=before)
            .visible_to(user)
            .historically_sent()
            .only("created_at")
        )
    found: list[Any] = []
    for source in sources:
        unread = source.exclude(pk__in=drawn).order_by("-created_at")
        newest = list(unread.filter(created_at__gte=since)[:_BACKDATED_READ])
        found.extend(newest)
        if len(newest) < _BACKDATED_READ:
            continue
        for start, end in periods:
            within = unread.filter(created_at__gte=start)
            if end is not None:
                within = within.filter(created_at__lt=end)
            found.extend(within[:_BACKDATED_PER_PERIOD])
    if only != TIMELINE_FILTER_ENTRIES:
        found.extend(
            item.record
            for item in projected_milestones(
                matter=matter, user=user, intelligence=intelligence, include_records=False
            )
            if item.record.pk not in drawn
            and item.created_at >= since
            and _local_day(item.occurred_at) <= last_day
        )
    return found


def _files_only(item: TimelineItem) -> bool:
    """A row whose whole act was filing documents: «lisas dokumendi».

    An upload with nothing else in it — a lone file, or several in one save.
    A note, a step, a record, a closure or an import is its own kind of row and
    never one of these, even when files came with it.
    """
    return (
        item.entry is None
        and item.record is None
        and item.milestone is None
        and not item.closure_evidence
        and not item.imported_documents
        and item.historical_note is None
        and item.submission is None
        and item.website_overview is None
        and bool(item.events)
        and all(event.event_type == ChangeEventType.EVIDENCE_VERSION_ADDED for event in item.events)
    )


def _one_row_per_day_of_files(items: list[TimelineItem]) -> list[TimelineItem]:
    """Every «lisas dokumendi» row of one Tallinn day, as one row (owner 2026-12-18).

    Twelve files that reached a Teema on one day read as twelve identical
    «lisas dokumendi» lines; the owner asked for one line that says how many —
    «lisas 4 dokumenti» — with the files inside it. Only rows that did nothing
    but file documents (`_files_only`): a news item, a round, an opinion or a
    note added the same day keeps its own row.

    Whoever added them: a day's files are one line however many people filed
    them. With more than one person the line names nobody (`mixed_actors`).

    The merged row has no single ``event``: it stands for all of them, so
    nothing one upload or one e-mail recorded (its summary) reads as the day's.

    Never across a stage change: a day on which the Teema moved on reads its
    files on either side of the move, each in the Hetkeseis period it was
    recorded in (`ChangeEvent.stage_episode`, which `episode_timeline` places
    rows by).

    The merged row keeps the key of its earliest member, so a link to that row
    still lands on it, and carries the others' keys (`row_aliases`).
    """

    def bucket(item: TimelineItem) -> tuple[date, Any]:
        return (_local_day(item.occurred_at), item.events[0].stage_episode_id)

    runs: dict[tuple[date, Any], list[TimelineItem]] = {}
    kept: list[TimelineItem] = []
    for item in items:
        if _files_only(item):
            runs.setdefault(bucket(item), []).append(item)
        else:
            kept.append(item)

    for (day, _segment), members in runs.items():
        members.sort(key=lambda member: (member.occurred_at, member.created_at, member.sort_key))
        first = members[0]
        if len(members) == 1:
            kept.append(replace(first, files_day=day))
            continue
        events = tuple(
            sorted(
                (event for member in members for event in member.events),
                key=lambda event: (event.occurred_at, event.created_at, str(event.id)),
            )
        )
        actors = {event.actor_id for event in events}
        kept.append(
            replace(
                first,
                event=None,
                events=events,
                summary_verbs=_verbs_for(None, list(events)),
                files_day=day,
                row_aliases=tuple(member.sort_key for member in members[1:]),
                mixed_actors=len(actors) > 1,
            )
        )
    return kept


def _assemble_timeline(
    *,
    entries: list[Entry],
    events: list[ChangeEvent],
    projected: list[TimelineItem],
    shown_on_their_record: Any,
    open_action_pk: Any,
    only: str,
    imported_versions: dict[Any, ImportedVersion] | None = None,
    owned_versions: Any = None,
    on_notes: frozenset[Any] = frozenset(),
) -> list[TimelineItem]:
    """The chronology rows these sources make, in the one order.

    Pure: no query. `matter_timeline` decides which sources to read and which of
    the rows this returns it can trust.
    """
    entry_operations: dict[Any, uuid.UUID] = {
        event.object_id: event.operation_id
        for event in events
        if event.event_type == ChangeEventType.ENTRY_ADDED and event.operation_id is not None
    }
    # The same trick an entry uses, for a record that is projected rather than
    # authored: the row saying which operation wrote it is fetched and never
    # rendered. `RECORD_OPERATION_EVENT_TYPES` explains why the record cannot
    # carry the identifier itself.
    #
    # A list per record, and each operation carrying which effects it may fold:
    # a `Kaasamine` is tied to the save that ended its wait, a sent opinion to
    # the save that sent it, and what either may fold is narrower than what a
    # `Märge` does (`FOLDED_EFFECTS`, docs/adr/0126 §4).
    record_operations: dict[Any, list[tuple[uuid.UUID, frozenset[str], str]]] = {}
    for event in events:
        if event.event_type in RECORD_OPERATION_EVENT_TYPES and event.operation_id is not None:
            record_operations.setdefault(event.object_id, []).append(
                (event.operation_id, FOLDED_EFFECTS[event.event_type], event.event_type)
            )
    suppressed = frozenset(SUPPRESSED_WHEN_ENTRY_SHOWN) | frozenset(RECORD_OPERATION_EVENT_TYPES)
    renderable = [event for event in events if event.event_type not in suppressed]

    if shown_on_their_record:
        renderable = [
            event
            for event in renderable
            if not (
                event.event_type == ChangeEventType.EVIDENCE_VERSION_ADDED
                and event.object_id in shown_on_their_record
            )
        ]

    # One OneNote day, one row (`HISTORICAL_IMPORT_ITEM`): a lone evidence event,
    # no actor, whose version an import recorded as its copy of a source file,
    # grouped by the day the source says the file was added. A person's upload
    # has an actor and stays its own «lisas dokumendi» row.
    imported_rows: list[TimelineItem] = []
    if imported_versions or on_notes:
        imported_versions = imported_versions or {}
        by_import: dict[str, list[ChangeEvent]] = {}
        versions_by_import: dict[str, list[ImportedVersion]] = {}
        not_imported: list[ChangeEvent] = []
        for event in renderable:
            if (
                event.object_id in on_notes
                and event.event_type == ChangeEventType.EVIDENCE_VERSION_ADDED
                and event.operation_id is None
                and event.actor_id is None
            ):
                # Read under the note the page's structure ties it to.
                continue
            imported = (
                imported_versions.get(event.object_id)
                if event.event_type == ChangeEventType.EVIDENCE_VERSION_ADDED
                and event.operation_id is None
                and event.actor_id is None
                else None
            )
            if imported is None:
                not_imported.append(event)
                continue
            by_import.setdefault(imported.group, []).append(event)
            versions_by_import.setdefault(imported.group, []).append(imported)
        renderable = not_imported
        imported_rows = [
            _historical_import_row(members, versions_by_import[group])
            for group, members in by_import.items()
        ]

    # One operation, one act, one row. `record_operations` says which operation
    # wrote each canonical record; this says which operations wrote a record
    # **that is on this page**, which is the only thing an effect may fold onto.
    folded_operations: dict[uuid.UUID, tuple[int, frozenset[str]]] = {}
    # A save that sent an opinion and, in the same act, ended a round's wait
    # ties both records to one operation. The opinion is the act: what the save
    # finished folds under «Arvamus välja», and the round's own row stays where
    # its date puts it, naming nothing twice.
    sent_operations: set[uuid.UUID] = set()
    for index, item in enumerate(projected):
        if item.record is None:
            continue
        for record_operation, allowed, event_type in record_operations.get(item.record.pk, ()):
            if event_type == ChangeEventType.SUBMISSION_SENT:
                sent_operations.add(record_operation)
                folded_operations[record_operation] = (index, allowed)
            elif record_operation not in sent_operations:
                # As before for every other record: the last one tied to the
                # operation takes its effects (a closing `Märge` keeps its stage).
                folded_operations[record_operation] = (index, allowed)

    effects: dict[uuid.UUID, list[ChangeEvent]] = {}
    if folded_operations:
        kept: list[ChangeEvent] = []
        for event in renderable:
            effect_operation = event.operation_id
            fold = folded_operations.get(effect_operation) if effect_operation is not None else None
            if fold is not None and effect_operation is not None and event.event_type in fold[1]:
                effects.setdefault(effect_operation, []).append(event)
                continue
            kept.append(event)
        renderable = kept

    # **The open step reads once, at the top.** A `NEXT_ACTION_SET` that would
    # otherwise stand alone as its own row, pointing at the action this reader
    # can see is still open, is dropped: `PRAEGUNE TEGEVUS` is where an open
    # instruction is read and acted on. An action set *inside* a save that has a
    # row of its own — a note, a `Menetluse areng` — keeps its `→ …` strip
    # there, because that is the act's own consequence rather than a second copy
    # of the instruction (docs/adr/0092 §8).
    if open_action_pk is not None:
        acts_with_a_row = set(entry_operations.values())
        renderable = [
            event
            for event in renderable
            if not (
                event.event_type == ChangeEventType.NEXT_ACTION_SET
                and event.object_id == open_action_pk
                and event.operation_id not in acts_with_a_row
            )
        ]

    groups: dict[uuid.UUID, _Group] = {}
    items: list[TimelineItem] = []

    # Milestone events leave the grouping before it starts. A save that wrote a
    # note and changed the stage did two separable things to the record, and the
    # approved target shows two rows for it — not one line with a clause
    # (docs/adr/0074 §14).
    milestone_events = [event for event in renderable if event.event_type in MILESTONE_EVENT_TYPES]
    renderable = [event for event in renderable if event.event_type not in MILESTONE_EVENT_TYPES]

    # **A closure's own files read under it** (`CLOSURE_FILES`): every file of
    # the closing's operation that no record owns (`_owned_versions`). A note's
    # file keeps its place on the note's row and an opinion's sent file on the
    # opinion's, as they always have. Decided by what is stored — the operation and
    # the link — and never by which other events this reader may see.
    closing_operations = {
        event.operation_id
        for event in milestone_events
        if event.event_type == ChangeEventType.MATTER_CLOSED and event.operation_id is not None
    }
    closure_files: dict[uuid.UUID, list[ChangeEvent]] = {}
    if closing_operations:
        not_closure_files: list[ChangeEvent] = []
        for event in renderable:
            if (
                event.event_type == ChangeEventType.EVIDENCE_VERSION_ADDED
                and event.operation_id in closing_operations
                and event.object_id not in (owned_versions or ())
            ):
                closure_files.setdefault(event.operation_id, []).append(event)
                continue
            not_closure_files.append(event)
        renderable = not_closure_files

    for event in milestone_events:
        items.append(
            TimelineItem(
                occurred_at=event.occurred_at,
                created_at=event.created_at,
                sort_key=str(event.id),
                item_type=event.event_type,
                event=event,
                events=(event,),
                milestone=_milestone_for_event(event),
                # Oldest first, in the order they were chosen: the stream is
                # newest first.
                closure_evidence=(
                    tuple(reversed(closure_files.get(event.operation_id, [])))
                    if event.operation_id is not None
                    and event.event_type == ChangeEventType.MATTER_CLOSED
                    else ()
                ),
            )
        )

    for entry in entries:
        operation = entry_operations.get(entry.pk)
        if operation is None:
            items.append(
                TimelineItem(
                    occurred_at=entry_chronology_moment(entry),
                    created_at=entry.created_at,
                    sort_key=str(entry.id),
                    item_type=entry.kind,
                    entry=entry,
                )
            )
            continue
        groups.setdefault(operation, _Group()).entry = entry

    for event in renderable:
        operation = event.operation_id
        if operation is None:
            items.append(
                TimelineItem(
                    occurred_at=event.occurred_at,
                    created_at=event.created_at,
                    sort_key=str(event.id),
                    item_type=event.event_type,
                    event=event,
                    events=(event,),
                    # A lone work event reads as its verb too. «Marko Udras
                    # määras järgmise tegevuse» is the target's meta line; «Marko
                    # Udras Järgmiseks määratud» is the audit vocabulary set
                    # beside a name it does not agree with. The verbs are the
                    # same ones a grouped save uses, so one act reads the same
                    # whether or not it happened to be part of a composer save
                    # (TEEMA_TARGET_SPEC §E).
                    summary_verbs=_verbs_for(None, [event]),
                )
            )
            continue
        groups.setdefault(operation, _Group()).events.append(event)

    for group in groups.values():
        # The event stream is ordered newest first, so the last one appended is
        # the earliest — and a save's own moment is when it started.
        ordered = list(reversed(group.events))
        anchor: Any = group.entry or (ordered[0] if ordered else None)
        if anchor is None:  # pragma: no cover — a group always has one or the other
            continue
        head = ordered[0] if ordered else None
        items.append(
            TimelineItem(
                occurred_at=(
                    entry_chronology_moment(group.entry)
                    if group.entry is not None
                    else ordered[0].occurred_at
                ),
                created_at=anchor.created_at,
                sort_key=str(anchor.id),
                item_type=group.entry.kind if group.entry is not None else ordered[0].event_type,
                entry=group.entry,
                event=head,
                events=tuple(ordered),
                summary_verbs=_verbs_for(group.entry, ordered),
            )
        )

    # What the folded operations decided, attached to the row of the record they
    # were saved with. `stage_effect` is the stage label off the event's own
    # summary — never a stage read off the Matter, which is where the file
    # stands *now* rather than what this act did to it — and the next step is
    # attached by `_with_next_steps` from the same `events` tuple, so it prints
    # at the precision the action was recorded to (docs/adr/0092 §6).
    # The rounds a send ended in its own operation, named on the send's row.
    # Only rounds on this page — that is, rounds this reader may see.
    rounds_ended_by: dict[uuid.UUID, list[str]] = {}
    for item in projected:
        if not isinstance(item.record, MatterEngagement):
            continue
        for record_operation, _allowed, event_type in record_operations.get(item.record.pk, ()):
            if (
                event_type == ChangeEventType.ENGAGEMENT_FEEDBACK_CLOSED
                and record_operation in sent_operations
            ):
                rounds_ended_by.setdefault(record_operation, []).append(item.record.title)
    for folded_operation, titles in rounds_ended_by.items():
        index, _allowed = folded_operations[folded_operation]
        projected[index] = replace(projected[index], closed_rounds=tuple(titles))

    for folded_operation, (index, _allowed) in folded_operations.items():
        folded = effects.get(folded_operation)
        if not folded:
            continue
        stage = next(
            (event for event in folded if event.event_type == ChangeEventType.MATTER_STAGE_CHANGED),
            None,
        )
        # Added to what the row already folded rather than replacing it: a
        # record may be tied to more than one operation — a `Kaasamine` to the
        # save that ended its wait — and each one's effects belong under it.
        row = projected[index]
        projected[index] = replace(
            row,
            events=tuple(
                sorted(
                    [*row.events, *folded],
                    key=lambda event: (event.occurred_at, event.created_at),
                )
            ),
            stage_effect=row.stage_effect or ((stage.summary or "") if stage is not None else ""),
        )
    items.extend(projected)
    items.extend(imported_rows)
    items = _one_row_per_day_of_files(items)

    # Deterministic ordering: the visible time first, then when it was recorded,
    # then the time-sortable id. Without the last two, two things written in the
    # same minute could swap places between page loads and pagination could
    # repeat or skip a line.
    if only == TIMELINE_FILTER_ENTRIES:
        items = [item for item in items if item.is_entry]

    # **One order, and it is the only one.** The visible time first, then when it
    # was recorded, then the time-sortable id — so «Näita varasemaid» continues
    # the same list rather than opening a section, and a row's neighbours are the
    # rows either side of it in time (docs/adr/0105 §1).
    items.sort(key=lambda item: (item.occurred_at, item.created_at, item.sort_key), reverse=True)

    return items


def _with_files(page: list[TimelineItem], user: Any) -> list[TimelineItem]:
    """Attach the real filename and a link to the bytes, for every captured file.

    One query for the whole page, like ``_with_next_steps``. The old chronology
    printed the name out of the change event's summary and offered no way to open
    it, which made the commonest reason to scroll a file — finding the version
    somebody attached in June — a trip to another tab.

    **Scoped through `Document.visible_to`.** `DocumentVersion` has no visibility
    of its own; it inherits the document's, which inherits the Matter's. A
    version whose document is restricted below this Matter contributes no link
    and no line, exactly as its evidence event contributes no clause.
    """
    from app.documents.models import Document, DocumentVersion
    from app.submissions.models import SubmissionSentFile

    # The letter and every further file that went out with it, in the order they
    # were sent (`SubmissionSentFile`, docs/adr/0144 §5).
    further: dict[Any, list[Any]] = {}
    sent = [item.submission.pk for item in page if item.submission is not None]
    if sent:
        for submission_id, version_id in (
            SubmissionSentFile.objects.filter(submission__in=sent)
            .order_by("submission", "position")
            .values_list("submission_id", "version_id")
        ):
            further.setdefault(submission_id, []).append(version_id)

    def versions_of(item: TimelineItem) -> list[Any]:
        # **The exact bytes a sent opinion went out as**, for a row projected
        # from its `Submission`. `final_version` is a column on the record rather
        # than a `DocumentLink`, so `_with_linked_files` below cannot see it —
        # and an opinion row with no way to open the letter it stands for is the
        # commonest reason somebody leaves this page (docs/adr/0092 §5).
        #
        # It goes through the same `Document.visible_to` filter as every other
        # version here, so a final text restricted below its Matter contributes
        # no link and no filename.
        submission = item.submission
        if submission is not None:
            letter = [submission.final_version_id] if submission.final_version_id else []
            return [*letter, *further.get(submission.pk, ())]
        return [
            event.object_id
            for event in (*item.events, *item.closure_evidence)
            if event.event_type == ChangeEventType.EVIDENCE_VERSION_ADDED and event.object_id
        ]

    wanted = {key for item in page for key in versions_of(item)}
    if not wanted:
        return page

    found = {
        version.pk: ChronologyFile.of_version(version, detail=_file_size(version))
        for version in DocumentVersion.objects.filter(
            pk__in=wanted, document__in=Document.objects.visible_to(user)
        )
    }
    if not found:
        return page

    resolved = []
    for item in page:
        files = tuple(found[key] for key in versions_of(item) if key in found)
        if files and item.submission is not None:
            # The letter that went out, said so: on a row that may also carry
            # the opinion's working documents, «which of these was sent» is
            # the question, and the answer is this column (docs/adr/0129 §8).
            files = tuple(replace(file, kind=OPINION_SENT_FILE) for file in files)
        resolved.append(replace(item, files=files) if files else item)
    return resolved


def _file_size(version: Any) -> str:
    """One file's size, as a person reads it. Empty where there is none."""
    from app.documents.pending import human_size

    return human_size(version.size_bytes) if version.size_bytes else ""


def _file_facts(version: Any) -> str:
    """«PDF · 173 kB»: the file's type, from its name, and its size."""
    name = getattr(version, "original_filename", "") or ""
    stem, dot, extension = name.rpartition(".")
    kind = extension.upper() if dot and stem and 0 < len(extension) <= 5 else ""
    size = _file_size(version) if getattr(version, "size_bytes", None) else ""
    return " · ".join(part for part in (kind, size) if part)


def _disambiguate_files(page: list[TimelineItem]) -> list[TimelineItem]:
    """Keep the size only where two files under one row share a name.

    `detail` is carried on every file because the size is free where the row is
    built, and printed on almost none: a size beside every attachment is a
    technical fact on a line somebody is reading for a document's name, which
    is the reason the `Dokumendid` table dropped its own `Maht` column.

    It earns its place exactly when the name stops being an answer — two
    different papers both called `lisa.pdf` under one step, which rendered as
    `lisa.pdf lisa.pdf` with nothing between them (QA-016).

    An ordinal is the last resort, for two files of the same name *and* the same
    size: it says nothing about a file and is worth printing only when the
    alternative is two identical links.
    """
    resolved = []
    for item in page:
        names = [file.label for file in item.files]
        if len(set(names)) == len(names):
            resolved.append(
                replace(item, files=tuple(replace(file, detail="") for file in item.files))
                if any(file.detail for file in item.files)
                else item
            )
            continue
        sizes = [file.detail for file in item.files]
        files = []
        for index, file in enumerate(item.files, start=1):
            if names.count(file.label) == 1:
                files.append(replace(file, detail=""))
            elif file.detail and sizes.count(file.detail) == 1:
                files.append(file)
            else:
                files.append(replace(file, detail=f"{index}."))
        resolved.append(replace(item, files=tuple(files)))
    return resolved


def _with_answered_deadlines(page: list[TimelineItem]) -> list[TimelineItem]:
    """Name, on a sent opinion's row, the `Arvamuse tähtaeg` it was recorded as answering.

    Read off `MatterResponseDeadline.submission` — the explicit link a person
    made, in the opinion's own save or later — in one query for the page. The
    row is already this reader's (a hidden opinion has no row), and the deadline
    is a fact about the Matter, so naming it discloses nothing new.
    """
    from app.matters.models import MatterResponseDeadline

    sent = [item.record.pk for item in page if isinstance(item.record, Submission)]
    if not sent:
        return page
    answered: dict[Any, list[str]] = {}
    for row in MatterResponseDeadline.objects.filter(submission__in=sent).order_by("deadline"):
        answered.setdefault(row.submission_id, []).append(format_estonian_date(row.deadline))
    if not answered:
        return page
    return [
        replace(item, answered_deadline=", ".join(answered[item.record.pk]))
        if isinstance(item.record, Submission) and item.record.pk in answered
        else item
        for item in page
    ]


def _corrected_steps(matter: Any) -> Any:
    """The step rows a later `Muuda` corrected: the same work, drawn once.

    A correction writes a new `NextAction` and supersedes the old one, so every
    moved day left an «Asendatud» row (owner, 22.12.2026). Two marks say it was
    a correction: the save's own (`EDIT_OF_THE_SAME_STEP`), and, for saves from
    before the mark, a replacement in the same words. Different work written
    over a step still reads «Asendatud», and `Kõik muudatused` keeps every save.

    A subquery, never a list: the page's query count stays what it was.
    """
    from app.workflow.enums import ActionStatus
    from app.workflow.models import NextAction
    from app.workflow.services import EDIT_OF_THE_SAME_STEP

    corrected = ChangeEvent.objects.filter(
        matter=matter,
        event_type=ChangeEventType.NEXT_ACTION_SET,
        object_id=models.OuterRef("replaced_by_id"),
        payload__contains={EDIT_OF_THE_SAME_STEP: True},
    )
    return (
        NextAction.objects.filter(
            matter=matter, status=ActionStatus.SUPERSEDED, replaced_by__isnull=False
        )
        .filter(models.Q(text=models.F("replaced_by__text")) | models.Exists(corrected))
        .values("pk")
    )


def _with_next_steps(page: list[TimelineItem], user: Any) -> list[TimelineItem]:
    """Attach «→ … · 21.08» to every save that decided one.

    One query for the whole page, not one per line. The step is read from the
    `NextAction` rows the events point at rather than from the event payloads,
    for two reasons: the payload carries an anchor date and no precision, so an
    action recorded as *september 2026* would print as `01.09`; and the rows go
    through `visible_to`, so a step restricted below its Matter contributes
    nothing here either (AUTH-003, master specification 3.5).
    """
    from app.workflow.models import NextAction

    def action_of(item: TimelineItem) -> Any:
        return next(
            (
                event.object_id
                for event in item.events
                if event.event_type == ChangeEventType.NEXT_ACTION_SET and event.object_id
            ),
            None,
        )

    def completed_of(item: TimelineItem) -> Any:
        # Only where a completion was *folded* — a projected record's row. A
        # `Mida tegid?` save keeps its «märkis eelmise sammu tehtuks» clause on
        # its note's row exactly as before (docs/adr/0126 §4).
        if item.record is None:
            return None
        return next(
            (
                event.object_id
                for event in item.events
                if event.event_type == ChangeEventType.NEXT_ACTION_COMPLETED and event.object_id
            ),
            None,
        )

    wanted = {
        key for item in page for key in (action_of(item), completed_of(item)) if key is not None
    }
    if not wanted:
        return page

    actions = {
        action.pk: action for action in NextAction.objects.filter(pk__in=wanted).visible_to(user)
    }
    steps = {
        pk: TimelineNextStep(
            text=action.text,
            date_label=action.date_label,
            date_value=action.display_date if action.target_date else "",
            state=str(action.get_status_display()),
            state_key=str(action.status).lower(),
        )
        for pk, action in actions.items()
    }

    resolved = []
    for item in page:
        key = action_of(item)
        step = steps.get(key)
        if step is not None and _step_is_the_activity(item.record, actions[key]):
            step = None
        finished = actions.get(completed_of(item))
        changes: dict[str, Any] = {}
        if step is not None:
            changes["next_step"] = step
        if finished is not None:
            # The sentence alone. The step's planned day is not when it was
            # done, and printed under «Arvamus välja 25.9» it would read as a
            # second date for the same act (docs/adr/0126 §4).
            changes["completed_step"] = TimelineNextStep(
                text=finished.text, date_label="", date_value=""
            )
        resolved.append(replace(item, **changes) if changes else item)
    return resolved


def _step_is_the_activity(record: Any, action: Any) -> bool:
    """Whether a folded step is the row's own activity, marked as the next one.

    `+ Märge` makes its step from the activity itself — the same sentence on the
    same day, when the day is ahead and `Märgi järgmiseks tegevuseks` is ticked
    (docs/adr/0124). Folded as usual, the row would read its headline and then
    «→» the identical headline under it: one plan printed twice. So the pill is
    left off exactly while the two agree. A step written from separate boxes
    (older rows), or a `Märge` corrected since, differs from the row and keeps
    its pill, because then it says something the headline does not.
    """
    from app.matters.models import MatterProceduralDevelopment

    return (
        isinstance(record, MatterProceduralDevelopment)
        and (record.title or "").strip() == (action.text or "").strip()
        and record.occurred_on is not None
        and record.occurred_on == action.target_date
    )


def _owned_versions(matter: Matter) -> set[Any]:
    """Versions some record owns: linked to any record, or an opinion's sent file.

    The complement is what a closing's operation may take onto its «Teema
    suletud» row (`CLOSURE_FILES`): a closure's files are the only versions
    written in a closing's operation that no record owns. A note's file reads
    on the note; a `Koja arvamus`'s letter (`final_version`) and its further
    sent files (`SubmissionSentFile`, docs/adr/0144 §5) belong to the opinion,
    whatever stage the same save chose. Unscoped, like
    `_versions_shown_on_their_record`: it decides *where* a file reads and
    never *whether*, and it must not change with what the reader may see.
    One query.
    """
    from app.documents.links import DocumentLink
    from app.documents.models import DocumentVersion
    from app.submissions.models import SubmissionSentFile

    return set(
        DocumentVersion.objects.filter(document__matter=matter)
        .filter(
            models.Q(
                document_id__in=DocumentLink.objects.filter(document__matter=matter).values(
                    "document_id"
                )
            )
            | models.Q(
                pk__in=Submission.objects.filter(matter=matter, final_version__isnull=False).values(
                    "final_version_id"
                )
            )
            | models.Q(
                pk__in=SubmissionSentFile.objects.filter(submission__matter=matter).values(
                    "version_id"
                )
            )
        )
        .values_list("id", flat=True)
    )


def _versions_shown_on_their_record(matter: Matter, *, user: Any, day: date) -> set[Any]:
    """Evidence versions that read on a structured fact's own chronology row.

    **A file is not a chronology event.** Attaching two PDFs to a `Töövõit` is
    one act and takes one row — the win's — with the files under it. Without
    this, each of those uploads would *also* produce an
    `EVIDENCE_VERSION_ADDED` row of its own, because the operation it belongs
    to has no `Entry` for the projection to group it onto: two rows for one act,
    one of them a file with its own dot (brief §25).

    So a version whose document is explicitly linked to a record that is **not**
    an `Entry` is dropped from the event stream and rendered by
    :func:`_with_linked_files` on the row that record already draws. Entry links
    are deliberately left alone: a note's attachment has always read as a clause
    on the note's own row and still does.

    **A sent opinion's final text is the same case reached by a different
    column.** `Submission.final_version` is a foreign key rather than a
    `DocumentLink`, so the link query below cannot see it — and since
    docs/adr/0092 the send has a row of its own that renders those exact bytes,
    which made `+ Koja arvamus` draw «Arvamus välja» and a second «lisas
    dokumendi» line for one act. The sends are the ones the chronology draws —
    visible to this reader, historically sent, on or before ``day`` — asked of
    the whole Matter rather than of the rows read so far, because a page read
    from a day on must still know that an older send's file is not a row
    (docs/adr/0092 §5, ENG-125). One query, whatever the Matter holds.

    Unscoped on purpose — this decides *where* a file reads, never *whether*.
    Visibility is applied twice over, by `scope_change_events` on the event
    stream and by `DocumentLink.visible_to` and `Document.visible_to` on the
    files, and this can only ever remove a row.

    **A file taken off the Matter reads nowhere** (docs/adr/0120), so its
    upload line goes with it, in the same query: «lisas dokumendi» over a file
    that is no longer listed is the page pointing at something that is not
    there — ADR 0102's «the row leaves», for a document. `Kõik muudatused`
    keeps both the upload and the removal.
    """
    from app.documents.links import DocumentLink, _removable_target_fields
    from app.documents.models import DocumentVersion
    from app.submissions.models import SubmissionSentFile

    drawn_sends = (
        Submission.objects.filter(matter=matter)
        .visible_to(user)
        .historically_sent()
        .filter(sent_at__lt=start_of_local_day(day + timedelta(days=1)))
    )
    final_texts = drawn_sends.filter(final_version__isnull=False).values("final_version_id")
    # The further files of the same sends read on the same row (docs/adr/0144 §5).
    further_texts = SubmissionSentFile.objects.filter(
        submission__in=drawn_sends.values("pk")
    ).values("version_id")
    # A record taken off the file draws no row, so its file goes back to reading
    # on the line that says when it arrived (docs/adr/0102).
    on_the_file = models.Q()
    for target in _removable_target_fields():
        on_the_file &= models.Q(**{f"{target}__isnull": True}) | models.Q(
            **{f"{target}__removed_at__isnull": True}
        )
    linked = DocumentLink.objects.filter(
        on_the_file, document__matter=matter, entry__isnull=True
    ).values("document_id")
    return set(
        DocumentVersion.objects.filter(
            models.Q(document_id__in=linked)
            | models.Q(pk__in=final_texts)
            | models.Q(pk__in=further_texts)
            | models.Q(document__matter=matter, document__removed_at__isnull=False)
        ).values_list("id", flat=True)
    )


def _with_linked_files(page: list[TimelineItem], user: Any) -> list[TimelineItem]:
    """Attach the files explicitly associated with each row's own record.

    One query for the whole page, like ``_with_files`` and ``_with_next_steps``,
    and read through ``DocumentLink.visible_to`` — which is the *conjunction* of
    the document's visibility and the record's, so neither end can be repeated
    to somebody who may not see it (app/documents/links.py).

    **This adds no rows and no dots.** A file lands under the line its record
    already draws, using the existing compact document-link language, and the
    chronology count is unchanged. The Documents tab continues to list the
    document normally as well (brief §25).

    Deduplicated against whatever ``_with_files`` already attached from the
    evidence events: a note's attachment is both an event on the note's
    operation and a link to the note, and printing it twice under one line is
    the defect that would look like a double upload. The same document under a
    newer version is one file too: the row then lists its current version, in the
    old one's place. A sent opinion's own letter is never replaced: that row
    states the exact bytes that went out.
    """
    from app.documents.links import DocumentLink
    from app.documents.services import LINK_FIELD_BY_MODEL

    keyed: list[tuple[int, str, Any]] = []
    wanted: dict[str, set[Any]] = {}
    for index, item in enumerate(page):
        record = item.entry if item.entry is not None else item.record
        if record is None:
            continue
        field = LINK_FIELD_BY_MODEL.get(type(record)._meta.label)
        if field is None:
            continue
        wanted.setdefault(field, set()).add(record.pk)
        keyed.append((index, field, record.pk))
    if not keyed:
        return page

    condition = models.Q()
    for field, keys in wanted.items():
        condition |= models.Q(**{f"{field}__in": keys})

    found: dict[tuple[str, Any], list[ChronologyFile]] = {}
    for link in (
        DocumentLink.objects.filter(condition)
        .visible_to(user)
        .select_related("document", "document__current_version")
        .order_by("created_at", "pk")
    ):
        version = link.document.current_version
        field = link.target_field
        if version is None or not field:
            continue
        found.setdefault((field, getattr(link, f"{field}_id")), []).append(
            ChronologyFile.of_version(
                version,
                detail=_file_size(version),
                # A link to a sent opinion is one of its working documents, and
                # never the letter: that is `final_version`, which `_with_files`
                # attached above (docs/adr/0129 §5, §8).
                kind=OPINION_WORKING_FILE if field == "submission" else "",
            )
        )
    if not found:
        return page

    linked = {index: found.get((field, key), []) for index, field, key in keyed}
    resolved = []
    for index, item in enumerate(page):
        # `info_url` is the document's own address, so it names the document.
        current = {file.info_url: file for file in linked.get(index, []) if file.info_url}
        files = [
            file if file.kind == OPINION_SENT_FILE else current.get(file.info_url, file)
            for file in item.files
        ]
        shown = {file.url for file in files}
        files += [file for file in linked.get(index, []) if file.url not in shown]
        resolved.append(replace(item, files=tuple(files)) if files else item)
    return resolved


@dataclass(frozen=True)
class RoundPosition:
    """One answer a round received, as its row lists it."""

    who: str
    display_date: str
    provenance: str
    #: What the answer said, read on the round's own row exactly where the
    #: round's `Saadud tagasiside` reads — so an answer reads in the same place
    #: whichever form stored it (docs/adr/0167 §3).
    summary: str = ""


def attach_round_positions(engagements: list[Any], user: Any) -> None:
    """Hang on each round the positions linked to it that this reader may see.

    **One query for every round on the page**, never one per row. Only
    positions this reader may see are listed or counted, so a restricted answer
    changes neither the list nor its number (AUTH-003). The round's own
    `response_count` stays the only «vastajaid» figure: linked positions are
    what the file holds, not how many replied (historical regression, UX-006).
    """
    if not engagements:
        return
    by_round: dict[Any, list[RoundPosition]] = {engagement.pk: [] for engagement in engagements}
    positions = (
        MatterExternalPosition.objects.visible_to(user)
        .filter(engagement__in=list(by_round))
        .select_related("organisation")
        .order_by("stated_on", "created_at")
    )
    for position in positions:
        who = position.organisation.name if position.organisation_id else position.source_label
        by_round[position.engagement_id].append(
            RoundPosition(
                who=who or "—",
                display_date=(
                    format_at_precision(position.stated_on, position.stated_on_precision)
                    if position.stated_on
                    else EXTERNAL_POSITION_DATE_UNKNOWN
                ),
                provenance=position.get_provenance_display(),
                summary=position.summary,
            )
        )
    for engagement in engagements:
        engagement.round_positions = by_round[engagement.pk]
