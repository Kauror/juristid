from __future__ import annotations

from django.db import models


class RecordMode(models.TextChoices):
    """One Matter model covers both current work and the register archive.

    There is deliberately no second `LegacyRegisterRecord` business model
    (master specification 11.5, 19.4).
    """

    FULL = "FULL", "Täielik"
    ARCHIVE = "ARCHIVE", "Arhiiv"


class MatterOrigin(models.TextChoices):
    NATIVE = "NATIVE", "Loodud süsteemis"
    LEGACY_IMPORT = "LEGACY_IMPORT", "Imporditud registrist"
    # A Matter that exists only because somebody kept a OneNote page about it.
    # Separate from LEGACY_IMPORT because it has no Excel row behind it: it has
    # no register reference, no reviewed year contract and no row number, and
    # claiming register provenance it does not have would make the archive look
    # more authoritative than it is (Stage-2D brief 15).
    LEGACY_ONENOTE = "LEGACY_ONENOTE", "Imporditud OneNote'ist"
    PROMOTED_LEGACY = "PROMOTED_LEGACY", "Arhiivist aktiveeritud"
    OTHER = "OTHER", "Muu"


#: The import record that marks a closed archive Teema made from a OneNote page
#: no register Teema has (docs/adr/0285): the ``pilot`` name of its
#: `EvidencePilotRecord` rows. The origin alone does not say it — the historical
#: importer's OneNote-only Teemad share `LEGACY_ONENOTE` and stay counted.
ONENOTE_ARCHIVE_IMPORT = "onenote-archive"


#: Origins whose ``reporting_year`` may be read as a *reporting* year.
#:
#: ``LEGACY_ONENOTE`` is deliberately absent. The historical importer fills a
#: OneNote-only Matter's ``reporting_year`` from the page's own
#: ``source_created_at``, which is the right thing for it to do — it is the only
#: date that page has. It is not a reporting year: nobody filed that matter
#: under it, and a page edited in 2021 about a 2018 draft would be reported as
#: 2021 work. So a Matter-by-year statistic places those in *Teadmata aasta*,
#: and the page timestamps are analysed separately as source history
#: (master specification 19.4, Stage-2E brief 14, 15).
REGISTER_YEAR_ORIGINS: tuple[str, ...] = (
    MatterOrigin.NATIVE.value,
    MatterOrigin.LEGACY_IMPORT.value,
    MatterOrigin.PROMOTED_LEGACY.value,
    MatterOrigin.OTHER.value,
)


class StageEpisodeOrigin(models.TextChoices):
    """How Juristid came to know one `Hetkeseis` period, and so what its start means.

    Only ``RECORDED`` has a start: Juristid itself recorded the transition that
    began it, at ``started_at``. The other two are periods Juristid *found* —
    a stage a Matter already held when episodes were introduced, and a stage an
    importer wrote — and the moment that stage really began is not known, so
    none is stored (docs/adr/0131 §3). A date is never invented to fill it.
    """

    RECORDED = "RECORDED", "Salvestatud üleminek"
    CARRIED_OVER = "CARRIED_OVER", "Varasem hetkeseis, algus teadmata"
    IMPORTED = "IMPORTED", "Imporditud hetkeseis, algus teadmata"


class DataQualityTier(models.TextChoices):
    """How much of this record has been verified (master specification 19.6)."""

    TIER_1_VERIFIED_ACTIVE = "TIER_1", "1 — üleminekul kinnitatud aktiivne"
    TIER_2_RICH_HISTORY = "TIER_2", "2 — hiljutine sisukas ajalugu"
    TIER_3_REGISTER_ARCHIVE = "TIER_3", "3 — vanem registriarhiiv"
    TIER_4_UNVERIFIED = "TIER_4", "4 — sidumata või kontrollimata"


class TagAssignmentSource(models.TextChoices):
    MANUAL = "MANUAL", "Käsitsi"
    IMPORTED = "IMPORTED", "Imporditud"
    APPROVED_RULE = "APPROVED_RULE", "Kinnitatud reegel"


class MatterDataClass(models.TextChoices):
    """Real business data, or data made while developing Juristid.

    Deliberately its own dimension rather than a reuse of something nearby.

    - It is not ``record_mode``: an archive row is real history.
    - It is not ``origin``: a Matter created in the system is normally real work.
    - It is not ``DataQualityTier``: an unverified register row is real data
      somebody has not checked yet, which is the opposite of a record that was
      never about anything.
    - It is not a ``Tag`` or a ``PolicyArea``: those are business vocabulary a
      lawyer curates, and a taxonomy entry called TEST would appear in the
      chooser, in statistics and in the tag cloud.
    - It is not an environment flag: a development record and a real one can sit
      in the same database at the same time, which is precisely the situation
      that needs naming.

    Testness is a property of the record's own identity, so it is stored on the
    record (Agent-C brief 0, 8).
    """

    REAL = "REAL", "Pärisandmed"
    TEST = "TEST", "Testandmed"


class EngagementKind(models.TextChoices):
    """How Koda asked members and stakeholders for input on a Matter.

    **Channels, not vendors.** ``SendSmaily``, ``Alchemer`` and ``koda.ee`` are
    the tools the department happens to use this year; a stored value naming one
    of them would become wrong the day a contract changes, and every historical
    row would then describe a service nobody recognises. The channel — was this
    a public call, a mailing, a questionnaire — survives that. Which concrete
    service was used is answered by the title and the link, where a person can
    read it and correct it (Agent-F brief 9).

    ``MEETING`` was deliberately absent until the approved Teema target asked for
    it by name. The old reasoning — a meeting is authored chronology, `Entry`
    already records it with a date, an author and a body, and a second home for
    the fact would guarantee two records that disagree — held while `Kaasamine`
    was a standing section filled in separately from the composer (brief 10).
    The target folds both into one save: `+ Kaasamine` offers `Koosolek` beside
    `Küsitlus` and `Kirjade voor`, and one `Salvesta` writes whichever was
    chosen, in the same transaction as the note describing it. A meeting
    recorded through that panel is the engagement, not a copy of one
    (docs/adr/0074).

    ``WEB_CALL`` is not offered by the composer and is not retired either: rows
    carrying it are historical fact, they still read, they still filter and they
    still edit. A value the write surface stopped offering is not a value the
    database stopped accepting.
    """

    WEB_CALL = "WEB_CALL", "Kaasamiskutse veebis"
    #: **`Kirjade voor` is the one name this value has.**
    #:
    #: It used to have three. The enum said «E-kiri või kampaania», the chips
    #: `+ Kaasamine` offers said «Kirjade voor», and `EngagementForm` said
    #: «Otsepostitus» — so a person chose a mailing by one word and read it back
    #: under another, on a page that had never shown them the first. The stored
    #: value is unchanged and no row is rewritten; what moved is the label, to
    #: the one word the department actually uses (post-QA R2-06).
    EMAIL_CAMPAIGN = "EMAIL_CAMPAIGN", "Kirjade voor"
    SURVEY = "SURVEY", "Küsitlus"
    MEETING = "MEETING", "Koosolek"
    OTHER = "OTHER", "Muu"


class WebsiteOverviewKind(models.TextChoices):
    """Which of the two publications one `Ülevaade / uudis` record is.

    An **Ülevaade** is Koda's own `Hetkel käsil` overview — part of the
    consultation workflow, the page a `Kaasamine` points members at. An
    **Uudis** is a news item, and is not. Stored on the record (docs/adr/0142
    §C, owner's round 2026-10-07), set from the address where koda.ee's own path
    says which it is (`app.matters.publication_kind`) and asked otherwise. Empty
    on a row recorded before the column existed: those read their kind from the
    address where it is known, and stay «Ülevaade / uudis» where it is not.
    """

    OVERVIEW = "OVERVIEW", "Ülevaade"
    NEWS = "NEWS", "Uudis"


class WebsiteOverviewStatus(models.TextChoices):
    """Where one `Ülevaade / uudis` stands.

    Three states and no fourth. A lawyer decides that a Matter deserves a
    write-up — an overview on the Chamber's own site, or a news item somewhere
    else — somebody publishes it, and the address goes on the file; or the plan
    is dropped and that is part of the file too (docs/adr/0081, docs/adr/0085).

    **The states do not encode which of the two it is**, because the record does
    not: one publication activity, told apart by its address rather than by a
    type nobody could correct (docs/adr/0085 §1).

    ``PLANNED`` carries no address and no date, because neither exists yet:
    the whole point of the record is to hold the intention before there is
    anything to link to. ``PUBLISHED`` carries an address, and nothing else may;
    it carries the publication *date* when somebody knows it, and leaves it
    unknown when nobody does — a page is published because it is up, not because
    its day was written down (docs/adr/0089 §8). ``CANCELLED`` is what a plan
    that was dropped becomes, and it is terminal — an overview that was
    published cannot be un-published, and a cancelled one is not re-planned but
    recorded again.
    """

    PLANNED = "PLANNED", "Plaanis"
    PUBLISHED = "PUBLISHED", "Avaldatud"
    CANCELLED = "CANCELLED", "Tühistatud"


class ExternalPositionProvenance(models.TextChoices):
    """How a `Väline seisukoht` reached this file — the two the lawyer means.

    The first lawyer test asked for one distinction this record could not make:
    somebody gave feedback **to Koda**, or Koda **found** somebody else's
    position somewhere. Both are another organisation's stated view on the
    Matter, both carry the same source rule, the same date semantics and the
    same visibility — and a colleague reading the chronology needs to know which
    of the two a row is, because «a member company answered our consultation»
    and «the ministry published its position» are different professional facts
    (lawyer feedback 12, docs/adr/0091 §3).

    **Structured, never inferred.** The distinction is this column and nothing
    else: not whether a `Kaasamine` is linked, not whether an `Organisation` was
    named, not whether a URL was supplied and not whether a file was uploaded. A
    ministry may answer a consultation Koda ran, and a member company's position
    may be found on its own website; every combination of the other columns
    occurs under both values, so every inference from them is wrong for some
    real record.

    ``LEGACY`` is what the rows written before the question existed say, and it
    is the honest answer for them. The 2026-09-16 corpus was recorded through
    one panel that asked nothing about provenance, so the two things a
    backfill could have read — a linked `Kaasamine`, or the organisation being
    a member rather than a ministry — are exactly the inferences above. An
    unknown provenance is better than a manufactured one (docs/adr/0091 §3.4).
    """

    #: `Meile saadetud tagasiside` — somebody gave this to Koda.
    #:
    #: A member company's e-mail, an association's written answer, a
    #: consultation response, the summary of a survey of 234 industrial
    #: companies. The one value for which :attr:`MatterExternalPosition.source_label`
    #: exists and for which the organisation may be absent: an aggregate answer
    #: has no single author, and forcing one would mean inventing an
    #: organisation called «234 ettevõtet» (docs/adr/0091 §3.3).
    RECEIVED = "RECEIVED", "Meile saadetud tagasiside"
    #: `Teiste arvamus` — Koda recorded somebody else's position from elsewhere.
    #:
    #: A ministry's opinion, another business organisation's position paper, a
    #: submission found in EIS, a public statement. The organisation is required
    #: here, because a discovered position with no author is hearsay on a
    #: professional file.
    DISCOVERED = "DISCOVERED", "Teiste arvamus"
    #: Recorded before the distinction existed, and never guessed at afterwards.
    LEGACY = "LEGACY", "Täpsustamata"


#: The two values a person may choose, in the order `Lisa teemale` offers them.
#:
#: `LEGACY` is deliberately absent: it is what history says, not an answer
#: anybody may give. A crafted POST naming it is refused by the field's own
#: vocabulary rather than by the panel not having drawn the chip
#: (docs/adr/0091 §3.4).
SELECTABLE_EXTERNAL_POSITION_PROVENANCE: tuple[str, ...] = (
    ExternalPositionProvenance.RECEIVED.value,
    ExternalPositionProvenance.DISCOVERED.value,
)


class ProceduralLinkKind(models.TextChoices):
    """`Menetluse link` — which official source this address points at.

    Five values, chosen because they are the five places an Estonian policy
    lawyer actually looks up a proceeding: the government's draft-legislation
    system, a ministry's own document register, the EU side of a file, the
    Riigikogu's proceeding pages, and everything else.

    **This is the lawyer's own statement, not a claim proved from the address.**
    Nothing infers the kind from the hostname and nothing verifies it: a
    ministry runs several document registers, an EU file is read on EUR-Lex one
    month and on a Commission consultation page the next, and a register that
    moves domain would silently reclassify every row stored under a host rule.
    The kind says *what the lawyer was pointing at*, which is the fact a
    colleague opening the file needs, and it is corrected like any other
    recorded fact (docs/adr/0089 §2).

    ``OTHER`` is a real answer rather than a gap. A proceeding lives wherever it
    lives, and refusing the sixth kind of source would mean refusing to record
    where a file actually is — the mistake docs/adr/0084 §3 and docs/adr/0085 §2
    both name about allow-lists, in the shape a vocabulary takes.
    """

    EIS = "EIS", "EIS"
    MINISTRY_REGISTER = "MINISTRY_REGISTER", "Ministeeriumi dokumendiregister"
    EU_PROCEDURE = "EU_PROCEDURE", "ELi menetlus"
    RIIGIKOGU = "RIIGIKOGU", "Riigikogu"
    OTHER = "OTHER", "Muu menetluslink"


class ResponseDeadlineOutcome(models.TextChoices):
    """How an `Arvamuse tähtaeg` stopped being the current one.

    A `Matter` holds one current response deadline (`Matter.response_deadline`).
    When it stops being current, what happened to it is kept as a fact
    (`MatterResponseDeadline`), so a later request never erases an earlier one
    and a finished one never reads as open work.

    * ``ANSWERED`` — Koda answered it: with a sent `Koja arvamus` named by the
      person, or with an explanation where nothing was sent through Juristid.
      It creates no `Submission`; without one it is still a sent opinion in the
      one reader (`reporting.opinions` source 2, dated on the ending day;
      docs/adr/0214 §2–3, amending ADR 0213 §10).
    * ``NOT_ANSWERING`` — a decision not to answer.
    * ``SUPERSEDED`` — a new request replaced it while it was still unanswered.
    * ``MOVED`` — the same request's deadline changed; the request goes on.
    * ``CANCELLED`` — the deadline was withdrawn or removed.
    * ``CLOSED`` — the Matter was closed with it, and the person reopening the
      file did not carry it forward. Closing is not answering.
    """

    ANSWERED = "ANSWERED", "Vastatud"
    NOT_ANSWERING = "NOT_ANSWERING", "Otsustati mitte vastata"
    SUPERSEDED = "SUPERSEDED", "Asendatud uue küsimisega"
    MOVED = "MOVED", "Tähtaeg muudetud"
    CANCELLED = "CANCELLED", "Tühistatud"
    CLOSED = "CLOSED", "Lõppes teema sulgemisega"


class ResponseAnswerKind(models.TextChoices):
    """How Koda answered a request it ended «Vastatud» without a document.

    Asked, with the day, when a person ends a request as answered without naming
    a sent `Koja arvamus` (owner decision J-05 / audit FUNB-01, 30.11.2026;
    docs/adr/0214 amendment r104). Only a **written** answer is a sent opinion,
    counted on the day it went (`MatterResponseDeadline.answered_on`); an
    **oral** one — a meeting, a call, a hearing — is the request's ending and
    stays in the Teema's history, never an opinion.

    Empty (``""``) on every row written before the question existed, and on an
    ending no person made (the synchronisation, an importer): those keep the
    rule they were written under (source 2, the ending day).
    """

    WRITTEN = "WRITTEN", "Kirjalikult (e-kiri, EIS vm)"
    ORAL = "ORAL", "Suuliselt (koosolekul, telefonis vm)"


class ResponseDeadlineChange(models.TextChoices):
    """What a new date in `Arvamuse tähtaeg` means, when one is already set.

    Asked of the person, never inferred: a later date can be an extension of the
    same request or a new request that replaces it, and only the second ends the
    first one — with an outcome somebody chose.
    """

    MOVED = "MOVED", "Sama küsimise tähtaeg muutus"
    REPLACED = "REPLACED", "Uus arvamuse küsimine"
