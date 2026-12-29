"""A daily photograph of the operational portfolio.

Almost every metric in this module is answered from canonical tables, which is
the rule (master specification 18.1, 18.9). This is the one exception, and it
exists because of a question those tables genuinely cannot answer: *how many
active Matters had no next action last March?*

Nothing records that. ``NextAction`` keeps its own history — a replaced action
is superseded rather than deleted — but a Matter that was closed since, or one
whose stage moved twice, cannot be reconstructed as it stood on a Tuesday in
March. A trend built by re-deriving the past from the present would be a
confident line describing today, drawn backwards.

So this table starts accumulating at cutover and never claims more. There is
deliberately **no backfill command**: a row here means "this was true on this
date and somebody looked", and a manufactured row would look exactly the same
while meaning nothing (Stage-2E brief 50, 52).

Three properties are load-bearing.

**It snapshots the operational population only** — open FULL Matters. Writing
several thousand archive rows every night would multiply the table by the size
of the archive to answer a question nobody asks about it.

**It never stores visibility.** Reading a snapshot statistic joins the *live*
Matter and authorizes there. If a Matter is restricted today, it disappears
from last month's aggregate too, for anybody who may not see it now — which is
the only safe direction. A stored copy of a visibility decision is a copy that
goes stale the moment somebody changes it, and this codebase has already
removed one such column for exactly that reason (docs/adr/0005).

That applies to the photographed *step* as well, and it is why the row keeps a
foreign key to the `NextAction` it copied. A `NextAction` may be restricted
below a Matter anybody can read, so a row carrying its kind, its date meaning
and its date is a projection of a child, authorized by the child — never by the
Matter alone (docs/adr/0038, 0068). The pointer is how the read reaches the
child's *current* override; it is deliberately not a copy of what that override
said on the night of the capture.

**One row per Matter per date**, enforced by a constraint. The capture command
is therefore idempotent by construction rather than by remembering to check.
"""

from __future__ import annotations

from datetime import date

from django.conf import settings
from django.db import models

from app.core.models import BaseModel
from app.workflow.enums import ActionKind, DateSemantics, Track


class OperationalMatterSnapshot(BaseModel):
    """What one active Matter looked like on one day."""

    snapshot_date = models.DateField(db_index=True, verbose_name="hetktõmmise kuupäev")
    matter = models.ForeignKey(
        "matters.Matter",
        on_delete=models.CASCADE,
        related_name="operational_snapshots",
        verbose_name="teema",
    )

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="operational_snapshots",
        verbose_name="vastutaja",
    )
    stage = models.ForeignKey(
        "workflow.StageVocabulary",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="operational_snapshots",
        verbose_name="hetkeseis",
    )
    # The key as text as well as the foreign key. A stage renamed in 2027 must
    # not silently rewrite what the March 2026 photograph said, and the label a
    # reader saw at the time is part of the record.
    stage_key = models.CharField(max_length=64, blank=True, verbose_name="hetkeseisu võti")
    stage_label = models.CharField(max_length=200, blank=True, verbose_name="hetkeseisu nimetus")

    track = models.CharField(
        max_length=32,
        choices=Track.choices,
        blank=True,
        default="",
        verbose_name="menetlusliik",
    )

    # The next action as three separate facts, exactly as the live model keeps
    # them. Collapsing kind and date meaning into one column here would
    # reintroduce, in the history, the ambiguity Stage 1 removed from the
    # present: only DO + DEADLINE can ever have been overdue.
    next_action_kind = models.CharField(
        max_length=16,
        choices=ActionKind.choices,
        blank=True,
        default="",
        verbose_name="järgmise tegevuse liik",
    )
    next_action_date_semantics = models.CharField(
        max_length=32,
        choices=DateSemantics.choices,
        blank=True,
        default="",
        verbose_name="kuupäeva tähendus",
    )
    next_action_date = models.DateField(null=True, blank=True, verbose_name="tegevuse kuupäev")

    # Which step the three columns above were copied from. A **pointer, never a
    # visibility**: the read joins the live `NextAction` and derives its
    # effective visibility there, exactly as every other surface does. Without
    # it the row cannot say whether the step it photographed carried its own
    # `visibility_override`, and a projection that cannot answer that question
    # is broader than its source (docs/adr/0038, 0068).
    #
    # `SET_NULL`, not `CASCADE`: losing the pointer must cost the *facts*, not
    # the row — a Matter that disappeared from a trend would be the disclosure
    # this closes, one level up. A null pointer beside a non-empty
    # `next_action_kind` is the unanswerable case, and the read blanks it.
    next_action = models.ForeignKey(
        "workflow.NextAction",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="operational_snapshots",
        verbose_name="järgmine tegevus",
    )

    # The photographed step's date precision and responsible person (ADR 0159,
    # amendment of 2026-10-30, owner's decision D4). Forward only: a row written
    # before these columns existed holds "" and NULL — its `is_overdue` NULL is
    # what says it predates them. Scoped on the way out like the facts above.
    #: ``db_default`` as well as ``default``: the column is NOT NULL, and the
    #: release still serving while 0003 is applied must be able to insert a
    #: snapshot row without knowing it (app/core/deployment.py, AddField rule).
    next_action_date_precision = models.CharField(
        max_length=16,
        blank=True,
        default="",
        db_default="",
        verbose_name="tegevuse kuupäeva täpsus",
    )
    next_action_responsible = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="operational_snapshot_steps",
        verbose_name="tegevuse vastutaja",
    )

    response_deadline = models.DateField(null=True, blank=True, verbose_name="arvamuse tähtaeg")

    # Two memberships, decided at capture time by the live canonical selectors
    # over the whole department (`snapshots.work_state_memberships`): whether
    # the Teema was in «Tähtaja ületanud» (`work_items.overdue_items`) and in
    # «Vajab sekkumist» (`WORK_NEEDS_ATTENTION`) that day. A Teema's membership
    # can depend on a child a reader may not see, so the read releases these
    # only to a scope that sees every restricted child (`visible_snapshots`).
    # NULL on a row captured before they existed: «ei mõõdetud», never False.
    is_overdue = models.BooleanField(null=True, blank=True, verbose_name="tähtaja ületanud")
    needs_attention = models.BooleanField(null=True, blank=True, verbose_name="vajab sekkumist")

    captured_at = models.DateTimeField(verbose_name="hõivatud")

    class Meta:
        verbose_name = "teema hetktõmmis"
        verbose_name_plural = "teemade hetktõmmised"
        ordering = ["-snapshot_date", "matter"]
        constraints = [
            # Idempotency as a database fact rather than a convention the
            # command has to remember. Running the capture twice on one day
            # updates rather than duplicates.
            models.UniqueConstraint(
                fields=["snapshot_date", "matter"],
                name="reporting_one_snapshot_per_matter_per_day",
            ),
        ]
        indexes = [
            models.Index(fields=["snapshot_date", "owner"], name="reporting_snapshot_owner"),
            models.Index(
                fields=["snapshot_date", "next_action_kind"],
                name="reporting_snapshot_action",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.snapshot_date:%Y-%m-%d} · {self.matter_id}"

    def next_action_facts(self) -> tuple[str, str, date | None]:
        """Kind, date meaning and date — scoped when the row was read scoped.

        ``visible_snapshots`` annotates blanked copies of the three columns for
        a reader who may not read the step they were copied from, and every
        accessor here prefers those. Otherwise a template could walk around the
        scoping simply by asking the instance instead of the queryset —
        ``{% if row.was_overdue %}`` reading a restricted deadline off a row the
        selector had already blanked.

        A row read straight off ``.objects`` — the capture, a management
        command, a test about what was *recorded* — carries no annotation and
        gets the stored columns, which is the whole truth. That is deliberate
        and it is the reason the capture is allowed to run unauthorized:
        authorization happens on the way out, in one place.
        """
        missing = object()
        kind = getattr(self, "visible_next_action_kind", missing)
        if kind is missing:
            return self.next_action_kind, self.next_action_date_semantics, self.next_action_date
        return (
            str(kind),
            str(getattr(self, "visible_next_action_date_semantics", "")),
            getattr(self, "visible_next_action_date", None),
        )

    @property
    def has_next_action(self) -> bool:
        kind, _, _ = self.next_action_facts()
        return bool(kind)

    def was_overdue(self) -> bool:
        """Whether this photograph shows genuinely late work.

        The same rule as the live model, and for the same reason: a WAIT whose
        review date had passed was due for a look, not missed, and a history
        that says otherwise would make a trend of "overdue work" meaningless.
        """
        kind, semantics, target = self.next_action_facts()
        if kind != ActionKind.DO:
            return False
        if semantics != DateSemantics.DEADLINE:
            return False
        if target is None:
            return False
        return target < self.snapshot_date


class SuggestionStatus(models.TextChoices):
    PENDING = "PENDING", "Ootab"
    ACCEPTED = "ACCEPTED", "Kinnitatud"
    DISMISSED = "DISMISSED", "Jäetud vahele"


class ClassificationSuggestion(BaseModel):
    """A proposed sender and Valdkond for one Teema, waiting for a person.

    Statistika's «who sends» and «Valdkond» panels read the Teema's own fields
    (`source_organisations`, `policy_areas`), which were empty on every Teema
    when the panels were built (2026-11-17). A one-time review of the titles
    proposed both; this row holds that proposal until a lawyer confirms it, and
    a confirmed proposal is written through the ordinary audited setters. A
    statistic never reads this table: an unconfirmed guess is not a figure.
    """

    matter = models.OneToOneField(
        "matters.Matter",
        on_delete=models.CASCADE,
        related_name="classification_suggestion",
        verbose_name="teema",
    )
    #: `PolicyArea.key`s, the main one first. Keys rather than rows, so a
    #: retired or renamed area is skipped at confirmation instead of failing
    #: the load.
    policy_area_keys = models.JSONField(default=list, blank=True, verbose_name="valdkonnad")
    sender = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="saatja",
    )
    #: The AI helper's areas where they differ from the ones above; the person picks one of the
    #: two (docs/adr/0283 §14). Empty when there is nothing to choose between.
    other_area_keys = models.JSONField(
        default=list, db_default=[], blank=True, verbose_name="AI pakutud valdkonnad"
    )
    #: The AI helper's one sentence for its areas, wherever they stand.
    ai_reason = models.CharField(
        max_length=500, default="", db_default="", blank=True, verbose_name="AI põhjendus"
    )
    #: h / m / l, as the review stated it.
    confidence = models.CharField(max_length=1, verbose_name="kindlus")
    source = models.CharField(max_length=64, verbose_name="allikas")
    status = models.CharField(
        max_length=16,
        choices=SuggestionStatus.choices,
        default=SuggestionStatus.PENDING,
        db_index=True,
        verbose_name="olek",
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="otsustaja",
    )
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="otsustatud")

    class Meta:
        verbose_name = "liigituse ettepanek"
        verbose_name_plural = "liigituse ettepanekud"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(confidence__in=["h", "m", "l"]),
                name="classification_suggestion_confidence",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.matter_id} {self.status}"


class BoardTileKind(models.TextChoices):
    BLOCK = "BLOCK", "Statistika plokk"
    OWN = "OWN", "Minu statistika arv"
    QUERY = "QUERY", "Küsi vastus"


class BoardTile(BaseModel):
    """One tile on one person's «Minu statistika töölaud» (docs/adr/0281).

    It keeps the question, never the answer: which block, under which filters. The
    figures are read when the board is opened, as the person who opens it, by the
    function the block's own page uses. Presentation state, like
    `accounts.ChartViewPreference`: nobody but its owner reads it, no statistic
    counts it, and no authorization reads it.
    """

    person = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="board_tiles",
        verbose_name="kasutaja",
    )
    kind = models.CharField(max_length=8, choices=BoardTileKind.choices, verbose_name="liik")
    #: A block of `app.reporting.board_blocks`, a figure of «Minu statistika», or the read a
    #: saved answer repeats.
    key = models.CharField(max_length=80, verbose_name="ploki tunnus")
    #: The page's filters the block was added under, without the period; for a saved answer
    #: the whole read (`app.reporting.saved_query`).
    recipe = models.JSONField(default=dict, blank=True, verbose_name="filtrid")
    #: The name the person gave it; blank is the block's own name.
    title = models.CharField(max_length=120, blank=True, verbose_name="nimi")
    #: One of `charts.VIEW_LABELS`; blank is the block's own first view.
    view = models.CharField(max_length=20, blank=True, verbose_name="vaade")
    #: Thirds of the board: 1, 2 or 3; or 0, a single number in the row of small ones on top.
    width = models.PositiveSmallIntegerField(default=1, verbose_name="laius")
    position = models.PositiveIntegerField(verbose_name="järjekord")
    #: The tile's own period as `context.parse_period` reads it, or `saved_query.AS_ASKED`;
    #: blank follows the board's.
    period = models.CharField(
        max_length=32, blank=True, default="", db_default="", verbose_name="oma periood"
    )
    #: The «Küsi» answer the tile was made from, as text: which question and which table. Not a
    #: key to it, so the tile stays when the question is deleted. Blank on every other tile.
    source = models.CharField(
        max_length=60, blank=True, default="", db_default="", verbose_name="küsimuse tunnus"
    )
    #: When that question was asked, and what its answer said about how it was counted.
    asked_on = models.DateField(null=True, blank=True, verbose_name="küsitud")
    how = models.TextField(
        blank=True, default="", db_default="", verbose_name="kuidas see arvutati"
    )

    class Meta:
        verbose_name = "töölaua plokk"
        verbose_name_plural = "töölaua plokid"
        ordering = ["position", "created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(width__in=[0, 1, 2, 3]), name="reporting_boardtile_width"
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=["BLOCK", "OWN", "QUERY"]),
                name="reporting_boardtile_kind",
            ),
            models.UniqueConstraint(
                fields=["person", "kind", "key", "recipe"],
                condition=models.Q(source=""),
                name="reporting_boardtile_once",
            ),
            models.UniqueConstraint(
                fields=["person", "source"],
                condition=~models.Q(source=""),
                name="reporting_boardtile_source_once",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.key} ({self.width}/3)" if self.width else self.key


class BoardSettings(BaseModel):
    """What one person's board remembers apart from its tiles (docs/adr/0281)."""

    person = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="board_settings",
        verbose_name="kasutaja",
    )
    #: The board's period as `context.parse_period` reads it. A quick choice is
    #: kept by its name, so «Käesolev aasta» is next year's on 1 January.
    period = models.CharField(max_length=32, default="kaesolev", verbose_name="periood")
    #: Keys of the suggestions the person added or hid (`board.SUGGESTIONS`).
    hidden_suggestions = models.JSONField(default=list, blank=True, verbose_name="peidetud")
    #: Whether the person has changed the board. Until then it shows `board.first_tiles`.
    started = models.BooleanField(default=False, db_default=False, verbose_name="muudetud")
    #: How many small tiles stand in one row (`board.ROW_SIZES`).
    row_size = models.PositiveSmallIntegerField(default=4, db_default=4, verbose_name="arve reas")

    class Meta:
        verbose_name = "töölaua seaded"
        verbose_name_plural = "töölaua seaded"

    def __str__(self) -> str:
        return self.period
