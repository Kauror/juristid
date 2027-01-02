"""The canonical Matter (`Teema`).

One model carries both current operational work and the historical register.
`record_mode` distinguishes them; provenance and data-quality metadata say how
much of an imported row has been verified. Modern fields are nullable precisely
so that archive rows never have to invent a stage, an owner or a date
(master specification 11.2, 19.4).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date
from typing import Any, cast

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.utils import timezone
from django.utils.functional import cached_property

from app.core.authorization import apply as apply_scope
from app.core.authorization import child_visibility_q, matter_visibility_q, scope_for_user
from app.core.dates import format_estonian_date
from app.core.derived_visibility import external_position_visibility_q
from app.core.enums import Visibility
from app.core.models import (
    AppendOnlyModel,
    BaseModel,
    RemovableQuerySet,
    RemovableRecord,
    VisibilityInheritingModel,
)
from app.core.web_addresses import display_host
from app.matters.entry_enums import EntryKind
from app.matters.enums import (
    ONENOTE_ARCHIVE_IMPORT,
    DataQualityTier,
    EngagementKind,
    ExternalPositionProvenance,
    MatterDataClass,
    MatterOrigin,
    ProceduralLinkKind,
    RecordMode,
    ResponseAnswerKind,
    ResponseDeadlineOutcome,
    StageEpisodeOrigin,
    TagAssignmentSource,
    WebsiteOverviewKind,
    WebsiteOverviewStatus,
)
from app.matters.process_phases import PHASE_KEYS
from app.workflow.dates import format_at_precision, is_approximate
from app.workflow.enums import DatePrecision, Disposition, Track, closure_reason_label


class MatterQuerySet(models.QuerySet):
    def visible_to(self, user: object | None) -> MatterQuerySet:
        """The only supported entry point for reading Matters."""
        return apply_scope(self, matter_visibility_q(scope_for_user(user)))

    def full_records(self) -> MatterQuerySet:
        return self.filter(record_mode=RecordMode.FULL)

    def real_data(self) -> MatterQuerySet:
        """Business data. **Every statistic starts here** (Agent-C brief 28, 63).

        A production or business figure that counts development records is
        wrong in the way that is hardest to notice: nothing on the screen looks
        broken, the number is simply too big. So a reporting population says
        `.real_data()` explicitly rather than relying on a development database
        happening to be clean.

        Deliberately *not* folded into `visible_to`. Visibility answers "may
        this reader see it" and data class answers "is it about anything";
        collapsing them would mean a developer could not open the TEST Matter
        they had just created, and would make authorization depend on a field
        that has nothing to do with authorization (brief 13, 14).
        """
        return self.filter(data_class=MatterDataClass.REAL)

    def test_data(self) -> MatterQuerySet:
        """Records made while developing or testing the system."""
        return self.filter(data_class=MatterDataClass.TEST)

    def other_work(self) -> MatterQuerySet:
        """The «Muud tööd» pages (docs/adr/0290). `Matter.objects` has none."""
        return self.filter(is_other_work=True)

    def made_from_onenote_page(self) -> MatterQuerySet:
        """Every Teema the archive import made from a OneNote page, whatever became of it.

        Marked by their own import record, not by the origin alone: older
        OneNote-only Teemad share the origin and are ordinary archive rows
        (docs/adr/0285). The Lovable replacement and inventory and the import's
        undo ask this; a list or a count asks `without_onenote_archive`.
        """
        return self.filter(pk__in=_made_from_onenote_page_ids())

    def onenote_archive(self) -> MatterQuerySet:
        """Those of them nobody has ever reopened: still archive records.

        «Ava uuesti» makes one a full record for good, so it is an ordinary Teema
        while open and when closed again.
        """
        return self.filter(pk__in=_onenote_archive_ids())

    def without_onenote_archive(self) -> MatterQuerySet:
        """Every figure, suggestion, work surface and nightly job: without those Teemad.

        The Teemad table, search and the address have them (docs/adr/0285). Named by
        each surface, never folded into the default manager: search, the Teema
        page, permissions, integrity checks and deletion must still see them.
        """
        return self.exclude(pk__in=_onenote_archive_ids())


def tell_onenote_pages(matters: Iterable[Matter]) -> None:
    """Answer `is_made_from_onenote_page` for a whole page of rows in one query.

    The property asks per Teema, and only of a OneNote origin; a table of them
    would pay a query a row.
    """
    rows = [matter for matter in matters if matter.origin == MatterOrigin.LEGACY_ONENOTE]
    if not rows:
        return
    made = set(
        _made_from_onenote_page_ids()
        .filter(pk__in=[matter.pk for matter in rows])
        .values_list("pk", flat=True)
    )
    for matter in rows:
        matter.__dict__["is_made_from_onenote_page"] = matter.pk in made


def _onenote_archive_ids() -> models.QuerySet[Any]:
    return _made_from_onenote_page_ids().filter(record_mode=RecordMode.ARCHIVE)


def _made_from_onenote_page_ids() -> models.QuerySet[Any]:
    """One uncorrelated subquery, so excluding them costs a hash probe per row."""
    return (
        Matter.all_objects.filter(
            origin=MatterOrigin.LEGACY_ONENOTE,
            evidence_pilot_records__pilot=ONENOTE_ARCHIVE_IMPORT,
            evidence_pilot_records__record_kind="MATTER",
        )
        .order_by()
        .values("pk")
    )


class MatterManager(models.Manager.from_queryset(MatterQuerySet)):  # type: ignore[misc]
    """The default manager, and it does not hand out deleted Matters.

    `Kustuta teema` removes every owned business row the database permits and
    leaves the `Matter` row itself behind as a tombstone, because
    `audit.ChangeEvent.matter` is `PROTECT` onto an append-only table: the audit
    rows can be neither deleted nor detached, so the row they point at cannot go
    (docs/adr/0096 §4, app/matters/deletion.py).

    A tombstone that any ordinary query could still return would be worse than
    no deletion at all, so the exclusion lives *here* rather than in the
    selectors. There are several hundred `Matter.objects...` call sites across
    reporting, search, the register, work items and the archive, and a design
    that asked each of them to remember `.exclude(deleted_at__isnull=False)`
    would be one forgotten call away from showing a deleted Teema on a
    dashboard. Excluding in the manager makes every one of them fail closed by
    construction, including the ones nobody has written yet — which is the
    property the brief asks for and the one a soft-delete flag normally fails to
    give.

    `Matter.all_objects` is the unfiltered manager, and the deletion machinery
    is what it exists for: locking the row being deleted, and the integrity
    commands that have to be able to see a tombstone in order to assert that it
    holds nothing.

    Django uses `_base_manager` — not this one — to follow a forward foreign key,
    so `ChangeEvent.matter` still resolves for the audit trail. Reverse
    accessors (`organisation.matters`) use the default manager and therefore
    close as well.

    **Nor a «Muud tööd» page** (docs/adr/0290): work that is not a Teema shares this
    table for its files, search and permissions, and must be in no list, count or nightly
    job. Closed here for the reason a tombstone is; the few places that do want such a
    page ask `Matter.with_other_work`.
    """

    def get_queryset(self) -> MatterQuerySet:
        return cast(
            MatterQuerySet,
            super().get_queryset().filter(deleted_at__isnull=True, is_other_work=False),
        )


class AnyWorkManager(models.Manager.from_queryset(MatterQuerySet)):  # type: ignore[misc]
    """Live Teemad and live «Muud tööd» pages both (docs/adr/0290)."""

    def get_queryset(self) -> MatterQuerySet:
        return cast(MatterQuerySet, super().get_queryset().filter(deleted_at__isnull=True))


class MatterReferenceSequence(models.Model):
    """Per-year counter behind the familiar ``YYYY_N`` human reference.

    Allocation goes through ``app.matters.matter_create_services.allocate_matter_reference``,
    which takes a row lock, so the numbering rule can change in one place if the
    department head decides differently (open decision, specification 28).
    """

    year = models.PositiveSmallIntegerField(primary_key=True, verbose_name="aasta")
    last_number = models.PositiveIntegerField(default=0, verbose_name="viimane number")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "viitenumbrite jada"
        verbose_name_plural = "viitenumbrite jadad"
        ordering = ["-year"]

    def __str__(self) -> str:
        return f"{self.year}: {self.last_number}"


class NativeMatterReferenceSequence(models.Model):
    """Per-year counter behind Juristid's own ``J-YYYY-NNN`` reference (docs/adr/0241).

    While Lovable numbers the register, a Teema created here takes its number
    from this sequence and never from `MatterReferenceSequence`, which holds
    Lovable's ``YYYY_N`` and is pushed forward by every number Lovable gives
    (`reserve_matter_reference`). Two counters, two namespaces: a native
    creation cannot take, advance or block Lovable's next number
    (owner's decision of 2026-11-30). Allocated by
    ``app.matters.matter_create_services.allocate_native_reference`` under a row lock.
    """

    year = models.PositiveSmallIntegerField(primary_key=True, verbose_name="aasta")
    last_number = models.PositiveIntegerField(default=0, verbose_name="viimane number")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Juristide viitenumbrite jada"
        verbose_name_plural = "Juristide viitenumbrite jadad"
        ordering = ["-year"]

    def __str__(self) -> str:
        return f"J-{self.year}: {self.last_number}"


#: Juristid's own reference, as it is written: «J-2026-001» (docs/adr/0241).
NATIVE_REFERENCE_PREFIX = "J"
#: How a native reference is read back: ``J-2026-001``, ``J-2026-1``,
#: ``j 2026 1``, ``J_2026_001``, ``J2026-001``. The leading ``J`` is required —
#: without it the words are Lovable's ``YYYY_N`` and mean another record.
_NATIVE_REFERENCE = re.compile(r"^[Jj][-_ ]?(\d{4})[-_ /](\d{1,9})$")


#: ``2026-184`` and ``2026 184``: a year, then a number that is not a year itself.
_LOOSE_REFERENCE = re.compile(r"^(?:19|20)\d\d[- ](?!(?:19|20)\d\d$)0*[1-9]\d*$", re.ASCII)


def native_reference_label(year: int, number: int) -> str:
    """«J-2026-001»: the prefix, the year and the number to three digits.

    Distinct from ``YYYY_N`` at a glance and to every reader of it — hyphens,
    not an underscore, and a letter first, so neither `Matter.parse_reference`
    nor Lovable's ``YYYY_N`` pattern can read it as a Lovable number.
    """
    return f"{NATIVE_REFERENCE_PREFIX}-{year}-{number:03d}"


class Matter(BaseModel):
    # -- human identity ----------------------------------------------------
    reference_year = models.PositiveSmallIntegerField(
        null=True, blank=True, db_index=True, verbose_name="viite aasta"
    )
    reference_number = models.PositiveIntegerField(
        null=True, blank=True, verbose_name="viite number"
    )
    #: **Juristid's own namespace** (docs/adr/0241, owner's decision of
    #: 2026-11-30). A Teema created here while Lovable numbers the register
    #: carries its reference in these two columns — shown «J-2026-001» — and
    #: none in ``reference_year``/``reference_number``, which stay Lovable's
    #: ``YYYY_N`` (and the register's before it). Kept in separate columns on
    #: purpose: every reader of Lovable's identity (the night's
    #: ``REFERENCE_TAKEN``, the identity map, the parity oracle, OneNote and
    #: Postipoiss matching) reads the ``YYYY_N`` pair and cannot mistake a native
    #: Teema for a Lovable one, and code that knows nothing of this namespace
    #: (the r101 rollback) sees a Teema without a ``YYYY_N`` reference.
    native_reference_year = models.PositiveSmallIntegerField(
        null=True, blank=True, verbose_name="Juristide viite aasta"
    )
    native_reference_number = models.PositiveIntegerField(
        null=True, blank=True, verbose_name="Juristide viite number"
    )

    title = models.TextField(verbose_name="pealkiri")
    alternate_titles = ArrayField(
        models.TextField(),
        default=list,
        blank=True,
        verbose_name="muud pealkirjad",
        help_text="Varasemad või allikapõhised pealkirjad, mis peavad jääma otsitavaks.",
    )
    #: «Tuntud ka kui» — the names people actually call this Teema by («automaks»
    #: for «Mootorsõidukimaksu seaduse eelnõu»). Distinct from
    #: ``alternate_titles``, which holds earlier or source-given *titles* and has
    #: no editor: these are popular names, normally filled by an AI data step
    #: (`import_teema_aliases`) and corrected by a person on `Muuda teemat`.
    #: Searched like the title (`app.search.indexing._title_text_for`).
    #:
    #: Normalised by `app.matters.aliases.normalize_aliases` on every write: at
    #: most ``MAX_ALIASES`` names of at most ``ALIAS_MAX_LENGTH`` characters.
    aliases = ArrayField(
        models.CharField(max_length=80),
        default=list,
        db_default=models.Value([], output_field=ArrayField(models.CharField(max_length=80))),
        blank=True,
        verbose_name="tuntud ka kui",
    )

    # -- record character --------------------------------------------------
    record_mode = models.CharField(
        max_length=16,
        choices=RecordMode.choices,
        default=RecordMode.FULL,
        db_index=True,
        verbose_name="kirje liik",
    )
    origin = models.CharField(
        max_length=32,
        choices=MatterOrigin.choices,
        default=MatterOrigin.NATIVE,
        db_index=True,
        verbose_name="päritolu",
    )
    data_quality_tier = models.CharField(
        max_length=16,
        choices=DataQualityTier.choices,
        blank=True,
        default="",
        verbose_name="andmekvaliteedi tase",
    )
    #: Real business data, or something made while developing the system.
    #:
    #: Indexed because every reporting population filters on it, and because
    #: the maintenance planner's first query is "which Matters are TEST".
    data_class = models.CharField(
        max_length=16,
        choices=MatterDataClass.choices,
        default=MatterDataClass.REAL,
        db_index=True,
        verbose_name="andmeklass",
        help_text="Testandmed on arenduseks loodud kirjed; need ei kuulu päris aruandlusse.",
    )
    policy_area_other = models.CharField(
        max_length=400,
        blank=True,
        verbose_name="muu valdkond",
        help_text=(
            "Vabatekst, kui ükski loetletud valdkond ei sobi. Ei ole taksonoomia: "
            "siit ei teki uut valdkonda ega silti, ja statistika ei loe seda "
            "kanoonilise valdkonna hulka."
        ),
    )
    source_era = models.CharField(
        max_length=32,
        blank=True,
        verbose_name="allika periood",
        help_text="Töövihiku ajastu, mille reeglite järgi see kirje imporditi.",
    )
    reporting_year = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="aruandlusaasta",
        help_text="Püsiv aruandlusidentiteet, mis ei muutu, kui teema aastaid kestab.",
    )

    # -- institutions ------------------------------------------------------
    # KELLELT and KELLELE are different facts and are never unified.
    #
    # The sender side is 0..N; the addressee side stays 0..1. That asymmetry is
    # the domain's, not an oversight: a draft law reaches Koda from a ministry
    # *and* an association at once often enough that the single column was being
    # worked around, while an answer Koda sends goes to one body.
    #
    # There is deliberately no singular `source_organisation` accessor and no
    # notion of a primary sender. A compatibility property returning `.first()`
    # would let every one-sender assumption in the codebase survive unnoticed
    # and read as correct (Agent-E brief 8).
    source_organisations = models.ManyToManyField(
        "organisations.Organisation",
        through="matters.MatterSourceOrganisation",
        blank=True,
        related_name="matters_as_sources",
        verbose_name="algatajad või saatjad",
    )
    addressee_organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="matters_as_addressee",
        verbose_name="adressaat",
    )

    # -- people ------------------------------------------------------------
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="owned_matters",
        verbose_name="vastutaja",
    )
    # A name, never a user (owner decision 14.11.2026): Lovable's owner of a
    # synchronised Teema who has no assignable Juristid account — a lawyer who
    # has left the Chamber. Written only by the Lovable synchronisation
    # (`set_former_owner_name`), shown muted beside «Vastutaja» and searchable;
    # never presented as the current owner and never edited by a person.
    former_owner_name = models.CharField(
        max_length=255,
        blank=True,
        default="",
        db_default="",
        verbose_name="Endine vastutaja",
        help_text="Lovable'is nimetatud vastutaja, kellel pole Juristides kasutajat.",
    )
    collaborators = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="collaborating_matters",
        verbose_name="kaastöötajad",
    )

    # -- classification ----------------------------------------------------
    track = models.CharField(
        max_length=32,
        choices=Track.choices,
        blank=True,
        default="",
        verbose_name="menetlusliik",
    )
    policy_areas = models.ManyToManyField(
        "taxonomy.PolicyArea",
        blank=True,
        related_name="matters",
        verbose_name="valdkonnad",
    )
    #: `Õigusakt` — what kind of legal or source instrument this Matter concerns.
    #:
    #: **Not `track`.** `Menetlusliik` says what kind of *procedure* a file
    #: belongs to; this says what kind of *instrument* it is about, and the two
    #: are answered independently: `ELi õiguse ülevõtmine` about a `Seadus` and
    #: `ELi algatus` about an `EL määrus` are both ordinary combinations. Neither
    #: value can be derived from the other, which is why one is not a filter over
    #: the other (docs/adr/0070).
    #:
    #: **Many, because the register really says several.** `S, M`,
    #: `direktiiv ja määrus` and `direktiiv/määrus` are all in the historical
    #: column, and a single-valued field would have to either concatenate them
    #: into a pseudo-value or throw one away. Blank stays valid: only the title
    #: is ever required.
    legal_instruments = models.ManyToManyField(
        "taxonomy.LegalInstrumentType",
        blank=True,
        related_name="matters",
        verbose_name="õigusakt",
    )
    #: The free text `Muu` reveals. One Matter's own words, never taxonomy:
    #: nothing here creates a `LegalInstrumentType`, and no statistic counts it
    #: as one — exactly the rule `policy_area_other` follows above.
    #:
    #: Distinct from `legal_instrument_raw` on `CurrentRegisterState`, which is
    #: what the *spreadsheet* said and is never written from the application.
    #: This is what a person typed. Both can exist for one record and neither
    #: replaces the other (task §21).
    legal_instrument_other = models.CharField(
        max_length=400,
        blank=True,
        verbose_name="õigusakti liik",
        help_text=(
            "Vabatekst, kui ükski loetletud õigusakt ei sobi. Ei ole taksonoomia: "
            "siit ei teki uut õigusakti liiki."
        ),
    )
    tags = models.ManyToManyField(
        "taxonomy.Tag",
        through="matters.TagAssignment",
        blank=True,
        related_name="matters",
        verbose_name="sildid",
    )
    stage = models.ForeignKey(
        "workflow.StageVocabulary",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="matters",
        verbose_name="hetkeseis",
    )

    # -- lifecycle ---------------------------------------------------------
    is_open = models.BooleanField(default=True, db_index=True, verbose_name="avatud")
    disposition = models.CharField(
        max_length=32,
        choices=Disposition.choices,
        blank=True,
        default="",
        verbose_name="lõpetamise põhjus",
    )
    disposition_reason = models.TextField(blank=True, verbose_name="lõpetamise selgitus")
    closed_at = models.DateTimeField(null=True, blank=True, verbose_name="suletud")
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="closed_matters",
        verbose_name="sulges",
    )
    #: `Järglane` — the Matter this one's work continues under.
    #:
    #: ``Disposition.SUPERSEDED`` has always been able to say *that* a file
    #: continued elsewhere; nothing could say *where*. So the answer lived in a
    #: closure comment, which no query can follow: opening a 2019 Matter and
    #: asking what became of it meant reading a paragraph and then searching the
    #: register by hand for a title somebody half-remembered.
    #:
    #: One nullable self-reference, written only by :func:`close_matter` when
    #: the person closing names a successor, and read by the Matter page's
    #: `Seotud` block in both directions (`supersedes` is the predecessor side).
    #:
    #: ``PROTECT``, so a successor cannot be deleted out from under the record
    #: pointing at it. Never inferred: the register's own
    #: ``continues_under_reference`` is imported free text about a reference
    #: somebody typed, and resolving it to a row would manufacture a
    #: relationship the source never asserted (Teema redesign §16).
    superseded_by = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="supersedes",
        verbose_name="jätkub teemana",
    )

    # -- dates -------------------------------------------------------------
    received_date = models.DateField(null=True, blank=True, verbose_name="saabus")
    response_deadline = models.DateField(
        null=True, blank=True, db_index=True, verbose_name="arvamuse tähtaeg"
    )
    #: When the current `Arvamuse tähtaeg` was recorded as a request through
    #: this product's own doors — `Uus teema`, `Saabunud`, the header and
    #: `Muuda teemat`. ``NULL`` means the deadline came from before these
    #: requests were tracked, or from an importer: such a deadline keeps the
    #: reading it always had, discharged by any sent opinion or the register's
    #: `VÄLJA` (ADR 0059). One recorded here is discharged only by an explicit
    #: answer that names it, so an opinion sent for an earlier request never
    #: answers a later one (`app/matters/response_deadlines.py`).
    response_requested_at = models.DateTimeField(
        null=True, blank=True, verbose_name="arvamust küsiti"
    )

    # -- substance ---------------------------------------------------------
    #: What this Matter is actually about, in the words a member would use.
    #:
    #: A formal legislative title is frequently a bad description of the
    #: business issue: "Käibemaksuseaduse muutmise seaduse eelnõu" says nothing
    #: about the four hundred companies that would gain a quarterly reporting
    #: duty. This is the two or three sentences that do, and it is the largest
    #: body text on the Matter page for that reason.
    #:
    #: Deliberately not `position_summary`, not `rationale_summary` and not the
    #: first `Entry`. Those answer *what Koda thinks*, *why*, and *what happened
    #: on a given day*; this answers *what is this*, which none of them can be
    #: made to mean without corrupting it. Optional, never backfilled, and blank
    #: on every historical row until somebody writes one (Teema redesign §6).
    brief_summary = models.TextField(
        blank=True,
        verbose_name="lühikokkuvõte",
        help_text="Mida see teema ettevõtjatele tähendab. Kaks kuni kolm lauset tavakeeles.",
    )
    position_summary = models.TextField(blank=True, verbose_name="Koja seisukoht")
    rationale_summary = models.TextField(blank=True, verbose_name="põhjendus")

    # -- authorization -----------------------------------------------------
    visibility = models.CharField(
        max_length=16,
        choices=Visibility.choices,
        default=Visibility.NORMAL,
        db_index=True,
        verbose_name="nähtavus",
    )

    # -- deletion ----------------------------------------------------------
    #: When this Matter was deleted, and by whom. Null on every live record.
    #:
    #: A tombstone rather than a soft delete of convenience: the row survives
    #: because `audit.ChangeEvent.matter` is `PROTECT` onto an append-only
    #: table, so a Matter that has ever been touched — which is every Matter,
    #: from `MATTER_CREATED` onwards — cannot be removed without either
    #: destroying audit history or detaching it, and the database refuses both.
    #: Everything the deletion *could* remove is removed: entries, actions,
    #: engagements, opinions, documents, search rows, snapshots and the rest are
    #: gone, so the tombstone holds nothing but its own identity and the audit
    #: trail that proves what happened to it (docs/adr/0096 §4).
    #:
    #: Nothing outside `app.matters.deletion` writes these two columns, and the
    #: default manager excludes any row where the first one is set.
    deleted_at = models.DateTimeField(
        null=True, blank=True, db_index=True, verbose_name="kustutatud"
    )
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="deleted_matters",
        verbose_name="kustutaja",
    )
    #: A «Muud tööd» page (docs/adr/0290): recurring or one-off work that is no Teema.
    #: It never becomes one and a Teema never becomes it. `db_default`, so older code
    #: that does not know the column can still insert a Teema.
    is_other_work = models.BooleanField(default=False, db_default=False, verbose_name="muu töö")

    #: Live Teemad only. See `MatterManager` for why the exclusion is here.
    objects = MatterManager()
    #: Live Teemad and «Muud tööd» pages.
    with_other_work = AnyWorkManager()
    #: Every row of either kind, tombstones included. For `app.matters.deletion` and for the
    #: integrity checks that have to be able to assert a tombstone is empty.
    all_objects = models.Manager.from_queryset(MatterQuerySet)()

    class Meta:
        # Named explicitly, because `objects` is no longer the first manager
        # declared and Django would otherwise take `all_objects` for `_default_
        # manager` on the strength of declaration order — which would reopen
        # every reverse accessor this exclusion exists to close.
        default_manager_name = "objects"
        base_manager_name = "all_objects"
        verbose_name = "teema"
        verbose_name_plural = "teemad"
        ordering = ["-reference_year", "-reference_number", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["reference_year", "reference_number"],
                condition=models.Q(reference_year__isnull=False, reference_number__isnull=False),
                name="matters_unique_human_reference",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(reference_year__isnull=True, reference_number__isnull=True)
                    | models.Q(reference_year__isnull=False, reference_number__isnull=False)
                ),
                name="matters_reference_year_and_number_together",
            ),
            models.UniqueConstraint(
                fields=["native_reference_year", "native_reference_number"],
                condition=models.Q(
                    native_reference_year__isnull=False, native_reference_number__isnull=False
                ),
                name="matters_unique_native_reference",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        native_reference_year__isnull=True, native_reference_number__isnull=True
                    )
                    | models.Q(
                        native_reference_year__isnull=False, native_reference_number__isnull=False
                    )
                ),
                name="matters_native_reference_together",
            ),
            # A «Muud tööd» page holds no number of either register (docs/adr/0290).
            models.CheckConstraint(
                condition=(
                    models.Q(is_other_work=False)
                    | models.Q(
                        reference_year__isnull=True,
                        reference_number__isnull=True,
                        native_reference_year__isnull=True,
                        native_reference_number__isnull=True,
                    )
                ),
                name="matters_other_work_unnumbered",
            ),
            models.CheckConstraint(
                condition=~models.Q(title=""),
                name="matters_title_required",
            ),
            # Closure is consistent, but an archive row is never forced to
            # invent a closure reason it does not have.
            models.CheckConstraint(
                condition=(
                    models.Q(is_open=True, disposition="", closed_at__isnull=True)
                    | models.Q(is_open=False, record_mode=RecordMode.ARCHIVE)
                    | (
                        models.Q(
                            is_open=False,
                            record_mode=RecordMode.FULL,
                            closed_at__isnull=False,
                        )
                        & ~models.Q(disposition="")
                    )
                ),
                name="matters_closure_fields_consistent",
            ),
            # Visibility drives authorization, so the database refuses a value
            # the authorization code does not know how to interpret. Without
            # this, a typo in a migration or an integration could introduce a
            # value that reads as neither NORMAL nor RESTRICTED.
            models.CheckConstraint(
                condition=models.Q(visibility__in=[Visibility.NORMAL, Visibility.RESTRICTED]),
                name="matters_visibility_vocabulary",
            ),
            # A Matter cannot continue under itself. The form refuses it first,
            # but a chain that closes on one row would make "what became of
            # this" a question with no answer and an infinite one at once.
            models.CheckConstraint(
                condition=~models.Q(superseded_by=models.F("id")),
                name="matters_not_superseded_by_itself",
            ),
            # The same reasoning as the visibility constraint above. A value
            # outside the vocabulary reads as neither REAL nor TEST: it
            # would be missing from `real_data()` — so absent from every
            # statistic — and missing from `test_data()` too, so invisible to
            # the maintenance planner that is supposed to find it. Django
            # choices do not stop a bulk `update()`, a data migration or a shell
            # session; this does (Agent-C brief 10).
            models.CheckConstraint(
                condition=models.Q(data_class__in=[MatterDataClass.REAL, MatterDataClass.TEST]),
                name="matters_data_class_vocabulary",
            ),
            # Only a natively created Matter may be development data.
            #
            # A historical register row is somebody's real work from 2017. It
            # arrived through an importer, it carries provenance nothing can
            # reconstruct, and the one thing that must never happen to it is
            # being marked disposable because a control was next to the wrong
            # row. The service refuses it and this refuses it again, because the
            # service is not the only thing that can write this column
            # (Agent-C brief 12, 38).
            models.CheckConstraint(
                condition=(
                    ~models.Q(data_class=MatterDataClass.TEST)
                    | models.Q(origin=MatterOrigin.NATIVE)
                ),
                name="matters_test_data_is_native",
            ),
            # What the registers and Statistika count by: the same reasoning again.
            models.CheckConstraint(
                condition=models.Q(record_mode__in=RecordMode.values),
                name="matters_record_mode_vocabulary",
            ),
            models.CheckConstraint(
                condition=models.Q(origin__in=MatterOrigin.values),
                name="matters_origin_vocabulary",
            ),
            models.CheckConstraint(
                condition=models.Q(track__in=["", *Track.values]),
                name="matters_track_vocabulary",
            ),
        ]
        indexes = [
            models.Index(fields=["owner", "is_open"], name="matters_owner_open"),
            models.Index(fields=["record_mode", "is_open"], name="matters_mode_open"),
            models.Index(
                fields=["response_deadline"],
                condition=models.Q(is_open=True),
                name="matters_open_deadline",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.display_reference or '—'} {self.title}"[:120]

    @property
    def display_reference(self) -> str:
        """The familiar ``YYYY_N`` label, or Juristid's own «J-YYYY-NNN»; derived, never stored."""
        if self.reference_year is not None and self.reference_number is not None:
            return f"{self.reference_year}_{self.reference_number}"
        if self.native_reference_year is not None and self.native_reference_number is not None:
            return native_reference_label(self.native_reference_year, self.native_reference_number)
        return ""

    @property
    def has_native_reference(self) -> bool:
        """Whether this Teema is numbered in Juristid's own namespace (docs/adr/0241)."""
        return self.native_reference_number is not None

    @staticmethod
    def parse_native_reference(value: str) -> tuple[int, int] | None:
        """``J-2026-001`` (and its spellings, `_NATIVE_REFERENCE`) → ``(2026, 1)``."""
        match = _NATIVE_REFERENCE.match(" ".join(str(value or "").split()))
        if match is None:
            return None
        return int(match.group(1)), int(match.group(2))

    @staticmethod
    def reference_q(value: str, *, prefix: str = "") -> models.Q | None:
        """The one record a typed reference names, in whichever namespace, or None.

        ``2026_184``, ``2026-184`` and ``2026 184`` are Lovable's (and the
        register's) ``YYYY_N``; ``J-2026-001`` is Juristid's own. The two never
        answer for each other (docs/adr/0241).

        Two numbers with a hyphen or a space between them are not always one:
        «2021-2027» is a span of years and «40 000» an amount, and read as
        references they found nothing at all. Only a year and a number that is
        neither zero nor itself a year is a reference without its underscore.
        """
        candidate = " ".join(str(value or "").split())
        native = Matter.parse_native_reference(candidate)
        if native is not None:
            return models.Q(
                **{
                    f"{prefix}native_reference_year": native[0],
                    f"{prefix}native_reference_number": native[1],
                }
            )
        if "_" not in candidate and _LOOSE_REFERENCE.match(candidate) is None:
            return None
        parsed = Matter.parse_reference(candidate.replace("-", "_").replace(" ", "_"))
        if parsed is None:
            return None
        return models.Q(
            **{f"{prefix}reference_year": parsed[0], f"{prefix}reference_number": parsed[1]}
        )

    @staticmethod
    def parse_reference(value: str) -> tuple[int, int] | None:
        parts = value.strip().split("_")
        if len(parts) != 2:
            return None
        try:
            return int(parts[0]), int(parts[1])
        except ValueError:
            return None

    @property
    def is_restricted(self) -> bool:
        return self.visibility == Visibility.RESTRICTED

    @property
    def closure_reason_label(self) -> str:
        """Why the file closed, in the words `Lõpeta teema` offered (`CLOSURE_REASON_LABELS`)."""
        return closure_reason_label(self.disposition)

    @property
    def work_status(self) -> Any:
        """The badge beside the title — derived, never stored (app/matters/work_status.py)."""
        from app.matters.work_status import work_status_of

        return work_status_of(self)

    @property
    def shows_archive_mark(self) -> bool:
        """Whether a page may call this an archive record.

        Never one made from a OneNote page: to a reader that is a finished Teema
        like any other (docs/adr/0285 §8).
        """
        return self.record_mode == RecordMode.ARCHIVE and not self.is_made_from_onenote_page

    @property
    def is_onenote_archive(self) -> bool:
        """Whether this is a OneNote page's archive Teema nobody has reopened (docs/adr/0285)."""
        return self.record_mode == RecordMode.ARCHIVE and self.is_made_from_onenote_page

    @cached_property
    def is_made_from_onenote_page(self) -> bool:
        """Whether the archive import made this Teema, whatever became of it since."""
        return (
            self.origin == MatterOrigin.LEGACY_ONENOTE
            and self.evidence_pilot_records.filter(
                pilot=ONENOTE_ARCHIVE_IMPORT, record_kind="MATTER"
            ).exists()
        )

    @property
    def shows_register_archive_notice(self) -> bool:
        """Whether «Arhiivikirje. Imporditud registrist…» describes this record.

        The notice exists for the historical register archive, whose modern
        fields genuinely may be missing. A record the 2026 Excel pilot built
        from a reviewed manifest carries every field its row could supply, and
        is ARCHIVE only because a closure the register never dated can be held
        no other way (``matters_closure_fields_consistent``) — so the notice
        would be a source label on routine work, not a warning about it
        (docs/adr/0148 §5). A finished Teema the Lovable pilot built is the same
        case (docs/adr/0191).
        """
        if self.record_mode != RecordMode.ARCHIVE:
            return False
        if self.is_made_from_onenote_page:
            return False  # a finished Teema, and nothing more is said (docs/adr/0285 §8)
        if self.pilot_imports.exists():
            return False
        # Every Lovable cohort (docs/adr/0202 §1; the historical backfill's
        # `lovable-history*` reads the same register row the same way), spelled
        # out: importing the module's `COHORTS` here would be a cycle.
        return not self.evidence_pilot_records.filter(
            pilot__in=(
                "lovable-pilot",
                "lovable-operational",
                "lovable-register",
                "lovable-history",
                "lovable-history-decided",
            )
        ).exists()

    @property
    def sender_names(self) -> str:
        """Every sender, comma-joined, in a stable order.

        A string rather than a template loop because the header needs the same
        value inside a `title` attribute, where an included partial would carry
        its own newlines into the tooltip. One renderer, so the summary line and
        the tooltip cannot drift.

        Ordered by `Organisation.Meta`, which sorts by name.
        """
        return ", ".join(organisation.name for organisation in self.source_organisations.all())

    @property
    def source_organisation_ids(self) -> set[Any]:
        """Sender primary keys, for a template deciding which boxes are ticked.

        A set rather than a queryset: `{% if pk in ... %}` inside a loop over
        every organisation would otherwise be one query per row, and the
        prefetch every caller already asks for is used instead.

        Named for the ids it returns rather than for the organisations, so
        nothing reads it as the singular field this replaced.
        """
        return {organisation.pk for organisation in self.source_organisations.all()}

    @property
    def is_test_data(self) -> bool:
        """Whether this record was made while developing the system.

        Child records — entries, submissions, documents, dates, victories —
        deliberately have no flag of their own. A child is test data when its
        Matter is, which is the only arrangement in which a REAL Matter cannot
        end up holding a TEST submission (Agent-C brief 20).
        """
        return self.data_class == MatterDataClass.TEST


class MatterSourceOrganisation(BaseModel):
    """One sender of one Matter — `KELLELT`, plural.

    An explicit through model for a relation that carries no extra facts, and
    the reason is integrity rather than modelling. The singular field this
    replaces was ``on_delete=PROTECT``: an Organisation that had sent Koda
    something could not be deleted out from under the record. Django's
    auto-created through table cascades instead, so the ordinary
    ``ManyToManyField`` would have quietly traded a guarantee for a shorter
    model definition — and nothing would have failed until the day somebody
    tidied up the organisation list and took a decade of provenance with it
    (Agent-E brief 73).

    So the table exists to hold ``PROTECT`` on the organisation side and
    ``CASCADE`` on the Matter side, and holds nothing else. No primary flag, no
    ordering, no role, no per-relation provenance: none of those is a current
    requirement, raw source provenance already lives in
    ``MatterSourceReference``, and a column added "in case" is a column
    something starts depending on (brief 74, 75).
    """

    matter = models.ForeignKey(
        Matter, on_delete=models.CASCADE, related_name="source_links", verbose_name="teema"
    )
    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="matter_source_links",
        verbose_name="organisatsioon",
    )

    class Meta:
        verbose_name = "teema saatja"
        verbose_name_plural = "teema saatjad"
        # No `ordering`. Presentation order comes from `Organisation.Meta`,
        # which sorts by name; an ordering here would join the GROUP BY of
        # every aggregate over this relation and turn each count into 1.
        constraints = [
            models.UniqueConstraint(
                fields=["matter", "organisation"],
                name="matters_unique_source_organisation_per_matter",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.matter_id} ← {self.organisation_id}"


class TagAssignment(BaseModel):
    """A confirmed association between a Matter and a Tag.

    A machine suggestion is not an assignment. Nothing writes here until a
    person has accepted it (master specification 11.2, 21.2).
    """

    matter = models.ForeignKey(
        Matter, on_delete=models.CASCADE, related_name="tag_assignments", verbose_name="teema"
    )
    tag = models.ForeignKey(
        "taxonomy.Tag",
        on_delete=models.PROTECT,
        related_name="assignments",
        verbose_name="silt",
    )
    source = models.CharField(
        max_length=32,
        choices=TagAssignmentSource.choices,
        default=TagAssignmentSource.MANUAL,
        verbose_name="allikas",
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="confirmed_tag_assignments",
        verbose_name="kinnitas",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True, verbose_name="kinnitatud")

    class Meta:
        verbose_name = "sildi seos"
        verbose_name_plural = "sildi seosed"
        ordering = ["tag__name_et"]
        constraints = [
            models.UniqueConstraint(fields=["matter", "tag"], name="matters_unique_tag_per_matter"),
        ]

    def __str__(self) -> str:
        return f"{self.matter_id} · {self.tag_id}"


class EntryQuerySet(RemovableQuerySet):
    def visible_to(self, user: object | None) -> EntryQuerySet:
        """The only supported entry point for reading entries.

        Scoped **and** de-removed here rather than at the call sites, for the
        reason docs/adr/0102 gives: a row a lawyer took off the file must be
        absent from every list, count, projection and export, and a filter
        written at a call site is a filter the next call site forgets.

        An `Entry` is the one removable record whose *correction history* is
        append-only — `EntryRevision` carries a database trigger — which is
        exactly why removal is a column rather than a `DELETE`. The revisions
        stay; the row leaves the active file (docs/adr/0096 §4 names the same
        constraint as a blocker for whole-Matter deletion).
        """
        scoped = apply_scope(self, child_visibility_q(scope_for_user(user)))
        return scoped.live()

    def chronological(self) -> EntryQuerySet:
        """Newest first, with a deterministic tie break.

        Two entries can share an `occurred_at` — a lawyer writing up three
        meetings from the same morning — so the ordering falls back to creation
        time and then to the time-sortable primary key. Without that, pagination
        can silently repeat or drop a row.
        """
        return self.order_by("-occurred_at", "-created_at", "-id")


class Entry(VisibilityInheritingModel, RemovableRecord):
    """`Sissekanne` — the authored professional chronology.

    This is what replaces the OneNote page: a fast, dated, attributable note
    about what actually happened. It is narrative work, never the canonical
    record of a formal written opinion (master specification 11.2).
    """

    matter = models.ForeignKey(
        Matter, on_delete=models.CASCADE, related_name="entries", verbose_name="teema"
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="authored_entries",
        verbose_name="autor",
    )
    kind = models.CharField(
        max_length=32,
        choices=EntryKind.choices,
        default=EntryKind.NOTE,
        db_index=True,
        verbose_name="liik",
    )
    # When the work happened, which is not when it was typed up. Friday's
    # meeting written up on Monday belongs on Friday in the timeline.
    occurred_at = models.DateTimeField(db_index=True, verbose_name="toimus")
    body = models.TextField(
        verbose_name="sisu",
        help_text="Sanitiseeritud HTML; kirjutamine käib ainult teenusekihi kaudu.",
    )
    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="entries",
        verbose_name="asutus",
    )

    edited_at = models.DateTimeField(null=True, blank=True, verbose_name="muudetud")
    edit_count = models.PositiveIntegerField(default=0, verbose_name="muudatuste arv")
    #: An optional pointer to the material a `+ Lisa · Muu` entry is about
    #: (docs/adr/0097, amendment of 2026-10-15). Its own column rather than a link
    #: inside `body`, so it can be shown as a labelled link, corrected with its
    #: earlier value kept in `EntryRevision.url`, and validated by the same rule
    #: as every other stored address (`service_support.normalize_entry_url`: http(s),
    #: a real host, refused rather than truncated). Empty on every other entry.
    url = models.URLField(
        max_length=1000, blank=True, default="", db_default="", verbose_name="link"
    )

    objects = EntryQuerySet.as_manager()

    class Meta:
        verbose_name = "sissekanne"
        verbose_name_plural = "sissekanded"
        ordering = ["-occurred_at", "-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(body=""),
                name="matters_entry_body_required",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    visibility_override__in=["", Visibility.NORMAL, Visibility.RESTRICTED]
                ),
                name="matters_entry_visibility_vocabulary",
            ),
            # A link is a `+ Lisa · Muu` entry's only (docs/adr/0097, amendment
            # of 2026-10-15); the service refuses it first with a sentence.
            models.CheckConstraint(
                condition=models.Q(url="") | models.Q(kind=EntryKind.OTHER),
                name="matters_entry_url_only_other",
            ),
        ]
        indexes = [
            models.Index(fields=["matter", "-occurred_at"], name="matters_entry_timeline"),
        ]

    def __str__(self) -> str:
        # The Tallinn day, as every surface prints it — not the UTC date of the
        # stored timestamp, which is the day before for an entry at 01:00 (B-06).
        local_day = timezone.localtime(self.occurred_at).date()
        return f"{self.get_kind_display()} {format_estonian_date(local_day)}"

    def parent_visibility(self) -> str:
        return self.matter.visibility

    @property
    def was_edited(self) -> bool:
        return self.edit_count > 0

    @property
    def link_label(self) -> str:
        """What the chronology calls the link: its host, never the raw address.

        `app.core.web_addresses.display_host`, shared rather than copied, so
        userinfo and the port are dropped and a link carrying credentials cannot
        print them (red-team finding F-2). An address with no readable host says
        «Ava link» instead of claiming where it points.
        """
        if not self.url:
            return ""
        return display_host(self.url) or "Ava link"


class EntryRevision(AppendOnlyModel):
    """The superseded text of an edited Entry.

    An entry is editable — a lawyer fixing a typo should not have to add a
    correction note — but the earlier wording is kept so an edit can never
    silently rewrite what the record said at the time. This is edit history for
    one authored record, not a second timeline (master specification 16.5).
    """

    entry = models.ForeignKey(
        Entry, on_delete=models.CASCADE, related_name="revisions", verbose_name="sissekanne"
    )
    revision_number = models.PositiveIntegerField(verbose_name="versioon")
    body = models.TextField(verbose_name="varasem sisu")
    #: The link the entry carried before this correction — empty when it had
    #: none — so correcting a `Muu` link keeps the earlier address exactly as a
    #: corrected text keeps the earlier wording.
    url = models.URLField(
        max_length=1000, blank=True, default="", db_default="", verbose_name="varasem link"
    )
    #: QA-04 (R4-01): the business date (`Entry.occurred_at`) this revision
    #: replaced, when the correction changed it; ``NULL`` when it did not — and on
    #: every revision written before the column existed, whose earlier date was
    #: never recorded and stays unknown rather than guessed.
    occurred_at = models.DateTimeField(null=True, blank=True, verbose_name="varasem kuupäev")
    edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="entry_revisions",
    )

    class Meta:
        verbose_name = "sissekande varasem versioon"
        verbose_name_plural = "sissekande varasemad versioonid"
        ordering = ["entry", "revision_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["entry", "revision_number"],
                name="matters_unique_entry_revision",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.entry_id} v{self.revision_number}"


#: How long a stored engagement link may be, in characters.
#:
#: One number, named once, because three columns and one validator have to
#: agree about it. `URLField(max_length=1000)` is the column; a value past it
#: reaches PostgreSQL as `StringDataRightTruncation`, which surfaces as a
#: `django.db.utils.DataError` with no row reference and an aborted
#: transaction — the failure shape every refusal in
#: the services of `app/matters` exists to avoid. So the bound is enforced in
#: `normalize_engagement_url`, which every writer of these three columns
#: already passes through, and the column stays as the defence behind it
#: rather than the first validator (red-team finding F-1, 2026-09-12).
ENGAGEMENT_URL_MAX_LENGTH = 1000

#: The same bound, for the same reason, on an `Ülevaade / uudis` address.
#: Stated separately rather than shared with the engagement columns because the
#: two are different product decisions that happen to agree today: an engagement
#: link is a campaign address full of tracking parameters, and this one is a
#: published page. `normalize_overview_news_url` enforces it, refusing rather
#: than truncating, and the column stays the defence behind it.
WEBSITE_OVERVIEW_URL_MAX_LENGTH = 1000

#: How long an `Ülevaade / uudis` page's `Pealkiri` may be. A headline, not a
#: summary: room for a long Estonian news title, short enough that a chronology
#: line stays a line. `normalize_overview_title` refuses rather than truncates.
WEBSITE_OVERVIEW_TITLE_MAX_LENGTH = 300

#: The same bound again, on the public address a `Väline seisukoht` points at.
#:
#: Stated separately for the reason the two above it are: they are three
#: different product decisions that happen to agree on a number today. This one
#: is somebody else's page — a ministry's press release, an association's
#: position paper — and `normalize_external_position_url` enforces it, refusing
#: rather than truncating, with the column behind it as the defence.
EXTERNAL_POSITION_URL_MAX_LENGTH = 1000

#: The same bound once more, on a `Menetluse link`.
#:
#: Stated separately for the reason the three above it are: they are four
#: different product decisions that agree on a number today. This one is an
#: official proceeding's own address, and those are the longest addresses in
#: this application — an EIS toimik carries a GUID, a EUR-Lex procedure carries
#: a CELEX number and a locale, and a document register's deep link carries the
#: whole query that found the file. `normalize_procedural_link_url` enforces
#: it, refusing rather than truncating, with the column behind it as the
#: defence (docs/adr/0089 §3).
PROCEDURAL_LINK_URL_MAX_LENGTH = 1000

#: How long the optional short label beside a `Menetluse link` may be.
#:
#: A few words naming *which* proceeding this is — «Eelnõu 123 SE», «VTK
#: kooskõlastusring», «COM(2026) 41» — so a Matter carrying three ministry
#: register links does not read as three identical rows. Short on purpose: it
#: is a name, not a description, and a paragraph here would be a `Märge`
#: written in the wrong place.
PROCEDURAL_LINK_LABEL_MAX_LENGTH = 120

#: How long the `Seisukoht` a `Väline seisukoht` carries may be.
#:
#: A concise written position or comment received from the other organisation
#: — enough to hold «toetab eelnõu, kuid soovib pikemat üleminekuaega» or the
#: two sentences a member association sent back by e-mail, and not enough to
#: invite somebody to paste a position paper in here instead of attaching it.
#: The document is still the document and the link is still the link
#: (docs/adr/0084 §2, amended 2026-09-16).
EXTERNAL_POSITION_SUMMARY_MAX_LENGTH = 1000

#: How long the lawyer's own `Juristi märkus` on a `Väline seisukoht` may be.
#:
#: The same bound as the position it sits beside, and stated separately because
#: it is a different product decision that happens to agree on a number: this is
#: **this office's** reading of somebody else's words, not the words. The two are
#: never concatenated, never indexed as one string and never rendered as one
#: sentence — the whole reason the column exists is that «MKM toetab varianti B»
#: and «nende põhjendus ei arvesta liikmete kulumõjuga» must not become one
#: statement attributed to the ministry (docs/adr/0091 §4).
EXTERNAL_POSITION_LAWYER_NOTE_MAX_LENGTH = 1000

#: How long the `Allikas` label on aggregate received feedback may be.
#:
#: «Tööstusettevõtete küsitlus», «Liikmete kirjavastused» — the name of a
#: collection of answers that has no single author. Short on purpose: it names a
#: source, it is not a summary of what the source said, and a record that needs
#: more than this needs an organisation or a file (docs/adr/0091 §3.3).
EXTERNAL_POSITION_SOURCE_LABEL_MAX_LENGTH = 200

#: How long a `Menetluse areng`'s own `Sündmus` line may be.
#:
#: The same bound `MatterEngagement.title` keeps, and for the same reason: this
#: is the line a reader scans a year of chronology by, and the line Package D
#: will project into one substantive history. Detail belongs in the note and the
#: paper belongs in the attachments — a box that invited paragraphs would make
#: this record a worse copy of the document beside it (docs/adr/0091 §5).
DEVELOPMENT_TITLE_MAX_LENGTH = 500


class MatterEngagementQuerySet(RemovableQuerySet):
    def visible_to(self, user: object | None) -> MatterEngagementQuerySet:
        """The only supported entry point for reading engagements.

        Scoped **and** de-removed here rather than at the call sites, because
        removal is a business-visibility decision in exactly the sense
        authorization is: a row a lawyer took off the file must be absent from
        every list, count, projection and export, and a filter written at a call
        site is a filter the next call site forgets (docs/adr/0102).
        """
        scoped = apply_scope(self, child_visibility_q(scope_for_user(user)))
        return scoped.live()

    def open_waits(self) -> MatterEngagementQuerySet:
        """Rounds whose wait is OPEN — the SQL twin of `has_open_feedback_wait`.

        A tracked round nobody has finished, deadline or not (docs/adr/0132).
        Nothing else: whether the reader may see it, whether it was removed,
        and whether its Matter is open or `FULL` are each caller's own clause,
        written beside this call where the reader of that caller can see it.
        """
        return self.filter(lifecycle_tracked=True, feedback_closed_at__isnull=True)

    def answerable(self) -> MatterEngagementQuerySet:
        """Rounds a reply may name: tracked, on a `FULL` Matter, open or finished.

        Not narrowed to open waits — a later answer to a finished round is still
        an answer (docs/adr/0167 §2) — and not to open Matters, for the reason
        `engagement_replies.answerable_rounds` gives (JQA-009). A round filed as
        history has no lifecycle and is not offered until `Ootan tagasisidet`
        starts one.
        """
        return self.filter(lifecycle_tracked=True, matter__record_mode=RecordMode.FULL)


class MatterEngagement(VisibilityInheritingModel, RemovableRecord):
    """`Kaasamine` — how Koda asked members and stakeholders for input.

    A consultation request published on koda.ee, a mailing sent through whatever
    campaign tool is current, a questionnaire, a link to something else. Today
    those live in people's memory and in mail folders, so the question "did we
    ask anybody about this, and where did we ask" has no answer on the file.
    This records the pointer.

    **It is a pointer, not a system.** There is no recipient list, no response
    store, no click tracking and no integration with any provider. Those are
    the vendors' job and they do it better; what the file needs is a dated,
    attributable statement that the outreach happened and where to look
    (Agent-F brief 5).

    What it is not
    --------------
    Not a `Document`: supporting evidence keeps going to the immutable evidence
    store, and a second place to attach bytes is a second place to lose them.
    Not an `Entry`: narrative belongs in the chronology, and adding an
    engagement deliberately writes no entry — one action must not become two
    records that can disagree. Not a `Submission`: asking members what they
    think is not Koda's formal outbound opinion, and folding it into that
    vocabulary would corrupt every submission statistic (brief 44, 45, 46).

    Removal
    -------
    A wrong value is corrected; a round that should never have been on this file
    comes off it with `Kustuta`, which keeps the row and stamps it
    (`RemovableRecord`, app/matters/removal.py, docs/adr/0102).
    """

    matter = models.ForeignKey(
        Matter, on_delete=models.CASCADE, related_name="engagements", verbose_name="teema"
    )
    kind = models.CharField(
        max_length=32,
        choices=EngagementKind.choices,
        default=EngagementKind.OTHER,
        db_index=True,
        verbose_name="liik",
    )
    #: **Who was engaged, or what the outreach was about.** One human-readable
    #: line naming the engagement, and since the approved Teema target it is
    #: asked as `Keda kaasati` — «liikmed», «kaubandusvaldkonna töögrupp».
    #:
    #: The question the composer prints changed; the column did not. A title
    #: recorded through the old five-field form said what the outreach was
    #: («Küsitlus liikmetele pakendiseaduse kohta») and an answer recorded
    #: through `+ Kaasamine` says who it reached — both are the one line that
    #: identifies this engagement to a reader, both render unchanged in the
    #: chronology, and no stored row means anything different today than it did
    #: yesterday. A second `audience` column beside this one would have left
    #: every historical row with an empty new field and every new row with an
    #: empty old one, and the section heading would then have to choose which of
    #: the two to print (docs/adr/0074 §4).
    title = models.CharField(max_length=500, verbose_name="pealkiri")
    #: Optional, and that is the point. An e-mail campaign frequently has no
    #: durable address a colleague could open later; requiring one would make
    #: the commonest kind of engagement unrecordable (brief 12).
    url = models.URLField(max_length=ENGAGEMENT_URL_MAX_LENGTH, blank=True, verbose_name="link")
    #: The two provider pointers, beside the generic one rather than instead of
    #: it.
    #:
    #: ADR 0027 kept vendors out of the schema — «`SendSmaily`, `Alchemer` and
    #: `koda.ee` are this year's tools», and a column naming one of them is
    #: wrong the day a contract changes. That reasoning was about the *channel*,
    #: which is still `kind` and still names no vendor. What it did not
    #: anticipate is that one consultation round routinely has **two** working
    #: links at once — the mailing that asked and the questionnaire that
    #: collected — and a single `url` forces somebody to drop one of them or to
    #: keep it in a note nobody can click. Two optional columns is the smaller
    #: wrong than a lost address, and neither is required, derived from, or
    #: counted (docs/adr/0027, amended 2026-09-12).
    #:
    #: Pointers only. Nothing here is fetched, no campaign is created, no
    #: response is read back, and the day Koda changes supplier these stay as
    #: the historical record of where that round's material lived.
    smaily_url = models.URLField(
        max_length=ENGAGEMENT_URL_MAX_LENGTH, blank=True, verbose_name="Smaily link"
    )
    alchemer_url = models.URLField(
        max_length=ENGAGEMENT_URL_MAX_LENGTH, blank=True, verbose_name="Küsimustiku link"
    )
    #: `Vastuseid` — how many responses this engagement actually drew.
    #:
    #: Null, not zero, for every row that predates the question and for every
    #: row somebody leaves blank: «nobody answered» and «nobody counted» are
    #: different facts about a consultation, and a column that cannot tell them
    #: apart reports the second as the first (docs/adr/0074 §5).
    #:
    #: **Nothing is derived from it.** There is no response *rate* here and no
    #: contacted count to divide by — this model is a pointer to outreach that
    #: happened elsewhere, and a percentage computed from one of its two halves
    #: would be a statistic about a denominator nobody stored (brief 5).
    response_count = models.PositiveIntegerField(null=True, blank=True, verbose_name="vastuseid")
    note = models.TextField(blank=True, verbose_name="märkus")
    #: Neutral on purpose. One model carries a published call, a mailing and a
    #: questionnaire, so `sent_at`, `published_at` and `survey_opened_at` would
    #: each be wrong for two thirds of the rows. It means "the date this
    #: engagement is about", and it is optional because somebody recording an
    #: old consultation may genuinely not know it (brief 8).
    occurred_on = models.DateField(null=True, blank=True, db_index=True, verbose_name="kuupäev")
    #: How exactly :attr:`occurred_on` is known — `Täpne päev`, `Kuu`,
    #: `Kvartal` or `Aasta`.
    #:
    #: `Kaasamise kuupäev` came off docs/adr/0079 §11's exact-only list in
    #: docs/adr/0082, and for the reason that list exists at all: everything
    #: else on it is a day somebody *recorded or owes*, and this is a statement
    #: about when something happened out in the world. A consultation round run
    #: «kevadel 2019», typed up years later from a mail folder, had two answers
    #: before this column — an invented day or an empty field — and both are
    #: worse than the one the person actually has.
    #:
    #: **Named for its date, not `date_precision`.** The three Stage-2G facts
    #: each carry one date and call this `date_precision`; this model carries
    #: two, and the other one — `feedback_deadline` — is exact-day-only and
    #: stays that way. A bare `date_precision` beside them would read as
    #: qualifying both.
    #:
    #: The stored value is the **anchor**: the first day of the period, which
    #: exists so a month has a place in a sort and is never a day anybody named
    #: (docs/adr/0079 §2). :attr:`display_date` is the only supported way to
    #: write it down.
    #:
    #: **No `period_end` beside it**, unlike `MatterImportantDate` and
    #: `MatterEffectiveDate`. Those store one because their question is *has
    #: this passed yet*, which is about a period's last day and is asked in
    #: SQL. Nothing asks that here: an engagement is something that already
    #: happened, it is never late, and the two places that read `occurred_on`
    #: as a number — the activity maximum and the register sort — order on the
    #: anchor, which is what the anchor is for. `NextAction` reached the same
    #: conclusion and carries precision alone (docs/adr/0079, *Alternatives*).
    #:
    #: `EXACT` by default, so every row written before this column existed
    #: reads exactly as it did — which is true of them: they were all entered
    #: through a box that asked for a day. **Nothing is backfilled and no
    #: historical precision is inferred.**
    occurred_on_precision = models.CharField(
        max_length=16,
        choices=DatePrecision.choices,
        default=DatePrecision.EXACT,
        verbose_name="kuupäeva täpsus",
    )
    #: Whether this round has an open/completed lifecycle at all.
    #:
    #: **A `Kaasamine` is a consultation round, and a round is OPEN from the
    #: moment it is recorded until somebody presses `Lõpeta kaasamine`**
    #: (docs/adr/0132). Open is :attr:`feedback_closed_at` being `NULL`;
    #: completed is it being set. Neither reading consults
    #: :attr:`feedback_deadline`, which is an optional due date on the round and
    #: never what opens, keeps open or ends it.
    #:
    #: `False` only for a round recorded **as history**: the register outreach
    #: importer files decades of past consultations, and making each of them
    #: open work would invent a state nobody chose, while completing them would
    #: invent a closure nobody made. Such a row is neither open nor completed —
    #: it says that a consultation happened. `Ootan tagasisidet` is the one act
    #: that starts its lifecycle, and setting a reply-by date on it does the same.
    #:
    #: `True` by default, in Python and in the database: every interactive door
    #: opens a round, and the release still serving while `migrate` runs inserts
    #: through `add_engagement` without naming the column (`matters/0044`).
    lifecycle_tracked = models.BooleanField(
        default=True, db_default=True, verbose_name="avatud või lõpetatud kaasamisvoor"
    )
    #: `Tagasisidet ootame kuni` — the day the lawyer asked people to answer by.
    #:
    #: **Optional, and it does not define the round's lifecycle** (docs/adr/0132,
    #: narrowing docs/adr/0086 §3 and §6). A round with no deadline is open work
    #: exactly as one with a deadline is; what the date adds is a due date on
    #: that work. Before it the round is waiting, on and after it the round is
    #: due — and the day passing still completes nothing. Adding, moving or
    #: clearing the date never opens a second round and never opens or closes
    #: this one; the one exception is a historical row
    #: (:attr:`lifecycle_tracked` `False`), which a deadline starts the lifecycle
    #: of, because a reply-by date on a round nobody is waiting for is not a
    #: statement anybody can make.
    #:
    #: The deadline still creates no `NextAction`, is still not
    #: `Matter.response_deadline`, is still not a `MatterImportantDate` and still
    #: contributes to no response-deadline statistic, no work-victory metric, no
    #: search row and no archive projection (docs/adr/0086 §3).
    #:
    #: The one chronological rule: when both dates are known, this may not fall
    #: before the start of `Kaasamise kuupäev`'s period
    #: (`app.matters.engagement_services.feedback_deadline_precedes_engagement`). Same day
    #: and any later day are valid, and there is no minimum lead time.
    #:
    #: Null for every row that predates the question and for every row somebody
    #: leaves blank. Nothing is inferred from `occurred_on`, `created_at`, the
    #: note or the provider links — a date guessed from a neighbouring column is
    #: a date nobody chose, and no form or service supplies a default.
    #:
    #: Not indexed. The work source reads it through the Matter it hangs off,
    #: which is the index this table already carries.
    feedback_deadline = models.DateField(
        null=True, blank=True, verbose_name="tagasisidet ootame kuni"
    )
    #: `Saadud tagasiside / arvamused` — what came back, in writing.
    #:
    #: The half of a consultation the file could never hold. A round produced a
    #: pointer to where it was asked and a count of how many answered, and the
    #: answers themselves lived in a mail folder: «liikmed toetasid, v.a
    #: kaubandus» had to go into a `Sissekanne` that then said nothing about
    #: which round it belonged to (docs/adr/0086 §5).
    #:
    #: Separate from :attr:`note`, deliberately. `Märkus` is what the person
    #: recording the round wanted to say *about the round* - where the list came
    #: from, why it was sent late. This is what the people who were asked said
    #: back. One column carrying both would be a column whose meaning depends on
    #: who wrote the sentence.
    #:
    #: **Not required to close a wait**, and blank is a real answer: «keegi ei
    #: vastanud» is a result, and a completion that demanded prose would make
    #: the commonest disappointing outcome unrecordable (docs/adr/0086 §6).
    #:
    #: **Not indexed.** The search projection reads `title`, `note` and the link
    #: hosts, and this round does not widen it - what a member wrote to Koda in
    #: confidence is not a thing to make findable from the header search box
    #: without the visibility question being asked first
    #: (`app/search/child_indexing.py`, docs/adr/0086 §9).
    feedback_received = models.TextField(blank=True, verbose_name="saadud tagasiside")
    #: When the wait was closed - the moment a person said «this round is
    #: finished», or the moment the Matter closed underneath it.
    #:
    #: `NULL` while the round is open and for every historical row that never
    #: had a lifecycle. Paired with :attr:`lifecycle_tracked` by
    #: `matters_engagement_closure_needs_lifecycle`; **not** with the deadline
    #: any more — a round with no reply-by date is completed like any other, and
    #: clearing the date of a completed round leaves it completed
    #: (docs/adr/0132).
    #:
    #: A timestamp rather than a date, because the act is a save somebody made
    #: at a moment and the audit row beside it says so to the microsecond. What
    #: it is emphatically *not* is the day the feedback arrived: nobody is asked
    #: that, and inventing it from the save would be the same manufactured fact
    #: docs/adr/0078 §2 removed from `occurred_on`.
    feedback_closed_at = models.DateTimeField(
        null=True, blank=True, verbose_name="tagasiside ootamine lõpetatud"
    )
    #: Who closed the wait. Null for a closure written by no person - the
    #: Matter closure path passes whatever actor closed the file, and a shell
    #: or a fixture passes nothing.
    feedback_closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="closed_engagement_feedback",
        verbose_name="tagasiside ootamise lõpetas",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="recorded_engagements",
        verbose_name="lisas",
    )

    objects = MatterEngagementQuerySet.as_manager()

    class Meta:
        verbose_name = "kaasamine"
        verbose_name_plural = "kaasamised"
        # Newest relevant date first, and a row with no date sorts *last*
        # rather than first: `NULLS LAST` is what stops an undated record
        # reading as though it happened today (brief 18).
        ordering = [models.F("occurred_on").desc(nulls_last=True), "-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(title=""),
                name="matters_engagement_title_required",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=EngagementKind.values),
                name="matters_engagement_kind_vocabulary",
            ),
            models.CheckConstraint(
                condition=models.Q(occurred_on_precision__in=DatePrecision.values),
                name="matters_engagement_occurred_precision_vocabulary",
            ),
            # Only a round with a lifecycle can be completed or carry a due date.
            # A historical row is neither open nor completed, so a closure on
            # one would be a decision about a round nobody was running — and a
            # reply-by date on one is a wait nobody is in (docs/adr/0132).
            models.CheckConstraint(
                condition=models.Q(feedback_closed_at__isnull=True)
                | models.Q(lifecycle_tracked=True),
                name="matters_engagement_closure_needs_lifecycle",
            ),
            models.CheckConstraint(
                condition=models.Q(feedback_deadline__isnull=True)
                | models.Q(lifecycle_tracked=True),
                name="matters_engagement_deadline_needs_lifecycle",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    visibility_override__in=["", Visibility.NORMAL, Visibility.RESTRICTED]
                ),
                name="matters_engagement_visibility_vocabulary",
            ),
        ]
        indexes = [
            models.Index(fields=["matter", "-occurred_on"], name="matters_engagement_matter_date"),
        ]

    def __str__(self) -> str:
        return self.title[:120]

    def parent_visibility(self) -> str:
        return self.matter.visibility

    @property
    def display_date(self) -> str:
        """`Kaasamise kuupäev`, written the way it was actually known.

        The only supported way to put `occurred_on` on a screen. A row stored
        as `2026-10-01` + `MONTH` reads *oktoober 2026* here and must read that
        on every surface that shows it — the chronology, the correction form's
        own headline, *Viimane tegevus*, *Viimati muudetud*. Rendering the
        stored value instead would print `01.10.2026`, which is an anchor and
        not a day anybody named (docs/adr/0079 §2, §3, docs/adr/0082).

        Empty string for a row with no date. What the *chronology* prints in
        that case is «Kuupäev teadmata», which is a sentence about the file and
        belongs to the surface saying it, not to the model
        (`app.matters.timeline.ENGAGEMENT_DATE_UNKNOWN`).
        """
        return format_at_precision(self.occurred_on, self.occurred_on_precision)

    @property
    def has_approximate_date(self) -> bool:
        """Whether this engagement is dated to a period rather than to a day.

        `False` for a row with no date at all: an unknown date is not an
        approximate one, and the two say different things to a reader.
        """
        return self.occurred_on is not None and is_approximate(self.occurred_on_precision)

    @property
    def has_feedback_wait(self) -> bool:
        """Whether this round has a lifecycle — open or completed.

        The question `has_open_feedback_wait` and `feedback_wait_is_closed`
        partition. `False` only for a round recorded as history
        (:attr:`lifecycle_tracked`), never for a round merely lacking a
        deadline: «we are collecting feedback and no due date was recorded» is
        an ordinary open round (docs/adr/0132).
        """
        return self.lifecycle_tracked

    @property
    def has_open_feedback_wait(self) -> bool:
        """Whether this round is OPEN — still collecting what it asked for.

        The one predicate the work surfaces, the Teema page and the completion
        service all read, so «is this still open» cannot be answered two ways.
        **The deadline is not part of it.** A round with no deadline is open; a
        deadline that has gone by is still open — the day passing is not a
        result, and nothing closes a round except somebody pressing
        `Lõpeta kaasamine` or the Matter shutting underneath it
        (docs/adr/0086 §4, §6; docs/adr/0132).

        `MatterEngagementQuerySet.open_waits` is the same rule in SQL; the two
        are held equal by `tests/test_one_rule_one_place.py`.
        """
        return self.lifecycle_tracked and self.feedback_closed_at is None

    @property
    def feedback_wait_is_closed(self) -> bool:
        """Whether a round that had a lifecycle has been completed."""
        return self.lifecycle_tracked and self.feedback_closed_at is not None

    def feedback_wait_is_due(self, today: date | None = None) -> bool:
        """Whether an open round has reached the day it asked to be answered by.

        Inclusive of the day itself: «vastake 22. septembriks» is a thing to
        look at *on* the 22nd, not on the 23rd. Before that day the round is
        waiting and says so; from it, it is the lawyer's to finish
        (docs/adr/0086 §4).

        `False` for a completed round and for an open round with no deadline:
        a round with no due date is never due and never overdue, however long it
        stays open (docs/adr/0132). Presentation only — being due changes no
        lifecycle.
        """
        if not self.has_open_feedback_wait or self.feedback_deadline is None:
            return False
        return self.feedback_deadline <= (today or timezone.localdate())

    @property
    def link_label(self) -> str:
        """A link's host, for a control that must not print a tracking URL.

        Campaign and survey links routinely run to hundreds of characters of
        query string. The host is what tells a reader where the link goes; the
        rest is machinery (brief 35) — including any credentials the address
        carries, which is why this is the parsed hostname and not the authority
        (`app.core.web_addresses.display_host`).
        """
        return display_host(self.url)

    @classmethod
    def _host_terms(cls, url: str) -> list[str]:
        """A single address, reduced to the words somebody would search for."""
        host = display_host(url)
        if not host:
            return []
        labels = [part for part in host.split(".") if part and part != "www"]
        return [host, *labels[:-1]] if len(labels) > 1 else [host]

    @property
    def link_search_terms(self) -> list[str]:
        """Every stored address's host, and each of its labels.

        The host alone is not enough. PostgreSQL tokenises
        ``survey.alchemer.example`` as one ``host`` token, so somebody typing
        the vendor's name finds nothing — which is precisely the search the
        column exists to answer. The labels are indexed beside the whole host
        so both work, and ``www`` and the public suffix are dropped because
        they match everything (Agent-F brief 47).

        **The host, and never the query string.** A campaign address carries
        recipient ids and one-time tokens after the ``?``; indexing those would
        put somebody's unsubscribe key into a search field and answer queries
        nobody meant to ask. The three columns are read the same way for the
        same reason, so a provider link is findable by its provider's name and
        by nothing else (docs/adr/0027, amended 2026-09-12).

        **Nor the userinfo, nor the port.** Both live in the URL's authority
        beside the host, and `display_host` is what separates them; before it, this
        list was built from `netloc` and a link carrying basic-auth credentials
        indexed the password as a matchable token (red-team finding F-2).
        """
        terms: list[str] = []
        for url in (self.url, self.smaily_url, self.alchemer_url):
            terms.extend(self._host_terms(url))
        return list(dict.fromkeys(terms))


class MatterWebsiteOverviewQuerySet(RemovableQuerySet):
    def visible_to(self, user: object | None) -> MatterWebsiteOverviewQuerySet:
        """The only supported entry point for reading website overviews.

        Scoped **and** de-removed here rather than at the call sites, because
        removal is a business-visibility decision in exactly the sense
        authorization is: a row a lawyer took off the file must be absent from
        every list, count, projection and export, and a filter written at a call
        site is a filter the next call site forgets (docs/adr/0102).
        """
        scoped = apply_scope(self, child_visibility_q(scope_for_user(user)))
        return scoped.live()

    def planned(self) -> MatterWebsiteOverviewQuerySet:
        return self.filter(status=WebsiteOverviewStatus.PLANNED)

    def published(self) -> MatterWebsiteOverviewQuerySet:
        return self.filter(status=WebsiteOverviewStatus.PUBLISHED)


class MatterWebsiteOverview(VisibilityInheritingModel, RemovableRecord):
    """`Ülevaade / uudis` — this Matter, written up somewhere the public can read it.

    A lawyer finishing a round of work frequently decides that it should be
    written up: an overview for the membership on the Chamber's own site, or a
    news item somewhere else. Until now the file had nowhere to hold that: the
    intention lived in somebody's head until the page appeared, and the
    published address lived in a browser history. The question «did we ever
    write this up, and where is it» had no answer on the Teema.

    So it is a record with three states and two columns. `Plaanis` says the
    write-up is owed and carries neither an address nor a date, because neither
    exists yet. `Avaldatud` says it happened and carries the address; the day it
    went up is recorded when somebody knows it and left unknown when nobody does
    (docs/adr/0089 §8). `Tühistatud` says the plan was dropped, which is part of
    the file rather than something to delete (docs/adr/0081).

    One activity, and no kind column
    --------------------------------
    The record was `Kodulehe ülevaade` and could point only at koda.ee. It is
    now neutral, and **there is deliberately no type selector**: an overview and
    a news item are the same act — this file, published where somebody can read
    it — and the only thing that distinguishes them is the address, which the
    row already carries. A `kind` here would be a question asked at planning
    time, when the answer is not yet known, and every consumer would then have
    to branch on a value nobody could correct (docs/adr/0085 §1).

    What it is not
    --------------
    Not a `Märge`: a note is narrative, and «ülevaade on plaanis» written as
    prose is a sentence nothing can ask a question of. Not a `Document`: nothing
    is uploaded here and a published web page is not the evidence store.
    Not `Tulemuse tõend` and not a `Submission`: a summary written for the
    membership is not the Chamber's formal outbound opinion, and folding it into
    that vocabulary would corrupt every submission statistic. Not a `Töövõit`:
    publishing a page is not a claim that anything was won. Not a `NextAction`
    and not a deadline: an overview that is owed is not a dated instruction, and
    a column that generated a task would make every Matter with a plan on it
    look late (docs/adr/0081 §4).

    Zero, one or many
    -----------------
    A Matter may carry none, one, or several. A long proceeding is written up
    more than once, and there is deliberately no uniqueness on ``matter``. The
    one uniqueness there *is* guards against the same address being filed twice
    on one Matter, which is a duplicate record rather than a second overview.

    Removal
    -------
    Create, publish, cancel and correct. A plan that was called off is
    cancelled and says so; a wrong address is corrected, not replaced by a new
    row; a record that should never have been on this file comes off it with
    `Kustuta`, as a `MatterEngagement` does (docs/adr/0102).
    """

    matter = models.ForeignKey(
        Matter,
        on_delete=models.CASCADE,
        related_name="website_overviews",
        verbose_name="teema",
    )
    status = models.CharField(
        max_length=16,
        choices=WebsiteOverviewStatus.choices,
        default=WebsiteOverviewStatus.PLANNED,
        db_index=True,
        verbose_name="olek",
    )
    #: `Ülevaade` or `Uudis` (docs/adr/0142 §C). Empty on a record from before
    #: the column — `effective_kind` reads those from the address where it can.
    kind = models.CharField(
        max_length=16,
        choices=WebsiteOverviewKind.choices,
        blank=True,
        default="",
        db_default="",
        verbose_name="liik",
    )
    #: Where the published overview actually is. Empty until it is published,
    #: and empty forever on a plan that was dropped — the constraints below say
    #: so in the database rather than only in the service, because a URL on a
    #: record that claims nothing was published is a link a reader would follow.
    url = models.URLField(
        max_length=WEBSITE_OVERVIEW_URL_MAX_LENGTH, blank=True, verbose_name="link"
    )
    #: The day the overview or news item went up, as a person states it —
    #: **optional, including on a published row**.
    #:
    #: `NULL` means *unknown*, and unknown is an ordinary answer rather than an
    #: incomplete record. Lawyer testing in September 2026 found the commonest
    #: real case to be an address pasted out of a search result, a mail or a
    #: colleague's message, where the page plainly exists and the day it went up
    #: is not on the page, not remembered and not worth a hunt. The rule that
    #: required a date made those saves refuse, so what people actually filed
    #: was today — a date nobody had checked, on the one column that is the
    #: person's own statement (docs/adr/0089 §8, replacing docs/adr/0081 §2's
    #: date requirement and withdrawing docs/adr/0085 §3).
    #:
    #: **Never stamped by the server, and never defaulted on screen.** Nothing
    #: anywhere derives this from ``created_at``, from ``published_at``, from
    #: ``status_changed_at`` or from the clock, and no form offers today in the
    #: box either: a date the application proposed is a date somebody accepts
    #: without checking, which is how an invented day becomes the file's own
    #: statement. Published *by URL* and *published on a known day* are two
    #: different facts, and only the first is required to record a publication
    #: (docs/adr/0078 §2, docs/adr/0089 §8).
    #:
    #: Rows stored before 2026-09-17 are left exactly as they are. Some of them
    #: carry today's date because the old panel proposed it; there is no stored
    #: provenance that distinguishes those from a date somebody typed, so
    #: nothing guesses (docs/adr/0089 §9).
    published_on = models.DateField(null=True, blank=True, verbose_name="avaldamise kuupäev")
    #: `Pealkiri` — what the published page is called, in the person's words.
    #:
    #: **Optional, and empty is the ordinary value.** One file is often written
    #: up more than once — «Koja seisukoht … VTK kohta», then «… eelnõu kohta» —
    #: and a closed `Teema käik` row shows only its headline and its day, so two
    #: write-ups used to read as two identical `Ülevaade / uudis` lines until
    #: somebody followed the links (JUR-CASE-07, docs/adr/0127 §1, narrowing
    #: docs/adr/0081 §2 and docs/adr/0085 §1).
    #:
    #: Asked when a page is recorded as published and when it is corrected,
    #: never on a plan: a plan has no page yet, so a name for it would be a name
    #: for nothing. Nothing derives it — not from the address, the page or the
    #: Matter — and no stored row is backfilled. A database default as well as a
    #: Python one: the release still serving while this column is added inserts
    #: plans without naming it.
    title = models.CharField(
        max_length=WEBSITE_OVERVIEW_TITLE_MAX_LENGTH,
        blank=True,
        default="",
        db_default="",
        verbose_name="pealkiri",
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="planned_website_overviews",
        verbose_name="lisas",
    )
    #: Who recorded the publication, and when they recorded it — which is a
    #: different fact from ``published_on``, the day the page appeared. A
    #: correction months later changes the second and never the first.
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="published_website_overviews",
        verbose_name="avaldamise kirjutas",
    )
    published_at = models.DateTimeField(null=True, blank=True, verbose_name="avaldatuks märgitud")
    cancelled_at = models.DateTimeField(null=True, blank=True, verbose_name="tühistatud")
    #: When this record last moved between states, whichever state that was.
    #: The same column `MatterWorkVictory` keeps for the same purpose.
    status_changed_at = models.DateTimeField(default=timezone.now, verbose_name="oleku muutus")

    objects = MatterWebsiteOverviewQuerySet.as_manager()

    class Meta:
        verbose_name = "ülevaade / uudis"
        verbose_name_plural = "ülevaated / uudised"
        # Newest publication first, and a row with no publication date sorts
        # *last* rather than first: `NULLS LAST` is what stops a plan reading as
        # though it went up today. The same ordering, for the same reason, as
        # `MatterEngagement` (brief 18).
        #
        # Since docs/adr/0089 §8 a *published* row may also have no date, and it
        # sorts into that same tail — behind every dated publication, ordered
        # among its neighbours by `created_at` and then `id`. That is a
        # technical ordering and nothing else: it places the row deterministically
        # so a list does not reshuffle between reads, and it states nothing about
        # when the page went up. No surface prints `created_at` as though it
        # were the publication date (docs/adr/0089 §10).
        ordering = [models.F("published_on").desc(nulls_last=True), "-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=WebsiteOverviewStatus.values),
                name="matters_website_overview_status_vocabulary",
            ),
            # **The two halves of «published means published».** An overview in
            # that state has an address; one in any other state has neither an
            # address nor a date. Written as a single implication each way so
            # that no row can exist claiming a publication with nothing to show,
            # and none can carry a link while saying it was never published.
            #
            # **The date is no longer half of the first implication**, and that
            # is docs/adr/0089 §8 replacing docs/adr/0081 §2. A page is
            # published because it is up at an address a reader can open, not
            # because somebody knows which day it went up — and the constraint
            # that conflated the two was refusing ordinary saves whose only
            # defect was an honest «I do not know», which people answered by
            # filing today. `published_on` stays nullable and stays free of any
            # default; what it means when it is `NULL` is *unknown*, which is a
            # fact this file may now hold.
            #
            # The other direction is untouched: a `PLANNED` or `CANCELLED` row
            # still carries neither, because a date on a record claiming nothing
            # was published is a date about nothing.
            models.CheckConstraint(
                condition=(~models.Q(status=WebsiteOverviewStatus.PUBLISHED) | ~models.Q(url="")),
                name="matters_website_overview_published_has_link",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status=WebsiteOverviewStatus.PUBLISHED)
                    | models.Q(url="", published_on__isnull=True)
                ),
                name="matters_website_overview_unpublished_has_neither",
            ),
            # A published row records when the publication was written down, and
            # a cancelled one when the plan was dropped. `published_by` and the
            # actor behind a cancellation are deliberately *not* required by the
            # database: a later reviewed import may carry a decision whose author
            # is not a user of this system, exactly as
            # `intelligence_work_victory_confirmed_has_timestamp` allows.
            models.CheckConstraint(
                condition=(
                    ~models.Q(status=WebsiteOverviewStatus.PUBLISHED)
                    | models.Q(published_at__isnull=False)
                ),
                name="matters_website_overview_published_has_timestamp",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(status=WebsiteOverviewStatus.CANCELLED)
                    | models.Q(cancelled_at__isnull=False)
                ),
                name="matters_website_overview_cancelled_has_timestamp",
            ),
            # The only uniqueness this record needs, and it is not on `matter`:
            # a Matter may be written up several times. What must not happen is
            # one address filed twice against one Matter, which is not a second
            # overview but the same one recorded twice — and it is scoped to
            # PUBLISHED rows because every other row has an empty `url`, and
            # three plans on one Matter are three legitimate rows.
            #
            # **Live** published rows: a row taken off the file (`removed_at`)
            # holds no address, because recording the same page again is the
            # documented repair for a removal made in error (docs/adr/0102 §2).
            # Removal kept the slot until ENG-025, so the address could never be
            # recorded on that Matter again.
            models.UniqueConstraint(
                fields=["matter", "url"],
                condition=models.Q(status=WebsiteOverviewStatus.PUBLISHED, removed_at__isnull=True),
                name="matters_website_overview_one_row_per_published_link",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    visibility_override__in=["", Visibility.NORMAL, Visibility.RESTRICTED]
                ),
                name="matters_website_overview_visibility_vocabulary",
            ),
        ]
        indexes = [
            # The planned strip's own question — «what does this Matter still
            # owe the website» — and the one closure asks when it cancels them.
            models.Index(fields=["matter", "status"], name="matters_weboverview_mat_stat"),
            # And the chronology's, which reads one Matter's overviews in the
            # model's own order. The pair `MatterEngagement` keeps on
            # `(matter, -occurred_on)`, for the same read.
            models.Index(fields=["matter", "-published_on"], name="matters_weboverview_mat_pub"),
        ]

    def __str__(self) -> str:
        return f"{self.get_status_display()}: {self.matter_id}"[:120]

    def parent_visibility(self) -> str:
        return self.matter.visibility

    @property
    def revision_token(self) -> str:
        """Which version of this record a rendered form was filled from.

        ``updated_at``, for the reasons `personal_note_revision` gives: `auto_now`
        sets it on every write, PostgreSQL stores it to the microsecond so two
        saves cannot share one, and having it costs no migration.

        A property on the record rather than only a function in the service,
        because both a template and the service need the token and a second
        spelling of it — a `date:"c"` in the template, say, which renders in the
        *reader's* timezone — would produce a different string for the same row
        and refuse every save. `app.matters.website_overview_services.website_overview_revision`
        is the service-side name and returns exactly this.
        """
        return self.updated_at.isoformat()

    @property
    def is_planned(self) -> bool:
        return self.status == WebsiteOverviewStatus.PLANNED

    @property
    def is_published(self) -> bool:
        return self.status == WebsiteOverviewStatus.PUBLISHED

    @property
    def is_cancelled(self) -> bool:
        return self.status == WebsiteOverviewStatus.CANCELLED

    @property
    def chronology_date(self) -> str:
        """What the chronology's date cell says about this row, in one place.

        The day this record states, or the words «Kuupäev teadmata» when it
        states none. **Never** ``created_at``: that places the row and never
        describes it, and printing it here would say the page went up on the
        day somebody typed the address in — a fact about somebody else's
        website, invented by this application (docs/adr/0089 §10).

        A property on the record because two renderings need the same string:
        `projected_milestones` builds the chronology row, and
        `website_overview_link.html` swaps this one cell out of band when a
        correction changes or clears the date. A second spelling of it would be
        a second place for the two to disagree — which is the reasoning
        `revision_token` gives for living here rather than in a template.
        """
        from app.matters.timeline import WEBSITE_OVERVIEW_DATE_UNKNOWN

        if self.published_on is None:
            return WEBSITE_OVERVIEW_DATE_UNKNOWN
        return format_estonian_date(self.published_on)

    #: What the link on the `Teema käik` row says (docs/adr/0121 §5).
    #:
    #: The link carries the name of what it opens — the way a `Kaasamine`'s
    #: reads `Smaily` and `Alchemer` — rather than a path cut at 72 characters.
    #: A `Pealkiri`, where the record has one, is the row's headline
    #: (`headline`), not the link's text: the link still says what kind of page
    #: it opens, and the title is not printed twice on one row (docs/adr/0127 §1).
    #: The address is not lost: it is the link's `title`, the rest of its
    #: accessible name (so three write-ups on one file are still told apart,
    #: docs/adr/0105 §3) and the box `Muuda` opens with.
    LINK_LABEL = "Ülevaade / uudis"

    @property
    def effective_kind(self) -> str:
        """The stored kind, or — for a row from before it was stored — the
        kind its koda.ee address states; ``""`` when neither says."""
        from app.matters.publication_kind import classify_publication_url

        return self.kind or classify_publication_url(self.url)

    @property
    def link_label(self) -> str:
        """`Ülevaade`, `Uudis`, or `Ülevaade / uudis` where the kind is unknown."""
        kind = self.effective_kind
        if kind:
            return WebsiteOverviewKind(kind).label
        return self.LINK_LABEL

    @property
    def headline(self) -> str:
        """What the `Teema käik` row's one line says: the kind, and the page's name.

        ``Ülevaade / uudis: <pealkiri>`` when the record has a title, and the
        kind alone when it has none — which is every row recorded before
        docs/adr/0127, unchanged. The same `Kind: name` shape a `Kaasamine`
        headline has, because a closed row shows nothing but this line and its
        day, and two write-ups of one file must be told apart there without
        opening either (JUR-CASE-07).

        A property on the record, for `chronology_date`'s reason: the chronology
        builds the row with it and `website_overview_link.html` swaps the same
        line out of band after a correction renames the page.
        """
        # `Ülevaade – <pealkiri>` / `Uudis – <pealkiri>` since the kind is
        # stored (docs/adr/0142 §C); a row of unknown kind keeps its old line.
        # A title that already opens with the kind — «Koduka ülevaade: …»,
        # «Uudis: …» — names it once: «Ülevaade: …» (app/matters/headlines.py,
        # owner's UX corrections 2026-10-26). Display only; `title` is untouched.
        from app.matters.headlines import SOURCE_WORDS, kind_and_title

        if not self.effective_kind:
            # No stored kind, but a title that names one — «Koduka ülevaade: …»,
            # «Uudis: …» — reads that kind once rather than «Ülevaade / uudis:
            # Koduka ülevaade: …» (review of #555). Display only.
            for named in ("Ülevaade", "Uudis"):
                once = kind_and_title(
                    named, self.title or "", separator="\0", source_words=SOURCE_WORDS
                )
                if "\0" not in once and once != named:
                    return once
            return f"{self.LINK_LABEL}: {self.title}" if self.title else self.LINK_LABEL
        return kind_and_title(self.link_label, self.title or "", source_words=SOURCE_WORDS)

    #: How long the printed address may run before it is cut.
    #:
    #: A published page's address is usually short — `koda.ee/uudised/<slug>` —
    #: and a few carry a query string that doubles it. The cut is a *display*
    #: bound and never touches `url`, which is what the link actually follows.
    LINK_DISPLAY_MAX = 72

    @property
    def link_display(self) -> str:
        """The address itself, as the chronology prints it.

        **The link is the link, and the row says nothing else about it**
        (docs/adr/0105 §3). This row used to read `Avaldatud` on one line and
        `Ava ülevaade või uudis` on the next: a status that the chronology
        already implies — a cancelled plan is the only one that says its state
        out loud — and a label naming what a link is for, in place of the one
        thing a reader wants, which is where it goes.

        Three parts of the stored string are left out and each for its own
        reason:

        * **the scheme.** `https://` is on every one of them and tells a reader
          nothing about which page this is;
        * **any userinfo.** `normalize_website_overview_url` has refused
          `user:pw@host` on the way in since docs/adr/0081 §3, so this is for a
          historical row alone — and a credential printed on a page and copied
          into everybody's browser history is exactly what red-team finding F-2
          closed on `app.core.web_addresses.display_host`;
        * **a trailing slash**, which is punctuation rather than address.

        Everything else is printed as stored, host and path and query: a
        displayed address a reader cannot match against the page they land on is
        a worse answer than a long line. Over :data:`LINK_DISPLAY_MAX` it is cut
        and marked `…`, so the *cut* is visible rather than silent.

        A record with no address answers with the empty string, and the template
        renders no link at all — a `Plaanis` or `Tühistatud` overview has none.
        """
        url = (self.url or "").strip()
        if not url:
            return ""
        from urllib.parse import urlsplit

        try:
            parts = urlsplit(url)
            host = parts.hostname or ""
        except ValueError:
            # A malformed authority. Unparseable is not a crash on a read path,
            # and the fallback prints nothing that could be credentials.
            return ""
        if not host:
            return ""
        shown = host + parts.path
        if parts.query:
            shown = f"{shown}?{parts.query}"
        if parts.fragment:
            shown = f"{shown}#{parts.fragment}"
        shown = shown.rstrip("/") or host
        if len(shown) > self.LINK_DISPLAY_MAX:
            return shown[: self.LINK_DISPLAY_MAX - 1] + "…"
        return shown


class MatterExternalPositionQuerySet(RemovableQuerySet):
    def visible_to(self, user: object | None) -> MatterExternalPositionQuerySet:
        """The only supported entry point for reading external positions.

        Scoped **and** de-removed here rather than at the call sites, because
        removal is a business-visibility decision in exactly the sense
        authorization is: a row a lawyer took off the file must be absent from
        every list, count, projection and export, and a filter written at a call
        site is a filter the next call site forgets (docs/adr/0102).

        **And never more visible than the round it answers** (docs/adr/0162):
        the round's restriction is read live, so a reply filed before replies
        inherited it is hidden from the readers the round excludes.
        """
        scoped = apply_scope(self, external_position_visibility_q(scope_for_user(user)))
        return scoped.live()


class MatterExternalPosition(VisibilityInheritingModel, RemovableRecord):
    """`Väline seisukoht` — what somebody else said about this Matter, on file.

    A ministry publishes a press release, an association sends its position
    paper, a member organisation answers a consultation in writing. The file has
    had nowhere to keep any of it: the address lived in a browser history and
    the PDF lived in a mail folder, so the question «kes on selle kohta midagi
    öelnud, ja kus see on» had no answer on the Teema (docs/adr/0084).

    So it is factual reference material and nothing more: **who** said it, a
    **source** a colleague can open, and — when it is known — **when** they said
    it.

    What it is not
    --------------
    Not Koda's own opinion and not a `Submission`: recording what a ministry
    published is the opposite claim from the Chamber having sent something, and
    folding the two together would corrupt every submission statistic. Not a
    `Töövõit`: somebody else's position is not a claim that anything was won,
    and a position *against* Koda is exactly as ordinary a record as one for it.
    Not a `NextAction` and not a deadline: an external position is something
    that already happened, so it creates no work, moves no
    `Matter.response_deadline` and makes no Matter read as late. Not a
    `Kaasamine`: an engagement records that Koda **asked**, and this records
    that somebody else **said** — the round and the answer are two facts, which
    is why :attr:`engagement` relates them rather than merging them. And not a
    `Märge`: «Rahandusministeerium avaldas oma seisukoha» written as prose is a
    sentence nothing can ask a question of.

    The source minimum
    ------------------
    A position with no source is hearsay on a file, so **one of three** is
    required: the written :attr:`summary` — what the organisation actually
    said, in their words or a faithful paraphrase of them — a public ``url``,
    or an attached `Document` through the ordinary `DocumentLink`
    architecture. Any one of them alone is enough and any combination is
    ordinary.

    The commonest feedback a department receives has neither a file nor a
    public address: a member association answers a consultation in two
    sentences by e-mail, or a ministry official says something on the telephone
    that is worth recording against the file. Refusing those was refusing to
    record ordinary feedback, and what it actually bought was a fabricated
    source — a made-up description or a URL pointing at something else — which
    is worse than the record it was protecting (docs/adr/0084 §3, amended
    2026-09-16).

    Two of the three are columns on this row and the third is a row in another
    table, so the rule still cannot be a `CHECK`: a constraint sees one row and
    cannot count `documents_documentlink`. It lives in
    `app.matters.external_position_services._external_position_source`, called by
    `record_external_position` before the insert and by
    `correct_external_position` under the row lock, which are the two doors a
    person's save comes through.

    Zero, one or many
    -----------------
    A Matter may carry none, one, or several — including several from the same
    `Organisation`, which is the ordinary case when a ministry states a position
    twice in a long proceeding. There is deliberately no uniqueness on
    ``(matter, organisation)`` and none on ``(matter, url)``: two positions may
    genuinely be published at one address (a page that carries both), and a
    constraint refusing that would make the second one unrecordable.

    Removal
    -------
    Create, correct, and take off the file with `Kustuta`, like
    `MatterEngagement`. The removed row stays stored: what the file recorded and
    who recorded it is part of the audit trail (docs/adr/0102).
    """

    matter = models.ForeignKey(
        Matter,
        on_delete=models.CASCADE,
        related_name="external_positions",
        verbose_name="teema",
    )
    #: **Whose position this is**, from the one shared catalogue that already
    #: answers `Saatja` and `Adressaat` (docs/adr/0063, docs/adr/0073).
    #:
    #: **Required for a discovered position and optional for received
    #: feedback**, which is the one asymmetry :attr:`provenance` introduces
    #: (docs/adr/0091 §3.3, as relaxed by docs/adr/0101). A ministry's published
    #: opinion with no author is an anonymous claim on a professional file and
    #: stays refused.
    #:
    #: Received feedback is the other case, and it started out allowing a
    #: :attr:`source_label` instead — «Liikmete küsitlus» for a survey of 234
    #: companies that has no single author. Real use showed that was still one
    #: answer too many: a lawyer writing down what somebody told them on the
    #: phone has neither a catalogue row nor a name for a collection, and the
    #: form refusing to save until one of them was invented is what put invented
    #: names on files. So for `RECEIVED` the record may name nobody, and the
    #: absence is the truth rather than a gap to fill.
    #:
    #: The record still cannot be empty: `EXTERNAL_POSITION_NEEDS_SOURCE` means
    #: a position, a link or a file is always there. What is optional is *whose*
    #: it was.
    #:
    #: Nothing about a *named* position is weakened. The ordinary record still
    #: carries the catalogue's own row, `PROTECT` still refuses to lose an
    #: institution a Matter cites, and the two correction doors ask the same
    #: question again against what the save would result in.
    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="matter_external_positions",
        verbose_name="organisatsioon",
    )
    #: How this position reached the file — `Meile saadetud tagasiside`,
    #: `Teiste arvamus`, or `Täpsustamata` for the rows that predate the
    #: question.
    #:
    #: The distinction the first lawyer test asked for, as **structured data and
    #: never an inference**: not the presence of a `Kaasamine` link, not whether
    #: an organisation was named, not whether a URL was given and not whether a
    #: file was attached. Every one of those combinations occurs under both
    #: values — a ministry does answer consultations, and a member company's
    #: position paper does get found on its website — so every inference from
    #: them is wrong for some real record (lawyer feedback 12, docs/adr/0091 §3).
    #:
    #: `LEGACY` by default, which is what a caller that does not say means and
    #: what every row written before this column existed says. **Nothing is
    #: backfilled**: the two readings a migration could have made are exactly the
    #: inferences above, and an unknown provenance is better than a manufactured
    #: one (docs/adr/0091 §3.4).
    #:
    #: Indexed, because the chronology and the two panels read one Matter's
    #: positions by provenance and the department will ask «what came back to us
    #: on this file» as a list.
    provenance = models.CharField(
        max_length=16,
        choices=ExternalPositionProvenance.choices,
        default=ExternalPositionProvenance.LEGACY,
        db_index=True,
        verbose_name="päritolu",
    )
    #: `Allikas` — what to call a collection of answers that has no one author.
    #:
    #: «Tööstusettevõtete küsitlus», «Liikmete kirjavastused». Optional, and
    #: **only meaningful on received feedback**: a discovered position has an
    #: author by definition, and a label beside a named ministry would be a
    #: second name for a body the catalogue already names
    #: (`matters_external_position_label_is_received`).
    #:
    #: It is not a title and not a summary. It names where the answers came
    #: from, so that a reader scanning the chronology sees «Meile saadetud
    #: tagasiside: Tööstusettevõtete küsitlus» rather than a row whose author
    #: cell is empty (docs/adr/0091 §3.3).
    source_label = models.CharField(
        max_length=EXTERNAL_POSITION_SOURCE_LABEL_MAX_LENGTH,
        blank=True,
        verbose_name="allikas",
    )
    #: Where the position was published, when it was published anywhere.
    #:
    #: Optional on its own, and one of the three answers to the source rule in
    #: the class docstring — a position whose `Seisukoht` says what the
    #: organisation wrote needs no address at all. `http` and `https` only,
    #: refused rather than
    #: truncated past :data:`EXTERNAL_POSITION_URL_MAX_LENGTH`, and checked by a
    #: parsed host so that an address whose «host» is nothing but credentials
    #: cannot be stored (`normalize_external_position_url`).
    url = models.URLField(
        max_length=EXTERNAL_POSITION_URL_MAX_LENGTH, blank=True, verbose_name="link"
    )
    #: `Seisukoha kuupäev` — the day the other organisation stated it.
    #:
    #: Optional, because a position found months later frequently carries no
    #: date a reader could defend, and «kuupäev teadmata» is a fact this column
    #: has to be able to hold. **Nothing derives it**: not `created_at`, not the
    #: engagement it answers, not the day somebody typed it in. A date the
    #: application invented is a date nobody can correct, because nobody knows
    #: it is wrong (docs/adr/0078 §2).
    stated_on = models.DateField(null=True, blank=True, db_index=True, verbose_name="kuupäev")
    #: How exactly :attr:`stated_on` is known — `Täpne päev`, `Kuu`, `Kvartal`
    #: or `Aasta`.
    #:
    #: The same reasoning that took `Kaasamise kuupäev` off docs/adr/0079 §11's
    #: exact-only list in docs/adr/0082, and the stronger case: this is a
    #: statement about *somebody else's* timetable, which is exactly what §11's
    #: list excludes. A position remembered as «kevadel 2019» had two answers
    #: before this column — an invented day or an empty field — and both are
    #: worse than the one the person actually has.
    #:
    #: The stored value is the **anchor**: the first day of the period, which
    #: exists so a month has a place in a sort and is never a day anybody named.
    #: :attr:`display_date` is the only supported way to write it down
    #: (docs/adr/0079 §2, §3).
    stated_on_precision = models.CharField(
        max_length=16,
        choices=DatePrecision.choices,
        default=DatePrecision.EXACT,
        verbose_name="kuupäeva täpsus",
    )
    #: `Seisukoht` — what the other organisation actually said, in writing.
    #:
    #: Optional on its own and one of the three answers to the source rule
    #: above: a position recorded here and nowhere else is a complete record,
    #: because a two-sentence reply by e-mail is the commonest feedback a
    #: department gets and it has neither a file nor a published address.
    #:
    #: It is a faithful record of somebody else's words and never this office's
    #: reading of them: nothing extracts it, nothing generates it, nothing
    #: indexes it, nothing summarises the linked document into it, and no
    #: stance vocabulary is derived from it (docs/adr/0084 §2, §6).
    summary = models.TextField(blank=True, verbose_name="seisukoht")
    #: `Juristi märkus` — this office's own reading of what the other
    #: organisation said.
    #:
    #: «Nende põhjendus ei arvesta liikmete kulumõjuga» is a lawyer's
    #: professional comment, and before this column it had two homes: appended to
    #: :attr:`summary`, where it became part of what the ministry was recorded as
    #: having said, or a separate `Märge` that then said nothing about which
    #: position it was about. The first is the serious one — a file that
    #: attributes this office's criticism to the body it is criticising is a file
    #: that lies about a professional record (lawyer feedback 12,
    #: docs/adr/0091 §4).
    #:
    #: **Never a source.** `_external_position_source` does not count it, and it
    #: may not: a record whose only content is Koda's opinion of a position
    #: nobody can read is a record of nothing. A position needs the `Seisukoht`,
    #: an address or a file; this is what somebody adds *beside* one of the three.
    #:
    #: **Never merged into the source on any surface.** The chronology prints it
    #: on its own line under its own label, the audit payload records only that it
    #: exists, and the search projection does not read it — so no rendered
    #: result can show this office's words as the other organisation's
    #: (docs/adr/0091 §4, §9).
    lawyer_note = models.TextField(blank=True, verbose_name="juristi märkus")
    #: `Liige` — this particular piece of feedback came from a Chamber member.
    #:
    #: **Record-level and explicitly entered, never derived.** Nothing infers it
    #: from the organisation's name, from the CRM, from the membership registry,
    #: from an address domain, from other feedback on the file or from anything
    #: else about the Matter: the lawyer who filed the answer ticked a box, or
    #: nobody did. That is the whole of what this column claims.
    #:
    #: **And it does not move afterwards.** A member that leaves the Chamber next
    #: year does not make last year's feedback stop having come from a member, so
    #: nothing here is recomputed when membership changes. It is a fact about the
    #: feedback, not a join onto the organisation.
    #:
    #: Meaningful on received feedback alone, which is why the constraint below
    #: refuses it anywhere else: «this came from a member» is an answer to *who
    #: wrote to us*, and a position Koda found published somewhere was not written
    #: to Koda at all. Every row that existed before this column did has `False`,
    #: and `False` here means «not stated» exactly as it means «not a member» —
    #: neither is backfilled from anywhere (docs/adr/0095 §4).
    source_is_member = models.BooleanField(default=False, verbose_name="liikmelt")
    #: `Seotud kaasamine` — the round this position answered, where it answered
    #: one.
    #:
    #: Optional and must stay optional: the commonest external position is
    #: **unsolicited**, published because the ministry chose to publish it, and
    #: a required relation would make that unrecordable. Where it is set it says
    #: something no other column can — that this is a reply to a consultation
    #: Koda ran — and the engagement must belong to the same Matter, which is
    #: refused in the service because a `CHECK` cannot follow a foreign key
    #: (the rule `link_document_to_record` states for the same reason).
    #:
    #: `SET_NULL`: the position is a fact in its own right and survives a round
    #: it happened to answer. Nothing in this product deletes an engagement, so
    #: this is the honest answer to a case that does not arise rather than a
    #: cascade that would silently take factual records with it.
    engagement = models.ForeignKey(
        MatterEngagement,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="external_positions",
        verbose_name="seotud kaasamine",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="recorded_external_positions",
        verbose_name="lisas",
    )

    objects = MatterExternalPositionQuerySet.as_manager()

    #: The scoping rule `app.core.authorization.child_scope_q` reads, so the
    #: places that scope a position without ``visible_to`` (Teema käik's events,
    #: activity, the overview) apply the round half too (docs/adr/0162).
    visibility_rule = staticmethod(external_position_visibility_q)

    class Meta:
        verbose_name = "väline seisukoht"
        verbose_name_plural = "välised seisukohad"
        # Newest first, and a row with no date sorts *last* rather than first:
        # `NULLS LAST` is what stops an undated position reading as though it
        # was stated today. The ordering `MatterEngagement` keeps, for the same
        # reason (docs/adr/0084 §5).
        ordering = [models.F("stated_on").desc(nulls_last=True), "-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(stated_on_precision__in=DatePrecision.values),
                name="matters_external_position_precision_vocabulary",
            ),
            # An unknown date has no precision. `NULL` + `MONTH` would be a
            # period with nothing to qualify, and every surface reading it would
            # have to guess whether to print a period or «kuupäev teadmata» —
            # the rule `_engagement_precision` keeps in Python, stated here in
            # the database because this column is new and can afford it.
            models.CheckConstraint(
                condition=(
                    models.Q(stated_on__isnull=False)
                    | models.Q(stated_on_precision=DatePrecision.EXACT)
                ),
                name="matters_external_position_undated_is_exact",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    visibility_override__in=["", Visibility.NORMAL, Visibility.RESTRICTED]
                ),
                name="matters_external_position_visibility_vocabulary",
            ),
            models.CheckConstraint(
                condition=models.Q(provenance__in=ExternalPositionProvenance.values),
                name="matters_external_position_provenance_vocabulary",
            ),
            # **A position says whose it is.** An organisation, or — for
            # received feedback only — a `source_label` naming the collection
            # of answers it came from. Both is ordinary; neither is not.
            #
            # This *can* be a `CHECK`, unlike the source rule two constraints
            # above it, and the difference is worth stating: all three columns
            # this reads are on this row, while the source rule has to count
            # `documents_documentlink`. So the authorship rule is stated in the
            # database and the source rule is stated in the service, and neither
            # is stated in both (docs/adr/0091 §3.3).
            models.CheckConstraint(
                condition=(
                    models.Q(organisation__isnull=False)
                    | models.Q(provenance=ExternalPositionProvenance.RECEIVED)
                ),
                name="matters_external_position_author_or_label",
            ),
            # `Allikas` is a received-feedback column. A label beside a named
            # ministry would be a second name for a body the catalogue already
            # names, and a label on a `LEGACY` row would be a fact invented by a
            # writer that never had the field.
            models.CheckConstraint(
                condition=(
                    models.Q(source_label="")
                    | models.Q(provenance=ExternalPositionProvenance.RECEIVED)
                ),
                name="matters_external_position_label_is_received",
            ),
            # `Liige` is a received-feedback column too, and for the same kind of
            # reason as `Allikas` one constraint up. «This came from a member» is
            # an answer to *who wrote to us*; a position Koda found published
            # somewhere was not written to Koda, and a `LEGACY` row's writer never
            # had the box. So a `True` on anything but `RECEIVED` is a value that
            # did not come off a page, and the database says so rather than
            # trusting that every future caller will remember
            # (docs/adr/0095 §4).
            models.CheckConstraint(
                condition=(
                    models.Q(source_is_member=False)
                    | models.Q(provenance=ExternalPositionProvenance.RECEIVED)
                ),
                name="matters_external_position_member_is_received",
            ),
        ]
        indexes = [
            # The chronology's own read: one Matter's positions, newest first.
            models.Index(fields=["matter", "-stated_on"], name="matters_extpos_matter_date"),
            # And «what came back to us on this file» — one Matter's positions
            # split by where they came from, which is what the two panels and the
            # grouped chronology read (docs/adr/0091 §3).
            models.Index(fields=["matter", "provenance"], name="matters_extpos_matter_prov"),
            # And «what has this body said on this file», which is the question
            # a reader asks when a Matter carries several.
            models.Index(fields=["matter", "organisation"], name="matters_extpos_matter_org"),
        ]

    def __str__(self) -> str:
        return f"{self.kind_label}: {self.organisation_id or self.source_label}"[:120]

    def parent_visibility(self) -> str:
        return self.matter.visibility

    @property
    def effective_visibility(self) -> str:
        """The Matter's and the position's own, and the round's it answers (docs/adr/0162)."""
        own = super().effective_visibility
        if own != Visibility.RESTRICTED and self.engagement_id is not None:
            from app.core.derived_visibility import restriction_inherited_from

            if restriction_inherited_from(self.engagement) == Visibility.RESTRICTED:
                return Visibility.RESTRICTED.value
        return own

    @property
    def is_received(self) -> bool:
        """Whether somebody gave this to Koda, rather than Koda finding it.

        Read from :attr:`provenance` and from nothing else. `LEGACY` is `False`
        here — a row recorded before the question was asked is not evidence that
        the answer was «discovered», and the two surfaces that care print
        :attr:`kind_label` rather than branching on this (docs/adr/0091 §3.4).
        """
        return self.provenance == ExternalPositionProvenance.RECEIVED

    @property
    def kind_label(self) -> str:
        """What the chronology calls this row — the provenance, in Estonian.

        `Meile saadetud tagasiside`, `Teiste arvamus`, or `Väline seisukoht` for
        a `LEGACY` row. The last one is deliberately the *old* headline rather
        than the enum's own «Täpsustamata»: those rows read exactly as they did
        before this column existed, because nothing about them changed and a file
        that started calling them «täpsustamata» would be announcing a gap
        somebody has to go and fill (docs/adr/0091 §3.4).
        """
        if self.provenance == ExternalPositionProvenance.LEGACY:
            return EXTERNAL_POSITION_LEGACY_HEADLINE
        return str(ExternalPositionProvenance(self.provenance).label)

    @property
    def author_label(self) -> str:
        """Whose position this is, as a name to read.

        The organisation where there is one, the `Allikas` where the answers
        have no single author, and — for neither, which the database refuses on
        a new row and which a `LEGACY` row cannot be in — the empty string. The
        chronology never prints an empty author: `external_position_milestone`
        composes the headline from :attr:`kind_label` and this, and drops the
        separator when this is blank (docs/adr/0091 §3.3).
        """
        organisation = self.organisation
        if organisation is not None:
            return organisation.name
        return self.source_label

    @property
    def revision_token(self) -> str:
        """Which version of this record a rendered correction form was filled from.

        ``updated_at``, for the reasons `entry_revision_token` and
        `MatterWebsiteOverview.revision_token` both give: `auto_now` sets it on
        every write, PostgreSQL stores it to the microsecond so two saves cannot
        share one, and having it costs no migration.
        """
        return self.updated_at.isoformat()

    @property
    def display_date(self) -> str:
        """`Seisukoha kuupäev`, written the way it was actually known.

        The only supported way to put :attr:`stated_on` on a screen. A row
        stored as `2026-10-01` + `MONTH` reads *oktoober 2026* here and must
        read that on every surface that shows it; rendering the stored value
        instead would print `01.10.2026`, which is an anchor and not a day
        anybody named (docs/adr/0079 §2, §3).

        Empty string for a row with no date. What the chronology prints in that
        case is «Kuupäev teadmata», which is a sentence about the file and
        belongs to the surface saying it, not to the model
        (`app.matters.timeline.EXTERNAL_POSITION_DATE_UNKNOWN`).
        """
        return format_at_precision(self.stated_on, self.stated_on_precision)

    @property
    def has_approximate_date(self) -> bool:
        """Whether this position is dated to a period rather than to a day.

        `False` for a row with no date at all: an unknown date is not an
        approximate one, and the two say different things to a reader.
        """
        return self.stated_on is not None and is_approximate(self.stated_on_precision)

    @property
    def link_label(self) -> str:
        """What the chronology calls the link, and never the address itself.

        The parsed host — `rahandusministeerium.ee` — because that is what tells
        a reader where a link goes, and because a raw URL as a row's own text is
        a line a reader has to parse instead of read and the one shape in which
        a look-alike address would be believed. An address this method cannot
        find a host in falls back to `Ava seisukoht`, which says what the
        control is for without claiming anything about where it points
        (docs/adr/0081 §4, docs/adr/0084 §3).

        `app.core.web_addresses.display_host` is the implementation, shared
        rather than copied: it is what drops the userinfo and the port, so a
        link carrying basic-auth credentials cannot put a password into a
        rendered label (red-team finding F-2).
        """
        if not self.url:
            return ""
        return display_host(self.url) or EXTERNAL_POSITION_LINK_FALLBACK


#: What the chronology calls a position recorded before `provenance` existed.
#:
#: The heading those rows have always had. Named here because the model, the
#: chronology and a test all have to agree about it, and because the alternative
#: — printing the enum's own «Täpsustamata» — would be the file announcing a
#: gap in itself that nobody can honestly close (docs/adr/0091 §3.4).
EXTERNAL_POSITION_LEGACY_HEADLINE = "Väline seisukoht"

#: What a `Väline seisukoht`'s link control says when the address has no host to
#: name. Named here because the model, the chronology and a test all have to
#: agree about it, and a sentence spelled twice is a sentence that drifts.
EXTERNAL_POSITION_LINK_FALLBACK = "Ava seisukoht"


class MatterProceduralDevelopmentQuerySet(RemovableQuerySet):
    def visible_to(self, user: object | None) -> MatterProceduralDevelopmentQuerySet:
        """The only supported entry point for reading procedural developments.

        Scoped **and** de-removed here rather than at the call sites, because
        removal is a business-visibility decision in exactly the sense
        authorization is: a row a lawyer took off the file must be absent from
        every list, count, projection and export, and a filter written at a call
        site is a filter the next call site forgets (docs/adr/0102).
        """
        scoped = apply_scope(self, child_visibility_q(scope_for_user(user)))
        return scoped.live()


class MatterProceduralDevelopment(VisibilityInheritingModel, RemovableRecord):
    """`Menetluse areng` — one step the external procedure took.

    «Ministeerium saatis eelnõu uue versiooni», «Eelnõu läks
    Justiitsministeeriumisse», «Valitsus kiitis eelnõu heaks», «Eelnõu jõudis
    Riigikokku», «Seadus võeti vastu», «Määrus jõustus».

    It is the file's answer to *what happened to this proceeding, and when*, and
    it is the fact that made a Matter read as finished the moment Koda's opinion
    went out: the procedure does not stop when the Chamber answers, and until
    this record existed there was nowhere to say so. Lawyers were opening new
    Matters for the same proceeding (lawyer feedback 14, docs/adr/0091 §5).

    Why it is a record and not an `Entry`
    -------------------------------------
    This was an `Entry` of a new `EntryKind` for one round, on the reasoning that
    a procedural development is a dated, attributable sentence about something
    that happened — which the authored chronology already is. That reasoning is
    sound about the *shape* and wrong about three things the fact actually needs,
    and the Package D discovery is what proved it: an incoming development cannot
    be **projected truthfully** from an `Entry`.

    * **The date has to be allowed to be unknown.** `Entry.occurred_at` is
      `NOT NULL` and has been since the foundational schema — every chronology
      reader, the `-occurred_at` ordering and the timeline's pagination depend on
      it. A development learned about from a third party months later frequently
      has no day anybody could defend, and the two answers an `Entry` left were an
      invented day or no record at all. Here the date is nullable and carries its
      precision, like every other period on this product (docs/adr/0079).
    * **The lawyer's own note is a second field.** An `Entry` has one `body`, so
      «Ministeerium saatis uue versiooni» and «see tähendab, et meie tähtaeg
      nihkub» had to become one sentence — the same conflation docs/adr/0091 §4
      refuses for a `Väline seisukoht`, arriving on the other record.
    * **A projection needs a title it did not have to parse.** Package D reads
      these into one substantive history, and an `Entry` offers prose: deriving
      «what happened» from the first sentence of a `body` is exactly the guessing
      this repository refuses everywhere else.

    So: beside `MatterEngagement`, `MatterWebsiteOverview` and
    `MatterExternalPosition` in `app.matters`, with its own service functions and
    its own audit events. **No new framework.** It is a Matter child record
    written through named use cases exactly like every other structured fact on
    this page; the launcher, the lock discipline, the visibility inheritance, the
    evidence pipeline, the audit model and the chronology projection are all the
    existing ones.

    What it deliberately is not
    ---------------------------
    Not a `MatterImportantDate`: that is a milestone somebody **announced**, for a
    date still ahead, and this is a step that has already been taken. Not a
    `Submission`, which is what Koda *sent*. Not a `NextAction`: a development is
    something that happened, and a record that generated work would make every
    Matter carrying one read as owing something — the rule docs/adr/0078 §3 and
    docs/adr/0084 §1 both keep. It *may* be saved together with a next action and
    a stage change, and that is one atomic operation over three canonical
    services, not three columns on this row (`add_procedural_development`).

    **The stage it moved the file to is not copied here.** `Matter.stage` is where
    the file stands and `MATTER_STAGE_CHANGED` is the history of it moving; a copy
    on this row would be a second place for the same fact and therefore a second
    thing that can disagree. What ties the two together is the operation
    identifier both writes share (`app.audit.operations`).

    **Nothing is inferred from a `Menetluse link`.** Package B's procedural links
    are references — where a proceeding lives — and a reference is not an event.
    The association between the two is a pointer somebody sets, never a derivation
    (docs/adr/0091 §5.6).

    Removal
    -------
    Create, correct, and take off the file with `Kustuta`, like
    `MatterEngagement` and `MatterExternalPosition`. The removed row stays
    stored, with who recorded it and who removed it (docs/adr/0102).
    """

    matter = models.ForeignKey(
        Matter,
        on_delete=models.CASCADE,
        related_name="procedural_developments",
        verbose_name="teema",
    )
    #: `Mis juhtus` — one line naming the step the procedure took.
    #:
    #: Bounded rather than free prose, because this is the line a reader scans a
    #: year of chronology by and the line Package D projects into one substantive
    #: history — the detail goes in :attr:`note` and the paper goes in the
    #: attachments.
    #:
    #: **Optional since docs/adr/0105 §4, and it was the one required field.**
    #: `+ Märge` is the control a lawyer reaches for most, and what they reach for
    #: it with is not always a sentence: sometimes it is the paper that just
    #: arrived, sometimes the file moving to `Riigikogus`, sometimes only «vaatan
    #: uue versiooni üle, 25.09». Each of those is a whole record of something,
    #: and requiring a headline for it made the form refuse a save whose content
    #: was complete — so the person typed a sentence restating the file they had
    #: just attached.
    #:
    #: **A blank title is nothing, and the row says so rather than inventing
    #: one.** The chronology headline falls back to the word `Märge` in the
    #: *presentation* layer (`app.matters.timeline.development_milestone`);
    #: nothing derives a title from the note, the filename, the stage or the next
    #: step, which is the prose-matching this repository refuses everywhere.
    #:
    #: What still cannot be saved is a `Märge` holding **nothing at all** — no
    #: sentence, no file, no stage and no next step. That rule belongs to the
    #: operation rather than to this column, because it spans four services
    #: (`app.matters.workspace.add_procedural_development`).
    title = models.CharField(max_length=500, blank=True, verbose_name="sündmus")
    #: When it happened, as far as anybody knows.
    #:
    #: **Optional, and that is the whole reason this is not an `Entry`.** A
    #: development learned about from a third party months later frequently has no
    #: day anybody could defend, and «kuupäev teadmata» is a fact the file has to
    #: be able to hold. Nothing derives it: not `created_at`, not the day somebody
    #: typed it in, not the stage change saved beside it (docs/adr/0078 §2).
    occurred_on = models.DateField(null=True, blank=True, db_index=True, verbose_name="kuupäev")
    #: How exactly :attr:`occurred_on` is known — `Täpne päev`, `Kuu`, `Kvartal`
    #: or `Aasta`.
    #:
    #: The same four precisions, through the same composer, as every other period
    #: on this product. A government sitting remembered as «oktoobris» had two
    #: answers before this column — an invented day or an empty field — and both
    #: are worse than the one the person has.
    #:
    #: The stored value is the **anchor**: the first day of the period, which
    #: exists so a month has a place in a sort and is never a day anybody named.
    #: :attr:`display_date` is the only supported way to write it down
    #: (docs/adr/0079 §2, §3).
    occurred_on_precision = models.CharField(
        max_length=16,
        choices=DatePrecision.choices,
        default=DatePrecision.EXACT,
        verbose_name="kuupäeva täpsus",
    )
    #: `Juristi märkus` — what this office makes of the step.
    #:
    #: «Uus versioon ei arvesta meie ettepanekut» is a professional judgement and
    #: «Ministeerium saatis uue versiooni» is a fact about the world. Separate
    #: columns for the same reason `MatterExternalPosition.lawyer_note` is a
    #: separate column: one field carrying both is a field whose meaning depends
    #: on who wrote the sentence, and a history that reads this office's
    #: assessment as part of what the ministry did is a history that misleads
    #: (docs/adr/0091 §4, §5).
    note = models.TextField(blank=True, verbose_name="juristi märkus")
    #: `Etapp` — which phase of the procedure this step belongs to.
    #:
    #: **The one explicit phase association in the product, and the anchor the
    #: whole grouped history is built from.** `Teema käik` reads a file's year of
    #: activity in phases — `VTK`, `Kooskõlastusring`, `Valitsuses` — and nothing
    #: else in the domain says which phase an act belongs to: `Matter.stage` says
    #: where the file stands *now*, `Õigusakt` says what it is *now*, and neither
    #: dates an opinion sent last spring (`app/matters/process_phases.py`).
    #:
    #: **Not a copy of `Hetkeseis`,** which docs/adr/0091 §5.2 refused and this
    #: does not reopen. The two vocabularies are different questions and do not
    #: line up: `VTK` is a phase and not a stage — a file sits on `Idee` with no
    #: väljatöötamiskavatsus in existence — and `Kooskõlastusring` occurs *twice*
    #: on an ordinary VTK-then-bill file, which a single-valued current stage
    #: cannot express at all. A stage answers «where is this»; this answers «which
    #: part of the story is this act in».
    #:
    #: **Optional, and blank is an ordinary answer.** Blank means nobody has
    #: placed this step, the record reads in the chronology exactly as any other,
    #: and nothing asks anybody to clear a backlog of them.
    #: Every row written before this column existed is blank and stays blank:
    #: there is no backfill, because there is nothing to backfill *from* —
    #: guessing a phase out of a title is the prose-matching this repository
    #: refuses (docs/adr/0092 §13).
    #:
    #: **No longer asked when a `Märge` is written, and never inferred**
    #: (docs/adr/0105, amended 2026-09-27). The owner decided an ordinary note is
    #: not classified under a procedural phase, so a new row stores blank, and
    #: nothing — `Hetkeseis`, `Õigusakt`, the words, the date — fills it in
    #: instead. The rows that do carry one keep it: they still mark their node
    #: `Kirjas` on `Menetluse kulg`, and `Muuda` on such a row still corrects or
    #: clears it.
    process_phase = models.CharField(
        max_length=32,
        blank=True,
        default="",
        db_index=True,
        verbose_name="etapp",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="recorded_procedural_developments",
        verbose_name="lisas",
    )

    objects = MatterProceduralDevelopmentQuerySet.as_manager()

    class Meta:
        verbose_name = "menetluse areng"
        verbose_name_plural = "menetluse arengud"
        # Newest first, and a row with no date sorts *last* rather than first:
        # `NULLS LAST` is what stops an undated development reading as though it
        # happened today. The ordering `MatterEngagement` and
        # `MatterExternalPosition` both keep, for the same reason.
        ordering = [models.F("occurred_on").desc(nulls_last=True), "-created_at", "-id"]
        constraints = [
            # **There is deliberately no `title != ""` constraint.** There was one,
            # `matters_development_title_required`, and docs/adr/0105 §4 dropped it
            # with the requirement: `+ Märge` writes records whose whole content is
            # a file, a stage change or a next step, and the chronology headline
            # falls back to the word `Märge` in the presentation layer. What may
            # not be empty is the whole *operation*, which spans four services and
            # is therefore not a column constraint
            # (`app.matters.workspace.add_procedural_development`).
            models.CheckConstraint(
                condition=models.Q(occurred_on_precision__in=DatePrecision.values),
                name="matters_development_precision_vocabulary",
            ),
            # The phase vocabulary is code-managed reference data, so the column
            # is closed the way every other vocabulary column on this model is.
            # `""` is a member of the set and means «nobody has placed this».
            models.CheckConstraint(
                condition=models.Q(process_phase__in=("", *PHASE_KEYS)),
                name="matters_development_phase_vocabulary",
            ),
            # An unknown date has no precision. `NULL` + `MONTH` would be a period
            # with nothing to qualify, and every surface reading it would have to
            # guess whether to print a period or «kuupäev teadmata».
            models.CheckConstraint(
                condition=(
                    models.Q(occurred_on__isnull=False)
                    | models.Q(occurred_on_precision=DatePrecision.EXACT)
                ),
                name="matters_development_undated_is_exact",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    visibility_override__in=["", Visibility.NORMAL, Visibility.RESTRICTED]
                ),
                name="matters_development_visibility_vocabulary",
            ),
        ]
        indexes = [
            # The chronology's own read: one Matter's developments, newest first.
            models.Index(fields=["matter", "-occurred_on"], name="matters_devel_matter_date"),
        ]

    def __str__(self) -> str:
        # `Märge` rather than `Menetluse areng` since docs/adr/0097 §6, for the
        # same reason `DEVELOPMENT_HEADLINE` changed: one word for one record.
        return f"Märge: {self.title}"[:120]

    def parent_visibility(self) -> str:
        return self.matter.visibility

    @property
    def revision_token(self) -> str:
        """Which version of this record a rendered correction form was filled from.

        ``updated_at``, for the reasons `entry_revision_token` and
        `MatterExternalPosition.revision_token` both give: `auto_now` sets it on
        every write, PostgreSQL stores it to the microsecond so two saves cannot
        share one, and having it costs no migration.
        """
        return self.updated_at.isoformat()

    @property
    def display_date(self) -> str:
        """`Kuupäev`, written the way it was actually known.

        The only supported way to put :attr:`occurred_on` on a screen. A row
        stored as `2026-10-01` + `MONTH` reads *oktoober 2026* here and must read
        that on every surface; rendering the stored value would print
        `01.10.2026`, which is an anchor and not a day anybody named.

        Empty string for a row with no date. What the chronology prints in that
        case is «Kuupäev teadmata», which is a sentence about the file and belongs
        to the surface saying it (docs/adr/0079 §2, §3).
        """
        return format_at_precision(self.occurred_on, self.occurred_on_precision)

    @property
    def has_approximate_date(self) -> bool:
        """Whether this step is dated to a period rather than to a day.

        `False` for a row with no date at all: an unknown date is not an
        approximate one, and the two say different things to a reader.
        """
        return self.occurred_on is not None and is_approximate(self.occurred_on_precision)


#: How long an added step's name may be. A rail column is about 150px wide and
#: the name is a label on it, not a sentence: «Komisjoni istung», «Teine
#: kooskõlastusring». What happened in detail is `Teema käik`'s to say.
TIMELINE_STEP_TITLE_MAX_LENGTH = 120


class MatterTimelineStepQuerySet(models.QuerySet):
    def visible_to(self, user: object | None) -> MatterTimelineStepQuerySet:
        """The only supported entry point for reading timeline steps."""
        return apply_scope(self, child_visibility_q(scope_for_user(user)))


class MatterTimelineStep(VisibilityInheritingModel):
    """What **this** file's `Menetluse kulg` shows, and when each phase happens.

    The rail is a projection: `app/matters/legal_process.py` reads a pattern off
    the `Õigusakt`, and every node's state is derived from what the file already
    records. That answers «where could this go» well and leaves two questions it
    structurally cannot answer, both of which are the lawyer's rather than the
    data's:

    * **which phases are worth showing on this file.** A pattern is a reviewed
      reading of an ordinary procedure, not a claim about this Matter. A file
      that will plainly never see a `VTK` still gets the node, because nothing in
      the record says otherwise — and only the person working the file knows.
    * **when a phase is expected.** `Jõustumine` in January is a thing a lawyer
      is told and plans around. There is no canonical record of it until it
      happens, and inventing one would be the manufactured milestone
      docs/adr/0092 §13 refuses.

    So one row per phase the lawyer has said something about, and **no row at
    all** for the ordinary case. An absent row means «nothing said», which is
    what the rail already assumed; the table starts empty and stays empty for
    every file nobody edits.

    What this is not
    ----------------
    **Not a second store of business events.** It holds a *preference* and an
    *expectation*, and neither is a record of something that happened. When a
    phase actually occurs the lawyer files a `Menetluse areng` in it, exactly as
    before, and that record — not this one — is what the chronology reads and
    what marks the phase as recorded on the rail
    (`app.matters.legal_process.recorded_phase_keys`).

    **Not a workflow engine.** No transitions, no ordering rules, no per-step
    status, no assignment, no notifications. A step is shown or it is not, and it
    carries a date or it does not.

    **Nothing is inferred.** Not from a title, a filename, an organisation, a
    link's host or today's date. Every row here was written by a person pressing
    `Salvesta` — on `Muuda kulgu`, or, for one phase's date only, on a `+ Märge`
    whose stage move they confirmed with `Märgi ka menetluse kulgu`
    (`record_confirmed_phase_date`, docs/adr/0128 §1).

    **It creates no work.** Hiding a phase makes no Matter late; a date here is
    not a `NextAction`, not an `Oluline tähtaeg` and not a deadline anybody is
    measured against. It is a note on a roadmap (docs/adr/0078 §3).

    Two kinds of row (docs/adr/0119)
    --------------------------------
    * **A phase row** — ``phase_key`` names one of the pattern's phases and
      ``title`` is empty. What is described above, unchanged.
    * **An added step** — ``phase_key`` is empty and ``title`` is what a person
      typed: a step the pattern did not draw on this file, `+ Lisa samm`. It has
      a date or not, at the precision it is known to, and a place on the rail
      that is *stated* rather than derived: ``after_key`` names the rail item it
      follows. Titles repeat freely — a second `Kooskõlastusring` is a second
      row, never a collision.

    An added step is the one kind of row here that can record something which
    already happened, and it is still not a chronology source: `Teema käik`
    stays the record of acts, and a step on the rail is what a person put on the
    rail. It is never hidden; taking it off is deleting the row, and the audit
    event keeps what it said.
    """

    matter = models.ForeignKey(
        Matter,
        on_delete=models.CASCADE,
        related_name="timeline_steps",
        verbose_name="teema",
    )
    #: Which phase this row is about. A code-managed key, never a label — the
    #: reviewed vocabulary has been reworded before without a key moving
    #: (`app/matters/process_phases.py`). Empty on an added step.
    phase_key = models.CharField(max_length=32, blank=True, verbose_name="etapp")
    #: An added step's name, in the person's own words. Empty on a phase row,
    #: whose name is the vocabulary's.
    #: A database default as well as a Python one: the release still serving
    #: while this column is added inserts phase rows without naming it.
    title = models.CharField(
        max_length=TIMELINE_STEP_TITLE_MAX_LENGTH,
        blank=True,
        default="",
        db_default="",
        verbose_name="nimetus",
    )
    #: Where an added step sits: the rail key of the item it follows, or ``""``
    #: for the start of the rail. A stated place rather than a derived one — a
    #: person put it there — and an anchor that is no longer drawn never drops
    #: the step (`app/matters/legal_process.py` `_place_added_steps`).
    after_key = models.CharField(
        max_length=80, blank=True, default="", db_default="", verbose_name="asukoht"
    )
    #: Whether the lawyer took this phase off *this* file's rail.
    #:
    #: Hidden, never deleted, and never hidden by default: the pattern still
    #: contains the phase and a second lawyer opening the file can put it back.
    #: What is removed is the node, not the possibility.
    hidden = models.BooleanField(default=False, verbose_name="peidetud")
    #: When the phase is expected, as far as anybody knows. Optional, and the
    #: ordinary value is empty.
    #:
    #: **An expectation, and drawn as one.** A date here says «we are told the
    #: act comes into force in January», which is a plan and not a fact — so it
    #: reads on the rail and contributes no chronology row, because the
    #: chronology means «what has already happened».
    occurs_on = models.DateField(null=True, blank=True, verbose_name="kuupäev")
    #: How exactly :attr:`occurs_on` is known. The same four precisions, through
    #: the same composer, as every other period on this product: a commencement
    #: known only as «esimeses kvartalis» had an invented day or an empty field
    #: before this, and both are worse than the one the person has
    #: (docs/adr/0079 §2).
    occurs_on_precision = models.CharField(
        max_length=16,
        choices=DatePrecision.choices,
        default=DatePrecision.EXACT,
        verbose_name="kuupäeva täpsus",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="edited_timeline_steps",
        verbose_name="muutis",
    )

    objects = MatterTimelineStepQuerySet.as_manager()

    class Meta:
        verbose_name = "menetluse kulu samm"
        verbose_name_plural = "menetluse kulu sammud"
        ordering = ["phase_key", "created_at"]
        constraints = [
            # One row per phase per Matter. The editor writes with
            # `update_or_create`, so a second row would be a second answer to a
            # question that has one. Added steps are exempt: two
            # `Kooskõlastusring` rounds are two rows (docs/adr/0119).
            models.UniqueConstraint(
                fields=["matter", "phase_key"],
                condition=~models.Q(phase_key=""),
                name="matters_timeline_step_unique",
            ),
            # Exactly one kind per row: a phase from the vocabulary with no
            # title of its own, or an added step with a title and no phase.
            models.CheckConstraint(
                condition=(
                    (models.Q(phase_key__in=PHASE_KEYS) & models.Q(title=""))
                    | (models.Q(phase_key="") & ~models.Q(title=""))
                ),
                name="matters_timeline_step_phase_vocabulary",
            ),
            # An added step is never hidden: taking it off deletes it.
            models.CheckConstraint(
                condition=~models.Q(phase_key="") | models.Q(hidden=False),
                name="matters_timeline_step_added_is_shown",
            ),
            models.CheckConstraint(
                condition=models.Q(occurs_on_precision__in=DatePrecision.values),
                name="matters_timeline_step_precision_vocabulary",
            ),
            # An unknown date has no precision. `NULL` + `MONTH` would be a
            # period with nothing to qualify — the rule `MatterProceduralDevelopment`
            # keeps, for the same reason.
            models.CheckConstraint(
                condition=(
                    models.Q(occurs_on__isnull=False)
                    | models.Q(occurs_on_precision=DatePrecision.EXACT)
                ),
                name="matters_timeline_step_undated_is_exact",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    visibility_override__in=["", Visibility.NORMAL, Visibility.RESTRICTED]
                ),
                name="matters_timeline_step_visibility_vocabulary",
            ),
        ]

    def __str__(self) -> str:  # pragma: no cover - admin convenience
        return f"{self.matter_id} · {self.phase_key or self.title}"

    #: The prefix of an added step's key on the rail.
    ADDED_KEY_PREFIX = "samm:"

    @property
    def is_added(self) -> bool:
        """An added step (`+ Lisa samm`) rather than a phase row."""
        return not self.phase_key

    @property
    def rail_key(self) -> str:
        """This row's key on the rail: the phase key, or ``samm:<id>``."""
        return self.phase_key or f"{self.ADDED_KEY_PREFIX}{self.pk}"

    @property
    def display_date(self) -> str:
        """The expectation at the precision it was given, or ``""``."""
        if self.occurs_on is None:
            return ""
        return format_at_precision(self.occurs_on, self.occurs_on_precision)


class EngagementSurveyStat(BaseModel):
    """What the questionnaire's LimeSurvey last said about a `Kaasamine` (docs/adr/0246).

    Kept apart from `MatterEngagement.response_count`, which is what a person
    counted: this is what the survey tool reported and when. One row per
    engagement; a failed read keeps the last good counts and records only that
    it failed. Nothing here is edited by a person.
    """

    engagement = models.OneToOneField(
        MatterEngagement,
        on_delete=models.CASCADE,
        related_name="survey_stat",
        verbose_name="kaasamine",
    )
    survey_id = models.PositiveIntegerField(verbose_name="küsimustiku number")
    completed = models.PositiveIntegerField(null=True, blank=True, verbose_name="täidetud")
    incomplete = models.PositiveIntegerField(null=True, blank=True, verbose_name="pooleli")
    #: When the counts above were last read successfully.
    read_at = models.DateTimeField(null=True, blank=True, verbose_name="loetud")
    #: A safe sentence when the last attempt failed; empty when it worked.
    error = models.CharField(max_length=200, blank=True, verbose_name="viga")

    class Meta:
        verbose_name = "küsimustiku vastuste arv"
        verbose_name_plural = "küsimustike vastuste arvud"

    def __str__(self) -> str:
        return f"{self.engagement_id}: {self.completed}"


class MatterProceduralLinkQuerySet(RemovableQuerySet):
    def visible_to(self, user: object | None) -> MatterProceduralLinkQuerySet:
        """The only supported entry point for reading procedural links.

        Scoped and de-removed, as every removable record's is: a link a lawyer
        removed (owner, 2026-11-22) is absent from the rail and every read.
        """
        return apply_scope(self, child_visibility_q(scope_for_user(user))).live()


class MatterProceduralLink(VisibilityInheritingModel, RemovableRecord):
    """`Menetluse link` — where the official proceeding on this Matter lives.

    A lawyer opening a file three months later asks one question before any
    other: *where is this actually happening*. The answer is an address — the
    EIS toimik, the ministry's own document register, the Commission's
    consultation page, the Riigikogu proceeding — and until now the file had
    nowhere to keep it. It lived in a browser history, in an e-mail, or pasted
    into a `Märge` where nothing could find it, so the colleague picking the
    file up had to reconstruct it from the title.

    So this is a **pointer and nothing else**: which kind of official source it
    is, the address, and optionally a few words naming which proceeding when a
    Matter carries several from one register.

    A reference, not an ingestion
    -----------------------------
    **Nothing here is fetched.** This application does not open the address,
    does not crawl it, does not poll it, does not resolve it, does not preview
    it and does not watch it for changes. No `Document` and no
    `DocumentVersion` is created from it, no metadata is read off the other end,
    no date is inferred from it and nothing classifies what is behind it. It is
    stored, and it is rendered as one labelled link.

    That is a deliberate boundary rather than a missing feature. The master
    specification's §20.2 puts EIS automation *after* the core workflow is
    proven, and §11.2's `ExternalReference` warns in one sentence against the
    exact failure this record could introduce: «never present a static link as
    synchronized unless an integration actively maintains it». A row here says
    what a lawyer wrote down on the day they wrote it down, and it will go on
    saying that when the page behind it has moved — which is a fact about the
    web rather than an error in this file. When a feed is built it will write
    its own observed identifiers and timestamps beside these columns; nothing
    here has to move for that, and nothing here pretends to it now
    (docs/adr/0089 §4).

    What it is not
    --------------
    Not a `Väline seisukoht`. A ministry's opinion hosted at a URL and the
    ministry's *document register* are two different facts about the same body,
    and the same address may legitimately be recorded as both — because a lawyer
    meant both. Neither is inferred from the other, ever: recording where the
    proceeding lives is not a claim that anybody stated a position, and
    recording a position is not a claim about where the procedure runs
    (docs/adr/0089 §5).

    Not an `Ülevaade / uudis`. That record is a *publication* — this file,
    written up where the public can read it — and it has a lifecycle, a
    publication date and a chronology row. This one has none of those: it is
    not something that happened, it is where something is happening. They share
    a URL validator and nothing else (docs/adr/0089 §5).

    Not a `Document`: nothing is uploaded here and an official register page is
    not the evidence store. Not a `Märge`: «eelnõu on EIS-is» written as prose
    is a sentence nothing can open. Not a `NextAction` and not a deadline: a
    recorded address creates no work, moves no `Matter.response_deadline` and
    makes no Matter read as late.

    Zero, one or many
    -----------------
    A Matter may carry none, one, or several, including several of one kind — a
    long proceeding runs through two ministries' registers and a Riigikogu page
    at once, and a `kind` that could be used only once would make the second one
    unrecordable. The one uniqueness there *is* guards against the same address
    being filed twice against one Matter, which is not a second reference but
    the same one recorded twice.

    Removal
    -------
    A wrong kind, a wrong label and a wrong address are all corrected in place
    (docs/adr/0084 §8, docs/adr/0089 §6). Since 2026-11-22 a link also comes off
    the file with `Kustuta`: the row stays stored and is left out of every read,
    and its address is free again (docs/adr/0102).
    """

    matter = models.ForeignKey(
        Matter,
        on_delete=models.CASCADE,
        related_name="procedural_links",
        verbose_name="teema",
    )
    #: Which official source this points at, **as the lawyer states it**.
    #:
    #: Never derived from the hostname and never verified against it. A ministry
    #: runs more than one register, an EU file is read on EUR-Lex one month and
    #: on a consultation page the next, and a host rule would silently
    #: reclassify every stored row the day a register moved domain. The kind is
    #: what the person was pointing at, which is what a colleague opening the
    #: file needs to know (docs/adr/0089 §2).
    kind = models.CharField(
        max_length=32,
        choices=ProceduralLinkKind.choices,
        db_index=True,
        verbose_name="menetluse liik",
    )
    #: The address itself. Required — a procedural link with no address is not a
    #: record of anything — and validated by
    #: `app.matters.procedural_link_services.normalize_procedural_link_url`, which is the one
    #: door every writer of this column passes through.
    url = models.URLField(max_length=PROCEDURAL_LINK_URL_MAX_LENGTH, verbose_name="link")
    #: A few words naming *which* proceeding, where the kind alone is not
    #: enough. Optional, and genuinely optional: a Matter with one EIS link
    #: needs nothing here, and demanding a name for every address is how routine
    #: capture becomes slower than pasting into Excel (AGENTS.md, «do not make
    #: routine capture slower by requiring optional metadata»).
    label = models.CharField(
        max_length=PROCEDURAL_LINK_LABEL_MAX_LENGTH,
        blank=True,
        verbose_name="nimetus",
        help_text="Valikuline — näiteks „Eelnõu 123 SE” või „VTK kooskõlastusring”.",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="recorded_procedural_links",
        verbose_name="lisas",
    )

    objects = MatterProceduralLinkQuerySet.as_manager()

    class Meta:
        verbose_name = "menetluse link"
        verbose_name_plural = "menetluse lingid"
        # The vocabulary's own order, then oldest first inside a kind. A facts
        # card is read by reaching for a known row, so the list must not
        # reshuffle when somebody corrects a label — which is what any ordering
        # by a mutable column would do. `id` breaks the tie so two rows recorded
        # in one transaction still have one order (docs/adr/0089 §7).
        ordering = ["kind", "created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(kind__in=ProceduralLinkKind.values),
                name="matters_procedural_link_kind_vocabulary",
            ),
            # A row with no address is not a reference to anything. The service
            # refuses it first, in a sentence under the box; this is the defence
            # behind that, for a write that did not come through a form.
            models.CheckConstraint(
                condition=~models.Q(url=""),
                name="matters_procedural_link_has_url",
            ),
            # **The same address, twice, on one Matter is the same reference
            # recorded twice.** Unlike `MatterExternalPosition`, where two
            # organisations may genuinely have published at one address, this
            # record carries no second business fact that could make two
            # identical rows mean different things — so the duplicate a
            # double-click or a browser retry would produce is refused by the
            # database rather than merely discouraged by the form. Scoped to the
            # Matter and not to `(matter, kind)`: one address filed as `EIS` and
            # again as `Muu menetluslink` is one address, and the kind is
            # corrected rather than duplicated (docs/adr/0089 §6).
            # Live rows only (owner, 2026-12-26): a link taken off the Teema no
            # longer holds its address, so another may be corrected onto it.
            models.UniqueConstraint(
                fields=["matter", "url"],
                condition=models.Q(removed_at__isnull=True),
                name="matters_procedural_link_one_row_per_address",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    visibility_override__in=["", Visibility.NORMAL, Visibility.RESTRICTED]
                ),
                name="matters_procedural_link_visibility_vocabulary",
            ),
        ]
        indexes = [
            # The rail card's own read: one Matter's links, in the card's order.
            models.Index(fields=["matter", "kind"], name="matters_proclink_matter_kind"),
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()}: {self.matter_id}"[:120]

    def parent_visibility(self) -> str:
        return self.matter.visibility

    @property
    def revision_token(self) -> str:
        """Which version of this record a rendered correction form was filled from.

        ``updated_at``, for the reasons `MatterWebsiteOverview.revision_token`
        and `MatterExternalPosition.revision_token` both give: `auto_now` sets it
        on every write, PostgreSQL stores it to the microsecond so two saves
        cannot share one, and having it costs no migration.
        """
        return self.updated_at.isoformat()

    @property
    def display_label(self) -> str:
        """What the card calls this row, and never the address itself.

        The lawyer's own `label` when they wrote one, and the parsed host
        otherwise — `eelnoud.valitsus.ee`, `eur-lex.europa.eu` — because that is
        what tells a reader where a link goes. A raw URL as a row's own text is
        a line a reader has to parse instead of read, and it is the one shape in
        which a look-alike address would be believed; the kind is already
        printed beside it, so an address this cannot find a host in falls back
        to the kind's own name rather than to a sentence repeating it
        (docs/adr/0081 §4, docs/adr/0084 §3).

        `app.core.web_addresses.display_host` is the implementation, shared
        rather than copied: it is what drops the userinfo and the port, so a
        link carrying basic-auth credentials cannot put a password into a
        rendered label (red-team finding F-2).
        """
        if self.label:
            return self.label
        return display_host(self.url) or str(self.get_kind_display())


class MatterPersonalNote(BaseModel):
    """`Märkmed` — one person's private scratch pad about one Matter.

    A phone number, a name to check, a reminder to read something before the
    committee sits. Today that lives on paper and in a personal OneNote page,
    and the reason it never reached the file is that everything the file offers
    is *published*: an `Entry` is dated, attributed and permanent, and nobody
    writes "ask Liina whether this is a directive requirement" into a
    professional chronology.

    So this is deliberately the opposite of every other record here.

    **Private, and privately queried.** It is scoped by user, not by
    `visible_to`: no colleague, no department head and no administrator reads it
    through the ordinary product, because there is no ordinary product surface
    that lists somebody else's notes. It is not a
    `VisibilityInheritingModel` — inheriting the Matter's visibility would make
    it *readable by whoever may read the Matter*, which is exactly wrong.

    **Not business history.** It writes no `ChangeEvent`, appears on no
    timeline, is not indexed for search, is not evidence, and is not exported.
    Autosaving a draft is not a business change and recording each keystroke's
    worth of it as one would drown the audit trail it belongs beside.

    **Not a second Matter field.** One row per person per Matter, so two lawyers
    working the same file never overwrite each other, and so the Matter's own
    columns keep meaning what they say (Teema redesign §22.4).
    """

    matter = models.ForeignKey(
        Matter,
        on_delete=models.CASCADE,
        related_name="personal_notes",
        verbose_name="teema",
    )
    #: CASCADE, unlike almost every other person reference in the schema. Those
    #: are PROTECT because they are attribution — who assigned, who sent, who
    #: closed — and business history must not lose its author. This is not
    #: attribution: it is the person's own scratch paper, and it has no meaning
    #: once they are gone.
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="matter_personal_notes",
        verbose_name="kasutaja",
    )
    body = models.TextField(blank=True, verbose_name="märkmed")

    class Meta:
        verbose_name = "isiklik märkmik"
        verbose_name_plural = "isiklikud märkmikud"
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["matter", "author"],
                name="matters_one_personal_note_per_person",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.author_id} @ {self.matter_id}"


class PersonalScratchpad(BaseModel):
    """`Märkmed` on Minu asjad — one person's own notepad, about nothing in particular.

    The sibling of :class:`MatterPersonalNote` and deliberately not the same
    thing. That one is *per Matter*: it belongs beside a file and is read while
    that file is open. This one is *per person*: «helista esmaspäeval MKM-i»,
    «küsi, kas teeme ühispöördumise», the things a lawyer writes on the corner
    of the desk pad and that belong to no file at all.

    **Privacy here is absolute, and it is enforced three times.** There is one
    row per person and it is keyed on the person, so the schema itself cannot
    express somebody else's notes. The endpoint reads and writes
    ``request.user`` and takes no subject parameter, so no URL can ask for
    another person's row. And the manager's view of a colleague's desk does not
    render the block at all — not hidden with CSS, absent from the HTML — so
    there is nothing in the response to find with a view-source
    (01-EHITUSJUHIS §3.5, §8; 03-BACKEND §2).

    Like the per-Matter note, this writes no `ChangeEvent`, appears on no
    timeline, is not indexed for search, is not evidence and is not exported.
    """

    #: OneToOne, because "my notes" is one thing. CASCADE for the same reason
    #: the per-Matter note cascades: this is not attribution and it has no
    #: meaning once the person is gone.
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="scratchpad",
        verbose_name="kasutaja",
    )
    body = models.TextField(blank=True, default="", verbose_name="märkmed")

    class Meta:
        verbose_name = "isiklik märkmik"
        verbose_name_plural = "isiklikud märkmikud"
        ordering = ["-updated_at"]

    def __str__(self) -> str:
        return f"scratchpad @ {self.user_id}"


class MatterAssignmentNotice(BaseModel):
    """«Uus asi» — one receipt saying a colleague put this Matter on my desk.

    Deliberately not a notification system. There is no channel, no preference,
    no bell and no counter anywhere else in the product; there is one question,
    asked on Minu asjad and nowhere else: *has somebody just put a new Matter on
    my desk?* Everything this table holds exists to answer that and to stop
    answering it once the person has looked (docs/adr/0051).

    **It stores no copy of anything.** Not the title, not the owner's name, not
    a URL. Those are canonical on the Matter and on the User, and a notice that
    carried its own copy would go on saying «Sandra määras» about a Matter that
    has since been renamed and reassigned.

    **It is personal, in the same absolute sense the scratchpad is.** The
    selector reads ``recipient=user`` and the manager's view of a colleague's
    desk does not query it at all, so the block is absent from that response
    rather than hidden in it (:class:`PersonalScratchpad`,
    ``app/matters/person_work.py``).

    **Two nullable stamps rather than a deletion.** ``viewed_at`` is the read
    receipt, set only when the recipient opens the Matter *from this block*.
    ``superseded_at`` is what happens when the assignment stops being true — the
    file is handed on to somebody else, or taken off everybody's desk — because
    a notice that stayed unread through a reassignment would keep offering a
    Matter its recipient no longer owns. Neither stamp removes the row: what
    landed on somebody's desk in March is a fact about March.
    """

    matter = models.ForeignKey(
        "matters.Matter",
        on_delete=models.CASCADE,
        related_name="assignment_notices",
        verbose_name="teema",
    )
    #: Who the Matter was handed to. CASCADE for the same reason the scratchpad
    #: cascades: this is one person's workflow state and it has no meaning once
    #: the person is gone. It is not attribution.
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="assignment_notices",
        verbose_name="saaja",
    )
    #: Who did the handing. May equal ``recipient``: assigning a Matter to
    #: yourself is an ordinary act here and produces an ordinary notice.
    #: SET_NULL rather than CASCADE — the receipt survives the departure of the
    #: colleague who wrote it, exactly as the audit trail does.
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assignment_notices_given",
        verbose_name="määraja",
    )
    viewed_at = models.DateTimeField(null=True, blank=True, verbose_name="vaadatud")
    superseded_at = models.DateTimeField(null=True, blank=True, verbose_name="asendatud")

    class Meta:
        verbose_name = "uue asja teavitus"
        verbose_name_plural = "uue asja teavitused"
        ordering = ["-created_at"]
        constraints = [
            # One active notice per Matter per person, and *partial* so that a
            # genuinely new assignment later — Marko, then Ireen, then Marko
            # again — is still allowed. A permanent unique constraint would make
            # legitimate reassignment impossible; this one only forbids the
            # duplicate that a repeated request could otherwise create
            # (docs/adr/0051).
            models.UniqueConstraint(
                fields=["matter", "recipient"],
                condition=models.Q(viewed_at__isnull=True, superseded_at__isnull=True),
                name="matters_one_active_assignment_notice",
            )
        ]
        indexes = [
            # The Minu asjad read, exactly: this person's active notices, newest
            # first. Partial, because every row this index will ever be asked
            # about is an active one and the table's whole history is not.
            models.Index(
                fields=["recipient", "-created_at"],
                condition=models.Q(viewed_at__isnull=True, superseded_at__isnull=True),
                name="matters_active_notice_read",
            )
        ]

    def __str__(self) -> str:
        return f"assignment notice {self.matter_id} → {self.recipient_id}"


class MatterStageEpisode(BaseModel):
    """One period in which a Matter held one `Hetkeseis` (docs/adr/0131).

    `Matter.stage` is still *where the file stands now*, and still the only
    place that is read for that. This is the history beside it: every time the
    stage moves, the period that was current ends and a new one begins — so a
    file that went `Idee → Kooskõlastusringil → Valitsuses → Kooskõlastusringil`
    has four rows, and the second consultation is a row of its own rather than
    the first one reopened. Nothing is unique on ``(matter, stage)`` for exactly
    that reason.

    **What a row records is Juristid's own transition, never a business date.**
    ``started_at`` and ``ended_at`` are the moments this system recorded the
    move. When the ministry actually sent the draft to the round is a procedural
    date a lawyer states on `Menetluse kulg`, and it is never derived from here
    (docs/adr/0131 §2).

    **A period whose start is unknown says so.** A stage a Matter already held
    when episodes were introduced, or one an importer wrote, began at some moment
    nobody recorded; ``started_at`` stays empty and ``origin`` says why, rather
    than stating the day of the migration or the day the Matter was created
    (`StageEpisodeOrigin`, docs/adr/0131 §3).

    **No stage, no period.** `Määramata` is the absence of a stage and never a
    row: ``stage`` is required.

    **Never rewritten.** The one change a row ever takes is its end — ``ended_at``
    and ``is_current`` — written by the transition that starts the next one. A
    backward move opens a new row; it does not reopen an old one
    (`app.matters.closure_services.change_stage`).

    Activity is tied to a period through the audit seam, not through a column on
    every record: `ChangeEvent.stage_episode` says which period was current when
    a person did the work (`app.audit.services.record_change_event`).
    """

    matter = models.ForeignKey(
        "matters.Matter",
        on_delete=models.PROTECT,
        related_name="stage_episodes",
        verbose_name="teema",
    )
    stage = models.ForeignKey(
        "workflow.StageVocabulary",
        on_delete=models.PROTECT,
        related_name="matter_episodes",
        verbose_name="hetkeseis",
    )
    #: 1, 2, 3 … per Matter, in the order the periods began.
    sequence = models.PositiveIntegerField(verbose_name="järjekorranumber")
    origin = models.CharField(
        max_length=16,
        choices=StageEpisodeOrigin.choices,
        default=StageEpisodeOrigin.RECORDED,
        verbose_name="päritolu",
    )
    started_at = models.DateTimeField(null=True, blank=True, verbose_name="algus")
    #: Empty while current, and empty on a past period whose end was written by
    #: an importer rather than recorded here.
    ended_at = models.DateTimeField(null=True, blank=True, verbose_name="lõpp")
    is_current = models.BooleanField(default=True, verbose_name="kehtiv")

    class Meta:
        verbose_name = "hetkeseisu etapp"
        verbose_name_plural = "hetkeseisu etapid"
        ordering = ["matter", "sequence"]
        constraints = [
            # At most one current period per Matter — the database's answer,
            # not only the service's, because two concurrent transitions that
            # both read «no current period» must not both write one.
            models.UniqueConstraint(
                fields=["matter"],
                condition=models.Q(is_current=True),
                name="matters_one_current_stage_episode",
            ),
            models.UniqueConstraint(
                fields=["matter", "sequence"],
                name="matters_stage_episode_sequence_unique",
            ),
            models.CheckConstraint(
                condition=models.Q(is_current=False) | models.Q(ended_at__isnull=True),
                name="matters_current_stage_episode_has_no_end",
            ),
            # A recorded transition has its moment; a found period has none.
            models.CheckConstraint(
                condition=(
                    models.Q(origin=StageEpisodeOrigin.RECORDED, started_at__isnull=False)
                    | (
                        models.Q(
                            origin__in=[
                                StageEpisodeOrigin.CARRIED_OVER,
                                StageEpisodeOrigin.IMPORTED,
                            ]
                        )
                        & models.Q(started_at__isnull=True)
                    )
                ),
                name="matters_stage_episode_start_matches_origin",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(started_at__isnull=True)
                    | models.Q(ended_at__isnull=True)
                    | models.Q(ended_at__gte=models.F("started_at"))
                ),
                name="matters_stage_episode_ends_after_it_starts",
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1),
                name="matters_stage_episode_sequence_positive",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.matter_id} #{self.sequence} {self.stage_id}"


# The pre-creation intake tables live in their own module because they obey the
# opposite rule to everything above: nothing in them is a record of anything,
# and all of it is deleted on a timer. Imported here so Django's app registry
# finds the models — splitting the file is a readability decision, not a second
# app (docs/adr/0064, the same reasoning as `app/documents/derivatives.py`).
from app.matters.staging import MatterIntakeFile, MatterIntakeSession  # noqa: E402, F401


class MatterResponseDeadline(BaseModel):
    """An `Arvamuse tähtaeg` that is no longer the Matter's current one.

    `Matter.response_deadline` owns the **current** deadline and nothing else.
    When it stops being current — answered, declined, replaced by a new request,
    moved, withdrawn, or left behind by a closed file — the value and what
    happened to it are written here, once, and the current field is cleared or
    given its successor. One owner per fact: this table never holds the current
    deadline, and the Matter never holds a finished one.

    **Nothing here is inferred.** An answer names the `Koja arvamus` that gave
    it, or says in words where it was given; no date, filename or «latest
    opinion» links one to the other. A linked opinion later withdrawn leaves the
    row standing and reading as needing review rather than silently answered.

    No visibility of its own: read only on its Matter's page, after the Matter
    is found visible. The linked opinion keeps its own visibility and is named
    only to a reader who may see it.
    """

    matter = models.ForeignKey(
        Matter, on_delete=models.CASCADE, related_name="ended_response_deadlines"
    )
    deadline = models.DateField(verbose_name="arvamuse tähtaeg")
    #: `Matter.response_requested_at` while this deadline was current; ``NULL``
    #: for a deadline from before requests were tracked.
    requested_at = models.DateTimeField(null=True, blank=True)
    outcome = models.CharField(
        max_length=24, choices=ResponseDeadlineOutcome.choices, verbose_name="tulemus"
    )
    submission = models.ForeignKey(
        "submissions.Submission",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="answered_response_deadlines",
        verbose_name="vastuseks saadetud arvamus",
    )
    #: The person's own words: how it was answered where nothing was sent through
    #: Juristid, or why it was declined or withdrawn.
    note = models.TextField(blank=True, default="", verbose_name="selgitus")
    #: The deadline that followed, for a moved or replaced one.
    next_deadline = models.DateField(null=True, blank=True)
    #: An answer without a named opinion: the day Koda's answer went, as the
    #: person stated it, and how it was given (owner decision J-05 / FUNB-01,
    #: r104). A written answer is a sent opinion on this day; an oral one is
    #: not an opinion (`reporting.opinions`). Both empty on a row written
    #: before the question was asked, and on an ending no person made.
    answered_on = models.DateField(null=True, blank=True, verbose_name="vastuse kuupäev")
    answer_kind = models.CharField(
        max_length=16,
        blank=True,
        default="",
        # A database default too, so code that does not know the column (a
        # code-only rollback to r103) still inserts rows.
        db_default="",
        choices=ResponseAnswerKind.choices,
        verbose_name="vastuse viis",
    )
    ended_at = models.DateTimeField(default=timezone.now)
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ["-ended_at", "-created_at"]
        indexes = [models.Index(fields=["matter", "-ended_at"], name="matters_respdl_matter_idx")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(outcome__in=ResponseDeadlineOutcome.values),
                name="matters_respdl_outcome_known",
            ),
            models.CheckConstraint(
                condition=models.Q(submission__isnull=True)
                | models.Q(outcome=ResponseDeadlineOutcome.ANSWERED),
                name="matters_respdl_submission_only_when_answered",
            ),
            models.CheckConstraint(
                condition=models.Q(next_deadline__isnull=True)
                | models.Q(
                    outcome__in=[
                        ResponseDeadlineOutcome.MOVED,
                        ResponseDeadlineOutcome.SUPERSEDED,
                        ResponseDeadlineOutcome.ANSWERED,
                        ResponseDeadlineOutcome.NOT_ANSWERING,
                    ]
                ),
                name="matters_respdl_next_only_when_followed",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.deadline:%d.%m.%Y} — {self.get_outcome_display()}"


class MatterSaveOnce(models.Model):
    """A form's one-time token, spent by the save it was drawn for.

    A double press, a retried request or a second tab sending the same drawn
    form must not record the same act twice — two sent opinions, two finished
    rounds. The form carries a random token; the save inserts it here inside its
    own transaction, under the Matter's lock, before anything else is written.
    A second save with the same token is refused; a refused or rolled-back save
    spends nothing, so correcting it and saving again works.

    Holds no business content and is read by nothing but the save.
    """

    token = models.UUIDField(primary_key=True)
    matter = models.ForeignKey(Matter, on_delete=models.CASCADE, related_name="+")
    purpose = models.CharField(max_length=40)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "ühekordne salvestus"

    def __str__(self) -> str:
        return f"{self.purpose} {self.token}"


class SavedRegisterView(BaseModel):
    """One person's named Teemad view: a name and the register address it opens.

    docs/adr/0222 (superseding docs/adr/0043 §2). **The address is still the
    view**: what is stored is a canonical query string of the register's own
    parameters (`app.matters.saved_views.canonical_query`), and opening the view
    runs the ordinary register path for whoever opens it — the reader's own
    visibility, today's data. Never a result set, a count, a Matter id list or
    anything authorization decided.

    Personal to the person the request is signed in as (the selected persona
    under the shared gate), like a remembered block (docs/adr/0194): every read
    and write is keyed on `request.user`, so another person's view is a 404.
    At most :data:`app.matters.saved_views.MAX_VIEWS` per person, enforced by
    the service under a lock on the person's row.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="saved_register_views",
        verbose_name="kasutaja",
    )
    name = models.CharField(max_length=60, verbose_name="nimi")
    #: The register parameters, canonical and without `leht` — never a URL.
    query = models.CharField(max_length=2000, blank=True, verbose_name="filtrid")
    #: Display order among the person's views: the order they were saved in.
    position = models.PositiveSmallIntegerField(default=0, verbose_name="järjekord")

    class Meta:
        verbose_name = "salvestatud vaade"
        verbose_name_plural = "salvestatud vaated"
        ordering = ["position", "created_at"]
        constraints = [
            # One name once per person, whatever its case: «Minu eelnõud» and
            # «minu eelnõud» are one chip to a reader.
            models.UniqueConstraint(
                "user",
                models.functions.Lower("name"),
                name="matters_savedview_user_name",
            ),
        ]

    def __str__(self) -> str:
        return self.name
