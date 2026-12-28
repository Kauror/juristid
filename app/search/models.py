"""The rebuildable search projection.

``SearchDocument`` is derived data and nothing else. It can be deleted in full
and rebuilt from canonical records, and the product is expected to survive that
with no loss beyond the time the rebuild takes. Nothing in the domain reads from
it, nothing writes business state through it, and no decision depends on it
(master specification 11.3).

**It stores no visibility.** The specification's sketch of this table mentions an
effective-visibility field, and Stage 0 already learned why that is the one field
it must not have: a stored authorization value goes stale the moment a Matter is
restricted, and a projection is refreshed *after* the fact by definition. Every
search query therefore joins the live Matter and applies the same
``app.core.authorization`` predicate as the rest of the system. The index makes
results fast; it never makes them visible (docs/adr/0005, docs/adr/0013).
"""

from __future__ import annotations

from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.db import models

from app.core.models import BaseModel

#: Bumped when the indexed text or the vector configuration changes, so a
#: partially rebuilt index is visible rather than merely stale.
#: The contract a projection row was built under.
#:
#: Bumped by AUTH-003, and the bump is load-bearing rather than bookkeeping.
#: Rows written before it can contain a RESTRICTED `Kaasamine`'s title and note
#: inside a MATTER row's tsvector, and there is no way to neutralise part of a
#: stored vector at query time — the tokens are simply in it. So the query
#: chokepoint refuses to read any row that does not carry the current version
#: (`app.search.services._scoped_documents`), which makes every pre-fix row
#: ineligible the moment the new code is deployed, before any rebuild.
#:
#: That is deliberately fail-closed. Until the one-time rebuild runs, search
#: returns too little; it never returns something confidential.
#:
#: Moved again by docs/adr/0095 §2, and for a different kind of reason: the
#: projection's *contract* widened rather than a leak being closed. A sent
#: opinion's substantive description used to be typed into `title` and indexed
#: in the identity tier; it is now `Submission.summary` and is indexed in the
#: body, so a row written before this release carries a tsvector that the
#: current code would not produce for it. Without the bump those rows would stay
#: eligible and keep answering searches from a projection that no longer
#: describes them — a Submission whose summary somebody wrote today would be
#: findable and one written last week would not, with nothing on either to say
#: why (`app.search.child_indexing._submission_values`).
#:
#: The same fail-closed behaviour applies: pre-bump rows are ineligible from the
#: moment the code is deployed, search returns too little until the one-time
#: rebuild runs, and nothing confidential is returned in the meantime.
#: Bumped from `OPSUM.1` when `Märge` and `Arvamus / tagasiside` entered the
#: projection. Rows built before this hold neither, so a deployment that has
#: not rebuilt is a deployment whose search still answers against the older
#: capture model — which is exactly the state QA-003 found, and exactly what a
#: fail-closed version is for (`check_search_integrity`).
#:
#: Bumped from `TEEMA.1` when every Document gained a row of its own (the
#: `DOCUMENT` kind below, ENG-030), authored body text stopped carrying
#: HTML-escaped entities and fused block boundaries (ENG-082), and authored
#: bodies became bounded in the projection (ENG-084). Rows built by the older
#: indexer lack every unextracted document's name and hold `&amp;` where the
#: current code writes `&`, so they are made ineligible exactly as before — too
#: little until the one-time rebuild, never something confidential.
#:
#: Bumped from `DOKUMENT.1` by Round 6's recall and result changes (ENG-031,
#: ENG-081, ENG-083), which change what a row holds in four ways: every row
#: carries a diacritic-folded vector (`search_folded`), so «tahtaja» reaches
#: «tähtaja»; an author's name moves from `alias_text` to `people_text`, so a
#: hit on it can say «Autor» instead of «Asutus, valdkond või silt»; a recorded
#: opinion's summary moves from its title to its body, so it can be quoted; and
#: a Matter carrying a merged tag also carries the tag it was merged into. A row
#: built by the older indexer has none of that, and is made ineligible exactly
#: as before — too little until the one-time rebuild, never something
#: confidential.
#:
#: Bumped from `SONAVORM.1` when `Ülevaade / uudis`, `Oluline tähtaeg` and
#: `Töövõit` entered the projection as kinds of their own (F-008). Their text
#: was already stored — an overview's stated title, a deadline's title and its
#: explanation, a work victory's title, explanation and note — and none of it
#: was findable: a lawyer searching for the words of a deadline they recorded
#: got silence, which reads as «not recorded» rather than «not indexed». Rows
#: built before this hold none of the three kinds, so an unrebuilt deployment
#: answers against the older corpus; the version makes that visible to
#: `check_search_integrity` and to the release manifest instead of leaving it
#: to be discovered. Nothing confidential was in the older rows, so the
#: fail-closed gap is too little until the one-time rebuild, never too much —
#: exactly as for every bump above.
INDEX_VERSION = "SONAVORM.2"


class SearchSourceKind(models.TextChoices):
    """What a document projects.

    Stage 2B fills in the kinds Stage 2A only named. A fragment of an extracted
    document is its own row rather than text folded into the Matter's: a result
    has to be able to say *which* file matched and *where* in it, and content
    hidden inside the Matter row can say neither (docs/adr/0013, 0014).
    """

    MATTER = "MATTER", "Teema"
    ENTRY = "ENTRY", "Sissekanne"
    SUBMISSION = "SUBMISSION", "Arvamus"
    DOCUMENT_FRAGMENT = "DOCUMENT_FRAGMENT", "Dokumendi sisu"
    # One row per Matter↔page relationship rather than per page. A page shared
    # by three Matters is three rows, because a SearchDocument belongs to one
    # Matter and authorization is evaluated through that Matter — making one row
    # answer for three would mean choosing which of them decides who may see it
    # (Stage-2D brief 37).
    LEGACY_SOURCE_PAGE = "LEGACY_SOURCE_PAGE", "Ajalooline OneNote'i leht"
    # `Kaasamine`, as its own row rather than text folded into the Matter's.
    #
    # It was folded in until AUTH-003, and that was a confidentiality defect
    # rather than an untidiness: a MatterEngagement carries its own
    # `visibility_override`, so it can be stricter than the Matter it hangs off
    # — and a MATTER row is authorized by the Matter alone. A RESTRICTED
    # consultation's title and note were therefore searchable by anybody who
    # could open a NORMAL parent.
    #
    # The rule this restores is the one every other child kind here already
    # follows: text whose visibility may be narrower than its Matter's gets a
    # row whose visibility can express that.
    ENGAGEMENT = "ENGAGEMENT", "Kaasamine"
    # `Märge`, and the reason it is here is the reason `ENGAGEMENT` is.
    #
    # The composer simplification made `+ Märge` write a
    # `MatterProceduralDevelopment`; the indexer had been built around `Entry`,
    # which the ordinary UI no longer creates. So every note a lawyer wrote
    # after that change was unfindable, while the seeded legacy `Entry` rows
    # went on matching — search was answering against a capture model the
    # product had left behind (QA-003).
    #
    # Its own row rather than text folded into the Matter's, for AUTH-003's
    # rule: a development carries its own `visibility_override` and may be
    # stricter than its Matter, and a MATTER row is authorized by the Matter
    # alone.
    PROCEDURAL_DEVELOPMENT = "PROCEDURAL_DEVELOPMENT", "Märge"
    # `Meile saadetud tagasiside` and `Teiste arvamus` — one model, two
    # provenances, and neither was indexed. Same rule, same reason: a
    # `MatterExternalPosition` carries its own override.
    EXTERNAL_POSITION = "EXTERNAL_POSITION", "Arvamus või tagasiside"
    # One row per Document, carrying its title and every filename its versions
    # were stored under. `DOCUMENT_FRAGMENT` rows carry those too, but only for
    # a document with an ACTIVE derivative — and since docs/adr/0072 nothing
    # extracts an ordinary upload, so a file was findable by name only if an
    # operator had happened to run the corpus extractor on it. ADR 0072 gave up
    # searching *inside* documents, not finding them by name (ENG-030).
    #
    # Authorized like a fragment: through the Document's own override, which
    # may be stricter than its Matter's.
    DOCUMENT = "DOCUMENT", "Dokument"
    # The three records a lawyer writes on a Teema whose words were stored and
    # never findable (F-008). Each is a `VisibilityInheritingModel` with its own
    # `visibility_override`, so each gets a row of its own for AUTH-003's rule:
    # text that may be narrower than its Matter sits in a row whose visibility
    # can say so, never inside the MATTER row.
    #
    # `Ülevaade / uudis` contributes its stated title only — never its address,
    # and nothing derived from it: the title is the person's own words, and a
    # page name guessed from a URL would be the projection inventing one
    # (docs/adr/0127 §1). An overview with no title projects nothing.
    WEBSITE_OVERVIEW = "WEBSITE_OVERVIEW", "Ülevaade / uudis"
    # `Oluline tähtaeg`: its title and its explanation (`note`).
    IMPORTANT_DATE = "IMPORTANT_DATE", "Oluline tähtaeg"
    # `Töövõit`: its title, its explanation (`detail`) and its note.
    WORK_VICTORY = "WORK_VICTORY", "Töövõit"


#: Which live column carries each kind's own restriction, for the authorization
#: join. ``MATTER`` maps to nothing because a Matter has no override above
#: itself — its visibility *is* the parent visibility.
#:
#: This mapping is the whole reason child content can be indexed at all. Every
#: entry names a real foreign key on this table, so a query can reach the
#: child's *current* override instead of a copy of it taken at index time
#: (docs/adr/0014, Stage-2B brief 43).
SOURCE_OVERRIDE_FIELDS: dict[str, str | None] = {
    SearchSourceKind.MATTER.value: None,
    SearchSourceKind.ENTRY.value: "entry__visibility_override",
    SearchSourceKind.SUBMISSION.value: "submission__visibility_override",
    SearchSourceKind.DOCUMENT_FRAGMENT.value: "document__visibility_override",
    SearchSourceKind.DOCUMENT.value: "document__visibility_override",
    SearchSourceKind.ENGAGEMENT.value: "engagement__visibility_override",
    SearchSourceKind.PROCEDURAL_DEVELOPMENT.value: "development__visibility_override",
    SearchSourceKind.EXTERNAL_POSITION.value: "external_position__visibility_override",
    SearchSourceKind.WEBSITE_OVERVIEW.value: "website_overview__visibility_override",
    SearchSourceKind.IMPORTANT_DATE.value: "important_date__visibility_override",
    SearchSourceKind.WORK_VICTORY.value: "work_victory__visibility_override",
    # A source page has no restriction of its own. It is historical material
    # attached to a Matter, and the Matter's visibility is the whole answer —
    # so this maps to None, exactly like MATTER above.
    SearchSourceKind.LEGACY_SOURCE_PAGE.value: None,
}


#: The generation every row belongs to before any generation-aware rebuild has
#: run: every row that existed when generations were introduced, every row an
#: older release inserts (the column's database default), and every row in a
#: database whose generation records are gone. Readers treat it as active when
#: no generation says otherwise (`active_generation`).
INITIAL_GENERATION = 1


class SearchGenerationState(models.TextChoices):
    """Where one complete build of the projection is in its life.

    One is ACTIVE — the one every reader reads. At most one is BUILDING, filled
    by a full rebuild while business writes go on writing both. A swap makes
    BUILDING the new ACTIVE and the old one RETIRED, whose rows are then
    deleted. A build that did not finish is FAILED and its rows are deleted by
    the next rebuild (docs/adr/0118).
    """

    BUILDING = "BUILDING", "Ehitamisel"
    ACTIVE = "ACTIVE", "Kasutusel"
    RETIRED = "RETIRED", "Asendatud"
    FAILED = "FAILED", "Katkenud"


class SearchGeneration(BaseModel):
    """One full build of the projection, by number (ENG-011).

    **Why it exists.** A full rebuild used to empty the table and refill it in
    one transaction, holding the exclusive side of the refresh gate throughout
    so that no targeted refresh could collide with the refill. Every save that
    refreshes search — a Märge, a document, a title — waited for the whole
    rebuild: 42–50 seconds at 38,000 rows in the audit, and it grows with the
    corpus. Now a rebuild writes a new generation beside the active one, in
    short batches, while business writes keep writing both; readers switch to
    it in one short transaction when it is complete.

    **It is derived bookkeeping, not canonical state.** Losing every row of this
    table loses nothing a rebuild cannot restore: readers then read
    `INITIAL_GENERATION`, which after a completed rebuild holds no rows — so
    search answers nothing, fails closed, and the next rebuild repairs it
    (`app.core.deployment.REBUILDABLE_MODELS`).
    """

    number = models.PositiveIntegerField(unique=True, verbose_name="number")
    state = models.CharField(
        max_length=16, choices=SearchGenerationState.choices, verbose_name="olek"
    )
    index_version = models.CharField(max_length=16, blank=True, verbose_name="indeksi versioon")
    started_at = models.DateTimeField(verbose_name="alustatud")
    activated_at = models.DateTimeField(null=True, blank=True, verbose_name="kasutusele võetud")
    finished_at = models.DateTimeField(null=True, blank=True, verbose_name="lõpetatud")
    rows = models.PositiveIntegerField(null=True, blank=True, verbose_name="ridu")
    last_error = models.TextField(blank=True, verbose_name="viimane viga")

    class Meta:
        verbose_name = "otsinguindeksi põlvkond"
        verbose_name_plural = "otsinguindeksi põlvkonnad"
        ordering = ["number"]
        constraints = [
            models.UniqueConstraint(
                fields=["state"],
                condition=models.Q(state="ACTIVE"),
                name="search_one_active_generation",
            ),
            models.UniqueConstraint(
                fields=["state"],
                condition=models.Q(state="BUILDING"),
                name="search_one_building_generation",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.number}:{self.state}"


class SearchDocument(BaseModel):
    matter = models.ForeignKey(
        "matters.Matter",
        on_delete=models.CASCADE,
        related_name="search_documents",
        verbose_name="teema",
    )
    source_kind = models.CharField(
        max_length=32,
        choices=SearchSourceKind.choices,
        default=SearchSourceKind.MATTER,
        verbose_name="allika liik",
    )
    source_object_id = models.UUIDField(
        null=True,
        blank=True,
        verbose_name="allika objekt",
        help_text="Sama mis teema, kui dokument projitseerib teemat ennast.",
    )

    # -- live joins for authorization and display --------------------------
    #
    # ``source_object_id`` identifies the source; these *reach* it. A UUID
    # column cannot be joined, and joining is the point: the child's current
    # restriction has to participate in the query rather than being copied into
    # this table, where it would go stale the moment somebody restricts a
    # document (docs/adr/0013's central argument, one level down).
    #
    # All nullable, all CASCADE: a projection row for a deleted source is not
    # stale data to be cleaned up later, it is a search result pointing at
    # nothing.
    entry = models.ForeignKey(
        "matters.Entry",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="search_documents",
        verbose_name="sissekanne",
    )
    submission = models.ForeignKey(
        "submissions.Submission",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="search_documents",
        verbose_name="arvamus",
    )
    document = models.ForeignKey(
        "documents.Document",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="search_documents",
        verbose_name="dokument",
    )
    document_version = models.ForeignKey(
        "documents.DocumentVersion",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="search_documents",
        verbose_name="tõendiversioon",
        help_text="Täpne versioon, mille sisu see rida esindab.",
    )
    fragment = models.ForeignKey(
        "documents.DocumentTextFragment",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="search_documents",
        verbose_name="tekstiosa",
    )
    engagement = models.ForeignKey(
        "matters.MatterEngagement",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="search_documents",
        verbose_name="kaasamine",
    )
    development = models.ForeignKey(
        "matters.MatterProceduralDevelopment",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="search_documents",
        verbose_name="märge",
    )
    external_position = models.ForeignKey(
        "matters.MatterExternalPosition",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="search_documents",
        verbose_name="arvamus või tagasiside",
    )
    # The three F-008 kinds. Unlike the keys above, each is served by a
    # *partial* index declared in `Meta.indexes` rather than by the plain one a
    # foreign key gets by default: these columns are NULL on every row but
    # their own kind's, and a partial index built `CONCURRENTLY` lets the
    # migration add them to a populated table without refusing writes while it
    # scans it (`search/0014`). The index is what deleting a source looks its
    # rows up through.
    website_overview = models.ForeignKey(
        "matters.MatterWebsiteOverview",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        db_index=False,
        related_name="search_documents",
        verbose_name="ülevaade / uudis",
    )
    important_date = models.ForeignKey(
        "intelligence.MatterImportantDate",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        db_index=False,
        related_name="search_documents",
        verbose_name="oluline tähtaeg",
    )
    work_victory = models.ForeignKey(
        "intelligence.MatterWorkVictory",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        db_index=False,
        related_name="search_documents",
        verbose_name="töövõit",
    )
    matter_source_page = models.ForeignKey(
        "legacy_import.MatterSourcePage",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="search_documents",
        verbose_name="ajalooline lähteleht",
    )

    title = models.TextField(blank=True, verbose_name="pealkiri")
    identifiers = models.TextField(
        blank=True,
        verbose_name="identifikaatorid",
        help_text="Normaliseeritud viited, mille järgi saab täpselt otsida.",
    )
    alias_text = models.TextField(
        blank=True,
        verbose_name="nimekujud",
        help_text="Asutuste, valdkondade ja siltide nimed ning nimekujud.",
    )
    # The people a row names as its author, in a column of their own (ENG-083).
    # They used to share `alias_text` with organisation, area and tag names, so
    # a search for a colleague ranked their entries in the taxonomy tier and
    # labelled them «Asutus, valdkond või silt» — true of none of them. A
    # database default as well as a Python one: a release still serving while
    # this column is added inserts rows without naming it.
    people_text = models.TextField(
        blank=True,
        default="",
        db_default="",
        verbose_name="inimesed",
        help_text="Kirje autori nimi.",
    )
    # The subject words an AI gave a sent opinion (docs/adr/0247, amendment 28.12.2026), in a
    # column of their own so that nothing quotes them as the opinion's text or takes one for an
    # organisation or a tag. In the vectors only: no tier of its own and no trigram index. A
    # database default for the reason `people_text` has one. `INDEX_VERSION` did not move with
    # it: a row written before holds what a rebuild gives it, as no opinion had such words.
    subject_text = models.TextField(
        blank=True,
        default="",
        db_default="",
        verbose_name="teemasõnad (AI)",
        help_text="AI antud teemasõnad, mille järgi saadetud arvamus on leitav.",
    )
    body_text = models.TextField(
        blank=True,
        verbose_name="sisutekst",
        help_text="Sissekande, arvamuse või dokumendi tekstiosa sisu.",
    )
    source_locator = models.CharField(
        max_length=200,
        blank=True,
        verbose_name="allika asukoht",
        help_text="Kust tulemus avaneb, kui allikas ei ole teema ise.",
    )

    search_estonian = SearchVectorField(null=True, editable=False)
    search_simple = SearchVectorField(null=True, editable=False)
    # Title and alternate titles only. The combined vector above also carries
    # identifiers and aliases, so a phrase query against it matches an
    # organisation name and calls it a title hit. Ranking tiers are only
    # meaningful if each one tests what it claims to test.
    search_title = SearchVectorField(null=True, editable=False)
    # Every searchable column with its diacritics removed and nothing stemmed
    # (`simple` over `unaccent`), so a query typed without õ, ä, ö, ü, š or ž
    # reaches the words that have them, and a word's beginning can be matched
    # as a prefix (ENG-031). Folded here, when the row is written, rather than
    # applied to every row at query time, where no index could serve it.
    search_folded = SearchVectorField(null=True, editable=False)

    index_version = models.CharField(max_length=16, default=INDEX_VERSION, editable=False)
    indexed_at = models.DateTimeField(db_index=True, verbose_name="indekseeritud")
    # Which build of the projection this row belongs to (`SearchGeneration`).
    # A plain number rather than a foreign key: a row must be insertable by a
    # release that knows nothing of generations (the database default), and a
    # projection row must never fail to insert because bookkeeping is missing.
    # Not a PositiveIntegerField: its CHECK would have to be validated against
    # every existing row, under an ACCESS EXCLUSIVE lock, when the column is
    # added (182 ms at 147,000 rows, blocking readers). A plain integer with a
    # constant default is a catalogue change only.
    generation = models.IntegerField(
        default=INITIAL_GENERATION,
        db_default=INITIAL_GENERATION,
        editable=False,
        verbose_name="põlvkond",
    )

    class Meta:
        verbose_name = "otsingudokument"
        verbose_name_plural = "otsingudokumendid"
        ordering = ["matter", "source_kind"]
        constraints = [
            # One row per source *per generation*: a full rebuild writes the
            # next generation beside the active one, and both hold a row for
            # every source until the swap (ENG-011).
            models.UniqueConstraint(
                fields=["generation", "source_kind", "source_object_id"],
                condition=models.Q(source_object_id__isnull=False),
                name="search_one_row_per_source_and_generation",
            ),
        ]
        indexes = [
            GinIndex(fields=["search_estonian"], name="search_estonian_gin"),
            GinIndex(fields=["search_simple"], name="search_simple_gin"),
            GinIndex(fields=["search_title"], name="search_title_gin"),
            GinIndex(fields=["search_folded"], name="search_folded_gin"),
            # Trigram indexes are for short strings only. The body text column
            # is deliberately absent: trigram-indexing extracted document text
            # is how a PostgreSQL search installation becomes unmaintainable
            # (master specification 14.1).
            #
            # One per searchable short column, over every row (ENG-010). They
            # were partial — MATTER rows only — and so they could serve the
            # fuzzy tier and nothing else, while the substring tiers for child
            # titles, document names and aliases, which test *other* kinds,
            # had no index and made every search a sequential scan. A fragment
            # row's title and identifiers are its document's name and its
            # file's name, and an alias column is empty on most kinds, so
            # covering every row costs little: at 82,000 rows the three indexes
            # together are about 16 MB, the size of the Estonian vector's GIN.
            GinIndex(
                fields=["title"],
                opclasses=["gin_trgm_ops"],
                name="search_title_trgm",
            ),
            GinIndex(
                fields=["identifiers"],
                opclasses=["gin_trgm_ops"],
                name="search_identifiers_trgm",
            ),
            GinIndex(
                fields=["alias_text"],
                opclasses=["gin_trgm_ops"],
                name="search_alias_trgm",
            ),
            GinIndex(
                fields=["people_text"],
                opclasses=["gin_trgm_ops"],
                name="search_people_trgm",
            ),
            models.Index(fields=["matter", "source_kind"], name="search_matter_kind"),
            # Refreshing one document's projection deletes its rows first, and
            # at fragment scale that lookup must not be a scan: `document_version`'s
            # own foreign-key index serves it (`search_by_version` was the same
            # index twice, dropped by audit A-28).
            # The F-008 foreign keys, over the rows that have one (see the
            # fields for why partial).
            models.Index(
                fields=["website_overview"],
                condition=models.Q(website_overview__isnull=False),
                name="search_by_website_overview",
            ),
            models.Index(
                fields=["important_date"],
                condition=models.Q(important_date__isnull=False),
                name="search_by_important_date",
            ),
            models.Index(
                fields=["work_victory"],
                condition=models.Q(work_victory__isnull=False),
                name="search_by_work_victory",
            ),
            # Deliberately no plain index on `generation`. Readers filter on it
            # in every query, and one would offer the planner a way to read
            # every row of the active generation — all of them — instead of
            # asking the text indexes; the plan-shape tests caught it doing
            # so. The rebuild's own lookups by generation go through the
            # unique index above, which leads with `generation` and which a
            # reader's query cannot use, because it is partial
            # (`app.search.indexing._by_generation`, docs/adr/0118).
        ]

    def __str__(self) -> str:
        return f"{self.source_kind}:{self.title[:60]}"


class SearchRebuildReason(models.TextChoices):
    """Why a full rebuild is owed.

    Every member is a *vocabulary* change: text that lives on a reference row
    and is copied into the projection of every record pointing at it. That is
    the whole population of high-fanout invalidations, and naming them
    individually rather than storing free text keeps two properties. An
    operator reading `check_search_freshness` learns what kind of edit made the
    corpus stale without the debt table holding any business content; and a new
    member cannot be added without somebody deciding which projection column it
    invalidates (docs/adr/0041).

    `POLICY_AREA_REMOVED` is the one member that is not an edit. A PolicyArea is
    the only reference row in this vocabulary that can be *deleted* while its
    name is in the corpus — every other one is held by a `PROTECT` foreign key
    the moment anything indexes it — so a disappearance is a distinct way for
    the same column to go stale, and it says so rather than borrowing
    `POLICY_AREA_RENAMED`. An operator who reads "renamed" goes looking for a
    rename.
    """

    ORGANISATION_RENAMED = "ORGANISATION_RENAMED", "Asutus nimetati ümber"
    ORGANISATION_ALIAS_CHANGED = "ORGANISATION_ALIAS_CHANGED", "Asutuse nimekuju muutus"
    TAG_RENAMED = "TAG_RENAMED", "Silt nimetati ümber"
    TAG_ALIAS_CHANGED = "TAG_ALIAS_CHANGED", "Sildi nimekuju muutus"
    POLICY_AREA_RENAMED = "POLICY_AREA_RENAMED", "Valdkond nimetati ümber"
    POLICY_AREA_REMOVED = "POLICY_AREA_REMOVED", "Valdkond kustutati"
    PERSON_RENAMED = "PERSON_RENAMED", "Inimese nimi muutus"


class SearchRebuildDebt(BaseModel):
    """One durable record that the projection owes a full rebuild.

    **The point of this table is that it is a row and not a callback.** A
    high-fanout mutation — renaming an Organisation invalidates the indexed text
    of every Matter, Submission and Entry that names it — must not fan out
    inside the request that caused it, and until now it did not fan out at all:
    the corpus went stale and stayed stale until a human noticed and ran
    `rebuild_search_index`. Deferring the work is right; deferring it into
    nothing is what made SEARCH-001 a defect.

    So the mutation writes this row **in its own transaction**. That is the
    whole guarantee, and it is why `transaction.on_commit` is not what this is:
    an on-commit callback lives in the process's memory, so a deploy, an OOM
    kill or a `docker compose down` between the commit and the callback loses
    the only record that anything was owed — and loses it silently, which is the
    failure mode this projection cannot afford. A row survives all three, and a
    business transaction that rolls back takes its debt with it for free.

    **Append-only in use, deliberately without deduplication.** Renaming three
    organisations writes three rows and they coalesce at the other end: the
    consumer claims every outstanding row, performs *one* rebuild, and clears
    exactly the rows it claimed. Collapsing them at write time would need an
    upsert whose lost-update window is precisely a mark arriving while a rebuild
    is running — the one moment a mark matters most. Rows are small, they live
    for one poll interval, and the arithmetic is the same either way
    (`app/search/freshness.py`).

    The columns record attempts rather than successes. A cleared debt is a
    deleted row, so this table is empty in the ordinary case, and anything in it
    is either work not yet done or work that has failed — which is what makes
    `SELECT count(*)` a usable health probe.

    **It is operational state, not canonical state**, and `recovery_fingerprint`
    knows that (`app.core.deployment.OPERATIONAL_MODELS`). A row here means "a
    vocabulary edit landed seconds ago and the worker has not caught up", which
    is a healthy condition and not something a restore has to reproduce
    row-for-row. It is still dumped and still restored — it is an ordinary table
    in an ordinary `pg_dump` — it is simply never *compared*, because a probe
    that reports canonical drift whenever a queue is non-empty is a probe an
    operator learns to ignore.
    """

    reason = models.CharField(
        max_length=40,
        choices=SearchRebuildReason.choices,
        db_index=True,
        verbose_name="põhjus",
    )
    attempts = models.PositiveIntegerField(
        default=0,
        verbose_name="katseid",
        help_text="Mitu korda on täisindeksi ehitamine seda rida katsetades ebaõnnestunud.",
    )
    last_attempt_at = models.DateTimeField(null=True, blank=True, verbose_name="viimane katse")
    #: Sanitised metadata about the last failure — never the exception's own
    #: message. `check_search_freshness` prints this column to a terminal and a
    #: container log, and a PostgreSQL error message is composed out of the row
    #: that failed: a not-null violation's DETAIL is `Failing row contains (…)`
    #: with the projected `title` and `body_text` in it. Everything written here
    #: goes through `app.search.freshness.describe_failure`, which is the only
    #: writer, and which reads schema identifiers and SQLSTATE and nothing else.
    last_error = models.TextField(blank=True, verbose_name="viimane viga")

    class Meta:
        verbose_name = "otsinguindeksi võlg"
        verbose_name_plural = "otsinguindeksi võlad"
        # Oldest first: the age of the first row is "how long has search been
        # stale", which is the number both the probe and the operator want.
        ordering = ["created_at"]

    def __str__(self) -> str:
        return f"{self.reason}@{self.created_at:%Y-%m-%d %H:%M:%S}"
